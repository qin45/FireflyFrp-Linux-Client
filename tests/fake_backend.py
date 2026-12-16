"""A small in-process fake of the FireflyFrp user service for tests."""

from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


class FakeBackend:
    def __init__(self) -> None:
        self.users: dict[str, dict[str, Any]] = {}
        self.sessions: dict[str, str] = {}
        self.tunnels: list[dict[str, Any]] = []
        self.requests: list[tuple[str, str]] = []
        self.kick_errors = False
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    # ---- helpers used by tests ----

    def add_user(
        self,
        username: str = "Qin123",
        password: str = "password123",
        remaining: int = 10**12,
        status: str = "active",
    ) -> None:
        self.users[username] = {
            "password": password,
            "remaining": remaining,
            "status": status,
            "quota": remaining,
            "used": 0,
            "rate": 10,
        }

    def set_remaining(self, username: str, remaining: int) -> None:
        self.users[username]["remaining"] = remaining
        if remaining <= 0:
            self.users[username]["status"] = "exhausted"

    def disable(self, username: str, disabled: bool = True) -> None:
        self.users[username]["status"] = "disabled" if disabled else "active"

    def url(self) -> str:
        assert self._server is not None
        host, port = self._server.server_address
        return f"http://{host}:{port}"

    def start(self) -> "FakeBackend":
        backend = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _send(self, status: int, data: Any = None) -> None:
                body = b"" if data is None else json.dumps(data).encode("utf-8")
                self.send_response(status)
                if data is not None:
                    self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def _json_body(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length") or 0)
                if not length:
                    return {}
                return json.loads(self.rfile.read(length) or b"{}")

            def _user(self) -> tuple[str, dict[str, Any]] | None:
                header = self.headers.get("Authorization") or ""
                token = header[7:].strip() if header.startswith("Bearer ") else ""
                username = backend.sessions.get(token)
                if not username:
                    self._send(401, {"detail": "invalid session"})
                    return None
                user = backend.users[username]
                if user["status"] == "disabled":
                    self._send(403, {"detail": "user is disabled"})
                    return None
                return username, user

            def _public_user(self, username: str) -> dict[str, Any]:
                user = backend.users[username]
                remaining = max(0, user["quota"] - user["used"]) if user["quota"] else 0
                return {
                    "id": 1,
                    "username": username,
                    "traffic_quota_bytes": user["quota"],
                    "traffic_used_bytes": user["used"],
                    "traffic_remaining_bytes": remaining if user["status"] != "exhausted" else 0,
                    "rate_limit_mbps": user["rate"],
                    "status": user["status"],
                    "created_at": "2026-01-01T00:00:00",
                }

            def _user_info(self, username: str) -> dict[str, Any]:
                for tunnel in backend.tunnels:
                    if tunnel.get("auto_activate"):
                        tunnel["active"] = True
                info = self._public_user(username)
                info.update(
                    {
                        "max_tunnels": 10,
                        "max_active_tunnels": 3,
                        "enabled_tunnel_types": ["tcp", "udp", "http", "https"],
                        "tunnels": [dict(t) for t in backend.tunnels if t["username"] == username],
                    }
                )
                return info

            def _tunnel_public(self, tunnel: dict[str, Any]) -> dict[str, Any]:
                return {k: v for k, v in tunnel.items() if k not in ("username", "active")} | {
                    "active": tunnel["active"]
                }

            def do_GET(self) -> None:
                backend.requests.append(("GET", self.path))
                if self.path == "/api/v1/user":
                    auth = self._user()
                    if auth is None:
                        return
                    self._send(200, self._user_info(auth[0]))
                    return
                if self.path == "/api/v1/tunnels":
                    auth = self._user()
                    if auth is None:
                        return
                    self._send(
                        200,
                        [
                            self._tunnel_public(t)
                            for t in backend.tunnels
                            if t["username"] == auth[0]
                        ],
                    )
                    return
                self._send(404, {"detail": "not found"})

            def do_POST(self) -> None:
                backend.requests.append(("POST", self.path))
                body = self._json_body()
                if self.path == "/api/v1/auth/register":
                    username = str(body.get("username") or "")
                    if username in backend.users:
                        self._send(409, {"detail": "username already exists"})
                        return
                    backend.add_user(username, str(body.get("password") or ""))
                    self._send(201, self._public_user(username))
                    return
                if self.path == "/api/v1/auth/login":
                    username = str(body.get("username") or "")
                    user = backend.users.get(username)
                    if not user or user["password"] != body.get("password"):
                        self._send(401, {"detail": "invalid username or password"})
                        return
                    if user["status"] == "disabled":
                        self._send(403, {"detail": "user is disabled"})
                        return
                    token = uuid.uuid4().hex
                    backend.sessions[token] = username
                    expires = datetime.now(timezone.utc) + timedelta(hours=1)
                    self._send(
                        200,
                        {
                            "access_token": token,
                            "token_type": "bearer",
                            "expires_at": expires.strftime("%Y-%m-%dT%H:%M:%S"),
                            "user": self._public_user(username),
                        },
                    )
                    return
                if self.path == "/api/v1/auth/logout":
                    header = self.headers.get("Authorization") or ""
                    token = header[7:].strip() if header.startswith("Bearer ") else ""
                    backend.sessions.pop(token, None)
                    self._send(204, None)
                    return
                if self.path == "/api/v1/auth/password":
                    auth = self._user()
                    if auth is None:
                        return
                    username, user = auth
                    if user["password"] != body.get("old_password"):
                        self._send(400, {"detail": "old password is incorrect"})
                        return
                    user["password"] = body.get("new_password")
                    backend.sessions.clear()
                    self._send(204, None)
                    return
                if self.path == "/api/v1/tunnels":
                    auth = self._user()
                    if auth is None:
                        return
                    tunnel = backend.create_tunnel(
                        auth[0],
                        str(body.get("type") or "tcp"),
                        str(body.get("name") or ""),
                        str(body.get("local_ip") or "127.0.0.1"),
                        int(body.get("local_port") or 22),
                    )
                    self._send(
                        201,
                        {
                            "tunnel": self._tunnel_public(tunnel),
                            "token": tunnel["token"],
                            "frpc_config": backend.frpc_config(tunnel),
                        },
                    )
                    return
                if self.path.startswith("/api/v1/tunnels/") and self.path.endswith("/token"):
                    auth = self._user()
                    if auth is None:
                        return
                    tid = self.path[len("/api/v1/tunnels/") : -len("/token")]
                    tunnel = next(
                        (t for t in backend.tunnels if t["id"] == tid and t["username"] == auth[0]),
                        None,
                    )
                    if not tunnel:
                        self._send(404, {"detail": "tunnel not found"})
                        return
                    tunnel["token"] = uuid.uuid4().hex
                    tunnel["active"] = False
                    self._send(
                        200,
                        {"token": tunnel["token"], "frpc_config": backend.frpc_config(tunnel)},
                    )
                    return
                self._send(404, {"detail": "not found"})

            def do_PATCH(self) -> None:
                backend.requests.append(("PATCH", self.path))
                auth = self._user()
                if auth is None:
                    return
                node = self.path[len("/api/v1/tunnels/") :]
                tunnel = next(
                    (t for t in backend.tunnels if t["id"] == node and t["username"] == auth[0]),
                    None,
                )
                if not tunnel:
                    self._send(404, {"detail": "tunnel not found"})
                    return
                body = self._json_body()
                if not body:
                    self._send(422, {"detail": [{"msg": "at least one field must be provided"}]})
                    return
                endpoint_changed = False
                if "name" in body:
                    tunnel["name"] = str(body["name"])
                if "local_ip" in body and body["local_ip"] != tunnel["local_ip"]:
                    tunnel["local_ip"] = str(body["local_ip"])
                    endpoint_changed = True
                if "local_port" in body and int(body["local_port"]) != tunnel["local_port"]:
                    tunnel["local_port"] = int(body["local_port"])
                    endpoint_changed = True
                config = None
                token = None
                if endpoint_changed:
                    tunnel["token"] = uuid.uuid4().hex
                    token = tunnel["token"]
                    config = backend.frpc_config(tunnel)
                self._send(
                    200,
                    {
                        "tunnel": self._tunnel_public(tunnel),
                        "token": token,
                        "frpc_config": config,
                    },
                )

            def do_DELETE(self) -> None:
                backend.requests.append(("DELETE", self.path))
                auth = self._user()
                if auth is None:
                    return
                tid = self.path[len("/api/v1/tunnels/") :]
                before = len(backend.tunnels)
                backend.tunnels = [
                    t
                    for t in backend.tunnels
                    if not (t["id"] == tid and t["username"] == auth[0])
                ]
                if len(backend.tunnels) == before:
                    self._send(404, {"detail": "tunnel not found"})
                    return
                self._send(204, None)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    def create_tunnel(
        self,
        username: str,
        tunnel_type: str,
        name: str,
        local_ip: str,
        local_port: int,
        active: bool = False,
    ) -> dict[str, Any]:
        tid = uuid.uuid4().hex
        remote_port = 20000 + len(self.tunnels)
        tunnel = {
            "id": tid,
            "username": username,
            "name": name,
            "type": tunnel_type,
            "local_ip": local_ip,
            "local_port": local_port,
            "remote_port": remote_port,
            "subdomain": None,
            "domain": None,
            "public_address": f"frp.test:{remote_port}",
            "status": "inactive",
            "active": active,
            "traffic_in_bytes": 0,
            "traffic_out_bytes": 0,
            "created_at": "2026-01-01T00:00:00",
            "token": uuid.uuid4().hex,
        }
        self.tunnels.append(tunnel)
        return tunnel

    def frpc_config(self, tunnel: dict[str, Any]) -> str:
        return (
            'serverAddr = "frp.test"\n'
            "serverPort = 7000\n"
            f'user = "{tunnel["username"]}"\n'
            f'clientID = "{tunnel["id"]}"\n'
            f'metadatas.token = "{tunnel["token"]}"\n'
            '[[proxies]]\n'
            f'name = "{tunnel["id"]}"\n'
            f'type = "{tunnel["type"]}"\n'
            f'localIP = "{tunnel["local_ip"]}"\n'
            f'localPort = {tunnel["local_port"]}\n'
            f'remotePort = {tunnel["remote_port"]}\n'
        )
