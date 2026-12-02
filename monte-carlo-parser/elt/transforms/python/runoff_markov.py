from typing import Optional, Sequence, Union

import numpy as np
import numpy.typing as npt
import pandas as pd
from scipy.stats import gamma as _gamma

from elt.config.settings import ConfigProtocol, load_config
from elt.transforms.python.runoff_measurement_scs_cn import JUMLAH_HARI

DEFAULT_CN = 80.0
LAMBDA_IA = 0.05
SHAPE_GAMMA = 0.7
A_HARI = 2.0
B_HARI = 0.07
N_HARI_MAX = 25

ArrayOrScalar = Union[float, Sequence[float], npt.NDArray[np.float64]]


def scs_event(
    d: ArrayOrScalar, cn: float = DEFAULT_CN, lam: float = LAMBDA_IA
) -> npt.NDArray[np.float64]:
    """SCS-CN untuk satu kejadian hujan (mm) -> limpasan langsung (mm)."""
    S = (25400.0 / cn) - 254.0
    Ia = lam * S
    d_arr: npt.NDArray[np.float64] = np.asarray(d, dtype=float)
    result: npt.NDArray[np.float64] = np.where(
        d_arr > Ia, ((d_arr - Ia) ** 2) / (d_arr - Ia + S), 0.0
    )
    return result


def runoff_bulanan(p: float, cn: float = DEFAULT_CN) -> float:
    """SCS-CN berbasis kejadian: CH bulanan dipecah menjadi N hari hujan."""
    if pd.isna(p) or p <= 0:
        return 0.0
    p_val = float(p)
    n = int(np.clip(round(A_HARI + B_HARI * p_val), 1, N_HARI_MAX))
    w = np.asarray(_gamma.ppf((np.arange(1, n + 1) - 0.5) / n, SHAPE_GAMMA), dtype=float)
    w = w / float(w.sum())
    return float(scs_event(p_val * w, cn=cn).sum())


def runoff_matrix(
    M: ArrayOrScalar, cn: float = DEFAULT_CN
) -> npt.NDArray[np.float64]:
    """Vectorized event-based SCS-CN over a matrix or array of monthly rainfall values."""
    M_arr = np.asarray(M, dtype=float)
    vec_fn = np.vectorize(lambda x: runoff_bulanan(float(x), cn=cn), otypes=[float])
    result: npt.NDArray[np.float64] = np.asarray(vec_fn(M_arr), dtype=float)
    return result


def scs_lumped(
    p: ArrayOrScalar, cn: float = DEFAULT_CN
) -> npt.NDArray[np.float64]:
    """Cara lama (SCS-CN langsung pada total bulanan) - pembanding."""
    return scs_event(p, cn=cn)


def calculate_runoff_details_markov(
    df_rainfall: pd.DataFrame,
    config: Optional[ConfigProtocol] = None,
    jumlah_hari: Optional[Sequence[int]] = None,
) -> pd.DataFrame:
    """Long-format Event-Based SCS-CN runoff table for Markov Chain forecasts."""
    resolved_config: ConfigProtocol = config if config is not None else load_config()
    days_per_month: Sequence[int] = (
        jumlah_hari if jumlah_hari is not None else JUMLAH_HARI
    )

    months = list(resolved_config.columns.months)
    index_col = resolved_config.columns.index

    cn = float(resolved_config.runoff.curve_number)
    luas_km2 = float(resolved_config.runoff.river_basin_area)
    luas_m2 = luas_km2 * 1_000_000.0

    df_sorted = df_rainfall.sort_index()

    rows: list[dict[str, object]] = []
    for yr in df_sorted.index:
        for i, m in enumerate(months):
            P = float(df_sorted.loc[yr, m])
            q_mm = runoff_bulanan(P, cn=cn)

            volume_m3 = (q_mm / 1000.0) * luas_m2
            detik_bulan = days_per_month[i] * 24 * 3600
            debit_m3s = volume_m3 / detik_bulan
            koef = (q_mm / P) if (not pd.isna(P) and P > 0) else 0.0

            rows.append(
                {
                    index_col: yr,
                    "Bulan": m,
                    "No_Bulan": i + 1,
                    "Curah_Hujan_mm": P,
                    "Runoff_mm": q_mm,
                    "Volume_m3": volume_m3,
                    "Debit_m3_per_s": debit_m3s,
                    "Koefisien_Limpasan": koef,
                }
            )

    return pd.DataFrame(rows)


def add_kategori_column(
    df_details: pd.DataFrame,
    thr_wet: float,
    thr_dry: float,
    rain_col: str = "Curah_Hujan_mm",
) -> pd.DataFrame:
    """Return a copy of `df_details` with a legacy-style `Kategori` column."""
    out = df_details.copy()
    p = pd.to_numeric(out[rain_col], errors="coerce")
    out["Kategori"] = np.select(
        [p >= thr_wet, p <= thr_dry],
        ["EKSTREM BASAH", "KERING"],
        default="NORMAL",
    )
    return out
