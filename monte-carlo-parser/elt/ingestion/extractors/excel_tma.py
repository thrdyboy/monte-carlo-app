"""Excel extractor for TMA and historical rainfall Excel files."""
from datetime import datetime, timezone
from typing import Optional, Union
import uuid

import pandas as pd

from elt.config.settings import ConfigProtocol, load_config
from elt.ingestion.extractors.build_from_file import build_from_file


def extract_excel_tma(
    file_path: str,
    run_id: Optional[Union[str, uuid.UUID]] = None,
    sheet_name: Union[str, int] = 0,
    config: Optional[ConfigProtocol] = None,
) -> pd.DataFrame:
    """Read a raw TMA / rainfall Excel file and attach ELT metadata columns."""
    resolved_sheet: Union[str, int] = sheet_name
    if config is None:
        try:
            loaded_cfg = load_config()
            resolved_sheet = loaded_cfg.data.default_sheet_name
        except Exception:
            pass
    else:
        resolved_sheet = config.data.default_sheet_name

    df = pd.read_excel(file_path, sheet_name=resolved_sheet)
    df = df.copy()
    df["run_id"] = str(run_id or uuid.uuid4())
    df["ingested_at"] = datetime.now(timezone.utc)
    return df


__all__ = ["extract_excel_tma", "build_from_file"]
