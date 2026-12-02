"""JSON extractor for manual rainfall input dictionaries."""
from datetime import datetime, timezone
from typing import Optional, Union
import uuid

import pandas as pd

from elt.config.settings import ConfigProtocol
from elt.ingestion.extractors.build_year_month_df import (
    ManualYearData,
    build_year_month_df,
)


def extract_json_rainfall(
    manual_data: ManualYearData,
    run_id: Optional[Union[str, uuid.UUID]] = None,
    config: Optional[ConfigProtocol] = None,
) -> pd.DataFrame:
    """Convert manual rainfall dictionary into a raw DataFrame with ELT metadata."""
    df = build_year_month_df(manual_data, config=config).reset_index()
    df["run_id"] = str(run_id or uuid.uuid4())
    df["ingested_at"] = datetime.now(timezone.utc)
    return df


__all__ = ["ManualYearData", "extract_json_rainfall", "build_year_month_df"]
