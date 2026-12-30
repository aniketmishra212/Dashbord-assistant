"""Natural-Language Analytics Assistant backed strictly by validated QuerySpec & DuckDB.

NEVER executes arbitrary AI-generated SQL or Python. Every answer includes a traceable
calculation explanation and the exact QuerySpec used.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

from app.schemas.common import QuerySpec
from app.services.ai_engine import groq_client
from app.services.query_engine import execute_widget_query

logger = logging.getLogger(__name__)


def _match_column(question_lower: str, columns: list[dict[str, Any]], semantic_types: set[str] | None = None) -> dict[str, Any] | None:
    candidates = [c for c in columns if not semantic_types or c["semantic_type"] in semantic_types]
    if not candidates:
        return None
    # Direct name or token overlap match
    best = None
    best_score = 0
    for col in candidates:
        cname = col["column_name"].lower()
        tokens = [t for t in re.split(r"[_\s\-]+", cname) if len(t) >= 3]
        score = 0
        if cname in question_lower:
            score += 10
        for tok in tokens:
            if tok in question_lower:
                score += 3
        if score > best_score:
            best_score = score
            best = col
    return best if best_score > 0 else candidates[0]


def _deterministic_plan(question: str, columns: list[dict[str, Any]]) -> tuple[QuerySpec, str]:
    q = question.lower()
    num_types = {"currency", "numeric", "percentage"}
    cat_types = {"categorical", "geo_country", "geo_state", "geo_city", "text"}
    date_types = {"date", "datetime"}

    metric_col = _match_column(q, columns, num_types)
    metric_name = metric_col["column_name"] if metric_col else None
    agg = "avg" if any(w in q for w in ("average", "avg", "mean")) or (metric_col and metric_col["semantic_type"] == "percentage") else "sum"
    if any(w in q for w in ("how many", "count", "total rows", "number of")):
        if not metric_col or "row" in q or "record" in q:
            agg = "count"
            metric_name = None

    date_col = _match_column(q, columns, date_types)
    cat_col = _match_column(q, columns, cat_types)

    # Time-series / monthly / growth / highest month / why decrease
    if date_col and any(w in q for w in ("month", "monthly", "week", "daily", "year", "quarter", "trend", "growth", "over time", "decrease", "increase", "drop", "spike", "unusual")):
        grain = "month"
        if "day" in q or "daily" in q:
            grain = "day"
        elif "week" in q:
            grain = "week"
        elif "quarter" in q:
            grain = "quarter"
        elif "year" in q:
            grain = "year"
        return (
            QuerySpec(
                mode="timeseries",
                dimension=date_col["column_name"],
                metric=metric_name,
                aggregation=agg if metric_name else "count",
                time_grain=grain,
                limit=60,
            ),
            f"Aggregated {agg}({metric_name or '*'}) grouped by {grain} using '{date_col['column_name']}'.",
        )

    # Top / best / lowest / breakdown
    if cat_col and any(w in q for w in ("top", "best", "highest", "leading", "worst", "lowest", "bottom", "by ", "which", "compare", "breakdown", "perform")):
        sort_dir = "asc" if any(w in q for w in ("worst", "lowest", "bottom", "least", "smallest")) else "desc"
        limit_match = re.search(r"\btop\s+(\d{1,2})\b", q)
        lim = int(limit_match.group(1)) if limit_match else 10
        return (
            QuerySpec(
                mode="aggregate",
                dimension=cat_col["column_name"],
                metric=metric_name,
                aggregation=agg if metric_name else "count",
                sort_dir=sort_dir,
                limit=max(1, min(lim, 25)),
            ),
            f"Ranked '{cat_col['column_name']}' by {agg}({metric_name or '*'}) ({sort_dir}, top {lim}).",
        )

    # Fallback single KPI
    return (
        QuerySpec(mode="kpi", metric=metric_name, aggregation=agg if metric_name else "count", compare_previous=bool(date_col)),
        f"Computed overall {agg}({metric_name or '*'}) across the full dataset.",
    )


def answer_natural_language_question(
    question: str,
    parquet_path: Path,
    columns: list[dict[str, Any]],
    profile: dict[str, Any] | None = None,
    allow_sensitive: bool = False,
) -> dict[str, Any]:
    """Plan, validate, execute, and explain an NL analytics question using real DuckDB results."""
    blocked_cols = set() if allow_sensitive else {c["column_name"] for c in columns if c.get("is_sensitive")}
    safe_columns = [c for c in columns if c["column_name"] not in blocked_cols]
    valid_col_names = {c["column_name"] for c in safe_columns}
    provider = "deterministic"
    model_name = "datavision-nl-v1"

    spec, plan_reason = _deterministic_plan(question, safe_columns or columns)
    if blocked_cols:
        if spec.metric in blocked_cols or spec.dimension in blocked_cols:
            return {
                "question": question,
                "answer": "This question targets a sensitive/PII column that is restricted for your role.",
                "provider": "deterministic",
                "model_name": "datavision-policy-guard",
                "trace": {"reasoning": "Blocked sensitive column access", "query_spec": {}, "calculation_engine": "Policy Guard"},
                "data": {"mode": "kpi", "value": None, "row_count": 0},
            }

    # Optionally ask Groq to emit a strict QuerySpec JSON (never SQL!)
    if groq_client.is_available:
        col_summary = [
            {"name": c["column_name"], "semantic_type": c["semantic_type"], "distinct": c["distinct_count"]}
            for c in safe_columns[:40]
        ]
        sys_prompt = (
            "Convert the user's analytics question into a safe structured QuerySpec JSON. NEVER output SQL. "
            "Allowed keys: mode ('kpi'|'aggregate'|'timeseries'|'histogram'|'scatter'), "
            "dimension (exact column name or null), metric (exact numeric column name or null), "
            "aggregation ('sum'|'avg'|'min'|'max'|'count'|'count_distinct'|'median'), "
            "time_grain ('day'|'week'|'month'|'quarter'|'year'|null), sort_dir ('asc'|'desc'), limit (int 1..25). "
            'Wrap as {"query_spec": {...}, "reasoning": "..."}'
        )
        try:
            ai_plan, used_model = groq_client.complete_json(
                sys_prompt,
                json.dumps({"question": question, "columns": col_summary}),
            )
            raw_spec = ai_plan.get("query_spec") or {}
            # Validate column existence before Pydantic compilation
            for key in ("dimension", "metric", "secondary_metric", "secondary_dimension"):
                if raw_spec.get(key) and raw_spec[key] not in valid_col_names:
                    raw_spec[key] = None
            spec = QuerySpec.model_validate(raw_spec)
            plan_reason = str(ai_plan.get("reasoning") or plan_reason)[:300]
            provider = "groq"
            model_name = used_model
        except Exception as exc:
            logger.warning("Groq NL planning failed; using deterministic planner: %s", exc)

    result = execute_widget_query(
        parquet_path,
        spec,
        blocked_columns=blocked_cols,
        strict_blocked_columns=True,
    )

    # Build deterministic factual answer from actual calculated output
    answer = ""
    if result.get("mode") == "kpi":
        val = result.get("value")
        answer = f"The calculated {spec.aggregation} of **{spec.metric or 'records'}** is **{val:,.2f}** across {result.get('row_count', 0):,} rows." if isinstance(val, (int, float)) else f"Calculated value: {val}"
    elif result.get("mode") == "aggregate":
        labels = result.get("labels", [])
        values = result.get("values", [])
        if labels:
            top_items = [f"**{lbl}** ({val:,.2f})" if isinstance(val, (int, float)) else f"**{lbl}** ({val})" for lbl, val in zip(labels[:5], values[:5])]
            answer = f"Top results for **{spec.metric or 'records'}** by **{spec.dimension}**: " + ", ".join(top_items) + "."
        else:
            answer = "No matching rows were found for that breakdown."
    elif result.get("mode") == "timeseries":
        labels = result.get("labels", [])
        values = [float(v) for v in result.get("values", []) if v is not None]
        if labels and values:
            mx_i = values.index(max(values))
            mn_i = values.index(min(values))
            delta_str = ""
            if len(values) >= 2 and values[0] != 0:
                chg = ((values[-1] - values[0]) / abs(values[0])) * 100.0
                delta_str = f" Overall change from {labels[0]} to {labels[-1]} is **{chg:+.1f}%**."
            answer = (
                f"Across **{len(labels)}** {spec.time_grain or 'time'} buckets, **{spec.metric or 'records'}** "
                f"peaked in **{labels[mx_i]}** ({values[mx_i]:,.2f}) and reached its lowest point in **{labels[mn_i]}** ({values[mn_i]:,.2f})."
                + delta_str
            )
        else:
            answer = "Not enough time-series data points were found."
    else:
        answer = f"Executed a {result.get('mode')} query and returned the calculated dataset results below."

    # Optional Groq prose synthesis strictly grounded in `result`
    if groq_client.is_available:
        try:
            synth_sys = (
                "You are DataVision AI's business analyst. Answer the user's question concisely in 2-3 sentences "
                "using ONLY the numbers present in `calculated_result`. NEVER invent numbers or speculate without stating uncertainty. "
                'Return strict JSON: {"answer": "..."}'
            )
            synth, used_model = groq_client.complete_json(
                synth_sys,
                json.dumps({"question": question, "calculated_result": result}, default=str),
            )
            if synth.get("answer"):
                answer = str(synth["answer"])[:1200]
                provider = "groq"
                model_name = used_model
        except Exception:
            pass

    return {
        "question": question,
        "answer": answer,
        "provider": provider,
        "model_name": model_name,
        "trace": {
            "reasoning": plan_reason,
            "query_spec": spec.model_dump(),
            "calculation_engine": "DuckDB (read-only parameterized query over Apache Parquet)",
        },
        "data": result,
    }
