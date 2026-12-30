# DataVision AI — Cloud Deployment Checklist (Render + Cloudflare R2)

> **Status:** **NOT YET DEPLOYED.** External cloud accounts, secrets, buckets, managed databases, Redis, SMTP, and Groq API credentials have **not** been provisioned or live-verified. Do not treat this checklist as evidence of a live deployment.

**Repository Branch:** `production-remediation-p0-p1`  
**Blueprint File:** [`render.yaml`](../render.yaml)  
**DB Role Bootstrap:** [`deploy/postgres/setup_app_role.sql`](../deploy/postgres/setup_app_role.sql)  
**Related Docs:** [`DEPLOYMENT.md`](DEPLOYMENT.md), [`BACKUP_AND_RESTORE.md`](BACKUP_AND_RESTORE.md), [`P0_P1_REMEDIATION_REPORT.md`](P0_P1_REMEDIATION_REPORT.md)

---

## 1. Required Accounts & External Services

| Service | Purpose | Required for Go-Live? |
| --- | --- | --- |
| **GitHub / GitLab** | Source repository connected to Render Blueprint | Yes |
| **Render** | Hosts `datavision-web` (Static Site), `datavision-api` (Web Service), `datavision-worker` (Background Worker), `datavision-pg` (Managed PostgreSQL 16), `datavision-redis` (Managed Key Value / Redis) | Yes |
| **Cloudflare R2** *(or AWS S3)* | Private S3-compatible object storage shared by `datavision-api` and `datavision-worker` for raw uploads and Parquet files | Yes |
| **Transactional SMTP Provider** *(e.g. Postmark, Resend, SES, Mailgun)* | Sends email verification and password reset emails (`EMAIL_BACKEND=smtp`) | Yes (for real user onboarding) |
| **Custom Domain / DNS** *(recommended)* | TLS custom domains (`app.yourdomain.com`, `api.yourdomain.com`), optional Cloudflare DNS | Recommended |
| **Groq Cloud** | LLM semantic analysis & NL assistant explanations (`GROQ_API_KEY`); deterministic statistical fallback remains active without it | Optional |
| **Sentry** | Error monitoring (`SENTRY_DSN`, configured with `send_default_pii=False`) | Optional |

---

## 2. Target Cloud Architecture & Connectivity

| Component | Render Service / Type | Public? | Notes |
| --- | --- | --- | --- |
| Frontend | `datavision-web` (`type: web`, `runtime: static`) | Yes (HTTPS) | Builds `frontend/dist` with `VITE_API_BASE_URL`; serves SPA rewrite + security headers |
| Backend API | `datavision-api` (`type: web`, `runtime: docker`, `plan: 0.5c-512mb`) | Yes (HTTPS) | FastAPI + Uvicorn `--workers 2`; `preDeployCommand: alembic upgrade head`; health check `/health/ready` |
| Background Worker | `datavision-worker` (`type: worker`, `runtime: docker`, `plan: 1c-2g`) | **No** (no inbound port) | Runs `python -m app.worker.runner`; **2 GB RAM** sized for 1M-row benchmark (868.5 MB peak RSS) |
| PostgreSQL 16 | `datavision-pg` (`databases`, `plan: 0.5c-1g`) | **No** (internal network) | Owner role `datavision_owner` for migrations only; runtime uses `datavision_app` (`NOBYPASSRLS`) |
| Key Value / Redis | `datavision-redis` (`type: keyvalue`, `plan: 256mb`) | **No** (`ipAllowList: []`) | Shared distributed sliding-window rate limiter & login lockout store; `allkeys-lru` |
| Object Storage | Cloudflare R2 / AWS S3 private bucket | **No** (private API auth only) | Scoped to `{S3_PREFIX}/{org_id}/{dataset_id}/...`; zero public bucket access |

> **Job coordination clarification:** Background job queueing, retries (`attempt_count`, `max_attempts`, `next_run_at`), `FOR UPDATE SKIP LOCKED` claiming, and stale-job reaping are coordinated atomically in **PostgreSQL** (`claim_next_analysis_job`, `reap_stale_analysis_jobs`), **not** Redis. Redis is used exclusively for distributed rate limiting and brute-force lockout across API replicas.

---

## 3. Required Environment Variables

**Never commit secrets to Git or `render.yaml`.** Generate strong secrets locally and paste them directly into the Render Dashboard:

```bash
# JWT_SECRET_KEY (>= 32 chars)
python3 -c "import secrets; print(secrets.token_urlsafe(48))"

# ENCRYPTION_KEY (Fernet 32-byte urlsafe base64 — MUST match on API and Worker!)
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"

# APP_DB_PASSWORD (for datavision_app role)
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

### A. `datavision-api` (Web Service)

| Variable | Value / Format | Secret? |
| --- | --- | --- |
| `APP_ENV` | `production` | No |
| `DEBUG` | `false` | No |
| `COOKIE_SECURE` | `true` | No |
| `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` | `5` / `5` *(max 10 conns/worker × 2 workers = 20)* | No |
| `DATABASE_URL` | `postgresql+psycopg://datavision_app:<APP_PW>@<INTERNAL_PG_HOST>:5432/datavision` | **Yes** |
| `DATABASE_MIGRATION_URL` | Auto-wired from `datavision-pg` (`datavision_owner`); `postgres://`/`postgresql://` auto-normalized to `postgresql+psycopg://` | **Yes** |
| `REDIS_URL` | Auto-wired from `datavision-redis` (use `rediss://...` if external TLS Redis) | **Yes** |
| `RATE_LIMIT_BACKEND` | `redis` | No |
| `RATE_LIMIT_FAIL_CLOSED` | `true` | No |
| `TRUSTED_PROXY_CIDRS` | `10.0.0.0/8,172.16.0.0/12` *(verify Render edge proxy CIDRs against actual logs)* | No |
| `TRUSTED_HOSTS` | `datavision-api.onrender.com,api.yourdomain.com` *(exact hostnames, no scheme)* | No |
| `CORS_ORIGINS` | `https://datavision-web.onrender.com,https://app.yourdomain.com` | No |
| `FRONTEND_URL` | `https://app.yourdomain.com` *(no trailing slash)* | No |
| `STORAGE_BACKEND` | `s3` | No |
| `S3_ENDPOINT_URL` | R2: `https://<account_id>.r2.cloudflarestorage.com` / AWS S3: empty | No |
| `S3_BUCKET` | `<private-bucket-name>` | No |
| `S3_REGION` | `auto` (R2) or bucket region (AWS S3) | No |
| `S3_PREFIX` | `datavision` | No |
| `S3_ACCESS_KEY_ID` | R2/S3 token scoped strictly to this bucket | **Yes** |
| `S3_SECRET_ACCESS_KEY` | R2/S3 secret key | **Yes** |
| `MAX_UPLOAD_MB` | `100` | No |
| `ALLOW_PRIVATE_CONNECTOR_HOSTS` | `false` | No |
| `JWT_SECRET_KEY` | Auto-generated (`generateValue: true`) or strong ≥48-char random value | **Yes** |
| `ENCRYPTION_KEY` | Fernet key (**identical** on API and Worker) | **Yes** |
| `EMAIL_BACKEND` | `smtp` | No |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM_EMAIL`, `SMTP_USE_TLS` | Provider SMTP credentials (`587` + `true` for STARTTLS) | **Yes** |
| `GROQ_API_KEY` | Optional (`gsk_...`); empty triggers deterministic fallback | **Yes** |
| `GROQ_MODEL` | `llama-3.3-70b-versatile` | No |
| `SENTRY_DSN` | Optional (`send_default_pii=False`) | **Yes** |

### B. `datavision-worker` (Background Worker)

| Variable | Value / Format | Secret? |
| --- | --- | --- |
| `APP_ENV`, `DEBUG` | `production`, `false` | No |
| `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` | `4` / `4` *(max 8 conns)* | No |
| `DATABASE_URL` | **Same** non-owner `datavision_app` URL as API | **Yes** |
| `STORAGE_BACKEND`, `S3_ENDPOINT_URL`, `S3_BUCKET`, `S3_REGION`, `S3_PREFIX`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY` | **Same** bucket & credentials as API | **Yes** |
| `ENCRYPTION_KEY` | **Same** Fernet key as API | **Yes** |
| `MAX_UPLOAD_MB`, `ANALYSIS_TIMEOUT_SECONDS`, `WORKER_STALE_JOB_SECONDS` | `100`, `120`, `180` | No |
| `ALLOW_PRIVATE_CONNECTOR_HOSTS` | `false` | No |
| `GROQ_API_KEY`, `GROQ_MODEL`, `SENTRY_DSN` | Same as API (optional) | **Yes** |
| `WORKER_ID` | Unique per worker instance (e.g., `render-worker-1`) | No |

### C. `datavision-web` (Static Site)

| Variable | Value / Format |
| --- | --- |
| `VITE_API_BASE_URL` | `https://datavision-api.onrender.com/api/v1` *(or `https://api.yourdomain.com/api/v1`)* |

> **Important:** `VITE_API_BASE_URL` is baked into the static bundle at build time. Trigger a manual rebuild of `datavision-web` whenever you change it.

---

## 4. Infrastructure & Storage Setup

### Step A — Cloudflare R2 (or AWS S3) Private Bucket
1. Create a **private** bucket (e.g. `datavision-prod-data`).
2. **Verify public access is DISABLED:**
   - Do **not** enable `r2.dev` public subdomain.
   - Do **not** attach any public custom domain or public bucket policy (`Principal: "*"`).
3. Create a dedicated API token / IAM policy scoped **only** to this bucket with `Object Read & Write` (no admin/list-all-buckets permission):
   - AWS S3 IAM actions: `s3:GetObject`, `s3:PutObject`, `s3:DeleteObject`, `s3:ListBucket` scoped to `arn:aws:s3:::<bucket>` and `arn:aws:s3:::<bucket>/datavision/*`.
4. Enable bucket-level encryption at rest (R2 encrypts at rest by default; AWS S3: SSE-S3 or SSE-KMS).
5. **Recommended lifecycle rule:** Set an abort-incomplete-multipart-upload rule (e.g., 1 day). Note that local ephemeral `s3_cache` files inside Render containers are cleared on redeploy; periodic TTL/LRU pruning inside `storage.py` is tracked as a post-launch hardening item for high-volume workloads.
6. Confirm tenant isolation invariant: every key stored by `StorageBackend` uses `{S3_PREFIX}/{org_id}/{dataset_id}/<file>` and calls `_assert_s3_tenant_key(..., org_id=...)` on every read and delete.

### Step B — Render Blueprint Provisioning
1. Push the approved release commit to the deployment branch.
2. In Render Dashboard → **New → Blueprint** → select the repository and branch containing `render.yaml`.
3. Review every plan ID in the Render preview (current canonical IDs in `render.yaml`: `256mb`, `0.5c-512mb`, `1c-2g`, `0.5c-1g`).
4. Populate all `sync: false` secrets before approving the first sync. Note that `DATABASE_URL` cannot be created until **Step C** completes (first boot of `datavision-api` / `datavision-worker` will intentionally wait/fail validation if `DATABASE_URL` is missing or contains `dev_pw`/`change_me`).

### Step C — PostgreSQL Setup & Non-Owner Runtime Role (`NOBYPASSRLS`)
1. Wait for `datavision-pg` to become **Available**.
2. Copy the **External** (temporarily, for one-shot admin setup) or run via Render Shell using `DATABASE_MIGRATION_URL` (`datavision_owner`):
   ```bash
   # 1. Run schema migrations non-destructively (creates tables, RLS policies, functions)
   DATABASE_MIGRATION_URL="<owner_url>" alembic upgrade head

   # 2. Replace <STRONG_APP_PASSWORD> in a temporary copy (NEVER commit it!) and run:
   psql "<owner_url>" -v ON_ERROR_STOP=1 -f /tmp/setup_app_role.sql
   rm -f /tmp/setup_app_role.sql
   ```
3. **Verify role posture** (must show `rolsuper = f`, `rolbypassrls = f`, `rolcreatedb = f`, `rolcreaterole = f`):
   ```sql
   SELECT rolname, rolsuper, rolbypassrls, rolcreatedb, rolcreaterole
   FROM pg_roles WHERE rolname = 'datavision_app';
   ```
4. **Verify RLS enforcement as `datavision_app`** (must return `0` rows without `app.current_org_id`):
   ```sql
   SELECT count(*) FROM datasets;
   SELECT count(*) FROM dashboards;
   ```
5. Set `DATABASE_URL` on **both** `datavision-api` and `datavision-worker` to the **internal** PostgreSQL hostname using `datavision_app:<STRONG_APP_PASSWORD>`.
6. **Connection budget check:**
   - API (`2` workers × `5+5` pool) = max `20` connections
   - Worker (`1` process × `4+4` pool) = max `8` connections
   - Total peak = `28` connections (leaves comfortable headroom below standard PostgreSQL `max_connections` ~`97–100`).
7. Ensure automated backups / PITR are enabled on `datavision-pg` and follow [`BACKUP_AND_RESTORE.md`](BACKUP_AND_RESTORE.md).

### Step D — Redis / Key Value Verification
1. Confirm `datavision-redis` has **`ipAllowList: []`** (internal private network only; no public access).
2. Confirm `REDIS_URL` is auto-wired to `datavision-api` via `fromService` (if using an external managed Redis like Upstash/ElastiCache, require password auth + **`rediss://`** TLS).
3. Confirm `RATE_LIMIT_BACKEND=redis` and `RATE_LIMIT_FAIL_CLOSED=true` (if Redis disconnects in production, rate-limited endpoints safely return HTTP `503` rather than silently failing open).
4. Note: `maxmemoryPolicy: allkeys-lru` prevents OOM crashes under abusive traffic spikes.

---

## 5. Recommended Deployment Order

1. **Provision Cloudflare R2 / S3 private bucket** and scoped credentials.
2. **Provision SMTP credentials** (and optional Groq API key + Sentry DSN).
3. **Create Render Blueprint** (`datavision-pg`, `datavision-redis`, `datavision-api`, `datavision-worker`, `datavision-web`).
4. **Run `alembic upgrade head`** with `DATABASE_MIGRATION_URL` (owner role).
5. **Run `deploy/postgres/setup_app_role.sql`** to create `datavision_app` (`NOBYPASSRLS`) and verify RLS returns `0` rows without tenant context.
6. **Set `DATABASE_URL` (`datavision_app`)** and all remaining `sync: false` env vars on `datavision-api` and `datavision-worker`.
7. **Deploy `datavision-api`** (confirm `/health/ready` returns `200 OK`) and **`datavision-worker`** (confirm logs show `Worker started` and heartbeat writes cleanly).
8. **Set `VITE_API_BASE_URL`**, `CORS_ORIGINS`, `FRONTEND_URL`, and `TRUSTED_HOSTS` to exact HTTPS domains, then deploy/rebuild **`datavision-web`** and **`datavision-api`**.
9. **Attach custom domains & verify HTTPS certificates** across frontend and API.
10. **Run Post-Deploy Smoke Tests** (Section 7).

---

## 6. Security Pre-Flight Checklist

- [ ] **HTTPS enforced** on frontend and API; HSTS header returned (`max-age=63072000; includeSubDomains; preload`).
- [ ] **Trusted Hosts** (`TRUSTED_HOSTS`) lists only exact production hostnames (no `*`).
- [ ] **CORS** (`CORS_ORIGINS`) lists only exact `https://` frontend origin(s) (no `*`, no `http://localhost`).
- [ ] **Trusted Proxy CIDRs** (`TRUSTED_PROXY_CIDRS`) verified against actual Render inbound peer IP in request logs (so spoofed `X-Forwarded-For` cannot bypass rate limits).
- [ ] **Auth token posture acknowledged:** Current frontend stores JWT access/refresh tokens in `localStorage` (`COOKIE_SECURE=true` is set for future cookie-based sessions; migrating tokens to `HttpOnly; Secure; SameSite` cookies is a tracked post-launch hardening item).
- [ ] **Public registration security:** Rate-limited (`RATE_LIMIT_AUTH_PER_MINUTE=20`, per-account lockout `10 / 5min`), Argon2id hashing, email verification token sent via SMTP. *(Consider adding CAPTCHA/bot check or invite-only toggle if abuse occurs after launch.)*
- [ ] **No exposed internal ports:** `datavision-worker`, `datavision-pg`, and `datavision-redis` (`ipAllowList: []`) have no public ingress.
- [ ] **Non-root containers:** `backend/Dockerfile` runs API and Worker as non-root user `datavision`.
- [ ] **Secrets hygiene:** `.env` is ignored; zero secrets in Git, `render.yaml`, or Docker build args; `ENCRYPTION_KEY` matches on API and Worker; `JWT_SECRET_KEY` is ≥32 random chars.
- [ ] **SQL/REST connector protection:** `ALLOW_PRIVATE_CONNECTOR_HOSTS=false`.

---

## 7. Post-Deploy Smoke Tests

Run against the live HTTPS URLs after deployment:

1. **API Readiness:** `curl -sS https://<api-host>/health/ready` → HTTP `200`, `database: ok`, `storage: ok`.
2. **TrustedHost Rejection:** `curl -sS -o /dev/null -w "%{http_code}\n" -H "Host: evil.example.com" https://<api-host>/health/live` → HTTP `400` *(or blocked by Render edge)*.
3. **Swagger Disabled in Prod:** `curl -sS -o /dev/null -w "%{http_code}\n" https://<api-host>/docs` → HTTP `404`.
4. **End-to-End Flow:** Register test user → verify email delivered via SMTP → log in → upload small CSV → confirm `datavision-worker` processes job to `completed` (verifies **shared R2/S3** between API & Worker!) → confirm dashboard renders real metrics → export CSV/XLSX/PDF (including `< > &` characters).
5. **Tenant Isolation Check:** Create a second user in Org B; verify Org B gets `404`/`403` on Org A dataset & dashboard IDs and cannot read Org A objects.
6. **Public Share Privacy Check:** Share a dataset containing `salary`/`email` columns; confirm sensitive widgets & insights are omitted and the privacy warning banner appears.
7. **Rate-Limit / Lockout Check:** Send 12 failed logins for a non-existent test email; confirm HTTP `429` triggers via Redis.

---

## 8. Rollback Procedure

1. **Application rollback (code):** In Render Dashboard → service **Events / Deploys** → select the previous known-good deploy → **Rollback to this deploy** (for `datavision-api`, `datavision-worker`, and `datavision-web`).
2. **Database migration rollback:** Only run `alembic downgrade -1` if the migration is verified backward-safe and **after** taking a fresh `pg_dump` backup. Prefer forward-fix migrations in production to avoid data loss.
3. **Secrets / compromised key rotation:** Rotate `JWT_SECRET_KEY` (forces re-login), R2/S3 keys, or SMTP credentials immediately in Render Dashboard; rotating `ENCRYPTION_KEY` requires re-encrypting stored connector credentials first.
4. **Emergency maintenance / Redis outage:** Note that with `RATE_LIMIT_FAIL_CLOSED=true`, Redis loss pauses rate-limited endpoints (`503`) rather than allowing brute force. Restore `datavision-redis` before reopening traffic.

---

## 9. Estimated Monthly Infrastructure Costs

> **Disclaimer:** Prices below are sourced from publicly published vendor pricing documentation as of **December 2026** and are **estimates only** — verify exact totals in the Render and Cloudflare billing dashboards before provisioning. No resources have been created or billed.

| Component | Tier / Plan | Published Reference Rate | Notes |
| --- | --- | --- | --- |
| **Render Workspace** | Hobby (1 seat, 5 GB bandwidth) / Pro (unlimited seats, 25 GB bandwidth) | `$0/mo` (Hobby) or `$25/mo` (Pro) | Overage bandwidth ~$0.15/GB |
| `datavision-web` | Static Site | `$0/mo` (within workspace bandwidth) | Global CDN + TLS included |
| `datavision-api` | `0.5c-512mb` (0.5 CPU, 512 MB RAM) | `~$7/mo` | Upgrade to `1c-2g` (`~$25/mo`) under load |
| `datavision-worker` | `1c-2g` (1 CPU, 2 GB RAM) | `~$25/mo` | Sized for 1M-row uploads (868.5 MB peak RSS) |
| `datavision-pg` | `0.5c-1g` (0.5 CPU, 1 GB RAM) | `~$19/mo` + `$0.30/GB-mo` storage | `0.1c-256mb` (`~$6/mo`) only for tiny dev pilots |
| `datavision-redis` | `256mb` (`starter` Key Value) | `~$10/mo` | Persistence enabled, private network |
| **Cloudflare R2** | Standard Storage | First 10 GB-mo free; **`$0.0185/GB-mo`** for new pay-as-you-go subs from Jan 1, 2027 *(was `$0.015/GB-mo`)*; `$0` egress | Class A: `$4.50/M` (1M free); Class B: `$0.36/M` (10M free) |
| **SMTP / Groq / Sentry** | Usage-based / Free tiers | Variable (`$0+`) | Verify vendor pricing before enabling |
| **Estimated Baseline Total** | **Hobby workspace + recommended specs (excl. optional APIs/storage overage)** | **`~$61/mo` + PG storage** *(or `~$86/mo` on Pro workspace)* | Subject to vendor pricing changes |
