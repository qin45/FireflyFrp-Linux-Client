from __future__ import annotations

import json
import os
import stat
import tempfile
import threading
import time
import unittest
from pathlib import Path

from fireflyfrp import paths
from fireflyfrp.api import ApiError
from fireflyfrp.daemon import Daemon, DaemonError
from fireflyfrp.daemon_client import DaemonClient, DaemonClientError
from fireflyfrp.auth_store import AuthStore
from tests.fake_backend import FakeBackend


class DaemonTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.root = root
        self.env = {
            "XDG_CONFIG_HOME": str(root / "config"),
            "XDG_DATA_HOME": str(root / "data"),
            "XDG_RUNTIME_DIR": str(root / "runtime"),
        }
        for key, value in self.env.items():
            os.environ[key] = value
        (root / "runtime").mkdir(parents=True)
        self.backend = FakeBackend().start()
        self.addCleanup(self.backend.stop)
        self.backend.add_user("Qin123", "password123")
        self.frpc = root / "fake-frpc"
        self.frpc.write_text("#!/bin/sh\nexec sleep 300\n", encoding="utf-8")
        self.frpc.chmod(0o755)
        self.config_path = root / "client.config.json"
        self.config_path.write_text(
            json.dumps(
                {
                    "serverUrl": self.backend.url(),
                    "lockServerUrl": True,
                    "frpcPath": str(self.frpc),
                    "pollIntervalSeconds": 1,
                    "requestTimeoutSeconds": 5,
                    "useSystemProxy": False,
                }
            ),
            encoding="utf-8",
        )

    def make_daemon(self) -> Daemon:
        daemon = Daemon(self.config_path, start_poll=False)
        self.addCleanup(daemon.shutdown)
        return daemon


class DaemonFlowTests(DaemonTestBase):
    def test_login_create_start_stop_edit_delete(self):
        daemon = self.make_daemon()
        status = daemon.status()
        self.assertFalse(status["authenticated"])

        status = daemon.login(None, "Qin123", "password123", remember=True)
        self.assertTrue(status["authenticated"])
        self.assertEqual(status["username"], "Qin123")
        self.assertEqual(status["config"]["server_url"], self.backend.url())
        auth_path = paths.auth_file(self.backend.url(), "Qin123")
        self.assertTrue(auth_path.is_file())
        self.assertEqual(stat.S_IMODE(auth_path.stat().st_mode), 0o600)

        status = daemon.create("tcp", "mc", "127.0.0.1", 25565)
        tunnel = status["tunnels"][0]
        tid = tunnel["id"]
        self.assertEqual(tunnel["name"], "mc")
        self.assertEqual(tunnel["status_kind"], "closed")
        self.assertIsNotNone(daemon.tunnel_configs.load(tid))

        # Start with stored config: backend flips active once polled.
        self.backend.tunnels[0]["auto_activate"] = True
        status = daemon.start("mc")
        tunnel = status["tunnels"][0]
        self.assertEqual(tunnel["status_kind"], "online")
        self.assertTrue(daemon.frpc.is_running(tid))

        # Edit while running: endpoint change stops, rotates and restarts.
        self.backend.tunnels[0]["auto_activate"] = False
        status = daemon.edit("mc", name="mc2", local_ip="10.0.0.5", local_port=25566)
        tunnel = status["tunnels"][0]
        self.assertEqual(tunnel["name"], "mc2")
        self.assertEqual(tunnel["local_ip"], "10.0.0.5")
        self.assertEqual(tunnel["local_port"], 25566)
        stored = daemon.tunnel_configs.load(tid)
        self.assertIn('localIP = "10.0.0.5"', stored or "")
        self.assertIn("localPort = 25566", stored or "")

        status = daemon.stop("mc2")
        self.assertFalse(daemon.frpc.is_running(tid))
        self.assertFalse(status["tunnels"][0]["local_running"])

        # Name-only edit keeps the token.
        before = daemon.tunnel_configs.load(tid)
        daemon.edit(tid, name="renamed")
        self.assertEqual(daemon.tunnel_configs.load(tid), before)

        status = daemon.delete("renamed")
        self.assertEqual(status["tunnels"], [])
        self.assertIsNone(daemon.tunnel_configs.load(tid))

    def test_start_requires_confirmation_when_no_local_config(self):
        daemon = self.make_daemon()
        daemon.login(None, "Qin123", "password123")
        daemon.create("tcp", "mc", "127.0.0.1", 25565)
        tid = daemon.status()["tunnels"][0]["id"]
        daemon.tunnel_configs.delete(tid)

        with self.assertRaises(DaemonError) as ctx:
            daemon.start("mc")
        self.assertEqual(ctx.exception.code, "confirmation_required")

        self.backend.tunnels[0]["auto_activate"] = True
        status = daemon.start("mc", force=True)
        self.assertEqual(status["tunnels"][0]["status_kind"], "online")
        self.assertIsNotNone(daemon.tunnel_configs.load(tid))
        daemon.stop("mc")

    def _install_token_checking_frpc(self, stale_delay: float = 0.0) -> None:
        """假 frpc：配置里仍是 stale-token 时模拟登录被拒并退出，否则保持运行。"""
        script = self.root / "fake-frpc-token"
        delay = f"sleep {stale_delay}\n" if stale_delay > 0 else ""
        script.write_text(
            "#!/bin/sh\n"
            'if grep -q "stale-token" "$2"; then\n'
            + delay
            + '  echo "connect to server error: invalid tunnel token"\n'
            '  echo "login to the server failed: invalid tunnel token. With loginFailExit enabled, no additional retries will be attempted"\n'
            "  exit 1\n"
            "fi\n"
            "exec sleep 300\n",
            encoding="utf-8",
        )
        script.chmod(0o755)
        config = json.loads(self.config_path.read_text(encoding="utf-8"))
        config["frpcPath"] = str(script)
        self.config_path.write_text(json.dumps(config), encoding="utf-8")

    def _write_stale_config(self, daemon: Daemon, tid: str) -> None:
        stored = daemon.tunnel_configs.load(tid)
        assert stored is not None
        token = self.backend.tunnels[0]["token"]
        daemon.tunnel_configs.save(tid, stored.replace(token, "stale-token"))

    def test_stale_local_token_is_refreshed_automatically(self):
        self._install_token_checking_frpc()
        daemon = self.make_daemon()
        daemon.login(None, "Qin123", "password123")
        daemon.create("tcp", "mc", "127.0.0.1", 25565)
        tid = daemon.status()["tunnels"][0]["id"]
        self._write_stale_config(daemon, tid)
        self.backend.tunnels[0]["auto_activate"] = False
        stale_token = self.backend.tunnels[0]["token"]

        def activate_after_rotation() -> None:
            # 服务端轮换令牌（另一台设备的新令牌已生效）后才把隧道标记为在线
            deadline = time.time() + 8
            while time.time() < deadline:
                if self.backend.tunnels[0]["token"] != stale_token:
                    self.backend.tunnels[0]["auto_activate"] = True
                    return
                time.sleep(0.02)

        threading.Thread(target=activate_after_rotation, daemon=True).start()
        rotates_before = sum(
            1 for m, path in self.backend.requests
            if m == "POST" and path == f"/api/v1/tunnels/{tid}/token"
        )

        status = daemon.start("mc")
        tunnel = status["tunnels"][0]
        self.assertEqual(tunnel["status_kind"], "online")
        self.assertTrue(daemon.frpc.is_running(tid))
        stored = daemon.tunnel_configs.load(tid) or ""
        self.assertNotIn("stale-token", stored)
        self.assertIn(self.backend.tunnels[0]["token"], stored)
        rotates_after = sum(
            1 for m, path in self.backend.requests
            if m == "POST" and path == f"/api/v1/tunnels/{tid}/token"
        )
        self.assertEqual(rotates_after, rotates_before + 1)
        daemon.stop("mc")

    def test_stale_token_with_other_client_asks_confirmation(self):
        self._install_token_checking_frpc(stale_delay=0.3)
        daemon = self.make_daemon()
        daemon.login(None, "Qin123", "password123")
        daemon.create("tcp", "mc", "127.0.0.1", 25565)
        tid = daemon.status()["tunnels"][0]["id"]
        self._write_stale_config(daemon, tid)
        self.backend.tunnels[0]["auto_activate"] = False

        def other_client_goes_online() -> None:
            # 本机 frpc 用旧令牌启动期间，另一个客户端接管了该隧道
            time.sleep(0.35)
            self.backend.tunnels[0]["active"] = True

        threading.Thread(target=other_client_goes_online, daemon=True).start()
        with self.assertRaises(DaemonError) as ctx:
            daemon.start("mc")
        self.assertEqual(ctx.exception.code, "confirmation_required")
        self.assertFalse(daemon.frpc.is_running(tid))
        self.assertFalse(
            any(
                m == "POST" and path == f"/api/v1/tunnels/{tid}/token"
                for m, path in self.backend.requests
            )
        )

        # 确认接管后强制轮换令牌并成功启动
        self.backend.tunnels[0]["auto_activate"] = True
        status = daemon.start("mc", force=True)
        self.assertEqual(status["tunnels"][0]["status_kind"], "online")
        daemon.stop("mc")

    def test_frpc_exit_refreshes_status(self):
        # Simulate an external kick/takeover: frpc exits after a short time and
        # the backend marks the tunnel inactive.
        exiting = self.root / "fake-frpc-exit"
        exiting.write_text("#!/bin/sh\nsleep 2\nexit 0\n", encoding="utf-8")
        exiting.chmod(0o755)
        config = json.loads(self.config_path.read_text(encoding="utf-8"))
        config["frpcPath"] = str(exiting)
        self.config_path.write_text(json.dumps(config), encoding="utf-8")
        daemon = self.make_daemon()
        daemon.login(None, "Qin123", "password123")
        daemon.create("tcp", "mc", "127.0.0.1", 25565)
        self.backend.tunnels[0]["auto_activate"] = True
        status = daemon.start("mc")
        self.assertEqual(status["tunnels"][0]["status_kind"], "online")
        # External takeover: backend rotates the token and clears active.
        self.backend.tunnels[0]["auto_activate"] = False
        self.backend.tunnels[0]["active"] = False
        deadline = time.time() + 8
        tunnel = None
        while time.time() < deadline:
            tunnel = daemon.status()["tunnels"][0]
            if not tunnel["local_running"] and tunnel["status_kind"] == "closed":
                break
            time.sleep(0.1)
        self.assertFalse(tunnel["local_running"])
        self.assertEqual(tunnel["status_kind"], "closed")

    def test_no_traffic_blocks_start(self):
        self.backend.set_remaining("Qin123", 0)
        daemon = self.make_daemon()
        daemon.login(None, "Qin123", "password123")
        # Login's refresh already marks exhausted; create needs traffic? create works.
        daemon.create("tcp", "mc", "127.0.0.1", 25565)
        with self.assertRaises(DaemonError) as ctx:
            daemon.start("mc")
        self.assertEqual(ctx.exception.code, "traffic")

    def test_quota_exhaustion_stops_tunnels(self):
        daemon = self.make_daemon()
        daemon.login(None, "Qin123", "password123")
        daemon.create("tcp", "mc", "127.0.0.1", 25565)
        tid = daemon.status()["tunnels"][0]["id"]
        self.backend.tunnels[0]["auto_activate"] = True
        daemon.start("mc")
        self.assertTrue(daemon.frpc.is_running(tid))

        self.backend.set_remaining("Qin123", 0)
        daemon.refresh_user()
        status = daemon.status()
        self.assertFalse(daemon.frpc.is_running(tid))
        tunnel = status["tunnels"][0]
        self.assertEqual(tunnel["status_kind"], "exhausted")
        self.assertIn("流量已耗尽", tunnel["error"])
        self.assertEqual(status["event"]["type"], "traffic_exhausted")

        self.backend.set_remaining("Qin123", 10**9)
        self.backend.users["Qin123"]["status"] = "active"
        daemon.refresh_user()
        status = daemon.status()
        self.assertNotEqual(status["tunnels"][0]["status_kind"], "exhausted")

    def test_disabled_account_logs_out_and_stops_tunnels(self):
        daemon = self.make_daemon()
        daemon.login(None, "Qin123", "password123", remember=True)
        daemon.create("tcp", "mc", "127.0.0.1", 25565)
        self.backend.tunnels[0]["auto_activate"] = True
        daemon.start("mc")
        self.assertTrue(daemon.frpc.is_running(daemon.status()["tunnels"][0]["id"]))

        self.backend.disable("Qin123")
        with self.assertRaises(ApiError) as ctx:
            daemon.refresh_user()
        self.assertEqual(ctx.exception.status_code, 403)
        status = daemon.status()
        self.assertFalse(status["authenticated"])
        self.assertEqual(status["event"]["type"], "account_disabled")
        self.assertEqual(status["event"]["message"], "账号已被禁用，请联系管理员。")
        self.assertFalse(paths.auth_file(self.backend.url(), "Qin123").is_file())

    def test_session_restore_and_logout(self):
        daemon = self.make_daemon()
        daemon.login(None, "Qin123", "password123", remember=True)
        daemon.shutdown()

        second = self.make_daemon()
        second._restore_session()
        self.assertTrue(second.status()["authenticated"])
        self.assertEqual(second.status()["username"], "Qin123")

        second.logout()
        self.assertFalse(second.status()["authenticated"])
        self.assertFalse(paths.auth_file(self.backend.url(), "Qin123").is_file())

        third = self.make_daemon()
        third._restore_session()
        self.assertFalse(third.status()["authenticated"])

    def test_change_password_logs_out(self):
        daemon = self.make_daemon()
        daemon.login(None, "Qin123", "password123")
        with self.assertRaises(DaemonError) as ctx:
            daemon.change_password("wrong-password", "new-password123")
        self.assertEqual(ctx.exception.message, "原密码不正确")
        result = daemon.change_password("password123", "new-password123")
        self.assertFalse(result["authenticated"])
        self.assertEqual(result["event"]["type"], "password_changed")
        daemon.login(None, "Qin123", "new-password123")
        self.assertTrue(daemon.status()["authenticated"])

    def test_register_creates_account(self):
        daemon = self.make_daemon()
        status = daemon.register(None, "newuser", "password123")
        self.assertTrue(status["authenticated"])
        self.assertEqual(status["username"], "newuser")
        with self.assertRaises(ApiError) as ctx:
            daemon.register(None, "newuser", "password123")
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(ctx.exception.message, "用户名已存在")


class DaemonSocketTests(DaemonTestBase):
    def test_socket_protocol_and_client(self):
        daemon = self.make_daemon()
        thread = threading.Thread(target=daemon.run, daemon=True)
        thread.start()
        socket_path = paths.socket_path()
        deadline = time.time() + 5
        while not socket_path.exists() and time.time() < deadline:
            time.sleep(0.05)
        self.assertTrue(socket_path.exists())

        client = DaemonClient(socket_path)
        self.assertTrue(client.request("ping")["pong"])
        status = client.request("status")
        self.assertFalse(status["authenticated"])
        self.assertEqual(status["config"]["server_url"], self.backend.url())

        status = client.request(
            "login",
            {"username": "Qin123", "password": "password123", "remember": True},
        )
        self.assertTrue(status["authenticated"])
        self.assertEqual(status["version"], "1.0.0")

        with self.assertRaises(DaemonClientError) as ctx:
            client.request("login", {"username": "Qin123", "password": "wrong", "remember": False})
        self.assertEqual(ctx.exception.code, "http_401")
        self.assertEqual(ctx.exception.message, "用户名或密码错误")

        client.request("shutdown")
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())


if __name__ == "__main__":
    unittest.main()
