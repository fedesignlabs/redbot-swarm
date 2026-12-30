import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from datetime import UTC
from importlib.metadata import version
from pathlib import Path
from unittest.mock import Mock, patch

import zenoh
from fastapi.testclient import TestClient
from redbot_swarm.audio import AUDIO_FRAME_BYTES
from redbot_swarm_server.app import create_app
from redbot_swarm_server.store import (
    InvalidTaskTransitionError,
    ServerStore,
    UnknownActiveTaskError,
)
from starlette.websockets import WebSocketDisconnect


class ServerApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "server.sqlite3"

        def make_bus(store, endpoint):
            bus = Mock()
            bus.set_led_levels.side_effect = store.set_led_levels
            bus.set_camera_command.side_effect = store.set_camera_command
            bus.latest_camera_frame.return_value = None
            return bus

        self.bus_factory = Mock(side_effect=make_bus)
        self.bus_patch = patch(
            "redbot_swarm_server.app.ServerBus",
            self.bus_factory,
        )
        self.bus_patch.start()
        self.addCleanup(self.bus_patch.stop)
        self.client = self.make_client(self.database_path)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def make_client(self, database_path: Path, **options) -> TestClient:
        client = TestClient(create_app(database_path, **options))
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        return client

    @staticmethod
    def report_state(client: TestClient, *, active_task_id=None, **report) -> None:
        client.app.state.store.report_state(
            "robot-01",
            {
                "mode": report.get("mode", "idle"),
                "motion": report.get("motion", {}),
                "health": report.get("health", {}),
                "sensors": report.get("sensors", {}),
                "active_task_id": active_task_id,
            },
        )

    def test_dashboard_health_and_required_bus_startup(self) -> None:
        self.assertIn("RedBot Swarm", self.client.get("/").text)
        self.assertEqual(
            self.client.get("/healthz").json(),
            {"status": "ok", "version": version("redbot-swarm-server")},
        )
        self.bus_factory.assert_called_with(
            self.client.app.state.store,
            "tcp/127.0.0.1:7447",
        )

    def test_director_is_opt_in_and_stopped_with_server(self) -> None:
        with patch("redbot_swarm_server.app.RangeLedDirector") as factory:
            with TestClient(
                create_app(self.database_path, director_robot_id="robot-01")
            ) as client:
                factory.assert_called_once_with(
                    "robot-01",
                    "tcp/127.0.0.1:7447",
                    client.app.state.bus.set_led_levels,
                )
            factory.return_value.close.assert_called_once()

        with self.assertRaises(ValueError):
            create_app(self.database_path, director_robot_id="invalid robot")

    def test_websocket_authenticates_and_streams_robot_changes(self) -> None:
        client = self.make_client(self.database_path, auth_token="test-token")
        with client.websocket_connect("/api/robots/live") as websocket:
            websocket.send_json({"token": "test-token"})
            self.assertEqual(websocket.receive_json(), [])
            self.report_state(client, mode="idle")
            websocket.send_text("refresh")
            self.assertEqual(websocket.receive_json()[0]["robot_id"], "robot-01")

    # Verifies: SEC-002
    def test_websocket_rejects_wrong_token_and_cross_origin(self) -> None:
        client = self.make_client(self.database_path, auth_token="secret")
        with self.assertRaises(WebSocketDisconnect) as denied:
            with client.websocket_connect("/api/robots/live") as websocket:
                websocket.send_json({"token": "wrong"})
                websocket.receive_json()
        self.assertEqual(denied.exception.code, 1008)
        with self.assertRaises(WebSocketDisconnect):
            with client.websocket_connect(
                "/api/robots/live", headers={"Origin": "https://other.example"}
            ):
                self.fail("cross-origin connection was accepted")

    # Verifies: COM-008
    def test_websocket_marks_robot_stale_without_another_state_report(self) -> None:
        client = self.make_client(
            Path(self.temp_dir.name) / "stale.sqlite3",
            stale_after_seconds=0.5,
        )
        with client.websocket_connect("/api/robots/live") as websocket:
            websocket.send_json({})
            self.assertEqual(websocket.receive_json(), [])
            self.report_state(client, mode="idle")
            websocket.send_text("refresh")
            self.assertTrue(websocket.receive_json()[0]["online"])
            self.assertFalse(websocket.receive_json()[0]["online"])

    # Verifies: SEC-002
    def test_api_requires_bearer_token_when_configured(self) -> None:
        client = self.make_client(
            Path(self.temp_dir.name) / "authenticated.sqlite3",
            auth_token="test-token",
        )
        self.assertEqual(client.get("/").status_code, 200)
        self.assertEqual(client.get("/healthz").status_code, 401)
        self.assertEqual(client.get("/api/robots").status_code, 401)
        self.assertEqual(client.get("/api/directors").status_code, 401)
        self.assertEqual(client.get("/api/task-types").status_code, 401)
        self.assertEqual(client.post("/api/directors/stop", json={}).status_code, 401)
        self.assertEqual(client.get("/api/robots/robot-01/leds").status_code, 401)
        self.assertEqual(
            client.put(
                "/api/robots/robot-01/leds",
                json={
                    "left_a": 0,
                    "left_b": 0,
                    "right_a": 0,
                    "right_b": 0,
                },
            ).status_code,
            401,
        )
        self.assertEqual(
            client.get(
                "/api/robots",
                headers={"Authorization": "Bearer wrong-token"},
            ).status_code,
            401,
        )
        authenticated = client.get(
            "/api/robots",
            headers={"Authorization": "Bearer test-token"},
        )
        self.assertEqual(authenticated.status_code, 200)
        self.assertEqual(authenticated.json(), [])

    def test_director_lifecycle_and_led_ownership(self) -> None:
        client = self.client
        self.assertIsNone(client.get("/api/directors").json()["active"])
        request = {"director_id": "range_to_led", "robot_id": "robot-01"}
        self.assertEqual(
            client.post("/api/directors/start", json=request).status_code, 409
        )
        self.report_state(client)
        self.assertEqual(
            client.post("/api/directors/start", json=request).status_code, 409
        )
        client.app.state.store.set_robot_info("robot-01", ["leds", "front_range"], {})
        self.assertEqual(
            client.post(
                "/api/directors/start", json={**request, "director_id": "missing"}
            ).status_code,
            422,
        )
        director = Mock(robot_id="robot-01")
        director.status.return_value = {"status": "active", "error": None}
        client.app.state.director_manager._factory = Mock(return_value=director)
        started = client.post("/api/directors/start", json=request)
        self.assertEqual(started.status_code, 200)
        self.assertEqual(
            started.json()["active"],
            {
                "id": "range_to_led",
                "robot_id": "robot-01",
                "status": "active",
                "error": None,
            },
        )
        self.assertEqual(
            client.post("/api/directors/start", json=request).status_code, 409
        )
        levels = dict.fromkeys(("left_a", "left_b", "right_a", "right_b"), 10)
        self.assertEqual(
            client.put("/api/robots/robot-01/leds", json=levels).status_code, 409
        )
        self.assertEqual(
            client.put("/api/robots/robot-02/leds", json=levels).status_code, 200
        )
        self.assertEqual(client.post("/api/directors/stop").status_code, 422)
        stopped = client.post("/api/directors/stop", json={})
        self.assertEqual(stopped.status_code, 200)
        self.assertIsNone(stopped.json()["active"])
        director.close.assert_called_once()
        self.assertEqual(
            client.put("/api/robots/robot-01/leds", json=levels).status_code, 200
        )
        self.assertEqual(client.post("/api/directors/stop", json={}).status_code, 409)

    def test_director_stop_failure_is_reported_and_releases_ownership(self) -> None:
        director = Mock(robot_id="robot-01")
        director.status.return_value = {"status": "error", "error": "bus unavailable"}
        director.close.side_effect = RuntimeError("LED off failed")
        manager = self.client.app.state.director_manager
        manager._factory = Mock(return_value=director)
        manager.start("range_to_led", "robot-01")
        self.assertEqual(
            self.client.get("/api/directors").json()["active"]["status"], "error"
        )
        response = self.client.post("/api/directors/stop", json={})
        self.assertEqual(response.status_code, 503)
        state = self.client.get("/api/directors").json()
        self.assertIsNone(state["active"])
        self.assertEqual(state["error"], "LED off failed")

    def test_director_start_failure_is_reported_without_claiming_leds(self) -> None:
        self.report_state(self.client)
        store = self.client.app.state.store
        store.set_robot_info("robot-01", ["leds", "front_range"], {})
        self.client.app.state.director_manager._factory = Mock(
            side_effect=zenoh.ZError("router down")
        )
        response = self.client.post(
            "/api/directors/start",
            json={
                "director_id": "range_to_led",
                "robot_id": "robot-01",
            },
        )
        self.assertEqual(response.status_code, 503)
        self.assertIsNone(self.client.get("/api/directors").json()["active"])

    # Verifies: SAF-009
    def test_task_catalog_and_forward_parameter_validation(self) -> None:
        catalog = self.client.get("/api/task-types").json()
        self.assertEqual([task["id"] for task in catalog], ["forward_until_obstacle"])
        self.assertEqual(
            catalog[0]["capabilities"],
            ["drive_open_loop", "front_range", "front_drop_off"],
        )
        for parameters in (
            {"speed_m_s": 0},
            {"speed_m_s": 0.26},  # TODO: make this a parameter + 1
            {"max_duration_s": 61},
            {"unexpected": 1},
        ):
            with self.subTest(parameters=parameters):
                self.assertEqual(
                    self.client.post(
                        "/api/robots/robot-01/tasks",
                        json={
                            "task_type": "forward_until_obstacle",
                            "parameters": parameters,
                        },
                    ).status_code,
                    422,
                )
        self.assertEqual(
            self.client.post(
                "/api/robots/robot-01/tasks",
                json={
                    "task_type": "forward_until_obstacle",
                    "parameters": {"speed_m_s": 0.05, "max_duration_s": 60},
                },
            ).status_code,
            201,
        )

    def test_authenticated_dashboard_assets_remain_local_and_private_data_is_gated(
        self,
    ) -> None:
        client = self.make_client(
            Path(self.temp_dir.name) / "protected-docs.sqlite3",
            auth_token="test-token",
        )
        self.assertEqual(client.get("/docs").status_code, 404)
        self.assertEqual(client.get("/openapi.json").status_code, 404)

    def test_bus_state_is_displayed_and_marked_online(self) -> None:
        self.report_state(
            self.client,
            mode="idle",
            motion={"linear_m_s": 0.0},
            health={"status": "nominal"},
            sensors={
                "front_range_m": 0.7,
                "front_range_status": "ok",
                "bumpers": {
                    "front_pressed": False,
                    "rear_pressed": True,
                },
            },
        )
        robot = self.client.get("/api/robots").json()[0]
        self.assertEqual(robot["robot_id"], "robot-01")
        self.assertTrue(robot["online"])
        self.assertEqual(robot["mode"], "idle")
        self.assertEqual(robot["capabilities"], [])
        self.assertEqual(robot["software"], {})
        self.assertEqual(
            robot["sensors"],
            {
                "front_range_m": 0.7,
                "front_range_status": "ok",
                "bumpers": {
                    "front_pressed": False,
                    "rear_pressed": True,
                },
            },
        )

    # Verifies: COM-008
    def test_robot_state_is_stale_when_heartbeat_expires(self) -> None:
        client = self.make_client(
            Path(self.temp_dir.name) / "stale-now.sqlite3",
            stale_after_seconds=0.0,
        )
        self.report_state(client, mode="idle")
        self.assertFalse(client.get("/api/robots").json()[0]["online"])

    def test_dashboard_can_queue_and_list_a_task(self) -> None:
        created = self.client.post(
            "/api/robots/robot-01/tasks",
            json={
                "task_type": "patrol",
                "parameters": {"waypoints": [[0, 0], [1, 0]]},
            },
        )
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.json()["status"], "queued")
        tasks = self.client.get("/api/robots/robot-01/tasks").json()
        self.assertEqual(
            [task["task_id"] for task in tasks], [created.json()["task_id"]]
        )

    # Verifies: TASK-005
    def test_running_task_can_be_cancelled_and_cannot_be_resumed(self) -> None:
        task = self.client.post(
            "/api/robots/robot-01/tasks",
            json={"task_type": "forward_until_obstacle"},
        ).json()
        store = self.client.app.state.store
        store.update_task_status("robot-01", task["task_id"], "accepted", 0.0, None)
        store.update_task_status("robot-01", task["task_id"], "running", 0.0, None)
        self.assertEqual(
            store.update_task_status(
                "robot-01", task["task_id"], "accepted", 0.0, None
            )["status"],
            "running",
        )

        response = self.client.post(
            f"/api/robots/robot-01/tasks/{task['task_id']}/cancel"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "cancelled")
        self.assertEqual(
            store.update_task_status("robot-01", task["task_id"], "running", 0.0, None)[
                "status"
            ],
            "cancelled",
        )
        self.assertEqual(
            self.client.post(
                f"/api/robots/robot-01/tasks/{task['task_id']}/cancel"
            ).status_code,
            200,
        )

    def test_queued_task_can_be_cancelled_before_the_zero_claims_it(self) -> None:
        task = self.client.post(
            "/api/robots/robot-01/tasks",
            json={"task_type": "forward_until_obstacle"},
        ).json()
        response = self.client.post(
            f"/api/robots/robot-01/tasks/{task['task_id']}/cancel"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "cancelled")
        self.assertIsNone(self.client.app.state.store.next_task("robot-01"))

    def test_cannot_cancel_a_completed_task(self) -> None:
        task = self.client.app.state.store.create_task("robot-01", "patrol", {})
        self.client.app.state.store.update_task_status(
            "robot-01", task["task_id"], "accepted", 0.0, None
        )
        self.client.app.state.store.update_task_status(
            "robot-01", task["task_id"], "running", 0.0, None
        )
        self.client.app.state.store.update_task_status(
            "robot-01", task["task_id"], "completed", 1.0, None
        )
        self.assertEqual(
            self.client.post(
                f"/api/robots/robot-01/tasks/{task['task_id']}/cancel"
            ).status_code,
            409,
        )

    def test_led_levels_can_be_set_and_persisted(self) -> None:
        self.assertEqual(
            self.client.get("/api/robots/robot-01/leds").json(),
            {"levels": None},
        )
        levels = {
            "left_a": 255,
            "left_b": 0,
            "right_a": 127,
            "right_b": 42,
        }
        updated = self.client.put("/api/robots/robot-01/leds", json=levels)
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.json(), {"levels": levels})
        restarted = self.make_client(self.database_path)
        self.assertEqual(
            restarted.get("/api/robots/robot-01/leds").json(),
            {"levels": levels},
        )

    def test_led_levels_reject_values_outside_the_pico_brightness_range(self) -> None:
        response = self.client.put(
            "/api/robots/robot-01/leds",
            json={
                "left_a": 256,
                "left_b": 0,
                "right_a": 0,
                "right_b": 0,
            },
        )
        self.assertEqual(response.status_code, 422)

    def test_camera_command_requires_capability_and_online_robot(self) -> None:
        # No info reported yet -> capability unknown -> 409.
        response = self.client.put(
            "/api/robots/robot-01/camera", json={"enabled": True}
        )
        self.assertEqual(response.status_code, 409)

        self.client.app.state.store.set_robot_info("robot-01", ["camera"], {})
        self.report_state(self.client)
        response = self.client.put(
            "/api/robots/robot-01/camera",
            json={"enabled": True, "fps": 3, "quality": 60},
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["robot_id"], "robot-01")
        self.assertTrue(body["enabled"])
        self.assertEqual(body["fps"], 3)
        self.assertIsNone(body["width"])
        self.assertIsNone(body["latest_frame_at"])
        self.assertEqual(
            self.client.get("/api/robots/robot-01/camera").json()["enabled"],
            True,
        )
        self.assertEqual(
            self.client.get("/api/robots/robot-01/camera.jpg").status_code,
            404,
        )

        # Out-of-bounds values are rejected by the request model.
        for payload in (
            {"enabled": True, "fps": 6},
            {"enabled": True, "fps": 0},
            {"enabled": True, "width": 159},
            {"enabled": True, "height": 1921},
            {"enabled": True, "quality": 9},
            {"enabled": True, "quality": 96},
            {"enabled": True, "fps": 2.5},
        ):
            with self.subTest(payload=payload):
                self.assertEqual(
                    self.client.put(
                        "/api/robots/robot-01/camera", json=payload
                    ).status_code,
                    422,
                )

        # A robot that reported no camera capability is refused even online.
        self.client.app.state.store.set_robot_info("robot-01", ["leds"], {})
        self.assertEqual(
            self.client.put(
                "/api/robots/robot-01/camera", json={"enabled": True}
            ).status_code,
            409,
        )

    # Verifies: SEC-002
    def test_teleop_endpoints_require_auth_and_validate_requests(self) -> None:
        client = self.make_client(
            Path(self.temp_dir.name) / "teleop-auth.sqlite3",
            auth_token="secret",
        )
        self.assertEqual(
            client.post(
                "/api/robots/robot-01/velocity",
                json={"linear_m_s": 0.1, "angular_rad_s": 0.0},
            ).status_code,
            401,
        )
        self.assertEqual(client.get("/api/teleop-config").status_code, 401)
        headers = {"Authorization": "Bearer secret"}
        config = client.get("/api/teleop-config", headers=headers)
        self.assertEqual(config.status_code, 200)
        self.assertEqual(config.json()["max_linear_m_s"], 0.25)

    # Verifies: TEL-007
    def test_velocity_endpoint_publishes_bounded_twist(self) -> None:
        client = self.client
        payload = {"linear_m_s": 0.1, "angular_rad_s": 0.0}
        # No robot state yet.
        self.assertEqual(
            client.post("/api/robots/robot-01/velocity", json=payload).status_code,
            409,
        )
        self.report_state(client)
        # Missing drive capabilities.
        self.assertEqual(
            client.post("/api/robots/robot-01/velocity", json=payload).status_code,
            409,
        )
        client.app.state.store.set_robot_info(
            "robot-01", ["drive_open_loop", "front_range", "front_drop_off"], {}
        )
        for invalid in (
            {"linear_m_s": 0.26, "angular_rad_s": 0.0},
            {"linear_m_s": -0.26, "angular_rad_s": 0.0},
            {"linear_m_s": 0.0, "angular_rad_s": 2.1},
            {"linear_m_s": 0.0, "angular_rad_s": -2.1},
            {"linear_m_s": 0.1},
            {"linear_m_s": 0.1, "angular_rad_s": 0.0, "extra": True},
        ):
            with self.subTest(invalid=invalid):
                self.assertEqual(
                    client.post(
                        "/api/robots/robot-01/velocity", json=invalid
                    ).status_code,
                    422,
                )
        response = client.post("/api/robots/robot-01/velocity", json=payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {"robot_id": "robot-01", "linear_m_s": 0.1, "angular_rad_s": 0.0},
        )
        client.app.state.bus.publish_velocity.assert_called_once_with(
            "robot-01", 0.1, 0.0
        )

    # Verifies: TEL-009
    def test_velocity_endpoint_refuses_during_active_task_and_bus_failure(self) -> None:
        client = self.client
        client.app.state.store.set_robot_info(
            "robot-01", ["drive_open_loop", "front_range", "front_drop_off"], {}
        )
        task = client.app.state.store.create_task(
            "robot-01", "forward_until_obstacle", {}
        )
        client.app.state.store.update_task_status(
            "robot-01", task["task_id"], "accepted", 0.0, None
        )
        self.report_state(client, active_task_id=task["task_id"])
        response = client.post(
            "/api/robots/robot-01/velocity",
            json={"linear_m_s": 0.1, "angular_rad_s": 0.0},
        )
        self.assertEqual(response.status_code, 409)
        self.assertIn("active task", response.json()["detail"])

        client.app.state.store.update_task_status(
            "robot-01", task["task_id"], "cancelled", None, None
        )
        self.report_state(client)
        client.app.state.bus.publish_velocity.side_effect = zenoh.ZError("down")
        response = client.post(
            "/api/robots/robot-01/velocity",
            json={"linear_m_s": 0.1, "angular_rad_s": 0.0},
        )
        self.assertEqual(response.status_code, 503)

    def test_camera_frame_endpoint_serves_latest_jpeg(self) -> None:
        from datetime import datetime

        from redbot_swarm_server.bus import LatestCameraFrame

        self.client.app.state.store.set_robot_info("robot-01", ["camera"], {})
        self.report_state(self.client)
        jpeg = b"\xff\xd8" + b"\x00" * 8 + b"\xff\xd9"
        bus = self.client.app.state.bus
        bus.latest_camera_frame.return_value = LatestCameraFrame(
            jpeg, datetime.now(UTC)
        )
        response = self.client.get("/api/robots/robot-01/camera.jpg")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "image/jpeg")
        self.assertEqual(response.content, jpeg)

        bus.latest_camera_frame.return_value = LatestCameraFrame(
            jpeg, datetime(2000, 1, 1, tzinfo=UTC)
        )
        self.assertEqual(
            self.client.get("/api/robots/robot-01/camera.jpg").status_code,
            404,
        )

    def audio_client(self, capabilities: list[str]) -> TestClient:
        client = self.make_client(self.database_path, auth_token="secret")
        self.report_state(client)
        client.app.state.store.set_robot_info("robot-01", capabilities, {})
        return client

    def test_audio_relays_both_directions_and_closes_the_channel(self) -> None:
        client = self.audio_client(["mic", "speaker_i2s"])
        frame = b"\x01\x02" * (AUDIO_FRAME_BYTES // 2)
        talked = threading.Event()
        channel = Mock()
        channel.talk.side_effect = lambda _: talked.set()

        def open_audio(robot_id, receive):
            receive(frame)
            return channel

        client.app.state.bus.open_audio.side_effect = open_audio
        with client.websocket_connect("/api/robots/robot-01/audio") as websocket:
            websocket.send_json({"token": "secret"})
            self.assertEqual(websocket.receive_json(), {"type": "ready", "talk": True})
            self.assertEqual(websocket.receive_bytes(), frame)
            websocket.send_text("ping")
            websocket.send_bytes(frame)
            self.assertTrue(talked.wait(5.0))
            websocket.send_bytes(b"short")
            with self.assertRaises(WebSocketDisconnect):
                websocket.receive_bytes()
        channel.renew.assert_called()
        channel.talk.assert_called_once_with(frame)
        channel.close.assert_called_once()

    # Verifies: AUD-005, SEC-002
    def test_audio_rejects_bad_token_missing_mic_and_second_operator(self) -> None:
        for token, capabilities, reason in (
            ("wrong", ["mic"], "token"),
            ("secret", ["leds"], "mic capability"),
            ("secret", ["mic"], "another operator"),
        ):
            with self.subTest(reason=reason):
                client = self.audio_client(capabilities)
                client.app.state.bus.open_audio.return_value = None
                with self.assertRaises(WebSocketDisconnect) as denied:
                    with client.websocket_connect(
                        "/api/robots/robot-01/audio"
                    ) as websocket:
                        websocket.send_json({"token": token})
                        websocket.receive_json()
                self.assertEqual(denied.exception.code, 1008)
                self.assertIn(reason, denied.exception.reason)

    def test_invalid_robot_id_and_blank_task_type_are_rejected(self) -> None:
        self.assertEqual(
            self.client.get("/api/robots/white%20space/info").status_code,
            422,
        )
        self.assertEqual(
            self.client.post(
                "/api/robots/robot-01/tasks",
                json={"task_type": "   "},
            ).status_code,
            422,
        )

    def test_robot_transport_http_endpoints_are_removed(self) -> None:
        self.assertEqual(
            self.client.post(
                "/api/robots/robot-01/state",
                json={"mode": "idle"},
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.get("/api/robots/robot-01/tasks/next").status_code,
            404,
        )

    def test_store_rejects_unknown_active_tasks_and_invalid_transitions(self) -> None:
        task = self.client.app.state.store.create_task("robot-01", "patrol", {})
        with self.assertRaises(UnknownActiveTaskError):
            self.report_state(self.client, active_task_id=task["task_id"])
        with self.assertRaises(InvalidTaskTransitionError):
            self.client.app.state.store.update_task_status(
                "robot-01", task["task_id"], "completed", None, None
            )

    def test_task_history_persists_across_app_restart(self) -> None:
        task = self.client.post(
            "/api/robots/robot-01/tasks",
            json={"task_type": "navigate"},
        ).json()
        restarted = self.make_client(self.database_path)
        tasks = restarted.get("/api/robots/robot-01/tasks").json()
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["task_id"], task["task_id"])
        self.assertEqual(tasks[0]["status"], "queued")

    def test_store_migrates_robot_info_and_lists_reported_software(self) -> None:
        path = Path(self.temp_dir.name) / "legacy.sqlite3"
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute(
                "CREATE TABLE robot_info "
                "(robot_id TEXT PRIMARY KEY, capabilities_json TEXT NOT NULL)"
            )
            connection.execute(
                "INSERT INTO robot_info VALUES ('robot-01', '[\"leds\"]')"
            )
        client = self.make_client(path)
        store = client.app.state.store
        self.assertEqual(store.get_robot_info("robot-01")["software"], {})
        self.report_state(client)
        software = {"host_version": "0.2.0", "firmware_version": "v0.2.0"}
        store.set_robot_info("robot-01", ["leds"], software)
        self.assertEqual(client.get("/api/robots").json()[0]["software"], software)
        self.assertEqual(
            client.get("/api/robots/robot-01/info").json(),
            {
                "robot_id": "robot-01",
                "capabilities": ["leds"],
                "software": software,
            },
        )

    def test_store_migrates_task_status_constraint_for_cancellation(self) -> None:
        path = Path(self.temp_dir.name) / "legacy-tasks.sqlite3"
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute("CREATE TABLE robots (robot_id TEXT PRIMARY KEY)")
            connection.execute("INSERT INTO robots VALUES ('robot-01')")
            connection.execute(
                """
                CREATE TABLE tasks (
                    task_id TEXT PRIMARY KEY,
                    robot_id TEXT NOT NULL REFERENCES robots(robot_id),
                    task_type TEXT NOT NULL,
                    parameters_json TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (
                        status IN ('queued', 'accepted', 'running', 'completed', 'failed')
                    ),
                    progress REAL,
                    message TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                INSERT INTO tasks VALUES (
                    'legacy-task', 'robot-01', 'patrol', '{}', 'queued',
                    NULL, NULL, '2026-01-01T00:00:00+00:00',
                    '2026-01-01T00:00:00+00:00'
                )
                """
            )

        store = ServerStore(path)
        cancelled = store.update_task_status(
            "robot-01", "legacy-task", "cancelled", None, "cancelled by operator"
        )
        self.assertEqual(cancelled["status"], "cancelled")


if __name__ == "__main__":
    unittest.main()
