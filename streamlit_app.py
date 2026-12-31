"""DataVision AI — Streamlit Community Cloud Edition.

Single-session interactive BI dashboard powered directly by the repository's
deterministic Polars ingestion/profiling, sandboxed DuckDB QuerySpec engine,
grounded AI insight engine (Groq with deterministic fallback), and formula-safe exports.

NOTE: Multi-user auth/RBAC, PostgreSQL RLS, Redis rate limiting, and background
worker queues live in backend/ + frontend/ (deployed via Docker Compose or Render).
"""

from __future__ import annotations

import hashlib
import io
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

# Configure safe runtime defaults BEFORE importing backend settings/services
os.environ.setdefault("APP_ENV", "development")
os.environ.setdefault("MAX_UPLOAD_MB", "50")
os.environ.setdefault("MAX_ROWS", "250000")
os.environ.setdefault("DUCKDB_MEMORY_LIMIT", "384MB")
os.environ.setdefault("DUCKDB_THREADS", "2")

_ROOT = Path(__file__).resolve().parent
_BACKEND = _ROOT / "backend"
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

import plotly.express as px
import plotly.graph_objects as go
import polars as pl
import streamlit as st

st.set_page_config(
    page_title="DataVision AI — Instant BI Dashboard",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Inject optional Groq API key from Streamlit Cloud Secrets (never hardcoded)
try:
    _groq_secret = st.secrets.get("GROQ_API_KEY", "")
    if _groq_secret and not os.environ.get("GROQ_API_KEY"):
        os.environ["GROQ_API_KEY"] = str(_groq_secret).strip()
    _groq_model = st.secrets.get("GROQ_MODEL", "")
    if _groq_model and not os.environ.get("GROQ_MODEL"):
        os.environ["GROQ_MODEL"] = str(_groq_model).strip()
except Exception:
    pass

from app.core.config import get_settings
from app.core.security import is_highly_sensitive_column_name, sanitize_filename
from app.schemas.common import FilterCondition, QuerySpec
from app.services.ai_engine import analyze_dataset_semantics, generate_grounded_insights
from app.services.exports import (
    export_dashboard_to_pdf_bytes,
    export_parquet_to_csv_bytes,
    export_parquet_to_xlsx_bytes,
)
from app.services.ingestion import (
    ALLOWED_EXTENSIONS,
    dataframe_to_parquet,
    list_excel_sheets,
    parse_file_to_polars,
)
from app.services.nl_assistant import answer_natural_language_question
from app.services.profiler import profile_dataframe
from app.services.query_engine import QueryInputError, execute_widget_query, get_filter_options

# Subtle enterprise SaaS styling
st.markdown(
    """
    <style>
      .block-container { padding-top: 1.4rem; padding-bottom: 2.5rem; max-width: 1400px; }
      div[data-testid="stMetric"] {
        background: rgba(30, 41, 59, 0.55);
        border: 1px solid rgba(148, 163, 184, 0.16);
        border-radius: 12px;
        padding: 14px 16px;
      }
      div[data-testid="stMetricLabel"] { font-size: 0.82rem; color: #94A3B8; }
      div[data-testid="stMetricValue"] { font-size: 1.55rem; font-weight: 700; }
      .dv-badge {
        display: inline-block;
        padding: 4px 10px;
        border-radius: 999px;
        font-size: 0.78rem;
        font-weight: 600;
        background: rgba(79, 70, 229, 0.22);
        border: 1px solid rgba(99, 102, 241, 0.45);
        color: #C7D2FE;
        margin-right: 6px;
      }
      .dv-badge-ok {
        background: rgba(16, 185, 129, 0.18);
        border-color: rgba(16, 185, 129, 0.42);
        color: #A7F3D0;
      }
      .dv-badge-warn {
        background: rgba(245, 158, 11, 0.18);
        border-color: rgba(245, 158, 11, 0.42);
        color: #FDE68A;
      }
      .dv-insight-card {
        background: rgba(30, 41, 59, 0.5);
        border: 1px solid rgba(148, 163, 184, 0.16);
        border-left: 3px solid #6366F1;
        border-radius: 10px;
        padding: 14px 16px;
        margin-bottom: 10px;
      }
    </style>
    """,
    unsafe_allow_html=True,
)


def _humanize(name: str) -> str:
    return name.replace("_", " ").replace("-", " ").strip().title()


def _format_metric(val: Any, fmt: str = "compact") -> str:
    if val is None:
        return "—"
    try:
        num = float(val)
    except (TypeError, ValueError):
        return str(val)
    if fmt == "currency":
        if abs(num) >= 1_000_000:
            return f"${num / 1_000_000:,.2f}M"
        if abs(num) >= 1_000:
            return f"${num / 1_000:,.1f}K"
        return f"${num:,.2f}"
    if fmt == "percent":
        return f"{num:.1f}%"
    if abs(num) >= 1_000_000:
        return f"{num / 1_000_000:,.2f}M"
    if abs(num) >= 10_000:
        return f"{num / 1_000:,.1f}K"
    return f"{num:,.2f}" if not num.is_integer() else f"{int(num):,}"


def _fmt_for_col(col: dict[str, Any]) -> str:
    sem = col.get("semantic_type", "")
    if sem == "currency":
        return "currency"
    if sem == "percentage":
        return "percent"
    return "compact"


def _sample_sales_csv_bytes() -> bytes:
    """Explicit opt-in sample dataset (only loaded when user clicks 'Load Sample Sales Data')."""
    rows = [
        "order_date,region,country,product_category,channel,units,revenue,cost,profit,customer_segment",
    ]
    import random

    rng = random.Random(42)
    regions = [
        ("North America", "United States", 1.35),
        ("Europe", "Germany", 1.05),
        ("Europe", "United Kingdom", 0.95),
        ("Asia Pacific", "India", 1.15),
        ("Asia Pacific", "Japan", 0.9),
        ("Latin America", "Brazil", 0.75),
    ]
    cats = [
        ("Cloud Platform", 1200, 0.62),
        ("Analytics Suite", 850, 0.58),
        ("Security Add-on", 540, 0.68),
        ("Consulting", 1600, 0.42),
    ]
    channels = ["Direct", "Partner", "Online"]
    segments = ["Enterprise", "Mid-Market", "SMB"]
    for month in range(1, 13):
        season = 1.0 + (0.28 if month in (10, 11, 12) else (0.1 if month in (3, 6, 9) else -0.05))
        for i in range(40):
            day = rng.randint(1, 28)
            region, country, r_mult = rng.choice(regions)
            cat, base_price, margin = rng.choice(cats)
            units = rng.randint(1, 12)
            revenue = round(base_price * units * r_mult * season * rng.uniform(0.85, 1.2), 2)
            cost = round(revenue * (1.0 - margin) * rng.uniform(0.92, 1.08), 2)
            profit = round(revenue - cost, 2)
            rows.append(
                f"2026-{month:02d}-{day:02d},{region},{country},{cat},{rng.choice(channels)},{units},{revenue},{cost},{profit},{rng.choice(segments)}"
            )
    return ("\n".join(rows) + "\n").encode("utf-8")


def _cleanup_session_dir() -> None:
    prev = st.session_state.pop("dv_tmp_dir", None)
    if prev:
        shutil.rmtree(prev, ignore_errors=True)


def _process_uploaded_bytes(
    raw_bytes: bytes,
    filename: str,
    sheet_name: str | None = None,
) -> dict[str, Any]:
    _cleanup_session_dir()
    tmp_dir = tempfile.mkdtemp(prefix="dv_st_")
    st.session_state["dv_tmp_dir"] = tmp_dir
    safe_name = sanitize_filename(filename)
    ext = Path(safe_name).suffix.lower()
    raw_path = Path(tmp_dir) / f"upload{ext}"
    raw_path.write_bytes(raw_bytes)
    parquet_path = Path(tmp_dir) / "data.parquet"

    df, encoding, fmt_label = parse_file_to_polars(raw_path, ext, sheet_name=sheet_name)
    dataframe_to_parquet(df, parquet_path)
    profile = profile_dataframe(df)
    domain_info = analyze_dataset_semantics(safe_name, profile)
    insights = generate_grounded_insights(parquet_path, safe_name, profile, domain_info)

    # Preview capped to 100 rows for fast responsive UI
    preview_pd = df.head(100).to_pandas()
    return {
        "filename": safe_name,
        "sheet_name": sheet_name,
        "encoding": encoding,
        "format": fmt_label,
        "parquet_path": str(parquet_path),
        "row_count": df.height,
        "col_count": df.width,
        "profile": profile,
        "domain_info": domain_info,
        "insights": insights,
        "preview_pd": preview_pd,
        "chat_history": [],
    }


def _plotly_layout(fig: go.Figure, height: int = 340) -> go.Figure:
    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(15,23,42,0.35)",
        margin=dict(l=16, r=16, t=36, b=16),
        height=height,
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
        font=dict(color="#E2E8F0"),
    )
    fig.update_xaxes(gridcolor="rgba(148,163,184,0.12)")
    fig.update_yaxes(gridcolor="rgba(148,163,184,0.12)")
    return fig


def _render_series_chart(
    data: dict[str, Any],
    chart_type: str,
    title: str,
) -> None:
    labels = data.get("labels") or []
    values = data.get("values") or []
    if not labels:
        st.info("No data points match the active filters.")
        return

    if chart_type == "Donut":
        fig = go.Figure(
            data=[go.Pie(labels=labels[:12], values=values[:12], hole=0.52, textinfo="percent+label")]
        )
        fig.update_layout(title=title)
        st.plotly_chart(_plotly_layout(fig), use_container_width=True)
    elif chart_type == "Line":
        fig = px.line(x=labels, y=values, markers=True, title=title)
        fig.update_traces(line=dict(color="#818CF8", width=2.5))
        fig.update_xaxes(title_text="")
        fig.update_yaxes(title_text="")
        st.plotly_chart(_plotly_layout(fig), use_container_width=True)
    elif chart_type == "Area":
        fig = px.area(x=labels, y=values, title=title)
        fig.update_traces(line=dict(color="#6366F1", width=2), fillcolor="rgba(99,102,241,0.22)")
        fig.update_xaxes(title_text="")
        fig.update_yaxes(title_text="")
        st.plotly_chart(_plotly_layout(fig), use_container_width=True)
    else:
        fig = px.bar(x=labels, y=values, title=title, color_discrete_sequence=["#6366F1"])
        fig.update_xaxes(title_text="")
        fig.update_yaxes(title_text="")
        st.plotly_chart(_plotly_layout(fig), use_container_width=True)


def _safe_query(parquet_path: Path, spec: QuerySpec, filters: list[FilterCondition], blocked: set[str], **kw) -> dict[str, Any]:
    try:
        return execute_widget_query(
            parquet_path,
            spec,
            global_filters=filters,
            blocked_columns=blocked,
            strict_blocked_columns=True,
            **kw,
        )
    except (QueryInputError, Exception) as exc:
        return {"mode": spec.mode, "labels": [], "values": [], "points": [], "error": str(exc)}


# =============================================================================
# Sidebar — Upload, Filters & Status
# =============================================================================

settings = get_settings()
groq_enabled = bool(settings.groq_api_key.strip())

with st.sidebar:
    st.markdown("## 📊 DataVision AI")
    st.caption("Upload data → Auto-profile → Interactive BI Dashboard")

    if groq_enabled:
        st.markdown('<span class="dv-badge dv-badge-ok">🤖 Groq AI Connected</span>', unsafe_allow_html=True)
    else:
        st.markdown('<span class="dv-badge dv-badge-warn">⚙️ Deterministic Analytics Mode</span>', unsafe_allow_html=True)

    st.markdown("---")
    uploaded = st.file_uploader(
        "Upload Dataset",
        type=[e.lstrip(".") for e in sorted(ALLOWED_EXTENSIONS)],
        help="CSV, TSV, TXT, XLSX, XLS, JSON, or NDJSON (max 50 MB / 250k rows on Streamlit free tier).",
    )

    selected_sheet: str | None = None
    uploaded_bytes: bytes | None = None
    uploaded_name: str | None = None

    if uploaded is not None:
        uploaded_bytes = uploaded.getvalue()
        uploaded_name = uploaded.name
        ext = Path(uploaded_name).suffix.lower()
        if ext in (".xlsx", ".xlsm", ".xls"):
            with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tf:
                tf.write(uploaded_bytes)
                tmp_excel = Path(tf.name)
            try:
                sheets = list_excel_sheets(tmp_excel, ext)
            except Exception as exc:
                st.error(f"Could not read Excel sheets: {exc}")
                sheets = []
            finally:
                tmp_excel.unlink(missing_ok=True)
            if len(sheets) > 1:
                selected_sheet = st.selectbox("Select Excel Sheet", sheets)
            elif sheets:
                selected_sheet = sheets[0]

        if st.button("🚀 Analyze Dataset", type="primary", use_container_width=True):
            try:
                with st.spinner("Validating, profiling, and generating dashboard..."):
                    ds_state = _process_uploaded_bytes(uploaded_bytes, uploaded_name, selected_sheet)
                    st.session_state["dv_dataset"] = ds_state
                    st.session_state["dv_source_sig"] = hashlib.sha256(uploaded_bytes).hexdigest() + str(selected_sheet)
                st.success("Dashboard generated!")
            except Exception as exc:
                st.error(f"Failed to process dataset: {exc}")

        # Auto-process first time a new file/sheet is uploaded
        cur_sig = hashlib.sha256(uploaded_bytes).hexdigest() + str(selected_sheet)
        if st.session_state.get("dv_source_sig") != cur_sig:
            try:
                with st.spinner("Validating, profiling, and generating dashboard..."):
                    ds_state = _process_uploaded_bytes(uploaded_bytes, uploaded_name, selected_sheet)
                    st.session_state["dv_dataset"] = ds_state
                    st.session_state["dv_source_sig"] = cur_sig
            except Exception as exc:
                st.error(f"Failed to process dataset: {exc}")

    if st.button("✨ Try Sample Sales Dataset", use_container_width=True):
        sample = _sample_sales_csv_bytes()
        with st.spinner("Generating sample Sales Dashboard..."):
            ds_state = _process_uploaded_bytes(sample, "sample_global_sales.csv")
            st.session_state["dv_dataset"] = ds_state
            st.session_state["dv_source_sig"] = "sample_sales_v1"
        st.rerun()

    if "dv_dataset" in st.session_state:
        if st.button("🗑️ Clear Dataset", use_container_width=True):
            _cleanup_session_dir()
            st.session_state.pop("dv_dataset", None)
            st.session_state.pop("dv_source_sig", None)
            st.rerun()

    st.markdown("---")
    st.caption(
        "**Edition:** Free Streamlit Community Cloud (single-session processing; no multi-user auth/DB). "
        "Full multi-tenant SaaS with PostgreSQL RLS, Redis, & FastAPI lives in `backend/` + `frontend/`."
    )


# =============================================================================
# Main Workspace
# =============================================================================

ds = st.session_state.get("dv_dataset")

if not ds:
    st.title("DataVision AI — Instant AI Dashboard Generator")
    st.write(
        "Upload any structured file (**CSV, Excel, JSON, or NDJSON**) in the sidebar to automatically "
        "detect the business domain, profile data quality, compute grounded KPIs with **Polars & DuckDB**, "
        "generate interactive visualizations, and ask natural-language questions."
    )
    c1, c2, c3 = st.columns(3)
    c1.info("**1. Automatic Profiling**\n\nEncoding detection, duplicate checks, missing values, semantic column types & PII flags.")
    c2.info("**2. Zero Hallucination Math**\n\nEvery KPI, chart, and insight is computed deterministically via DuckDB & Polars over Parquet.")
    c3.info("**3. Interactive BI & Export**\n\nDynamic filters, chart switching, NL analytics Q&A, plus CSV, XLSX & PDF exports.")
    st.markdown("👈 **Upload a file** or click **✨ Try Sample Sales Dataset** in the sidebar to begin.")
    st.stop()

parquet_path = Path(ds["parquet_path"])
profile = ds["profile"]
cols = profile["columns"]
domain_info = ds["domain_info"]
always_blocked_cols = {c["column_name"] for c in cols if is_highly_sensitive_column_name(c["column_name"])}
blocked_cols = set(always_blocked_cols)
safe_cols = [c for c in cols if c["column_name"] not in blocked_cols]
hide_sensitive = st.sidebar.checkbox("Hide sensitive/PII columns", value=True)
if hide_sensitive:
    blocked_cols = always_blocked_cols | {c["column_name"] for c in cols if c.get("is_sensitive")}
    safe_cols = [c for c in cols if c["column_name"] not in blocked_cols]

# Sidebar Global Filters
active_filters: list[FilterCondition] = []
cat_filter_candidates = [
    c for c in safe_cols
    if c["semantic_type"] in ("categorical", "geo_country", "geo_state", "geo_city", "boolean")
    and 2 <= c["distinct_count"] <= 60
][:3]

date_cols = [c for c in safe_cols if c["semantic_type"] in ("date", "datetime")]
num_cols = sorted(
    [c for c in safe_cols if c["semantic_type"] in ("currency", "numeric", "percentage") and c["distinct_count"] > 1],
    key=lambda c: (0 if c["semantic_type"] == "currency" else (1 if c["semantic_type"] == "numeric" else 2), -(c.get("std_value") or 0)),
)
cat_cols = [
    c for c in safe_cols
    if c["semantic_type"] in ("categorical", "geo_country", "geo_state", "geo_city")
    and 2 <= c["distinct_count"] <= 50
]
geo_country_cols = [c for c in safe_cols if c["semantic_type"] == "geo_country" and c["distinct_count"] >= 2]

with st.sidebar:
    if cat_filter_candidates:
        st.markdown("### 🎛️ Global Filters")
        for fc in cat_filter_candidates:
            opts = get_filter_options(parquet_path, fc["column_name"], blocked_columns=blocked_cols, limit=60)
            if opts:
                picked = st.multiselect(_humanize(fc["column_name"]), opts, key=f"flt_{fc['column_name']}")
                if picked:
                    active_filters.append(FilterCondition(column=fc["column_name"], op="in", value=picked))

# Header Bar
domain_name = domain_info.get("category") or "Custom Dataset Dashboard"
exec_summary = domain_info.get("executive_summary")
quality_score = profile.get("quality_score")
h_col1, h_col2 = st.columns([3, 1])
with h_col1:
    st.title(f"{domain_name}")
    st.markdown(
        f'<span class="dv-badge">{ds["filename"]}</span>'
        f'<span class="dv-badge">{ds["row_count"]:,} rows × {ds["col_count"]} cols</span>'
        f'<span class="dv-badge {"dv-badge-ok" if (quality_score or 0) >= 80 else "dv-badge-warn"}">'
        f'Quality Score: {quality_score if quality_score is not None else "—"}/100</span>',
        unsafe_allow_html=True,
    )
    if exec_summary:
        st.caption(exec_summary)
with h_col2:
    time_grain = st.selectbox("Time Grain", ["month", "week", "day", "quarter", "year"], index=0)

tab_dash, tab_insights, tab_ask, tab_quality, tab_export = st.tabs(
    ["📊 Dashboard", "💡 AI Insights", "💬 Ask AI Assistant", "🧹 Data Quality & Profile", "⬇️ Export"]
)

# -----------------------------------------------------------------------------
# Tab 1: Automatic Interactive Dashboard
# -----------------------------------------------------------------------------
kpi_summaries_for_pdf: list[dict[str, Any]] = []
widget_summaries_for_pdf: list[dict[str, Any]] = []

with tab_dash:
    # KPI Cards
    kpi_items = []
    rec_res = _safe_query(parquet_path, QuerySpec(mode="kpi", aggregation="count", value_format="compact"), active_filters, blocked_cols)
    kpi_items.append(("Filtered Records", _format_metric(rec_res.get("value"), "compact"), None))
    for nc in num_cols[:3]:
        fmt = _fmt_for_col(nc)
        agg = "avg" if nc["semantic_type"] == "percentage" else "sum"
        kr = _safe_query(
            parquet_path,
            QuerySpec(mode="kpi", metric=nc["column_name"], aggregation=agg, value_format=fmt),
            active_filters,
            blocked_cols,
        )
        prefix = "Avg" if agg == "avg" else "Total"
        kpi_items.append((f"{prefix} {_humanize(nc['column_name'])}", _format_metric(kr.get("value"), fmt), kr.get("delta_pct")))

    kpi_cols = st.columns(len(kpi_items))
    for idx, (label, val_str, delta) in enumerate(kpi_items):
        kpi_cols[idx].metric(label, val_str, f"{delta:+.1f}%" if isinstance(delta, (int, float)) else None)
        kpi_summaries_for_pdf.append({"title": label, "value": val_str, "delta_pct": delta})

    st.markdown("---")
    primary_metric = num_cols[0]["column_name"] if num_cols else None
    secondary_metric = num_cols[1]["column_name"] if len(num_cols) > 1 else None
    primary_fmt = _fmt_for_col(num_cols[0]) if num_cols else "compact"

    # Row 1: Trend + Top Category
    col_l, col_r = st.columns(2)
    with col_l:
        if date_cols:
            dc = date_cols[0]["column_name"]
            trend_type = st.radio("Trend Style", ["Area", "Line", "Bar"], horizontal=True, key="trend_style")
            ts_spec = QuerySpec(
                mode="timeseries",
                dimension=dc,
                metric=primary_metric,
                aggregation="sum" if primary_metric else "count",
                time_grain=time_grain,
                value_format=primary_fmt,
            )
            ts_res = _safe_query(parquet_path, ts_spec, active_filters, blocked_cols)
            chart_title = f"{_humanize(primary_metric) if primary_metric else 'Records'} Over Time ({time_grain})"
            _render_series_chart(ts_res, trend_type, chart_title)
            widget_summaries_for_pdf.append({"title": chart_title, "labels": ts_res.get("labels", []), "values": ts_res.get("values", [])})
        elif primary_metric:
            hist_res = _safe_query(parquet_path, QuerySpec(mode="histogram", metric=primary_metric, bins=16), active_filters, blocked_cols)
            _render_series_chart(hist_res, "Bar", f"Distribution of {_humanize(primary_metric)}")
        else:
            st.info("No date or numeric columns available for trend visualization.")

    with col_r:
        if cat_cols:
            chosen_dim = st.selectbox(
                "Breakdown Dimension",
                [c["column_name"] for c in cat_cols],
                format_func=_humanize,
                key="bar_dim",
            )
            cat_style = st.radio("Chart Type", ["Bar", "Donut", "Line"], horizontal=True, key="cat_style")
            agg_spec = QuerySpec(
                mode="aggregate",
                dimension=chosen_dim,
                metric=primary_metric,
                aggregation="sum" if primary_metric else "count",
                sort_dir="desc",
                limit=12,
                value_format=primary_fmt,
            )
            agg_res = _safe_query(parquet_path, agg_spec, active_filters, blocked_cols)
            bar_title = f"{_humanize(primary_metric) if primary_metric else 'Records'} by {_humanize(chosen_dim)}"
            _render_series_chart(agg_res, cat_style, bar_title)
            widget_summaries_for_pdf.append({"title": bar_title, "labels": agg_res.get("labels", []), "values": agg_res.get("values", [])})
        else:
            st.info("No categorical columns available for breakdown.")

    # Row 2: Secondary Breakdown / Scatter / Histogram
    col_a, col_b = st.columns(2)
    with col_a:
        if primary_metric and secondary_metric:
            sc_spec = QuerySpec(
                mode="scatter",
                metric=primary_metric,
                secondary_metric=secondary_metric,
                dimension=cat_cols[0]["column_name"] if cat_cols else None,
                limit=300,
            )
            sc_res = _safe_query(parquet_path, sc_spec, active_filters, blocked_cols)
            pts = sc_res.get("points") or []
            if pts:
                fig = px.scatter(
                    x=[p["x"] for p in pts],
                    y=[p["y"] for p in pts],
                    hover_name=[p.get("label", "") for p in pts],
                    title=f"{_humanize(primary_metric)} vs. {_humanize(secondary_metric)}",
                    color_discrete_sequence=["#38BDF8"],
                )
                fig.update_xaxes(title_text=_humanize(primary_metric))
                fig.update_yaxes(title_text=_humanize(secondary_metric))
                st.plotly_chart(_plotly_layout(fig), use_container_width=True)
        elif primary_metric:
            hist_res = _safe_query(parquet_path, QuerySpec(mode="histogram", metric=primary_metric, bins=16), active_filters, blocked_cols)
            _render_series_chart(hist_res, "Bar", f"Distribution of {_humanize(primary_metric)}")

    with col_b:
        if len(cat_cols) >= 2:
            hm_spec = QuerySpec(
                mode="heatmap",
                dimension=cat_cols[0]["column_name"],
                secondary_dimension=cat_cols[1]["column_name"],
                metric=primary_metric,
                aggregation="sum" if primary_metric else "count",
            )
            hm_res = _safe_query(parquet_path, hm_spec, active_filters, blocked_cols)
            x_lbls, y_lbls, mat = hm_res.get("x_labels", []), hm_res.get("y_labels", []), hm_res.get("data", [])
            if x_lbls and y_lbls and mat:
                z = [[0.0 for _ in x_lbls] for _ in y_lbls]
                for xi, yi, val in mat:
                    if val is not None:
                        z[yi][xi] = float(val)
                fig = go.Figure(data=go.Heatmap(z=z, x=x_lbls, y=y_lbls, colorscale="Indigo" if False else "Viridis"))
                fig.update_layout(title=f"{_humanize(primary_metric) if primary_metric else 'Count'}: {_humanize(cat_cols[1]['column_name'])} × {_humanize(cat_cols[0]['column_name'])}")
                st.plotly_chart(_plotly_layout(fig), use_container_width=True)
        elif len(cat_cols) == 1 and primary_metric:
            hist_res = _safe_query(parquet_path, QuerySpec(mode="histogram", metric=primary_metric, bins=16), active_filters, blocked_cols)
            _render_series_chart(hist_res, "Bar", f"Distribution of {_humanize(primary_metric)}")

    # Geographic Choropleth when country column exists
    if geo_country_cols:
        gc = geo_country_cols[0]["column_name"]
        geo_res = _safe_query(
            parquet_path,
            QuerySpec(mode="geo", dimension=gc, metric=primary_metric, aggregation="sum" if primary_metric else "count", limit=200),
            active_filters,
            blocked_cols,
        )
        if geo_res.get("labels"):
            fig = px.choropleth(
                locations=geo_res["labels"],
                locationmode="country names",
                color=geo_res["values"],
                title=f"Geographic View — {_humanize(primary_metric) if primary_metric else 'Records'} by {_humanize(gc)}",
                color_continuous_scale="Blues",
            )
            st.plotly_chart(_plotly_layout(fig, height=380), use_container_width=True)


# -----------------------------------------------------------------------------
# Tab 2: Grounded AI Insights
# -----------------------------------------------------------------------------
with tab_insights:
    st.subheader("Business Insights (Backed by DuckDB / Polars Calculations)")
    insights = ds.get("insights") or []
    visible_insights = [
        ins for ins in insights
        if not (hide_sensitive and any(bc.lower() in (ins.get("title", "") + " " + ins.get("explanation", "")).lower() for bc in blocked_cols))
    ]
    if not visible_insights:
        st.info("No non-sensitive insights generated for this dataset.")
    else:
        import html as _html

        for ins in visible_insights:
            sev = _html.escape(str(ins.get("severity", "info")).upper())
            safe_title = _html.escape(str(ins.get("title", "Insight")))
            safe_explanation = _html.escape(str(ins.get("explanation", "")))
            st.markdown(
                f"""<div class="dv-insight-card">
                    <strong>{safe_title}</strong>
                    <span class="dv-badge">{sev}</span><br/>
                    <span style="color:#CBD5E1;font-size:0.93rem;">{safe_explanation}</span>
                </div>""",
                unsafe_allow_html=True,
            )
            if ins.get("evidence"):
                with st.expander("View calculation evidence"):
                    st.json(ins["evidence"])


# -----------------------------------------------------------------------------
# Tab 3: Natural-Language Analytics Assistant
# -----------------------------------------------------------------------------
with tab_ask:
    st.subheader("Ask Your Data")
    st.caption(
        "Every answer is computed via a strict Pydantic `QuerySpec` executed in DuckDB — "
        "**zero arbitrary AI-generated SQL or Python is ever run**."
    )
    q = st.text_input("Ask a question (e.g., 'What are the top categories by revenue?' or 'Show monthly trend')")
    if st.button("Ask Assistant", type="primary") and q.strip():
        with st.spinner("Running validated DuckDB query..."):
            res = answer_natural_language_question(
                q.strip(),
                parquet_path,
                cols,
                profile=profile,
                allow_sensitive=not hide_sensitive,
            )
        ds["chat_history"].insert(0, res)

    for entry in ds.get("chat_history", []):
        st.markdown(f"**Q:** {entry['question']}")
        st.success(entry["answer"])
        with st.expander(f"Trace ({entry.get('provider', 'deterministic')} · {entry.get('model_name', '')})"):
            st.json(entry.get("trace", {}))


# -----------------------------------------------------------------------------
# Tab 4: Data Quality & Column Profile
# -----------------------------------------------------------------------------
with tab_quality:
    st.subheader("Data Quality Overview")
    q1, q2, q3, q4 = st.columns(4)
    q1.metric("Quality Score", f"{profile.get('quality_score', '—')}/100")
    q2.metric("Rows", f"{profile.get('row_count', 0):,}")
    q3.metric("Duplicate Rows", f"{profile.get('duplicate_row_count', 0):,}")
    q4.metric("Missing Cells", f"{profile.get('missing_cell_count', 0):,}")

    col_rows = [
        {
            "Column": c["column_name"],
            "Semantic Type": c["semantic_type"],
            "Raw Dtype": c.get("physical_dtype", "unknown"),
            "Null %": round((c.get("null_ratio") or 0) * 100, 2),
            "Distinct": c.get("distinct_count"),
            "Min": c.get("min_value"),
            "Max": c.get("max_value"),
            "Mean": c.get("mean_value"),
            "Sensitive": "Yes" if (c.get("is_sensitive") or c["column_name"] in always_blocked_cols) else "No",
        }
        for c in cols
    ]
    st.dataframe(col_rows, use_container_width=True, hide_index=True)

    st.subheader("Sample Rows (First 100)")
    preview = ds["preview_pd"].copy()
    if blocked_cols:
        preview = preview[[c for c in preview.columns if c not in blocked_cols]]
    st.dataframe(preview, use_container_width=True, hide_index=True)


# -----------------------------------------------------------------------------
# Tab 5: Exports
# -----------------------------------------------------------------------------
with tab_export:
    st.subheader("Export Processed Data & Executive Report")
    export_blocked = blocked_cols if hide_sensitive else always_blocked_cols
    stem = Path(ds["filename"]).stem

    ec1, ec2, ec3 = st.columns(3)
    with ec1:
        csv_bytes = export_parquet_to_csv_bytes(parquet_path, blocked_columns=export_blocked)
        st.download_button(
            "⬇️ Download CSV (Formula-Safe)",
            data=csv_bytes,
            file_name=f"{stem}_processed.csv",
            mime="text/csv",
            use_container_width=True,
        )
    with ec2:
        xlsx_bytes = export_parquet_to_xlsx_bytes(parquet_path, sheet_name="Data", blocked_columns=export_blocked)
        st.download_button(
            "⬇️ Download Excel (.xlsx)",
            data=xlsx_bytes,
            file_name=f"{stem}_processed.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            use_container_width=True,
        )
    with ec3:
        pdf_bytes = export_dashboard_to_pdf_bytes(
            dashboard_title=domain_name,
            dashboard_category=domain_name,
            dashboard_description=exec_summary,
            dataset_name=ds["filename"],
            row_count=ds["row_count"],
            quality_score=quality_score,
            kpis=kpi_summaries_for_pdf,
            insights=visible_insights,
            widget_summaries=widget_summaries_for_pdf,
        )
        st.download_button(
            "⬇️ Download PDF Report",
            data=pdf_bytes,
            file_name=f"{stem}_report.pdf",
            mime="application/pdf",
            use_container_width=True,
        )
