"""Dynamic automatic dashboard generator tailored to each dataset's schema and domain."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from app.db.models import Dashboard, DashboardFilter, DashboardVersion, DashboardWidget


def _fmt_for_col(col: dict[str, Any]) -> str:
    sem = col["semantic_type"]
    if sem == "currency":
        return "currency"
    if sem == "percentage":
        return "percent"
    return "compact"


def _humanize(col_name: str) -> str:
    return col_name.replace("_", " ").replace("-", " ").strip().title()


def build_dashboard_blueprint(
    dataset_name: str,
    profile: dict[str, Any],
    domain_info: dict[str, Any],
) -> dict[str, Any]:
    """Generate a tailored, zero-clutter dashboard blueprint based purely on actual columns."""
    cols: list[dict[str, Any]] = profile["columns"]
    num_cols = [c for c in cols if c["semantic_type"] in ("currency", "numeric", "percentage") and c["distinct_count"] > 1]
    cat_cols = [c for c in cols if c["semantic_type"] == "categorical" and 2 <= c["distinct_count"] <= 35]
    geo_cols = [c for c in cols if c["semantic_type"] in ("geo_country", "geo_state", "geo_city") and c["distinct_count"] >= 2]
    date_cols = [c for c in cols if c["semantic_type"] in ("date", "datetime")]

    # Prioritize meaningful business metrics
    num_cols.sort(
        key=lambda c: (
            0 if c["semantic_type"] == "currency" else (1 if c["semantic_type"] == "numeric" else 2),
            c["null_ratio"],
            -(c["distinct_count"]),
        )
    )
    cat_cols.sort(key=lambda c: (0 if 3 <= c["distinct_count"] <= 12 else 1, c["null_ratio"], c["distinct_count"]))

    primary_metric = num_cols[0] if num_cols else None
    secondary_metric = num_cols[1] if len(num_cols) > 1 else None
    primary_date = date_cols[0] if date_cols else None
    primary_grain = (
        profile.get("date_columns_meta", {}).get(primary_date["column_name"], {}).get("recommended_grain", "month")
        if primary_date
        else "month"
    )

    widgets: list[dict[str, Any]] = []
    sort_idx = 0
    y_cursor = 0

    def add_widget(
        wtype: str,
        title: str,
        subtitle: str,
        query_spec: dict[str, Any],
        x: int,
        y: int,
        w: int,
        h: int,
        chart_config: dict[str, Any] | None = None,
    ) -> None:
        nonlocal sort_idx
        widgets.append({
            "widget_type": wtype,
            "title": title[:200],
            "subtitle": subtitle[:280],
            "query_spec": query_spec,
            "chart_config": chart_config or {},
            "grid_x": x,
            "grid_y": y,
            "grid_w": w,
            "grid_h": h,
            "sort_order": sort_idx,
        })
        sort_idx += 1

    # Row 0: 4 Dynamic KPI Cards (grid_h = 2)
    kpi_specs: list[tuple[str, str, dict[str, Any]]] = [
        (
            "Total Records",
            "Active filtered row count",
            {"mode": "kpi", "aggregation": "count", "value_format": "number", "compare_previous": bool(primary_date)},
        )
    ]
    for col in num_cols[:3]:
        agg = "avg" if col["semantic_type"] == "percentage" else "sum"
        agg_label = "Average" if agg == "avg" else "Total"
        kpi_specs.append((
            f"{agg_label} {_humanize(col['column_name'])}",
            f"{agg_label} across matching records",
            {
                "mode": "kpi",
                "metric": col["column_name"],
                "aggregation": agg,
                "value_format": _fmt_for_col(col),
                "compare_previous": bool(primary_date),
            },
        ))
    if len(kpi_specs) < 4 and cat_cols:
        cc = cat_cols[0]
        kpi_specs.append((
            f"Unique {_humanize(cc['column_name'])}",
            "Distinct category segments",
            {"mode": "kpi", "metric": cc["column_name"], "aggregation": "count_distinct", "value_format": "number"},
        ))
    if len(kpi_specs) < 4:
        kpi_specs.append((
            "Data Quality Score",
            "Completeness & consistency score",
            {"mode": "meta", "metric": "quality_score", "value_format": "number"},
        ))

    col_w = 12 // max(len(kpi_specs[:4]), 1)
    for idx, (title, sub, qspec) in enumerate(kpi_specs[:4]):
        add_widget("kpi", title, sub, qspec, idx * col_w, y_cursor, col_w, 2)
    y_cursor += 2

    # Row 1: Primary Trend (if date column exists) + Top Category Breakdown
    if primary_date and primary_metric:
        add_widget(
            "area",
            f"{_humanize(primary_metric['column_name'])} Trend Over Time",
            f"Grouped by {primary_grain} on {_humanize(primary_date['column_name'])}",
            {
                "mode": "timeseries",
                "dimension": primary_date["column_name"],
                "metric": primary_metric["column_name"],
                "aggregation": "avg" if primary_metric["semantic_type"] == "percentage" else "sum",
                "time_grain": primary_grain,
                "limit": 120,
                "value_format": _fmt_for_col(primary_metric),
            },
            0, y_cursor, 8 if cat_cols else 12, 4,
            {"smooth": True},
        )
        if cat_cols:
            dc = cat_cols[0]
            add_widget(
                "donut" if dc["distinct_count"] <= 7 else "bar",
                f"{_humanize(primary_metric['column_name'])} by {_humanize(dc['column_name'])}",
                f"Distribution across {_humanize(dc['column_name'])}",
                {
                    "mode": "aggregate",
                    "dimension": dc["column_name"],
                    "metric": primary_metric["column_name"],
                    "aggregation": "avg" if primary_metric["semantic_type"] == "percentage" else "sum",
                    "sort_dir": "desc",
                    "limit": 8,
                    "value_format": _fmt_for_col(primary_metric),
                },
                8, y_cursor, 4, 4,
            )
        y_cursor += 4
    elif cat_cols:
        # No date column: two complementary categorical charts side-by-side
        c1 = cat_cols[0]
        m_name = primary_metric["column_name"] if primary_metric else None
        m_fmt = _fmt_for_col(primary_metric) if primary_metric else "number"
        agg = "avg" if (primary_metric and primary_metric["semantic_type"] == "percentage") else ("sum" if primary_metric else "count")
        add_widget(
            "bar",
            f"{(_humanize(m_name) if m_name else 'Records')} by {_humanize(c1['column_name'])}",
            f"Top segments ranked by {agg}",
            {
                "mode": "aggregate",
                "dimension": c1["column_name"],
                "metric": m_name,
                "aggregation": agg,
                "sort_dir": "desc",
                "limit": 12,
                "value_format": m_fmt,
            },
            0, y_cursor, 7 if len(cat_cols) > 1 else 12, 4,
        )
        if len(cat_cols) > 1:
            c2 = cat_cols[1]
            add_widget(
                "donut" if c2["distinct_count"] <= 8 else "bar",
                f"Share by {_humanize(c2['column_name'])}",
                f"Composition across {_humanize(c2['column_name'])}",
                {
                    "mode": "aggregate",
                    "dimension": c2["column_name"],
                    "metric": m_name,
                    "aggregation": agg,
                    "sort_dir": "desc",
                    "limit": 8,
                    "value_format": m_fmt,
                },
                7, y_cursor, 5, 4,
            )
        y_cursor += 4

    # Row 2: Secondary Breakdown + Distribution Histogram / Scatter / Geo / Heatmap
    row2_items: list[dict[str, Any]] = []
    if primary_date and len(cat_cols) > 1 and primary_metric:
        c2 = cat_cols[1]
        row2_items.append({
            "wtype": "bar",
            "title": f"Top {_humanize(c2['column_name'])} by {_humanize(primary_metric['column_name'])}",
            "subtitle": f"Horizontal ranking of {_humanize(c2['column_name'])}",
            "qspec": {
                "mode": "aggregate",
                "dimension": c2["column_name"],
                "metric": primary_metric["column_name"],
                "aggregation": "avg" if primary_metric["semantic_type"] == "percentage" else "sum",
                "sort_dir": "desc",
                "limit": 10,
                "value_format": _fmt_for_col(primary_metric),
            },
            "cfg": {"horizontal": True},
        })

    if geo_cols and primary_metric:
        gc = geo_cols[0]
        row2_items.append({
            "wtype": "geo",
            "title": f"Geographic Breakdown: {_humanize(gc['column_name'])}",
            "subtitle": f"{_humanize(primary_metric['column_name'])} across locations",
            "qspec": {
                "mode": "geo",
                "dimension": gc["column_name"],
                "metric": primary_metric["column_name"],
                "aggregation": "sum",
                "sort_dir": "desc",
                "limit": 15,
                "value_format": _fmt_for_col(primary_metric),
            },
            "cfg": {},
        })

    if primary_metric and secondary_metric:
        row2_items.append({
            "wtype": "scatter",
            "title": f"{_humanize(primary_metric['column_name'])} vs {_humanize(secondary_metric['column_name'])}",
            "subtitle": "Correlation & outlier distribution",
            "qspec": {
                "mode": "scatter",
                "metric": primary_metric["column_name"],
                "secondary_metric": secondary_metric["column_name"],
                "dimension": cat_cols[0]["column_name"] if cat_cols else None,
                "limit": 250,
            },
            "cfg": {},
        })

    if primary_metric:
        row2_items.append({
            "wtype": "histogram",
            "title": f"{_humanize(primary_metric['column_name'])} Distribution",
            "subtitle": "Frequency histogram across value bins",
            "qspec": {
                "mode": "histogram",
                "metric": primary_metric["column_name"],
                "bins": 14,
            },
            "cfg": {},
        })

    if len(cat_cols) >= 2 and primary_metric:
        row2_items.append({
            "wtype": "heatmap",
            "title": f"{_humanize(cat_cols[0]['column_name'])} × {_humanize(cat_cols[1]['column_name'])}",
            "subtitle": f"Matrix intensity by {_humanize(primary_metric['column_name'])}",
            "qspec": {
                "mode": "heatmap",
                "dimension": cat_cols[0]["column_name"],
                "secondary_dimension": cat_cols[1]["column_name"],
                "metric": primary_metric["column_name"],
                "aggregation": "avg" if primary_metric["semantic_type"] == "percentage" else "sum",
            },
            "cfg": {},
        })

    # Place up to 4 widgets in pairs of 6-cols
    for i in range(0, min(len(row2_items), 4), 2):
        pair = row2_items[i : i + 2]
        w_each = 6 if len(pair) == 2 else 12
        for j, item in enumerate(pair):
            add_widget(item["wtype"], item["title"], item["subtitle"], item["qspec"], j * w_each, y_cursor, w_each, 4, item["cfg"])
        y_cursor += 4

    # Row 3: AI Insights + Data Quality Health Panel
    add_widget(
        "insight",
        "AI & Statistical Business Insights",
        "Every finding is backed by deterministic dataset calculations",
        {"mode": "meta", "metric": "insights"},
        0, y_cursor, 8, 4,
    )
    add_widget(
        "quality",
        "Data Quality & Cleaning Advisor",
        "Completeness, duplicates, outliers, and recommended actions",
        {"mode": "meta", "metric": "quality"},
        8, y_cursor, 4, 4,
    )
    y_cursor += 4

    # Row 4: Paginated Interactive Data Table
    table_cols = [c["column_name"] for c in cols if not c["is_sensitive"]][:10] or [c["column_name"] for c in cols[:10]]
    add_widget(
        "table",
        "Dataset Records Explorer",
        "Paginated, filterable table backed by Apache Parquet & DuckDB",
        {"mode": "table", "columns": table_cols, "limit": 25},
        0, y_cursor, 12, 5,
    )

    # Global Filters
    filters: list[dict[str, Any]] = []
    if primary_date:
        filters.append({
            "column_name": primary_date["column_name"],
            "filter_type": "date_range",
            "label": primary_date["column_name"],
            "sort_order": 0,
        })
    for idx, cc in enumerate((cat_cols + geo_cols)[:4], start=1):
        if any(f["column_name"] == cc["column_name"] for f in filters):
            continue
        filters.append({
            "column_name": cc["column_name"],
            "filter_type": "select",
            "label": cc["column_name"],
            "sort_order": idx,
        })

    return {
        "title": f"{dataset_name} — {domain_info.get('category', 'Analytics Dashboard')}",
        "description": domain_info.get("executive_summary", f"Automatically generated dashboard for {dataset_name}."),
        "category": domain_info.get("category", "Custom Dataset Dashboard"),
        "theme": "dark",
        "widgets": widgets,
        "filters": filters,
    }


def persist_generated_dashboard(
    db: Session,
    *,
    organization_id: uuid.UUID,
    workspace_id: uuid.UUID,
    dataset_id: uuid.UUID,
    user_id: uuid.UUID | None,
    blueprint: dict[str, Any],
) -> Dashboard:
    dashboard = Dashboard(
        organization_id=organization_id,
        workspace_id=workspace_id,
        dataset_id=dataset_id,
        title=blueprint["title"],
        description=blueprint["description"],
        category=blueprint["category"],
        theme=blueprint.get("theme", "dark"),
        layout_config={"cols": 12, "rowHeight": 72},
        is_auto_generated=True,
        current_version=1,
        created_by=user_id,
        updated_by=user_id,
    )
    db.add(dashboard)
    db.flush()

    for w in blueprint["widgets"]:
        db.add(
            DashboardWidget(
                organization_id=organization_id,
                dashboard_id=dashboard.id,
                widget_type=w["widget_type"],
                title=w["title"],
                subtitle=w["subtitle"],
                query_spec=w["query_spec"],
                chart_config=w["chart_config"],
                widget_filters=[],
                grid_x=w["grid_x"],
                grid_y=w["grid_y"],
                grid_w=w["grid_w"],
                grid_h=w["grid_h"],
                sort_order=w["sort_order"],
            )
        )

    for f in blueprint["filters"]:
        db.add(
            DashboardFilter(
                organization_id=organization_id,
                dashboard_id=dashboard.id,
                column_name=f["column_name"],
                filter_type=f["filter_type"],
                label=f["label"],
                is_global=True,
                sort_order=f["sort_order"],
            )
        )

    db.add(
        DashboardVersion(
            organization_id=organization_id,
            dashboard_id=dashboard.id,
            version_number=1,
            snapshot=blueprint,
            change_summary="Initial auto-generated dashboard",
            created_by=user_id,
        )
    )
    db.flush()
    return dashboard


def capture_dashboard_snapshot(db: Session, dashboard: Dashboard, user_id: uuid.UUID | None, summary: str) -> DashboardVersion:
    db.flush()
    widgets_data = [
        {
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
        for w in sorted(dashboard.widgets, key=lambda x: x.sort_order)
    ]
    filters_data = [
        {
            "column_name": f.column_name,
            "filter_type": f.filter_type,
            "label": f.label,
            "default_value": f.default_value,
            "is_global": f.is_global,
            "sort_order": f.sort_order,
        }
        for f in sorted(dashboard.filters, key=lambda x: x.sort_order)
    ]
    dashboard.current_version += 1
    version = DashboardVersion(
        organization_id=dashboard.organization_id,
        dashboard_id=dashboard.id,
        version_number=dashboard.current_version,
        snapshot={
            "title": dashboard.title,
            "description": dashboard.description,
            "category": dashboard.category,
            "theme": dashboard.theme,
            "layout_config": dashboard.layout_config,
            "widgets": widgets_data,
            "filters": filters_data,
        },
        change_summary=summary[:300],
        created_by=user_id,
    )
    db.add(version)
    return version
