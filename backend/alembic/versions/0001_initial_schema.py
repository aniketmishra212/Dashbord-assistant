"""Initial normalized schema and PostgreSQL Row-Level Security (RLS) policies.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-30 12:00:00
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

from app.core.config import get_settings
from app.db.base import Base
import app.db.models  # noqa: F401

revision: str = "0001_initial_schema"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TENANT_RLS_TABLES = [
    "workspaces",
    "data_sources",
    "datasets",
    "dataset_columns",
    "data_profiles",
    "dashboards",
    "dashboard_widgets",
    "dashboard_filters",
    "dashboard_versions",
    "share_links",
    "analysis_jobs",
    "ai_insights",
    "api_keys",
]


def upgrade() -> None:
    bind = op.get_bind()
    Base.metadata.create_all(bind=bind)

    # Enable Row-Level Security with tenant isolation on all tenant-scoped tables.
    # For `datavision_app` (non-owner, NOBYPASSRLS), every query MUST bind `app.current_org_id`.
    for table in TENANT_RLS_TABLES:
        op.execute(text(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY"))
        op.execute(text(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY"))
        op.execute(
            text(
                f"""
                CREATE POLICY {table}_tenant_isolation ON {table}
                USING (
                    organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid
                )
                WITH CHECK (
                    organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid
                )
                """
            )
        )

    # Audit logs allow insert/select for matching tenant OR system-level rows (user_id scoped / null org during auth)
    op.execute(text("ALTER TABLE audit_logs ENABLE ROW LEVEL SECURITY"))
    op.execute(text("ALTER TABLE audit_logs FORCE ROW LEVEL SECURITY"))
    op.execute(
        text(
            """
            CREATE POLICY audit_logs_tenant_isolation ON audit_logs
            FOR SELECT
            USING (
                organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid
            )
            """
        )
    )
    op.execute(
        text(
            """
            CREATE POLICY audit_logs_insert_policy ON audit_logs
            FOR INSERT
            WITH CHECK (
                organization_id IS NULL
                OR organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid
            )
            """
        )
    )

    # Helper SECURITY DEFINER functions for controlled cross-tenant worker claim & public share token lookup.
    op.execute(
        text(
            """
            CREATE OR REPLACE FUNCTION claim_next_analysis_job(p_worker_id text)
            RETURNS TABLE (
                job_id uuid,
                org_id uuid,
                job_type text
            )
            LANGUAGE plpgsql
            SECURITY DEFINER
            SET search_path = public
            AS $$
            DECLARE
                v_job_id uuid;
                v_org_id uuid;
                v_job_type text;
            BEGIN
                SELECT aj.id, aj.organization_id, aj.job_type
                INTO v_job_id, v_org_id, v_job_type
                FROM analysis_jobs aj
                WHERE aj.status = 'queued' AND aj.cancel_requested = false
                ORDER BY aj.created_at ASC
                LIMIT 1
                FOR UPDATE SKIP LOCKED;

                IF v_job_id IS NULL THEN
                    RETURN;
                END IF;

                UPDATE analysis_jobs
                SET status = 'running',
                    worker_id = p_worker_id,
                    started_at = COALESCE(started_at, now()),
                    heartbeat_at = now(),
                    attempt_count = attempt_count + 1,
                    current_step = 'Starting worker execution'
                WHERE id = v_job_id;

                RETURN QUERY SELECT v_job_id, v_org_id, v_job_type;
            END;
            $$;
            """
        )
    )

    op.execute(
        text(
            """
            CREATE OR REPLACE FUNCTION lookup_share_link_by_hash(p_token_hash text)
            RETURNS TABLE (
                share_id uuid,
                org_id uuid,
                dash_id uuid,
                visibility text,
                allow_export boolean,
                expose_sensitive_columns boolean,
                expires_at timestamptz,
                revoked_at timestamptz
            )
            LANGUAGE sql
            SECURITY DEFINER
            SET search_path = public
            AS $$
                SELECT id, organization_id, dashboard_id, visibility, allow_export,
                       expose_sensitive_columns, expires_at, revoked_at
                FROM share_links
                WHERE token_hash = p_token_hash
                LIMIT 1;
            $$;
            """
        )
    )

    # Ensure application role has exact least-privilege permissions
    settings = get_settings()
    app_role = "datavision_app"
    op.execute(
        text(
            f"""
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{app_role}') THEN
                    GRANT USAGE ON SCHEMA public TO {app_role};
                    GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {app_role};
                    GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {app_role};
                    GRANT EXECUTE ON FUNCTION claim_next_analysis_job(text) TO {app_role};
                    GRANT EXECUTE ON FUNCTION lookup_share_link_by_hash(text) TO {app_role};
                END IF;
            END $$;
            """
        )
    )


def downgrade() -> None:
    op.execute(text("DROP FUNCTION IF EXISTS lookup_share_link_by_hash(text)"))
    op.execute(text("DROP FUNCTION IF EXISTS claim_next_analysis_job(text)"))
    bind = op.get_bind()
    Base.metadata.drop_all(bind=bind)
