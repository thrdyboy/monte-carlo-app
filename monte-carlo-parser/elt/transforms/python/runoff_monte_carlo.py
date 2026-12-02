from typing import Optional, Sequence

import numpy as np
import pandas as pd

from elt.config.settings import ConfigProtocol, load_config
from elt.transforms.python.runoff_measurement_scs_cn import (
    JUMLAH_HARI,
    _scs_cn_params,
    hitung_runoff_mm,
)


def calculate_runoff_details_monte_carlo(
    df_rainfall: pd.DataFrame,
    config: Optional[ConfigProtocol] = None,
    n_iterations: int = 100,
    jumlah_hari: Optional[Sequence[int]] = None,
) -> pd.DataFrame:
    """Probabilistic SCS-CN runoff calculation for Monte Carlo forecasts."""
    resolved_config: ConfigProtocol = config if config is not None else load_config()
    days_per_month: Sequence[int] = (
        jumlah_hari if jumlah_hari is not None else JUMLAH_HARI
    )

    months = list(resolved_config.columns.months)
    index_col = resolved_config.columns.index

    base_cn = float(resolved_config.runoff.curve_number)
    luas_km2 = float(resolved_config.runoff.river_basin_area)
    luas_m2 = luas_km2 * 1_000_000.0

    rows: list[dict[str, object]] = []
    for yr in df_rainfall.index:
        for i, m in enumerate(months):
            P = float(df_rainfall.loc[yr, m])

            if pd.isna(P) or P <= 0:
                q_mean = 0.0
                q_std = 0.0
            else:
                cn_samples = np.random.normal(
                    loc=base_cn, scale=3.0, size=n_iterations
                )
                cn_samples = np.clip(cn_samples, 1.0, 99.9)
                q_samples = np.empty(n_iterations, dtype=float)
                for idx, cn_val in enumerate(cn_samples):
                    S, Ia = _scs_cn_params(float(cn_val))
                    q_samples[idx] = hitung_runoff_mm(P, Ia, S)
                q_mean = float(np.mean(q_samples))
                q_std = float(np.std(q_samples))

            volume_m3 = (q_mean / 1000.0) * luas_m2
            detik_bulan = days_per_month[i] * 24 * 3600
            debit_m3s = volume_m3 / detik_bulan
            koef = (q_mean / P) if (not pd.isna(P) and P > 0) else 0.0

            rows.append(
                {
                    index_col: yr,
                    "Bulan": m,
                    "No_Bulan": i + 1,
                    "Curah_Hujan_mm": P,
                    "Runoff_mm": q_mean,
                    "Runoff_Std_Dev": q_std,
                    "Volume_m3": volume_m3,
                    "Debit_m3_per_s": debit_m3s,
                    "Koefisien_Limpasan": koef,
                }
            )

    return pd.DataFrame(rows)
