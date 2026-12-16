from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fireflyfrp import paths
from fireflyfrp.api import ApiError, fallback_message, localize_error
from fireflyfrp.auth_store import AuthSession, AuthStore, SettingsStore
from fireflyfrp.config import ConfigError, _parse, is_valid_server_url
from fireflyfrp.frpc import ensure_login_fail_exit, resolve_frpc_path
from fireflyfrp.config import ClientConfig
from fireflyfrp.tls import (
    CertificateTrustStore,
    fingerprint_from_der,
    normalize_fingerprint,
)


class ConfigTests(unittest.TestCase):
    def test_parse_defaults_and_lock(self):
        config = _parse({"serverUrl": "https://api.example.com/", "lockServerUrl": True}, "x")
        self.assertEqual(config.server_url, "https://api.example.com")
        self.assertTrue(config.lock_server_url)
        self.assertFalse(config.is_server_url_visible)
        self.assertEqual(config.effective_server_url("http://other"), "https://api.example.com")

    def test_lock_requires_server_url(self):
        with self.assertRaises(ConfigError):
            _parse({"lockServerUrl": True}, "x")
        with self.assertRaises(ConfigError):
            _parse({"lockServerUrl": True, "serverUrl": "ftp://x"}, "x")

    def test_valid_urls(self):
        self.assertTrue(is_valid_server_url("https://a.example.com"))
        self.assertTrue(is_valid_server_url("http://127.0.0.1:8080"))
        self.assertFalse(is_valid_server_url("example.com"))
        self.assertFalse(is_valid_server_url("ftp://example.com"))

    def test_poll_interval_clamped(self):
        config = _parse({"pollIntervalSeconds": 0, "requestTimeoutSeconds": 0}, "x")
        self.assertEqual(config.poll_interval_seconds, 3)
        self.assertEqual(config.request_timeout_seconds, 10)


class ErrorLocalizationTests(unittest.TestCase):
    def test_known_messages(self):
        self.assertEqual(localize_error("invalid username or password", 401), "用户名或密码错误")
        self.assertEqual(localize_error("user is disabled", 403), "账号已被禁用，请联系管理员")
        self.assertEqual(localize_error("tunnel not found", 404), "隧道不存在")
        self.assertEqual(
            localize_error("at most 10 tunnels per user", 409),
            "每个用户最多创建 10 条隧道",
        )
        self.assertEqual(localize_error("中文提示", 400), "中文提示")

    def test_unknown_falls_back(self):
        self.assertEqual(localize_error("weird english", 500), fallback_message(500))
        self.assertEqual(localize_error(None, 404), "请求的资源不存在")


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)

    def test_auth_store_roundtrip_and_permissions(self):
        session = AuthSession(
            server_url="https://api.example.com",
            username="alice",
            token="tok",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        )
        store = AuthStore(
            "https://api.example.com/", "alice", self.dir / "auth.json"
        )
        store.save(session)
        mode = stat.S_IMODE(os.stat(self.dir / "auth.json").st_mode)
        self.assertEqual(mode, 0o600)
        loaded = store.load()
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.token, "tok")
        self.assertFalse(loaded.is_expired())
        store.clear()
        self.assertIsNone(store.load())

    def test_auth_store_rejects_mismatched_account(self):
        session = AuthSession(
            server_url="https://api.example.com",
            username="alice",
            token="tok",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        )
        path = self.dir / "auth.json"
        AuthStore("https://api.example.com", "alice", path).save(session)
        other = AuthStore("https://api.example.com", "bob", path)
        self.assertIsNone(other.load())

    def test_expired_session(self):
        session = AuthSession(
            server_url="https://a",
            username="u",
            token="t",
            expires_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        self.assertTrue(session.is_expired())

    def test_settings_theme(self):
        store = SettingsStore(self.dir / "settings.json")
        store.load()
        self.assertEqual(store.settings.theme, "system")
        store.settings.theme = "dark"
        store.settings.last_username = "u"
        store.save()
        again = SettingsStore(self.dir / "settings.json")
        again.load()
        self.assertEqual(again.settings.theme, "dark")
        self.assertEqual(again.settings.last_username, "u")
        (self.dir / "settings.json").write_text('{"Theme": "bogus"}', encoding="utf-8")
        third = SettingsStore(self.dir / "settings.json")
        third.load()
        self.assertEqual(third.settings.theme, "system")

    def test_account_key_stable(self):
        self.assertEqual(
            paths.account_key("https://a/", "Alice"), paths.account_key("https://a", "alice")
        )


class TlsTests(unittest.TestCase):
    def test_normalize_fingerprint(self):
        hex_value = "A" * 64
        formatted = ":".join(hex_value[i : i + 2] for i in range(0, 64, 2))
        self.assertEqual(normalize_fingerprint(f"sha256:{formatted}"), hex_value)
        self.assertEqual(normalize_fingerprint(hex_value.lower()), hex_value)
        self.assertIsNone(normalize_fingerprint("not-a-fingerprint"))

    def test_trust_fingerprint_persists(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "trusted.json"
            config = ClientConfig(trusted_certificates=["sha256:" + "B" * 64])
            store = CertificateTrustStore(config, path=path)
            self.assertTrue(store.is_trusted("B" * 64))
            store.trust_fingerprint("C" * 64)
            again = CertificateTrustStore(ClientConfig(), path=path)
            self.assertTrue(again.is_trusted("C" * 64))
            # Config-provided trust applies to config-based stores, not persisted.
            self.assertFalse(again.is_trusted("B" * 64))

    def test_fingerprint_from_der(self):
        self.assertEqual(len(fingerprint_from_der(b"abc")), 64)


class FrpcConfigTests(unittest.TestCase):
    def test_login_fail_exit_inserted_before_proxies(self):
        config = 'serverAddr = "a"\n\n[[proxies]]\nname = "x"\n'
        result = ensure_login_fail_exit(config)
        self.assertIn('serverAddr = "a"\n\nloginFailExit = true\n\n[[proxies]]', result)

    def test_login_fail_exit_not_duplicated(self):
        config = "loginFailExit = false\n[[proxies]]\n"
        self.assertEqual(ensure_login_fail_exit(config), config)

    def test_resolve_frpc_path_prefers_config(self):
        with tempfile.TemporaryDirectory() as temp:
            binary = Path(temp) / "frpc"
            binary.write_text("#!/bin/sh\n", encoding="utf-8")
            config = ClientConfig(frpc_path=str(binary), source=str(Path(temp) / "c.json"))
            self.assertEqual(resolve_frpc_path(config), binary)


class ExitNoticeTests(unittest.TestCase):
    def test_login_rejection_messages(self):
        from fireflyfrp.daemon import friendly_exit_notice

        tail = (
            "login to the server failed: invalid tunnel token. "
            "With loginFailExit enabled, no additional retries will be attempted"
        )
        self.assertEqual(friendly_exit_notice("prefix\n" + tail), "")
        self.assertIn(
            "流量已耗尽",
            friendly_exit_notice("login to the server failed: traffic exhausted. With loginFailExit enabled"),
        )
        self.assertIn(
            "账号已被禁用",
            friendly_exit_notice("login to the server failed: user is disabled"),
        )
        self.assertEqual(
            friendly_exit_notice("frpc 正常关闭"), None
        )


class ApiErrorTests(unittest.TestCase):
    def test_api_error_str(self):
        exc = ApiError(401, "登录已失效，请重新登录")
        self.assertEqual(str(exc), "登录已失效，请重新登录")
        self.assertEqual(exc.status_code, 401)


if __name__ == "__main__":
    unittest.main()
