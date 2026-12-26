import os
import unittest
from contextlib import redirect_stderr
from io import StringIO
from unittest.mock import patch

from redbot_swarm_server.cli import _is_loopback_host, main


class ServerCliTests(unittest.TestCase):
    def test_loopback_bind_addresses_are_recognized(self) -> None:
        self.assertTrue(_is_loopback_host("localhost"))
        self.assertTrue(_is_loopback_host("127.0.0.1"))
        self.assertTrue(_is_loopback_host("::1"))
        self.assertFalse(_is_loopback_host("0.0.0.0"))

    # Verifies: SEC-001
    def test_lan_bind_requires_a_long_bearer_token(self) -> None:
        with patch.dict(os.environ, {"REDBOT_SERVER_TOKEN": ""}):
            with redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    main(["--host", "0.0.0.0"])

        self.assertEqual(raised.exception.code, 2)

    def test_lan_bind_starts_when_a_long_token_is_configured(self) -> None:
        with (
            patch.dict(
                os.environ,
                {
                    "REDBOT_SERVER_TOKEN": "x" * 32,
                    "REDBOT_SERVER_DB": "",
                },
            ),
            patch("uvicorn.run") as run_server,
        ):
            result = main(
                [
                    "--host",
                    "0.0.0.0",
                    "--port",
                    "8123",
                    "--database",
                    "server-test.sqlite3",
                ]
            )

        self.assertEqual(result, 0)
        run_server.assert_called_once_with(
            "redbot_swarm_server.app:app",
            host="0.0.0.0",
            port=8123,
        )

    def test_director_robot_is_passed_to_server_and_validated(self) -> None:
        with patch.dict(os.environ, {}, clear=True), patch("uvicorn.run"):
            self.assertEqual(main(["--director-robot", "robot-01"]), 0)
            self.assertEqual(os.environ["REDBOT_DIRECTOR_ROBOT_ID"], "robot-01")
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                main(["--director-robot", "not a robot"])


if __name__ == "__main__":
    unittest.main()
