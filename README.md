# DataVision AI

**Universal AI-Powered Dashboard & Business Intelligence Platform**

Upload any structured dataset (CSV, TSV, XLSX, XLS, JSON, multi-sheet Excel, multi-CSV merge, read-only SQL, or REST API) and DataVision AI automatically profiles the data, detects its business domain, computes deterministic KPIs and insights via Polars + DuckDB + Apache Parquet, and builds an interactive BI dashboard.

## Architecture

- **Frontend:** React 18, TypeScript, Vite, Tailwind CSS, Apache ECharts, React Router
- **Backend API:** Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2.0, Alembic
- **Database:** PostgreSQL 16 with **FORCE Row-Level Security (RLS)** on all tenant-scoped tables + `FOR UPDATE SKIP LOCKED` job queue
- **Analytics Engine:** Polars (ingestion/profiling/correlations/outliers), DuckDB (parameterized read-only queries), ZSTD Apache Parquet storage
- **AI Intelligence:** Groq API (`llama-3.3-70b-versatile` configurable) with strict JSON schema validation + transparent deterministic fallback when `GROQ_API_KEY` is unset
- **Security:** Argon2id passwords, JWT + opaque refresh token rotation with replay family revocation, RBAC (`owner`/`admin`/`analyst`/`viewer`), SSRF IP blocking, magic-byte & zip-bomb upload checks, CSV formula-injection escaping, Fernet-encrypted connector secrets, audit logging

## Quick Start (Docker Compose)

```bash
cp .env.example .env
# Edit .env with strong random JWT_SECRET_KEY, ENCRYPTION_KEY, DB passwords, and optional GROQ_API_KEY
docker compose up --build -d
```

- Web UI: `http://localhost:8080`
- Backend API: `http://localhost:8000`
- Health Check: `http://localhost:8000/health/ready`

## Local Development

```bash
# 1. Start PostgreSQL 16
docker compose up -d postgres

# 2. Backend setup & migrations
cd backend
uv venv .venv && uv pip install --python .venv/bin/python -r requirements.txt
.venv/bin/alembic upgrade head
.venv/bin/uvicorn app.main:app --reload --port 8000

# 3. Background Worker (separate terminal)
cd backend
.venv/bin/python -m app.worker.runner

# 4. Frontend (separate terminal)
cd frontend
npm install
npm run dev
```

## Running Tests

```bash
# Backend integration, RLS, security, export & analytics tests
cd backend && PYTHONPATH=. .venv/bin/pytest -v

# Frontend unit & component tests + production build
cd frontend && npm test && npm run build
```

## Documentation

- [Deployment & Render Guide](docs/DEPLOYMENT.md)
- [Backup & Restore Runbook](docs/BACKUP_AND_RESTORE.md)
