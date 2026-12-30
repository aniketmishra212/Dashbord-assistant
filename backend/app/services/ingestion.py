"""Safe file validation, encoding detection, multi-format parsing, and Parquet conversion."""

from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from pathlib import Path
from typing import Any

import openpyxl
import pandas as pd
import polars as pl
from charset_normalizer import from_bytes

from app.core.config import get_settings

ALLOWED_EXTENSIONS = {".csv", ".tsv", ".txt", ".xlsx", ".xlsm", ".xls", ".json", ".ndjson", ".jsonl"}

# Disallowed binary signatures (executables, ELF, Mach-O, PDF, PNG/JPG)
_BLOCKED_SIGNATURES = (
    b"MZ",          # PE/EXE
    b"\x7fELF",     # Linux ELF
    b"\xfe\xed\xfa",# Mach-O
    b"%PDF",        # PDF
    b"\x89PNG",     # PNG
    b"\xff\xd8\xff",# JPEG
)


def validate_file_signature(file_path: Path, ext: str) -> None:
    """Validate file extension and magic bytes; check XLSX zip-bomb ratio."""
    settings = get_settings()
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError(f"Unsupported file type '{ext}'. Allowed: CSV, TSV, XLSX, XLS, JSON, NDJSON.")

    with file_path.open("rb") as f:
        header = f.read(16)

    for sig in _BLOCKED_SIGNATURES:
        if header.startswith(sig):
            raise ValueError("File signature does not match an allowed structured data format.")

    if ext in (".xlsx", ".xlsm"):
        if not header.startswith(b"PK\x03\x04"):
            raise ValueError("Invalid XLSX file: missing ZIP/OOXML magic signature.")
        # Guard against zip bombs and zip-slip
        with zipfile.ZipFile(file_path, "r") as zf:
            total_compressed = 0
            total_uncompressed = 0
            for info in zf.infolist():
                if ".." in info.filename or info.filename.startswith("/"):
                    raise ValueError("Unsafe archive entry detected inside Excel workbook.")
                total_compressed += max(info.compress_size, 1)
                total_uncompressed += info.file_size
                if total_uncompressed > settings.max_upload_bytes * settings.max_zip_expansion_ratio:
                    raise ValueError("Excel workbook exceeds safe decompression limit.")
                # Validate XML members against entity expansion / DTD bombs
                if info.filename.lower().endswith(".xml") and info.file_size <= 16 * 1024 * 1024:
                    with zf.open(info, "r") as xml_f:
                        head_xml = xml_f.read(2048).lower()
                        if b"<!entity" in head_xml or b"<!doctype" in head_xml:
                            raise ValueError("Unsafe XML DTD/entity declaration rejected in Excel workbook.")
            if total_uncompressed / max(total_compressed, 1) > settings.max_zip_expansion_ratio * 2:
                raise ValueError("Excel workbook rejected due to suspicious compression ratio.")

    elif ext == ".xls":
        if not header.startswith(b"\xd0\xcf\x11\xe0"):
            raise ValueError("Invalid XLS file: missing OLE2 compound document signature.")

    else:
        # Reject clearly binary payloads for text formats (CSV/JSON)
        with file_path.open("rb") as f:
            sample = f.read(4096)
        if b"\x00" in sample:
            # Allow UTF-16 BOM
            if not (sample.startswith(b"\xff\xfe") or sample.startswith(b"\xfe\xff")):
                raise ValueError("Binary content detected inside text data file.")


def detect_encoding(file_path: Path) -> str:
    with file_path.open("rb") as f:
        sample = f.read(131072)  # 128 KB sample
    if sample.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    if sample.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    try:
        sample.decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError:
        pass
    best = from_bytes(sample).best()
    if best and best.encoding:
        return best.encoding
    return "latin-1"


def detect_delimiter(file_path: Path, encoding: str) -> str:
    with file_path.open("r", encoding=encoding, errors="replace") as f:
        sample = f.read(16384)
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        return dialect.delimiter
    except csv.Error:
        first_line = sample.splitlines()[0] if sample else ""
        counts = {d: first_line.count(d) for d in (",", ";", "\t", "|")}
        best = max(counts, key=counts.get)
        return best if counts[best] > 0 else ","


def _normalize_column_names(columns: list[str]) -> list[str]:
    """Clean column names while preserving readability and uniqueness."""
    seen: dict[str, int] = {}
    cleaned: list[str] = []
    for idx, raw in enumerate(columns):
        name = str(raw).replace("\ufeff", "").replace("\x00", "").strip()
        name = re.sub(r"\s+", " ", name)
        if not name or name.lower().startswith("unnamed:"):
            name = f"column_{idx + 1}"
        name = name[:120]
        key = name.lower()
        if key in seen:
            seen[key] += 1
            name = f"{name}_{seen[key]}"
        else:
            seen[key] = 0
        cleaned.append(name)
    return cleaned


def _coerce_dataframe_types(df: pl.DataFrame) -> pl.DataFrame:
    """Safely attempt parsing string columns that look cleanly numeric or date/datetime."""
    new_exprs: list[pl.Expr] = []
    for col in df.columns:
        series = df[col]
        dtype = series.dtype
        if dtype == pl.Utf8 or dtype == pl.String:
            non_null = series.drop_nulls()
            if len(non_null) == 0:
                new_exprs.append(pl.col(col))
                continue
            sample = non_null.head(300).str.strip_chars()
            non_empty = sample.filter(sample != "")
            if len(non_empty) == 0:
                new_exprs.append(pl.col(col))
                continue

            # Check currency / numeric strings like "$1,234.56" or "45%"
            cleaned_num = non_empty.str.replace_all(r"^[$€£¥\s]+", "").str.replace_all(",", "").str.replace_all(r"\s*%$", "")
            parsed_num = cleaned_num.cast(pl.Float64, strict=False)
            num_ratio = parsed_num.is_not_null().sum() / max(len(non_empty), 1)
            has_currency_or_comma = non_empty.str.contains(r"^[$€£¥]|,\d{3}|%$").any()
            # Avoid converting IDs with leading zeros (zip codes, phone numbers)
            leading_zero_ratio = non_empty.str.contains(r"^0\d{2,}").sum() / max(len(non_empty), 1)
            if num_ratio >= 0.92 and leading_zero_ratio < 0.2 and (has_currency_or_comma or not non_empty.str.contains(r"^\+?\d{10,}$").any()):
                expr = (
                    pl.col(col)
                    .str.strip_chars()
                    .str.replace_all(r"^[$€£¥\s]+", "")
                    .str.replace_all(",", "")
                    .str.replace_all(r"\s*%$", "")
                    .cast(pl.Float64, strict=False)
                    .alias(col)
                )
                new_exprs.append(expr)
                continue

            # Try ISO / common date parsing
            for fmt, target in (
                ("%Y-%m-%d", pl.Date),
                ("%Y/%m/%d", pl.Date),
                ("%d-%m-%Y", pl.Date),
                ("%m/%d/%Y", pl.Date),
                ("%d/%m/%Y", pl.Date),
                ("%Y-%m-%d %H:%M:%S", pl.Datetime),
                ("%Y-%m-%dT%H:%M:%S", pl.Datetime),
            ):
                try:
                    if target == pl.Date:
                        parsed = non_empty.str.strptime(pl.Date, format=fmt, strict=False)
                    else:
                        parsed = non_empty.str.strptime(pl.Datetime, format=fmt, strict=False)
                    if parsed.is_not_null().sum() / max(len(non_empty), 1) >= 0.85:
                        if target == pl.Date:
                            new_exprs.append(pl.col(col).str.strip_chars().str.strptime(pl.Date, format=fmt, strict=False).alias(col))
                        else:
                            new_exprs.append(pl.col(col).str.strip_chars().str.strptime(pl.Datetime, format=fmt, strict=False).alias(col))
                        break
                except Exception:
                    continue
            else:
                new_exprs.append(pl.col(col))
        else:
            new_exprs.append(pl.col(col))

    return df.with_columns(new_exprs)


def _enforce_limits(df: pl.DataFrame) -> pl.DataFrame:
    settings = get_settings()
    if df.width == 0:
        raise ValueError("Dataset has no columns.")
    if df.width > settings.max_columns:
        raise ValueError(f"Dataset has {df.width} columns, exceeding maximum allowed ({settings.max_columns}).")
    if df.height == 0:
        raise ValueError("Dataset contains no data rows.")
    if df.height > settings.max_rows:
        df = df.head(settings.max_rows)
    return df


def list_excel_sheets(file_path: Path, ext: str) -> list[str]:
    if ext in (".xlsx", ".xlsm"):
        wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
        try:
            return list(wb.sheetnames)
        finally:
            wb.close()
    elif ext == ".xls":
        xl = pd.ExcelFile(file_path, engine="xlrd")
        return list(xl.sheet_names)
    return []


def _extract_json_records(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, list):
        if not data:
            return []
        if all(isinstance(x, dict) for x in data):
            return data
        return [{"value": x} for x in data]
    if isinstance(data, dict):
        # Find the largest list-of-dicts field (common API wrapper pattern)
        candidates = [(k, v) for k, v in data.items() if isinstance(v, list) and v and all(isinstance(i, dict) for i in v)]
        if candidates:
            candidates.sort(key=lambda kv: len(kv[1]), reverse=True)
            return candidates[0][1]
        return [data]
    raise ValueError("JSON payload must be an array of objects or an object containing records.")


def parse_file_to_polars(
    file_path: Path,
    ext: str,
    sheet_name: str | None = None,
) -> tuple[pl.DataFrame, str, str]:
    """Parse supported file into a clean typed Polars DataFrame.

    Returns (df, encoding, format_label).
    """
    settings = get_settings()
    validate_file_signature(file_path, ext)

    if ext in (".csv", ".tsv", ".txt"):
        enc = detect_encoding(file_path)
        delim = "\t" if ext == ".tsv" else detect_delimiter(file_path, enc)
        if enc.lower() in ("utf-8", "utf-8-sig", "ascii"):
            df = pl.read_csv(
                file_path,
                separator=delim,
                infer_schema_length=10000,
                ignore_errors=True,
                truncate_ragged_lines=True,
                n_rows=settings.max_rows,
                null_values=["", "NA", "N/A", "null", "NULL", "None", "nan", "NaN", "-"],
            )
        else:
            raw_text = file_path.read_text(encoding=enc, errors="replace")
            df = pl.read_csv(
                io.BytesIO(raw_text.encode("utf-8")),
                separator=delim,
                infer_schema_length=10000,
                ignore_errors=True,
                truncate_ragged_lines=True,
                n_rows=settings.max_rows,
                null_values=["", "NA", "N/A", "null", "NULL", "None", "nan", "NaN", "-"],
            )
        df = df.rename(dict(zip(df.columns, _normalize_column_names(df.columns))))
        df = _coerce_dataframe_types(df)
        return _enforce_limits(df), enc, "csv"

    if ext in (".xlsx", ".xlsm", ".xls"):
        engine = "openpyxl" if ext in (".xlsx", ".xlsm") else "xlrd"
        pdf = pd.read_excel(
            file_path,
            sheet_name=sheet_name or 0,
            engine=engine,
            nrows=settings.max_rows,
        )
        # Drop completely empty rows/columns
        pdf = pdf.dropna(how="all").dropna(axis=1, how="all")
        if pdf.empty:
            raise ValueError(f"Excel sheet '{sheet_name or 'first'}' is empty.")
        pdf.columns = _normalize_column_names([str(c) for c in pdf.columns])
        # Convert mixed object columns to strings safely before Polars ingestion
        for col in pdf.columns:
            if pdf[col].dtype == object:
                pdf[col] = pdf[col].apply(lambda x: None if pd.isna(x) else str(x))
        df = pl.from_pandas(pdf, include_index=False)
        df = _coerce_dataframe_types(df)
        return _enforce_limits(df), "binary-excel", "xlsx" if ext != ".xls" else "xls"

    if ext in (".json", ".ndjson", ".jsonl"):
        enc = detect_encoding(file_path)
        text = file_path.read_text(encoding=enc, errors="replace").strip()
        if not text:
            raise ValueError("JSON file is empty.")
        records: list[dict[str, Any]]
        if ext in (".ndjson", ".jsonl"):
            records = []
            for i, line in enumerate(text.splitlines()):
                if i >= settings.max_rows:
                    break
                line = line.strip()
                if not line:
                    continue
                obj = json.loads(line)
                if isinstance(obj, dict):
                    records.append(obj)
        else:
            parsed = json.loads(text)
            records = _extract_json_records(parsed)[: settings.max_rows]
        if not records:
            raise ValueError("No structured records found in JSON file.")
        # Flatten shallow nested dicts cleanly
        pdf = pd.json_normalize(records, sep="_", max_level=2)
        pdf.columns = _normalize_column_names([str(c) for c in pdf.columns])
        for col in pdf.columns:
            if pdf[col].dtype == object:
                pdf[col] = pdf[col].apply(
                    lambda x: None if (x is None or (isinstance(x, float) and pd.isna(x))) else (json.dumps(x) if isinstance(x, (list, dict)) else str(x))
                )
        df = pl.from_pandas(pdf, include_index=False)
        df = _coerce_dataframe_types(df)
        return _enforce_limits(df), enc, "json"

    raise ValueError(f"Unsupported file format: {ext}")


def dataframe_to_parquet(df: pl.DataFrame, output_path: Path) -> None:
    """Persist Polars DataFrame as ZSTD-compressed Apache Parquet."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    # Replace Null-only columns with String nulls so DuckDB reads schema consistently
    cast_exprs = [
        pl.col(c).cast(pl.Utf8) if df[c].dtype == pl.Null else pl.col(c)
        for c in df.columns
    ]
    df_clean = df.with_columns(cast_exprs)
    df_clean.write_parquet(output_path, compression="zstd", statistics=True)


def concatenate_dataframes(dfs: list[pl.DataFrame]) -> pl.DataFrame:
    """Union multiple CSV DataFrames diagonally with safe type alignment."""
    if not dfs:
        raise ValueError("No datasets provided to merge.")
    if len(dfs) == 1:
        return dfs[0]
    return _enforce_limits(pl.concat(dfs, how="diagonal_relaxed"))
