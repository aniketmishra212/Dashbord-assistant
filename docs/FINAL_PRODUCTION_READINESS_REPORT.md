# DataVision AI — Final Independent Production Readiness Audit

**Audit Date:** 2026-12-30  
**Project Path:** `/home/antigravity/datavision-ai`  
**Branch:** `production-remediation-p0-p1`  
**Original Zero-Modification Audit Verdict:** **`NOT READY`** *(6 HIGH-severity blockers found)*  
**Post-Remediation Status (see [P0_P1_REMEDIATION_REPORT.md](P0_P1_REMEDIATION_REPORT.md)):**
- **Local Multi-Service Docker Stack:** All 6 P0 blockers and 11 P1 findings remediated and verified (`14/14` backend pytest, `2/2` frontend Vitest, `tsc --noEmit && vite build`, Redis 7 + healthy heartbeat worker).
- **Public Multi-User Cloud / Render Production:** **`CONDITIONALLY READY — PENDING LIVE CLOUD VERIFICATION`** (requires provisioning S3/R2 bucket, `datavision_app` role via `deploy/postgres/setup_app_role.sql`, managed Redis, TLS termination, SMTP credentials, and optional `GROQ_API_KEY` + `SENTRY_DSN`; live Render deployment and live external S3/Groq/SMTP tests are explicitly **NOT LIVE-VERIFIED**).

---

## 1. Executive Summary (Original Audit Baseline)

DataVision AI has a **strong, genuinely functional core architecture**: real PostgreSQL 16 with `FORCE ROW LEVEL SECURITY`, non-owner `datavision_app` enforcement, Argon2id authentication, refresh-token rotation with replay-family revocation, fast Polars + ZSTD Apache Parquet + sandboxed DuckDB 2.0 analytics (benchmarking 1,000,000 rows in 2.32s CPU with <100ms query latencies), and a clean React/ECharts interface.

However, **independent adversarial testing uncovered 6 HIGH-severity and 8 MEDIUM-severity unresolved issues** spanning API key scope enforcement, SQL connector SSRF, public share-link PII/insight leakage, rate-limiter spoofing, broken multi-service Render deployment (`render.yaml` separate disks + owner DB role bypassing RLS), unhealthy worker container / missing stale-job recovery, and unescaped ReportLab XML PDF crashes.

Per audit policy, **DataVision AI is rated `NOT READY` for public multi-user production** until all HIGH-severity findings are remediated and re-tested.

| Readiness Dimension | Local Docker Dev | Public Cloud Production |
| --- | --- | --- |
| Core Analytics (Polars / DuckDB / Parquet) | **Verified (18/18 checks)** | Ready up to ~500k rows on 1 GB worker (1M rows peaked at 868.5 MB RSS) |
| Multi-Tenant Isolation & PostgreSQL RLS | **Verified (19/19 API, 12/12 DB, 14/14 RBAC)** | **Blocked** (`render.yaml` binds `datavision_owner`, bypassing RLS) |
| Auth, API Keys & Public Sharing | Partial | **Blocked** (API key scopes ignored, XFF rate-limit bypass, share PII insights leak) |
| Infrastructure & Operations | Partial (`worker` unhealthy) | **Blocked** (non-shared Render disks, no TLS/CSP, no Sentry, no retry/reaper) |
| Frontend Functional UX | Core flows work | Gaps (`/verify-email`, `/reset-password` routes missing, silent 403/500 mutations, no widget drag-and-drop) |

---

## 2. Verified Functionality (Executed Evidence)

The following capabilities were **executed and passed** during this audit:

- **Cross-Tenant API Isolation (19/19 blocked):** Org B owner received `404`/`403` attempting to read, preview, export (CSV/XLSX/PDF), clean, delete, inspect/cancel jobs, list/restore versions, list/delete shares, delete API keys, run NL assistant on Org A datasets, or spoof `X-Organization-Id`.
- **Direct PostgreSQL RLS Isolation (12/12 passed):** Querying as non-owner `datavision_app` (`rolsuper=f, rolbypassrls=f`) with `app.current_org_id` set to Org B or unset returned `0` rows across `workspaces`, `datasets`, `dataset_columns`, `data_profiles`, `dashboards`, `dashboard_widgets`, `dashboard_versions`, `share_links`, `analysis_jobs`, `ai_insights`, `api_keys`, and `audit_logs`.
- **RBAC Matrix (14/14 passed):** Verified `viewer`, `analyst`, `admin`, and `owner` permissions across dashboard CRUD, uploads, SQL connectors, API keys, and audit logs.
- **Data Engine Edge Cases (18/18 passed via scratch validation script):**
  - Ground-truth KPI math verified exactly (`sum=600.75`, `avg=200.25`, `non_null_cnt=3`, `rows=5`, `dups=1`, `missing=2`).
  - Excel multi-sheet detection (`Orders`, `Returns`, `Empty`) with empty sheet rejection.
  - JSON wrapped arrays (`{"data": [...]}`) and NDJSON parsed accurately.
  - Header-only CSV rejected cleanly.
  - Blank/duplicate headers deduplicated cleanly (`['column_1', 'Revenue', 'Revenue_duplicated_0', 'column_4']`).
  - Non-UTF-8 (`cp1250` bytes) auto-detected and decoded cleanly.
  - Null-heavy dataset (`missing_ratio=0.6333`, `quality_score=57.0`) flagged properly.
  - High-cardinality column (`10,000` distinct IDs) classified as `identifier`.
  - Currency (`$`, `€`, `£` + commas) and `%` columns coerced to `Float64`.
  - DuckDB SQL injection payload returned `[]` and left dataset intact; special quoted column names (`col"with"quote;drop`) handled safely.
  - DuckDB `SET allowed_paths` + `SET enable_external_access = false` verified in prior run to raise `PermissionException` on `/etc/passwd`.
  - XLSX zip-bomb (10 MB repetitive XML) rejected on compression ratio check; zip-slip (`../../evil.xml`) rejected.
  - Malformed JSON rejected.
- **Backup/Restore Dry Run:** `pg_dump --format=custom --no-owner datavision` produced a valid `190 KB` archive (`221` TOC entries verified via `pg_restore --list`).
- **Container Non-Root Execution:** `datavision-backend` and `datavision-worker` run as non-root user `datavision`.
- **Frontend XSS Static Check:** Zero occurrences of `dangerouslySetInnerHTML` or `innerHTML` in `frontend/src/`.
- **Prior Suite Baseline:** `pytest` 6/6 passed (incl. auth replay family revocation, CSV formula neutralization, PDF/XLSX export); frontend `vitest` 2/2 passed and `vite build` succeeded.

*Untested items (not marked passed):* Live Groq LLM API calls, live SMTP delivery, Google Sheets OAuth, live external PostgreSQL/MySQL connector round-trip, `pg_restore` into a clean blank database, multi-replica concurrent load testing (>10 concurrent users), and automated Playwright interactive drag/filter/edit E2E suite (built-in browser sandbox blocked POST on auth pages).

---

## 3. Security Findings

| ID | Severity | Area | Finding & Evidence |
| --- | --- | --- | --- |
| **SEC-01** | **HIGH** | API Key Authorization ([deps.py:67-106](file:///home/antigravity/datavision-ai/backend/app/api/deps.py#L67-L106)) | **`APIKey.scopes` is stored but never enforced.** Live exploit confirmed: an API key created with `scopes=["read:dashboards","read:datasets"]` belonging to an owner successfully executed `POST /api/v1/dashboards` → **`HTTP 201 Created`**. Read-only keys grant full write/admin/delete privileges of their owner. |
| **SEC-02** | **HIGH** | SQL Connector SSRF ([connectors.py:21-48](file:///home/antigravity/datavision-ai/backend/app/services/connectors.py#L21-L48)) | **`fetch_sql_table()` performs zero SSRF/IP validation** on `connection_url`. An org admin can connect to internal RFC1918 networks, `127.0.0.1`, cloud metadata hosts, or the platform's own `postgres:5432`. Also lacks `statement_timeout` and executes `SET TRANSACTION READ ONLY` without guaranteeing an explicit read-only transaction boundary. |
| **SEC-03** | **HIGH** | Public Share PII Leak ([share.py:59-97](file:///home/antigravity/datavision-ai/backend/app/api/routes/share.py#L59-L97)) | Live exploit confirmed on sensitive HR dataset (`salary`, `email`): (1) `AIInsight` rows mentioning sensitive columns are returned verbatim (`salary_in_insights=True`); (2) widgets referencing blocked sensitive columns are **not omitted** — DuckDB silently falls back to `COUNT(*)`, rendering misleading charts (`('Total Salary', 3)`) and null breakdowns. |
| **SEC-04** | **HIGH** | Rate Limit Bypass ([rate_limit.py:42-46](file:///home/antigravity/datavision-ai/backend/app/core/rate_limit.py#L42-L46)) | `_client_ip()` blindly trusts the leftmost client-supplied `X-Forwarded-For` header. Live exploit confirmed: **25 consecutive failed logins with spoofed `X-Forwarded-For` IPs yielded `0` HTTP `429` responses.** Limiter is also process-local (`--workers 2` doubles effective limit), and no per-account brute-force lockout exists. |
| **INF-01** | **HIGH** | Render Storage & RLS Bypass ([render.yaml](file:///home/antigravity/datavision-ai/render.yaml)) | (1) `datavision-api` and `datavision-worker` mount **separate** Render persistent disks at `/data` — uploaded files saved by the API will **never be visible** to the worker. (2) Both `DATABASE_URL` and `DATABASE_MIGRATION_URL` point to `datavision_owner` (`rolsuper=t, rolbypassrls=t`), **completely disabling PostgreSQL RLS** in Render deployments unless `datavision_app` is manually created and wired. |
| **SRE-01** | **HIGH** | Worker Health, Retries & Timeouts ([docker-compose.yml](file:///home/antigravity/datavision-ai/docker-compose.yml), [runner.py](file:///home/antigravity/datavision-ai/backend/app/worker/runner.py)) | Live `docker compose ps` shows `datavision-worker` is **`unhealthy` (`FailingStreak: 43`)** because it inherits port 8000 HTTP healthcheck from `backend/Dockerfile`. Furthermore, `max_attempts` is never used for retries, there is no stale `heartbeat_at` reaper if a worker dies mid-job, and `ANALYSIS_TIMEOUT_SECONDS` is only checked after `parse_file_to_polars()` returns (a hung parser runs indefinitely). |
| **SEC-05** | **MEDIUM** | REST Connector DNS Rebinding ([security.py:192-224](file:///home/antigravity/datavision-ai/backend/app/core/security.py#L192-L224)) | `validate_external_url()` resolves DNS before `httpx` performs a second DNS lookup (classic TOCTOU DNS rebinding window). Pinning the resolved IP or using a custom transport closes this gap. |
| **SEC-06** | **MEDIUM** | NL Assistant Sensitive Columns ([nl_assistant.py:153](file:///home/antigravity/datavision-ai/backend/app/services/nl_assistant.py#L153)) | `execute_widget_query()` is called without `blocked_columns`; while Groq planner prompts exclude sensitive column names, deterministic intent matching can still query sensitive columns directly and pass results to Groq synthesis (`nl_assistant.py:189`). |
| **SEC-07** | **MEDIUM** | ReportLab XML Crash ([exports.py:82-120](file:///home/antigravity/datavision-ai/backend/app/services/exports.py#L82-L120)) | Live exploit confirmed: unescaped `<` / `&` / markup inside dashboard titles or insights crashes PDF export with `ValueError: Parse error: saw </para> instead of expected </b>`. Needs `xml.sax.saxutils.escape()`. |
| **SEC-08** | **MEDIUM** | Sync Cleaning & Full-RAM Exports ([datasets.py:489-546](file:///home/antigravity/datavision-ai/backend/app/api/routes/datasets.py)) | `apply_cleaning_operation()` parses/rewrites Parquet synchronously in the API thread; `export_dataset()` loads full Parquet into RAM via `pl.read_parquet()` before streaming bytes. |
| **SEC-09** | **MEDIUM** | Multi-Sheet Delete Bug ([datasets.py:203-215](file:///home/antigravity/datavision-ai/backend/app/api/routes/datasets.py#L203-L215)) | Excel sheets 2–5 reuse `raw_path` inside sheet 1's directory. Deleting sheet 1 deletes the raw workbook referenced by sibling sheet datasets. |
| **SEC-10** | **MEDIUM** | Unwired Security/Observability Settings ([config.py](file:///home/antigravity/datavision-ai/backend/app/core/config.py), [main.py](file:///home/antigravity/datavision-ai/backend/app/main.py)) | `SENTRY_DSN` and `TRUSTED_HOSTS` exist in `Settings` but are **never initialized/wired** in `main.py` or `runner.py`. |
| **SEC-11** | **MEDIUM** | Refresh Drops Active Org ([auth.py:292-311](file:///home/antigravity/datavision-ai/backend/app/api/routes/auth.py#L292-L311)) | Live test confirmed: after `/auth/switch-org` to Org 2, calling `/auth/refresh` reverted `active_organization_id` back to Org 1 (`matches=False`). |
| **SEC-12** | **MEDIUM** | Unencrypted HTTP / Exposed Backend Port / Missing CSP ([docker-compose.yml](file:///home/antigravity/datavision-ai/docker-compose.yml), [nginx.conf](file:///home/antigravity/datavision-ai/frontend/nginx.conf)) | `docker-compose.yml` publishes backend port `8000` on `0.0.0.0` (bypassing Nginx); `nginx.conf` lacks TLS config, HSTS, CSP, and `limit_req_zone`. |
| **SEC-13** | **LOW** | User Enumeration & Orphaned Account State ([auth.py:417-534](file:///home/antigravity/datavision-ai/backend/app/api/routes/auth.py)) | `add_member` returns `404` for unregistered emails; `delete_account` deactivates user without revoking active `share_links` or cleaning orphaned personal org files; no `DELETE /organizations/members/{id}` endpoint exists. |
| **SEC-14** | **LOW** | DuckDB Filter Cast Returns 500 ([query_engine.py:116-119](file:///home/antigravity/datavision-ai/backend/app/services/query_engine.py#L116-L119)) | Invalid numeric filter values raise `duckdb.ConversionException`, returning HTTP `500` instead of `400`. |
| **SEC-15** | **LOW** | `localStorage` Tokens & XLSX XML Bomb Defense | JWT/refresh tokens reside in `localStorage` (prefer `HttpOnly; Secure; SameSite` cookies for higher XSS resilience). `max_zip_expansion_ratio * 3` allows up to `60×` expansion; `defusedxml` is not installed. |
| **SEC-16** | **LOW** | `mixed_date_formats` Parsing | Columns mixing `YYYY-MM-DD`, `MM/DD/YYYY`, and `YYYY/MM/DD` remain `String` because no single format reaches the 85% threshold. |

*Note on Excel/JSON memory:* `parse_file_to_polars()` loads `.xlsx` via `pandas.read_excel()` and `.json` via `read_text()` + `json.loads()` in full RAM rather than streaming.

---

## 4. Performance Benchmarks (Executed on This Host)

Measured with realistic 8-column sales CSVs (`order_id, order_date, product, region, channel, revenue, units, discount_pct`) via scratch script `phase4_bench.py` (4 vCPU, 15 GiB RAM Linux host):

| Rows | CSV Size | ZSTD Parquet Size | Parse (s) | To Parquet (s) | Profile (s) | Blueprint (s) | CPU (s) | DuckDB KPI (ms) | DuckDB Agg (ms) | DuckDB TS (ms) | CSV Export 100k cap (s) | Peak RSS (MB) |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **10,000** | 0.60 MB | 0.07 MB (8.6×) | 0.098 | 0.007 | 0.014 | 0.0001 | 0.15 | 56.8 | 42.7 | 39.0 | 0.098 (0.61 MB) | **316.8 MB** |
| **100,000** | 6.13 MB | 0.66 MB (9.3×) | 0.123 | 0.025 | 0.076 | 0.0001 | 0.36 | 42.1 | 43.8 | 62.5 | 0.884 (6.23 MB) | **383.4 MB** |
| **500,000** | 31.07 MB | 3.26 MB (9.5×) | 0.258 | 0.079 | 0.340 | 0.0001 | 1.12 | 64.2 | 52.1 | 73.1 | 1.034 (6.22 MB) | **597.6 MB** |
| **1,000,000** | 62.24 MB | 6.53 MB (9.5×) | 0.330 | 0.117 | 0.729 | 0.0004 | 2.32 | 67.1 | 68.1 | 99.2 | 0.934 (6.23 MB) | **868.5 MB** |

### Bottlenecks & Exhaustion Risks
1. **Worker Memory:** Processing 1M rows reached **868.5 MB peak RSS** (500k rows reached **597.6 MB**). A 512 MB container will OOM-kill on 500k–1M row uploads; a minimum **2 GB worker** (or Polars streaming `scan_csv` + `sink_parquet`) is required for 1M rows.
2. **Database Connection Pool Exhaustion:** PostgreSQL `max_connections = 100`. Backend defaults (`db_pool_size=10, db_max_overflow=20` × 2 uvicorn workers = `60` connections) + worker (`30`) = **`90` connections** from just one backend + one worker container. Scaling horizontally requires PgBouncer or reducing pool sizes.
3. **Docker Image Size:** `datavision-ai-backend` and `datavision-ai-worker` are each **1.23 GB** (`pytest` and test deps are bundled inside `requirements.txt`). Frontend Nginx image is **75.4 MB** (note: `nginx` master runs as `root`).
4. **No claims are made for 10M+ or 100M+ rows** (untested and would exceed single-node RAM limits under current eager parsing).

---

## 5. Multi-Tenant Isolation Results

- **API Layer:** 19/19 unauthorized cross-tenant actions blocked (`404`/`403`).
- **Database Layer (RLS):** 12/12 tenant tables isolated under non-owner `datavision_app` both for wrong `org_id` and unset `org_id`.
- **RBAC Layer:** 14/14 role boundary checks passed across `viewer`, `analyst`, `admin`, and `owner`.
- **Exceptions Requiring Fix:** `SEC-01` (API key scopes bypassed), `SEC-03` (public share leaks sensitive insights & substitutes row counts for blocked sensitive metrics), and `INF-01` (`render.yaml` uses owner DB role bypassing RLS).

---

## 6. Infrastructure Findings

- **Local Docker Stack:** `postgres`, `backend`, and `frontend` are healthy; `worker` is **unhealthy** (`SRE-01`). `env_file: .env.example` is referenced in `docker-compose.yml` (safe for dev only; prod overrides must not inherit dev defaults).
- **Backup & Restore:** `pg_dump` custom-format archive verified (`190 KB`, `221` TOC entries). Full restore into a clean database and automated Parquet backup cron remain untested.
- **Public Cloud (Render) Readiness:** **NOT READY** — separate persistent disks prevent worker access to API uploads, and `datavision_owner` bypasses RLS. Must switch Parquet storage to S3/R2 (or a shared filesystem) and provision `datavision_app` (`NOBYPASSRLS`).
- **Git Hygiene:** `.env` and `storage/` are properly gitignored and untracked.

---

## 7. External Integration Status

| Integration | Status | Evidence |
| --- | --- | --- |
| **Groq API** | **Not live-tested (key absent)** | `GROQ_API_KEY` is empty in `.env` (14 bytes = key name + newline). Code implements configurable model, JSON mode, retries with backoff, PII-safe metadata summary, and clean deterministic fallback (`provider="deterministic"`). |
| **SMTP Email** | **Not live-tested (console mode)** | `EMAIL_BACKEND=console`; emails write to `tmp/outbox/emails.jsonl` in dev and log a warning in prod. No real emails were sent. |
| **Google Sheets** | **Interface stub** | Returns `status: "coming_soon"` with required OAuth env vars documented. |
| **Sentry** | **Unwired** | `SENTRY_DSN` setting exists in `config.py` but `sentry_sdk` is neither installed nor initialized. |

---

## 8. Frontend & UX Audit Findings

- **Missing Auth Action Routes:** Backend emails link to `/verify-email?token=...` and `/reset-password?token=...`, but neither route exists in [App.tsx](file:///home/antigravity/datavision-ai/frontend/src/App.tsx) (both fall back to `/login`), and `AuthPage` has no "Forgot password?" trigger.
- **Silent Mutation Failures:** Mutating calls in [DashboardViewPage.tsx](file:///home/antigravity/datavision-ai/frontend/src/pages/DashboardViewPage.tsx) (`saveRename`, `handleChangeWidgetType`, `handleResizeWidget`, `handleMoveWidget`, `handleDeleteWidget`, `handleAddWidget`, `createShare`, `revokeShare`, `restoreVersion`) lack `try/catch` error toasts.
- **Role-Aware UI Gating Missing:** `Customize`, `Share`, `Add chart`, and cleaning `Apply` controls are visible to `viewer` accounts even though backend rejects them with `403`.
- **No Mouse Drag-and-Drop on Dashboard Grid:** Reordering uses left/right arrow buttons rather than drag-and-drop.
- **No Per-Widget Filter UI & No Create-Org Button:** Supported by backend, not yet exposed in the UI.
- **Large Initial JS Bundle:** Single `1.3 MB` minified bundle (`422.7 KB` gzipped) with no route-level code splitting or modular ECharts imports.
- **Note on Prior Visual Fix:** Public share page 12-col grid gap, compact histogram bin labels, humanized widget titles, and scatter y-axis spacing were fixed in source before this audit; full interactive desktop/mobile Playwright E2E testing remains recommended post-remediation.

---

## 9. Prioritized Remediation Plan

### P0 — Mandatory Before Any Public Production Launch
1. **Enforce `APIKey.scopes`** in `deps.py` / route dependencies (`SEC-01`).
2. **Add SSRF/IP pinning + query `statement_timeout` + strict read-only transaction** to SQL connector and DNS-pinned transport to REST connector (`SEC-02`, `SEC-05`).
3. **Fix public share privacy & accuracy:** filter out `AIInsight` items referencing sensitive columns and omit (do not substitute `COUNT(*)`) widgets targeting sensitive columns (`SEC-03`).
4. **Harden rate limiting:** trust `X-Forwarded-For` only from configured reverse proxies, add Redis-backed shared limiter for multi-worker/multi-node deploys, and add per-account login backoff (`SEC-04`).
5. **Fix `render.yaml` & Cloud Storage:** implement S3/R2 Parquet backend (so API and Worker share files) and bind `DATABASE_URL` to non-owner `datavision_app` (`INF-01`).
6. **Fix worker healthcheck, retries, stale-job reaper, and subprocess timeout:** override `worker` healthcheck in `docker-compose.yml` (heartbeat file check), implement retry loop up to `max_attempts`, reap stale `running` jobs, and enforce `ANALYSIS_TIMEOUT_SECONDS` via subprocess (`SRE-01`).

### P1 — High-Value Reliability & UX Hardening
7. Escape all user/dataset strings in ReportLab `Paragraph()` using `xml.sax.saxutils.escape()` (`SEC-07`).
8. Block sensitive columns in `nl_assistant.py` or gate sensitive queries behind explicit role check (`SEC-06`).
9. Preserve `active_organization_id` on `RefreshToken` rows so `/auth/refresh` keeps the switched org (`SEC-11`).
10. Wire `TrustedHostMiddleware`, Sentry SDK (if `SENTRY_DSN` set), Nginx TLS/CSP/HSTS/`limit_req_zone`, and remove public host port `8000` binding in prod compose (`SEC-10`, `SEC-12`).
11. Move `apply_cleaning_operation` to background worker and stream CSV exports (`SEC-08`); isolate multi-sheet Excel raw file paths (`SEC-09`).
12. Add `/verify-email` and `/reset-password` pages, "Forgot password?" flow, `try/catch` error toasts on all mutations, role-gated UI buttons, and drag-and-drop widget reordering.

### P2 — Performance & Hygiene
13. Convert large CSV ingestion to `pl.scan_csv()` + `sink_parquet()` to cut 1M-row peak RSS well below 512 MB.
14. Lower SQLAlchemy pool size (or add PgBouncer) and split `requirements-dev.txt` to shrink Docker images.
15. Add route-level `React.lazy` splitting and tree-shaken ECharts imports; catch `duckdb.ConversionException` as HTTP `400`; add `DELETE /auth/organizations/members/{id}` and revoke share links on account deletion; move tokens to `HttpOnly; Secure` cookies.

---

## 10. Final Deployment Verdict

### **`NOT READY`**

DataVision AI's analytical engine, PostgreSQL RLS schema, and UI foundation are solid and proven on local Docker, **but public multi-user production deployment must wait until P0 items `SEC-01`, `SEC-02`, `SEC-03`, `SEC-04`, `INF-01`, and `SRE-01` are remediated and re-verified.**

*No application source files were modified during this audit.*
