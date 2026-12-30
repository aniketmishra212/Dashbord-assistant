-- One-time managed PostgreSQL setup for non-owner runtime role `datavision_app`.
-- Execute with the owner/admin connection string (DATABASE_MIGRATION_URL) AFTER
-- creating the database and running `alembic upgrade head`.
--
-- Replace <STRONG_APP_PASSWORD> before executing. NEVER commit real passwords.

CREATE EXTENSION IF NOT EXISTS "pgcrypto";

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'datavision_app') THEN
        CREATE ROLE datavision_app
            LOGIN
            PASSWORD '<STRONG_APP_PASSWORD>'
            NOSUPERUSER
            NOCREATEDB
            NOCREATEROLE
            NOBYPASSRLS;
    END IF;
END
$$;

GRANT USAGE ON SCHEMA public TO datavision_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO datavision_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO datavision_app;

ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO datavision_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO datavision_app;

GRANT EXECUTE ON FUNCTION claim_next_analysis_job(text) TO datavision_app;
GRANT EXECUTE ON FUNCTION reap_stale_analysis_jobs(integer) TO datavision_app;
GRANT EXECUTE ON FUNCTION lookup_share_link_by_hash(text) TO datavision_app;

-- Verify RLS posture: MUST return rolsuper=f, rolbypassrls=f
SELECT rolname, rolsuper, rolbypassrls, rolcreatedb, rolcreaterole
FROM pg_roles
WHERE rolname = 'datavision_app';
