from __future__ import annotations

import base64
import hashlib
import json
import re
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from . import paths
from .config import ClientConfig

_PEM_MARKER = re.compile(
    r"-----BEGIN CERTIFICATE-----(.+?)-----END CERTIFICATE-----", re.DOTALL
)


@dataclass
class CertificateTrustRequest:
    host: str
    subject: str
    issuer: str
    sha256: str
    not_before: str
    not_after: str
    error: str

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


def normalize_fingerprint(value: str) -> str | None:
    compact = value.strip().replace(":", "").replace(" ", "").replace("-", "")
    if compact.lower().startswith("sha256"):
        compact = compact[6:]
    if len(compact) != 64 or any(ch not in "0123456789abcdefABCDEF" for ch in compact):
        return None
    return compact.upper()


def fingerprint_from_der(der: bytes) -> str:
    return hashlib.sha256(der).hexdigest().upper()


def der_from_certificate_file(path: Path) -> bytes:
    data = path.read_bytes()
    if b"-----BEGIN CERTIFICATE-----" in data:
        text = data.decode("ascii", errors="ignore")
        match = _PEM_MARKER.search(text)
        if not match:
            raise ValueError("没有找到 PEM 证书")
        return base64.b64decode("".join(match.group(1).split()))
    return data


def format_fingerprint(value: str) -> str:
    return ":".join(value[i : i + 2] for i in range(0, len(value), 2))


def certificate_info_from_der(der: bytes) -> dict[str, str]:
    """Best-effort subject/issuer/validity extraction without third-party modules."""
    info = {
        "subject": "",
        "issuer": "",
        "not_before": "",
        "not_after": "",
    }
    try:
        import ssl
        import tempfile

        # ssl._ssl._test_decode_cert can decode PEM files and returns a dict.
        pem = ssl.DER_cert_to_PEM_cert(der)
        with tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False) as handle:
            handle.write(pem)
            name = handle.name
        try:
            decoded = ssl._ssl._test_decode_cert(name)  # type: ignore[attr-defined]
        finally:
            try:
                Path(name).unlink()
            except OSError:
                pass
        info["subject"] = _flatten_name(decoded.get("subject", ()))
        info["issuer"] = _flatten_name(decoded.get("issuer", ()))
        info["not_before"] = str(decoded.get("notBefore", ""))
        info["not_after"] = str(decoded.get("notAfter", ""))
    except Exception:  # noqa: BLE001 - informational only
        pass
    return info


def _flatten_name(parts: object) -> str:
    if not isinstance(parts, (list, tuple)):
        return str(parts)
    items: list[str] = []
    for rdn in parts:
        if isinstance(rdn, (list, tuple)):
            for key, value in rdn:
                items.append(f"{key}={value}")
    return ", ".join(items)


class CertificateTrustStore:
    """Validates TLS certificates and remembers explicitly trusted ones."""

    def __init__(
        self,
        config: ClientConfig,
        prompt: Callable[[CertificateTrustRequest], bool] | None = None,
        path: Path | None = None,
    ):
        self.path = path or paths.trusted_certs_file()
        self._prompt = prompt
        self._trusted: set[str] = set()
        self._entries: list[dict[str, str]] = []
        self._load_configured(config)
        self._load_persisted()

    def _load_configured(self, config: ClientConfig) -> None:
        base = Path(config.source).parent if config.source else paths.config_dir()
        for value in config.trusted_certificates:
            fingerprint = normalize_fingerprint(value)
            if fingerprint:
                self._trusted.add(fingerprint)
                continue
            candidate = Path(value).expanduser()
            if not candidate.is_absolute():
                candidate = base / candidate
            if not candidate.is_file():
                # Also try the system config directory.
                alt = paths.SYSTEM_CONFIG_FILE.parent / value
                candidate = alt if alt.is_file() else candidate
            try:
                der = der_from_certificate_file(candidate)
            except (OSError, ValueError):
                continue
            self._trusted.add(fingerprint_from_der(der))

    def _load_persisted(self) -> None:
        try:
            if not self.path.is_file():
                return
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(data, list):
            return
        for entry in data:
            if not isinstance(entry, dict):
                continue
            fingerprint = normalize_fingerprint(str(entry.get("sha256") or ""))
            if fingerprint:
                self._trusted.add(fingerprint)
                self._entries.append(entry)

    def is_trusted(self, sha256: str) -> bool:
        return sha256.upper() in self._trusted

    def trust(
        self,
        der: bytes,
        host: str = "",
        error: str = "",
    ) -> str:
        sha256 = fingerprint_from_der(der)
        info = certificate_info_from_der(der)
        self._trusted.add(sha256)
        entry = {
            "host": host,
            "subject": info["subject"],
            "issuer": info["issuer"],
            "sha256": sha256,
            "notBefore": info["not_before"],
            "notAfter": info["not_after"],
            "trustedAt": datetime.now(timezone.utc).isoformat(),
        }
        if error:
            entry["error"] = error
        self._entries = [
            item
            for item in self._entries
            if normalize_fingerprint(str(item.get("sha256") or "")) != sha256
        ]
        self._entries.append(entry)
        try:
            paths.write_private_file(
                self.path,
                json.dumps(self._entries, ensure_ascii=False, indent=2),
            )
        except OSError:
            pass
        return sha256

    def trust_file(self, path: Path) -> str:
        der = der_from_certificate_file(path)
        return self.trust(der)

    def trust_fingerprint(self, value: str) -> str:
        fingerprint = normalize_fingerprint(value)
        if not fingerprint:
            raise ValueError("证书指纹格式无效，应为 64 位 SHA-256 十六进制")
        self._trusted.add(fingerprint)
        if not any(
            normalize_fingerprint(str(item.get("sha256") or "")) == fingerprint
            for item in self._entries
        ):
            self._entries.append(
                {
                    "host": "",
                    "sha256": fingerprint,
                    "trustedAt": datetime.now(timezone.utc).isoformat(),
                }
            )
            try:
                paths.write_private_file(
                    self.path,
                    json.dumps(self._entries, ensure_ascii=False, indent=2),
                )
            except OSError:
                pass
        return fingerprint

    def validate(
        self,
        host: str,
        der: bytes,
        ssl_error: str,
        prompt: Callable[[CertificateTrustRequest], bool] | None = None,
    ) -> bool:
        """Return True if the certificate may be trusted for this connection."""
        sha256 = fingerprint_from_der(der)
        if sha256 in self._trusted:
            return True
        if not self._trusted:
            pass
        prompt_fn = prompt or self._prompt
        if prompt_fn is None:
            return False
        info = certificate_info_from_der(der)
        request = CertificateTrustRequest(
            host=host,
            subject=info["subject"],
            issuer=info["issuer"],
            sha256=sha256,
            not_before=info["not_before"],
            not_after=info["not_after"],
            error=ssl_error,
        )
        if not prompt_fn(request):
            return False
        self.trust(der, host=host, error=ssl_error)
        return True
