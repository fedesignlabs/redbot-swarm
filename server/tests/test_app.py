import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from redbot_swarm_server.app import create_app


class ServerApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "server.sqlite3"
        self.client = TestClient(create_app(self.database_path))

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_dashboard_and_health_endpoint(self) -> None:
        dashboard = self.client.get("/")
        health = self.client.get("/healthz")

        self.assertEqual(dashboard.status_code, 200)
        self.assertIn("RedBot Swarm", dashboard.text)
        self.assertEqual(health.json(), {"status": "ok"})

    def test_websocket_authenticates_and_streams_robot_changes(self) -> None:
        app = create_app(self.database_path, auth_token="test-token")
        with TestClient(app) as client:
            with client.websocket_connect("/api/robots/live") as websocket:
                websocket.send_json({"token": "test-token"})
                self.assertEqual(websocket.receive_json(), [])
                client.post(
                    "/api/robots/robot-01/state",
                    headers={"Authorization": "Bearer test-token"},
                    json={"mode": "idle"},
                )
                self.assertEqual(websocket.receive_json()[0]["robot_id"], "robot-01")

    def test_websocket_rejects_wrong_token_and_cross_origin(self) -> None:
        with TestClient(create_app(self.database_path, auth_token="secret")) as client:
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
        app = create_app(self.database_path, stale_after_seconds=0.5)
        with TestClient(app) as client:
            with client.websocket_connect("/api/robots/live") as websocket:
                websocket.send_json({})
                self.assertEqual(websocket.receive_json(), [])
                client.post("/api/robots/robot-01/state", json={"mode": "idle"})
                websocket.send_text("refresh")
                self.assertTrue(websocket.receive_json()[0]["online"])
                self.assertFalse(websocket.receive_json()[0]["online"])

    def test_api_requires_bearer_token_when_configured(self) -> None:
        client = TestClient(
            create_app(
                Path(self.temp_dir.name) / "authenticated.sqlite3",
                auth_token="test-token",
            )
        )

        self.assertEqual(client.get("/").status_code, 200)
        self.assertEqual(client.get("/healthz").status_code, 401)
        self.assertEqual(client.get("/api/robots").status_code, 401)
        self.assertEqual(
            client.get("/api/robots/robot-01/leds").status_code,
            401,
        )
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
        client = TestClient(
            create_app(
                Path(self.temp_dir.name) / "protected-docs.sqlite3",
                auth_token="test-token",
            )
        )

        self.assertEqual(client.get("/docs").status_code, 404)
        self.assertEqual(client.get("/openapi.json").status_code, 404)

    def test_reports_robot_state_and_marks_robot_online(self) -> None:
        report = self.client.post(
            "/api/robots/robot-01/state",
            json={
                "mode": "idle",
                "motion": {"linear_m_s": 0.0},
                "health": {"status": "nominal"},
                "sensors": {
                    "front_range_m": 0.7,
                    "front_range_status": "ok",
                    "bumpers": {
                        "front_pressed": False,
                        "rear_pressed": True,
                    },
                },
            },
        )

        self.assertEqual(report.status_code, 202)
        robot = self.client.get("/api/robots").json()[0]
        self.assertEqual(robot["robot_id"], "robot-01")
        self.assertTrue(robot["online"])
        self.assertEqual(robot["mode"], "idle")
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

    def test_reports_button_state_and_press_count(self) -> None:
        report = self.client.post(
            "/api/robots/robot-01/state",
            json={
                "mode": "idle",
                "motion": {"status": "unknown"},
                "health": {"status": "unknown"},
                "sensors": {
                    "button": {"pressed": False, "press_count": 3},
                },
            },
        )

        self.assertEqual(report.status_code, 202)
        robot = self.client.get("/api/robots").json()[0]
        self.assertEqual(
            robot["sensors"],
            {"button": {"pressed": False, "press_count": 3}},
        )

    def test_robot_state_is_stale_when_heartbeat_expires(self) -> None:
        client = TestClient(
            create_app(
                Path(self.temp_dir.name) / "stale.sqlite3",
                stale_after_seconds=0.0,
            )
        )
        client.post(
            "/api/robots/robot-01/state",
            json={"mode": "idle"},
        )

        robot = client.get("/api/robots").json()[0]

        self.assertFalse(robot["online"])

    def test_task_is_queued_claimed_and_updated_through_completion(self) -> None:
        created = self.client.post(
            "/api/robots/robot-01/tasks",
            json={
                "task_type": "patrol",
                "parameters": {"waypoints": [[0, 0], [1, 0]]},
            },
        )
        self.assertEqual(created.status_code, 201)
        task_id = created.json()["task_id"]
        self.assertEqual(created.json()["status"], "queued")

        next_task = self.client.get(
            "/api/robots/robot-01/tasks/next"
        ).json()["task"]
        self.assertEqual(next_task["task_id"], task_id)

        for status, progress in (
            ("accepted", 0.0),
            ("running", 0.5),
            ("completed", 1.0),
        ):
            updated = self.client.post(
                f"/api/robots/robot-01/tasks/{task_id}/status",
                json={"status": status, "progress": progress},
            )
            self.assertEqual(updated.status_code, 200)

        self.assertIsNone(
            self.client.get(
                "/api/robots/robot-01/tasks/next"
            ).json()["task"]
        )
        robot = self.client.get("/api/robots").json()[0]
        self.assertEqual(robot["latest_task"]["status"], "completed")
        self.assertEqual(robot["latest_task"]["progress"], 1.0)

    def test_led_levels_can_be_set_polled_and_persisted(self) -> None:
        initial = self.client.get("/api/robots/robot-01/leds")
        self.assertEqual(initial.status_code, 200)
        self.assertEqual(initial.json(), {"levels": None})

        levels = {
            "left_a": 255,
            "left_b": 0,
            "right_a": 127,
            "right_b": 42,
        }
        updated = self.client.put(
            "/api/robots/robot-01/leds",
            json=levels,
        )
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.json(), {"levels": levels})
        self.assertEqual(
            self.client.get("/api/robots/robot-01/leds").json(),
            {"levels": levels},
        )
        self.assertEqual(
            self.client.get("/api/robots/robot-02/leds").json(),
            {"levels": None},
        )

        restarted_client = TestClient(create_app(self.database_path))
        self.assertEqual(
            restarted_client.get("/api/robots/robot-01/leds").json(),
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

    def test_invalid_robot_id_is_rejected(self) -> None:
        response = self.client.get("/api/robots/white%20space/tasks/next")

        self.assertEqual(response.status_code, 422)

    def test_blank_task_type_is_rejected(self) -> None:
        response = self.client.post(
            "/api/robots/robot-01/tasks",
            json={"task_type": "   "},
        )

        self.assertEqual(response.status_code, 422)

    def test_state_cannot_claim_a_task_that_is_not_active(self) -> None:
        task = self.client.post(
            "/api/robots/robot-01/tasks",
            json={"task_type": "patrol"},
        ).json()
        response = self.client.post(
            "/api/robots/robot-01/state",
            json={"active_task_id": task["task_id"]},
        )

        self.assertEqual(response.status_code, 409)

    def test_invalid_task_transition_conflicts_and_task_history_persists(self) -> None:
        created = self.client.post(
            "/api/robots/robot-01/tasks",
            json={"task_type": "navigate"},
        )
        task_id = created.json()["task_id"]
        invalid_transition = self.client.post(
            f"/api/robots/robot-01/tasks/{task_id}/status",
            json={"status": "completed"},
        )

        self.assertEqual(invalid_transition.status_code, 409)

        restarted_client = TestClient(create_app(self.database_path))
        tasks = restarted_client.get(
            "/api/robots/robot-01/tasks"
        ).json()
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["status"], "queued")


if __name__ == "__main__":
    unittest.main()
