"""Dashboards CRUD, widget editor, versioning, live DuckDB data queries, sharing, PDF export, and NL assistant."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import ValidationError
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, require_scope
from app.core.security import generate_opaque_token, has_role, hash_token, sanitize_filename
from app.db.models import (
    AIInsight,
    DataProfile,
    Dashboard,
    DashboardFilter,
    DashboardVersion,
    DashboardWidget,
    Dataset,
    DatasetColumn,
    ShareLink,
    Workspace,
)
from app.db.session import get_db
from app.schemas.common import (
    DashboardCreateRequest,
    DashboardUpdateRequest,
    FilterCondition,
    NLQueryRequest,
    QuerySpec,
    ShareLinkCreateRequest,
    WidgetCreateRequest,
    WidgetDataRequest,
    WidgetUpdateRequest,
)
from app.services.audit import record_audit_event
from app.services.dashboard_generator import build_dashboard_blueprint, capture_dashboard_snapshot, persist_generated_dashboard
from app.services.exports import export_dashboard_to_pdf_bytes
from app.services.nl_assistant import answer_natural_language_question
from app.services.query_engine import QueryInputError, execute_widget_query, get_filter_options
from app.services.storage import storage

router = APIRouter(prefix="/dashboards", tags=["dashboards"])


def _get_org_dashboard(db: Session, org_id: uuid.UUID, dashboard_id: uuid.UUID) -> Dashboard:
    dash = db.execute(
        select(Dashboard).where(Dashboard.id == dashboard_id, Dashboard.organization_id == org_id)
    ).scalar_one_or_none()
    if not dash:
        raise HTTPException(status_code=404, detail="Dashboard not found")
    return dash


def _serialize_dashboard_summary(d: Dashboard, ds: Dataset | None = None) -> dict[str, Any]:
    return {
        "id": str(d.id),
        "dataset_id": str(d.dataset_id),
        "dataset_name": ds.name if ds else None,
        "dataset_domain": ds.detected_domain if ds else None,
        "title": d.title,
        "description": d.description,
        "category": d.category,
        "theme": d.theme,
        "is_auto_generated": d.is_auto_generated,
        "current_version": d.current_version,
        "widget_count": len(d.widgets),
        "created_at": d.created_at.isoformat(),
        "updated_at": d.updated_at.isoformat(),
    }


def _serialize_widget(w: DashboardWidget) -> dict[str, Any]:
    return {
        "id": str(w.id),
        "widget_type": w.widget_type,
        "title": w.title,
        "subtitle": w.subtitle,
        "query_spec": w.query_spec,
        "chart_config": w.chart_config,
        "widget_filters": w.widget_filters,
        "grid_x": w.grid_x,
        "grid_y": w.grid_y,
        "grid_w": w.grid_w,
        "grid_h": w.grid_h,
        "sort_order": w.sort_order,
    }


@router.get("")
def list_dashboards(ctx: AuthContext = Depends(require_scope("read:dashboards", "viewer")), db: Session = Depends(get_db)):
    rows = db.execute(
        select(Dashboard, Dataset)
        .join(Dataset, Dataset.id == Dashboard.dataset_id)
        .where(Dashboard.organization_id == ctx.organization.id, Dashboard.is_archived.is_(False))
        .order_by(Dashboard.updated_at.desc())
    ).all()
    return [_serialize_dashboard_summary(d, ds) for d, ds in rows]


@router.post("", status_code=201)
def create_dashboard(
    payload: DashboardCreateRequest,
    request: Request,
    ctx: AuthContext = Depends(require_scope("write:dashboards", "analyst")),
    db: Session = Depends(get_db),
):
    ds = db.execute(
        select(Dataset).where(Dataset.id == payload.dataset_id, Dataset.organization_id == ctx.organization.id)
    ).scalar_one_or_none()
    if not ds:
        raise HTTPException(status_code=404, detail="Dataset not found")
    ws = ctx.workspace or db.execute(select(Workspace).where(Workspace.organization_id == ctx.organization.id)).scalars().first()
    dash = Dashboard(
        organization_id=ctx.organization.id,
        workspace_id=ws.id,
        dataset_id=ds.id,
        title=payload.title.strip(),
        description=payload.description,
        category=payload.category,
        theme=payload.theme,
        layout_config={"cols": 12, "rowHeight": 72},
        is_auto_generated=False,
        created_by=ctx.user.id,
        updated_by=ctx.user.id,
    )
    db.add(dash)
    db.flush()
    capture_dashboard_snapshot(db, dash, ctx.user.id, "Created dashboard")
    record_audit_event(db, action="dashboard.created", resource_type="dashboard", resource_id=dash.id, organization_id=ctx.organization.id, user_id=ctx.user.id, request=request)
    db.commit()
    return _serialize_dashboard_summary(dash, ds)


@router.post("/auto-generate/{dataset_id}", status_code=201)
def regenerate_dashboard(
    dataset_id: uuid.UUID,
    request: Request,
    ctx: AuthContext = Depends(require_scope("write:dashboards", "analyst")),
    db: Session = Depends(get_db),
):
    ds = db.execute(select(Dataset).where(Dataset.id == dataset_id, Dataset.organization_id == ctx.organization.id)).scalar_one_or_none()
    if not ds or ds.status != "ready":
        raise HTTPException(status_code=409, detail="Dataset must be ready before generating a dashboard.")
    cols = db.execute(select(DatasetColumn).where(DatasetColumn.dataset_id == ds.id).order_by(DatasetColumn.ordinal_position)).scalars().all()
    prof = db.execute(select(DataProfile).where(DataProfile.dataset_id == ds.id)).scalar_one_or_none()
    profile_dict = {
        "row_count": ds.row_count,
        "column_count": ds.column_count,
        "quality_score": ds.quality_score or 100.0,
        "columns": [
            {
                "column_name": c.column_name,
                "semantic_type": c.semantic_type,
                "distinct_count": c.distinct_count,
                "null_ratio": c.null_ratio,
                "is_sensitive": c.is_sensitive,
                "std_value": c.std_value,
            }
            for c in cols
        ],
        "date_columns_meta": prof.date_columns_meta if prof else {},
    }
    domain_info = {
        "domain": ds.detected_domain or "Custom Dataset",
        "category": f"{ds.detected_domain or 'Custom Dataset'} Dashboard",
        "executive_summary": f"Auto-generated analytics dashboard for {ds.name} ({ds.row_count:,} rows).",
    }
    blueprint = build_dashboard_blueprint(ds.name, profile_dict, domain_info)
    dash = persist_generated_dashboard(
        db,
        organization_id=ctx.organization.id,
        workspace_id=ds.workspace_id,
        dataset_id=ds.id,
        user_id=ctx.user.id,
        blueprint=blueprint,
    )
    record_audit_event(db, action="dashboard.auto_generated", resource_type="dashboard", resource_id=dash.id, organization_id=ctx.organization.id, user_id=ctx.user.id, request=request)
    db.commit()
    return _serialize_dashboard_summary(dash, ds)


@router.get("/{dashboard_id}")
def get_dashboard_detail(dashboard_id: uuid.UUID, ctx: AuthContext = Depends(require_scope("read:dashboards", "viewer")), db: Session = Depends(get_db)):
    dash = _get_org_dashboard(db, ctx.organization.id, dashboard_id)
    ds = db.get(Dataset, dash.dataset_id)
    cols = db.execute(select(DatasetColumn).where(DatasetColumn.dataset_id == dash.dataset_id).order_by(DatasetColumn.ordinal_position)).scalars().all()
    prof = db.execute(select(DataProfile).where(DataProfile.dataset_id == dash.dataset_id)).scalar_one_or_none()
    insights = db.execute(
        select(AIInsight).where(AIInsight.dataset_id == dash.dataset_id, AIInsight.is_dismissed.is_(False)).order_by(AIInsight.created_at.desc())
    ).scalars().all()

    filter_payload = []
    parquet_path = storage.resolve_existing(ds.parquet_path, org_id=ctx.organization.id) if (ds and ds.parquet_path) else None
    for f in dash.filters:
        options: list[str] = []
        if parquet_path and parquet_path.exists() and f.filter_type in ("select", "multi_select"):
            try:
                options = get_filter_options(parquet_path, f.column_name, limit=60)
            except Exception:
                options = []
        filter_payload.append({
            "id": str(f.id),
            "column_name": f.column_name,
            "filter_type": f.filter_type,
            "label": f.label,
            "default_value": f.default_value,
            "is_global": f.is_global,
            "options": options,
        })

    return {
        "dashboard": _serialize_dashboard_summary(dash, ds),
        "layout_config": dash.layout_config,
        "widgets": [_serialize_widget(w) for w in sorted(dash.widgets, key=lambda x: x.sort_order)],
        "filters": filter_payload,
        "columns": [
            {
                "column_name": c.column_name,
                "semantic_type": c.semantic_type,
                "physical_dtype": c.physical_dtype,
                "is_sensitive": c.is_sensitive,
                "distinct_count": c.distinct_count,
            }
            for c in cols
        ],
        "quality": {
            "score": ds.quality_score if ds else None,
            "missing_cell_count": prof.missing_cell_count if prof else 0,
            "missing_ratio": prof.missing_ratio if prof else 0,
            "duplicate_row_count": prof.duplicate_row_count if prof else 0,
            "duplicate_ratio": prof.duplicate_ratio if prof else 0,
            "issues": prof.quality_issues if prof else [],
            "suggestions": prof.cleaning_suggestions if prof else [],
        },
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


@router.patch("/{dashboard_id}")
def update_dashboard(
    dashboard_id: uuid.UUID,
    payload: DashboardUpdateRequest,
    request: Request,
    ctx: AuthContext = Depends(require_scope("write:dashboards", "analyst")),
    db: Session = Depends(get_db),
):
    dash = _get_org_dashboard(db, ctx.organization.id, dashboard_id)
    if payload.title is not None:
        dash.title = payload.title.strip()
    if payload.description is not None:
        dash.description = payload.description
    if payload.theme is not None:
        dash.theme = payload.theme
    if payload.layout_config is not None:
        dash.layout_config = payload.layout_config
    if payload.widget_layouts is not None:
        by_id = {w.id: w for w in dash.widgets}
        for item in payload.widget_layouts:
            w = by_id.get(item.id)
            if w:
                w.grid_x = item.grid_x
                w.grid_y = item.grid_y
                w.grid_w = item.grid_w
                w.grid_h = item.grid_h
                w.sort_order = item.sort_order
    dash.updated_by = ctx.user.id
    capture_dashboard_snapshot(db, dash, ctx.user.id, payload.change_summary or "Updated dashboard")
    record_audit_event(db, action="dashboard.updated", resource_type="dashboard", resource_id=dash.id, organization_id=ctx.organization.id, user_id=ctx.user.id, request=request)
    db.commit()
    return _serialize_dashboard_summary(dash)


@router.post("/{dashboard_id}/duplicate", status_code=201)
def duplicate_dashboard(
    dashboard_id: uuid.UUID,
    request: Request,
    ctx: AuthContext = Depends(require_scope("write:dashboards", "analyst")),
    db: Session = Depends(get_db),
):
    src = _get_org_dashboard(db, ctx.organization.id, dashboard_id)
    copy = Dashboard(
        organization_id=ctx.organization.id,
        workspace_id=src.workspace_id,
        dataset_id=src.dataset_id,
        title=f"{src.title} (Copy)"[:240],
        description=src.description,
        category=src.category,
        theme=src.theme,
        layout_config=dict(src.layout_config),
        is_auto_generated=False,
        current_version=1,
        created_by=ctx.user.id,
        updated_by=ctx.user.id,
    )
    db.add(copy)
    db.flush()
    for w in src.widgets:
        db.add(
            DashboardWidget(
                organization_id=ctx.organization.id,
                dashboard_id=copy.id,
                widget_type=w.widget_type,
                title=w.title,
                subtitle=w.subtitle,
                query_spec=dict(w.query_spec),
                chart_config=dict(w.chart_config),
                widget_filters=list(w.widget_filters),
                grid_x=w.grid_x,
                grid_y=w.grid_y,
                grid_w=w.grid_w,
                grid_h=w.grid_h,
                sort_order=w.sort_order,
            )
        )
    for f in src.filters:
        db.add(
            DashboardFilter(
                organization_id=ctx.organization.id,
                dashboard_id=copy.id,
                column_name=f.column_name,
                filter_type=f.filter_type,
                label=f.label,
                default_value=f.default_value,
                is_global=f.is_global,
                sort_order=f.sort_order,
            )
        )
    db.flush()
    capture_dashboard_snapshot(db, copy, ctx.user.id, f"Duplicated from {src.id}")
    record_audit_event(db, action="dashboard.duplicated", resource_type="dashboard", resource_id=copy.id, organization_id=ctx.organization.id, user_id=ctx.user.id, request=request)
    db.commit()
    return _serialize_dashboard_summary(copy)


@router.delete("/{dashboard_id}")
def delete_dashboard(
    dashboard_id: uuid.UUID,
    request: Request,
    ctx: AuthContext = Depends(require_scope("write:dashboards", "analyst")),
    db: Session = Depends(get_db),
):
    dash = _get_org_dashboard(db, ctx.organization.id, dashboard_id)
    record_audit_event(db, action="dashboard.deleted", resource_type="dashboard", resource_id=dash.id, organization_id=ctx.organization.id, user_id=ctx.user.id, request=request, metadata={"title": dash.title})
    db.delete(dash)
    db.commit()
    return {"message": "Dashboard deleted"}


@router.post("/{dashboard_id}/widgets", status_code=201)
def add_widget(
    dashboard_id: uuid.UUID,
    payload: WidgetCreateRequest,
    ctx: AuthContext = Depends(require_scope("write:dashboards", "analyst")),
    db: Session = Depends(get_db),
):
    dash = _get_org_dashboard(db, ctx.organization.id, dashboard_id)
    next_order = max((w.sort_order for w in dash.widgets), default=-1) + 1
    w = DashboardWidget(
        organization_id=ctx.organization.id,
        dashboard_id=dash.id,
        widget_type=payload.widget_type,
        title=payload.title.strip(),
        subtitle=payload.subtitle,
        query_spec=payload.query_spec.model_dump(),
        chart_config=payload.chart_config,
        widget_filters=[f.model_dump() for f in payload.widget_filters],
        grid_x=payload.grid_x,
        grid_y=payload.grid_y,
        grid_w=payload.grid_w,
        grid_h=payload.grid_h,
        sort_order=next_order,
    )
    db.add(w)
    db.flush()
    capture_dashboard_snapshot(db, dash, ctx.user.id, f"Added widget '{w.title}'")
    db.commit()
    return _serialize_widget(w)


@router.patch("/{dashboard_id}/widgets/{widget_id}")
def update_widget(
    dashboard_id: uuid.UUID,
    widget_id: uuid.UUID,
    payload: WidgetUpdateRequest,
    ctx: AuthContext = Depends(require_scope("write:dashboards", "analyst")),
    db: Session = Depends(get_db),
):
    dash = _get_org_dashboard(db, ctx.organization.id, dashboard_id)
    w = db.execute(
        select(DashboardWidget).where(DashboardWidget.id == widget_id, DashboardWidget.dashboard_id == dash.id)
    ).scalar_one_or_none()
    if not w:
        raise HTTPException(status_code=404, detail="Widget not found")
    for field in ("widget_type", "title", "subtitle", "chart_config", "grid_x", "grid_y", "grid_w", "grid_h", "sort_order"):
        val = getattr(payload, field)
        if val is not None:
            setattr(w, field, val)
    if payload.query_spec is not None:
        w.query_spec = payload.query_spec.model_dump()
    if payload.widget_filters is not None:
        w.widget_filters = [f.model_dump() for f in payload.widget_filters]
    capture_dashboard_snapshot(db, dash, ctx.user.id, f"Updated widget '{w.title}'")
    db.commit()
    return _serialize_widget(w)


@router.delete("/{dashboard_id}/widgets/{widget_id}")
def delete_widget(
    dashboard_id: uuid.UUID,
    widget_id: uuid.UUID,
    ctx: AuthContext = Depends(require_scope("write:dashboards", "analyst")),
    db: Session = Depends(get_db),
):
    dash = _get_org_dashboard(db, ctx.organization.id, dashboard_id)
    w = db.execute(
        select(DashboardWidget).where(DashboardWidget.id == widget_id, DashboardWidget.dashboard_id == dash.id)
    ).scalar_one_or_none()
    if not w:
        raise HTTPException(status_code=404, detail="Widget not found")
    title = w.title
    db.delete(w)
    db.flush()
    capture_dashboard_snapshot(db, dash, ctx.user.id, f"Removed widget '{title}'")
    db.commit()
    return {"message": "Widget removed"}


@router.post("/{dashboard_id}/widgets/{widget_id}/data")
def fetch_widget_data(
    dashboard_id: uuid.UUID,
    widget_id: uuid.UUID,
    payload: WidgetDataRequest,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=200),
    ctx: AuthContext = Depends(require_scope("read:dashboards", "viewer")),
    db: Session = Depends(get_db),
):
    dash = _get_org_dashboard(db, ctx.organization.id, dashboard_id)
    w = db.execute(
        select(DashboardWidget).where(DashboardWidget.id == widget_id, DashboardWidget.dashboard_id == dash.id)
    ).scalar_one_or_none()
    if not w:
        raise HTTPException(status_code=404, detail="Widget not found")
    ds = db.get(Dataset, dash.dataset_id)
    if not ds or not ds.parquet_path:
        raise HTTPException(status_code=409, detail="Dataset is not ready.")

    try:
        spec = QuerySpec.model_validate(w.query_spec)
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid widget query spec: {exc}")

    if spec.mode == "meta":
        if spec.metric == "quality_score":
            return {"mode": "kpi", "value": ds.quality_score or 100.0, "row_count": ds.row_count, "value_format": "number", "suffix": "/100"}
        return {"mode": "meta", "metric": spec.metric}

    from app.schemas.common import FilterCondition

    parsed_widget_filters: list[FilterCondition] = []
    for wf in (w.widget_filters or []):
        try:
            parsed_widget_filters.append(FilterCondition.model_validate(wf))
        except ValidationError:
            continue

    parquet_path = storage.resolve_existing(ds.parquet_path, org_id=ctx.organization.id)
    try:
        return execute_widget_query(
            parquet_path,
            spec,
            global_filters=payload.global_filters,
            widget_filters=parsed_widget_filters,
            date_column=payload.date_column,
            date_start=payload.date_start,
            date_end=payload.date_end,
            drill_column=payload.drill_column,
            drill_value=payload.drill_value,
            page=page,
            page_size=page_size,
        )
    except QueryInputError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/{dashboard_id}/versions")
def list_versions(dashboard_id: uuid.UUID, ctx: AuthContext = Depends(require_scope("read:dashboards", "viewer")), db: Session = Depends(get_db)):
    dash = _get_org_dashboard(db, ctx.organization.id, dashboard_id)
    vers = db.execute(
        select(DashboardVersion)
        .where(DashboardVersion.dashboard_id == dash.id)
        .order_by(DashboardVersion.version_number.desc())
        .limit(30)
    ).scalars().all()
    return [
        {
            "id": str(v.id),
            "version_number": v.version_number,
            "change_summary": v.change_summary,
            "created_at": v.created_at.isoformat(),
        }
        for v in vers
    ]


@router.post("/{dashboard_id}/versions/{version_number}/restore")
def restore_version(
    dashboard_id: uuid.UUID,
    version_number: int,
    ctx: AuthContext = Depends(require_scope("write:dashboards", "analyst")),
    db: Session = Depends(get_db),
):
    dash = _get_org_dashboard(db, ctx.organization.id, dashboard_id)
    ver = db.execute(
        select(DashboardVersion).where(
            DashboardVersion.dashboard_id == dash.id,
            DashboardVersion.version_number == version_number,
        )
    ).scalar_one_or_none()
    if not ver:
        raise HTTPException(status_code=404, detail="Version not found")
    snap = ver.snapshot
    dash.title = snap.get("title", dash.title)
    dash.description = snap.get("description", dash.description)
    dash.theme = snap.get("theme", dash.theme)
    db.execute(delete(DashboardWidget).where(DashboardWidget.dashboard_id == dash.id))
    for w in snap.get("widgets", []):
        db.add(
            DashboardWidget(
                organization_id=ctx.organization.id,
                dashboard_id=dash.id,
                widget_type=w["widget_type"],
                title=w["title"],
                subtitle=w.get("subtitle"),
                query_spec=w.get("query_spec", {}),
                chart_config=w.get("chart_config", {}),
                widget_filters=w.get("widget_filters", []),
                grid_x=w.get("grid_x", 0),
                grid_y=w.get("grid_y", 0),
                grid_w=w.get("grid_w", 6),
                grid_h=w.get("grid_h", 4),
                sort_order=w.get("sort_order", 0),
            )
        )
    db.flush()
    capture_dashboard_snapshot(db, dash, ctx.user.id, f"Restored from version {version_number}")
    db.commit()
    return {"message": f"Restored version {version_number}", "current_version": dash.current_version}


@router.get("/{dashboard_id}/shares")
def list_share_links(dashboard_id: uuid.UUID, ctx: AuthContext = Depends(require_scope("write:dashboards", "analyst")), db: Session = Depends(get_db)):
    dash = _get_org_dashboard(db, ctx.organization.id, dashboard_id)
    links = db.execute(
        select(ShareLink).where(ShareLink.dashboard_id == dash.id).order_by(ShareLink.created_at.desc())
    ).scalars().all()
    return [
        {
            "id": str(l.id),
            "token_prefix": l.token_prefix,
            "visibility": l.visibility,
            "allow_export": l.allow_export,
            "expose_sensitive_columns": l.expose_sensitive_columns,
            "expires_at": l.expires_at.isoformat() if l.expires_at else None,
            "revoked_at": l.revoked_at.isoformat() if l.revoked_at else None,
            "access_count": l.access_count,
            "created_at": l.created_at.isoformat(),
        }
        for l in links
    ]


@router.post("/{dashboard_id}/shares", status_code=201)
def create_share_link(
    dashboard_id: uuid.UUID,
    payload: ShareLinkCreateRequest,
    request: Request,
    ctx: AuthContext = Depends(require_scope("write:dashboards", "analyst")),
    db: Session = Depends(get_db),
):
    dash = _get_org_dashboard(db, ctx.organization.id, dashboard_id)
    raw_token = f"sh_{generate_opaque_token(24)}"
    expires_at = datetime.now(timezone.utc) + timedelta(hours=payload.expires_hours) if payload.expires_hours else None
    link = ShareLink(
        organization_id=ctx.organization.id,
        dashboard_id=dash.id,
        token_hash=hash_token(raw_token),
        token_prefix=raw_token[:10],
        visibility=payload.visibility,
        allow_export=payload.allow_export,
        expose_sensitive_columns=payload.expose_sensitive_columns,
        expires_at=expires_at,
        created_by=ctx.user.id,
    )
    db.add(link)
    record_audit_event(
        db,
        action="dashboard.share_created",
        resource_type="share_link",
        resource_id=dash.id,
        organization_id=ctx.organization.id,
        user_id=ctx.user.id,
        request=request,
        metadata={"visibility": payload.visibility, "expose_sensitive": payload.expose_sensitive_columns},
    )
    db.commit()
    return {
        "id": str(link.id),
        "token": raw_token,
        "token_prefix": link.token_prefix,
        "visibility": link.visibility,
        "expires_at": expires_at.isoformat() if expires_at else None,
    }


@router.delete("/{dashboard_id}/shares/{share_id}")
def revoke_share_link(
    dashboard_id: uuid.UUID,
    share_id: uuid.UUID,
    request: Request,
    ctx: AuthContext = Depends(require_scope("write:dashboards", "analyst")),
    db: Session = Depends(get_db),
):
    dash = _get_org_dashboard(db, ctx.organization.id, dashboard_id)
    link = db.execute(
        select(ShareLink).where(ShareLink.id == share_id, ShareLink.dashboard_id == dash.id)
    ).scalar_one_or_none()
    if not link:
        raise HTTPException(status_code=404, detail="Share link not found")
    link.revoked_at = datetime.now(timezone.utc)
    record_audit_event(db, action="dashboard.share_revoked", resource_type="share_link", resource_id=share_id, organization_id=ctx.organization.id, user_id=ctx.user.id, request=request)
    db.commit()
    return {"message": "Share link revoked"}


@router.get("/{dashboard_id}/export/pdf")
def export_dashboard_pdf(
    dashboard_id: uuid.UUID,
    ctx: AuthContext = Depends(require_scope("export:data", "viewer")),
    db: Session = Depends(get_db),
):
    dash = _get_org_dashboard(db, ctx.organization.id, dashboard_id)
    ds = db.get(Dataset, dash.dataset_id)
    if not ds or not ds.parquet_path:
        raise HTTPException(status_code=409, detail="Dataset not ready for PDF export.")
    parquet_path = storage.resolve_existing(ds.parquet_path, org_id=ctx.organization.id)

    kpis: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
    for w in dash.widgets:
        try:
            spec = QuerySpec.model_validate(w.query_spec)
            if spec.mode == "kpi":
                res = execute_widget_query(parquet_path, spec)
                kpis.append({"title": w.title, "value": res.get("value"), "delta_pct": res.get("delta_pct")})
            elif spec.mode in ("aggregate", "timeseries") and len(summaries) < 5:
                res = execute_widget_query(parquet_path, spec)
                summaries.append({"title": w.title, "labels": res.get("labels", []), "values": res.get("values", [])})
        except Exception:
            continue

    insights = db.execute(select(AIInsight).where(AIInsight.dataset_id == ds.id)).scalars().all()
    pdf_bytes = export_dashboard_to_pdf_bytes(
        dashboard_title=dash.title,
        dashboard_category=dash.category,
        dashboard_description=dash.description,
        dataset_name=ds.name,
        row_count=ds.row_count,
        quality_score=ds.quality_score,
        kpis=kpis,
        insights=[{"severity": i.severity, "title": i.title, "explanation": i.explanation} for i in insights],
        widget_summaries=summaries,
    )
    safe_name = sanitize_filename(dash.title)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}.pdf"'},
    )


@router.post("/assistant/ask")
def ask_assistant(
    payload: NLQueryRequest,
    ctx: AuthContext = Depends(require_scope("use:assistant", "viewer")),
    db: Session = Depends(get_db),
):
    ds = db.execute(
        select(Dataset).where(Dataset.id == payload.dataset_id, Dataset.organization_id == ctx.organization.id)
    ).scalar_one_or_none()
    if not ds or not ds.parquet_path:
        raise HTTPException(status_code=404, detail="Ready dataset not found.")
    cols = db.execute(
        select(DatasetColumn).where(DatasetColumn.dataset_id == ds.id).order_by(DatasetColumn.ordinal_position)
    ).scalars().all()
    col_dicts = [
        {
            "column_name": c.column_name,
            "semantic_type": c.semantic_type,
            "distinct_count": c.distinct_count,
            "is_sensitive": c.is_sensitive,
        }
        for c in cols
    ]
    parquet_path = storage.resolve_existing(ds.parquet_path, org_id=ctx.organization.id)
    return answer_natural_language_question(
        payload.question,
        parquet_path,
        col_dicts,
        allow_sensitive=has_role(ctx.role, "admin"),
    )
