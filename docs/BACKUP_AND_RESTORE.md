# Backup & Restore Runbook

## 1. PostgreSQL Backup

Run backups with the owner/migration connection string (`DATABASE_MIGRATION_URL`) so all tenant tables are included:

```bash
pg_dump --format=custom --no-owner "$DATABASE_MIGRATION_URL" > "datavision_$(date +%Y%m%d_%H%M%S).dump"
```

Verify archive integrity immediately after dump:

```bash
pg_restore --list datavision_YYYYMMDD_HHMMSS.dump | head -n 20
```

## 2. Parquet & Raw Upload Storage Backup

- **Local Compose (`STORAGE_BACKEND=local`):**
  ```bash
  tar -czf "datavision_storage_$(date +%Y%m%d_%H%M%S).tar.gz" -C /data storage
  ```
- **Cloud (`STORAGE_BACKEND=s3` — AWS S3 / Cloudflare R2):**
  Enable bucket versioning and cross-region replication or scheduled lifecycle backups on the `S3_PREFIX` prefix.

## 3. Restore Procedure

```bash
# 1. Restore database schema & rows
pg_restore --clean --if-exists --no-owner -d "$DATABASE_MIGRATION_URL" datavision_YYYYMMDD_HHMMSS.dump

# 2. Re-apply migrations & SECURITY DEFINER functions
alembic upgrade head

# 3. Ensure non-owner runtime role grants & NOBYPASSRLS are intact
psql "$DATABASE_MIGRATION_URL" -f deploy/postgres/setup_app_role.sql

# 4. Restore Parquet storage (local mode)
tar -xzf datavision_storage_YYYYMMDD_HHMMSS.tar.gz -C /data
```

## 4. Verification Checklist

1. Confirm `GET /health/ready` returns `200 OK` (`database: ok`, `storage: ok`).
2. Verify all containers (including `redis` and `worker` heartbeat check) show `healthy` in `docker compose ps`.
3. Verify RLS is active on all tenant tables and `datavision_app` has `rolbypassrls = f`.
4. Note: Full restore into a clean blank database should be rehearsed in staging before public launch (*only `pg_dump` + `pg_restore --list` dry run was executed in local audit*).
