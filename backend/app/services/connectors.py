"""Secure read-only SQL database, REST API, and future-ready Google Sheets connectors.

Hardened against:
- SSRF (blocks loopback, RFC1918 private, link-local, reserved, cloud metadata, IPv4-mapped IPv6)
- DNS rebinding (resolves once and pins validated IP on connect)
- Arbitrary SQL writes (explicit read-only transaction + table allowlist + identifier quoting)
- Resource exhaustion (connection timeout, database-side statement_timeout, row/byte limits)
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import pandas as pd
import polars as pl
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine.url import make_url

from app.core.config import get_settings
from app.core.security import resolve_and_validate_host, safe_resolve_path
from app.services.ingestion import _coerce_dataframe_types, _enforce_limits, _extract_json_records, _normalize_column_names

_SAFE_TABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_ALLOWED_SQL_DRIVERS = {
    "postgresql": ("postgresql+psycopg", 5432),
    "postgresql+psycopg": ("postgresql+psycopg", 5432),
    "postgresql+psycopg2": ("postgresql+psycopg", 5432),
    "mysql": ("mysql+pymysql", 3306),
    "mysql+pymysql": ("mysql+pymysql", 3306),
    "sqlite": ("sqlite", 0),
}


def fetch_sql_table(dialect: str, connection_url: str, table_name: str, row_limit: int = 50000) -> pl.DataFrame:
    """Safely extract rows from an external SQL database in strict read-only mode."""
    settings = get_settings()
    if dialect not in ("postgresql", "mysql", "sqlite"):
        raise ValueError(f"Unsupported SQL dialect '{dialect}'.")
    if not _SAFE_TABLE_RE.match(table_name):
        raise ValueError("Invalid table name. Only alphanumeric identifiers and underscores are permitted.")

    try:
        parsed_url = make_url(connection_url)
    except Exception as exc:
        raise ValueError("Invalid database connection URL.") from exc

    driver = (parsed_url.drivername or "").lower()
    if driver not in _ALLOWED_SQL_DRIVERS:
        raise ValueError(f"Unsupported database driver '{driver}'.")

    normalized_driver, default_port = _ALLOWED_SQL_DRIVERS[driver]
    if dialect == "postgresql" and not normalized_driver.startswith("postgresql"):
        raise ValueError("Connection URL scheme does not match selected dialect.")
    if dialect == "mysql" and not normalized_driver.startswith("mysql"):
        raise ValueError("Connection URL scheme does not match selected dialect.")

    timeout_s = max(1, int(settings.connector_timeout_seconds))
    timeout_ms = timeout_s * 1000
    connect_args: dict[str, Any] = {}

    if dialect == "sqlite":
        if not settings.allow_private_connector_hosts:
            raise ValueError("SQLite file connectors are disabled unless ALLOW_PRIVATE_CONNECTOR_HOSTS=true.")
        db_file = parsed_url.database or ""
        if not db_file or db_file == ":memory:":
            raise ValueError("A valid SQLite database file path inside storage root is required.")
        # Confine SQLite path strictly inside storage_dir
        resolved_sqlite = safe_resolve_path(settings.storage_dir, db_file)
        if not resolved_sqlite.exists():
            raise ValueError("SQLite database file not found inside permitted storage directory.")
        safe_url = f"sqlite:///file:{resolved_sqlite}?mode=ro&uri=true"
        connect_args = {"timeout": timeout_s, "uri": True}
    else:
        host = parsed_url.host
        if not host:
            raise ValueError("Database host is required.")
        port = int(parsed_url.port or default_port)
        # SSRF validation + single DNS resolution for IP pinning
        validated_ips = resolve_and_validate_host(host, port)
        pinned_ip = validated_ips[0]

        if dialect == "postgresql":
            # Pin IP via libpq hostaddr while retaining original hostname for TLS cert verification
            connect_args = {
                "connect_timeout": timeout_s,
                "hostaddr": pinned_ip,
                "options": f"-c statement_timeout={timeout_ms} -c default_transaction_read_only=on -c idle_in_transaction_session_timeout={timeout_ms}",
            }
            safe_url = parsed_url.set(drivername="postgresql+psycopg")
        else:
            # Pin resolved IP directly for MySQL
            connect_args = {
                "connect_timeout": timeout_s,
                "read_timeout": timeout_s,
                "write_timeout": timeout_s,
            }
            safe_url = parsed_url.set(drivername="mysql+pymysql", host=pinned_ip)

    limit = max(1, min(int(row_limit), settings.connector_max_rows))
    engine = create_engine(
        safe_url,
        pool_pre_ping=True,
        pool_size=1,
        max_overflow=0,
        connect_args=connect_args,
    )
    try:
        with engine.connect() as conn:
            with conn.begin() as tx:
                if dialect == "postgresql":
                    conn.execute(text("SET LOCAL TRANSACTION READ ONLY"))
                    conn.execute(text(f"SET LOCAL statement_timeout = {timeout_ms}"))
                elif dialect == "mysql":
                    conn.execute(text("SET TRANSACTION READ ONLY"))
                    conn.execute(text(f"SET SESSION MAX_EXECUTION_TIME = {timeout_ms}"))

                inspector = inspect(conn)
                available_tables = inspector.get_table_names()
                if table_name not in available_tables:
                    raise ValueError(f"Table '{table_name}' not found in target database.")
                quoted = (
                    '"' + table_name.replace('"', '""') + '"'
                    if dialect != "mysql"
                    else '`' + table_name.replace('`', '``') + '`'
                )
                pdf = pd.read_sql_query(text(f"SELECT * FROM {quoted} LIMIT :lim"), conn, params={"lim": limit})
                tx.rollback()
    finally:
        engine.dispose()

    if pdf.empty:
        raise ValueError(f"Table '{table_name}' returned 0 rows.")
    pdf.columns = _normalize_column_names([str(c) for c in pdf.columns])
    for col in pdf.columns:
        if pdf[col].dtype == object:
            pdf[col] = pdf[col].apply(lambda x: None if pd.isna(x) else str(x))
    return _enforce_limits(_coerce_dataframe_types(pl.from_pandas(pdf, include_index=False)))


def _resolve_json_path(data: Any, path: str | None) -> Any:
    if not path:
        return data
    current = data
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            raise ValueError(f"JSON path segment '{part}' not found in API response.")
    return current


def fetch_rest_api(url: str, headers: dict[str, str] | None = None, json_path: str | None = None) -> pl.DataFrame:
    """Fetch JSON data from an external REST endpoint with DNS-pinned SSRF protection & byte caps."""
    settings = get_settings()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("Only http and https URLs are permitted.")
    if not parsed.hostname:
        raise ValueError("URL hostname is required.")

    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    validated_ips = resolve_and_validate_host(parsed.hostname, port)
    pinned_ip = validated_ips[0]

    # Build IP-pinned URL while preserving Host header & TLS SNI to defeat DNS rebinding TOCTOU
    host_header = parsed.hostname if parsed.port is None else f"{parsed.hostname}:{parsed.port}"
    ip_netloc = f"[{pinned_ip}]" if ":" in pinned_ip else pinned_ip
    if parsed.port is not None:
        ip_netloc = f"{ip_netloc}:{parsed.port}"
    pinned_url = parsed._replace(netloc=ip_netloc).geturl()

    clean_headers = {
        k: v
        for k, v in (headers or {}).items()
        if k.lower() not in ("host", "content-length", "connection")
    }
    clean_headers["Host"] = host_header

    extensions: dict[str, Any] = {}
    if parsed.scheme == "https":
        extensions["sni_hostname"] = parsed.hostname

    max_bytes = min(settings.max_upload_bytes, 25 * 1024 * 1024)
    chunks: list[bytes] = []
    total = 0
    with httpx.Client(timeout=settings.connector_timeout_seconds, follow_redirects=False) as client:
        with client.stream("GET", pinned_url, headers=clean_headers, extensions=extensions) as resp:
            resp.raise_for_status()
            for chunk in resp.iter_bytes():
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError("REST API response exceeded 25 MB safety limit.")
                chunks.append(chunk)
    payload = json.loads(b"".join(chunks).decode("utf-8", errors="replace"))
    extracted = _resolve_json_path(payload, json_path)
    records = _extract_json_records(extracted)[: settings.connector_max_rows]
    if not records:
        raise ValueError("REST API returned no structured records.")
    pdf = pd.json_normalize(records, sep="_", max_level=2)
    pdf.columns = _normalize_column_names([str(c) for c in pdf.columns])
    for col in pdf.columns:
        if pdf[col].dtype == object:
            pdf[col] = pdf[col].apply(
                lambda x: None if (x is None or (isinstance(x, float) and pd.isna(x))) else (json.dumps(x) if isinstance(x, (list, dict)) else str(x))
            )
    return _enforce_limits(_coerce_dataframe_types(pl.from_pandas(pdf, include_index=False)))


def google_sheets_connector_status() -> dict[str, Any]:
    """Future-ready Google Sheets connector status descriptor."""
    return {
        "connector": "google_sheets",
        "status": "coming_soon",
        "requires": ["GOOGLE_OAUTH_CLIENT_ID", "GOOGLE_OAUTH_CLIENT_SECRET"],
        "message": "Google Sheets OAuth integration interface is ready; export your sheet as CSV/XLSX today or configure Google OAuth credentials.",
    }
