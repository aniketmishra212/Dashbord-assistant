"""Deterministic Polars data profiling engine (no AI hallucination)."""

from __future__ import annotations

import math
import re
from typing import Any

import polars as pl

from app.core.security import is_highly_sensitive_column_name, is_sensitive_column_name

CURRENCY_NAME = re.compile(r"(revenue|sales|amount|price|cost|profit|margin|expense|budget|spend|salary|wage|income|mrr|arr|ltv|cac|fee|tax|total|gross|net|balance|payment)", re.IGNORECASE)
PERCENT_NAME = re.compile(r"(rate|pct|percent|ratio|margin_pct|churn|retention|conversion|growth|discount_pct|yield|utilization|score_pct)", re.IGNORECASE)
ID_NAME = re.compile(r"(^id$|_id$|uuid|guid|order_no|invoice_no|sku|code$|number$)", re.IGNORECASE)
GEO_COUNTRY = re.compile(r"^(country|country_name|nation|country_code)$", re.IGNORECASE)
GEO_STATE = re.compile(r"^(state|province|region_state)$", re.IGNORECASE)
GEO_CITY = re.compile(r"^(city|town|municipality)$", re.IGNORECASE)
GEO_LAT = re.compile(r"^(lat|latitude)$", re.IGNORECASE)
GEO_LON = re.compile(r"^(lon|lng|long|longitude)$", re.IGNORECASE)
EMAIL_NAME = re.compile(r"e-?mail", re.IGNORECASE)


def _safe_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        f = float(val)
        if math.isnan(f) or math.isinf(f):
            return None
        return round(f, 4)
    except (TypeError, ValueError):
        return None


def _safe_identifier(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_]", "_", name.strip().lower()).strip("_") or "col"


def _infer_semantic_type(name: str, series: pl.Series, row_count: int, distinct_count: int, sample_values: list[Any]) -> str:
    dtype = series.dtype
    if dtype == pl.Boolean:
        return "boolean"
    if dtype == pl.Date:
        return "date"
    if dtype in (pl.Datetime, pl.Duration, pl.Time):
        return "datetime"
    if GEO_LAT.match(name) and dtype.is_numeric():
        return "geo_lat"
    if GEO_LON.match(name) and dtype.is_numeric():
        return "geo_lon"

    if dtype.is_numeric():
        if ID_NAME.search(name) and distinct_count >= max(int(row_count * 0.8), 1) and not CURRENCY_NAME.search(name):
            return "identifier"
        if PERCENT_NAME.search(name):
            return "percentage"
        if CURRENCY_NAME.search(name):
            return "currency"
        return "numeric"

    # String / Categorical
    if EMAIL_NAME.search(name):
        return "email"
    if GEO_COUNTRY.match(name):
        return "geo_country"
    if GEO_STATE.match(name):
        return "geo_state"
    if GEO_CITY.match(name):
        return "geo_city"
    if ID_NAME.search(name) and distinct_count >= max(int(row_count * 0.7), 1):
        return "identifier"
    if distinct_count <= 2 and sample_values:
        lowers = {str(v).strip().lower() for v in sample_values if v is not None}
        if lowers.issubset({"yes", "no", "true", "false", "0", "1", "y", "n", "active", "inactive"}):
            return "boolean"
    if distinct_count <= min(50, max(int(row_count * 0.35), 20)):
        return "categorical"
    return "text"


def profile_dataframe(df: pl.DataFrame) -> dict[str, Any]:
    """Compute comprehensive deterministic profile, correlations, anomalies, and quality score."""
    row_count = df.height
    col_count = df.width
    total_cells = max(row_count * col_count, 1)

    duplicate_count = int(row_count - df.n_unique())
    duplicate_ratio = round(duplicate_count / max(row_count, 1), 4)

    columns_profile: list[dict[str, Any]] = []
    missing_cells_total = 0
    outliers_summary: dict[str, Any] = {}
    quality_issues: list[dict[str, Any]] = []
    cleaning_suggestions: list[dict[str, Any]] = []
    date_columns_meta: dict[str, Any] = {}
    numeric_cols: list[str] = []
    id_candidates: list[str] = []
    fk_candidates: list[str] = []

    for idx, col in enumerate(df.columns):
        s = df[col]
        null_count = int(s.null_count())
        missing_cells_total += null_count
        null_ratio = round(null_count / max(row_count, 1), 4)
        distinct_count = int(s.n_unique()) - (1 if null_count > 0 else 0)
        distinct_count = max(distinct_count, 0)

        non_null = s.drop_nulls()
        raw_samples = non_null.head(8).to_list() if len(non_null) > 0 else []
        is_sensitive = is_sensitive_column_name(col, raw_samples)
        is_highly_sensitive = is_highly_sensitive_column_name(col)
        if is_highly_sensitive:
            sample_values = ["[REDACTED]"] * min(len(raw_samples), 3)
        else:
            sample_values = [str(v)[:80] for v in raw_samples[:6]]

        sem_type = _infer_semantic_type(col, s, row_count, distinct_count, raw_samples)
        min_val = max_val = None
        mean_val = median_val = std_val = None

        if len(non_null) > 0:
            if s.dtype.is_numeric():
                min_val = str(_safe_float(non_null.min()))
                max_val = str(_safe_float(non_null.max()))
                mean_val = _safe_float(non_null.mean())
                median_val = _safe_float(non_null.median())
                std_val = _safe_float(non_null.std()) if len(non_null) > 1 else 0.0
                if sem_type != "identifier" and distinct_count > 2:
                    numeric_cols.append(col)
                    # IQR outlier detection
                    q1 = _safe_float(non_null.quantile(0.25))
                    q3 = _safe_float(non_null.quantile(0.75))
                    if q1 is not None and q3 is not None and q3 > q1:
                        iqr = q3 - q1
                        low_bound = q1 - 1.5 * iqr
                        high_bound = q3 + 1.5 * iqr
                        outlier_cnt = int(((non_null < low_bound) | (non_null > high_bound)).sum())
                        if outlier_cnt > 0:
                            outliers_summary[col] = {
                                "count": outlier_cnt,
                                "ratio": round(outlier_cnt / max(len(non_null), 1), 4),
                                "low_bound": round(low_bound, 4),
                                "high_bound": round(high_bound, 4),
                            }
                            if outlier_cnt / max(len(non_null), 1) >= 0.03:
                                quality_issues.append({
                                    "severity": "warning",
                                    "column": col,
                                    "type": "outliers",
                                    "message": f"{outlier_cnt} statistical outlier(s) detected outside [{low_bound:.2f}, {high_bound:.2f}].",
                                })
            elif s.dtype in (pl.Date, pl.Datetime):
                mn = non_null.min()
                mx = non_null.max()
                min_val = str(mn)
                max_val = str(mx)
                try:
                    span_days = (mx - mn).days if hasattr(mx - mn, "days") else 0
                except Exception:
                    span_days = 0
                grain = "month" if span_days > 90 else ("week" if span_days > 21 else "day")
                if span_days > 1095:
                    grain = "quarter"
                date_columns_meta[col] = {"min": min_val, "max": max_val, "span_days": span_days, "recommended_grain": grain}
            else:
                min_val = str(raw_samples[0])[:60] if raw_samples else None
                max_val = str(raw_samples[-1])[:60] if raw_samples else None

        is_pk = (
            row_count >= 2
            and null_count == 0
            and distinct_count == row_count
            and (ID_NAME.search(col) is not None or idx == 0)
            and sem_type in ("identifier", "numeric", "text", "categorical")
        )
        is_fk = (not is_pk) and bool(re.search(r"_id$", col, re.IGNORECASE)) and distinct_count < row_count and distinct_count >= 1
        if is_pk:
            id_candidates.append(col)
        if is_fk:
            fk_candidates.append(col)

        if null_ratio >= 0.05:
            sev = "critical" if null_ratio >= 0.4 else "warning"
            quality_issues.append({
                "severity": sev,
                "column": col,
                "type": "missing_values",
                "message": f"Column '{col}' has {null_count:,} missing values ({null_ratio * 100:.1f}%).",
            })
            if s.dtype.is_numeric():
                cleaning_suggestions.append({
                    "column": col,
                    "action": "impute_median",
                    "description": f"Impute {null_count:,} missing values in '{col}' with median ({median_val}).",
                })
            else:
                cleaning_suggestions.append({
                    "column": col,
                    "action": "fill_unknown",
                    "description": f"Fill {null_count:,} missing values in '{col}' with 'Unknown'.",
                })

        if distinct_count <= 1 and row_count > 1:
            quality_issues.append({
                "severity": "info",
                "column": col,
                "type": "constant_column",
                "message": f"Column '{col}' contains only {distinct_count} unique value(s); low analytical value.",
            })
            cleaning_suggestions.append({
                "column": col,
                "action": "drop_constant",
                "description": f"Consider removing constant column '{col}' to simplify dashboards.",
            })

        if is_sensitive:
            quality_issues.append({
                "severity": "info",
                "column": col,
                "type": "sensitive_data",
                "message": f"Column '{col}' appears to contain sensitive/PII data and is masked in public shares by default.",
            })

        columns_profile.append({
            "column_name": col,
            "safe_identifier": _safe_identifier(col),
            "ordinal_position": idx,
            "physical_dtype": str(s.dtype),
            "semantic_type": sem_type,
            "is_primary_key_candidate": is_pk,
            "is_foreign_key_candidate": is_fk,
            "is_sensitive": is_sensitive,
            "null_count": null_count,
            "null_ratio": null_ratio,
            "distinct_count": distinct_count,
            "min_value": min_val,
            "max_value": max_val,
            "mean_value": mean_val,
            "median_value": median_val,
            "std_value": std_val,
            "sample_values": sample_values,
        })

    if duplicate_count > 0:
        quality_issues.append({
            "severity": "warning" if duplicate_ratio >= 0.02 else "info",
            "column": None,
            "type": "duplicate_rows",
            "message": f"Detected {duplicate_count:,} duplicate row(s) ({duplicate_ratio * 100:.1f}% of dataset).",
        })
        cleaning_suggestions.append({
            "column": None,
            "action": "deduplicate",
            "description": f"Remove {duplicate_count:,} exact duplicate row(s) before aggregation.",
        })

    # Compute pairwise Pearson correlations for top numeric columns (up to 12)
    correlations: list[dict[str, Any]] = []
    corr_cols = numeric_cols[:12]
    if len(corr_cols) >= 2 and row_count >= 5:
        for i in range(len(corr_cols)):
            for j in range(i + 1, len(corr_cols)):
                c1, c2 = corr_cols[i], corr_cols[j]
                try:
                    val = df.select(pl.corr(pl.col(c1), pl.col(c2))).item()
                    r = _safe_float(val)
                    if r is not None:
                        correlations.append({"col_x": c1, "col_y": c2, "r": r})
                except Exception:
                    continue
        correlations.sort(key=lambda x: abs(x["r"]), reverse=True)
        correlations = correlations[:25]

    # Identify relationships
    relationships: list[dict[str, Any]] = []
    for pk in id_candidates[:3]:
        relationships.append({"type": "primary_key", "column": pk, "detail": f"'{pk}' uniquely identifies all {row_count:,} rows."})
    for fk in fk_candidates[:5]:
        relationships.append({"type": "foreign_key_candidate", "column": fk, "detail": f"'{fk}' looks like a reference key for grouping or joining."})
    for corr in correlations[:5]:
        if abs(corr["r"]) >= 0.5:
            direction = "positive" if corr["r"] > 0 else "negative"
            relationships.append({
                "type": "correlation",
                "columns": [corr["col_x"], corr["col_y"]],
                "strength": corr["r"],
                "detail": f"Strong {direction} linear correlation (r = {corr['r']:.2f}) between '{corr['col_x']}' and '{corr['col_y']}'.",
            })

    missing_ratio = round(missing_cells_total / total_cells, 4)
    # Deterministic quality score (0–100)
    score = 100.0
    score -= min(missing_ratio * 100.0 * 0.7, 40.0)
    score -= min(duplicate_ratio * 100.0 * 0.5, 25.0)
    high_outlier_cols = sum(1 for v in outliers_summary.values() if v["ratio"] >= 0.05)
    score -= min(high_outlier_cols * 4.0, 15.0)
    constant_cols = sum(1 for c in columns_profile if c["distinct_count"] <= 1 and row_count > 1)
    score -= min(constant_cols * 3.0, 10.0)
    quality_score = round(max(0.0, min(100.0, score)), 1)

    return {
        "row_count": row_count,
        "column_count": col_count,
        "duplicate_row_count": duplicate_count,
        "duplicate_ratio": duplicate_ratio,
        "missing_cell_count": missing_cells_total,
        "missing_ratio": missing_ratio,
        "quality_score": quality_score,
        "columns": columns_profile,
        "correlations": correlations,
        "outliers_summary": outliers_summary,
        "relationships": relationships,
        "quality_issues": quality_issues,
        "cleaning_suggestions": cleaning_suggestions,
        "date_columns_meta": date_columns_meta,
        "summary_stats": {
            "numeric_columns": len(numeric_cols),
            "categorical_columns": sum(1 for c in columns_profile if c["semantic_type"] == "categorical"),
            "date_columns": len(date_columns_meta),
            "text_columns": sum(1 for c in columns_profile if c["semantic_type"] == "text"),
            "geo_columns": sum(1 for c in columns_profile if c["semantic_type"].startswith("geo_")),
            "sensitive_columns": sum(1 for c in columns_profile if c["is_sensitive"]),
        },
        "is_sensitive_flagged": any(c["is_sensitive"] for c in columns_profile),
    }
