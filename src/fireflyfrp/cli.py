from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from pathlib import Path
from typing import Any, Callable

from . import __version__, paths
from .daemon import format_bytes, serve_daemon
from .daemon_client import DaemonClient, DaemonClientError


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _confirm(question: str) -> bool:
    if not sys.stdin.isatty():
        return False
    try:
        answer = input(f"{question} [y/N] ").strip().lower()
    except EOFError:
        return False
    return answer in ("y", "yes")


def _prompt(message: str) -> str:
    try:
        return input(message).strip()
    except EOFError:
        return ""


def _read_password(prompt: str) -> str:
    if sys.stdin.isatty():
        return getpass.getpass(prompt)
    return sys.stdin.readline().rstrip("\n")


def _read_secret_input(explicit: str | None, prompt: str) -> str:
    if explicit is not None:
        return explicit
    return _read_password(prompt)


def _call(
    client: DaemonClient,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    allow_prompt: bool = True,
) -> Any:
    """Call the daemon and handle certificate / confirmation prompts."""
    params = dict(params or {})
    while True:
        try:
            return client.request(method, params)
        except DaemonClientError as exc:
            if exc.code == "certificate_untrusted" and allow_prompt:
                data = exc.data or {}
                print("服务器证书不受信任：", file=sys.stderr)
                print(f"  主机: {data.get('host', '')}", file=sys.stderr)
                if data.get("subject"):
                    print(f"  主题: {data['subject']}", file=sys.stderr)
                if data.get("issuer"):
                    print(f"  颁发者: {data['issuer']}", file=sys.stderr)
                if data.get("not_before") or data.get("not_after"):
                    print(
                        f"  有效期: {data.get('not_before', '')} 至 {data.get('not_after', '')}",
                        file=sys.stderr,
                    )
                if data.get("sha256"):
                    print(f"  SHA-256: {data['sha256']}", file=sys.stderr)
                if data.get("error"):
                    print(f"  问题: {data['error']}", file=sys.stderr)
                if _confirm("是否信任此证书并继续？"):
                    client.request("trust_cert", {"fingerprint": data.get("sha256", "")})
                    continue
                raise DaemonClientError(
                    "certificate_rejected", "已取消连接：服务器证书不受信任。"
                ) from exc
            if exc.code == "confirmation_required" and allow_prompt:
                message = (exc.data or {}).get("message") or exc.message
                if _confirm(message + " 是否继续？"):
                    params["force"] = True
                    continue
                raise DaemonClientError("cancelled", "已取消操作。") from exc
            if exc.code == "confirmation_required":
                raise DaemonClientError("cancelled", "需要确认才能继续。") from exc
            raise


def _print_status(status: dict[str, Any], as_json: bool) -> None:
    if as_json:
        _print_json(status)
        return
    event = status.get("event")
    if event and event.get("message"):
        print(f"提示：{event['message']}")
    if not status.get("authenticated"):
        print("未登录")
        return
    user = status.get("user") or {}
    print(f"用户名: {status.get('username', '')}")
    print(f"服务端: {status.get('server_url', '')}")
    print(
        f"剩余流量: {format_bytes(int(user.get('traffic_remaining_bytes') or 0))}"
        f"（已用 {format_bytes(int(user.get('traffic_used_bytes') or 0))}"
        f" / 总配额 {format_bytes(int(user.get('traffic_quota_bytes') or 0))}）"
    )
    rate = int(user.get("rate_limit_mbps") or 0)
    print(f"限速: {f'{rate} Mbps' if rate > 0 else '不限速'}")
    print(f"并发上限: {user.get('max_active_tunnels', 0)} 条")
    if status.get("connection_error"):
        print(f"连接中断: {status['connection_error']}")
    tunnels = status.get("tunnels") or []
    if not tunnels:
        print("暂无隧道")
        return
    _print_tunnels(tunnels)


def _print_tunnels(tunnels: list[dict[str, Any]]) -> None:
    headers = ["名称", "ID", "类型", "状态", "本地目标", "映射地址", "流量"]
    rows: list[list[str]] = []
    for t in tunnels:
        traffic = int(t.get("traffic_in_bytes") or 0) + int(t.get("traffic_out_bytes") or 0)
        rows.append(
            [
                str(t.get("name") or ""),
                str(t.get("id") or ""),
                str(t.get("type") or "").upper(),
                str(t.get("status_label") or ""),
                str(t.get("local_target") or ""),
                str(t.get("public_address") or "-") if t.get("active") else "-",
                format_bytes(traffic),
            ]
        )
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))

    def fmt(values: list[str]) -> str:
        return "  ".join(
            values[i].ljust(widths[i]) if i < len(values) - 1 else values[i]
            for i in range(len(values))
        )

    print(fmt(headers))
    print("  ".join("-" * w for w in widths))
    for index, row in enumerate(rows):
        print(fmt(row))
        error = tunnels[index].get("error")
        if error:
            print(f"    错误: {error}")


def _print_tunnels_result(status: dict[str, Any], as_json: bool) -> None:
    if as_json:
        _print_json(status)
    else:
        _print_status(status, False)


def _cmd_login(args: argparse.Namespace, client: DaemonClient) -> int:
    status = _call(client, "status", allow_prompt=False)
    cfg = status.get("config") or {}
    server = args.server or ""
    if not server and cfg.get("lock_server_url"):
        server = cfg.get("server_url") or ""
    if not server:
        server = status.get("settings", {}).get("last_server_url") or ""
    if not server and sys.stdin.isatty():
        server = _prompt("服务端地址（如 https://api.example.com）: ")
    username = args.username or ""
    if not username:
        username = _prompt("用户名: ")
    password = _read_secret_input(args.password, "密码: ")
    result = _call(
        client,
        "login",
        {
            "server_url": server,
            "username": username,
            "password": password,
            "remember": not args.no_remember,
        },
    )
    _print_status(result, args.json)
    return 0


def _cmd_register(args: argparse.Namespace, client: DaemonClient) -> int:
    status = _call(client, "status", allow_prompt=False)
    cfg = status.get("config") or {}
    server = args.server or ""
    if not server and cfg.get("lock_server_url"):
        server = cfg.get("server_url") or ""
    if not server:
        server = status.get("settings", {}).get("last_server_url") or ""
    if not server and sys.stdin.isatty():
        server = _prompt("服务端地址（如 https://api.example.com）: ")
    username = args.username or _prompt("用户名: ")
    password = _read_secret_input(args.password, "密码: ")
    if args.password is None:
        confirm = _read_password("确认密码: ")
        if confirm != password:
            print("两次输入的密码不一致。", file=sys.stderr)
            return 1
    result = _call(
        client,
        "register",
        {
            "server_url": server,
            "username": username,
            "password": password,
            "remember": not args.no_remember,
        },
    )
    _print_status(result, args.json)
    return 0


def _cmd_logout(args: argparse.Namespace, client: DaemonClient) -> int:
    result = _call(client, "logout")
    if args.json:
        _print_json(result)
    else:
        print("已退出登录。")
    return 0


def _cmd_status(args: argparse.Namespace, client: DaemonClient) -> int:
    status = _call(client, "status")
    _print_status(status, args.json)
    return 0


def _cmd_list(args: argparse.Namespace, client: DaemonClient) -> int:
    status = _call(client, "list")
    if args.json:
        _print_json(status.get("tunnels") or [])
        return 0
    event = status.get("event")
    if event and event.get("message"):
        print(f"提示：{event['message']}")
    if not status.get("authenticated"):
        print("未登录", file=sys.stderr)
        return 1
    _print_tunnels(status.get("tunnels") or [])
    return 0


def _cmd_start(args: argparse.Namespace, client: DaemonClient) -> int:
    params: dict[str, Any] = {"ref": args.ref}
    if args.force:
        params["force"] = True
    result = _call(client, "start", params)
    _print_status(result, args.json)
    return 0


def _cmd_takeover(args: argparse.Namespace, client: DaemonClient) -> int:
    result = _call(client, "takeover", {"ref": args.ref})
    _print_status(result, args.json)
    return 0


def _cmd_stop(args: argparse.Namespace, client: DaemonClient) -> int:
    result = _call(client, "stop", {"ref": args.ref})
    _print_status(result, args.json)
    return 0


def _cmd_create(args: argparse.Namespace, client: DaemonClient) -> int:
    local_ip = args.local_ip or "127.0.0.1"
    result = _call(
        client,
        "create",
        {
            "type": args.type,
            "name": args.name,
            "local_ip": local_ip,
            "local_port": args.local_port,
        },
    )
    if args.json:
        _print_json(result)
    else:
        print("隧道已创建。")
        _print_status(result, False)
    return 0


def _cmd_edit(args: argparse.Namespace, client: DaemonClient) -> int:
    params: dict[str, Any] = {"ref": args.ref}
    if args.name is not None:
        params["name"] = args.name
    if args.local_ip is not None:
        params["local_ip"] = args.local_ip
    if args.local_port is not None:
        params["local_port"] = args.local_port
    if len(params) == 1:
        print("请至少指定 --name、--local-ip 或 --local-port 之一。", file=sys.stderr)
        return 2
    result = _call(client, "edit", params)
    if args.json:
        _print_json(result)
    else:
        print("隧道已更新。")
        _print_status(result, False)
    return 0


def _cmd_delete(args: argparse.Namespace, client: DaemonClient) -> int:
    if not args.yes:
        if not _confirm(f"确定删除隧道 {args.ref}？"):
            print("已取消。", file=sys.stderr)
            return 1
    result = _call(client, "delete", {"ref": args.ref})
    if args.json:
        _print_json(result)
    else:
        print("隧道已删除。")
    return 0


def _cmd_password(args: argparse.Namespace, client: DaemonClient) -> int:
    old = _read_secret_input(args.old_password, "原密码: ")
    new = _read_secret_input(args.new_password, "新密码（8-72 位）: ")
    if args.new_password is None:
        confirm = _read_password("确认新密码: ")
        if confirm != new:
            print("两次输入的新密码不一致。", file=sys.stderr)
            return 1
    result = _call(
        client, "password", {"old_password": old, "new_password": new}
    )
    event = result.get("event") or {}
    if args.json:
        _print_json(result)
    else:
        print(event.get("message") or "密码已修改，请重新登录。")
    return 0


def _cmd_trust(args: argparse.Namespace, client: DaemonClient) -> int:
    target = args.certificate
    candidate = Path(target).expanduser()
    params: dict[str, Any]
    if candidate.is_file():
        params = {"path": str(candidate.resolve())}
    else:
        params = {"fingerprint": target}
    result = _call(client, "trust_cert", params)
    if args.json:
        _print_json(result)
    else:
        print(f"已信任证书 SHA-256：{result.get('sha256', '')}")
    return 0


def _cmd_daemon(args: argparse.Namespace, client: DaemonClient) -> int:
    if args.stop:
        try:
            client.request("shutdown")
            if not args.json:
                print("守护进程已停止。")
            else:
                _print_json({"stopped": True})
            return 0
        except DaemonClientError as exc:
            print(exc.message, file=sys.stderr)
            return 1
    if args.foreground:
        try:
            serve_daemon()
        except KeyboardInterrupt:
            pass
        return 0
    try:
        client.ensure_daemon()
    except DaemonClientError as exc:
        print(exc.message, file=sys.stderr)
        return 1
    if args.json:
        _print_json({"running": True, "socket": str(client.socket_path)})
    else:
        print(f"守护进程已运行（socket: {client.socket_path}）")
    return 0


def _cmd_version(args: argparse.Namespace, client: DaemonClient) -> int:
    if args.json:
        _print_json({"version": __version__})
    else:
        print(f"FireflyFrp Linux 客户端 {__version__}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="输出 JSON 结果")

    parser = argparse.ArgumentParser(
        prog="fireflyfrp-cli",
        description="FireflyFrp Linux 命令行客户端",
    )
    parser.add_argument(
        "--version", action="version", version=f"fireflyfrp-cli {__version__}"
    )
    sub = parser.add_subparsers(dest="command", metavar="<命令>")

    def add(name: str, help_text: str, handler: Callable, **kwargs: Any) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_text, parents=[common], **kwargs)
        p.set_defaults(handler=handler)
        return p

    p = add("login", "登录到用户服务", _cmd_login)
    p.add_argument("--server", "-s", help="服务端地址（如 https://api.example.com）")
    p.add_argument("--username", "-u", help="用户名")
    p.add_argument("--password", help="密码（不提供时交互输入）")
    p.add_argument("--no-remember", action="store_true", help="不保存登录状态")

    p = add("register", "注册并登录", _cmd_register)
    p.add_argument("--server", "-s", help="服务端地址")
    p.add_argument("--username", "-u", help="用户名")
    p.add_argument("--password", help="密码（不提供时交互输入）")
    p.add_argument("--no-remember", action="store_true", help="不保存登录状态")

    add("logout", "退出登录并停止本机隧道", _cmd_logout)
    add("status", "查看当前用户、流量和隧道状态", _cmd_status)
    add("list", "列出隧道", _cmd_list)

    p = add("start", "启动隧道", _cmd_start)
    p.add_argument("ref", help="隧道名称或 ID")
    p.add_argument("--force", action="store_true", help="需要轮换令牌时直接确认")

    p = add("takeover", "接管正在其他客户端运行的隧道", _cmd_takeover)
    p.add_argument("ref", help="隧道名称或 ID")

    p = add("stop", "停止隧道", _cmd_stop)
    p.add_argument("ref", help="隧道名称或 ID")

    p = add("create", "创建隧道", _cmd_create)
    p.add_argument("--type", "-t", required=True, choices=["tcp", "udp", "http", "https"])
    p.add_argument("--name", "-n", required=True)
    p.add_argument("--local-ip", default="127.0.0.1")
    p.add_argument("--local-port", "-p", type=int, required=True)

    p = add("edit", "编辑隧道名称或本地地址", _cmd_edit)
    p.add_argument("ref", help="隧道名称或 ID")
    p.add_argument("--name")
    p.add_argument("--local-ip")
    p.add_argument("--local-port", type=int)

    p = add("delete", "删除隧道", _cmd_delete)
    p.add_argument("ref", help="隧道名称或 ID")
    p.add_argument("--yes", "-y", action="store_true", help="跳过确认")

    p = add("password", "修改密码", _cmd_password)
    p.add_argument("--old-password", help=argparse.SUPPRESS)
    p.add_argument("--new-password", help=argparse.SUPPRESS)

    p = add("trust", "预置信任 HTTPS 证书（文件路径或 SHA-256 指纹）", _cmd_trust)
    p.add_argument("certificate")

    p = add("daemon", "启动/控制守护进程", _cmd_daemon)
    p.add_argument("--foreground", action="store_true", help="前台运行（调试用）")
    p.add_argument("--stop", action="store_true", help="停止守护进程")

    add("version", "显示版本", _cmd_version)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 1
    client = DaemonClient()
    try:
        return int(args.handler(args, client) or 0)
    except DaemonClientError as exc:
        print(exc.message, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
