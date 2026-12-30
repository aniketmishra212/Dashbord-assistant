"""Security utilities: password hashing, JWT, refresh tokens, encryption, SSRF, path safety."""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import os
import re
import secrets
import socket
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from cryptography.fernet import Fernet, InvalidToken

from app.core.config import get_settings

_ph = PasswordHasher(time_cost=2, memory_cost=65536, parallelism=2)

# Sensitive column name patterns excluded from LLM payloads & public shares by default
SENSITIVE_COLUMN_PATTERNS = re.compile(
    r"(password|passwd|secret|token|api[_-]?key|ssn|social[_-]?security|passport|"
    r"credit[_-]?card|card[_-]?num|cvv|iban|bank[_-]?account|routing[_-]?num|"
    r"e-?mail|phone|mobile|cell|home[_-]?address|street[_-]?address|zip[_-]?code|postal|"
    r"dob|date[_-]?of[_-]?birth|birth[_-]?date|salary|compensation|wage|pay[_-]?rate|"
    r"patient[_-]?name|mrn|medical[_-]?record|diagnosis)",
    re.IGNORECASE,
)

_HIGHLY_SENSITIVE_PATTERNS = re.compile(
    r"(password|passwd|secret|token|api[_-]?key|ssn|social[_-]?security|credit[_-]?card|cvv|iban|bank[_-]?account)",
    re.IGNORECASE,
)

_EMAIL_VALUE_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _ph.verify(password_hash, password)
    except (VerifyMismatchError, InvalidHashError, ValueError):
        return False


def validate_password_strength(password: str) -> list[str]:
    errors: list[str] = []
    if len(password) < 8:
        errors.append("Password must be at least 8 characters long.")
    if len(password) > 128:
        errors.append("Password must be at most 128 characters long.")
    if not re.search(r"[A-Za-z]", password):
        errors.append("Password must contain at least one letter.")
    if not re.search(r"\d", password):
        errors.append("Password must contain at least one digit.")
    return errors


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def generate_opaque_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def constant_time_equals(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def create_access_token(
    subject_user_id: str,
    email: str,
    org_id: str | None = None,
    role: str | None = None,
    expires_minutes: int | None = None,
) -> tuple[str, datetime]:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    exp = now + timedelta(minutes=expires_minutes or settings.access_token_expire_minutes)
    payload: dict[str, Any] = {
        "sub": subject_user_id,
        "email": email,
        "type": "access",
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
        "jti": secrets.token_hex(12),
    }
    if org_id:
        payload["org"] = org_id
    if role:
        payload["role"] = role
    token = jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)
    return token, exp


def decode_access_token(token: str) -> dict[str, Any]:
    settings = get_settings()
    payload = jwt.decode(
        token,
        settings.jwt_secret_key,
        algorithms=[settings.jwt_algorithm],
        options={"require": ["sub", "exp", "type"]},
    )
    if payload.get("type") != "access":
        raise jwt.InvalidTokenError("Invalid token type")
    return payload


def _get_fernet() -> Fernet:
    settings = get_settings()
    raw_key = settings.encryption_key.strip()
    if raw_key and "change_me" not in raw_key.lower():
        try:
            return Fernet(raw_key.encode("utf-8"))
        except Exception:
            derived = base64.urlsafe_b64encode(hashlib.sha256(raw_key.encode("utf-8")).digest())
            return Fernet(derived)
    # Dev/test fallback derived from JWT secret (production validator blocks empty encryption_key)
    derived = base64.urlsafe_b64encode(hashlib.sha256(settings.jwt_secret_key.encode("utf-8")).digest())
    return Fernet(derived)


def encrypt_secret(plaintext: str) -> str:
    return _get_fernet().encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt_secret(ciphertext: str) -> str:
    try:
        return _get_fernet().decrypt(ciphertext.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("Unable to decrypt stored connector credentials") from exc


def safe_resolve_path(base_dir: Path, *parts: str) -> Path:
    """Resolve a path strictly inside base_dir, preventing path traversal."""
    base = base_dir.resolve()
    # Reject any absolute component or null bytes
    cleaned: list[str] = []
    for part in parts:
        if "\x00" in part:
            raise ValueError("Invalid null byte in path")
        p = Path(part)
        if p.is_absolute() or ".." in p.parts:
            raise ValueError("Path traversal attempt rejected")
        cleaned.append(str(p))
    candidate = (base.joinpath(*cleaned)).resolve()
    if not str(candidate).startswith(str(base) + os.sep) and candidate != base:
        raise ValueError("Resolved path escapes storage root")
    return candidate


def sanitize_filename(filename: str) -> str:
    name = os.path.basename(filename or "dataset").replace("\x00", "")
    name = re.sub(r"[^A-Za-z0-9._\- ]+", "_", name).strip(" .")
    return name[:180] or "dataset"


def sanitize_csv_cell(value: Any) -> Any:
    """Neutralize spreadsheet formula injection when exporting CSV/XLSX."""
    if isinstance(value, str) and value and value[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def is_sensitive_column_name(col_name: str, sample_values: list[Any] | None = None) -> bool:
    if SENSITIVE_COLUMN_PATTERNS.search(col_name or ""):
        return True
    if sample_values:
        non_empty = [str(v).strip() for v in sample_values if v is not None and str(v).strip()]
        if non_empty:
            email_hits = sum(1 for v in non_empty[:20] if _EMAIL_VALUE_PATTERN.match(v))
            if email_hits / min(len(non_empty), 20) >= 0.6:
                return True
    return False


def is_highly_sensitive_column_name(col_name: str) -> bool:
    return bool(_HIGHLY_SENSITIVE_PATTERNS.search(col_name or ""))


def resolve_and_validate_host(
    hostname: str,
    port: int,
    allow_private: bool | None = None,
) -> list[str]:
    """Resolve hostname once and validate EVERY returned IP against SSRF blocks.

    Rejects loopback, RFC1918 private, link-local, multicast, reserved, unspecified,
    cloud metadata hosts, and IPv4-mapped IPv6 equivalents (e.g. ::ffff:127.0.0.1).
    Returns validated IP strings for connection pinning (prevents DNS rebinding TOCTOU).
    """
    settings = get_settings()
    if allow_private is None:
        allow_private = settings.allow_private_connector_hosts

    host = (hostname or "").strip().lower().rstrip(".")
    if not host:
        raise ValueError("Hostname is required.")

    blocked_names = {
        "localhost",
        "localhost.localdomain",
        "metadata.google.internal",
        "metadata.goog",
        "169.254.169.254",
        "100.100.100.200",
        "fd00:ec2::254",
    }
    if not allow_private and (host in blocked_names or host.endswith(".localhost") or host.endswith(".internal")):
        raise ValueError("Access to internal or metadata hosts is blocked.")

    def _check_ip(ip_str: str) -> None:
        ip_obj = ipaddress.ip_address(ip_str)
        # Unwrap IPv4-mapped IPv6 (::ffff:127.0.0.1 -> 127.0.0.1)
        if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
            ip_obj = ip_obj.ipv4_mapped
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        ):
            raise ValueError(f"Resolved IP {ip_str} is not allowed (SSRF protection).")

    # Handle literal IPs directly without DNS lookup
    try:
        literal = ipaddress.ip_address(host.strip("[]"))
        ip_str = str(literal)
        if not allow_private:
            _check_ip(ip_str)
        return [ip_str]
    except ValueError as exc:
        if "SSRF protection" in str(exc):
            raise

    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError(f"Could not resolve host '{host}'.") from exc

    validated_ips: list[str] = []
    for info in infos:
        ip_str = info[4][0]
        if not allow_private:
            _check_ip(ip_str)
        if ip_str not in validated_ips:
            validated_ips.append(ip_str)

    if not validated_ips:
        raise ValueError(f"Host '{host}' did not resolve to any valid IP address.")
    return validated_ips


def validate_external_url(url: str, allow_private: bool | None = None) -> str:
    """Validate an external HTTP/HTTPS URL against SSRF."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("Only http and https URLs are permitted.")
    if not parsed.hostname:
        raise ValueError("URL hostname is required.")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    resolve_and_validate_host(parsed.hostname, port, allow_private=allow_private)
    return url


def redact_metadata(data: dict[str, Any] | None) -> dict[str, Any]:
    if not data:
        return {}
    redacted: dict[str, Any] = {}
    for k, v in data.items():
        if re.search(r"password|secret|token|api[_-]?key|authorization", k, re.IGNORECASE):
            redacted[k] = "[REDACTED]"
        elif isinstance(v, dict):
            redacted[k] = redact_metadata(v)
        else:
            redacted[k] = v
    return redacted


# Canonical API Key Scopes (default-deny enforcement in deps.py)
VALID_API_KEY_SCOPES: frozenset[str] = frozenset({
    "read:dashboards",
    "write:dashboards",
    "read:datasets",
    "write:datasets",
    "export:data",
    "use:assistant",
    "read:org",
    "write:org",
    "read:audit_logs",
    "admin:connectors",
})

# RBAC Hierarchy
ROLE_LEVEL: dict[str, int] = {
    "viewer": 10,
    "analyst": 20,
    "admin": 30,
    "owner": 40,
}


def has_role(actual_role: str | None, required_role: str) -> bool:
    if not actual_role:
        return False
    return ROLE_LEVEL.get(actual_role, 0) >= ROLE_LEVEL.get(required_role, 999)
