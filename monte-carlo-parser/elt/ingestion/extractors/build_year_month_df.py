from typing import Mapping, Optional, Union

import pandas as pd

from elt.config.settings import ConfigProtocol, load_config

ManualYearData = Mapping[Union[int, str], Mapping[str, float]]


def build_year_month_df(
    manual_data: ManualYearData,
    config: Optional[ConfigProtocol] = None,
) -> pd.DataFrame:
    """Convert manual_data into expected wide format."""
    resolved_config: ConfigProtocol = config if config is not None else load_config()

    df = pd.DataFrame.from_dict(manual_data, orient="index")

    months = list(resolved_config.columns.months)
    if len(months) == df.shape[1] and all(c in df.columns for c in months):
        df = df[months]
    else:
        existing_months = [m for m in months if m in df.columns]
        if len(existing_months) != df.shape[1]:
            df.columns = pd.Index(months[: df.shape[1]])
        else:
            df = df[existing_months]

        if df.shape[1] < len(months):
            for m in months:
                if m not in df.columns:
                    df[m] = pd.NA
            df = df[months]

    df.index.name = resolved_config.columns.index
    df = df.sort_index()

    return df
