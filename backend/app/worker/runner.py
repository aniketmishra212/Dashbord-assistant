"""Durable PostgreSQL background worker with real retries, stale-job reaper, heartbeats, and subprocess timeouts (SRE-01)."""

from __future__ import annotations

import json
import logging
import multiprocessing
import signal
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import polars as pl
from sqlalchemy import delete, text

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.db.models import AIInsight, AnalysisJob, DataProfile, Dataset, DatasetColumn
from app.db.session import SessionLocal, set_tenant_context
from app.services.ai_engine import analyze_dataset_semantics, generate_grounded_insights
from app.services.dashboard_generator import build_dashboard_blueprint, persist_generated_dashboard
from app.services.ingestion import dataframe_to_parquet, parse_file_to_polars
from app.services.profiler import profile_dataframe
from app.services.storage import storage

logger = logging.getLogger(__name__)
_SHUTDOWN = False

_NON_RETRYABLE_KEYWORDS = (
    "cancelled",
    "unsupported file",
    "file signature",
    "empty",
    "no columns",
    "no data rows",
    "zip",
    "unsafe archive",
    "compression ratio",
    "exceeds maximum",
    "not found",
    "invalid json",
    "unsafe xml",
)


def _handle_stop(signum, frame) -> None:
    global _SHUTDOWN
    _SHUTDOWN = True
    logger.info("Worker received signal %s; shutting down cleanly after current job.", signum)


def _init_sentry() -> None:
    settings = get_settings()
    if settings.sentry_dsn.strip():
        try:
            import sentry_sdk

            sentry_sdk.init(dsn=settings.sentry_dsn.strip(), environment=settings.app_env, traces_sample_rate=0.1)
            logger.info("Sentry SDK initialized in worker")
        except Exception as exc:
            logger.warning("Failed to initialize Sentry in worker: %s", exc)


def write_heartbeat(status: str = "idle", current_job_id: str | None = None) -> Path:
    settings = get_settings()
    hb_path = Path(settings.temp_dir) / f"worker_heartbeat_{settings.worker_id}.json"
    hb_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = hb_path.with_suffix(".tmp")
    tmp_path.write_text(
        json.dumps({
            "worker_id": settings.worker_id,
            "status": status,
            "current_job_id": current_job_id,
            "timestamp": time.time(),
            "iso": datetime.now(timezone.utc).isoformat(),
        }),
        encoding="utf-8",
    )
    tmp_path.replace(hb_path)
    return hb_path


def _subprocess_parse_and_profile(
    raw_path_str: str,
    ext: str,
    sheet_name: str | None,
    parquet_path_str: str,
    result_queue: multiprocessing.Queue,
) -> None:
    """Isolated subprocess for CPU/RAM-heavy parsing, Parquet write, and profiling.

    Killed cleanly by parent if ANALYSIS_TIMEOUT_SECONDS expires (prevents hung parsers).
    """
    try:
        df, encoding, fmt_label = parse_file_to_polars(Path(raw_path_str), ext, sheet_name=sheet_name)
        dataframe_to_parquet(df, Path(parquet_path_str))
        profile = profile_dataframe(df)
        row_count = df.height
        col_count = df.width
        del df
        result_queue.put({
            "ok": True,
            "encoding": encoding,
            "fmt_label": fmt_label,
            "row_count": row_count,
            "column_count": col_count,
            "profile": profile,
        })
    except Exception as exc:
        result_queue.put({"ok": False, "error": f"{type(exc).__name__}: {exc}"})


def run_parse_and_profile_with_timeout(
    raw_path: Path,
    ext: str,
    sheet_name: str | None,
    parquet_path: Path,
    timeout_seconds: int,
    cancel_checker=None,
) -> dict[str, Any]:
    """Run parsing/Parquet/profiling in a killable subprocess with real timeout & cancel polling."""
    ctx = multiprocessing.get_context("spawn")
    q: multiprocessing.Queue = ctx.Queue(maxsize=1)
    proc = ctx.Process(
        target=_subprocess_parse_and_profile,
        args=(str(raw_path), ext, sheet_name, str(parquet_path), q),
        daemon=True,
    )
    proc.start()
    deadline = time.monotonic() + max(1, timeout_seconds)
    try:
        while proc.is_alive():
            if time.monotonic() >= deadline:
                proc.kill()
                proc.join(timeout=5)
                raise TimeoutError(f"Processing exceeded timeout limit of {timeout_seconds}s and was terminated.")
            if cancel_checker and cancel_checker():
                proc.kill()
                proc.join(timeout=5)
                raise RuntimeError("Job cancelled by user.")
            write_heartbeat(status="running")
            proc.join(timeout=0.5)
        if not q.empty():
            res = q.get_nowait()
            if not res.get("ok"):
                raise ValueError(res.get("error", "Subprocess processing failed"))
            return res
        raise RuntimeError(f"Processing subprocess exited unexpectedly (exitcode={proc.exitcode}).")
    finally:
        if proc.is_alive():
            proc.kill()
            proc.join(timeout=3)
        q.close()


def _is_retryable_error(exc: Exception) -> bool:
    if isinstance(exc, (TimeoutError, FileNotFoundError)):
        return False
    msg = str(exc).lower()
    return not any(tok in msg for tok in _NON_RETRYABLE_KEYWORDS)


def _update_job(db, org_id: uuid.UUID, job: AnalysisJob, pct: int, step: str) -> None:
    set_tenant_context(db, org_id)
    db.refresh(job, attribute_names=["cancel_requested"])
    if job.cancel_requested:
        raise RuntimeError("Job cancelled by user.")
    job.progress_pct = pct
    job.current_step = step[:200]
    job.heartbeat_at = datetime.now(timezone.utc)
    db.commit()
    set_tenant_context(db, org_id)
    write_heartbeat(status="running", current_job_id=str(job.id))


def _execute_cleaning_step(dataset: Dataset, org_id: uuid.UUID, payload: dict[str, Any]) -> None:
    """Apply deterministic cleaning inside worker instead of blocking API thread (SEC-08)."""
    action = payload.get("cleaning_action")
    column = payload.get("column")
    if not dataset.parquet_path:
        raise FileNotFoundError("Dataset parquet file missing.")
    parquet_path = storage.resolve_existing(dataset.parquet_path, org_id=org_id)
    df = pl.read_parquet(parquet_path)

    if action == "deduplicate":
        df = df.unique(maintain_order=True)
    elif action == "impute_median" and column and column in df.columns:
        med = df[column].median()
        if med is not None:
            df = df.with_columns(pl.col(column).fill_null(med))
    elif action == "fill_unknown" and column and column in df.columns:
        df = df.with_columns(pl.col(column).cast(pl.Utf8).fill_null("Unknown"))
    elif action == "drop_constant" and column and column in df.columns and df.width > 1:
        df = df.drop(column)
    else:
        raise ValueError("Unsupported cleaning action or invalid column.")

    local_csv = storage.cache_dir(org_id, dataset.id) / f"cleaned_v{dataset.version}.csv"
    df.write_csv(local_csv)
    local_pq = storage.parquet_target(org_id, dataset.id)
    dataframe_to_parquet(df, local_pq)
    dataset.raw_path = storage.store_local_file(local_csv, org_id, dataset.id, f"cleaned_v{dataset.version}.csv")
    dataset.parquet_path = storage.store_local_file(local_pq, org_id, dataset.id, "data.parquet")


def process_ingest_and_analyze_job(org_id: uuid.UUID, job_id: uuid.UUID) -> None:
    """Execute full pipeline with idempotency, real subprocess timeout, and retries."""
    settings = get_settings()

    with SessionLocal() as db:
        set_tenant_context(db, org_id)
        job = db.get(AnalysisJob, job_id)
        if not job or job.cancel_requested:
            return
        if job.status == "completed":
            # Idempotency guard
            return
        dataset = db.get(Dataset, job.dataset_id) if job.dataset_id else None
        if not dataset:
            job.status = "failed"
            job.error_message = "Associated dataset not found."
            job.completed_at = datetime.now(timezone.utc)
            db.commit()
            return

        def _is_cancelled() -> bool:
            with SessionLocal() as cdb:
                set_tenant_context(cdb, org_id)
                cj = cdb.get(AnalysisJob, job_id)
                if cj:
                    cj.heartbeat_at = datetime.now(timezone.utc)
                    cdb.commit()
                    return bool(cj.cancel_requested)
                return True

        try:
            dataset.status = "processing"
            dataset.error_message = None

            if job.job_type == "clean_dataset":
                _update_job(db, org_id, job, 20, f"Applying cleaning operation '{job.payload.get('cleaning_action')}'")
                _execute_cleaning_step(dataset, org_id, job.payload)

            _update_job(db, org_id, job, 15, "Validating, parsing & profiling in isolated subprocess")
            raw_path = storage.resolve_existing(dataset.raw_path, org_id=org_id) if dataset.raw_path else None
            if not raw_path or not raw_path.exists():
                raise FileNotFoundError("Dataset source file is missing from storage.")

            ext = Path(dataset.original_filename).suffix.lower() or raw_path.suffix.lower()
            parquet_local = storage.parquet_target(org_id, dataset.id)
            sub_res = run_parse_and_profile_with_timeout(
                raw_path,
                ext,
                dataset.sheet_name,
                parquet_local,
                timeout_seconds=settings.analysis_timeout_seconds,
                cancel_checker=_is_cancelled,
            )

            stored_parquet = storage.store_local_file(parquet_local, org_id, dataset.id, "data.parquet")
            dataset.parquet_path = stored_parquet
            dataset.encoding = sub_res["encoding"]
            dataset.file_format = sub_res["fmt_label"]
            dataset.row_count = sub_res["row_count"]
            dataset.column_count = sub_res["column_count"]
            profile = sub_res["profile"]

            _update_job(db, org_id, job, 70, "Analyzing business domain and column semantics")
            domain_info = analyze_dataset_semantics(dataset.name, profile)

            db.execute(delete(DatasetColumn).where(DatasetColumn.dataset_id == dataset.id))
            col_descs = domain_info.get("column_descriptions") or {}
            for cp in profile["columns"]:
                db.add(
                    DatasetColumn(
                        organization_id=org_id,
                        dataset_id=dataset.id,
                        column_name=cp["column_name"],
                        safe_identifier=cp["safe_identifier"],
                        ordinal_position=cp["ordinal_position"],
                        physical_dtype=cp["physical_dtype"],
                        semantic_type=cp["semantic_type"],
                        description=col_descs.get(cp["column_name"]),
                        is_primary_key_candidate=cp["is_primary_key_candidate"],
                        is_foreign_key_candidate=cp["is_foreign_key_candidate"],
                        is_sensitive=cp["is_sensitive"],
                        null_count=cp["null_count"],
                        null_ratio=cp["null_ratio"],
                        distinct_count=cp["distinct_count"],
                        min_value=cp["min_value"],
                        max_value=cp["max_value"],
                        mean_value=cp["mean_value"],
                        median_value=cp["median_value"],
                        std_value=cp["std_value"],
                        sample_values=cp["sample_values"],
                    )
                )

            db.execute(delete(DataProfile).where(DataProfile.dataset_id == dataset.id))
            db.add(
                DataProfile(
                    organization_id=org_id,
                    dataset_id=dataset.id,
                    summary_stats=profile["summary_stats"],
                    correlations=profile["correlations"],
                    duplicate_row_count=profile["duplicate_row_count"],
                    duplicate_ratio=profile["duplicate_ratio"],
                    missing_cell_count=profile["missing_cell_count"],
                    missing_ratio=profile["missing_ratio"],
                    outliers_summary=profile["outliers_summary"],
                    relationships=profile["relationships"],
                    quality_issues=profile["quality_issues"],
                    cleaning_suggestions=profile["cleaning_suggestions"],
                    date_columns_meta=profile["date_columns_meta"],
                    detected_domain=domain_info["domain"],
                    domain_reasoning=domain_info["reasoning"],
                )
            )

            dataset.detected_domain = domain_info["domain"]
            dataset.domain_confidence = domain_info["confidence"]
            dataset.quality_score = profile["quality_score"]
            dataset.is_sensitive_flagged = profile["is_sensitive_flagged"]
            dataset.status = "ready"

            dashboard_id_str = str(job.dashboard_id) if job.dashboard_id else None
            auto_generate = bool(job.payload.get("auto_generate_dashboard", True))
            # Idempotency: don't create duplicate auto-dashboards on retry
            if auto_generate and not job.dashboard_id:
                _update_job(db, org_id, job, 84, "Generating interactive BI dashboard layout")
                blueprint = build_dashboard_blueprint(dataset.name, profile, domain_info)
                dashboard = persist_generated_dashboard(
                    db,
                    organization_id=org_id,
                    workspace_id=dataset.workspace_id,
                    dataset_id=dataset.id,
                    user_id=job.created_by,
                    blueprint=blueprint,
                )
                job.dashboard_id = dashboard.id
                dashboard_id_str = str(dashboard.id)

            _update_job(db, org_id, job, 92, "Computing grounded business insights")
            insights = generate_grounded_insights(parquet_local, dataset.name, profile, domain_info)
            db.execute(delete(AIInsight).where(AIInsight.dataset_id == dataset.id))
            for ins in insights:
                db.add(
                    AIInsight(
                        organization_id=org_id,
                        dataset_id=dataset.id,
                        dashboard_id=job.dashboard_id,
                        insight_type=ins["insight_type"],
                        severity=ins["severity"],
                        title=ins["title"],
                        explanation=ins["explanation"],
                        evidence=ins["evidence"],
                        provider=ins["provider"],
                        model_name=ins["model_name"],
                    )
                )

            job.status = "completed"
            job.progress_pct = 100
            job.current_step = "Completed"
            job.completed_at = datetime.now(timezone.utc)
            job.next_run_at = None
            job.result = {
                "dataset_id": str(dataset.id),
                "dashboard_id": dashboard_id_str,
                "row_count": dataset.row_count,
                "column_count": dataset.column_count,
                "domain": domain_info["domain"],
                "quality_score": profile["quality_score"],
                "ai_provider": domain_info["provider"],
                "insights_count": len(insights),
            }
            db.commit()
            logger.info("Completed job %s for dataset %s (%d rows, domain=%s)", job_id, dataset.id, dataset.row_count, domain_info["domain"])

        except Exception as exc:
            db.rollback()
            set_tenant_context(db, org_id)
            job = db.get(AnalysisJob, job_id)
            dataset = db.get(Dataset, job.dataset_id) if (job and job.dataset_id) else None
            cancelled = "cancelled" in str(exc).lower()
            retryable = (not cancelled) and _is_retryable_error(exc) and job is not None and job.attempt_count < job.max_attempts

            if job:
                if cancelled:
                    job.status = "cancelled"
                    job.current_step = "Cancelled"
                    job.completed_at = datetime.now(timezone.utc)
                elif retryable:
                    backoff = settings.worker_retry_base_seconds * (2 ** max(job.attempt_count - 1, 0))
                    job.status = "queued"
                    job.worker_id = None
                    job.next_run_at = datetime.now(timezone.utc) + timedelta(seconds=backoff)
                    job.current_step = f"Retrying in {backoff}s (attempt {job.attempt_count}/{job.max_attempts})"
                    job.error_message = str(exc)[:1000]
                else:
                    job.status = "failed"
                    job.current_step = "Failed"
                    job.error_message = str(exc)[:1000]
                    job.completed_at = datetime.now(timezone.utc)
            if dataset:
                if cancelled:
                    dataset.status = "cancelled"
                elif retryable:
                    dataset.status = "pending"
                else:
                    dataset.status = "failed"
                    dataset.error_message = str(exc)[:1000]
            db.commit()
            logger.exception("Job %s error (retryable=%s): %s", job_id, retryable, exc)


def reap_stale_jobs() -> tuple[int, int]:
    """Recover jobs whose worker died/hung past worker_stale_job_seconds."""
    settings = get_settings()
    with SessionLocal() as db:
        row = db.execute(
            text("SELECT requeued_count, failed_count FROM reap_stale_analysis_jobs(:sec)"),
            {"sec": settings.worker_stale_job_seconds},
        ).fetchone()
        db.commit()
        if row and (row[0] or row[1]):
            logger.warning("Stale job reaper: requeued=%d failed=%d", row[0], row[1])
            return int(row[0]), int(row[1])
        return 0, 0


def claim_and_run_once() -> bool:
    """Atomically claim one queued job via SECURITY DEFINER SKIP LOCKED helper."""
    settings = get_settings()
    with SessionLocal() as db:
        row = db.execute(
            text("SELECT job_id, org_id, job_type FROM claim_next_analysis_job(:wid)"),
            {"wid": settings.worker_id},
        ).fetchone()
        db.commit()

    if not row:
        return False

    job_id, org_id, job_type = row[0], row[1], row[2]
    logger.info("Claimed job %s (type=%s, org=%s)", job_id, job_type, org_id)
    if job_type in ("ingest_profile", "reprofile", "connector_sync", "clean_dataset"):
        process_ingest_and_analyze_job(org_id, job_id)
    else:
        with SessionLocal() as db:
            set_tenant_context(db, org_id)
            job = db.get(AnalysisJob, job_id)
            if job:
                job.status = "failed"
                job.error_message = f"Unknown job type: {job_type}"
                job.completed_at = datetime.now(timezone.utc)
                db.commit()
    return True


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    _init_sentry()
    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)
    logger.info("DataVision AI worker '%s' started (poll=%.1fs)", settings.worker_id, settings.worker_poll_interval_seconds)
    last_reap = 0.0
    while not _SHUTDOWN:
        try:
            write_heartbeat(status="idle")
            if time.monotonic() - last_reap >= 30.0:
                reap_stale_jobs()
                last_reap = time.monotonic()
            did_work = claim_and_run_once()
            if not did_work:
                time.sleep(settings.worker_poll_interval_seconds)
        except Exception as exc:
            logger.exception("Worker loop error: %s", exc)
            time.sleep(max(settings.worker_poll_interval_seconds, 2.0))


if __name__ == "__main__":
    main()
