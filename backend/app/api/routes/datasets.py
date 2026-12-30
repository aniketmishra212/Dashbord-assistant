"""Dataset upload, multi-sheet/multi-CSV ingestion, profiling, async cleaning, jobs, connectors, and streaming exports."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import polars as pl
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, require_scope
from app.core.config import get_settings
from app.core.security import encrypt_secret, sanitize_filename
from app.db.models import AIInsight, AnalysisJob, DataProfile, DataSource, Dataset, DatasetColumn, Workspace
from app.db.session import get_db
from app.schemas.common import QuerySpec, RestConnectorCreateRequest, SQLConnectorCreateRequest
from app.services.audit import record_audit_event
from app.services.connectors import fetch_rest_api, fetch_sql_table, google_sheets_connector_status
from app.services.exports import export_parquet_to_xlsx_bytes, iter_parquet_csv_chunks
from app.services.ingestion import concatenate_dataframes, dataframe_to_parquet, list_excel_sheets, parse_file_to_polars, validate_file_signature
from app.services.query_engine import QueryInputError, execute_widget_query
from app.services.storage import storage

router = APIRouter(prefix="/datasets", tags=["datasets"])


def _get_org_dataset(db: Session, org_id: uuid.UUID, dataset_id: uuid.UUID) -> Dataset:
    ds = db.execute(select(Dataset).where(Dataset.id == dataset_id, Dataset.organization_id == org_id)).scalar_one_or_none()
    if not ds:
        raise HTTPException(status_code=404, detail="Dataset not found")
    return ds


def _check_job_concurrency(db: Session, org_id: uuid.UUID) -> None:
    settings = get_settings()
    active = db.execute(
        select(func.count(AnalysisJob.id)).where(
            AnalysisJob.organization_id == org_id,
            AnalysisJob.status.in_(["queued", "running"]),
        )
    ).scalar_one()
    if active >= settings.max_concurrent_jobs_per_org:
        raise HTTPException(
            status_code=429,
            detail=f"Organization already has {active} active processing job(s) (limit: {settings.max_concurrent_jobs_per_org}). Please wait.",
        )


def _serialize_dataset(ds: Dataset) -> dict[str, Any]:
    return {
        "id": str(ds.id),
        "workspace_id": str(ds.workspace_id),
        "name": ds.name,
        "description": ds.description,
        "original_filename": ds.original_filename,
        "file_format": ds.file_format,
        "encoding": ds.encoding,
        "sheet_name": ds.sheet_name,
        "file_size_bytes": ds.file_size_bytes,
        "row_count": ds.row_count,
        "column_count": ds.column_count,
        "status": ds.status,
        "detected_domain": ds.detected_domain,
        "domain_confidence": ds.domain_confidence,
        "quality_score": ds.quality_score,
        "is_sensitive_flagged": ds.is_sensitive_flagged,
        "error_message": ds.error_message,
        "version": ds.version,
        "created_at": ds.created_at.isoformat(),
        "updated_at": ds.updated_at.isoformat(),
    }


@router.get("")
def list_datasets(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: AuthContext = Depends(require_scope("read:datasets", "viewer")),
    db: Session = Depends(get_db),
):
    rows = db.execute(
        select(Dataset)
        .where(Dataset.organization_id == ctx.organization.id)
        .order_by(Dataset.created_at.desc())
        .offset(offset)
        .limit(limit)
    ).scalars().all()
    return [_serialize_dataset(d) for d in rows]


@router.post("/upload", status_code=202)
async def upload_dataset(
    request: Request,
    files: list[UploadFile] = File(...),
    name: str | None = Form(default=None),
    description: str | None = Form(default=None),
    auto_generate_dashboard: bool = Form(default=True),
    merge_csvs: bool = Form(default=False),
    all_sheets: bool = Form(default=True),
    ctx: AuthContext = Depends(require_scope("write:datasets", "analyst")),
    db: Session = Depends(get_db),
):
    """Upload CSV, XLSX, XLS, JSON, multi-sheet Excel, or multiple CSV files for async processing."""
    if not files:
        raise HTTPException(status_code=400, detail="At least one file is required.")
    if len(files) > 10:
        raise HTTPException(status_code=400, detail="Maximum 10 files per upload request.")

    _check_job_concurrency(db, ctx.organization.id)
    ws = ctx.workspace
    if not ws:
        ws = Workspace(organization_id=ctx.organization.id, name="Default Workspace", is_default=True, created_by=ctx.user.id)
        db.add(ws)
        db.flush()

    created_items: list[dict[str, Any]] = []

    if merge_csvs and len(files) > 1:
        dataset_id = uuid.uuid4()
        dfs: list[pl.DataFrame] = []
        total_size = 0
        first_sha = ""
        try:
            for up in files:
                _, local_path, safe_name, size, sha = await storage.save_upload_stream(up, ctx.organization.id, dataset_id)
                ext = Path(safe_name).suffix.lower()
                validate_file_signature(local_path, ext)
                df, _, _ = parse_file_to_polars(local_path, ext)
                dfs.append(df)
                total_size += size
                first_sha = first_sha or sha
            merged_df = concatenate_dataframes(dfs)
            local_merged_csv = storage.cache_dir(ctx.organization.id, dataset_id) / "merged.csv"
            merged_df.write_csv(local_merged_csv)
            local_merged_pq = storage.parquet_target(ctx.organization.id, dataset_id)
            dataframe_to_parquet(merged_df, local_merged_pq)
            stored_csv = storage.store_local_file(local_merged_csv, ctx.organization.id, dataset_id, "merged.csv")
            stored_pq = storage.store_local_file(local_merged_pq, ctx.organization.id, dataset_id, "data.parquet")
        except ValueError as exc:
            storage.delete_dataset_files(ctx.organization.id, dataset_id)
            raise HTTPException(status_code=400, detail=str(exc))

        ds_name = (name or f"Merged ({len(files)} files)").strip()[:220]
        ds = Dataset(
            id=dataset_id,
            organization_id=ctx.organization.id,
            workspace_id=ws.id,
            name=ds_name,
            description=description,
            original_filename="merged.csv",
            file_format="multi_csv",
            raw_path=stored_csv,
            parquet_path=stored_pq,
            file_size_bytes=total_size,
            file_sha256=first_sha,
            status="pending",
            created_by=ctx.user.id,
        )
        db.add(ds)
        db.flush()
        job = AnalysisJob(
            organization_id=ctx.organization.id,
            dataset_id=ds.id,
            job_type="ingest_profile",
            status="queued",
            progress_pct=0,
            current_step="Queued for profiling & AI analysis",
            payload={"auto_generate_dashboard": auto_generate_dashboard},
            created_by=ctx.user.id,
        )
        db.add(job)
        db.flush()
        record_audit_event(db, action="dataset.uploaded_multi_csv", resource_type="dataset", resource_id=ds.id, organization_id=ctx.organization.id, user_id=ctx.user.id, request=request, metadata={"file_count": len(files)})
        db.commit()
        return {"items": [{"dataset": _serialize_dataset(ds), "job_id": str(job.id)}]}

    for up in files:
        temp_id = uuid.uuid4()
        try:
            stored_raw, local_raw_path, safe_name, size, sha = await storage.save_upload_stream(up, ctx.organization.id, temp_id)
            ext = Path(safe_name).suffix.lower()
            validate_file_signature(local_raw_path, ext)
        except ValueError as exc:
            storage.delete_dataset_files(ctx.organization.id, temp_id)
            raise HTTPException(status_code=400, detail=str(exc))

        sheets: list[str | None] = [None]
        if ext in (".xlsx", ".xlsm", ".xls") and all_sheets:
            try:
                found = list_excel_sheets(local_raw_path, ext)
                if found:
                    sheets = found[:5]
            except Exception:
                sheets = [None]

        base_title = (name if (name and len(files) == 1) else Path(safe_name).stem.replace("_", " ").replace("-", " ").title()).strip()
        for s_idx, sheet in enumerate(sheets):
            ds_id = temp_id if s_idx == 0 else uuid.uuid4()
            # Give every Excel sheet its OWN isolated raw file copy so deleting sheet 1 never breaks sheets 2–5 (SEC-09)
            sheet_raw_ref = (
                stored_raw
                if s_idx == 0
                else storage.copy_file_for_dataset(local_raw_path, ctx.organization.id, ds_id, f"source_{s_idx}{ext}")
            )
            ds_title = f"{base_title} ({sheet})" if (sheet and len(sheets) > 1) else base_title
            fmt = "multi_excel" if (sheet and len(sheets) > 1) else ext.lstrip(".")
            ds = Dataset(
                id=ds_id,
                organization_id=ctx.organization.id,
                workspace_id=ws.id,
                name=ds_title[:220],
                description=description,
                original_filename=safe_name,
                file_format=fmt,
                sheet_name=sheet,
                raw_path=sheet_raw_ref,
                file_size_bytes=size,
                file_sha256=sha,
                status="pending",
                created_by=ctx.user.id,
            )
            db.add(ds)
            db.flush()
            job = AnalysisJob(
                organization_id=ctx.organization.id,
                dataset_id=ds.id,
                job_type="ingest_profile",
                status="queued",
                progress_pct=0,
                current_step="Queued for validation, profiling & AI analysis",
                payload={"auto_generate_dashboard": auto_generate_dashboard},
                created_by=ctx.user.id,
            )
            db.add(job)
            db.flush()
            record_audit_event(
                db,
                action="dataset.uploaded",
                resource_type="dataset",
                resource_id=ds.id,
                organization_id=ctx.organization.id,
                user_id=ctx.user.id,
                request=request,
                metadata={"filename": safe_name, "size_bytes": size, "sheet": sheet},
            )
            created_items.append({"dataset": _serialize_dataset(ds), "job_id": str(job.id)})

    db.commit()
    return {"items": created_items}


@router.get("/jobs")
def list_jobs(
    limit: int = Query(default=30, ge=1, le=100),
    ctx: AuthContext = Depends(require_scope("read:datasets", "viewer")),
    db: Session = Depends(get_db),
):
    jobs = db.execute(
        select(AnalysisJob)
        .where(AnalysisJob.organization_id == ctx.organization.id)
        .order_by(AnalysisJob.created_at.desc())
        .limit(limit)
    ).scalars().all()
    return [
        {
            "id": str(j.id),
            "dataset_id": str(j.dataset_id) if j.dataset_id else None,
            "dashboard_id": str(j.dashboard_id) if j.dashboard_id else None,
            "job_type": j.job_type,
            "status": j.status,
            "progress_pct": j.progress_pct,
            "current_step": j.current_step,
            "result": j.result,
            "error_message": j.error_message,
            "cancel_requested": j.cancel_requested,
            "attempt_count": j.attempt_count,
            "max_attempts": j.max_attempts,
            "created_at": j.created_at.isoformat(),
            "completed_at": j.completed_at.isoformat() if j.completed_at else None,
        }
        for j in jobs
    ]


@router.get("/jobs/{job_id}")
def get_job(
    job_id: uuid.UUID,
    ctx: AuthContext = Depends(require_scope("read:datasets", "viewer")),
    db: Session = Depends(get_db),
):
    job = db.execute(
        select(AnalysisJob).where(AnalysisJob.id == job_id, AnalysisJob.organization_id == ctx.organization.id)
    ).scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return {
        "id": str(job.id),
        "dataset_id": str(job.dataset_id) if job.dataset_id else None,
        "dashboard_id": str(job.dashboard_id) if job.dashboard_id else None,
        "job_type": job.job_type,
        "status": job.status,
        "progress_pct": job.progress_pct,
        "current_step": job.current_step,
        "result": job.result,
        "error_message": job.error_message,
        "cancel_requested": job.cancel_requested,
        "attempt_count": job.attempt_count,
        "max_attempts": job.max_attempts,
        "created_at": job.created_at.isoformat(),
        "completed_at": job.completed_at.isoformat() if job.completed_at else None,
    }


@router.post("/jobs/{job_id}/cancel")
def cancel_job(
    job_id: uuid.UUID,
    ctx: AuthContext = Depends(require_scope("write:datasets", "analyst")),
    db: Session = Depends(get_db),
):
    job = db.execute(
        select(AnalysisJob).where(AnalysisJob.id == job_id, AnalysisJob.organization_id == ctx.organization.id)
    ).scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if job.status in ("completed", "failed", "cancelled"):
        return {"id": str(job.id), "status": job.status, "message": "Job is already finished."}
    job.cancel_requested = True
    if job.status == "queued":
        job.status = "cancelled"
        job.completed_at = datetime.now(timezone.utc)
        job.current_step = "Cancelled by user"
    db.commit()
    return {"id": str(job.id), "status": job.status, "cancel_requested": True}


@router.get("/connectors/google-sheets/status")
def sheets_status(ctx: AuthContext = Depends(require_scope("read:datasets", "viewer"))):
    return google_sheets_connector_status()


@router.post("/connectors/sql", status_code=202)
def connect_sql_source(
    payload: SQLConnectorCreateRequest,
    request: Request,
    ctx: AuthContext = Depends(require_scope("admin:connectors", "admin")),
    db: Session = Depends(get_db),
):
    _check_job_concurrency(db, ctx.organization.id)
    ws = ctx.workspace
    if not ws:
        raise HTTPException(status_code=400, detail="No workspace found")
    try:
        df = fetch_sql_table(payload.dialect, payload.connection_url, payload.table_name, payload.row_limit)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"SQL connector error: {exc}")

    ds_id = uuid.uuid4()
    local_csv = storage.cache_dir(ctx.organization.id, ds_id) / "sql_import.csv"
    df.write_csv(local_csv)
    stored_csv = storage.store_local_file(local_csv, ctx.organization.id, ds_id, "sql_import.csv")
    src = DataSource(
        organization_id=ctx.organization.id,
        workspace_id=ws.id,
        name=payload.name.strip(),
        source_type=payload.dialect,
        connection_config_encrypted=encrypt_secret(payload.connection_url),
        metadata_json={"table_name": payload.table_name, "row_limit": payload.row_limit},
        status="active",
        last_synced_at=datetime.now(timezone.utc),
        created_by=ctx.user.id,
    )
    db.add(src)
    db.flush()

    ds = Dataset(
        id=ds_id,
        organization_id=ctx.organization.id,
        workspace_id=ws.id,
        data_source_id=src.id,
        name=payload.name.strip(),
        original_filename=f"{payload.table_name}.csv",
        file_format="sql",
        raw_path=stored_csv,
        file_size_bytes=local_csv.stat().st_size,
        status="pending",
        created_by=ctx.user.id,
    )
    db.add(ds)
    db.flush()
    job = AnalysisJob(
        organization_id=ctx.organization.id,
        dataset_id=ds.id,
        job_type="connector_sync",
        status="queued",
        current_step="Queued SQL import for profiling & dashboard generation",
        payload={"auto_generate_dashboard": True},
        created_by=ctx.user.id,
    )
    db.add(job)
    record_audit_event(db, action="connector.sql_imported", resource_type="dataset", resource_id=ds.id, organization_id=ctx.organization.id, user_id=ctx.user.id, request=request)
    db.commit()
    return {"dataset": _serialize_dataset(ds), "job_id": str(job.id)}


@router.post("/connectors/rest", status_code=202)
def connect_rest_source(
    payload: RestConnectorCreateRequest,
    request: Request,
    ctx: AuthContext = Depends(require_scope("admin:connectors", "admin")),
    db: Session = Depends(get_db),
):
    _check_job_concurrency(db, ctx.organization.id)
    ws = ctx.workspace
    if not ws:
        raise HTTPException(status_code=400, detail="No workspace found")
    try:
        df = fetch_rest_api(payload.url, payload.headers, payload.json_path)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"REST API connector error: {exc}")

    ds_id = uuid.uuid4()
    local_csv = storage.cache_dir(ctx.organization.id, ds_id) / "api_import.csv"
    df.write_csv(local_csv)
    stored_csv = storage.store_local_file(local_csv, ctx.organization.id, ds_id, "api_import.csv")
    src = DataSource(
        organization_id=ctx.organization.id,
        workspace_id=ws.id,
        name=payload.name.strip(),
        source_type="rest_api",
        connection_config_encrypted=encrypt_secret(payload.url),
        metadata_json={"json_path": payload.json_path},
        status="active",
        last_synced_at=datetime.now(timezone.utc),
        created_by=ctx.user.id,
    )
    db.add(src)
    db.flush()

    ds = Dataset(
        id=ds_id,
        organization_id=ctx.organization.id,
        workspace_id=ws.id,
        data_source_id=src.id,
        name=payload.name.strip(),
        original_filename="api_import.csv",
        file_format="api",
        raw_path=stored_csv,
        file_size_bytes=local_csv.stat().st_size,
        status="pending",
        created_by=ctx.user.id,
    )
    db.add(ds)
    db.flush()
    job = AnalysisJob(
        organization_id=ctx.organization.id,
        dataset_id=ds.id,
        job_type="connector_sync",
        status="queued",
        current_step="Queued REST API data for profiling & dashboard generation",
        payload={"auto_generate_dashboard": True},
        created_by=ctx.user.id,
    )
    db.add(job)
    record_audit_event(db, action="connector.rest_imported", resource_type="dataset", resource_id=ds.id, organization_id=ctx.organization.id, user_id=ctx.user.id, request=request)
    db.commit()
    return {"dataset": _serialize_dataset(ds), "job_id": str(job.id)}


@router.get("/{dataset_id}")
def get_dataset_detail(
    dataset_id: uuid.UUID,
    ctx: AuthContext = Depends(require_scope("read:datasets", "viewer")),
    db: Session = Depends(get_db),
):
    ds = _get_org_dataset(db, ctx.organization.id, dataset_id)
    cols = db.execute(
        select(DatasetColumn).where(DatasetColumn.dataset_id == ds.id).order_by(DatasetColumn.ordinal_position.asc())
    ).scalars().all()
    prof = db.execute(select(DataProfile).where(DataProfile.dataset_id == ds.id)).scalar_one_or_none()
    insights = db.execute(
        select(AIInsight).where(AIInsight.dataset_id == ds.id, AIInsight.is_dismissed.is_(False)).order_by(AIInsight.created_at.desc())
    ).scalars().all()
    return {
        "dataset": _serialize_dataset(ds),
        "columns": [
            {
                "id": str(c.id),
                "column_name": c.column_name,
                "physical_dtype": c.physical_dtype,
                "semantic_type": c.semantic_type,
                "description": c.description,
                "is_primary_key_candidate": c.is_primary_key_candidate,
                "is_foreign_key_candidate": c.is_foreign_key_candidate,
                "is_sensitive": c.is_sensitive,
                "null_count": c.null_count,
                "null_ratio": c.null_ratio,
                "distinct_count": c.distinct_count,
                "min_value": c.min_value,
                "max_value": c.max_value,
                "mean_value": c.mean_value,
                "median_value": c.median_value,
                "std_value": c.std_value,
                "sample_values": c.sample_values,
            }
            for c in cols
        ],
        "profile": {
            "summary_stats": prof.summary_stats,
            "correlations": prof.correlations,
            "duplicate_row_count": prof.duplicate_row_count,
            "duplicate_ratio": prof.duplicate_ratio,
            "missing_cell_count": prof.missing_cell_count,
            "missing_ratio": prof.missing_ratio,
            "outliers_summary": prof.outliers_summary,
            "relationships": prof.relationships,
            "quality_issues": prof.quality_issues,
            "cleaning_suggestions": prof.cleaning_suggestions,
            "date_columns_meta": prof.date_columns_meta,
            "detected_domain": prof.detected_domain,
            "domain_reasoning": prof.domain_reasoning,
        } if prof else None,
        "insights": [
            {
                "id": str(i.id),
                "insight_type": i.insight_type,
                "severity": i.severity,
                "title": i.title,
                "explanation": i.explanation,
                "evidence": i.evidence,
                "provider": i.provider,
                "model_name": i.model_name,
            }
            for i in insights
        ],
    }


@router.get("/{dataset_id}/preview")
def preview_dataset_rows(
    dataset_id: uuid.UUID,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=200),
    ctx: AuthContext = Depends(require_scope("read:datasets", "viewer")),
    db: Session = Depends(get_db),
):
    ds = _get_org_dataset(db, ctx.organization.id, dataset_id)
    if not ds.parquet_path:
        raise HTTPException(status_code=409, detail="Dataset is not ready yet.")
    parquet_path = storage.resolve_existing(ds.parquet_path, org_id=ctx.organization.id)
    try:
        return execute_widget_query(parquet_path, QuerySpec(mode="table"), page=page, page_size=page_size)
    except QueryInputError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/{dataset_id}/clean", status_code=202)
def apply_cleaning_operation(
    dataset_id: uuid.UUID,
    payload: dict[str, Any],
    request: Request,
    ctx: AuthContext = Depends(require_scope("write:datasets", "analyst")),
    db: Session = Depends(get_db),
):
    """Queue deterministic cleaning in background worker (never blocks HTTP thread — SEC-08)."""
    ds = _get_org_dataset(db, ctx.organization.id, dataset_id)
    if not ds.parquet_path:
        raise HTTPException(status_code=409, detail="Dataset not ready.")
    action = payload.get("action")
    column = payload.get("column")
    if action not in ("deduplicate", "impute_median", "fill_unknown", "drop_constant"):
        raise HTTPException(status_code=400, detail="Unsupported cleaning action.")
    _check_job_concurrency(db, ctx.organization.id)

    ds.version += 1
    ds.status = "pending"
    job = AnalysisJob(
        organization_id=ctx.organization.id,
        dataset_id=ds.id,
        job_type="clean_dataset",
        status="queued",
        current_step=f"Queued cleaning operation '{action}'",
        payload={"auto_generate_dashboard": False, "cleaning_action": action, "column": column},
        created_by=ctx.user.id,
    )
    db.add(job)
    record_audit_event(db, action="dataset.clean_queued", resource_type="dataset", resource_id=ds.id, organization_id=ctx.organization.id, user_id=ctx.user.id, request=request, metadata={"cleaning_action": action, "column": column})
    db.commit()
    return {"dataset": _serialize_dataset(ds), "job_id": str(job.id)}


@router.get("/{dataset_id}/export/{fmt}")
def export_dataset(
    dataset_id: uuid.UUID,
    fmt: str,
    ctx: AuthContext = Depends(require_scope("export:data", "viewer")),
    db: Session = Depends(get_db),
):
    ds = _get_org_dataset(db, ctx.organization.id, dataset_id)
    if not ds.parquet_path:
        raise HTTPException(status_code=409, detail="Dataset not ready for export.")
    parquet_path = storage.resolve_existing(ds.parquet_path, org_id=ctx.organization.id)
    safe_base = sanitize_filename(Path(ds.name).stem or "dataset")
    if fmt == "csv":
        return StreamingResponse(
            iter_parquet_csv_chunks(parquet_path),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{safe_base}.csv"'},
        )
    if fmt == "xlsx":
        data = export_parquet_to_xlsx_bytes(parquet_path, sheet_name=ds.name)
        return Response(
            content=data,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{safe_base}.xlsx"'},
        )
    raise HTTPException(status_code=400, detail="Format must be 'csv' or 'xlsx'.")


@router.delete("/{dataset_id}")
def delete_dataset(
    dataset_id: uuid.UUID,
    request: Request,
    ctx: AuthContext = Depends(require_scope("write:datasets", "admin")),
    db: Session = Depends(get_db),
):
    ds = _get_org_dataset(db, ctx.organization.id, dataset_id)
    storage.delete_dataset_files(ctx.organization.id, ds.id)
    record_audit_event(db, action="dataset.deleted", resource_type="dataset", resource_id=ds.id, organization_id=ctx.organization.id, user_id=ctx.user.id, request=request, metadata={"name": ds.name})
    db.delete(ds)
    db.commit()
    return {"message": "Dataset deleted"}
