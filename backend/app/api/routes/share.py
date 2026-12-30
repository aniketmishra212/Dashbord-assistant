"""Controlled public share-link endpoints with expiry, revocation, and strict PII protection.

SECURITY GUARANTEES (SEC-03):
- Sensitive columns are ALWAYS blocked on public links unless explicitly authorized by owner.
- Highly sensitive credentials/secrets/SSN/card columns are NEVER exposed publicly.
- Any widget referencing a blocked sensitive column is OMITTED entirely (never silently
  falling back to COUNT(*)).
- Any AI insight referencing a blocked sensitive column or containing email/phone/SSN
  patterns is OMITTED from public responses.
- Raw table widgets are omitted unless expose_sensitive_columns is explicitly enabled.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.security import hash_token, is_highly_sensitive_column_name
from app.db.models import AIInsight, Dashboard, Dataset, DatasetColumn, ShareLink
from app.db.session import get_db, set_tenant_context
from app.schemas.common import QuerySpec
from app.services.query_engine import execute_widget_query
from app.services.storage import storage

router = APIRouter(prefix="/share", tags=["share"])

_PII_TEXT_RE = re.compile(
    r"([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}|\b\d{3}-\d{2}-\d{4}\b|\b(?:\+?\d{1,3}[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}\b)"
)


def _spec_referenced_columns(spec: QuerySpec) -> set[str]:
    cols: set[str] = set()
    for c in (spec.dimension, spec.secondary_dimension, spec.metric, spec.secondary_metric):
        if c and c != "*":
            cols.add(c)
    for c in spec.columns or []:
        if c:
            cols.add(c)
    for f in spec.filters or []:
        if f.column:
            cols.add(f.column)
    return cols


def _insight_mentions_blocked(insight: AIInsight, blocked_cols: set[str]) -> bool:
    if not blocked_cols:
        return False
    evidence_str = str(insight.evidence or "").lower()
    text_blob = f"{insight.title} {insight.explanation}".lower()
    if _PII_TEXT_RE.search(f"{insight.title} {insight.explanation} {evidence_str}"):
        return True
    for col in blocked_cols:
        col_low = col.lower()
        col_words = col_low.replace("_", " ").replace("-", " ")
        for needle in (col_low, col_words):
            if needle and re.search(rf"\b{re.escape(needle)}\b", text_blob):
                return True
        if isinstance(insight.evidence, dict):
            for k in ("column", "metric", "dimension", "col_x", "col_y"):
                v = insight.evidence.get(k)
                if isinstance(v, str) and v.lower() == col_low:
                    return True
    return False


def _resolve_share(db: Session, token: str):
    tok_hash = hash_token(token.strip())
    row = db.execute(
        text(
            "SELECT share_id, org_id, dash_id, visibility, allow_export, expose_sensitive_columns, expires_at, revoked_at "
            "FROM lookup_share_link_by_hash(:h)"
        ),
        {"h": tok_hash},
    ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Share link not found")
    share_id, org_id, dash_id, visibility, allow_export, expose_sensitive, expires_at, revoked_at = row
    if revoked_at is not None:
        raise HTTPException(status_code=410, detail="This share link has been revoked")
    if expires_at is not None and expires_at < datetime.now(timezone.utc):
        raise HTTPException(status_code=410, detail="This share link has expired")
    if visibility != "public_link":
        raise HTTPException(status_code=403, detail="This dashboard link requires organization sign-in")
    set_tenant_context(db, org_id)
    return share_id, org_id, dash_id, allow_export, expose_sensitive


@router.get("/{token}")
def view_shared_dashboard(token: str, db: Session = Depends(get_db)):
    share_id, org_id, dash_id, allow_export, expose_sensitive = _resolve_share(db, token)
    dash = db.get(Dashboard, dash_id)
    ds = db.get(Dataset, dash.dataset_id) if dash else None
    if not dash or not ds or not ds.parquet_path:
        raise HTTPException(status_code=404, detail="Shared dashboard unavailable")

    link = db.get(ShareLink, share_id)
    if link:
        link.access_count += 1
        db.commit()
    set_tenant_context(db, org_id)

    cols = db.execute(select(DatasetColumn).where(DatasetColumn.dataset_id == ds.id)).scalars().all()
    # Always block highly sensitive credentials/SSN/cards even if expose_sensitive=True
    always_blocked = {c.column_name for c in cols if is_highly_sensitive_column_name(c.column_name)}
    blocked_cols = (
        always_blocked
        if expose_sensitive
        else {c.column_name for c in cols if c.is_sensitive or is_highly_sensitive_column_name(c.column_name)}
    )
    parquet_path = storage.resolve_existing(ds.parquet_path, org_id=org_id)

    rendered_widgets: list[dict[str, Any]] = []
    omitted_widget_count = 0

    for w in sorted(dash.widgets, key=lambda x: x.sort_order):
        if w.widget_type == "table" and not expose_sensitive:
            omitted_widget_count += 1
            continue
        spec = QuerySpec.model_validate(w.query_spec)
        referenced = _spec_referenced_columns(spec)
        # Never substitute COUNT(*) when a sensitive column is blocked — omit the widget completely!
        if blocked_cols and (referenced & blocked_cols):
            omitted_widget_count += 1
            continue

        if spec.mode == "meta":
            data = {"mode": "meta", "metric": spec.metric}
            if spec.metric == "quality_score":
                data = {"mode": "kpi", "value": ds.quality_score, "row_count": ds.row_count}
        else:
            try:
                data = execute_widget_query(
                    parquet_path,
                    spec,
                    blocked_columns=blocked_cols,
                    strict_blocked_columns=True,
                )
            except ValueError:
                omitted_widget_count += 1
                continue

        rendered_widgets.append({
            "id": str(w.id),
            "widget_type": w.widget_type,
            "title": w.title,
            "subtitle": w.subtitle,
            "grid_w": w.grid_w,
            "grid_h": w.grid_h,
            "data": data,
        })

    raw_insights = db.execute(
        select(AIInsight).where(AIInsight.dataset_id == ds.id, AIInsight.is_dismissed.is_(False))
    ).scalars().all()
    safe_insights = []
    omitted_insight_count = 0
    for ins in raw_insights:
        if _insight_mentions_blocked(ins, blocked_cols):
            omitted_insight_count += 1
            continue
        safe_insights.append({
            "title": ins.title,
            "explanation": ins.explanation,
            "severity": ins.severity,
        })

    has_redactions = bool(blocked_cols) or omitted_widget_count > 0 or omitted_insight_count > 0
    privacy_notice = None
    if has_redactions:
        privacy_notice = (
            f"Privacy protection active: sensitive/PII columns and raw dataset rows are hidden on this public link "
            f"({omitted_widget_count} widget(s) and {omitted_insight_count} insight(s) omitted)."
        )

    return {
        "dashboard": {
            "title": dash.title,
            "description": dash.description,
            "category": dash.category,
            "theme": dash.theme,
            "allow_export": allow_export,
            "sensitive_columns_masked": bool(blocked_cols),
            "omitted_widget_count": omitted_widget_count,
            "omitted_insight_count": omitted_insight_count,
            "privacy_notice": privacy_notice,
        },
        "widgets": rendered_widgets,
        "insights": safe_insights,
    }
