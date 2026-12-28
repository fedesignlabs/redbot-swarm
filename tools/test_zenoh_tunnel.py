"""Linux integration test using an isolated SSH daemon and runtime systemd unit."""

import os
import pwd
import shutil
import signal
import socket
import socketserver
import subprocess
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class EchoHandler(socketserver.StreamRequestHandler):
    def handle(self):
        if self.rfile.readline() == b"probe\n":
            self.wfile.write(b"redbot-tunnel\n")


class SupervisedTunnelTests(unittest.TestCase):
    def setUp(self):
        if os.geteuid() != 0 or not Path("/run/systemd/system").is_dir():
            self.fail("requires root and a running Linux systemd manager")
        self.sshd_binary = shutil.which("sshd")
        if self.sshd_binary is None:
            self.fail("openssh-server is required")
        self.user = pwd.getpwnam(os.environ.get("SUDO_USER", "root"))
        self.temp = tempfile.TemporaryDirectory(
            prefix="redbot-tunnel-test-", dir="/run"
        )
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.base.chmod(0o755)
        self.echo = socketserver.ThreadingTCPServer(("127.0.0.1", 0), EchoHandler)
        self.echo.daemon_threads = True
        self.addCleanup(self.echo.server_close)
        threading.Thread(target=self.echo.serve_forever, daemon=True).start()
        self.addCleanup(self.echo.shutdown)
        self.ssh_port = self.free_port()
        self.local_port = self.free_port()
        while self.local_port == self.ssh_port:
            self.local_port = self.free_port()
        self.key = self.base / "client-key"
        self.host_key = self.base / "host-key"
        for key in (self.key, self.host_key):
            subprocess.run(
                ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
                check=True,
            )
        os.chown(self.key, self.user.pw_uid, self.user.pw_gid)
        self.key.chmod(0o600)
        echo_port = self.echo.server_address[1]
        authorized = self.base / "authorized_keys"
        authorized.write_text(
            f'restrict,port-forwarding,permitopen="127.0.0.1:{echo_port}",'
            f'command="/bin/false" {Path(str(self.key) + ".pub").read_text()}'
        )
        authorized.chmod(0o644)
        self.known_hosts = self.base / "known_hosts"
        self.known_hosts.write_text("")
        self.known_hosts.chmod(0o644)
        self.sshd_config = self.base / "sshd_config"
        self.sshd_config.write_text(
            f"Port {self.ssh_port}\nListenAddress 127.0.0.1\n"
            f"HostKey {self.host_key}\nPidFile {self.base / 'sshd.pid'}\n"
            f"AuthorizedKeysFile {authorized}\nAllowUsers {self.user.pw_name}\n"
            "PasswordAuthentication no\nKbdInteractiveAuthentication no\n"
            "PubkeyAuthentication yes\nUsePAM yes\nStrictModes yes\n"
            "PermitRootLogin prohibit-password\nLogLevel ERROR\n"
        )
        subprocess.run(
            [self.sshd_binary, "-t", "-f", str(self.sshd_config)], check=True
        )
        client = (ROOT / "config/zenoh-ssh.example.conf").read_text()
        for original, replacement in (
            ("HostName server-host", f"HostName 127.0.0.1\n    Port {self.ssh_port}"),
            ("User pfarkas", f"User {self.user.pw_name}"),
            ("IdentityFile ~/.ssh/redbot_zenoh_tunnel", f"IdentityFile {self.key}"),
            (
                "UserKnownHostsFile ~/.ssh/known_hosts",
                f"UserKnownHostsFile {self.known_hosts}",
            ),
            (
                "127.0.0.1:7447 127.0.0.1:7447",
                f"127.0.0.1:{self.local_port} 127.0.0.1:{echo_port}",
            ),
        ):
            if original not in client:
                self.fail("Production SSH configuration changed; update the fixture")
            client = client.replace(original, replacement)
        client_path = self.base / "client.conf"
        client_path.write_text(client)
        client_path.chmod(0o644)
        name = "redbot-test-zenoh-tunnel-" + uuid.uuid4().hex
        self.unit = f"{name}@{self.user.pw_name}.service"
        unit_path = Path("/run/systemd/system") / f"{name}@.service"
        self.addCleanup(self.remove_unit, unit_path)
        unit = (ROOT / "deploy/systemd/redbot-zenoh-tunnel@.service").read_text()
        unit_path.write_text(
            unit.replace("/etc/redbot-swarm/zenoh-ssh-%i.conf", str(client_path))
        )
        subprocess.run(["systemctl", "daemon-reload"], check=True)
        subprocess.run(["systemctl", "enable", "--runtime", self.unit], check=True)
        subprocess.run(["systemctl", "is-enabled", self.unit], check=True)
        self.sshd = None
        self.sshd_log = (self.base / "sshd.log").open("wb")
        self.addCleanup(self.sshd_log.close)
        self.addCleanup(self.stop_sshd)
        self.addCleanup(subprocess.run, ["systemctl", "stop", self.unit], check=True)

    def remove_unit(self, path):
        subprocess.run(["systemctl", "disable", "--runtime", self.unit], check=True)
        if path.exists():
            path.unlink()
        subprocess.run(["systemctl", "daemon-reload"], check=True)

    @staticmethod
    def free_port():
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]

    def restarts(self):
        return int(
            subprocess.check_output(
                ["systemctl", "show", self.unit, "--property=NRestarts", "--value"],
                text=True,
            ).strip()
        )

    def wait_for(self, predicate, timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.2)
        logs = subprocess.check_output(
            ["journalctl", "-u", self.unit, "-n", "30", "--no-pager"], text=True
        )
        self.fail("Tunnel did not recover before deadline:\n" + logs)

    def forwarded(self):
        try:
            with socket.create_connection(
                ("127.0.0.1", self.local_port), timeout=1
            ) as sock:
                sock.sendall(b"probe\n")
                with sock.makefile("rb") as stream:
                    return stream.readline() == b"redbot-tunnel\n"
        except (ConnectionError, TimeoutError):
            return False

    def stop_sshd(self):
        if self.sshd is not None and self.sshd.poll() is None:
            self.sshd.terminate()
            self.sshd.wait(timeout=10)

    # Verifies: COM-007
    def test_boot_retry_host_verification_and_connection_recovery(self):
        subprocess.run(["systemctl", "start", self.unit], check=True)
        self.wait_for(lambda: self.restarts() >= 1)
        before = self.restarts()
        self.sshd = subprocess.Popen(
            [self.sshd_binary, "-D", "-e", "-f", str(self.sshd_config)],
            stdout=self.sshd_log,
            stderr=subprocess.STDOUT,
        )
        self.wait_for(lambda: self.restarts() >= before + 2)
        self.assertFalse(self.forwarded(), "Unknown host key must block the tunnel")
        self.known_hosts.write_text(
            f"[127.0.0.1]:{self.ssh_port} {Path(str(self.host_key) + '.pub').read_text()}"
        )
        self.wait_for(self.forwarded)
        listeners = subprocess.check_output(
            ["ss", "-H", "-ltn", f"sport = :{self.local_port}"], text=True
        ).splitlines()
        self.assertEqual(
            [line.split()[3] for line in listeners], [f"127.0.0.1:{self.local_port}"]
        )
        before = self.restarts()
        children = subprocess.check_output(
            ["ps", "--ppid", str(self.sshd.pid), "-o", "pid="], text=True
        ).split()
        self.assertTrue(children, "Expected an isolated SSH connection process")
        interrupted_at = time.monotonic()
        for child in children:
            os.kill(int(child), signal.SIGTERM)
        self.wait_for(lambda: self.restarts() > before and self.forwarded())
        self.assertGreaterEqual(time.monotonic() - interrupted_at, 4.5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
