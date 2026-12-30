"""P0/P1 remediation schema updates: retry scheduling, stale-job reaper, refresh token org context.

Revision ID: 0002_p0_p1_remediation
Revises: 0001_initial_schema
Create Date: 2026-12-30 13:30:00
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "0002_p0_p1_remediation"
down_revision: Union[str, None] = "0001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(text("ALTER TABLE analysis_jobs ADD COLUMN IF NOT EXISTS next_run_at TIMESTAMPTZ NULL"))
    op.execute(text("CREATE INDEX IF NOT EXISTS ix_analysis_jobs_next_run_at ON analysis_jobs (next_run_at)"))

    op.execute(text("ALTER TABLE refresh_tokens ADD COLUMN IF NOT EXISTS organization_id UUID NULL REFERENCES organizations(id) ON DELETE SET NULL"))
    op.execute(text("CREATE INDEX IF NOT EXISTS ix_refresh_tokens_organization_id ON refresh_tokens (organization_id)"))

    # Update claim_next_analysis_job to honor exponential backoff (next_run_at) and skip exhausted jobs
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
                WHERE aj.status = 'queued'
                  AND aj.cancel_requested = false
                  AND aj.attempt_count < aj.max_attempts
                  AND COALESCE(aj.next_run_at, now()) <= now()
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

    # Stale-job reaper: recovers jobs left 'running' after worker crash/SIGKILL/OOM
    op.execute(
        text(
            """
            CREATE OR REPLACE FUNCTION reap_stale_analysis_jobs(p_stale_seconds integer)
            RETURNS TABLE (
                requeued_count integer,
                failed_count integer
            )
            LANGUAGE plpgsql
            SECURITY DEFINER
            SET search_path = public
            AS $$
            DECLARE
                v_requeued integer := 0;
                v_failed integer := 0;
            BEGIN
                WITH stale AS (
                    SELECT id, dataset_id, attempt_count, max_attempts, cancel_requested
                    FROM analysis_jobs
                    WHERE status = 'running'
                      AND COALESCE(heartbeat_at, started_at, created_at) < (now() - make_interval(secs => GREATEST(p_stale_seconds, 10)))
                    FOR UPDATE SKIP LOCKED
                ),
                do_requeue AS (
                    UPDATE analysis_jobs aj
                    SET status = 'queued',
                        worker_id = NULL,
                        next_run_at = now() + interval '5 seconds',
                        current_step = 'Recovered after stale worker heartbeat; retrying'
                    FROM stale s
                    WHERE aj.id = s.id AND s.cancel_requested = false AND s.attempt_count < s.max_attempts
                    RETURNING aj.id
                ),
                do_fail AS (
                    UPDATE analysis_jobs aj
                    SET status = CASE WHEN s.cancel_requested THEN 'cancelled' ELSE 'failed' END,
                        worker_id = NULL,
                        completed_at = now(),
                        error_message = COALESCE(aj.error_message, 'Worker heartbeat timed out after max attempts'),
                        current_step = CASE WHEN s.cancel_requested THEN 'Cancelled' ELSE 'Failed (stale heartbeat)' END
                    FROM stale s
                    WHERE aj.id = s.id AND (s.cancel_requested = true OR s.attempt_count >= s.max_attempts)
                    RETURNING aj.id, aj.dataset_id, aj.status
                ),
                upd_ds AS (
                    UPDATE datasets d
                    SET status = df.status,
                        error_message = 'Processing worker timed out after maximum retry attempts.'
                    FROM do_fail df
                    WHERE d.id = df.dataset_id
                )
                SELECT
                    (SELECT COUNT(*)::integer FROM do_requeue),
                    (SELECT COUNT(*)::integer FROM do_fail)
                INTO v_requeued, v_failed;

                RETURN QUERY SELECT v_requeued, v_failed;
            END;
            $$;
            """
        )
    )

    op.execute(
        text(
            """
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'datavision_app') THEN
                    GRANT EXECUTE ON FUNCTION claim_next_analysis_job(text) TO datavision_app;
                    GRANT EXECUTE ON FUNCTION reap_stale_analysis_jobs(integer) TO datavision_app;
                END IF;
            END $$;
            """
        )
    )


def downgrade() -> None:
    op.execute(text("DROP FUNCTION IF EXISTS reap_stale_analysis_jobs(integer)"))
    op.execute(text("ALTER TABLE refresh_tokens DROP COLUMN IF EXISTS organization_id"))
    op.execute(text("ALTER TABLE analysis_jobs DROP COLUMN IF EXISTS next_run_at"))
