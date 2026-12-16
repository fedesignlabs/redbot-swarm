import sqlite3
import tempfile
import unittest
from contextlib import closing
from importlib.metadata import version
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from redbot_swarm_server.app import create_app
from redbot_swarm_server.store import (
    InvalidTaskTransitionError,
    UnknownActiveTaskError,
)


class ServerApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "server.sqlite3"
        def make_bus(store, endpoint):
            bus = Mock()
            bus.set_led_levels.side_effect = store.set_led_levels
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
            with TestClient(create_app(
                self.database_path, director_robot_id="robot-01"
            )) as client:
                factory.assert_called_once_with(
                    "robot-01", "tcp/127.0.0.1:7447",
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

    def test_api_requires_bearer_token_when_configured(self) -> None:
        client = self.make_client(
            Path(self.temp_dir.name) / "authenticated.sqlite3",
            auth_token="test-token",
        )
        self.assertEqual(client.get("/").status_code, 200)
        self.assertEqual(client.get("/healthz").status_code, 401)
        self.assertEqual(client.get("/api/robots").status_code, 401)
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

    def test_authenticated_dashboard_assets_remain_local_and_private_data_is_gated(self) -> None:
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
        self.assertEqual([task["task_id"] for task in tasks], [created.json()["task_id"]])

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
        self.assertEqual(client.get("/api/robots/robot-01/info").json(), {
            "robot_id": "robot-01", "capabilities": ["leds"], "software": software,
        })


if __name__ == "__main__":
    unittest.main()
