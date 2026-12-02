"""Unit tests for the read-only FastAPI utilities and formatters."""
from datetime import datetime, timezone
from decimal import Decimal
import os
import sys

import numpy as np

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from api.utils.formatters import (
    _safe_sheet_name,
    format_json_safe_value,
    format_record,
    format_records,
    sanitize_filename,
)


def test_format_json_safe_value_handles_common_types() -> None:
    dt = datetime(2026, 1, 15, 6, 0, tzinfo=timezone.utc)
    assert format_json_safe_value(None) is None
    assert format_json_safe_value(True) is True
    assert format_json_safe_value(np.int64(42)) == 42
    assert format_json_safe_value(Decimal("12.5")) == 12.5
    assert format_json_safe_value(float("nan")) is None
    assert format_json_safe_value(dt) == "2026-01-15T06:00:00+00:00"


def test_format_records_and_sanitize_filename() -> None:
    dt = datetime(2026, 2, 1, 12, 0, tzinfo=timezone.utc)
    rows = [{"run_id": "r1", "mean": Decimal("135.4"), "ingested_at": dt}]
    formatted = format_records(rows)
    assert formatted == [
        {"run_id": "r1", "mean": 135.4, "ingested_at": "2026-02-01T12:00:00+00:00"}
    ]
    assert format_record(rows[0]) == formatted[0]
    assert sanitize_filename("my folder/file name.xlsx") == "my_folder_file_name.xlsx"
    assert sanitize_filename(None) == "upload.xlsx"
    assert _safe_sheet_name("a/b:c", {"a_b_c"}) == "a_b_c_1"
