from typing import Optional

import pandas as pd

from elt.config.settings import ConfigProtocol, load_config


def build_from_file(
    file_path: str,
    config: Optional[ConfigProtocol] = None,
) -> pd.DataFrame:
    """Extract historical data from an Excel file."""
    resolved_config: ConfigProtocol = config if config is not None else load_config()

    sheet_name = resolved_config.data.default_sheet_name
    df: pd.DataFrame = pd.read_excel(file_path, sheet_name=sheet_name)

    year_col = resolved_config.columns.index
    months = list(resolved_config.columns.months)

    if year_col in df.columns and all(m in df.columns for m in months):
        df = df[[year_col] + months]

        try:
            df = df.sort_values(by=year_col)
        except Exception:
            pass

        df = df.set_index(year_col)
        df[months] = df[months].astype(float)

    return df
