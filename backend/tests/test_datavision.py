"""Comprehensive integration, data processing, security, RLS, and API test suite for DataVision AI."""

from __future__ import annotations

import io
import uuid
from pathlib import Path

import openpyxl
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.security import sanitize_csv_cell, validate_external_url
from app.db.session import SessionLocal, set_tenant_context
from app.main import app
from app.worker.runner import claim_and_run_once

client = TestClient(app)


def _register_user(prefix: str = "user") -> dict:
    email = f"{prefix}_{uuid.uuid4().hex[:8]}@example.com"
    resp = client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": "StrongPassword123",
            "full_name": f"{prefix.title()} Tester",
            "organization_name": f"{prefix.title()} Corp",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _auth_headers(tok: dict) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {tok['access_token']}",
        "X-Organization-Id": tok["user"]["active_organization_id"],
    }


def _drain_worker(max_jobs: int = 10) -> int:
    count = 0
    while count < max_jobs and claim_and_run_once():
        count += 1
    return count


def _make_sales_csv(rows: int = 60) -> bytes:
    lines = ["order_id,order_date,product,region,revenue,quantity,customer_email,notes"]
    products = ["Laptop Pro", "Cloud Suite", "Analytics Hub", "Edge Router"]
    regions = ["North America", "Europe", "APAC", "LATAM"]
    for i in range(1, rows + 1):
        month = ((i - 1) % 12) + 1
        prod = products[i % len(products)]
        reg = regions[i % len(regions)]
        rev = f"${(500 + (i % 7) * 250):,.2f}"
        qty = (i % 5) + 1
        email = f"buyer{i}@corp.com"
        notes = "=CMD|' /C calc'!A0" if i == 1 else "standard"
        lines.append(f"ORD-{i:04d},2025-{month:02d}-15,{prod},{reg},\"{rev}\",{qty},{email},{notes}")
    # Add 2 intentional duplicate rows and 1 missing value row
    lines.append(lines[1])
    lines.append(f"ORD-9999,2025-06-20,Laptop Pro,APAC,,3,missing@corp.com,missing_rev")
    return "\n".join(lines).encode("utf-8")


def _make_hr_csv() -> bytes:
    return (
        "employee_id,department,job_title,salary,tenure_years,performance_score,hire_date\n"
        "E001,Engineering,Senior Dev,145000,4,4.8,2022-01-10\n"
        "E002,Engineering,Dev,110000,2,4.1,2024-03-05\n"
        "E003,Sales,AE,95000,3,4.5,2023-06-12\n"
        "E004,Marketing,Manager,105000,5,3.9,2021-09-20\n"
        "E005,Sales,SDR,68000,1,4.2,2025-01-15\n"
        "E006,Finance,Analyst,92000,3,4.6,2023-04-01\n"
    ).encode("utf-8")


def _make_multisheet_xlsx() -> bytes:
    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "Inventory"
    ws1.append(["sku", "warehouse", "stock", "unit_cost"])
    for i in range(10):
        ws1.append([f"SKU-{i}", "East" if i % 2 == 0 else "West", 20 + i * 5, 12.5 + i])
    ws2 = wb.create_sheet("Suppliers")
    ws2.append(["supplier_id", "country", "lead_time_days", "cost"])
    for i in range(8):
        ws2.append([f"SUP-{i}", "India" if i % 2 == 0 else "Germany", 5 + i, 200 + i * 30])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_health_and_security_headers():
    r = client.get("/health/live")
    assert r.status_code == 200
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["referrer-policy"] == "strict-origin-when-cross-origin"

    ready = client.get("/health/ready")
    assert ready.status_code == 200
    assert ready.json()["checks"]["database"] == "ok"


def test_auth_lifecycle_and_refresh_replay_protection():
    # Weak password rejected
    weak = client.post("/api/v1/auth/register", json={"email": f"w_{uuid.uuid4().hex[:6]}@ex.com", "password": "short", "full_name": "Weak"})
    assert weak.status_code in (400, 422)

    tok = _register_user("alpha")
    headers = _auth_headers(tok)

    # Verify email
    v_tok = tok.get("dev_verification_token")
    assert v_tok
    assert client.post("/api/v1/auth/verify-email", json={"token": v_tok}).status_code == 200

    # Refresh token rotation
    old_rf = tok["refresh_token"]
    r1 = client.post("/api/v1/auth/refresh", json={"refresh_token": old_rf})
    assert r1.status_code == 200
    new_rf = r1.json()["refresh_token"]
    assert new_rf != old_rf

    # Replaying old rotated refresh token MUST fail AND revoke the entire family!
    replay = client.post("/api/v1/auth/refresh", json={"refresh_token": old_rf})
    assert replay.status_code == 401
    after_replay = client.post("/api/v1/auth/refresh", json={"refresh_token": new_rf})
    assert after_replay.status_code == 401

    # Login works again
    login_r = client.post("/api/v1/auth/login", json={"email": tok["user"]["email"], "password": "StrongPassword123"})
    assert login_r.status_code == 200

    # Bad password fails
    bad = client.post("/api/v1/auth/login", json={"email": tok["user"]["email"], "password": "WrongPassword99"})
    assert bad.status_code == 401

    # Password reset flow
    req_reset = client.post("/api/v1/auth/password-reset/request", json={"email": tok["user"]["email"]})
    assert req_reset.status_code == 200
    reset_tok = req_reset.json().get("dev_reset_token")
    assert reset_tok
    conf = client.post("/api/v1/auth/password-reset/confirm", json={"token": reset_tok, "new_password": "NewStrongPassword456"})
    assert conf.status_code == 200
    assert client.post("/api/v1/auth/login", json={"email": tok["user"]["email"], "password": "NewStrongPassword456"}).status_code == 200

    # Update profile
    upd = client.patch("/api/v1/auth/me", headers=headers, json={"full_name": "Alpha Updated"})
    assert upd.status_code == 200
    assert upd.json()["full_name"] == "Alpha Updated"


def test_security_upload_validation_and_ssrf():
    tok = _register_user("sec")
    headers = _auth_headers(tok)

    # Spoofed executable pretending to be CSV
    exe_fake = client.post(
        "/api/v1/datasets/upload",
        headers=headers,
        files={"files": ("malware.csv", b"MZ\x90\x00\x03\x00fakeexe", "text/csv")},
    )
    assert exe_fake.status_code == 400

    # Unsupported extension
    bad_ext = client.post(
        "/api/v1/datasets/upload",
        headers=headers,
        files={"files": ("script.sh", b"#!/bin/bash\necho hi", "text/plain")},
    )
    assert bad_ext.status_code == 400

    # Empty file rejected
    empty = client.post(
        "/api/v1/datasets/upload",
        headers=headers,
        files={"files": ("empty.csv", b"", "text/csv")},
    )
    assert empty.status_code == 400

    # SSRF protection
    for blocked in ("http://127.0.0.1:8000/secret", "http://localhost/admin", "http://169.254.169.254/latest/meta-data/"):
        with pytest.raises(ValueError):
            validate_external_url(blocked, allow_private=False)

    # CSV formula sanitization
    assert sanitize_csv_cell("=CMD|' /C calc'!A0").startswith("'")
    assert sanitize_csv_cell("+1+1").startswith("'")
    assert sanitize_csv_cell("clean_text") == "clean_text"


def test_full_pipeline_domains_editor_exports_sharing_and_nl():
    tok = _register_user("biz")
    headers = _auth_headers(tok)

    # 1. Upload Sales CSV (with currency symbols, duplicates, missing value, formula injection, PII email)
    up_sales = client.post(
        "/api/v1/datasets/upload",
        headers=headers,
        files={"files": ("sales_2025.csv", _make_sales_csv(60), "text/csv")},
        data={"name": "Global Sales 2025", "auto_generate_dashboard": "true"},
    )
    assert up_sales.status_code == 202, up_sales.text
    sales_ds_id = up_sales.json()["items"][0]["dataset"]["id"]

    # 2. Upload HR CSV
    up_hr = client.post(
        "/api/v1/datasets/upload",
        headers=headers,
        files={"files": ("hr_roster.csv", _make_hr_csv(), "text/csv")},
        data={"name": "HR Roster", "auto_generate_dashboard": "true"},
    )
    assert up_hr.status_code == 202
    hr_ds_id = up_hr.json()["items"][0]["dataset"]["id"]

    # 3. Upload Multi-sheet Excel
    up_xl = client.post(
        "/api/v1/datasets/upload",
        headers=headers,
        files={"files": ("warehouse.xlsx", _make_multisheet_xlsx(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"all_sheets": "true", "auto_generate_dashboard": "true"},
    )
    assert up_xl.status_code == 202
    assert len(up_xl.json()["items"]) == 2

    # 4. Run background worker to drain jobs
    processed = _drain_worker(10)
    assert processed == 4

    # Verify domain detection differs between Sales & HR
    sales_detail = client.get(f"/api/v1/datasets/{sales_ds_id}", headers=headers).json()
    hr_detail = client.get(f"/api/v1/datasets/{hr_ds_id}", headers=headers).json()
    assert sales_detail["dataset"]["status"] == "ready"
    assert sales_detail["dataset"]["detected_domain"] == "Sales"
    assert sales_detail["dataset"]["is_sensitive_flagged"] is True  # customer_email detected!
    assert sales_detail["profile"]["duplicate_row_count"] >= 1
    assert hr_detail["dataset"]["detected_domain"] == "HR"
    assert len(sales_detail["insights"]) >= 3

    # Check dashboards
    dashes = client.get("/api/v1/dashboards", headers=headers).json()
    sales_dash = next(d for d in dashes if d["dataset_id"] == sales_ds_id)
    hr_dash = next(d for d in dashes if d["dataset_id"] == hr_ds_id)
    assert sales_dash["category"] == "Sales Dashboard"
    assert hr_dash["category"] == "HR Dashboard"

    # Fetch dashboard detail & query EVERY widget's real DuckDB data
    dd = client.get(f"/api/v1/dashboards/{sales_dash['id']}", headers=headers).json()
    assert len(dd["widgets"]) >= 6
    for w in dd["widgets"]:
        if w["widget_type"] in ("insight", "quality"):
            continue
        wr = client.post(
            f"/api/v1/dashboards/{sales_dash['id']}/widgets/{w['id']}/data",
            headers=headers,
            json={"global_filters": [{"column": "region", "op": "eq", "value": "APAC"}]},
        )
        assert wr.status_code == 200, f"Widget {w['title']} failed: {wr.text}"

    # Dashboard Editor: add widget, duplicate, version restore
    add_w = client.post(
        f"/api/v1/dashboards/{sales_dash['id']}/widgets",
        headers=headers,
        json={
            "widget_type": "bar",
            "title": "Custom Region Count",
            "query_spec": {"mode": "aggregate", "dimension": "region", "aggregation": "count", "limit": 10},
        },
    )
    assert add_w.status_code == 201
    versions = client.get(f"/api/v1/dashboards/{sales_dash['id']}/versions", headers=headers).json()
    assert len(versions) >= 2
    assert client.post(f"/api/v1/dashboards/{sales_dash['id']}/versions/1/restore", headers=headers).status_code == 200

    # NL Analytics Assistant
    nl = client.post(
        "/api/v1/dashboards/assistant/ask",
        headers=headers,
        json={"question": "What were my top-performing products?", "dataset_id": sales_ds_id},
    )
    assert nl.status_code == 200
    assert nl.json()["trace"]["query_spec"]["mode"] == "aggregate"
    assert len(nl.json()["data"].get("labels", [])) > 0

    nl_ts = client.post(
        "/api/v1/dashboards/assistant/ask",
        headers=headers,
        json={"question": "Which month had the highest revenue?", "dataset_id": sales_ds_id},
    )
    assert nl_ts.status_code == 200
    assert nl_ts.json()["trace"]["query_spec"]["mode"] == "timeseries"

    # Exports: PDF, CSV (formula neutralized), XLSX
    pdf_r = client.get(f"/api/v1/dashboards/{sales_dash['id']}/export/pdf", headers=headers)
    assert pdf_r.status_code == 200
    assert pdf_r.content.startswith(b"%PDF")

    csv_r = client.get(f"/api/v1/datasets/{sales_ds_id}/export/csv", headers=headers)
    assert csv_r.status_code == 200
    assert b"'=CMD|" in csv_r.content  # Formula injection escaped!

    xlsx_r = client.get(f"/api/v1/datasets/{sales_ds_id}/export/xlsx", headers=headers)
    assert xlsx_r.status_code == 200
    assert xlsx_r.content.startswith(b"PK")

    # Public Share Link: masks sensitive columns & raw rows, then revocation returns 410
    sh = client.post(
        f"/api/v1/dashboards/{sales_dash['id']}/shares",
        headers=headers,
        json={"visibility": "public_link", "expires_hours": 24, "expose_sensitive_columns": False},
    )
    assert sh.status_code == 201
    share_tok = sh.json()["token"]
    share_id = sh.json()["id"]

    pub = client.get(f"/api/v1/share/{share_tok}")
    assert pub.status_code == 200
    assert pub.json()["dashboard"]["sensitive_columns_masked"] is True
    assert all(w["widget_type"] != "table" for w in pub.json()["widgets"])

    assert client.delete(f"/api/v1/dashboards/{sales_dash['id']}/shares/{share_id}", headers=headers).status_code == 200
    assert client.get(f"/api/v1/share/{share_tok}").status_code == 410


def test_multitenant_isolation_and_postgresql_rls():
    tok_a = _register_user("tenant_a")
    tok_b = _register_user("tenant_b")
    h_a = _auth_headers(tok_a)
    h_b = _auth_headers(tok_b)

    up = client.post(
        "/api/v1/datasets/upload",
        headers=h_a,
        files={"files": ("secret_a.csv", _make_hr_csv(), "text/csv")},
        data={"name": "Tenant A Secret HR"},
    )
    assert up.status_code == 202
    ds_a_id = up.json()["items"][0]["dataset"]["id"]
    _drain_worker(5)

    # API-layer isolation: Tenant B CANNOT read, export, or delete Tenant A's dataset
    assert client.get(f"/api/v1/datasets/{ds_a_id}", headers=h_b).status_code == 404
    assert client.get(f"/api/v1/datasets/{ds_a_id}/export/csv", headers=h_b).status_code == 404
    assert client.delete(f"/api/v1/datasets/{ds_a_id}", headers=h_b).status_code == 404
    assert client.get("/api/v1/datasets", headers=h_b).json() == []

    # Cross-org header spoofing blocked
    spoof = {"Authorization": f"Bearer {tok_b['access_token']}", "X-Organization-Id": tok_a["user"]["active_organization_id"]}
    assert client.get("/api/v1/datasets", headers=spoof).status_code == 403

    # Direct PostgreSQL RLS enforcement verification (as non-owner `datavision_app`)
    with SessionLocal() as db:
        set_tenant_context(db, tok_b["user"]["active_organization_id"])
        cnt_b = db.execute(text("SELECT COUNT(*) FROM datasets WHERE id = :id"), {"id": ds_a_id}).scalar_one()
        assert cnt_b == 0
        set_tenant_context(db, tok_a["user"]["active_organization_id"])
        cnt_a = db.execute(text("SELECT COUNT(*) FROM datasets WHERE id = :id"), {"id": ds_a_id}).scalar_one()
        assert cnt_a == 1


def test_json_and_large_dataset_and_latin1_encoding():
    tok = _register_user("perf")
    headers = _auth_headers(tok)

    # JSON upload
    json_payload = b'[{"date":"2025-01-01","category":"Alpha","revenue":1200},{"date":"2025-02-01","category":"Beta","revenue":2300},{"date":"2025-03-01","category":"Alpha","revenue":1850}]'
    rj = client.post("/api/v1/datasets/upload", headers=headers, files={"files": ("metrics.json", json_payload, "application/json")})
    assert rj.status_code == 202

    # Latin-1 encoded CSV
    latin_csv = "city,sales\nZürich,1500\nMünchen,2100\nSão Paulo,1800\n".encode("latin-1")
    rl = client.post("/api/v1/datasets/upload", headers=headers, files={"files": ("intl.csv", latin_csv, "text/csv")})
    assert rl.status_code == 202

    # Larger dataset (10,000 rows)
    buf = io.StringIO()
    buf.write("id,date,segment,revenue,units\n")
    for i in range(10000):
        buf.write(f"{i},2025-{(i % 12) + 1:02d}-{(i % 28) + 1:02d},Seg{i % 6},{(i % 500) * 3.5:.2f},{(i % 9) + 1}\n")
    rb = client.post("/api/v1/datasets/upload", headers=headers, files={"files": ("large_10k.csv", buf.getvalue().encode("utf-8"), "text/csv")})
    assert rb.status_code == 202
    large_id = rb.json()["items"][0]["dataset"]["id"]

    assert _drain_worker(10) == 3
    large_info = client.get(f"/api/v1/datasets/{large_id}", headers=headers).json()
    assert large_info["dataset"]["row_count"] == 10000
    assert large_info["dataset"]["status"] == "ready"
