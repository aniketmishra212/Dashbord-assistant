"""Safe, parameterized, resource-capped DuckDB query engine over Apache Parquet.

SECURITY GUARANTEE: Never accepts or executes arbitrary SQL from users or AI.
All queries are compiled from strict Pydantic QuerySpec models with identifier
allowlist validation and bound parameter placeholders.
"""

from __future__ import annotations

import math
import threading
from datetime import date, datetime
from pathlib import Path
from typing import Any

import duckdb

from app.core.config import get_settings
from app.schemas.common import FilterCondition, QuerySpec

_AGG_SQL_MAP: dict[str, str] = {
    "sum": "SUM",
    "avg": "AVG",
    "mean": "AVG",
    "min": "MIN",
    "max": "MAX",
    "count": "COUNT",
    "count_distinct": "COUNT(DISTINCT {col})",
    "median": "MEDIAN",
    "std": "STDDEV_SAMP",
}

_GRAIN_MAP = {
    "day": "day",
    "week": "week",
    "month": "month",
    "quarter": "quarter",
    "year": "year",
}


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _json_safe(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        return round(value, 4)
    if isinstance(value, (int, str, bool)):
        return value
    return str(value)


def _open_connection(parquet_path: Path) -> duckdb.DuckDBPyConnection:
    settings = get_settings()
    con = duckdb.connect(database=":memory:")
    con.execute(f"SET memory_limit = '{settings.duckdb_memory_limit}'")
    con.execute(f"SET threads = {int(settings.duckdb_threads)}")
    escaped = str(parquet_path.resolve()).replace("'", "''")
    con.execute(f"SET allowed_paths = ['{escaped}']")
    con.execute("SET enable_external_access = false")
    con.execute(f"CREATE VIEW dataset AS SELECT * FROM read_parquet('{escaped}')")
    return con


def _get_schema_map(con: duckdb.DuckDBPyConnection) -> dict[str, str]:
    rows = con.execute("DESCRIBE dataset").fetchall()
    return {str(r[0]): str(r[1]) for r in rows}


def _is_numeric_duck(dtype: str) -> bool:
    u = dtype.upper()
    return any(tok in u for tok in ("INT", "DOUBLE", "FLOAT", "DECIMAL", "NUMERIC", "HUGEINT", "REAL"))


def _is_date_duck(dtype: str) -> bool:
    u = dtype.upper()
    return "DATE" in u or "TIMESTAMP" in u


def _build_where(
    filters: list[FilterCondition],
    schema: dict[str, str],
    date_column: str | None = None,
    date_start: str | None = None,
    date_end: str | None = None,
    drill_column: str | None = None,
    drill_value: Any = None,
    blocked_columns: set[str] | None = None,
) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    blocked = blocked_columns or set()

    for f in filters:
        if f.column not in schema or f.column in blocked:
            continue
        col = _quote_ident(f.column)
        op = f.op
        if op == "is_null":
            clauses.append(f"{col} IS NULL")
        elif op == "not_null":
            clauses.append(f"{col} IS NOT NULL")
        elif op == "eq" and f.value is not None:
            clauses.append(f"CAST({col} AS VARCHAR) = ?")
            params.append(str(f.value))
        elif op == "neq" and f.value is not None:
            clauses.append(f"CAST({col} AS VARCHAR) != ?")
            params.append(str(f.value))
        elif op in ("gt", "gte", "lt", "lte") and f.value is not None:
            sql_op = {"gt": ">", "gte": ">=", "lt": "<", "lte": "<="}[op]
            clauses.append(f"{col} {sql_op} ?")
            params.append(f.value)
        elif op == "contains" and f.value is not None:
            clauses.append(f"LOWER(CAST({col} AS VARCHAR)) LIKE ?")
            params.append(f"%{str(f.value).lower()}%")
        elif op in ("in", "not_in") and isinstance(f.value, list) and f.value:
            vals = [str(v) for v in f.value[:100]]
            placeholders = ", ".join(["?"] * len(vals))
            keyword = "IN" if op == "in" else "NOT IN"
            clauses.append(f"CAST({col} AS VARCHAR) {keyword} ({placeholders})")
            params.extend(vals)
        elif op == "between" and isinstance(f.value, (list, tuple)) and len(f.value) == 2:
            if f.value[0] is not None and f.value[1] is not None:
                clauses.append(f"{col} BETWEEN ? AND ?")
                params.extend([f.value[0], f.value[1]])

    if date_column and date_column in schema and date_column not in blocked:
        col = _quote_ident(date_column)
        if date_start:
            clauses.append(f"CAST({col} AS DATE) >= CAST(? AS DATE)")
            params.append(date_start)
        if date_end:
            clauses.append(f"CAST({col} AS DATE) <= CAST(? AS DATE)")
            params.append(date_end)

    if drill_column and drill_column in schema and drill_column not in blocked and drill_value is not None:
        clauses.append(f"CAST({_quote_ident(drill_column)} AS VARCHAR) = ?")
        params.append(str(drill_value))

    if not clauses:
        return "", []
    return "WHERE " + " AND ".join(clauses), params


def _agg_expr(metric: str | None, aggregation: str, schema: dict[str, str]) -> str:
    if not metric or metric == "*" or aggregation == "count" and (not metric or metric == "*"):
        return "COUNT(*)"
    if metric not in schema:
        return "COUNT(*)"
    col_sql = _quote_ident(metric)
    if aggregation == "count_distinct":
        return f"COUNT(DISTINCT {col_sql})"
    if aggregation == "count":
        return f"COUNT({col_sql})"
    if not _is_numeric_duck(schema[metric]):
        return f"COUNT({col_sql})"
    fn = _AGG_SQL_MAP.get(aggregation, "SUM")
    if fn.startswith("COUNT(DISTINCT"):
        return f"COUNT(DISTINCT {col_sql})"
    return f"{fn}({col_sql})"


class QueryInputError(ValueError):
    """Raised when a user-supplied filter or column spec cannot be evaluated safely."""


def execute_widget_query(
    parquet_path: Path,
    spec: QuerySpec,
    *,
    global_filters: list[FilterCondition] | None = None,
    widget_filters: list[FilterCondition] | None = None,
    date_column: str | None = None,
    date_start: str | None = None,
    date_end: str | None = None,
    drill_column: str | None = None,
    drill_value: Any = None,
    blocked_columns: set[str] | None = None,
    strict_blocked_columns: bool = False,
    page: int = 1,
    page_size: int = 25,
) -> dict[str, Any]:
    """Execute a strictly validated analytical QuerySpec against Parquet with timeout."""
    settings = get_settings()
    blocked = blocked_columns or set()
    all_filters = list(spec.filters) + list(widget_filters or []) + list(global_filters or [])

    if strict_blocked_columns and blocked:
        for col_ref in (spec.dimension, spec.secondary_dimension, spec.metric, spec.secondary_metric):
            if col_ref and col_ref in blocked:
                raise QueryInputError(f"Access to sensitive column '{col_ref}' is blocked.")
        for col_ref in spec.columns or []:
            if col_ref in blocked:
                raise QueryInputError(f"Access to sensitive column '{col_ref}' is blocked.")
        for f in all_filters:
            if f.column in blocked:
                raise QueryInputError(f"Filtering on sensitive column '{f.column}' is blocked.")

    con = _open_connection(parquet_path)
    timer = threading.Timer(settings.query_timeout_seconds, con.interrupt)
    timer.start()
    try:
        schema = _get_schema_map(con)
        allowed_cols = [c for c in schema.keys() if c not in blocked]
        if not allowed_cols:
            return {"mode": spec.mode, "rows": [], "columns": [], "error": "No accessible columns available."}

        where_sql, params = _build_where(
            all_filters,
            schema,
            date_column=date_column,
            date_start=date_start,
            date_end=date_end,
            drill_column=drill_column,
            drill_value=drill_value,
            blocked_columns=blocked,
        )

        # Validate requested columns against blocked & schema
        metric = spec.metric if (spec.metric and spec.metric in schema and spec.metric not in blocked) else None
        dimension = spec.dimension if (spec.dimension and spec.dimension in schema and spec.dimension not in blocked) else None
        sec_dim = spec.secondary_dimension if (spec.secondary_dimension and spec.secondary_dimension in schema and spec.secondary_dimension not in blocked) else None
        sec_metric = spec.secondary_metric if (spec.secondary_metric and spec.secondary_metric in schema and spec.secondary_metric not in blocked) else None

        if spec.mode == "kpi":
            agg_sql = _agg_expr(metric, spec.aggregation, schema)
            val = con.execute(f"SELECT {agg_sql} AS value, COUNT(*) AS row_count FROM dataset {where_sql}", params).fetchone()
            current_val = _json_safe(val[0]) if val else 0
            row_cnt = int(val[1]) if val else 0
            delta_pct = None
            if spec.compare_previous and date_column and date_column in schema and _is_date_duck(schema[date_column]):
                dc = _quote_ident(date_column)
                bounds = con.execute(f"SELECT MIN(CAST({dc} AS DATE)), MAX(CAST({dc} AS DATE)) FROM dataset {where_sql}", params).fetchone()
                if bounds and bounds[0] and bounds[1]:
                    span = (bounds[1] - bounds[0]).days
                    if span >= 2:
                        mid_date = bounds[0] + (bounds[1] - bounds[0]) / 2
                        first_val = con.execute(
                            f"SELECT {agg_sql} FROM dataset {where_sql} {'AND' if where_sql else 'WHERE'} CAST({dc} AS DATE) <= CAST(? AS DATE)",
                            params + [str(mid_date)],
                        ).fetchone()[0]
                        second_val = con.execute(
                            f"SELECT {agg_sql} FROM dataset {where_sql} {'AND' if where_sql else 'WHERE'} CAST({dc} AS DATE) > CAST(? AS DATE)",
                            params + [str(mid_date)],
                        ).fetchone()[0]
                        if first_val and float(first_val) != 0 and second_val is not None:
                            delta_pct = round(((float(second_val) - float(first_val)) / abs(float(first_val))) * 100.0, 2)
            return {
                "mode": "kpi",
                "value": current_val,
                "row_count": row_cnt,
                "delta_pct": delta_pct,
                "value_format": spec.value_format,
                "aggregation": spec.aggregation,
                "metric": metric or "records",
            }

        if spec.mode == "timeseries" and dimension and _is_date_duck(schema[dimension]):
            grain = _GRAIN_MAP.get(spec.time_grain or "month", "month")
            dim_sql = _quote_ident(dimension)
            agg_sql = _agg_expr(metric, spec.aggregation, schema)
            extra_filter = f"{'AND' if where_sql else 'WHERE'} {dim_sql} IS NOT NULL"
            rows = con.execute(
                f"""
                SELECT DATE_TRUNC('{grain}', CAST({dim_sql} AS TIMESTAMP)) AS bucket,
                       {agg_sql} AS value
                FROM dataset
                {where_sql} {extra_filter}
                GROUP BY 1
                ORDER BY 1 ASC
                LIMIT ?
                """,
                params + [min(spec.limit, 240)],
            ).fetchall()
            return {
                "mode": "timeseries",
                "dimension": dimension,
                "metric": metric or "records",
                "time_grain": grain,
                "labels": [_json_safe(r[0])[:10] if isinstance(r[0], (datetime, date)) else str(r[0])[:10] for r in rows],
                "values": [_json_safe(r[1]) for r in rows],
                "value_format": spec.value_format,
            }

        if spec.mode in ("aggregate", "geo") and dimension:
            dim_sql = _quote_ident(dimension)
            agg_sql = _agg_expr(metric, spec.aggregation, schema)
            order_col = "2" if spec.sort_by == "metric" else "1"
            direction = "ASC" if spec.sort_dir == "asc" else "DESC"
            rows = con.execute(
                f"""
                SELECT COALESCE(CAST({dim_sql} AS VARCHAR), 'Unknown') AS label,
                       {agg_sql} AS value
                FROM dataset
                {where_sql}
                GROUP BY 1
                ORDER BY {order_col} {direction}
                LIMIT ?
                """,
                params + [spec.limit],
            ).fetchall()
            return {
                "mode": spec.mode,
                "dimension": dimension,
                "metric": metric or "records",
                "labels": [str(r[0]) for r in rows],
                "values": [_json_safe(r[1]) for r in rows],
                "value_format": spec.value_format,
            }

        if spec.mode == "histogram" and metric and _is_numeric_duck(schema[metric]):
            m_sql = _quote_ident(metric)
            stats = con.execute(
                f"SELECT MIN({m_sql}), MAX({m_sql}) FROM dataset {where_sql} {'AND' if where_sql else 'WHERE'} {m_sql} IS NOT NULL",
                params,
            ).fetchone()
            if not stats or stats[0] is None or stats[1] is None or float(stats[0]) == float(stats[1]):
                return {"mode": "histogram", "metric": metric, "labels": [], "values": []}
            mn, mx = float(stats[0]), float(stats[1])
            bins = spec.bins
            width = (mx - mn) / bins
            rows = con.execute(
                f"""
                SELECT LEAST(FLOOR(({m_sql} - ?) / ?)::INT, ? - 1) AS bin_idx,
                       COUNT(*) AS cnt
                FROM dataset
                {where_sql} {'AND' if where_sql else 'WHERE'} {m_sql} IS NOT NULL
                GROUP BY 1
                ORDER BY 1 ASC
                """,
                [mn, width, bins] + params,
            ).fetchall()
            def _compact_num(x: float) -> str:
                if abs(x) >= 1_000_000:
                    return f"{x / 1_000_000:.1f}M"
                if abs(x) >= 1_000:
                    return f"{x / 1_000:.1f}K"
                return f"{x:.0f}" if abs(x) >= 10 else f"{x:.1f}"

            counts = {int(r[0]): int(r[1]) for r in rows if r[0] is not None}
            labels = [f"{_compact_num(mn + i * width)}–{_compact_num(mn + (i + 1) * width)}" for i in range(bins)]
            values = [counts.get(i, 0) for i in range(bins)]
            return {"mode": "histogram", "metric": metric, "labels": labels, "values": values}

        if spec.mode == "scatter" and metric and sec_metric and _is_numeric_duck(schema[metric]) and _is_numeric_duck(schema[sec_metric]):
            x_sql = _quote_ident(metric)
            y_sql = _quote_ident(sec_metric)
            label_sql = f", COALESCE(CAST({_quote_ident(dimension)} AS VARCHAR), '') AS label" if dimension else ""
            rows = con.execute(
                f"""
                SELECT {x_sql} AS x, {y_sql} AS y {label_sql}
                FROM dataset
                {where_sql} {'AND' if where_sql else 'WHERE'} {x_sql} IS NOT NULL AND {y_sql} IS NOT NULL
                LIMIT ?
                """,
                params + [min(spec.limit, 400)],
            ).fetchall()
            points = [
                {"x": _json_safe(r[0]), "y": _json_safe(r[1]), "label": str(r[2]) if dimension else ""}
                for r in rows
            ]
            return {"mode": "scatter", "x_metric": metric, "y_metric": sec_metric, "points": points}

        if spec.mode == "heatmap" and dimension and sec_dim:
            d1 = _quote_ident(dimension)
            d2 = _quote_ident(sec_dim)
            agg_sql = _agg_expr(metric, spec.aggregation, schema)
            top_x = [
                str(r[0])
                for r in con.execute(
                    f"SELECT COALESCE(CAST({d1} AS VARCHAR), 'Unknown') FROM dataset {where_sql} GROUP BY 1 ORDER BY COUNT(*) DESC LIMIT 10",
                    params,
                ).fetchall()
            ]
            top_y = [
                str(r[0])
                for r in con.execute(
                    f"SELECT COALESCE(CAST({d2} AS VARCHAR), 'Unknown') FROM dataset {where_sql} GROUP BY 1 ORDER BY COUNT(*) DESC LIMIT 10",
                    params,
                ).fetchall()
            ]
            if not top_x or not top_y:
                return {"mode": "heatmap", "x_labels": [], "y_labels": [], "data": []}
            rows = con.execute(
                f"""
                SELECT COALESCE(CAST({d1} AS VARCHAR), 'Unknown'),
                       COALESCE(CAST({d2} AS VARCHAR), 'Unknown'),
                       {agg_sql}
                FROM dataset
                {where_sql}
                GROUP BY 1, 2
                """,
                params,
            ).fetchall()
            x_idx = {k: i for i, k in enumerate(top_x)}
            y_idx = {k: i for i, k in enumerate(top_y)}
            matrix = [
                [x_idx[str(r[0])], y_idx[str(r[1])], _json_safe(r[2])]
                for r in rows
                if str(r[0]) in x_idx and str(r[1]) in y_idx
            ]
            return {
                "mode": "heatmap",
                "dimension": dimension,
                "secondary_dimension": sec_dim,
                "metric": metric or "records",
                "x_labels": top_x,
                "y_labels": top_y,
                "data": matrix,
            }

        # Default: paginated table preview
        selected = [c for c in spec.columns if c in schema and c not in blocked] if spec.columns else allowed_cols[:12]
        if not selected:
            selected = allowed_cols[:12]
        col_list = ", ".join(_quote_ident(c) for c in selected)
        total = con.execute(f"SELECT COUNT(*) FROM dataset {where_sql}", params).fetchone()[0]
        offset = max(page - 1, 0) * page_size
        order_clause = f"ORDER BY {_quote_ident(dimension)} {'ASC' if spec.sort_dir == 'asc' else 'DESC'}" if dimension else ""
        rows = con.execute(
            f"SELECT {col_list} FROM dataset {where_sql} {order_clause} LIMIT ? OFFSET ?",
            params + [min(page_size, 200), offset],
        ).fetchall()
        return {
            "mode": "table",
            "columns": selected,
            "rows": [[_json_safe(v) for v in r] for r in rows],
            "total_rows": int(total),
            "page": page,
            "page_size": page_size,
        }
    except (duckdb.ConversionException, duckdb.InvalidInputException, duckdb.BinderException) as exc:
        raise QueryInputError(f"Invalid query or filter value: {exc}") from exc
    finally:
        timer.cancel()
        con.close()


def get_filter_options(parquet_path: Path, column_name: str, blocked_columns: set[str] | None = None, limit: int = 80) -> list[str]:
    if blocked_columns and column_name in blocked_columns:
        return []
    con = _open_connection(parquet_path)
    try:
        schema = _get_schema_map(con)
        if column_name not in schema:
            return []
        col_sql = _quote_ident(column_name)
        rows = con.execute(
            f"""
            SELECT DISTINCT CAST({col_sql} AS VARCHAR) AS v
            FROM dataset
            WHERE {col_sql} IS NOT NULL
            ORDER BY 1 ASC
            LIMIT ?
            """,
            [limit],
        ).fetchall()
        return [str(r[0]) for r in rows]
    finally:
        con.close()
