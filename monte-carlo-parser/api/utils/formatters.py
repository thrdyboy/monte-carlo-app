from collections.abc import Mapping, Sequence
from decimal import Decimal
import math
import re
from typing import Optional, TypeVar, Union

import numpy as np
import pandas as pd

JsonSafeScalar = Union[str, int, float, bool, None]
_K = TypeVar("_K")


def format_json_safe_value(val: object) -> JsonSafeScalar:
    """Convert a scalar (NumPy, Decimal, datetime, NaN, etc.) into a JSON-safe value."""
    if val is None:
        return None
    if isinstance(val, (np.bool_, bool)):
        return bool(val)
    if isinstance(val, (np.integer, int)):
        return int(val)
    if isinstance(val, Decimal):
        return None if val.is_nan() else float(val)
    if isinstance(val, (np.floating, float)):
        float_val = float(val)
        return None if math.isnan(float_val) or math.isinf(float_val) else float_val
    if hasattr(val, "isoformat"):
        isoformat_fn = getattr(val, "isoformat")
        if callable(isoformat_fn):
            return str(isoformat_fn())
    return str(val)


def format_record(row: Mapping[_K, object]) -> dict[str, JsonSafeScalar]:
    """Format a single DB/mapping row into a JSON-safe dict."""
    return {str(k): format_json_safe_value(v) for k, v in row.items()}


def format_records(
    rows: Sequence[Mapping[_K, object]],
) -> list[dict[str, JsonSafeScalar]]:
    """Format a sequence of DB/mapping rows into JSON-safe dicts."""
    return [format_record(row) for row in rows]


def sanitize_filename(filename: Optional[str], fallback: str = "upload.xlsx") -> str:
    """Replace whitespace and path separators in an uploaded filename."""
    base = filename or fallback
    return base.replace(" ", "_").replace("/", "_").replace("\\", "_")


def _df_to_json_safe_records(
    df: pd.DataFrame, limit: int
) -> list[dict[str, JsonSafeScalar]]:
    """Convert the first `limit` rows of a DataFrame to JSON-safe dicts."""
    preview = df.head(limit).copy()
    preview = preview.astype(object).where(pd.notnull(preview), None)

    records: list[dict[str, JsonSafeScalar]] = []
    for _, row in preview.iterrows():
        rec: dict[str, JsonSafeScalar] = {
            str(col): format_json_safe_value(val) for col, val in row.items()
        }
        records.append(rec)

    return records


def _safe_sheet_name(name: str, used: set[str]) -> str:
    """Excel sheet names: max 31 chars, cannot contain : \\ / ? * [ ]"""
    cleaned = re.sub(r"[:\\/?*\[\]]", "_", name)[:31] or "Sheet"
    final, i = cleaned, 1
    while final in used:
        suffix = f"_{i}"
        final = cleaned[: 31 - len(suffix)] + suffix
        i += 1
    return final
