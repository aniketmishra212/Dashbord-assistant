# Deployment Guide — DataVision AI

## Required Environment Variables (Production)

| Variable | Description |
| --- | --- |
| `APP_ENV` | Set to `production` (strict secret validation, disables `/docs`, enforces HSTS & fail-closed Redis limiter) |
| `DATABASE_URL` | PostgreSQL URL using **non-owner `datavision_app` role (`NOBYPASSRLS`)** — mandatory for RLS enforcement |
| `DATABASE_MIGRATION_URL` | PostgreSQL owner URL used strictly by `alembic upgrade head` |
| `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` | Default `5` / `5` (keeps total connections safely under PG `max_connections=100`; add PgBouncer for multi-replica scale) |
| `REDIS_URL` | Managed Redis / Render Key Value URL for shared distributed rate limiting |
| `RATE_LIMIT_BACKEND` | Set to `redis` in production (`RATE_LIMIT_FAIL_CLOSED=true`) |
| `TRUSTED_HOSTS` | Comma-separated allowed `Host` headers (e.g. `api.yourdomain.com`) |
| `TRUSTED_PROXY_CIDRS` | Exact CIDR(s) of your reverse proxy/load balancer so `X-Forwarded-For` cannot be spoofed |
| `STORAGE_BACKEND` | Set to `s3` for multi-service cloud deployments (Cloudflare R2 / AWS S3 / MinIO); `local` for single-host Compose only |
| `S3_ENDPOINT_URL`, `S3_BUCKET`, `S3_REGION`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY` | S3-compatible object storage credentials (shared by API and Worker) |
| `JWT_SECRET_KEY` | Random >= 32-char secret (`python -c "import secrets; print(secrets.token_urlsafe(48))"`) |
| `ENCRYPTION_KEY` | Fernet key (`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`) |
| `CORS_ORIGINS` | Comma-separated allowed frontend origins |
| `FRONTEND_URL` | Canonical frontend URL for `/verify-email` and `/reset-password` links |
| `GROQ_API_KEY` / `GROQ_MODEL` | Optional Groq API key (`llama-3.3-70b-versatile`). Without it, deterministic rules run transparently |
| `SMTP_HOST`, `SMTP_USER`, `SMTP_PASSWORD`, `EMAIL_BACKEND=smtp` | Required for live verification & password-reset emails |
| `SENTRY_DSN` | Optional Sentry DSN for error monitoring (`send_default_pii=False`) |

## Database Migrations & RLS Role Setup (Managed PostgreSQL)

1. Provision PostgreSQL 16.
2. Run migrations using the **owner** URL:
   ```bash
   DATABASE_MIGRATION_URL="postgresql+psycopg://owner:pass@host:5432/datavision" alembic upgrade head
   ```
3. Run `deploy/postgres/setup_app_role.sql` (after setting a strong password) to create `datavision_app` with `NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS` and grant least-privilege table/function access.
4. Confirm RLS role posture returns `rolsuper=f` and `rolbypassrls=f`:
   ```sql
   SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = 'datavision_app';
   ```
5. Bind `DATABASE_URL` on both API and Worker services strictly to `datavision_app`.

## Docker Compose Deployment

- **Local Development (with Redis + healthy worker + loopback-only API):**
  ```bash
  docker compose up --build -d
  ```
- **Production Override (removes exposed DB & API host ports, enforces `APP_ENV=production` & `STORAGE_BACKEND=s3`):**
  ```bash
  docker compose -f docker-compose.yml -f docker-compose.prod.yml up --build -d
  ```
  Terminate TLS/HTTPS at your load balancer or reverse proxy (Caddy/Traefik/Cloudflare/ALB) in front of `frontend:80`.

## Worker Sizing & Reliability

- Worker uses a dedicated heartbeat healthcheck (`python -m app.worker.healthcheck`) — never HTTP port 8000.
- Automatic exponential backoff retries (`max_attempts`), stale-heartbeat reaper (`reap_stale_analysis_jobs`), and killable subprocess parsing timeout (`ANALYSIS_TIMEOUT_SECONDS`) are active.
- Measured 1M-row CSV peak RSS is **868.5 MB**; allocate **at least 2 GB RAM** to worker containers handling 500k–1M row uploads.
