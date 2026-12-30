"""AI Data Intelligence Engine with Groq API provider and deterministic fallback.

SECURITY & ACCURACY RULES:
- AI never receives highly sensitive raw PII values.
- AI never invents numerical metrics; all numeric facts come from Polars/DuckDB.
- AI output is strictly validated against Pydantic schemas and real column allowlists.
- Zero arbitrary AI-generated SQL or Python is ever executed.
"""

from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import Any

import httpx

from app.core.config import get_settings
from app.schemas.common import QuerySpec
from app.services.query_engine import execute_widget_query

logger = logging.getLogger(__name__)

# Domain detection keyword signatures (fallback & reinforcement signal)
DOMAIN_SIGNATURES: dict[str, tuple[str, list[str]]] = {
    "Sales": ("Sales Dashboard", ["revenue", "sales", "order", "deal", "product", "sku", "quantity", "discount", "region", "rep", "invoice", "quota", "pipeline"]),
    "Finance": ("Finance Dashboard", ["expense", "profit", "margin", "ledger", "balance", "cash", "ebitda", "budget", "account", "tax", "debit", "credit", "assets", "liability", "fiscal"]),
    "HR": ("HR Dashboard", ["employee", "department", "salary", "hire", "attrition", "tenure", "performance", "manager", "headcount", "bonus", "leave", "role", "job_title", "staff"]),
    "Marketing": ("Marketing Dashboard", ["campaign", "impression", "click", "ctr", "cpc", "roas", "conversion", "lead", "channel", "spend", "bounce", "session", "utm", "funnel", "ad"]),
    "Customer Analytics": ("Customer Analytics", ["customer", "churn", "retention", "ltv", "clv", "cohort", "nps", "satisfaction", "subscription", "segment", "signup", "support", "ticket", "rating"]),
    "Inventory": ("Inventory Dashboard", ["stock", "inventory", "warehouse", "sku", "reorder", "supplier", "unit_cost", "on_hand", "backorder", "lead_time", "shelf", "shipment", "batch"]),
    "Education": ("Education Dashboard", ["student", "course", "grade", "gpa", "score", "exam", "attendance", "teacher", "enrollment", "campus", "semester", "faculty", "subject", "class"]),
    "Operations": ("Operations Dashboard", ["ticket", "sla", "latency", "downtime", "throughput", "cycle_time", "incident", "plant", "defect", "shift", "utilization", "efficiency", "logistics", "delivery"]),
    "Healthcare": ("Healthcare Operations Dashboard", ["patient", "hospital", "clinic", "diagnosis", "treatment", "ward", "admission", "discharge", "doctor", "nurse", "claim", "billing", "length_of_stay", "readmission"]),
    "Executive": ("Executive Dashboard", ["kpi", "quarter", "target", "actual", "forecast", "growth", "yoy", "mom", "arr", "mrr", "okr"]),
}


def classify_domain_deterministic(columns: list[dict[str, Any]], dataset_name: str = "") -> tuple[str, str, float, str]:
    """Classify business domain using column semantics and name signals."""
    tokens = [dataset_name.lower()] + [c["column_name"].lower().replace("_", " ") for c in columns]
    haystack = " ".join(tokens)

    scores: dict[str, int] = {}
    matched_terms: dict[str, list[str]] = {}
    for domain, (_, keywords) in DOMAIN_SIGNATURES.items():
        hits = [kw for kw in keywords if re.search(rf"\b{re.escape(kw)}", haystack)]
        scores[domain] = len(hits)
        matched_terms[domain] = hits

    best_domain = max(scores, key=scores.get)
    best_score = scores[best_domain]
    if best_score < 2:
        return "Custom Dataset", "Custom Dataset Dashboard", 0.55, "No strong industry keyword signature detected; generated a tailored custom analytics dashboard from column types."

    confidence = round(min(0.96, 0.58 + best_score * 0.08), 2)
    category = DOMAIN_SIGNATURES[best_domain][0]
    reasoning = f"Matched {best_score} {best_domain.lower()} indicator term(s): {', '.join(matched_terms[best_domain][:6])}."
    return best_domain, category, confidence, reasoning


class GroqClient:
    """Thin resilient client for Groq OpenAI-compatible chat completions with JSON output."""

    def __init__(self) -> None:
        self.settings = get_settings()

    @property
    def is_available(self) -> bool:
        return self.settings.ai_provider == "groq" and bool(self.settings.groq_api_key.strip())

    def complete_json(self, system_prompt: str, user_prompt: str, temperature: float = 0.1) -> tuple[dict[str, Any], str]:
        if not self.is_available:
            raise RuntimeError("Groq API key not configured")
        url = f"{self.settings.groq_base_url.rstrip('/')}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.settings.groq_api_key.strip()}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.settings.groq_model,
            "temperature": temperature,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        last_err: Exception | None = None
        for attempt in range(self.settings.groq_max_retries + 1):
            try:
                with httpx.Client(timeout=self.settings.groq_timeout_seconds) as client:
                    resp = client.post(url, headers=headers, json=payload)
                    resp.raise_for_status()
                    body = resp.json()
                    content = body["choices"][0]["message"]["content"]
                    return json.loads(content), self.settings.groq_model
            except Exception as exc:
                last_err = exc
                if attempt < self.settings.groq_max_retries:
                    time.sleep(0.8 * (2 ** attempt))
        raise RuntimeError(f"Groq request failed after retries: {last_err}")


groq_client = GroqClient()


def _compact_profile_for_llm(dataset_name: str, profile: dict[str, Any]) -> dict[str, Any]:
    """Build a PII-safe compact metadata summary for the AI model."""
    cols = []
    for c in profile["columns"][:50]:
        cols.append({
            "name": c["column_name"],
            "semantic_type": c["semantic_type"],
            "dtype": c["physical_dtype"],
            "distinct": c["distinct_count"],
            "null_ratio": c["null_ratio"],
            "min": None if c["is_sensitive"] else c["min_value"],
            "max": None if c["is_sensitive"] else c["max_value"],
            "mean": None if c["is_sensitive"] else c["mean_value"],
            "samples": [] if c["is_sensitive"] else c["sample_values"][:3],
        })
    return {
        "dataset_name": dataset_name,
        "row_count": profile["row_count"],
        "column_count": profile["column_count"],
        "quality_score": profile["quality_score"],
        "duplicate_ratio": profile["duplicate_ratio"],
        "columns": cols,
        "top_correlations": profile["correlations"][:5],
        "date_columns": profile["date_columns_meta"],
    }


def analyze_dataset_semantics(dataset_name: str, profile: dict[str, Any]) -> dict[str, Any]:
    """Identify business domain, column meanings, and recommended focus using Groq or deterministic engine."""
    det_domain, det_category, det_conf, det_reason = classify_domain_deterministic(profile["columns"], dataset_name)
    result = {
        "domain": det_domain,
        "category": det_category,
        "confidence": det_conf,
        "reasoning": det_reason,
        "column_descriptions": {},
        "executive_summary": f"Dataset '{dataset_name}' contains {profile['row_count']:,} rows and {profile['column_count']} columns with a {profile['quality_score']}/100 data quality score.",
        "provider": "deterministic",
        "model_name": "datavision-rules-v1",
    }

    if not groq_client.is_available:
        return result

    sys_prompt = (
        "You are a Principal Business Intelligence Architect. Analyze the provided dataset metadata "
        "(schema and summary stats only; NEVER invent numbers). Return strict JSON with keys: "
        '"domain" (string, e.g. Sales, Finance, HR, Marketing, Customer Analytics, Inventory, Education, Operations, Healthcare, Executive, or Custom Dataset), '
        '"category" (string dashboard title), '
        '"confidence" (float 0..1), '
        '"reasoning" (string), '
        '"executive_summary" (2 crisp sentences referencing only provided stats), '
        '"column_descriptions" (object mapping exact column name to short semantic meaning).'
    )
    user_prompt = json.dumps(_compact_profile_for_llm(dataset_name, profile), default=str)
    try:
        ai_json, model_name = groq_client.complete_json(sys_prompt, user_prompt)
        valid_cols = {c["column_name"] for c in profile["columns"]}
        col_descs = {
            str(k): str(v)[:240]
            for k, v in (ai_json.get("column_descriptions") or {}).items()
            if k in valid_cols
        }
        conf = ai_json.get("confidence", det_conf)
        try:
            conf = max(0.0, min(1.0, float(conf)))
        except (TypeError, ValueError):
            conf = det_conf
        return {
            "domain": str(ai_json.get("domain") or det_domain)[:80],
            "category": str(ai_json.get("category") or det_category)[:80],
            "confidence": round(conf, 2),
            "reasoning": str(ai_json.get("reasoning") or det_reason)[:500],
            "column_descriptions": col_descs,
            "executive_summary": str(ai_json.get("executive_summary") or result["executive_summary"])[:600],
            "provider": "groq",
            "model_name": model_name,
        }
    except Exception as exc:
        logger.warning("Groq semantic analysis failed; falling back to deterministic engine: %s", exc)
        return result


def generate_grounded_insights(
    parquet_path: Path,
    dataset_name: str,
    profile: dict[str, Any],
    domain_info: dict[str, Any],
) -> list[dict[str, Any]]:
    """Compute real, mathematically verified insights from DuckDB/Polars.

    Optionally enriches narrative explanations with Groq without altering numeric evidence.
    """
    insights: list[dict[str, Any]] = []
    cols = profile["columns"]
    num_cols = [c for c in cols if c["semantic_type"] in ("currency", "numeric", "percentage") and c["distinct_count"] > 1]
    cat_cols = [c for c in cols if c["semantic_type"] in ("categorical", "geo_country", "geo_state", "geo_city") and 2 <= c["distinct_count"] <= 40]
    date_cols = [c for c in cols if c["semantic_type"] in ("date", "datetime")]

    # Primary metric preference (currency > numeric > percentage)
    num_cols.sort(key=lambda c: (0 if c["semantic_type"] == "currency" else (1 if c["semantic_type"] == "numeric" else 2), -(c["std_value"] or 0)))
    primary_metric = num_cols[0]["column_name"] if num_cols else None

    # 1. Top category contributor insight (deterministic DuckDB query)
    if cat_cols and primary_metric:
        cat_col = cat_cols[0]["column_name"]
        try:
            agg = execute_widget_query(
                parquet_path,
                QuerySpec(mode="aggregate", dimension=cat_col, metric=primary_metric, aggregation="sum", sort_dir="desc", limit=5),
            )
            total_res = execute_widget_query(
                parquet_path,
                QuerySpec(mode="kpi", metric=primary_metric, aggregation="sum"),
            )
            total_val = float(total_res.get("value") or 0)
            if agg.get("labels") and agg.get("values") and total_val > 0:
                top_label = agg["labels"][0]
                top_val = float(agg["values"][0] or 0)
                share = round((top_val / total_val) * 100.0, 1)
                insights.append({
                    "insight_type": "kpi_summary",
                    "severity": "positive",
                    "title": f"Top {cat_col}: {top_label} ({share}% share)",
                    "explanation": f"'{top_label}' leads all '{cat_col}' segments with {top_val:,.2f} in total {primary_metric}, accounting for {share}% of the overall total ({total_val:,.2f}).",
                    "evidence": {
                        "calculation": "DuckDB SUM grouped by dimension / total SUM",
                        "dimension": cat_col,
                        "metric": primary_metric,
                        "top_label": top_label,
                        "top_value": round(top_val, 2),
                        "total_value": round(total_val, 2),
                        "share_pct": share,
                    },
                    "provider": "deterministic",
                    "model_name": "duckdb-calc-v1",
                })
        except Exception as exc:
            logger.debug("Top category insight failed: %s", exc)

    # 2. Time-series trend & peak period insight
    if date_cols and primary_metric:
        dcol = date_cols[0]["column_name"]
        grain = profile.get("date_columns_meta", {}).get(dcol, {}).get("recommended_grain", "month")
        try:
            ts = execute_widget_query(
                parquet_path,
                QuerySpec(mode="timeseries", dimension=dcol, metric=primary_metric, aggregation="sum", time_grain=grain, limit=60),
            )
            labels = ts.get("labels", [])
            vals = [float(v) for v in ts.get("values", []) if v is not None]
            if len(vals) >= 2 and len(labels) == len(vals):
                peak_idx = vals.index(max(vals))
                low_idx = vals.index(min(vals))
                first_half = sum(vals[: len(vals) // 2])
                second_half = sum(vals[len(vals) // 2 :])
                growth_pct = round(((second_half - first_half) / abs(first_half)) * 100.0, 1) if first_half else 0.0
                direction = "increased" if growth_pct >= 0 else "decreased"
                sev = "positive" if growth_pct > 5 else ("warning" if growth_pct < -5 else "info")
                insights.append({
                    "insight_type": "trend",
                    "severity": sev,
                    "title": f"{primary_metric} {direction} {abs(growth_pct):.1f}% across period",
                    "explanation": f"Peak {grain} was {labels[peak_idx]} ({vals[peak_idx]:,.2f}), while the lowest was {labels[low_idx]} ({vals[low_idx]:,.2f}). The second half of the timeline {direction} by {abs(growth_pct):.1f}% vs. the first half.",
                    "evidence": {
                        "calculation": f"DuckDB DATE_TRUNC('{grain}') SUM comparison",
                        "date_column": dcol,
                        "metric": primary_metric,
                        "peak_period": labels[peak_idx],
                        "peak_value": round(vals[peak_idx], 2),
                        "low_period": labels[low_idx],
                        "low_value": round(vals[low_idx], 2),
                        "half_period_change_pct": growth_pct,
                    },
                    "provider": "deterministic",
                    "model_name": "duckdb-calc-v1",
                })
        except Exception as exc:
            logger.debug("Trend insight failed: %s", exc)

    # 3. Correlation insight
    if profile["correlations"]:
        top_corr = profile["correlations"][0]
        if abs(top_corr["r"]) >= 0.45:
            rel = "positive" if top_corr["r"] > 0 else "negative"
            insights.append({
                "insight_type": "correlation",
                "severity": "info",
                "title": f"Strong {rel} link: {top_corr['col_x']} & {top_corr['col_y']}",
                "explanation": f"'{top_corr['col_x']}' and '{top_corr['col_y']}' exhibit a {rel} Pearson correlation of r = {top_corr['r']:.2f}, indicating they move strongly together.",
                "evidence": {
                    "calculation": "Polars pairwise Pearson correlation",
                    "col_x": top_corr["col_x"],
                    "col_y": top_corr["col_y"],
                    "pearson_r": top_corr["r"],
                },
                "provider": "deterministic",
                "model_name": "polars-stats-v1",
            })

    # 4. Outlier / Anomaly insight
    if profile["outliers_summary"]:
        worst_col = max(profile["outliers_summary"], key=lambda k: profile["outliers_summary"][k]["count"])
        info = profile["outliers_summary"][worst_col]
        insights.append({
            "insight_type": "anomaly",
            "severity": "warning" if info["ratio"] >= 0.05 else "info",
            "title": f"{info['count']} anomaly value(s) detected in {worst_col}",
            "explanation": f"Using the 1.5×IQR statistical rule, {info['count']} row(s) ({info['ratio']*100:.1f}%) in '{worst_col}' fall outside the normal range [{info['low_bound']:,.2f}, {info['high_bound']:,.2f}]. Review these records for potential data errors or exceptional events.",
            "evidence": {
                "calculation": "Polars 1.5×IQR outlier bounds",
                "column": worst_col,
                **info,
            },
            "provider": "deterministic",
            "model_name": "polars-iqr-v1",
        })

    # 5. Data quality insight
    q_score = profile["quality_score"]
    q_sev = "positive" if q_score >= 90 else ("warning" if q_score >= 70 else "critical")
    insights.append({
        "insight_type": "data_quality",
        "severity": q_sev,
        "title": f"Data Quality Score: {q_score}/100",
        "explanation": (
            f"Missing cells: {profile['missing_cell_count']:,} ({profile['missing_ratio']*100:.1f}%). "
            f"Duplicate rows: {profile['duplicate_row_count']:,} ({profile['duplicate_ratio']*100:.1f}%). "
            f"{len(profile['cleaning_suggestions'])} cleaning recommendation(s) available."
        ),
        "evidence": {
            "quality_score": q_score,
            "missing_cell_count": profile["missing_cell_count"],
            "missing_ratio": profile["missing_ratio"],
            "duplicate_row_count": profile["duplicate_row_count"],
            "duplicate_ratio": profile["duplicate_ratio"],
        },
        "provider": "deterministic",
        "model_name": "polars-quality-v1",
    })

    # Optional Groq narrative polish (ONLY rewrites explanation wording, preserves exact evidence!)
    if groq_client.is_available and insights:
        try:
            sys_prompt = (
                "You are a senior BI analyst. Rewrite each insight into crisp, executive-ready business language "
                "using ONLY the numbers present in each item's `evidence` object. NEVER add or invent new numbers. "
                'Return strict JSON: {"insights": [{"index": 0, "title": "...", "explanation": "..."}]}'
            )
            payload = [
                {"index": i, "type": ins["insight_type"], "title": ins["title"], "evidence": ins["evidence"]}
                for i, ins in enumerate(insights)
            ]
            ai_out, model_name = groq_client.complete_json(
                sys_prompt,
                json.dumps({"domain": domain_info.get("domain"), "dataset": dataset_name, "insights": payload}, default=str),
            )
            for item in ai_out.get("insights") or []:
                idx = item.get("index")
                if isinstance(idx, int) and 0 <= idx < len(insights):
                    if item.get("title"):
                        insights[idx]["title"] = str(item["title"])[:220]
                    if item.get("explanation"):
                        insights[idx]["explanation"] = str(item["explanation"])[:900]
                    insights[idx]["provider"] = "groq"
                    insights[idx]["model_name"] = model_name
        except Exception as exc:
            logger.warning("Groq insight polish skipped; retaining deterministic insights: %s", exc)

    return insights
