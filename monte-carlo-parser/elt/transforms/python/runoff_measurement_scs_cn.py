from typing import Optional, Sequence

import pandas as pd

from elt.config.settings import ConfigProtocol, load_config

JUMLAH_HARI: list[int] = [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]


def _scs_cn_params(curve_number: float) -> tuple[float, float]:
    """Return (S, Ia) from a Curve Number."""
    S = (25400.0 / curve_number) - 254.0
    Ia = 0.2 * S
    return S, Ia


def hitung_runoff_mm(P: float, Ia: float, S: float) -> float:
    """Direct runoff (mm) for a single rainfall value."""
    if pd.isna(P) or P <= Ia:
        return 0.0
    return float(((P - Ia) ** 2) / (P - Ia + S))


def calculate_runoff_wide(
    df_rainfall: pd.DataFrame,
    config: Optional[ConfigProtocol] = None,
) -> pd.DataFrame:
    """Apply SCS-CN to every cell of a Year x Months rainfall DataFrame."""
    resolved_config: ConfigProtocol = config if config is not None else load_config()

    months = list(resolved_config.columns.months)
    S, Ia = _scs_cn_params(float(resolved_config.runoff.curve_number))

    data = {
        yr: [hitung_runoff_mm(float(df_rainfall.loc[yr, m]), Ia, S) for m in months]
        for yr in df_rainfall.index
    }

    df_runoff = pd.DataFrame.from_dict(data, orient="index", columns=months)
    df_runoff.index.name = df_rainfall.index.name
    return df_runoff


def calculate_runoff_details(
    df_rainfall: pd.DataFrame,
    config: Optional[ConfigProtocol] = None,
    jumlah_hari: Optional[Sequence[int]] = None,
) -> pd.DataFrame:
    """Long-format runoff table (one row per year-month)."""
    resolved_config: ConfigProtocol = config if config is not None else load_config()
    days_per_month: Sequence[int] = (
        jumlah_hari if jumlah_hari is not None else JUMLAH_HARI
    )

    months = list(resolved_config.columns.months)
    index_col = resolved_config.columns.index

    CN = float(resolved_config.runoff.curve_number)
    luas_km2 = float(resolved_config.runoff.river_basin_area)
    luas_m2 = luas_km2 * 1_000_000.0

    S, Ia = _scs_cn_params(CN)

    rows: list[dict[str, object]] = []
    for yr in df_rainfall.index:
        for i, m in enumerate(months):
            P = float(df_rainfall.loc[yr, m])
            Q_mm = hitung_runoff_mm(P, Ia, S)

            volume_m3 = (Q_mm / 1000.0) * luas_m2
            detik_bulan = days_per_month[i] * 24 * 3600
            debit_m3s = volume_m3 / detik_bulan
            koef = (Q_mm / P) if (not pd.isna(P) and P > 0) else 0.0

            rows.append(
                {
                    index_col: yr,
                    "Bulan": m,
                    "No_Bulan": i + 1,
                    "Curah_Hujan_mm": P,
                    "Runoff_mm": Q_mm,
                    "Volume_m3": volume_m3,
                    "Debit_m3_per_s": debit_m3s,
                    "Koefisien_Limpasan": koef,
                }
            )

    return pd.DataFrame(rows)


def build_rekap_tahunan(
    df_details: pd.DataFrame,
    config: Optional[ConfigProtocol] = None,
    index_col: Optional[str] = None,
) -> pd.DataFrame:
    """Group by the year column (defaults to config.columns.index)."""
    resolved_index_col: str
    if index_col is not None:
        resolved_index_col = index_col
    else:
        resolved_config = config if config is not None else load_config()
        resolved_index_col = resolved_config.columns.index

    rekap = (
        df_details.groupby(resolved_index_col)
        .agg(
            Total_Hujan_mm=("Curah_Hujan_mm", "sum"),
            Total_Runoff_mm=("Runoff_mm", "sum"),
            Total_Volume_m3=("Volume_m3", "sum"),
            Rerata_Debit_m3s=("Debit_m3_per_s", "mean"),
        )
        .reset_index()
    )

    rekap["Koefisien_Limpasan_Tahunan"] = (
        rekap["Total_Runoff_mm"] / rekap["Total_Hujan_mm"]
    )
    return rekap


def build_rekap_bulanan(
    df_details: pd.DataFrame,
    config: Optional[ConfigProtocol] = None,
) -> pd.DataFrame:
    """Group by month."""
    _ = config
    return (
        df_details.groupby(["No_Bulan", "Bulan"], sort=True)
        .agg(
            Rerata_Hujan_mm=("Curah_Hujan_mm", "mean"),
            Rerata_Runoff_mm=("Runoff_mm", "mean"),
            Rerata_Debit_m3s=("Debit_m3_per_s", "mean"),
        )
        .reset_index()
        .sort_values("No_Bulan")
    )
