from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.fake_backend import FakeBackend

ROOT = Path(__file__).resolve().parents[1]


class CliEndToEndTests(unittest.TestCase):
    def setUp(self) -> None:
        if os.name != "posix":
            self.skipTest("CLI daemon tests require Linux/Unix sockets")
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.root = root
        self.backend = FakeBackend().start()
        self.addCleanup(self.backend.stop)
        frpc = root / "fake-frpc"
        frpc.write_text("#!/bin/sh\nexec sleep 300\n", encoding="utf-8")
        frpc.chmod(0o755)
        config_dir = root / "config" / "fireflyfrp"
        config_dir.mkdir(parents=True)
        (config_dir / "client.config.json").write_text(
            json.dumps(
                {
                    "serverUrl": self.backend.url(),
                    "lockServerUrl": True,
                    "frpcPath": str(frpc),
                    "pollIntervalSeconds": 1,
                    "requestTimeoutSeconds": 5,
                    "useSystemProxy": False,
                }
            ),
            encoding="utf-8",
        )
        (root / "runtime").mkdir()
        self.env = os.environ.copy()
        self.env.update(
            {
                "PYTHONPATH": f"{ROOT / 'src'}{os.pathsep}{ROOT}",
                "XDG_CONFIG_HOME": str(root / "config"),
                "XDG_DATA_HOME": str(root / "data"),
                "XDG_RUNTIME_DIR": str(root / "runtime"),
            }
        )
        self.addCleanup(self._stop_daemon)

    def _stop_daemon(self) -> None:
        try:
            self.run_cli("daemon", "--stop", check=False)
        except Exception:  # noqa: BLE001
            pass

    def run_cli(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            [sys.executable, "-m", "fireflyfrp.cli", *args],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if check and result.returncode != 0:
            raise AssertionError(
                f"cli {' '.join(args)} failed ({result.returncode}):\n"
                f"stdout: {result.stdout}\nstderr: {result.stderr}"
            )
        return result

    def test_full_cli_flow(self) -> None:
        result = self.run_cli("version")
        self.assertIn("1.0.0", result.stdout)

        result = self.run_cli("register", "-u", "alice", "--password", "password123")
        self.assertIn("alice", result.stdout)
        self.assertIn("已退出登录", self.run_cli("logout").stdout)

        result = self.run_cli("login", "-u", "alice", "--password", "password123")
        self.assertIn("用户名: alice", result.stdout)

        result = self.run_cli("create", "--type", "tcp", "--name", "web", "-p", "8080")
        self.assertIn("web", result.stdout)
        self.assertEqual(len(self.backend.tunnels), 1)
        self.backend.tunnels[0]["auto_activate"] = True

        result = self.run_cli("start", "web", "--force")
        self.assertIn("在线", result.stdout)
        result = self.run_cli("list")
        self.assertIn("web", result.stdout)
        self.assertIn("在线", result.stdout)

        result = self.run_cli("edit", "web", "--name", "web2", "--local-port", "8081")
        self.assertIn("web2", result.stdout)
        self.assertEqual(self.backend.tunnels[0]["local_port"], 8081)

        result = self.run_cli("stop", "web2")
        self.assertNotIn("在线", result.stdout)

        result = self.run_cli("list", "--json")
        tunnels = json.loads(result.stdout)
        self.assertEqual(tunnels[0]["name"], "web2")
        self.assertFalse(tunnels[0]["local_running"])

        self.run_cli("delete", "web2", "-y")
        self.assertEqual(self.backend.tunnels, [])
        self.run_cli("logout")
        status = json.loads(self.run_cli("status", "--json").stdout)
        self.assertFalse(status["authenticated"])
        self.run_cli("daemon", "--stop")

    def test_wrong_password_error(self) -> None:
        self.backend.add_user("bob", "password123")
        result = self.run_cli(
            "login", "-u", "bob", "--password", "wrong-password", check=False
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("用户名或密码错误", result.stderr)


if __name__ == "__main__":
    unittest.main()
