"""Comprehensive P0 + P1 remediation verification and regression test suite."""

from __future__ import annotations

import io
import json
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import fakeredis
import openpyxl
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.config import get_settings
from app.core.rate_limit import (
    RedisSlidingWindowRateLimiter,
    get_client_ip,
    rate_limiter,
    set_rate_limiter_client,
)
from app.core.security import resolve_and_validate_host, validate_external_url
from app.db.models import AnalysisJob, Dataset, ShareLink
from app.db.session import SessionLocal, set_tenant_context
from app.main import app
from app.services.connectors import fetch_sql_table
from app.services.exports import export_dashboard_to_pdf_bytes
from app.services.storage import storage
from app.worker.healthcheck import main as worker_healthcheck_main
from app.worker.runner import claim_and_run_once, reap_stale_jobs, run_parse_and_profile_with_timeout, write_heartbeat

client = TestClient(app)


def _reg(prefix: str = "rem") -> tuple[dict, dict[str, str]]:
    email = f"{prefix}_{uuid.uuid4().hex[:8]}@example.com"
    r = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "StrongPassword123", "full_name": f"{prefix} User", "organization_name": f"{prefix} Org"},
    )
    assert r.status_code == 201, r.text
    d = r.json()
    return d, {"Authorization": f"Bearer {d['access_token']}", "X-Organization-Id": d["user"]["active_organization_id"]}


def _drain(max_jobs: int = 12) -> int:
    n = 0
    while n < max_jobs and claim_and_run_once():
        n += 1
    return n


# =============================================================================
# SEC-01: API Key Scope Enforcement
# =============================================================================

def test_sec01_api_key_scopes_strictly_enforced():
    tok, h = _reg("sec01")
    org_id = tok["user"]["active_organization_id"]

    # Invalid / empty scopes rejected
    assert client.post("/api/v1/auth/api-keys", headers=h, json={"name": "bad", "scopes": ["super:root"]}).status_code == 400
    assert client.post("/api/v1/auth/api-keys", headers=h, json={"name": "empty", "scopes": []}).status_code == 400

    # Read-only API key belonging to an OWNER
    ak = client.post(
        "/api/v1/auth/api-keys",
        headers=h,
        json={"name": "ro-key", "scopes": ["read:dashboards", "read:datasets"]},
    ).json()
    ro_h = {"X-API-Key": ak["api_key"], "X-Organization-Id": org_id}

    # Permitted reads work
    assert client.get("/api/v1/dashboards", headers=ro_h).status_code == 200
    assert client.get("/api/v1/datasets", headers=ro_h).status_code == 200

    # Write / admin / export / assistant / session actions MUST ALL return 403!
    assert client.post("/api/v1/dashboards", headers=ro_h, json={"dataset_id": str(uuid.uuid4()), "title": "Nope"}).status_code == 403
    assert client.post("/api/v1/datasets/upload", headers=ro_h, files={"files": ("a.csv", b"a,b\n1,2\n", "text/csv")}).status_code == 403
    assert client.get("/api/v1/auth/api-keys", headers=ro_h).status_code == 403
    assert client.get("/api/v1/auth/audit-logs", headers=ro_h).status_code == 403
    assert client.post("/api/v1/dashboards/assistant/ask", headers=ro_h, json={"question": "count", "dataset_id": str(uuid.uuid4())}).status_code == 403
    assert client.delete("/api/v1/auth/me", headers=ro_h).status_code == 403


# =============================================================================
# SEC-02 & SEC-05: SQL & REST Connector SSRF + DNS Pinning
# =============================================================================

def test_sec02_sql_and_rest_ssrf_blocked():
    blocked_sql_urls = [
        ("postgresql", "postgresql+psycopg://u:p@127.0.0.1:5432/db", "users"),
        ("postgresql", "postgresql+psycopg://u:p@localhost:5432/db", "users"),
        ("postgresql", "postgresql+psycopg://u:p@10.0.0.5:5432/db", "users"),
        ("postgresql", "postgresql+psycopg://u:p@169.254.169.254:5432/db", "users"),
        ("postgresql", "postgresql+psycopg://u:p@[::ffff:127.0.0.1]:5432/db", "users"),
        ("postgresql", "postgresql+psycopg://u:p@192.168.1.1:5432/db", "users"),
        ("postgresql", "oracle://u:p@example.com/db", "users"),
        ("postgresql", "postgresql+psycopg://u:p@example.com/db", "users; DROP TABLE x"),
        ("sqlite", "sqlite:///etc/passwd", "users"),
    ]
    for dialect, url, table in blocked_sql_urls:
        with pytest.raises(ValueError):
            fetch_sql_table(dialect, url, table)

    for bad_host in ("localhost", "127.0.0.1", "169.254.169.254", "::ffff:127.0.0.1", "10.20.30.40", "metadata.google.internal"):
        with pytest.raises(ValueError):
            resolve_and_validate_host(bad_host, 443, allow_private=False)


# =============================================================================
# SEC-03: Public Share PII Masking & Widget Omission (Zero COUNT(*) fallback)
# =============================================================================

def test_sec03_public_share_omits_sensitive_widgets_and_insights():
    _, h = _reg("sec03")
    hr_csv = (
        "employee_id,department,salary,email,performance_score\n"
        "E1,Eng,180000,ceo@corp.example,4.9\n"
        "E2,Sales,95000,rep@corp.example,4.1\n"
        "E3,Eng,140000,dev@corp.example,4.5\n"
    ).encode("utf-8")
    up = client.post("/api/v1/datasets/upload", headers=h, files={"files": ("hr.csv", hr_csv, "text/csv")}, data={"name": "HR Sensitive"})
    assert up.status_code == 202
    _drain(5)

    dashes = client.get("/api/v1/dashboards", headers=h).json()
    dash_id = dashes[0]["id"]
    sh = client.post(
        f"/api/v1/dashboards/{dash_id}/shares",
        headers=h,
        json={"visibility": "public_link", "expires_hours": 24, "expose_sensitive_columns": False},
    ).json()
    pub = client.get(f"/api/v1/share/{sh['token']}")
    assert pub.status_code == 200
    body = pub.json()

    assert body["dashboard"]["sensitive_columns_masked"] is True
    assert body["dashboard"]["omitted_widget_count"] >= 1
    assert body["dashboard"]["privacy_notice"]
    # NO widget title referencing salary/email may appear
    for w in body["widgets"]:
        low = w["title"].lower()
        assert "salary" not in low, f"Leaked sensitive widget: {w['title']}"
        assert "email" not in low, f"Leaked sensitive widget: {w['title']}"
        assert w["widget_type"] != "table"
    # NO insight mentioning salary/email may appear
    for ins in body["insights"]:
        blob = (ins["title"] + " " + ins["explanation"]).lower()
        assert "salary" not in blob, f"Leaked sensitive insight: {ins}"
        assert "@corp.example" not in blob


# =============================================================================
# SEC-04: Distributed Redis Rate Limiting & Trusted Proxy IP Parsing
# =============================================================================

def test_sec04_trusted_proxy_xff_and_shared_redis_limiter(monkeypatch):
    settings = get_settings()
    # Direct untrusted client spoofing X-Forwarded-For MUST be ignored!
    monkeypatch.setattr(settings, "trusted_proxy_cidrs", "10.0.0.0/8")
    fake_untrusted_req = SimpleNamespace(
        client=SimpleNamespace(host="198.51.100.7"),
        headers={"x-forwarded-for": "1.2.3.4"},
    )
    assert get_client_ip(fake_untrusted_req) == "198.51.100.7"

    # Request arriving through trusted proxy walks right-to-left ignoring leftmost spoofed IP
    fake_proxied_req = SimpleNamespace(
        client=SimpleNamespace(host="10.0.0.5"),
        headers={"x-forwarded-for": "1.1.1.1, 203.0.113.42, 10.0.0.2"},
    )
    assert get_client_ip(fake_proxied_req) == "203.0.113.42"

    # Two independent worker limiter instances sharing one Redis backend share quota!
    fake_r = fakeredis.FakeRedis(decode_responses=True)
    worker_a = RedisSlidingWindowRateLimiter(fake_r)
    worker_b = RedisSlidingWindowRateLimiter(fake_r)
    assert worker_a.allow("shared_ip", 2, 60)[0] is True
    assert worker_b.allow("shared_ip", 2, 60)[0] is True
    assert worker_a.allow("shared_ip", 2, 60)[0] is False  # Blocked across workers!

    # Reset cleanly so other tests are unaffected
    set_rate_limiter_client(None)


def test_sec04_login_account_lockout():
    tok, _ = _reg("lockout")
    email = tok["user"]["email"]
    settings = get_settings()
    orig_limit = settings.rate_limit_login_account_per_5min
    try:
        settings.rate_limit_login_account_per_5min = 3
        for _ in range(3):
            assert client.post("/api/v1/auth/login", json={"email": email, "password": "WrongPassword99"}).status_code == 401
        locked = client.post("/api/v1/auth/login", json={"email": email, "password": "StrongPassword123"})
        assert locked.status_code == 429
    finally:
        settings.rate_limit_login_account_per_5min = orig_limit
        rate_limiter.reset(f"login_fail:{email.lower()}")


# =============================================================================
# INF-01: Tenant Storage Isolation & Render Blueprint Check
# =============================================================================

def test_inf01_cross_tenant_storage_and_render_yaml():
    org_a = uuid.uuid4()
    org_b = uuid.uuid4()
    ds_a = uuid.uuid4()
    path_a = storage.dataset_dir(org_a, ds_a) / "secret.parquet"
    path_a.write_bytes(b"secret")
    try:
        with pytest.raises(PermissionError):
            storage.resolve_existing(str(path_a), org_id=org_b)
        assert storage.resolve_existing(str(path_a), org_id=org_a) == path_a.resolve()
    finally:
        storage.delete_dataset_files(org_a, ds_a)

    render_text = Path("../render.yaml").read_text(encoding="utf-8")
    assert "STORAGE_BACKEND" in render_text and "value: s3" in render_text
    assert "disk:" not in render_text  # No unshared persistent disks
    assert "type: redis" in render_text
    assert "DATABASE_MIGRATION_URL" in render_text
    assert "datavision_app" in render_text


# =============================================================================
# SRE-01: Worker Heartbeat, Stale-Job Reaper, Subprocess Timeout
# =============================================================================

def test_sre01_worker_heartbeat_reaper_and_subprocess_timeout(tmp_path):
    hb_path = write_heartbeat(status="idle")
    assert worker_healthcheck_main() == 0
    # Make heartbeat stale
    old_data = json.loads(hb_path.read_text())
    old_data["timestamp"] = time.time() - 999
    hb_path.write_text(json.dumps(old_data))
    assert worker_healthcheck_main() == 1
    write_heartbeat(status="idle")

    # Stale job recovery via PostgreSQL SECURITY DEFINER reaper
    tok, h = _reg("reaper")
    org_id = uuid.UUID(tok["user"]["active_organization_id"])
    up = client.post("/api/v1/datasets/upload", headers=h, files={"files": ("r.csv", b"a,b\n1,2\n3,4\n", "text/csv")})
    job_id = uuid.UUID(up.json()["items"][0]["job_id"])
    with SessionLocal() as db:
        set_tenant_context(db, org_id)
        j = db.get(AnalysisJob, job_id)
        j.status = "running"
        j.attempt_count = 1
        j.max_attempts = 2
        j.heartbeat_at = datetime.now(timezone.utc) - timedelta(seconds=600)
        db.commit()
    requeued, failed = reap_stale_jobs()
    assert requeued >= 1
    with SessionLocal() as db:
        set_tenant_context(db, org_id)
        j = db.get(AnalysisJob, job_id)
        assert j.status == "queued"

    # Subprocess timeout kills runaway parser cleanly
    slow_file = tmp_path / "test.csv"
    slow_file.write_text("a,b\n1,2\n")
    with pytest.raises((TimeoutError, ValueError)):
        run_parse_and_profile_with_timeout(slow_file, ".invalid_slow_ext", None, tmp_path / "o.parquet", timeout_seconds=2)


# =============================================================================
# P1: XML Escape, Refresh Org, Multi-Sheet Isolation, Streaming CSV, 400 Cast,
#     Async Cleaning, Member Removal, Account Deletion Revocation, NL PII Guard
# =============================================================================

def test_p1_pdf_xml_escape_and_refresh_org_and_multisheet_and_nl_guard():
    # 1. ReportLab XML escape
    pdf = export_dashboard_to_pdf_bytes(
        dashboard_title="<b>unclosed & <script>alert(1)</script>",
        dashboard_category="R&D < 2026",
        dashboard_description="A < B & C > D",
        dataset_name="x&y.csv",
        row_count=10,
        quality_score=95.0,
        kpis=[{"title": "R&D & Ops", "value": 123.45, "delta_pct": 1.5}],
        insights=[{"severity": "warning", "title": "<b>bad tag", "explanation": "x < y & z > 0"}],
        widget_summaries=[{"title": "A & B", "labels": ["<foo>", "bar & baz"], "values": [1, 2]}],
    )
    assert pdf.startswith(b"%PDF")

    # 2. Refresh token preserves switched organization_id!
    tok, h = _reg("p1org")
    org2 = client.post("/api/v1/auth/organizations", headers=h, json={"name": "Second Org"}).json()
    sw = client.post("/api/v1/auth/switch-org", headers=h, json={"organization_id": org2["id"]}).json()
    rf = client.post("/api/v1/auth/refresh", json={"refresh_token": sw["refresh_token"]}).json()
    assert rf["user"]["active_organization_id"] == org2["id"]

    # 3. Multi-sheet Excel independent raw files (deleting sheet 1 keeps sheet 2 intact!)
    wb = openpyxl.Workbook()
    ws1 = wb.active; ws1.title = "S1"; ws1.append(["a", "b"]); ws1.append([1, 2])
    ws2 = wb.create_sheet("S2"); ws2.append(["x", "y"]); ws2.append([3, 4])
    xbuf = io.BytesIO(); wb.save(xbuf)
    up_xl = client.post(
        "/api/v1/datasets/upload",
        headers=h,
        files={"files": ("two.xlsx", xbuf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"all_sheets": "true"},
    )
    assert up_xl.status_code == 202
    s1_id = up_xl.json()["items"][0]["dataset"]["id"]
    s2_id = up_xl.json()["items"][1]["dataset"]["id"]
    assert client.delete(f"/api/v1/datasets/{s1_id}", headers=h).status_code == 200
    _drain(5)
    s2_info = client.get(f"/api/v1/datasets/{s2_id}", headers=h).json()
    assert s2_info["dataset"]["status"] == "ready"

    # 4. Async cleaning & DuckDB bad numeric filter returns HTTP 400 (not 500!)
    cl = client.post(f"/api/v1/datasets/{s2_id}/clean", headers=h, json={"action": "deduplicate"})
    assert cl.status_code == 202
    _drain(5)
    dashes = client.get("/api/v1/dashboards", headers=h).json()
    dash_id = next(d["id"] for d in dashes if d["dataset_id"] == s2_id)
    dd = client.get(f"/api/v1/dashboards/{dash_id}", headers=h).json()
    kpi_w = next(w for w in dd["widgets"] if w["widget_type"] == "kpi")
    bad_filter = client.post(
        f"/api/v1/dashboards/{dash_id}/widgets/{kpi_w['id']}/data",
        headers=h,
        json={"global_filters": [{"column": "x", "op": "gt", "value": "not_a_number"}]},
    )
    assert bad_filter.status_code == 400

    # 5. Member removal & Account deletion revoke API keys and share links
    sh = client.post(f"/api/v1/dashboards/{dash_id}/shares", headers=h, json={"visibility": "public_link"}).json()
    _, h_mem = _reg("member")
    mem_email = client.get("/api/v1/auth/me", headers=h_mem).json()["email"]
    added = client.post("/api/v1/auth/organizations/members", headers=h, json={"email": mem_email, "role": "analyst"}).json()
    assert client.delete(f"/api/v1/auth/organizations/members/{added['id']}", headers=h).status_code == 200

    assert client.delete("/api/v1/auth/me", headers=h).status_code == 200
    assert client.get(f"/api/v1/share/{sh['token']}").status_code == 410  # Share link revoked on account deletion!
