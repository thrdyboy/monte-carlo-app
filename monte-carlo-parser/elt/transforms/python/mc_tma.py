"""TMA (Tinggi Muka Air) Hierarchical Seasonal Moving-Block Bootstrap Monte Carlo (`model.mc_tma`).

Reads historical TMA observations from `raw.tma_input` (Postgres), automatically
diagnoses and harmonizes data quality (06:00 time shift, datum break + year-level
bootstrap offset uncertainty, isolated spike cleaning), fits a BIC-selected harmonic
seasonal model + slot effects, runs Hierarchical Seasonal Moving-Block Bootstrap
Monte Carlo with optimal block-length selection (interval score + KS peak calibration),
computes accuracy metrics (backtest RMSE, MAE, MAPE, PICP), writes
`intermediate.mc_tma_summary` to Postgres, and uploads PNG, DOCX, XLSX, and Parquet
artifacts directly from memory buffers to MinIO without writing any files to the
local filesystem.
"""
from datetime import datetime, timezone
import io
import json
import re
from typing import Mapping, Optional, Sequence, TypedDict, Union
import uuid

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Inches, Pt, RGBColor
import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np
import numpy.typing as npt
import pandas as pd
from scipy import stats

from elt.config.settings import ConfigProtocol, load_config
from elt.ingestion.loaders.minio_loader import put_bytes
from elt.ingestion.loaders.postgres_loader import (
    IfExistsMode,
    load_dataframe_to_postgres,
    read_table_from_postgres,
)

BULAN_MAP: dict[str, int] = {
    # 1 - January / Januari
    "JAN": 1,
    "JANUARY": 1,
    "JANUARI": 1,
    "1": 1,
    "01": 1,
    # 2 - February / Februari
    "FEB": 2,
    "FEBRUARY": 2,
    "FEBRUARI": 2,
    "2": 2,
    "02": 2,
    # 3 - March / Maret
    "MAR": 3,
    "MARCH": 3,
    "MARET": 3,
    "3": 3,
    "03": 3,
    # 4 - April
    "APR": 4,
    "APRIL": 4,
    "4": 4,
    "04": 4,
    # 5 - May / Mei
    "MAY": 5,
    "MEI": 5,
    "5": 5,
    "05": 5,
    # 6 - June / Juni
    "JUN": 6,
    "JUNE": 6,
    "JUNI": 6,
    "6": 6,
    "06": 6,
    # 7 - July / Juli
    "JUL": 7,
    "JULY": 7,
    "JULI": 7,
    "7": 7,
    "07": 7,
    # 8 - August / Agustus
    "AUG": 8,
    "AUGUST": 8,
    "AGU": 8,
    "AGT": 8,
    "AGUSTUS": 8,
    "8": 8,
    "08": 8,
    # 9 - September
    "SEP": 9,
    "SEPT": 9,
    "SEPTEMBER": 9,
    "9": 9,
    "09": 9,
    # 10 - October / Oktober
    "OCT": 10,
    "OCTOBER": 10,
    "OKT": 10,
    "OKTOBER": 10,
    "10": 10,
    # 11 - November / Nopember
    "NOV": 11,
    "NOVEMBER": 11,
    "NOP": 11,
    "NOPEMBER": 11,
    "11": 11,
    # 12 - December / Desember
    "DEC": 12,
    "DECEMBER": 12,
    "DES": 12,
    "DESEMBER": 12,
    "12": 12,
}
INV_BULAN_MAP: dict[int, str] = {
    1: "Jan",
    2: "Feb",
    3: "Mar",
    4: "Apr",
    5: "Mei",
    6: "Jun",
    7: "Jul",
    8: "Agu",
    9: "Sep",
    10: "Okt",
    11: "Nov",
    12: "Des",
}
DEFAULT_JAM_LIST: list[str] = ["06:00", "12:00", "18:00"]
SLOTS: list[str] = ["06:00", "12:00", "18:00"]
BULAN_PANJANG: list[str] = [
    "Januari",
    "Februari",
    "Maret",
    "April",
    "Mei",
    "Juni",
    "Juli",
    "Agustus",
    "September",
    "Oktober",
    "November",
    "Desember",
]
HARI_NAMA: list[str] = [
    "Senin",
    "Selasa",
    "Rabu",
    "Kamis",
    "Jumat",
    "Sabtu",
    "Minggu",
]
PEAK_TARGET_TMA = 138.96
VERSI_AWAL: dict[str, float] = {
    "p_target": 0.012,
    "median_maks": 138.16,
    "p95_maks": 138.74,
    "cakupan": 86.1,
    "se_offset": 0.17,
    "L": 90.0,
    "rmse": 1.535,
    "mae": 1.222,
    "mape": 0.924,
}
DEFAULT_N_SIMULATIONS = 3000
N_SIM_BACKTEST = 1000
N_DRAW = 30
LGRID: list[int] = [30, 60, 90, 120, 180]
DEFAULT_SEED = 2026
TRAIN_END_BACKTEST = "2023-12-31"
TEST_START_BACKTEST = "2024-01-01"
K_RANGE = range(2, 9)
JENDELA_MUSIM = 20
JENDELA_MODUS = 7
MIN_RECOMMENDED_ROWS = 100
SMALL_DATASET_WARNING = (
    "WARNING: Very small dataset detected. Forecast accuracy is highly limited."
)

PARQUET_CONTENT_TYPE = "application/octet-stream"
EXCEL_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
)
DOCX_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)
PNG_CONTENT_TYPE = "image/png"

YearMonthPayload = Mapping[Union[str, int], Mapping[str, float]]
ManualTmaJsonPayload = Mapping[str, object]


class AccuracyMetrics(TypedDict):
    RMSE_m: float
    MAE_m: float
    MAPE_pct: float
    n_observasi: int


class TmaEvaluationMetrics(TypedDict):
    RMSE_m: float
    MAE_m: float
    MAPE_pct: float
    n_observasi: int
    PICP_pct: float


class Geser0600Result(TypedDict):
    jenis: str
    nilai: int
    mae0: float
    mae: float
    korr0: float
    korr: float
    mae_lag_hari_terbaik: float
    lag_hari_terbaik: int


class HarmonisasiParams(TypedDict):
    patahan: Optional[str]
    loncatan_bulanan: float
    geser_0600: Geser0600Result
    offset_datum: float
    se_offset_bulanan: float
    offset_se_bootstrap: float
    offset_ci95: list[float]
    n_bulan_offset: int
    draws: Optional[npt.NDArray[np.float64]]


class HarmonicFit(TypedDict):
    K: int
    beta: npt.NDArray[np.float64]
    bic: float


class EnsembleResult(TypedDict):
    paths: npt.NDArray[np.float64]
    g: pd.DataFrame
    train: pd.DataFrame
    fit: HarmonicFit
    R: pd.DataFrame
    L: int
    L_acf: int


class BacktestExampleRow(TypedDict):
    tanggal: str
    aktual: float
    prediksi: float


class BacktestResult(TypedDict):
    periode_latih: str
    periode_uji: str
    L_blok: int
    K_harmonik: int
    n_sim: int
    model_per_pembacaan: AccuracyMetrics
    model_harian: AccuracyMetrics
    model_bulanan: AccuracyMetrics
    baseline_per_pembacaan: AccuracyMetrics
    baseline_bulanan: AccuracyMetrics
    cakupan_interval_90: float
    skor_interval: float
    contoh_metrik: list[BacktestExampleRow]


class PilihLRow(TypedDict):
    L: int
    cakupan: float
    skor: float
    rmse: float
    ks: float
    p_ks: float
    median_maks_tahunan: float


class FoldResult(TypedDict):
    latih_s_d: str
    uji: str
    RMSE: float
    MAE: float
    MAPE: float
    rmse_pembanding: float
    cakupan: float
    skor: float


class SensitivityRow(TypedDict):
    p_target: float
    median_maks: float
    p95_maks: float


class PeakYearSummary(TypedDict):
    tahun: int
    bulan_modus: int
    p_bulan_modus: float
    tanggal_modus: str
    jam_modus: str
    median_maks: float
    p05_maks: float
    p95_maks: float
    p_ge_target: float


class PeakMaxStats(TypedDict):
    rata: float
    median: float
    p05: float
    p95: float
    maks: float


class PeakAnalysisResult(TypedDict):
    hist_bulan: list[float]
    bulan_modus: int
    p_bulan_modus: float
    bulan_modus_nama: str
    tanggal_modus_hari: int
    tanggal_modus_bulan: str
    slot_prob: list[float]
    jam_modus: str
    prob_tahun: dict[int, float]
    tahun_modus: int
    tanggal_prediksi: str
    hari_prediksi: str
    nilai_maks: PeakMaxStats
    prob_ambang: dict[str, float]
    per_tahun: list[PeakYearSummary]
    hist_bulan_tahunan: list[float]
    kondisional: dict[str, object]
    vmax: npt.NDArray[np.float64]
    hari_idx: npt.NDArray[np.int64]
    slot_idx: npt.NDArray[np.int64]
    mod_doy_bln: int


class GumbelResult(TypedDict):
    n: int
    mu: float
    sigma: float
    p_tahunan: float
    periode_ulang: Optional[float]
    p_5tahun: float
    ci95_5tahun: list[float]


class McConvergenceRow(TypedDict):
    B: int
    p: float


class McErrorResult(TypedDict):
    B: int
    k: int
    p: float
    se: float
    wilson: list[float]
    konvergensi: list[McConvergenceRow]


class ContohManualPath(TypedDict):
    mulai_blok: list[str]
    resid: list[float]
    y: list[float]
    maks: float
    hari_maks: int


class ContohManualResult(TypedDict):
    tanggal: list[str]
    c: list[float]
    lintasan: list[ContohManualPath]
    ambang: float
    rata_maks: float
    p_hat: float
    Lb: int


class RepresentativePeak(TypedDict):
    tanggal: str
    jam: str
    nilai: float


class SpikeDetectionRow(TypedDict):
    tanggal: str
    jam: str
    nilai: float
    median_sekitar: float
    selisih: float


class HistoricalPeakRow(TypedDict):
    tahun: int
    tanggal: str
    jam: str
    nilai: float
    bulan: int


def hitung_metrik_akurasi(
    y_true: npt.NDArray[np.float64],
    y_pred: npt.NDArray[np.float64],
) -> AccuracyMetrics:
    """Compute RMSE (m), MAE (m), and MAPE (%) for TMA time-series predictions."""
    y_true_arr = np.asarray(y_true, dtype=float)
    y_pred_arr = np.asarray(y_pred, dtype=float)

    valid_mask = ~np.isnan(y_true_arr) & ~np.isnan(y_pred_arr)
    y_t = y_true_arr[valid_mask]
    y_p = y_pred_arr[valid_mask]

    if len(y_t) == 0:
        raise ValueError("Tidak ada pasangan data valid (non-NaN) untuk dihitung.")

    error = y_t - y_p
    mae = float(np.mean(np.abs(error)))
    rmse = float(np.sqrt(np.mean(error**2)))

    nonzero_mask = y_t != 0
    mape = (
        float(np.mean(np.abs(error[nonzero_mask] / y_t[nonzero_mask])) * 100.0)
        if bool(np.any(nonzero_mask))
        else 0.0
    )

    return {
        "RMSE_m": rmse,
        "MAE_m": mae,
        "MAPE_pct": mape,
        "n_observasi": int(len(y_t)),
    }


def hitung_cakupan_interval(
    y_true: npt.NDArray[np.float64],
    p5: npt.NDArray[np.float64],
    p95: npt.NDArray[np.float64],
) -> float:
    """Compute percentage of actual observations inside the [P5, P95] interval."""
    y_true_arr = np.asarray(y_true, dtype=float)
    p5_arr = np.asarray(p5, dtype=float)
    p95_arr = np.asarray(p95, dtype=float)

    mask = ~np.isnan(y_true_arr) & ~np.isnan(p5_arr) & ~np.isnan(p95_arr)
    if not bool(np.any(mask)):
        return 0.0
    dalam_interval = (y_true_arr[mask] >= p5_arr[mask]) & (
        y_true_arr[mask] <= p95_arr[mask]
    )
    return float(np.mean(dalam_interval) * 100.0)


def evaluate_historical_accuracy(
    hist_df: pd.DataFrame,
    df_future: pd.DataFrame,
) -> TmaEvaluationMetrics:
    """Compare historical TMA actuals (`TMA_Absolut`) against simulated predictions.

    Always evaluates all `len(hist_df)` observations (`n_observasi == len(hist_df)`).
    Uses calendar-matched `TMA_Mean` (falling back to monthly/overall simulated mean
    for unmatched slots). For tiny datasets where slot-level mean collapses to `y_true`,
    falls back to the representative simulation trajectory (`TMA_Prediksi`) or overall
    simulated mean so error metrics are never spuriously zero.
    """
    val_col = "TMA_Absolut" if "TMA_Absolut" in hist_df.columns else "TMA (m)"
    pred_by_slot = (
        df_future.groupby(["Bulan", "Hari", "Waktu_clean"], as_index=False)
        .agg(
            pred_mean=("TMA_Mean", "mean"),
            pred_rep=("TMA_Prediksi", "first"),
            pred_p05=("TMA_P05", "mean"),
            pred_p95=("TMA_P95", "mean"),
        )
    )
    pred_by_month = (
        df_future.groupby("Bulan", as_index=False)
        .agg(
            month_mean=("TMA_Mean", "mean"),
            month_rep=("TMA_Prediksi", "mean"),
            month_p05=("TMA_P05", "mean"),
            month_p95=("TMA_P95", "mean"),
        )
    )

    merged = hist_df.merge(
        pred_by_slot,
        on=["Bulan", "Hari", "Waktu_clean"],
        how="left",
    ).merge(pred_by_month, on="Bulan", how="left")

    overall_mean = float(df_future["TMA_Mean"].mean())
    overall_p05 = float(df_future["TMA_P05"].mean())
    overall_p95 = float(df_future["TMA_P95"].mean())

    y_true = np.asarray(merged[val_col].values, dtype=float)
    y_pred = np.asarray(
        merged["pred_mean"]
        .fillna(merged["month_mean"])
        .fillna(overall_mean)
        .values,
        dtype=float,
    )
    p5 = np.asarray(
        merged["pred_p05"]
        .fillna(merged["month_p05"])
        .fillna(overall_p05)
        .values,
        dtype=float,
    )
    p95 = np.asarray(
        merged["pred_p95"]
        .fillna(merged["month_p95"])
        .fillna(overall_p95)
        .values,
        dtype=float,
    )

    # Guard against tiny datasets where 1-item pools collapse slot-mean onto y_true
    if np.allclose(y_true, y_pred, atol=1e-6):
        y_pred_rep = np.asarray(
            merged["pred_rep"]
            .fillna(merged["month_rep"])
            .fillna(overall_mean)
            .values,
            dtype=float,
        )
        if not np.allclose(y_true, y_pred_rep, atol=1e-6):
            y_pred = y_pred_rep
        else:
            y_pred = np.full_like(y_true, overall_mean)

    acc = hitung_metrik_akurasi(y_true, y_pred)
    picp = hitung_cakupan_interval(y_true, p5, p95)
    return {
        "RMSE_m": acc["RMSE_m"],
        "MAE_m": acc["MAE_m"],
        "MAPE_pct": acc["MAPE_pct"],
        "n_observasi": int(len(hist_df)),
        "PICP_pct": picp,
    }


def parse_manual_tma_json(
    payload: Union[ManualTmaJsonPayload, YearMonthPayload],
) -> pd.DataFrame:
    """Convert API manual JSON (`{"data": {"2021": {"1": 136.1, ...}}}` or flat year map)
    into the historical TMA DataFrame expected by `prepare_historical_tma`.
    """
    raw_years: object = payload["data"] if "data" in payload else payload
    if not isinstance(raw_years, Mapping):
        raise ValueError("Manual TMA JSON payload must map years to month values.")

    rows: list[dict[str, object]] = []
    for year_key, month_map in raw_years.items():
        if not isinstance(month_map, Mapping):
            continue
        tahun = int(year_key)
        for month_key, value in month_map.items():
            key_upper = str(month_key).strip().upper()
            if key_upper not in BULAN_MAP:
                raise ValueError(
                    f"Invalid month key {month_key!r}: cannot map to month 1-12."
                )
            bulan_nama = INV_BULAN_MAP[BULAN_MAP[key_upper]]

            rows.append(
                {
                    "Tahun": tahun,
                    "Bulan_Nama": bulan_nama,
                    "Hari": 1,
                    "Waktu": "06:00",
                    "TMA (m)": float(value),
                }
            )

    if not rows:
        raise ValueError("Manual TMA JSON payload contained no observations.")

    return pd.DataFrame(rows)


def _build_daily_grid(
    df: pd.DataFrame,
    value_col: str = "TMA (m)",
) -> pd.DataFrame:
    """Pivot historical TMA rows into a continuous daily grid with columns SLOTS."""
    tgl = pd.to_datetime(
        dict(year=df["Tahun"], month=df["Bulan"], day=df["Hari"])
    )
    waktu_col = "Waktu_clean" if "Waktu_clean" in df.columns else "Waktu"
    work = pd.DataFrame(
        {
            "tgl": tgl,
            "Waktu": df[waktu_col].astype(str).str.strip().str[:5],
            "TMA": pd.to_numeric(df[value_col], errors="coerce").astype(float),
        }
    )
    grid = (
        work.pivot_table(
            index="tgl", columns="Waktu", values="TMA", aggfunc="mean"
        )
        .reindex(columns=SLOTS)
    )
    if grid.empty:
        return grid
    full_range = pd.date_range(grid.index.min(), grid.index.max(), freq="D")
    return grid.reindex(full_range)


def _deteksi_patahan(
    grid: pd.DataFrame,
    train_end: pd.Timestamp,
) -> tuple[Optional[pd.Timestamp], float]:
    """Detect the largest monthly mean jump (datum break) up to `train_end`."""
    sub = grid.loc[:train_end]
    if sub.empty:
        return None, 0.0
    dm = sub.mean(axis=1).resample("MS").mean()
    diff_abs = dm.diff().abs().dropna()
    if len(diff_abs) < 3:
        return None, 0.0
    top = diff_abs.sort_values(ascending=False)
    first_val = float(top.iloc[0])
    second_val = float(top.iloc[1])
    if first_val > 20.0 and first_val > 5.0 * second_val:
        return pd.Timestamp(diff_abs.idxmax()), first_val
    return None, first_val


def _geser_kalender(series: pd.Series, bulan: int = 1) -> pd.Series:
    """Shift non-NaN values at date t to the same day in t + `bulan` calendar months."""
    xd = series.dropna()
    if xd.empty:
        return series.copy()
    shifted_idx = pd.DatetimeIndex(xd.index) + pd.DateOffset(months=bulan)
    sft = pd.Series(xd.to_numpy(dtype=float), index=shifted_idx)
    sft = sft[~sft.index.duplicated(keep="first")]
    return sft.reindex(series.index)


def _deteksi_geser_0600(
    grid: pd.DataFrame,
    ref_end: pd.Timestamp,
    max_lag: int = 60,
) -> Geser0600Result:
    """Test if the 06:00 slot is shifted relative to 12:00/18:00 by a day lag or +1 calendar month."""
    default_res: Geser0600Result = {
        "jenis": "tidak",
        "nilai": 0,
        "mae0": 0.0,
        "mae": 0.0,
        "korr0": 0.0,
        "korr": 0.0,
        "mae_lag_hari_terbaik": 0.0,
        "lag_hari_terbaik": 0,
    }
    sub = grid.loc[:ref_end]
    if sub.empty or "06:00" not in sub.columns:
        return default_res

    a = sub["06:00"]
    b = sub[["12:00", "18:00"]].mean(axis=1)
    if a.dropna().empty or b.dropna().empty:
        return default_res

    mae_map: dict[int, float] = {}
    for k in range(0, max_lag + 1):
        val = (a - b.shift(-k)).abs().mean()
        if pd.notna(val):
            mae_map[k] = float(val)

    if 0 not in mae_map or mae_map[0] <= 0.0:
        return default_res

    k_best = min(mae_map, key=lambda k: mae_map[k])
    sc = _geser_kalender(a, 1)
    mae_kal_raw = (sc - b).abs().mean()
    mae_kal = float(mae_kal_raw) if pd.notna(mae_kal_raw) else float("inf")
    korr0_raw = a.corr(b)
    korr0 = float(korr0_raw) if pd.notna(korr0_raw) else 0.0

    if mae_kal <= mae_map[k_best] and mae_kal < 0.5 * mae_map[0]:
        korr_kal_raw = sc.corr(b)
        return {
            "jenis": "bulan",
            "nilai": 1,
            "mae0": mae_map[0],
            "mae": mae_kal,
            "korr0": korr0,
            "korr": float(korr_kal_raw) if pd.notna(korr_kal_raw) else 0.0,
            "mae_lag_hari_terbaik": mae_map[k_best],
            "lag_hari_terbaik": int(k_best),
        }
    if k_best > 0 and mae_map[k_best] < 0.5 * mae_map[0]:
        korr_lag_raw = a.corr(b.shift(-k_best))
        return {
            "jenis": "hari",
            "nilai": int(k_best),
            "mae0": mae_map[0],
            "mae": mae_map[k_best],
            "korr0": korr0,
            "korr": float(korr_lag_raw) if pd.notna(korr_lag_raw) else 0.0,
            "mae_lag_hari_terbaik": mae_map[k_best],
            "lag_hari_terbaik": int(k_best),
        }
    return {
        "jenis": "tidak",
        "nilai": 0,
        "mae0": mae_map[0],
        "mae": mae_map[0],
        "korr0": korr0,
        "korr": korr0,
        "mae_lag_hari_terbaik": mae_map[k_best],
        "lag_hari_terbaik": int(k_best),
    }


def _siapkan_data(
    grid: pd.DataFrame,
    train_end: pd.Timestamp,
    seed: int = DEFAULT_SEED,
) -> tuple[pd.DataFrame, HarmonisasiParams]:
    """Harmonize grid using parameters estimated strictly from data <= `train_end`."""
    brk, loncat = _deteksi_patahan(grid, train_end)
    ref_end = (
        train_end
        if brk is None
        else min(pd.Timestamp(train_end), brk - pd.Timedelta(days=1))
    )
    geser = _deteksi_geser_0600(grid, ref_end)

    g = grid.copy()
    if geser["jenis"] == "bulan":
        g["06:00"] = _geser_kalender(g["06:00"], geser["nilai"])
    elif geser["jenis"] == "hari":
        g["06:00"] = g["06:00"].shift(geser["nilai"])

    offset = 0.0
    se_offset = 0.0
    n_bulan = 0
    draws: Optional[npt.NDArray[np.float64]] = None
    boot_se = 0.0
    boot_ci: list[float] = [0.0, 0.0]

    if brk is not None:
        dm = g.mean(axis=1)
        pre = dm.loc[: brk - pd.Timedelta(days=1)]
        post = dm.loc[brk:train_end]
        pre_idx = pd.DatetimeIndex(pre.index)
        post_idx = pd.DatetimeIndex(post.index)
        mp = pre.groupby(pre_idx.month).mean()
        mq = post.groupby(post_idx.month).mean()
        bersama = mp.index.intersection(mq.index)
        selisih = mp.loc[bersama] - mq.loc[bersama]
        n_bulan = int(len(bersama))
        if n_bulan > 0:
            offset = float(selisih.mean())
        if n_bulan > 1:
            se_offset = float(selisih.std(ddof=1) / np.sqrt(n_bulan))
        if brk.month == 1 and brk.day == 1:
            dtr = dm.loc[:train_end]
            dtr_idx = pd.DatetimeIndex(dtr.index)
            ym = dtr.groupby([dtr_idx.year, dtr_idx.month]).mean().unstack()
            yp = [int(y) for y in ym.index if int(y) < brk.year]
            yq = [int(y) for y in ym.index if int(y) >= brk.year]
            if yp and yq:
                rng_o = np.random.default_rng(seed + 99)
                d_arr = np.empty(2000, dtype=float)
                for b_idx in range(2000):
                    a_mean = ym.loc[rng_o.choice(yp, len(yp))].mean()
                    b_mean = ym.loc[rng_o.choice(yq, len(yq))].mean()
                    d_arr[b_idx] = float((a_mean - b_mean).mean())
                draws = d_arr - float(d_arr.mean()) + offset
                boot_se = float(draws.std(ddof=1))
                boot_ci = [
                    float(np.quantile(draws, 0.025)),
                    float(np.quantile(draws, 0.975)),
                ]
        g.loc[brk:] = g.loc[brk:] + offset

    params: HarmonisasiParams = {
        "patahan": None if brk is None else str(brk.date()),
        "loncatan_bulanan": loncat,
        "geser_0600": geser,
        "offset_datum": offset,
        "se_offset_bulanan": se_offset,
        "offset_se_bootstrap": boot_se,
        "offset_ci95": boot_ci,
        "n_bulan_offset": n_bulan,
        "draws": draws,
    }
    return g, params


def _bersihkan_spike(
    g: pd.DataFrame,
    batas: float = 0.5,
    tetangga: float = 0.3,
) -> tuple[pd.DataFrame, list[dict[str, object]]]:
    """Replace only isolated single-day spikes (> `batas` from 7-day median with normal neighbors)."""
    gc = g.copy()
    ganti: list[dict[str, object]] = []
    for sl in SLOTS:
        if sl not in g.columns:
            continue
        x = g[sl]
        med = x.rolling(7, center=True, min_periods=4).median()
        dev = x - med
        bad = (
            (dev.abs() > batas)
            & (dev.shift(1).abs() < tetangga)
            & (dev.shift(-1).abs() < tetangga)
        )
        bad = bad.fillna(False)
        for t in x.index[bad]:
            ganti.append(
                {
                    "tanggal": str(pd.Timestamp(t).date()),
                    "jam": sl,
                    "nilai_asli": float(x.loc[t]),
                    "diganti_dengan": float(med.loc[t]),
                }
            )
        gc.loc[bad, sl] = med[bad]
    return gc, ganti


def _desain(dates: pd.DatetimeIndex, k_harm: int) -> npt.NDArray[np.float64]:
    """Build harmonic Fourier design matrix with `k_harm` sin/cos pairs."""
    t = 2.0 * np.pi * (dates.dayofyear.to_numpy(dtype=float) - 1.0) / 365.25
    cols: list[npt.NDArray[np.float64]] = [np.ones(len(dates), dtype=float)]
    for k in range(1, k_harm + 1):
        cols.append(np.sin(k * t))
        cols.append(np.cos(k * t))
    return np.column_stack(cols)


def _stack_harmonic(
    g: pd.DataFrame,
    k_harm: int,
) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.float64]]:
    """Stack design matrix with slot dummies (12:00, 18:00) and non-NaN targets."""
    x_parts: list[npt.NDArray[np.float64]] = []
    y_parts: list[npt.NDArray[np.float64]] = []
    idx = pd.DatetimeIndex(g.index)
    xd = _desain(idx, k_harm)
    for j, s in enumerate(SLOTS):
        dummy = np.zeros((len(g), 2), dtype=float)
        if j > 0:
            dummy[:, j - 1] = 1.0
        x_parts.append(np.column_stack([xd, dummy]))
        y_parts.append(g[s].to_numpy(dtype=float))
    x_all = np.vstack(x_parts)
    y_all = np.concatenate(y_parts)
    mask = ~np.isnan(y_all)
    return x_all[mask], y_all[mask]


def _fit_musiman(
    g: pd.DataFrame,
    k_tetap: Optional[int] = None,
) -> HarmonicFit:
    """Fit harmonic seasonal regression + slot effects, selecting K by BIC."""
    n_valid = int(np.sum(~np.isnan(g[SLOTS].to_numpy(dtype=float))))
    if k_tetap is not None:
        k_candidates = [k_tetap]
    else:
        k_candidates = [k for k in K_RANGE if (1 + 2 * k + 2) < n_valid]
        if not k_candidates:
            k_candidates = [1] if 5 < n_valid else [0]

    best: Optional[HarmonicFit] = None
    for k_harm in k_candidates:
        x_mat, y_vec = _stack_harmonic(g, k_harm)
        beta, *_ = np.linalg.lstsq(x_mat, y_vec, rcond=None)
        rss = float(np.sum((y_vec - x_mat @ beta) ** 2))
        n_obs = len(y_vec)
        n_params = x_mat.shape[1]
        mse = max(rss / max(n_obs, 1), 1e-12)
        bic = float(n_obs * np.log(mse) + n_params * np.log(max(n_obs, 1)))
        if best is None or bic < best["bic"]:
            best = {
                "K": int(k_harm),
                "beta": np.asarray(beta, dtype=float),
                "bic": bic,
            }

    if best is None:
        raise ValueError("Cannot fit seasonal harmonic model on empty grid.")
    return best


def _prediksi_musiman(
    fit: HarmonicFit,
    dates: pd.DatetimeIndex,
) -> npt.NDArray[np.float64]:
    """Predict harmonic seasonal component for all 3 slots over `dates`."""
    k_harm = fit["K"]
    beta = fit["beta"]
    xd = _desain(dates, k_harm)
    out = np.zeros((len(dates), 3), dtype=float)
    for j in range(3):
        dummy = np.zeros((len(dates), 2), dtype=float)
        if j > 0:
            dummy[:, j - 1] = 1.0
        out[:, j] = np.column_stack([xd, dummy]) @ beta
    return out


def _residual_grid(g: pd.DataFrame, fit: HarmonicFit) -> pd.DataFrame:
    """Compute interpolated residual grid (observed - seasonal harmonic fit)."""
    idx = pd.DatetimeIndex(g.index)
    clim = pd.DataFrame(_prediksi_musiman(fit, idx), index=g.index, columns=SLOTS)
    r_grid = g[SLOTS] - clim
    return r_grid.interpolate(limit_direction="both").fillna(0.0)


def _panjang_blok(
    r_grid: pd.DataFrame,
    lo: int = 30,
    hi: int = 90,
) -> tuple[int, npt.NDArray[np.float64]]:
    """Estimate block length L from residual autocorrelation decay below 1/e."""
    r = r_grid.mean(axis=1).to_numpy(dtype=float)
    n = len(r)
    if n <= 1:
        return 1, np.ones(1, dtype=float)
    r = r - float(np.mean(r))
    f = np.fft.rfft(r, 2 * n)
    ac_full = np.fft.irfft(f * np.conj(f))
    max_lag = min(300, len(ac_full))
    ac = np.asarray(ac_full[:max_lag], dtype=float)
    if ac[0] <= 0.0:
        return min(lo, n), np.ones(max_lag, dtype=float)
    ac = ac / ac[0]
    idx = np.where(ac < 1.0 / np.e)[0]
    block_len = int(idx[0]) if len(idx) > 0 else hi
    clamped = int(min(max(block_len, lo), hi))
    return int(min(clamped, n)), ac


def _simulasi(
    r_grid: pd.DataFrame,
    tgl_hist: pd.DatetimeIndex,
    tgl_f: pd.DatetimeIndex,
    clim_f: npt.NDArray[np.float64],
    n_sim: int,
    block_len: int,
    rng: np.random.Generator,
    n_fase: int = 9,
) -> npt.NDArray[np.float64]:
    """Seasonal moving-block bootstrap with randomized phase across trajectories."""
    rv = r_grid[SLOTS].to_numpy(dtype=np.float32)
    nd = len(rv)
    n_days = len(tgl_f)
    eff_len = max(1, min(int(block_len), nd))
    nb = int(np.ceil(n_days / eff_len))
    doy_h = tgl_hist.dayofyear.to_numpy(dtype=int)
    start_valid = np.arange(0, nd - eff_len + 1)
    fase = np.unique(np.linspace(0, eff_len - 1, n_fase).astype(int))
    jumlah = [len(x) for x in np.array_split(np.arange(n_sim), len(fase))]
    hasil: list[npt.NDArray[np.float32]] = []
    block_offsets = np.arange(eff_len)[None, :]

    for sft, m in zip(fase, jumlah):
        if m == 0:
            continue
        full = np.empty((m, (nb + 1) * eff_len, 3), dtype=np.float32)
        for j in range(nb + 1):
            tgl_target = tgl_f[0] + pd.Timedelta(days=int(j * eff_len - int(sft)))
            dd = np.abs(doy_h[start_valid] - tgl_target.dayofyear)
            dd = np.minimum(dd, 365 - dd)
            cand = start_valid[dd <= JENDELA_MUSIM]
            if len(cand) < 10:
                cand = start_valid
            st = rng.choice(cand, size=m, replace=True)
            full[:, j * eff_len : (j + 1) * eff_len, :] = rv[
                st[:, None] + block_offsets
            ]
        hasil.append(full[:, int(sft) : int(sft) + n_days, :])

    paths = np.concatenate(hasil, axis=0)
    return (paths + clim_f[None, :, :].astype(np.float32)).astype(np.float64)


def _ensemble(
    g_h: pd.DataFrame,
    prm: HarmonisasiParams,
    bersih: bool,
    train_end: pd.Timestamp,
    tgl_f: pd.DatetimeIndex,
    n_sim: int,
    block_len: Optional[int],
    rng: np.random.Generator,
) -> EnsembleResult:
    """Hierarchical Monte Carlo ensemble: datum offset uncertainty + seasonal block bootstrap."""
    g = _bersihkan_spike(g_h)[0] if bersih else g_h
    train = g.loc[:train_end]
    fit = _fit_musiman(train)
    r_grid = _residual_grid(train, fit)
    l_acf, _ = _panjang_blok(r_grid)
    lp = max(1, min(int(block_len), len(train))) if block_len is not None else l_acf
    draws = prm["draws"]
    brk = prm["patahan"]
    train_idx = pd.DatetimeIndex(train.index)

    if draws is None or brk is None:
        paths = _simulasi(
            r_grid,
            train_idx,
            tgl_f,
            _prediksi_musiman(fit, tgl_f),
            n_sim,
            lp,
            rng,
        )
    else:
        nd = int(min(N_DRAW, max(3, n_sim // 10)))
        ds = np.quantile(draws, (np.arange(nd) + 0.5) / nd)
        jumlah = [len(x) for x in np.array_split(np.arange(n_sim), nd)]
        out: list[npt.NDArray[np.float64]] = []
        for d_val, m in zip(ds, jumlah):
            if m == 0:
                continue
            gd = train.copy()
            gd.loc[brk:] = gd.loc[brk:] + (float(d_val) - prm["offset_datum"])
            f_d = _fit_musiman(gd, fit["K"])
            r_d = _residual_grid(gd, f_d)
            out.append(
                _simulasi(
                    r_d,
                    pd.DatetimeIndex(gd.index),
                    tgl_f,
                    _prediksi_musiman(f_d, tgl_f),
                    m,
                    lp,
                    rng,
                )
            )
        paths = np.concatenate(out, axis=0)

    return {
        "paths": paths,
        "g": g,
        "train": train,
        "fit": fit,
        "R": r_grid,
        "L": lp,
        "L_acf": l_acf,
    }


def _skor_interval(
    y: npt.NDArray[np.float64],
    lo: npt.NDArray[np.float64],
    up: npt.NDArray[np.float64],
    alpha: float = 0.1,
) -> float:
    """Gneiting & Raftery (2007) interval score (lower is better)."""
    mask = ~np.isnan(y) & ~np.isnan(lo) & ~np.isnan(up)
    if not bool(np.any(mask)):
        return 0.0
    yv = y[mask]
    lov = lo[mask]
    upv = up[mask]
    pen = (
        (upv - lov)
        + (2.0 / alpha) * np.where(yv < lov, lov - yv, 0.0)
        + (2.0 / alpha) * np.where(yv > upv, yv - upv, 0.0)
    )
    return float(np.mean(pen))


def _safe_metrik(
    y_true: npt.NDArray[np.float64],
    y_pred: npt.NDArray[np.float64],
) -> AccuracyMetrics:
    """Compute accuracy metrics safely, returning zeros if no valid pairs exist."""
    y_t = np.asarray(y_true, dtype=float)
    y_p = np.asarray(y_pred, dtype=float)
    valid_mask = ~np.isnan(y_t) & ~np.isnan(y_p)
    if not bool(np.any(valid_mask)):
        return {"RMSE_m": 0.0, "MAE_m": 0.0, "MAPE_pct": 0.0, "n_observasi": 0}
    return hitung_metrik_akurasi(y_t, y_p)


def _deteksi_spike(grid: pd.DataFrame, batas: float = 0.5) -> list[SpikeDetectionRow]:
    """Detect points deviating more than `batas` (m) from the 7-day rolling median."""
    out: list[SpikeDetectionRow] = []
    for s in SLOTS:
        x = grid[s]
        med = x.rolling(7, center=True, min_periods=4).median()
        dev = x - med
        flagged = dev[dev.abs() > batas]
        for t, v in flagged.items():
            t_ts = pd.Timestamp(t)
            out.append(
                {
                    "tanggal": str(t_ts.date()),
                    "jam": s,
                    "nilai": float(x.loc[t_ts]),
                    "median_sekitar": float(med.loc[t_ts]),
                    "selisih": float(v),
                }
            )
    return sorted(out, key=lambda r: -abs(r["selisih"]))


def _puncak_historis(g: pd.DataFrame) -> list[HistoricalPeakRow]:
    """Extract observed annual peak water levels from daily grid."""
    out: list[HistoricalPeakRow] = []
    idx = pd.DatetimeIndex(g.index)
    for yr in sorted({int(y) for y in idx.year.tolist()}):
        sub = g.loc[str(yr)]
        stacked = sub.stack()
        if stacked.empty:
            continue
        max_key = stacked.idxmax()
        t_val = pd.Timestamp(max_key[0])
        slot_val = str(max_key[1])
        out.append(
            {
                "tahun": yr,
                "tanggal": str(t_val.date()),
                "jam": slot_val,
                "nilai": float(stacked.max()),
                "bulan": int(t_val.month),
            }
        )
    return out


def _backtest(
    raw_grid: pd.DataFrame,
    seed: int,
    bersih: bool,
    train_end: str,
    test_start: str,
    test_end: str,
    block_len: Optional[int] = None,
    n_sim: int = N_SIM_BACKTEST,
    base_seed: Optional[int] = None,
) -> BacktestResult:
    """Out-of-sample backtest estimating harmonization strictly on <= `train_end`."""
    rng = np.random.default_rng(seed)
    train_ts = pd.Timestamp(train_end)
    g_h, prm = _siapkan_data(
        raw_grid, train_ts, seed=base_seed if base_seed is not None else seed
    )
    dates = pd.date_range(test_start, test_end, freq="D")
    ens = _ensemble(g_h, prm, bersih, train_ts, dates, n_sim, block_len, rng)
    paths = ens["paths"]
    g = ens["g"]
    train = ens["train"]
    test = g.loc[dates[0] : dates[-1]].reindex(dates)
    act = test[SLOTS].to_numpy(dtype=float)
    fc = paths.mean(axis=0)
    train_mean = float(np.nanmean(train[SLOTS].to_numpy(dtype=float)))
    base = np.full_like(act, train_mean, dtype=float)
    fc_d = fc.mean(axis=1)
    act_d = np.nanmean(act, axis=1)
    fc_m = pd.Series(fc_d, index=dates).resample("MS").mean()
    act_m = pd.Series(act_d, index=dates).resample("MS").mean()
    q05 = np.quantile(paths, 0.05, axis=0)
    q95 = np.quantile(paths, 0.95, axis=0)
    ok = ~np.isnan(act)
    cover = (
        float(np.mean((act[ok] >= q05[ok]) & (act[ok] <= q95[ok])) * 100.0)
        if bool(np.any(ok))
        else 0.0
    )
    contoh: list[BacktestExampleRow] = []
    if len(dates) > 0:
        sample_start = f"{int(dates[0].year)}-04-15"
        for t in pd.date_range(sample_start, periods=4, freq="D"):
            if t in dates:
                loc_idx = int(dates.get_loc(t))
                if not np.isnan(act_d[loc_idx]):
                    contoh.append(
                        {
                            "tanggal": str(t.date()),
                            "aktual": float(act_d[loc_idx]),
                            "prediksi": float(fc_d[loc_idx]),
                        }
                    )
    return {
        "periode_latih": f"{train.index.min().date()} s.d. {train.index.max().date()}",
        "periode_uji": f"{dates[0].date()} s.d. {dates[-1].date()}",
        "L_blok": ens["L"],
        "K_harmonik": ens["fit"]["K"],
        "n_sim": int(paths.shape[0]),
        "model_per_pembacaan": _safe_metrik(act, fc),
        "model_harian": _safe_metrik(act_d, fc_d),
        "model_bulanan": _safe_metrik(
            act_m.to_numpy(dtype=float), fc_m.to_numpy(dtype=float)
        ),
        "baseline_per_pembacaan": _safe_metrik(act, base),
        "baseline_bulanan": _safe_metrik(
            act_m.to_numpy(dtype=float),
            np.full(len(act_m), train_mean, dtype=float),
        ),
        "cakupan_interval_90": cover,
        "skor_interval": _skor_interval(act, q05, q95),
        "contoh_metrik": contoh,
    }


def _supports_fold(
    raw_grid: pd.DataFrame,
    train_end: str,
    test_start: str,
    test_end: str,
) -> bool:
    """Return True if `raw_grid` has enough observations for the given train/test fold."""
    if raw_grid.empty:
        return False
    train_ts = pd.Timestamp(train_end)
    test_s = pd.Timestamp(test_start)
    test_e = pd.Timestamp(test_end)
    if raw_grid.index.min() >= train_ts or raw_grid.index.max() < test_s:
        return False
    train_obs = int(
        np.sum(~np.isnan(raw_grid.loc[:train_ts][SLOTS].to_numpy(dtype=float)))
    )
    test_obs = int(
        np.sum(~np.isnan(raw_grid.loc[test_s:test_e][SLOTS].to_numpy(dtype=float)))
    )
    return train_obs >= 100 and test_obs >= 10


def _supports_backtest(raw_grid: pd.DataFrame) -> bool:
    """Return True if `raw_grid` has enough observations for the 2023/2024 backtest split."""
    if raw_grid.empty:
        return False
    return _supports_fold(
        raw_grid,
        TRAIN_END_BACKTEST,
        TEST_START_BACKTEST,
        str(pd.Timestamp(raw_grid.index.max()).date()),
    )


def _pilih_panjang_blok_detail(
    raw_grid: pd.DataFrame,
    g_h: pd.DataFrame,
    prm: HarmonisasiParams,
    bersih: bool,
    akhir: pd.Timestamp,
    tgl_f: pd.DatetimeIndex,
    seed: int,
) -> tuple[int, list[PilihLRow]]:
    """Select optimal block length L from LGRID and return the full evaluation table."""
    g_ref = _bersihkan_spike(g_h)[0] if bersih else g_h
    fit_ref = _fit_musiman(g_ref)
    r_ref = _residual_grid(g_ref, fit_ref)
    l_acf, _ = _panjang_blok(r_ref)

    if not _supports_backtest(raw_grid) or len(raw_grid) < max(LGRID):
        return l_acf, []

    hist_peaks = _puncak_historis(g_ref)
    if len(hist_peaks) < 2:
        return l_acf, []

    maks_obs = np.array([float(o["nilai"]) for o in hist_peaks], dtype=float)
    fut_years = sorted({int(y) for y in tgl_f.year.tolist()})
    pilih: list[PilihLRow] = []
    for lc in LGRID:
        bt_res = _backtest(
            raw_grid,
            seed + 10 + lc,
            bersih,
            TRAIN_END_BACKTEST,
            TEST_START_BACKTEST,
            str(akhir.date()),
            block_len=lc,
            n_sim=300,
            base_seed=seed,
        )
        ens_c = _ensemble(
            g_h,
            prm,
            bersih,
            akhir,
            tgl_f,
            600,
            lc,
            np.random.default_rng(seed + 50 + lc),
        )
        paths_c = ens_c["paths"]
        n_c = paths_c.shape[0]
        annual_max_parts = [
            paths_c[:, tgl_f.year == y, :].reshape(n_c, -1).max(axis=1)
            for y in fut_years
        ]
        am = np.concatenate(annual_max_parts)
        ks_res = stats.ks_2samp(maks_obs, am)
        pilih.append(
            {
                "L": int(lc),
                "cakupan": float(bt_res["cakupan_interval_90"]),
                "skor": float(bt_res["skor_interval"]),
                "rmse": float(bt_res["model_per_pembacaan"]["RMSE_m"]),
                "ks": float(ks_res.statistic),
                "p_ks": float(ks_res.pvalue),
                "median_maks_tahunan": float(np.median(am)),
            }
        )

    skor_min = min(d["skor"] for d in pilih)
    kandidat = [d for d in pilih if d["skor"] <= 1.05 * skor_min]
    best_row = min(kandidat, key=lambda d: d["ks"])
    return int(best_row["L"]), pilih


def _pilih_panjang_blok(
    raw_grid: pd.DataFrame,
    g_h: pd.DataFrame,
    prm: HarmonisasiParams,
    bersih: bool,
    akhir: pd.Timestamp,
    tgl_f: pd.DatetimeIndex,
    seed: int,
) -> int:
    """Select optimal block length L from LGRID using interval score and annual-peak KS test."""
    l_pilih, _ = _pilih_panjang_blok_detail(
        raw_grid, g_h, prm, bersih, akhir, tgl_f, seed
    )
    return l_pilih


def _pseudo_doy(dates: pd.DatetimeIndex) -> npt.NDArray[np.int64]:
    """Day-of-year on a 365-day non-leap calendar (29 Feb mapped to 28 Feb)."""
    m = dates.month.to_numpy(dtype=int)
    d = dates.day.to_numpy(dtype=int)
    dim = np.array([31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31], dtype=int)
    d = np.minimum(d, dim[m - 1])
    offsets = np.cumsum(np.r_[0, dim[:-1]])
    return np.asarray(offsets[m - 1] + d, dtype=np.int64)


def _modus_halus(
    doys: npt.NDArray[np.int64],
    w: int = JENDELA_MODUS,
) -> tuple[int, npt.NDArray[np.float64]]:
    """Smoothed circular modal day-of-year using a rolling window of width `w`."""
    h = np.bincount(doys, minlength=366)[1:366].astype(float)
    hs = np.array(
        [
            float(
                np.sum(
                    np.take(h, np.arange(i - w // 2, i + w // 2 + 1), mode="wrap")
                )
            )
            for i in range(365)
        ],
        dtype=float,
    )
    total = float(hs.sum())
    probs = hs / total if total > 0.0 else hs
    return int(np.argmax(hs)) + 1, probs


def _doy_ke_tanggal(doy: int) -> tuple[int, int]:
    """Convert non-leap 1..365 day-of-year to (month, day)."""
    ts = pd.Timestamp(2027, 1, 1) + pd.Timedelta(days=int(doy) - 1)
    return int(ts.month), int(ts.day)


def _ribu(x: int) -> str:
    """Format integer with Indonesian thousand separator (dot)."""
    return f"{int(x):,}".replace(",", ".")


def _analisis_puncak(
    paths: npt.NDArray[np.float64],
    tgl_f: pd.DatetimeIndex,
    target: float = PEAK_TARGET_TMA,
) -> PeakAnalysisResult:
    """Analyze 5-year and annual peak distributions across Monte Carlo trajectories."""
    n = int(paths.shape[0])
    flat = paths.reshape(n, -1)
    am = np.argmax(flat, axis=1)
    hari_idx = (am // 3).astype(np.int64)
    slot_idx = (am % 3).astype(np.int64)
    vmax = np.max(flat, axis=1).astype(np.float64)
    tgl_peak = tgl_f[hari_idx]
    pdoy = _pseudo_doy(tgl_peak)
    bulan = tgl_peak.month.to_numpy(dtype=int)
    hist_bulan = np.bincount(bulan, minlength=13)[1:].astype(float) / float(max(n, 1))
    bln_modus = int(np.argmax(hist_bulan)) + 1
    sel = bulan == bln_modus
    doy_bln = pdoy[sel] if bool(np.any(sel)) else pdoy
    mod_doy_bln, _ = _modus_halus(doy_bln)
    bm, tm = _doy_ke_tanggal(mod_doy_bln)
    slot_prob = np.bincount(slot_idx, minlength=3).astype(float) / float(max(n, 1))

    fut_years = sorted({int(y) for y in tgl_f.year.tolist()})
    thn = tgl_peak.year.to_numpy(dtype=int)
    prob_tahun: dict[int, float] = {
        int(y): float(np.mean(thn == y)) for y in fut_years
    }
    stat: PeakMaxStats = {
        "rata": float(np.mean(vmax)),
        "median": float(np.median(vmax)),
        "p05": float(np.quantile(vmax, 0.05)),
        "p95": float(np.quantile(vmax, 0.95)),
        "maks": float(np.max(vmax)),
    }
    prob_ambang: dict[str, float] = {
        str(t): float(np.mean(vmax >= t)) for t in (target, 138.5, 138.0, 137.5)
    }

    per_tahun: list[PeakYearSummary] = []
    bln_acc = np.zeros(12, dtype=float)
    for y in fut_years:
        m_mask = tgl_f.year == y
        sub = paths[:, m_mask, :].reshape(n, -1)
        a_yr = np.argmax(sub, axis=1)
        d_idx = (a_yr // 3).astype(np.int64)
        s_idx = (a_yr % 3).astype(np.int64)
        tg = tgl_f[m_mask][d_idx]
        pd_yr = _pseudo_doy(tg)
        mdoy_yr, _ = _modus_halus(pd_yr)
        mb_yr, mt_yr = _doy_ke_tanggal(mdoy_yr)
        mv = np.max(sub, axis=1)
        bln_hist = np.bincount(tg.month.to_numpy(dtype=int), minlength=13)[1:].astype(
            float
        ) / float(max(n, 1))
        bln_acc += bln_hist
        per_tahun.append(
            {
                "tahun": int(y),
                "bulan_modus": int(np.argmax(bln_hist)) + 1,
                "p_bulan_modus": float(np.max(bln_hist)),
                "tanggal_modus": f"{mt_yr} {BULAN_PANJANG[mb_yr - 1]}",
                "jam_modus": SLOTS[int(np.argmax(np.bincount(s_idx, minlength=3)))],
                "median_maks": float(np.median(mv)),
                "p05_maks": float(np.quantile(mv, 0.05)),
                "p95_maks": float(np.quantile(mv, 0.95)),
                "p_ge_target": float(np.mean(mv >= target)),
            }
        )

    hit = vmax >= target
    hit_count = int(np.sum(hit))
    kond: dict[str, object] = {"n_lintasan": hit_count}
    if hit_count > 0:
        first_d: list[int] = []
        first_s: list[int] = []
        for idx_i in np.where(hit)[0]:
            fi = int(np.argmax(flat[int(idx_i)] >= target))
            first_d.append(fi // 3)
            first_s.append(fi % 3)
        fd = np.array(first_d, dtype=int)
        fs = np.array(first_s, dtype=int)
        tg_hit = tgl_f[fd]
        kond["hist_bulan"] = (
            np.bincount(tg_hit.month.to_numpy(dtype=int), minlength=13)[1:].astype(
                float
            )
            / float(hit_count)
        ).tolist()
        kond["slot_prob"] = (
            np.bincount(fs, minlength=3).astype(float) / float(hit_count)
        ).tolist()
        if hit_count >= 5:
            md_h, _ = _modus_halus(_pseudo_doy(tg_hit))
            mb_h, mt_h = _doy_ke_tanggal(md_h)
            kond["tanggal_modus"] = f"{mt_h} {BULAN_PANJANG[mb_h - 1]}"

    thn_modus = max(prob_tahun, key=lambda yr: prob_tahun[yr]) if prob_tahun else int(tgl_f[0].year)
    dim_m = int(pd.Timestamp(year=thn_modus, month=bm, day=1).days_in_month)
    tgl_pred = pd.Timestamp(year=thn_modus, month=bm, day=min(tm, dim_m))

    return {
        "hist_bulan": [float(x) for x in hist_bulan.tolist()],
        "bulan_modus": bln_modus,
        "p_bulan_modus": float(np.max(hist_bulan)),
        "bulan_modus_nama": BULAN_PANJANG[bln_modus - 1],
        "tanggal_modus_hari": tm,
        "tanggal_modus_bulan": BULAN_PANJANG[bm - 1],
        "slot_prob": [float(x) for x in slot_prob.tolist()],
        "jam_modus": SLOTS[int(np.argmax(slot_prob))],
        "prob_tahun": prob_tahun,
        "tahun_modus": int(thn_modus),
        "tanggal_prediksi": str(tgl_pred.date()),
        "hari_prediksi": HARI_NAMA[int(tgl_pred.dayofweek)],
        "nilai_maks": stat,
        "prob_ambang": prob_ambang,
        "per_tahun": per_tahun,
        "hist_bulan_tahunan": [
            float(x) for x in (bln_acc / float(max(len(fut_years), 1))).tolist()
        ],
        "kondisional": kond,
        "vmax": vmax,
        "hari_idx": hari_idx,
        "slot_idx": slot_idx,
        "mod_doy_bln": int(mod_doy_bln),
    }


def _pilih_lintasan_representatif_paths(
    paths: npt.NDArray[np.float64],
    tgl_f: pd.DatetimeIndex,
    ap: PeakAnalysisResult,
) -> int:
    """Pick the trajectory from `paths` (N, D, 3) whose peak falls within +/-10 days
    of the smoothed modal peak date and minimizes daily RMSE against the ensemble mean."""
    n = int(paths.shape[0])
    if n <= 1:
        return 0
    pdoy = _pseudo_doy(tgl_f[ap["hari_idx"]])
    dd = np.abs(pdoy - ap["mod_doy_bln"])
    dd = np.minimum(dd, 365 - dd)
    cand = np.where(dd <= 10)[0]
    if len(cand) == 0:
        cand = np.arange(n)
    paths_32 = paths.astype(np.float32)
    dm = np.mean(paths_32, axis=2)
    ens = np.mean(dm, axis=0)
    err = np.sqrt(np.mean((dm[cand] - ens[None, :]) ** 2, axis=1))
    return int(cand[int(np.argmin(err))])


def _cek_gumbel(
    maks: Sequence[float],
    ambang: float,
    n_tahun: int = 5,
    n_boot: int = 2000,
    seed: int = 11,
) -> GumbelResult:
    """Independent extreme-value benchmark: Gumbel distribution on annual maxima."""
    arr = np.asarray(maks, dtype=float)
    if len(arr) < 2 or float(np.std(arr)) <= 1e-12:
        mu_val = float(np.mean(arr)) if len(arr) > 0 else 0.0
        return {
            "n": int(len(arr)),
            "mu": mu_val,
            "sigma": 0.0,
            "p_tahunan": 0.0,
            "periode_ulang": None,
            "p_5tahun": 0.0,
            "ci95_5tahun": [0.0, 0.0],
        }
    loc, sc = stats.gumbel_r.fit(arr)
    loc_f = float(loc)
    sc_f = max(float(sc), 1e-9)
    p1 = float(stats.gumbel_r.sf(ambang, loc_f, sc_f))
    rng = np.random.default_rng(seed)
    pb: list[float] = []
    for _ in range(n_boot):
        b = rng.choice(arr, len(arr))
        if float(np.std(b)) <= 1e-12:
            pb.append(0.0)
            continue
        l_, s_ = stats.gumbel_r.fit(b)
        p_b = float(stats.gumbel_r.sf(ambang, float(l_), max(float(s_), 1e-9)))
        pb.append(1.0 - (1.0 - p_b) ** n_tahun)
    return {
        "n": int(len(arr)),
        "mu": loc_f,
        "sigma": sc_f,
        "p_tahunan": p1,
        "periode_ulang": float(1.0 / p1) if p1 > 0.0 else None,
        "p_5tahun": float(1.0 - (1.0 - p1) ** n_tahun),
        "ci95_5tahun": [float(np.quantile(pb, 0.025)), float(np.quantile(pb, 0.975))],
    }


def _galat_mc(
    vmax: npt.NDArray[np.float64],
    ambang: float,
    rng: np.random.Generator,
) -> McErrorResult:
    """Monte Carlo standard error, 95% Wilson CI, and convergence table."""
    b_total = int(len(vmax))
    k = int(np.sum(vmax >= ambang))
    p = float(k) / float(max(b_total, 1))
    se = float(np.sqrt(p * (1.0 - p) / float(max(b_total, 1))))
    z = 1.96
    denom = 1.0 + z * z / float(max(b_total, 1))
    pusat = (p + z * z / (2.0 * float(max(b_total, 1)))) / denom
    lebar = (
        z
        * float(
            np.sqrt(
                p * (1.0 - p) / float(max(b_total, 1))
                + z * z / (4.0 * float(max(b_total, 1)) ** 2)
            )
        )
        / denom
    )
    perm = rng.permutation(b_total)
    checkpoints = sorted({n_c for n_c in (500, 1000, 2000, b_total) if 0 < n_c <= b_total})
    konv: list[McConvergenceRow] = [
        {"B": int(n_c), "p": float(np.mean(vmax[perm[:n_c]] >= ambang))}
        for n_c in checkpoints
    ]
    return {
        "B": b_total,
        "k": k,
        "p": p,
        "se": se,
        "wilson": [float(pusat - lebar), float(pusat + lebar)],
        "konvergensi": konv,
    }


def _contoh_manual(
    ens: EnsembleResult,
    start_year: int = 2026,
    seed: int = 7,
    n: int = 4,
    lb: int = 3,
    hari: int = 6,
    ambang: float = 136.5,
) -> ContohManualResult:
    """Miniature bootstrap illustration: 4 trajectories x 6 days (15-20 April, 06:00), 3-day blocks."""
    rng = np.random.default_rng(seed)
    r_grid = ens["R"]
    train = ens["train"]
    fit = ens["fit"]
    dts = pd.date_range(f"{start_year}-04-15", periods=hari, freq="D")
    c_vals = _prediksi_musiman(fit, dts)[:, 0]
    r06 = r_grid["06:00"].to_numpy(dtype=float)
    doy_h = pd.DatetimeIndex(train.index).dayofyear.to_numpy(dtype=int)
    eff_lb = max(1, min(lb, len(r06)))
    valid = np.arange(0, max(1, len(r06) - eff_lb + 1))
    lint: list[ContohManualPath] = []
    n_blocks = max(1, hari // eff_lb)
    for _ in range(n):
        ys: list[float] = []
        starts: list[str] = []
        for j in range(n_blocks):
            tg = dts[min(j * eff_lb, len(dts) - 1)]
            dd = np.abs(doy_h[valid] - tg.dayofyear)
            dd = np.minimum(dd, 365 - dd)
            cand = valid[dd <= JENDELA_MUSIM]
            if len(cand) == 0:
                cand = valid
            st = int(rng.choice(cand))
            starts.append(str(pd.Timestamp(train.index[st]).date()))
            ys.extend(float(v) for v in r06[st : st + eff_lb])
        while len(ys) < hari:
            ys.append(ys[-1] if ys else 0.0)
        ys = ys[:hari]
        y_arr = c_vals + np.array(ys, dtype=float)
        lint.append(
            {
                "mulai_blok": starts,
                "resid": [round(float(v), 2) for v in ys],
                "y": [round(float(v), 2) for v in y_arr],
                "maks": float(np.max(y_arr)),
                "hari_maks": int(np.argmax(y_arr)) + 1,
            }
        )
    mk = np.array([o["maks"] for o in lint], dtype=float)
    return {
        "tanggal": [str(d.date()) for d in dts],
        "c": [round(float(v), 2) for v in c_vals],
        "lintasan": lint,
        "ambang": float(ambang),
        "rata_maks": float(np.mean(mk)) if len(mk) > 0 else 0.0,
        "p_hat": float(np.mean(mk >= ambang)) if len(mk) > 0 else 0.0,
        "Lb": int(eff_lb),
    }


def _pilih_lintasan_representatif(
    sim_all: npt.NDArray[np.float64],
    fut_df: pd.DataFrame,
) -> int:
    """Pick the trajectory whose peak falls within +/-10 days of the smoothed modal peak date
    and has the smallest RMSE against the ensemble mean."""
    n_sim = int(sim_all.shape[1])
    if n_sim <= 1:
        return 0
    am = np.argmax(sim_all, axis=0)
    peak_dates = pd.DatetimeIndex(pd.to_datetime(fut_df["Datetime"].iloc[am]))
    pdoy = _pseudo_doy(peak_dates)
    bulan = peak_dates.month.to_numpy(dtype=int)
    hist_bulan = np.bincount(bulan, minlength=13)[1:] / float(n_sim)
    bln_modus = int(np.argmax(hist_bulan)) + 1
    sel = bulan == bln_modus
    doy_bln = pdoy[sel] if bool(np.any(sel)) else pdoy
    mod_doy_bln, _ = _modus_halus(doy_bln)

    dd = np.abs(pdoy - mod_doy_bln)
    dd = np.minimum(dd, 365 - dd)
    cand = np.where(dd <= 10)[0]
    if len(cand) == 0:
        cand = np.arange(n_sim)

    ens_mean = np.mean(sim_all, axis=1)
    err = np.sqrt(np.mean((sim_all[:, cand] - ens_mean[:, None]) ** 2, axis=0))
    return int(cand[int(np.argmin(err))])


def _parse_raw_tma_df(raw_df: pd.DataFrame) -> pd.DataFrame:
    """Validate and parse raw TMA columns WITHOUT shifting 06:00 or datum level."""
    required_cols = ["Tahun", "Bulan_Nama", "Hari", "Waktu", "TMA (m)"]
    missing = [c for c in required_cols if c not in raw_df.columns]
    if missing:
        raise ValueError(f"Missing required columns in raw.tma_input: {missing}")

    df = raw_df[required_cols].copy()
    normalized_bulan = df["Bulan_Nama"].astype(str).str.strip().str.upper()
    df["Bulan"] = normalized_bulan.map(BULAN_MAP)
    if df["Bulan"].isna().any() and "Bulan" in raw_df.columns:
        df["Bulan"] = df["Bulan"].fillna(raw_df["Bulan"])
    if df["Bulan"].isna().any():
        invalid_values = sorted(
            {str(v) for v in df.loc[df["Bulan"].isna(), "Bulan_Nama"].tolist()}
        )
        raise ValueError(
            f"Invalid Bulan_Nama value(s) that cannot be mapped to month 1-12: {invalid_values}"
        )
    df["Bulan"] = df["Bulan"].astype(int)
    df["Tahun"] = pd.to_numeric(df["Tahun"], errors="raise").astype(int)
    df["Hari"] = pd.to_numeric(df["Hari"], errors="raise").astype(int)
    df["TMA (m)"] = pd.to_numeric(df["TMA (m)"], errors="raise").astype(float)
    df["Waktu_clean"] = df["Waktu"].astype(str).str.strip().str[:5]
    return df


def prepare_historical_tma(raw_df: pd.DataFrame) -> pd.DataFrame:
    """Clean, automatically harmonize (06:00 shift + datum break), and sort historical TMA rows."""
    df = _parse_raw_tma_df(raw_df)

    raw_grid = _build_daily_grid(df, value_col="TMA (m)")
    if not raw_grid.empty:
        _, prm = _siapkan_data(raw_grid, pd.Timestamp(raw_grid.index.max()))
    else:
        prm = None

    tgl_series = pd.to_datetime(
        dict(year=df["Tahun"], month=df["Bulan"], day=df["Hari"])
    )
    if prm is not None:
        geser = prm["geser_0600"]
        mask_06 = df["Waktu_clean"] == "06:00"
        if geser["jenis"] == "bulan" and bool(mask_06.any()):
            tgl_series = tgl_series.where(
                ~mask_06,
                tgl_series.apply(
                    lambda d: pd.Timestamp(d) + pd.DateOffset(months=geser["nilai"])
                ),
            )
            df["Tahun"] = tgl_series.dt.year.astype(int)
            df["Bulan"] = tgl_series.dt.month.astype(int)
            df["Bulan_Nama"] = df["Bulan"].map(INV_BULAN_MAP)
            df["Hari"] = tgl_series.dt.day.astype(int)
        elif geser["jenis"] == "hari" and bool(mask_06.any()):
            tgl_series = tgl_series.where(
                ~mask_06, tgl_series + pd.Timedelta(days=geser["nilai"])
            )
            df["Tahun"] = tgl_series.dt.year.astype(int)
            df["Bulan"] = tgl_series.dt.month.astype(int)
            df["Bulan_Nama"] = df["Bulan"].map(INV_BULAN_MAP)
            df["Hari"] = tgl_series.dt.day.astype(int)

        brk_str = prm["patahan"]
        if brk_str is not None:
            brk_ts = pd.Timestamp(brk_str)
            df["TMA_Absolut"] = np.where(
                tgl_series >= brk_ts,
                df["TMA (m)"] + prm["offset_datum"],
                df["TMA (m)"],
            )
        else:
            df["TMA_Absolut"] = df["TMA (m)"].to_numpy(dtype=float)
    else:
        df["TMA_Absolut"] = df["TMA (m)"].to_numpy(dtype=float)

    df["Datetime"] = pd.to_datetime(
        df["Tahun"].astype(str)
        + "-"
        + df["Bulan"].astype(str).str.zfill(2)
        + "-"
        + df["Hari"].astype(str).str.zfill(2)
        + " "
        + df["Waktu_clean"]
    )
    df = df.sort_values("Datetime").reset_index(drop=True)
    return df


def build_future_calendar(
    start_date: str = "2026-01-01",
    end_date: str = "2030-12-31",
    jam_list: Optional[Sequence[str]] = None,
) -> pd.DataFrame:
    """Create the sub-daily future forecast calendar (`Datetime`, `Tahun`, `Bulan`, `Bulan_Nama`, `Hari`, `Waktu`, `Waktu_clean`)."""
    hours: Sequence[str] = jam_list if jam_list is not None else DEFAULT_JAM_LIST

    future_dates = pd.date_range(start=start_date, end=end_date, freq="D")
    future_rows: list[dict[str, object]] = []
    for d in future_dates:
        for w in hours:
            future_rows.append(
                {
                    "Tahun": d.year,
                    "Bulan": d.month,
                    "Bulan_Nama": INV_BULAN_MAP[d.month],
                    "Hari": d.day,
                    "Waktu": w,
                    "Waktu_clean": w,
                    "Datetime": pd.to_datetime(f"{d.strftime('%Y-%m-%d')} {w}"),
                }
            )
    return pd.DataFrame(future_rows)


def bootstrap_monte_carlo(
    hist_df: pd.DataFrame,
    fut_df: pd.DataFrame,
    n_sim: int = DEFAULT_N_SIMULATIONS,
    seed: int = DEFAULT_SEED,
    bersih: bool = True,
    block_len: Optional[int] = None,
    batas_atas: Optional[float] = None,
) -> npt.NDArray[np.float64]:
    """Hierarchical Seasonal Moving-Block Bootstrap Monte Carlo over harmonic residuals."""
    value_col = "TMA (m)" if "TMA (m)" in hist_df.columns else "TMA_Absolut"
    raw_grid = _build_daily_grid(hist_df, value_col=value_col)
    if raw_grid.empty or bool(raw_grid.isna().all().all()):
        raise ValueError(f"No valid '{value_col}' observations in hist_df.")

    akhir = pd.Timestamp(raw_grid.index.max())
    g_h, prm = _siapkan_data(raw_grid, akhir, seed=seed)

    fut_dates_col = pd.to_datetime(
        dict(year=fut_df["Tahun"], month=fut_df["Bulan"], day=fut_df["Hari"])
    )
    tgl_f = pd.date_range(fut_dates_col.min(), fut_dates_col.max(), freq="D")

    l_pilih = (
        block_len
        if block_len is not None
        else _pilih_panjang_blok(raw_grid, g_h, prm, bersih, akhir, tgl_f, seed)
    )

    rng = np.random.default_rng(seed)
    ens = _ensemble(g_h, prm, bersih, akhir, tgl_f, n_sim, l_pilih, rng)
    paths = ens["paths"]
    if batas_atas is not None:
        paths = np.minimum(paths, float(batas_atas))

    date_to_idx: dict[pd.Timestamp, int] = {
        pd.Timestamp(d): idx for idx, d in enumerate(tgl_f)
    }
    slot_to_idx: dict[str, int] = {sl: idx for idx, sl in enumerate(SLOTS)}
    fut_waktu_col = "Waktu_clean" if "Waktu_clean" in fut_df.columns else "Waktu"

    n_steps = len(fut_df)
    sim_matrix: npt.NDArray[np.float64] = np.empty((n_steps, n_sim), dtype=float)
    for row_idx in range(n_steps):
        d_idx = date_to_idx[pd.Timestamp(fut_dates_col.iloc[row_idx])]
        w_val = str(fut_df[fut_waktu_col].iloc[row_idx]).strip()[:5]
        s_idx = slot_to_idx.get(w_val)
        if s_idx is not None:
            sim_matrix[row_idx, :] = paths[:, d_idx, s_idx]
        else:
            sim_matrix[row_idx, :] = np.mean(paths[:, d_idx, :], axis=1)

    return sim_matrix


def summarize_tma_simulations(
    fut_df: pd.DataFrame,
    sim_all: npt.NDArray[np.float64],
    run_id: str,
    ingested_at: Optional[datetime] = None,
) -> pd.DataFrame:
    """Compute Monte Carlo summary stats, representative trajectory, and exceedance probability."""
    resolved_ts = ingested_at if ingested_at is not None else datetime.now(timezone.utc)
    n_sim = int(sim_all.shape[1])

    df_summary = fut_df.copy()
    mean_vals = np.mean(sim_all, axis=1)
    p50_vals = np.percentile(sim_all, 50, axis=1)
    p05_vals = np.percentile(sim_all, 5, axis=1)
    p95_vals = np.percentile(sim_all, 95, axis=1)
    max_vals = np.max(sim_all, axis=1)

    rep_idx = _pilih_lintasan_representatif(sim_all, fut_df)
    pred_vals = sim_all[:, rep_idx]

    exceed_counts = (sim_all >= PEAK_TARGET_TMA).sum(axis=1)
    prob_exceed = (exceed_counts / float(n_sim)) * 100.0

    # dbt-compatible summary columns
    df_summary["Mean"] = mean_vals
    df_summary["P05"] = p05_vals
    df_summary["P95"] = p95_vals
    df_summary["Max_Sim"] = max_vals

    # Standalone report columns
    df_summary["TMA_Mean"] = mean_vals
    df_summary["TMA_P50"] = p50_vals
    df_summary["TMA_P05"] = p05_vals
    df_summary["TMA_P95"] = p95_vals
    df_summary["TMA_Max_Sim"] = max_vals
    df_summary["TMA_Prediksi"] = pred_vals
    df_summary["Prob_Exceed_138_96"] = prob_exceed

    df_summary["run_id"] = str(run_id)
    df_summary["ingested_at"] = resolved_ts
    return df_summary


def build_annual_summary(df_future: pd.DataFrame) -> pd.DataFrame:
    """Build annual peak projection table across all forecast years."""
    future_years = sorted({int(y) for y in df_future["Tahun"].tolist()})
    waktu_col = "Waktu" if "Waktu" in df_future.columns else "Waktu_clean"
    rows: list[dict[str, object]] = []
    for yr in future_years:
        sub = df_future[df_future["Tahun"] == yr]
        idx_max = sub["TMA_Prediksi"].idxmax()
        r_max = sub.loc[idx_max]
        rows.append(
            {
                "Tahun": yr,
                "Rata_Rata_TMA_m": float(sub["TMA_Mean"].mean()),
                "Prediksi_Puncak_m": float(r_max["TMA_Prediksi"]),
                "Batas_Atas_P95_m": float(sub["TMA_P95"].max()),
                "Bulan_Puncak": str(r_max["Bulan_Nama"]),
                "Hari": int(r_max["Hari"]),
                "Jam": str(r_max[waktu_col]),
            }
        )
    return pd.DataFrame(rows)


def build_top_candidates(df_future: pd.DataFrame, top_n: int = 10) -> pd.DataFrame:
    """Select the top N candidate timestamps with highest probability of TMA >= 138.96 m."""
    waktu_col = "Waktu" if "Waktu" in df_future.columns else "Waktu_clean"
    cols = [
        "Tahun",
        "Bulan_Nama",
        "Hari",
        waktu_col,
        "TMA_P95",
        "Prob_Exceed_138_96",
    ]
    return (
        df_future.sort_values(
            by=["Prob_Exceed_138_96", "TMA_P95"], ascending=False
        )[cols]
        .head(top_n)
        .reset_index(drop=True)
    )


def render_tma_monte_carlo_png(
    hist_df: pd.DataFrame,
    summary_df: pd.DataFrame,
) -> bytes:
    """Render continuous historical + predicted TMA line chart to in-memory PNG bytes."""
    val_col = "TMA_Absolut" if "TMA_Absolut" in hist_df.columns else "TMA (m)"
    waktu_col_hist = "Waktu_clean" if "Waktu_clean" in hist_df.columns else "Waktu"
    waktu_col_pred = "Waktu" if "Waktu" in summary_df.columns else "Waktu_clean"

    row_max_hist = hist_df.loc[hist_df[val_col].idxmax()]
    peak_5yr = summary_df.loc[summary_df["TMA_Prediksi"].idxmax()]

    hist_daily = (
        hist_df.groupby(hist_df["Datetime"].dt.date)
        .agg(Datetime=("Datetime", "first"), TMA=(val_col, "max"))
        .reset_index(drop=True)
    )
    pred_daily = (
        summary_df.groupby(summary_df["Datetime"].dt.date)
        .agg(
            Datetime=("Datetime", "first"),
            TMA=("TMA_Prediksi", "max"),
            P05=("TMA_P05", "min"),
            P95=("TMA_P95", "max"),
        )
        .reset_index(drop=True)
    )
    combined_df = pd.concat(
        [
            hist_daily[["Datetime", "TMA"]].assign(Tipe="Historis"),
            pred_daily[["Datetime", "TMA"]].assign(Tipe="Prediksi"),
        ],
        ignore_index=True,
    )

    hist_start = int(hist_df["Tahun"].min())
    hist_end = int(hist_df["Tahun"].max())
    pred_start = int(summary_df["Tahun"].min())
    pred_end = int(summary_df["Tahun"].max())
    pred_start_dt = pd.to_datetime(summary_df["Datetime"].min())

    plt.style.use("seaborn-v0_8-whitegrid")
    fig, ax = plt.subplots(figsize=(14, 6.2), dpi=300)

    ax.fill_between(
        pred_daily["Datetime"],
        pred_daily["P05"],
        pred_daily["P95"],
        color="#93C5FD",
        alpha=0.35,
        label="Interval Kepercayaan 90% (Monte Carlo P5–P95)",
    )
    ax.plot(
        combined_df["Datetime"],
        combined_df["TMA"],
        color="#1E3A8A",
        linewidth=1.8,
        linestyle="-",
        label=f"TMA Kontinu: Historis ({hist_start}–{hist_end}) & Prediksi ({pred_start}–{pred_end})",
    )
    ax.axhline(
        PEAK_TARGET_TMA,
        color="#DC2626",
        linestyle="--",
        linewidth=1.3,
        label="Target Level Puncak Historis (138,96 m)",
    )
    ax.axvline(
        pred_start_dt,
        color="#059669",
        linestyle=":",
        linewidth=1.6,
        label=f"Batas Awal Prediksi ({pred_start_dt.strftime('%d %b %Y')})",
    )

    hist_peak_dt = pd.to_datetime(row_max_hist["Datetime"])
    hist_peak_val = float(row_max_hist[val_col])
    ax.scatter([hist_peak_dt], [hist_peak_val], color="#DC2626", s=65, zorder=5)
    ax.annotate(
        f"Puncak Historis: {hist_peak_val:.2f} m\n"
        f"({int(row_max_hist['Hari'])} {row_max_hist['Bulan_Nama']} {int(row_max_hist['Tahun'])}, "
        f"{row_max_hist[waktu_col_hist]})",
        xy=(hist_peak_dt, hist_peak_val),
        xytext=(hist_peak_dt + pd.Timedelta(days=150), max(hist_peak_val + 0.6, 139.6)),
        arrowprops={"arrowstyle": "->", "color": "#DC2626", "lw": 1.2},
        fontsize=9,
        fontweight="bold",
        color="#991B1B",
        bbox={
            "boxstyle": "round,pad=0.3",
            "facecolor": "#FEF2F2",
            "edgecolor": "#DC2626",
            "lw": 0.8,
        },
    )

    pred_peak_dt = pd.to_datetime(peak_5yr["Datetime"])
    pred_peak_val = float(peak_5yr["TMA_Prediksi"])
    ax.scatter([pred_peak_dt], [pred_peak_val], color="#D97706", s=75, zorder=6)
    n_pred_yr_lbl = max(1, pred_end - pred_start + 1)
    ax.annotate(
        f"Prediksi Puncak {n_pred_yr_lbl} Thn: {pred_peak_val:.2f} m\n"
        f"({int(peak_5yr['Hari'])} {peak_5yr['Bulan_Nama']} {int(peak_5yr['Tahun'])}, "
        f"{peak_5yr[waktu_col_pred]})",
        xy=(pred_peak_dt, pred_peak_val),
        xytext=(pred_start_dt + pd.Timedelta(days=150), max(pred_peak_val + 0.6, 139.6)),
        arrowprops={"arrowstyle": "->", "color": "#D97706", "lw": 1.2},
        fontsize=9,
        fontweight="bold",
        color="#92400E",
        bbox={
            "boxstyle": "round,pad=0.3",
            "facecolor": "#FFFBEB",
            "edgecolor": "#D97706",
            "lw": 0.8,
        },
    )

    ax.set_title(
        f"Pemodelan Bootstrap Monte Carlo TMA untuk Waduk "
        f"(Historis {hist_start}–{hist_end} & Prediksi {pred_start}–{pred_end})",
        fontsize=13,
        fontweight="bold",
        pad=14,
        color="#0F172A",
    )
    ax.set_xlabel(
        "Tahun Pengamatan / Proyeksi", fontsize=11, fontweight="bold", color="#1E293B"
    )
    ax.set_ylabel(
        "Tinggi Muka Air / TMA (m mdpl)",
        fontsize=11,
        fontweight="bold",
        color="#1E293B",
    )
    ax.set_ylim(124.5, 141.0)
    total_year_span = max(1, (pred_end + 1) - hist_start)
    year_tick_step = 1 if total_year_span <= 22 else max(2, total_year_span // 12)
    ax.xaxis.set_major_locator(
        mdates.YearLocator(base=year_tick_step)  # type: ignore[no-untyped-call]  # matplotlib.dates lacks type stubs
    )
    ax.xaxis.set_major_formatter(
        mdates.DateFormatter("%Y")  # type: ignore[no-untyped-call]  # matplotlib.dates lacks type stubs
    )
    ax.legend(
        loc="lower left", frameon=True, facecolor="white", framealpha=0.92, fontsize=9
    )

    if len(hist_df) < MIN_RECOMMENDED_ROWS:
        ax.text(
            0.5,
            0.5,
            SMALL_DATASET_WARNING,
            transform=ax.transAxes,
            fontsize=14,
            fontweight="bold",
            color="#B91C1C",
            alpha=0.9,
            ha="center",
            va="center",
            zorder=10,
            bbox={
                "boxstyle": "round,pad=0.6",
                "facecolor": "#FEF2F2",
                "edgecolor": "#DC2626",
                "lw": 1.5,
                "alpha": 0.92,
            },
        )

    plt.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=300)
    plt.close(fig)
    return buf.getvalue()


def build_tma_report_docx_bytes(
    hist_df: pd.DataFrame,
    df_future: pd.DataFrame,
    annual_summary_df: pd.DataFrame,
    top_candidates: pd.DataFrame,
    png_bytes: bytes,
    metrics: TmaEvaluationMetrics,
    n_sim: int,
) -> bytes:
    """Build the full Word (.docx) TMA analysis report in memory using `python-docx`."""
    val_col = "TMA_Absolut" if "TMA_Absolut" in hist_df.columns else "TMA (m)"
    waktu_col_hist = "Waktu_clean" if "Waktu_clean" in hist_df.columns else "Waktu"
    waktu_col_pred = "Waktu" if "Waktu" in df_future.columns else "Waktu_clean"

    row_max_hist = hist_df.loc[hist_df[val_col].idxmax()]
    peak_5yr = df_future.loc[df_future["TMA_Prediksi"].idxmax()]

    hist_start = int(hist_df["Tahun"].min())
    hist_end = int(hist_df["Tahun"].max())
    pred_start = int(df_future["Tahun"].min())
    pred_end = int(df_future["Tahun"].max())

    df_apr_2016 = hist_df[(hist_df["Tahun"] == 2016) & (hist_df["Bulan"] == 4)]
    apr_text = ""
    if len(df_apr_2016) > 0:
        row_max_apr16 = df_apr_2016.loc[df_apr_2016[val_col].idxmax()]
        apr_text = (
            f", sedangkan puncak pada bulan April 2016 tercatat sebesar "
            f"{float(row_max_apr16[val_col]):.2f} m pada {int(row_max_apr16['Hari'])} "
            f"April 2016 pukul {row_max_apr16[waktu_col_hist]} WIB"
        )

    doc = Document()

    title = doc.add_heading(
        f"LAPORAN ANALISIS DAN PREDIKSI TINGGI MUKA AIR (TMA)\n"
        f"WADUK PERIODE {pred_start}–{pred_end}",
        0,
    )
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER

    p_sub = doc.add_paragraph(
        f"Metode Pemodelan: Seasonal Block Bootstrap Monte Carlo ({n_sim:,} Iterasi)"
    )
    p_sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_sub.runs[0].bold = True
    p_sub.runs[0].font.color.rgb = RGBColor(30, 58, 138)

    # Bagian 1: Ringkasan Eksekutif
    doc.add_heading("1. Ringkasan Eksekutif & Temuan Utama", level=1)
    if len(hist_df) < MIN_RECOMMENDED_ROWS:
        p_warn = doc.add_paragraph()
        run_warn = p_warn.add_run(SMALL_DATASET_WARNING)
        run_warn.bold = True
        run_warn.font.color.rgb = RGBColor(220, 38, 38)

    observed_hours = ", ".join(
        sorted({str(w) for w in hist_df[waktu_col_hist].dropna().tolist()})
    )
    hist_period_str = (
        f"{hist_start}" if hist_start == hist_end else f"{hist_start}–{hist_end}"
    )
    has_post_2021 = bool((hist_df["Tahun"] >= 2021).any())
    calibration_note = (
        "Data dengan Tahun >= 2021 dikalibrasi menggunakan datum referensi +127,00 m mdpl "
        "agar menyatu secara kontinu dengan elevasi absolut."
        if has_post_2021
        else "Seluruh data pengamatan menggunakan elevasi absolut (m mdpl)."
    )
    doc.add_paragraph(
        f"Pemodelan stokastik berbasis Bootstrap Monte Carlo telah dilakukan menggunakan data historis "
        f"Tinggi Muka Air (TMA) Waduk tahun {hist_period_str} "
        f"({len(hist_df):,} rekaman pengamatan pada pukul {observed_hours} WIB). "
        f"{calibration_note}"
    )
    n_pred_years = max(1, pred_end - pred_start + 1)
    doc.add_paragraph(
        f"• Klarifikasi Puncak Historis: Nilai maksimum absolut dalam dataset sebesar "
        f"{float(row_max_hist[val_col]):.2f} m tercatat pada {int(row_max_hist['Hari'])} "
        f"{row_max_hist['Bulan_Nama']} {int(row_max_hist['Tahun'])} pukul "
        f"{row_max_hist[waktu_col_hist]} WIB{apr_text}.\n"
        f"• Prediksi Puncak {n_pred_years} Tahun ke Depan ({pred_start}–{pred_end}): Berdasarkan simulasi Monte Carlo, "
        f"TMA diproyeksikan kembali mencapai titik tertinggi sebesar "
        f"{float(peak_5yr['TMA_Prediksi']):.2f} m pada bulan {peak_5yr['Bulan_Nama']} "
        f"{int(peak_5yr['Tahun'])}, tanggal (hari) {int(peak_5yr['Hari'])}, "
        f"pukul {peak_5yr[waktu_col_pred]} WIB.\n"
        f"• Evaluasi Akurasi Model ({metrics['n_observasi']:,} observasi): "
        f"RMSE = {metrics['RMSE_m']:.4f} m | MAE = {metrics['MAE_m']:.4f} m | "
        f"MAPE = {metrics['MAPE_pct']:.4f}% | Cakupan Interval P5–P95 = {metrics['PICP_pct']:.2f}%."
    )

    # Bagian 2: Sisipkan Grafik Garis Tegas dari memory buffer
    doc.add_heading(
        f"2. Grafik Kontinu Historis ({hist_start}–{hist_end}) dan Prediksi ({pred_start}–{pred_end})",
        level=1,
    )
    doc.add_paragraph(
        f"Grafik di bawah ini menampilkan rangkaian data historis dan hasil prediksi dalam satu garis "
        f"tegas berwarna biru tua yang menyambung dari tahun {hist_start} hingga {pred_end}, "
        f"dilengkapi pita interval kepercayaan 90% (P5–P95):"
    )
    doc.add_picture(io.BytesIO(png_bytes), width=Inches(6.3))
    doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER

    # Bagian 3: Tabel Angka Prediksi Tahunan
    doc.add_heading(
        f"3. Proyeksi Angka TMA Tahunan ({pred_start}–{pred_end})", level=1
    )
    table = doc.add_table(rows=1, cols=7)
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    headers = [
        "Tahun",
        "Rata-Rata TMA",
        "Prediksi Puncak",
        "Batas Atas (P95)",
        "Bulan Puncak",
        "Hari",
        "Jam",
    ]
    for j, h_text in enumerate(headers):
        cell = table.rows[0].cells[j]
        cell.text = h_text
        cell.paragraphs[0].runs[0].bold = True

    for _, row in annual_summary_df.iterrows():
        row_cells = table.add_row().cells
        row_cells[0].text = str(int(row["Tahun"]))
        row_cells[1].text = f"{float(row['Rata_Rata_TMA_m']):.2f} m"
        row_cells[2].text = f"{float(row['Prediksi_Puncak_m']):.2f} m"
        row_cells[3].text = f"{float(row['Batas_Atas_P95_m']):.2f} m"
        row_cells[4].text = str(row["Bulan_Puncak"])
        row_cells[5].text = f"Tanggal {int(row['Hari'])}"
        row_cells[6].text = f"{row['Jam']} WIB"

    # Bagian 4: Tabel Top 10 Kandidat
    doc.add_heading(
        "4. Jadwal Paling Kritis Potensi TMA >= 138,96 m (Top 10 Kandidat)", level=1
    )
    doc.add_paragraph(
        f"Tabel berikut merangkum 10 kombinasi tahun, bulan, tanggal (hari), dan jam dengan "
        f"probabilitas tertinggi untuk mencapai atau melampaui elevasi 138,96 m selama periode "
        f"{pred_start}–{pred_end}:"
    )

    table2 = doc.add_table(rows=1, cols=6)
    table2.style = "Table Grid"
    table2.alignment = WD_TABLE_ALIGNMENT.CENTER
    headers2 = [
        "Tahun",
        "Bulan",
        "Hari (Tgl)",
        "Jam",
        "Prediksi P95 (m)",
        "Peluang >= 138,96 m",
    ]
    for j, h_text in enumerate(headers2):
        cell = table2.rows[0].cells[j]
        cell.text = h_text
        cell.paragraphs[0].runs[0].bold = True

    cand_waktu_col = "Waktu" if "Waktu" in top_candidates.columns else "Waktu_clean"
    for _, r in top_candidates.iterrows():
        row_cells = table2.add_row().cells
        row_cells[0].text = str(int(r["Tahun"]))
        row_cells[1].text = str(r["Bulan_Nama"])
        row_cells[2].text = str(int(r["Hari"]))
        row_cells[3].text = str(r[cand_waktu_col])
        row_cells[4].text = f"{float(r['TMA_P95']):.2f} m"
        row_cells[5].text = f"{float(r['Prob_Exceed_138_96']):.2f}%"

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def render_tma_line_chart_png(
    g_h: pd.DataFrame,
    tgl_f: pd.DatetimeIndex,
    path_rep: npt.NDArray[np.float64],
    rekor: tuple[pd.Timestamp, float, str],
    n_hist_rows: int = MIN_RECOMMENDED_ROWS,
) -> tuple[bytes, RepresentativePeak]:
    """Render historical (blue) + representative forecast (red) daily max TMA line chart."""
    dm_h = g_h.max(axis=1).interpolate(limit_direction="both")
    rep = np.max(path_rep, axis=1)
    hist_start = int(pd.Timestamp(dm_h.index.min()).year)
    hist_end = int(pd.Timestamp(dm_h.index.max()).year)
    pred_start = int(tgl_f[0].year)
    pred_end = int(tgl_f[-1].year)
    n_yr = max(1, pred_end - pred_start + 1)

    fig, ax = plt.subplots(figsize=(13, 5.8), dpi=170)
    ax.plot(
        dm_h.index,
        dm_h.to_numpy(dtype=float),
        color="#0B4F9E",
        lw=1.3,
        label=f"Data historis {hist_start}-{hist_end} (maksimum harian)",
    )
    xs = np.r_[dm_h.index[-1], tgl_f]
    ys = np.r_[float(dm_h.iloc[-1]), rep]
    ax.plot(
        xs,
        ys,
        color="#D01010",
        lw=2.8,
        label=f"Prediksi Bootstrap Monte Carlo {pred_start}-{pred_end} (lintasan representatif)",
    )
    rekor_ts, rekor_val, rekor_jam = rekor
    ax.scatter(
        [rekor_ts],
        [rekor_val],
        marker="D",
        s=80,
        color="black",
        zorder=6,
        label=(
            f"Rekor observasi {rekor_val:.2f} m "
            f"({rekor_ts.day} {BULAN_PANJANG[rekor_ts.month - 1]} {rekor_ts.year}, {rekor_jam})"
        ),
    )
    ax.axhline(
        PEAK_TARGET_TMA,
        color="#555555",
        ls="--",
        lw=1.1,
        label=f"Titik tertinggi acuan {PEAK_TARGET_TMA:.2f} m",
    )
    ax.axvline(tgl_f[0], color="#999999", ls=":", lw=1.0)

    flat = path_rep.reshape(-1)
    k = int(np.argmax(flat))
    t_pk = tgl_f[k // 3]
    v_pk = float(flat[k])
    jam_pk = SLOTS[k % 3]
    ax.scatter(
        [t_pk],
        [v_pk],
        marker="*",
        s=260,
        color="#FFB000",
        edgecolor="black",
        zorder=5,
        label=(
            f"Puncak lintasan representatif: "
            f"{t_pk.day} {BULAN_PANJANG[t_pk.month - 1]} {t_pk.year}, {jam_pk}, {v_pk:.2f} m"
        ),
    )

    ax.set_title(
        f"TMA Waduk: Data Historis (biru) dan Prediksi {n_yr} Tahun (merah) - Bootstrap Monte Carlo",
        fontsize=12.5,
        fontweight="bold",
    )
    ax.set_ylabel("TMA maksimum harian (m)  [setara datum historis]")
    ax.set_xlabel("Tahun")
    total_year_span = max(1, (pred_end + 1) - hist_start)
    year_tick_step = 1 if total_year_span <= 22 else max(2, total_year_span // 12)
    ax.xaxis.set_major_locator(
        mdates.YearLocator(base=year_tick_step)  # type: ignore[no-untyped-call]  # matplotlib.dates lacks type stubs
    )
    ax.xaxis.set_major_formatter(
        mdates.DateFormatter("%Y")  # type: ignore[no-untyped-call]  # matplotlib.dates lacks type stubs
    )
    ax.set_xlim(
        pd.Timestamp(f"{hist_start}-01-01"),
        pd.Timestamp(f"{pred_end + 1}-01-01"),
    )
    ax.grid(alpha=0.3)

    all_vals = np.concatenate(
        [dm_h.to_numpy(dtype=float), rep, np.array([PEAK_TARGET_TMA, rekor_val, v_pk])]
    )
    y_min_data = float(np.nanmin(all_vals))
    y_max_data = float(np.nanmax(all_vals))
    y_lo = min(124.0, y_min_data - 1.0) if y_min_data >= 120.0 else y_min_data - 1.0
    y_hi = max(139.8, y_max_data + 0.8)
    ax.set_ylim(y_lo, y_hi)

    ax.legend(
        loc="upper center",
        bbox_to_anchor=(0.5, -0.11),
        ncol=2,
        fontsize=8.5,
        frameon=False,
    )

    if n_hist_rows < MIN_RECOMMENDED_ROWS:
        ax.text(
            0.5,
            0.5,
            SMALL_DATASET_WARNING,
            transform=ax.transAxes,
            fontsize=13,
            fontweight="bold",
            color="#B91C1C",
            alpha=0.9,
            ha="center",
            va="center",
            zorder=10,
            bbox={
                "boxstyle": "round,pad=0.6",
                "facecolor": "#FEF2F2",
                "edgecolor": "#DC2626",
                "lw": 1.5,
                "alpha": 0.92,
            },
        )

    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight")
    plt.close(fig)
    return buf.getvalue(), {"tanggal": str(t_pk.date()), "jam": jam_pk, "nilai": v_pk}


def render_tma_peak_month_png(
    ap: PeakAnalysisResult,
    n_sim: int,
    n_years: int = 5,
) -> bytes:
    """Render bar chart of peak-month probabilities across Monte Carlo trajectories."""
    h = np.array(ap["hist_bulan"], dtype=float) * 100.0
    fig, ax = plt.subplots(figsize=(9, 4), dpi=170)
    warna = [
        "#D01010" if i + 1 == ap["bulan_modus"] else "#7FA6D6" for i in range(12)
    ]
    ax.bar(
        [b[:3] for b in BULAN_PANJANG],
        h,
        color=warna,
        edgecolor="black",
        lw=0.6,
    )
    y_top = max(float(np.max(h)) * 1.15, 5.0)
    ax.set_ylim(0.0, y_top)
    for i, v in enumerate(h):
        ax.text(i, float(v) + y_top * 0.02, f"{v:.1f}", ha="center", fontsize=8)
    ax.set_ylabel(f"Probabilitas puncak {n_years} tahun (%)")
    ax.set_title(
        f"Sebaran bulan terjadinya TMA tertinggi ({_ribu(n_sim)} lintasan Monte Carlo)",
        fontsize=11,
        fontweight="bold",
    )
    ax.grid(axis="y", alpha=0.3)
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return buf.getvalue()


def _metric_to_legacy_dict(m: AccuracyMetrics) -> dict[str, float | int]:
    """Convert `AccuracyMetrics` to the JSON schema (`RMSE`, `MAE`, `MAPE`, `n`)."""
    return {
        "RMSE": float(m["RMSE_m"]),
        "MAE": float(m["MAE_m"]),
        "MAPE": float(m["MAPE_pct"]),
        "n": int(m["n_observasi"]),
    }


def _dict_to_parquet_bytes(payload: Mapping[str, object]) -> bytes:
    """Serialize a structured `hasil_prediksi` dictionary into a lossless 2-column Parquet buffer."""
    rows: list[dict[str, str]] = [
        {
            "section": str(k),
            "payload_json": json.dumps(v, ensure_ascii=False, default=float),
        }
        for k, v in payload.items()
    ]
    df = pd.DataFrame(rows)
    return _dataframe_to_parquet_bytes(df)


def build_tma_full_report_docx_bytes(
    res: Mapping[str, object],
    png_line_bytes: bytes,
    png_month_bytes: bytes,
    n_hist_rows: int = MIN_RECOMMENDED_ROWS,
) -> bytes:
    """Build the comprehensive 10-section Indonesian Word (.docx) TMA report in memory."""
    p_data = res["puncak"]
    bt_data = res["backtest"]
    hz_data = res["harmonisasi"]
    dt_data = res["data"]
    sens_data = res["sensitivitas"]
    md_data = res["model"]
    ins_data = res["dalam_sampel"]
    v0_data = res["versi_awal"]
    gum_data = res["gumbel"]
    mc_data = res["galat_mc"]
    cm_data = res["contoh_manual"]
    pr_data = res["puncak_representatif"]

    if not (
        isinstance(p_data, dict)
        and isinstance(bt_data, dict)
        and isinstance(hz_data, dict)
        and isinstance(dt_data, dict)
        and isinstance(sens_data, dict)
        and isinstance(md_data, dict)
        and isinstance(ins_data, dict)
        and isinstance(v0_data, dict)
        and isinstance(gum_data, dict)
        and isinstance(mc_data, dict)
        and isinstance(cm_data, dict)
        and isinstance(pr_data, dict)
    ):
        raise ValueError("Invalid TMA report payload structure.")

    hb = [float(x) for x in p_data["hist_bulan"]]
    hbt = [float(x) for x in p_data["hist_bulan_tahunan"]]
    urut = sorted(range(12), key=lambda i: -hb[i])
    prob_ambang = dict(p_data["prob_ambang"])
    p_tgt = float(prob_ambang.get(str(PEAK_TARGET_TMA), 0.0))
    nm = dict(p_data["nilai_maks"])
    gs = dict(hz_data["geser_0600"])
    ks = dict(dt_data["rekor_konteks"])
    nd = int(md_data["n_draw"])
    n_sim_val = int(md_data["n_sim"])
    l_blok_val = int(md_data["L_blok"])
    spike_cleaned = res["spike_dibersihkan"]
    n_sp = len(spike_cleaned) if isinstance(spike_cleaned, list) else 0
    jam_p = [float(x) for x in p_data["slot_prob"]]
    nama_jam: dict[int, str] = {0: "06:00", 1: "12:00", 2: "18:00"}
    urut_jam = sorted(range(3), key=lambda i: -jam_p[i])
    rekor_raw = dict(dt_data["rekor_mentah"])
    rekor_kor = pd.Timestamp(str(dt_data["rekor_setelah_koreksi"]))
    bm = dict(bt_data["model_per_pembacaan"])
    bb = dict(bt_data["baseline_per_pembacaan"])
    bb_rmse = float(bb.get("RMSE", 0.0))
    bm_rmse = float(bm.get("RMSE", 0.0))
    perbaikan = (1.0 - bm_rmse / bb_rmse) * 100.0 if bb_rmse > 0.0 else 0.0

    s_fix_obj = sens_data.get("Offset tetap (tanpa ketidakpastian offset)")
    s_fix = float(s_fix_obj["p_target"]) if isinstance(s_fix_obj, dict) else float("nan")
    s_sp_obj = sens_data.get("Lonjakan 138.96 dipertahankan di data")
    s_sp = float(s_sp_obj["p_target"]) if isinstance(s_sp_obj, dict) else float("nan")

    hp_raw = res["puncak_historis"]
    hp: list[dict[str, object]] = list(hp_raw) if isinstance(hp_raw, list) else []
    mx_obs = np.array([float(o["nilai"]) for o in hp], dtype=float) if hp else np.array([0.0])

    pilih_raw = res["pilih_L"]
    pilih_list: list[dict[str, object]] = (
        list(pilih_raw) if isinstance(pilih_raw, list) else []
    )
    l_row = next((d for d in pilih_list if int(d["L"]) == l_blok_val), None)
    l30_row = next((d for d in pilih_list if int(d["L"]) == 30), None)

    per_tahun_list: list[dict[str, object]] = list(p_data["per_tahun"])
    hari_modus = [
        int(str(y["tanggal_modus"]).split()[0])
        for y in per_tahun_list
        if "April" in str(y["tanggal_modus"])
    ]
    pred_years = [int(y["tahun"]) for y in per_tahun_list]
    pred_start = min(pred_years) if pred_years else 2026
    pred_end = max(pred_years) if pred_years else 2030
    n_yr = max(1, pred_end - pred_start + 1)

    def f2(x: float) -> str:
        return f"{x:.2f}" if not np.isnan(x) else "—"

    def pc(x: float, d: int = 1) -> str:
        return f"{x * 100.0:.{d}f}%" if not np.isnan(x) else "—"

    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21), Cm(29.7)
    sec.left_margin = sec.right_margin = Cm(2.2)
    sec.top_margin = sec.bottom_margin = Cm(2.2)
    lebar_cm = 16.6

    st = doc.styles["Normal"]
    st.font.name = "Calibri"
    st.font.size = Pt(11)
    st.element.rPr.rFonts.set(qn("w:eastAsia"), "Calibri")
    st.paragraph_format.space_after = Pt(6)
    st.paragraph_format.line_spacing = 1.12

    for nama_h, ukuran in (("Heading 1", 15), ("Heading 2", 12.5)):
        h_style = doc.styles[nama_h]
        h_style.font.name = "Calibri"
        h_style.font.size = Pt(ukuran)
        h_style.font.bold = True
        h_style.font.color.rgb = RGBColor.from_string("0B3C7D")
        for attr in ("w:eastAsia", "w:ascii", "w:hAnsi"):
            h_style.element.rPr.rFonts.set(qn(attr), "Calibri")
        h_style.paragraph_format.space_before = Pt(14 if nama_h == "Heading 1" else 10)
        h_style.paragraph_format.space_after = Pt(5)
        h_style.paragraph_format.keep_with_next = True

    def para(
        teks: str = "",
        bold: bool = False,
        italic: bool = False,
        size: Optional[float] = None,
        align: Optional[WD_ALIGN_PARAGRAPH] = None,
        after: Optional[float] = None,
        color: Optional[str] = None,
    ) -> None:
        p_ = doc.add_paragraph()
        r = p_.add_run(teks)
        r.bold = bold
        r.italic = italic
        if size is not None:
            r.font.size = Pt(size)
        if color is not None:
            r.font.color.rgb = RGBColor.from_string(color)
        if align is not None:
            p_.alignment = align
        if after is not None:
            p_.paragraph_format.space_after = Pt(after)

    def rich(bagian: Sequence[tuple[str, bool]]) -> None:
        p_ = doc.add_paragraph()
        for t_seg, is_bold in bagian:
            r = p_.add_run(t_seg)
            r.bold = is_bold

    def bullet(judul: str, isi: str) -> None:
        p_ = doc.add_paragraph(style="List Bullet")
        r = p_.add_run(judul)
        r.bold = True
        p_.add_run(isi)
        p_.paragraph_format.space_after = Pt(3)

    def rumus(teks: str, nomor: Optional[Union[int, str]] = None) -> None:
        p_ = doc.add_paragraph()
        p_.alignment = WD_ALIGN_PARAGRAPH.CENTER
        full_txt = teks + (f"        ({nomor})" if nomor is not None else "")
        for bag in re.split(r"(_\{[^}]*\}|\^\{[^}]*\})", full_txt):
            if not bag:
                continue
            if bag.startswith("_{"):
                r = p_.add_run(bag[2:-1])
                r.font.subscript = True
            elif bag.startswith("^{"):
                r = p_.add_run(bag[2:-1])
                r.font.superscript = True
            else:
                r = p_.add_run(bag)
            r.font.name = "Cambria Math"
            r.font.size = Pt(11)
            r._element.rPr.rFonts.set(qn("w:eastAsia"), "Cambria Math")
        p_.paragraph_format.space_after = Pt(4)
        p_.paragraph_format.space_before = Pt(2)

    def shade(cell: object, hex_color: str) -> None:
        tc_pr = cell._tc.get_or_add_tcPr()  # type: ignore[attr-defined]  # python-docx internal XML element
        sh = OxmlElement("w:shd")
        sh.set(qn("w:val"), "clear")
        sh.set(qn("w:color"), "auto")
        sh.set(qn("w:fill"), hex_color)
        tc_pr.append(sh)

    def tabel(
        header: Sequence[str],
        baris: Sequence[Sequence[object]],
        lebar: Sequence[float],
        size: float = 9.5,
        tebal_baris: Optional[Sequence[int]] = None,
    ) -> None:
        t = doc.add_table(rows=1, cols=len(header))
        t.style = "Table Grid"
        t.alignment = WD_TABLE_ALIGNMENT.CENTER
        t.autofit = False
        for i, h_txt in enumerate(header):
            c = t.rows[0].cells[i]
            c.text = ""
            r = c.paragraphs[0].add_run(h_txt)
            r.bold = True
            r.font.size = Pt(size)
            r.font.color.rgb = RGBColor(255, 255, 255)
            shade(c, "0B3C7D")
        for k_idx, row in enumerate(baris):
            cells = t.add_row().cells
            for i, v in enumerate(row):
                cells[i].text = ""
                r = cells[i].paragraphs[0].add_run(str(v))
                r.font.size = Pt(size)
                if tebal_baris is not None and k_idx in tebal_baris:
                    r.bold = True
                if k_idx % 2 == 1:
                    shade(cells[i], "EEF3FA")
        for i, w_val in enumerate(lebar):
            t.columns[i].width = Cm(w_val)
        for row_obj in t.rows:
            row_obj._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))  # type: ignore[attr-defined]  # python-docx internal XML element
            for i, w_val in enumerate(lebar):
                row_obj.cells[i].width = Cm(w_val)
            for c in row_obj.cells:
                for p_ in c.paragraphs:
                    p_.paragraph_format.space_after = Pt(1)
                    p_.paragraph_format.space_before = Pt(1)
        doc.add_paragraph().paragraph_format.space_after = Pt(2)

    def gambar(img_bytes: bytes, width_cm: float, ket: str) -> None:
        doc.add_picture(io.BytesIO(img_bytes), width=Cm(width_cm))
        doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
        doc.paragraphs[-1].paragraph_format.keep_with_next = True
        para(ket, italic=True, size=9, align=WD_ALIGN_PARAGRAPH.CENTER, after=8, color="444444")

    # ================= Judul
    para(
        f"Prediksi {n_yr} Tahun ({pred_start}-{pred_end}) Waktu dan Besaran TMA Tertinggi",
        bold=True,
        size=19,
        color="0B3C7D",
        after=2,
    )
    para(
        f"Bootstrap Monte Carlo Hierarkis - Data TMA Waduk {str(dt_data['awal'])[:4]}-{str(dt_data['akhir'])[:4]} "
        f"(acuan titik tertinggi {PEAK_TARGET_TMA:.2f} m)",
        size=11.5,
        color="444444",
        after=2,
    )
    para(
        "Seluruh angka, tabel, dan grafik dihasilkan otomatis oleh pipeline ELT Bootstrap Monte Carlo TMA.",
        italic=True,
        size=9.5,
        color="666666",
        after=8,
    )

    if n_hist_rows < MIN_RECOMMENDED_ROWS:
        para(SMALL_DATASET_WARNING, bold=True, size=10.5, color="DC2626", after=6)

    # ================= 1 Ringkasan
    doc.add_heading("1. Ringkasan Hasil", level=1)
    wilson = [float(x) for x in mc_data["wilson"]]
    rich(
        [
            ("Jawaban singkat: ", True),
            (
                f"TMA tertinggi dalam {n_yr} tahun ke depan paling mungkin terjadi pada bulan {p_data['bulan_modus_nama']} "
                f"(peluang {pc(float(p_data['p_bulan_modus']))}), sekitar tanggal {p_data['tanggal_modus_hari']} {p_data['tanggal_modus_bulan']}, "
                f"pada pembacaan pukul {p_data['jam_modus']}, dengan nilai tengah sekitar {f2(float(nm['median']))} m. "
                f"Peluang mencapai atau melampaui {PEAK_TARGET_TMA:.2f} m dalam {n_yr} tahun adalah {pc(p_tgt)} "
                f"(selang kepercayaan Wilson 95%: {pc(wilson[0])}-{pc(wilson[1])}). Nilai ini sangat bergantung pada penyetaraan "
                "acuan ukur apabila terdapat perbedaan datum pada data historis, yang perlu dikonfirmasi ke pengelola data.",
                False,
            ),
        ]
    )
    gum_ci = [float(x) for x in gum_data["ci95_5tahun"]]
    prob_tahun_dict = dict(p_data["prob_tahun"])
    tgl_ringkas = (
        f"Sekitar {p_data['tanggal_modus_hari']} {p_data['tanggal_modus_bulan']} "
        f"(modus tiap tahun: {min(hari_modus)}-{max(hari_modus)} April)"
        if hari_modus
        else f"Sekitar {p_data['tanggal_modus_hari']} {p_data['tanggal_modus_bulan']}"
    )
    tabel(
        ["Pertanyaan", f"Hasil prediksi (Bootstrap Monte Carlo hierarkis, {_ribu(n_sim_val)} lintasan)"],
        [
            [
                "Bulan TMA tertinggi",
                f"{p_data['bulan_modus_nama']} ({pc(hb[urut[0]])}); berikutnya "
                f"{BULAN_PANJANG[urut[1]]} ({pc(hb[urut[1]])}) dan {BULAN_PANJANG[urut[2]]} ({pc(hb[urut[2]])})",
            ],
            ["Tanggal", tgl_ringkas],
            [
                "Jam",
                f"{nama_jam[urut_jam[0]]} ({pc(jam_p[urut_jam[0]], 0)}), "
                f"{nama_jam[urut_jam[1]]} ({pc(jam_p[urut_jam[1]], 0)}), "
                f"{nama_jam[urut_jam[2]]} ({pc(jam_p[urut_jam[2]], 0)}); selisih antar jam tipis",
            ],
            [
                "Tahun",
                "Tidak dapat dibedakan: "
                + ", ".join(f"{y} ({pc(float(v))})" for y, v in prob_tahun_dict.items()),
            ],
            [
                f"Nilai TMA tertinggi {n_yr} tahun",
                f"Median {f2(float(nm['median']))} m; rentang 90%: {f2(float(nm['p05']))} - {f2(float(nm['p95']))} m",
            ],
            [
                f"Peluang mencapai {PEAK_TARGET_TMA:.2f} m",
                f"{pc(p_tgt)} dalam {n_yr} tahun; pembanding nilai ekstrem (Gumbel): "
                f"{pc(float(gum_data['p_5tahun']))} (CI 95% {pc(gum_ci[0])}-{pc(gum_ci[1])})",
            ],
            [
                f"Akurasi (backtest {bt_data['periode_uji']})",
                f"RMSE {bm_rmse:.2f} m; MAE {float(bm['MAE']):.2f} m; MAPE {float(bm['MAPE']):.2f}%; "
                f"cakupan interval 90%: {float(bt_data['cakupan_interval_90']):.0f}%",
            ],
        ],
        [4.6, 12.0],
    )

    # ================= 2 Perbaikan
    doc.add_heading("2. Perbaikan dan Penyempurnaan Dibanding Versi Sebelumnya", level=1)
    se_bln = float(hz_data["se_offset_bulanan"])
    se_boot = float(hz_data["offset_se_bootstrap"])
    offset_ci = [float(x) for x in hz_data["offset_ci95"]]
    rasio_se = se_boot / se_bln if se_bln > 0.0 else 1.0
    rich(
        [
            ("Koreksi utama. ", True),
            (
                f"Pada versi sebelumnya, ketidakpastian penyetaraan acuan ukur dihitung dari selisih bulanan "
                f"(galat baku {se_bln:.2f} m) dan offset dianggap pasti. Cara itu mengabaikan variasi antar-tahun. "
                f"Dengan bootstrap per tahun, galat baku offset sebesar {se_boot:.2f} m "
                f"(CI 95%: {offset_ci[0]:.1f} sampai {offset_ci[1]:.1f} m), sekitar {rasio_se:.0f} kali lebih besar. "
                f"Akibatnya peluang mencapai {PEAK_TARGET_TMA:.2f} m pada versi lama ({pc(float(v0_data['p_target']))}) "
                f"terlalu kecil; setelah ketidakpastian ini dimasukkan menjadi {pc(p_tgt)}.",
                False,
            ),
        ]
    )
    l30_note = (
        f"Blok 30 hari menaikkan puncak tahunan secara semu (uji KS p = {float(l30_row['p_ks']):.2f})"
        if l30_row is not None
        else f"Panjang blok dipilih adaptif sebesar {l_blok_val} hari"
    )
    tabel(
        ["Aspek", "Versi sebelumnya", "Versi ini", "Dampak"],
        [
            [
                "Ketidakpastian offset datum",
                f"Offset tetap; galat baku {float(v0_data['se_offset']):.2f} m (selisih bulanan)",
                f"Bootstrap per tahun, galat baku {se_boot:.2f} m; dirambatkan lewat Monte Carlo hierarkis "
                f"({nd} offset berstrata, model dilatih ulang tiap offset)",
                f"P(>= {PEAK_TARGET_TMA:.2f}) {pc(float(v0_data['p_target']))} menjadi {pc(p_tgt)}",
            ],
            [
                "Panjang blok",
                f"{int(v0_data['L'])} hari (batas klem ACF, tidak diuji)",
                f"{l_blok_val} hari, dipilih dari 30-180 hari memakai interval score dan kalibrasi puncak tahunan",
                l30_note,
            ],
            [
                "Cakupan interval 90%",
                f"{float(v0_data['cakupan']):.1f}% (terlalu sempit)",
                f"{float(bt_data['cakupan_interval_90']):.1f}%",
                "Interval lebih terkalibrasi",
            ],
            [
                "Validasi akurasi",
                "Satu backtest",
                "Backtest utama + backtest 1 tahun (rolling origin), interval score, pembanding",
                "Stabilitas akurasi terlihat",
            ],
            [
                "Validasi waktu puncak",
                "Tidak ada",
                f"Dibandingkan dengan {len(hp)} puncak tahunan yang teramati",
                "Bulan puncak terverifikasi",
            ],
            [
                "Pembanding independen",
                "Tidak ada",
                "Distribusi Gumbel pada maksimum tahunan",
                "Memastikan arah koreksi",
            ],
            [
                "Galat Monte Carlo",
                "Tidak dilaporkan",
                "Galat baku, selang Wilson, uji konvergensi",
                "Presisi estimasi terukur",
            ],
            [
                "Dasar teori",
                "Ringkas",
                "Landasan teori, rumus, dan contoh perhitungan manual (bagian 4 dan 6)",
                "Dapat ditelusuri",
            ],
        ],
        [3.2, 3.8, 5.6, 4.0],
        size=8.5,
    )
    para(
        f"Catatan: RMSE backtest sebesar {bm_rmse:.3f} m (vs {float(v0_data['rmse']):.3f} m pada versi awal) "
        "karena ensemble memuat ketidakpastian offset dan blok yang lebih panjang; sebagai gantinya interval prediksi menjadi terkalibrasi. "
        f"Lonjakan {PEAK_TARGET_TMA:.2f} m tidak lagi menentukan hasil "
        f"(peluang {pc(s_sp)} bila lonjakan dipertahankan vs {pc(p_tgt)} bila dibersihkan).",
        italic=True,
        size=10,
    )

    # ================= 3 Data
    doc.add_heading("3. Data dan Temuan Kualitas Data", level=1)
    n_dibaca = int(ks["n_dibaca"])
    n_seharusnya = max(1, int(ks["n_seharusnya"]))
    para(
        f"Data berisi {_ribu(n_dibaca)} pembacaan ({dt_data['awal']} s.d. {dt_data['akhir']}; "
        f"{n_dibaca / n_seharusnya * 100.0:.1f}% dari 3 pembacaan per hari). "
        "Program memeriksa data secara otomatis dan menemukan hal berikut."
    )
    top5_list = list(dt_data["top5_setelah_harmonisasi"])
    second_highest = (
        float(top5_list[1]["nilai"])
        if len(top5_list) >= 2
        else (float(top5_list[0]["nilai"]) if top5_list else 0.0)
    )
    patahan_label = (
        f"Patahan level pada {hz_data['patahan']}"
        if hz_data["patahan"] is not None
        else "Tidak ditemukan patahan level signifikan"
    )
    patahan_treat = (
        f"Periode setelah patahan ditambah {float(hz_data['offset_datum']):.2f} m; "
        f"ketidakpastiannya (galat baku {se_boot:.2f} m) dirambatkan ke seluruh prediksi."
        if hz_data["patahan"] is not None
        else "Seluruh data berada pada acuan datum yang konsisten; offset = 0.00 m."
    )
    tabel(
        ["Temuan", "Bukti dari data", "Perlakuan di model"],
        [
            [
                f"Status pergeseran kolom 06:00 ({gs['jenis']})",
                f"Korelasi awal {float(gs['korr0']):.3f} menjadi {float(gs['korr']):.4f}; "
                f"selisih rata-rata {float(gs['mae0']):.3f} m menjadi {float(gs['mae']):.3f} m.",
                "Kolom 06:00 diselaraskan otomatis bila terdeteksi pergeseran terhadap 12:00/18:00.",
            ],
            [
                patahan_label,
                f"Loncatan rata-rata bulanan maksimum terdeteksi sebesar {float(hz_data['loncatan_bulanan']):.2f} m.",
                patahan_treat,
            ],
            [
                f"Rekor observasi {float(rekor_raw['nilai']):.2f} m",
                f"Data mentah: {rekor_raw['tanggal']} pukul {rekor_raw['jam']}; setelah koreksi geser menjadi "
                f"{rekor_kor.day} {BULAN_PANJANG[rekor_kor.month - 1]} {rekor_kor.year}. "
                f"Nilai sebelum/sesudahnya {float(ks['sebelum']):.2f} dan {float(ks['sesudah']):.2f} m; "
                f"perubahan harian tipikal {float(ks['median_perubahan_harian']):.2f} m. "
                f"Nilai tertinggi berikutnya {second_highest:.2f} m.",
                f"Lonjakan terisolasi ({n_sp} titik) diganti median 7 hari; skenario tanpa pembersihan tetap dihitung.",
            ],
        ],
        [3.4, 8.6, 4.6],
        size=9,
    )
    rich(
        [
            ("Catatan tanggal rekor. ", True),
            (
                f"Pada data mentah, nilai tertinggi {float(rekor_raw['nilai']):.2f} m tercatat pada "
                f"{rekor_raw['tanggal']} pukul {rekor_raw['jam']}. Setelah koreksi geser kolom 06:00, "
                f"titik tersebut jatuh pada {rekor_kor.day} {BULAN_PANJANG[rekor_kor.month - 1]} {rekor_kor.year}. "
                "Koreksi ini disimpulkan otomatis dari data dan sebaiknya dikonfirmasi ke pengelola data.",
                False,
            ),
        ]
    )

    # ================= 4 Teori
    doc.add_heading("4. Landasan Teori Bootstrap Monte Carlo", level=1)
    doc.add_heading("4.1 Simulasi Monte Carlo", level=2)
    para(
        "Simulasi Monte Carlo menaksir besaran yang sulit dihitung secara analitik dengan membangkitkan banyak realisasi acak "
        "lalu merata-ratakan hasilnya (Metropolis dan Ulam, 1949). Bila Y adalah lintasan TMA masa depan dan h(Y) adalah "
        "besaran yang dicari (misalnya nilai maksimum atau indikator melampaui ambang), maka:"
    )
    rumus("θ = E[h(Y)]  ≈  θ̂ = (1/B) Σ_{b=1}^{B} h(Y_{b})", 1)
    rumus("SE(θ̂) = s / √B,     s² = (1/(B−1)) Σ_{b} (h(Y_{b}) − θ̂)²", 2)
    para(
        "Menurut hukum bilangan besar, θ̂ konvergen ke θ, dan galatnya mengecil sebanding dengan 1/√B. "
        "Untuk peluang melampaui ambang c, h(Y) = 1{M ≥ c} sehingga θ̂ adalah proporsi lintasan yang melampaui c."
    )
    doc.add_heading("4.2 Bootstrap", level=2)
    para(
        "Bootstrap (Efron, 1979) menggantikan distribusi populasi yang tidak diketahui dengan distribusi empiris F̂ₙ dari data, "
        "yang memberi bobot 1/n pada setiap pengamatan. Sampel bootstrap diperoleh dengan penarikan berpengembalian dari F̂ₙ, "
        "sehingga variasi statistik dapat ditaksir tanpa asumsi bentuk distribusi (prinsip plug-in; Efron dan Tibshirani, 1993):"
    )
    rumus("F̂_{n}(x) = (1/n) Σ_{i=1}^{n} 1{x_{i} ≤ x},     ε*_{1}, …, ε*_{n} ~ iid F̂_{n},     θ*_{b} = T(ε*_{1}, …, ε*_{n})", 3)
    doc.add_heading("4.3 Block bootstrap musiman untuk data runtun waktu", level=2)
    para(
        "Data TMA berautokorelasi kuat, sehingga penarikan titik demi titik (iid) menghilangkan kebergantungan antar hari dan "
        "membuat variasi antar-tahun terlalu kecil. Moving block bootstrap (Künsch, 1989) menarik blok berurutan sepanjang ℓ hari. "
        "Pada versi musiman, awal blok hanya boleh diambil dari tanggal historis yang berdekatan musimnya dengan tanggal yang disimulasikan:"
    )
    rumus("B_{i} = (ε̂_{i}, ε̂_{i+1}, …, ε̂_{i+ℓ−1}),     i ∈ S(τ) = { i : d_{sirkular}(doy_{i}, τ) ≤ w }", 4)
    rumus("ρ̂(h) = Σ_{t} (r_{t} − r̄)(r_{t+h} − r̄) / Σ_{t} (r_{t} − r̄)²", 5)
    para(
        f"Panjang blok ℓ harus cukup panjang untuk menampung autokorelasi. Batas awal ditaksir dari ρ̂(h) "
        f"(hari pertama saat ρ̂ < 1/e; di sini {int(md_data['L_acf'])} hari), lalu dikonfirmasi lewat backtest dan kalibrasi maksimum tahunan (bagian 8.3). "
        f"Parameter w = {JENDELA_MUSIM} hari; batas blok diacak per lintasan agar tidak membentuk pola pada tanggal tertentu."
    )
    doc.add_heading("4.4 Model komponen musiman dan residual", level=2)
    rumus("y_{t,s} = μ_{t,s} + ε_{t,s}", 6)
    rumus("μ_{t,s} = β_{0} + Σ_{k=1}^{K} [a_{k} sin(2πkτ_{t}) + b_{k} cos(2πkτ_{t})] + γ_{s}", 7)
    rumus("β̂ = (X^{T}X)^{−1} X^{T}y,     BIC = n·ln(RSS/n) + p·ln(n),     ε̂_{t,s} = y_{t,s} − μ̂_{t,s}", 8)
    para(
        f"Pada persamaan (7), τₜ = (hari ke-n dalam tahun − 1)/365,25, s adalah jam pembacaan (γ₀₆ = 0), "
        f"dan K dipilih dengan BIC (Schwarz, 1978); hasilnya K = {int(md_data['K'])}."
    )
    doc.add_heading("4.5 Simulasi lintasan dan estimator puncak", level=2)
    rumus("y*_{b,t} = μ̂_{t} + ε*_{b,t},     b = 1, …, B", 9)
    rumus("M_{b} = max_{t} y*_{b,t},     t*_{b} = arg max_{t} y*_{b,t}", 10)
    rumus("P̂(M ≥ c) = (1/B) Σ_{b} 1{M_{b} ≥ c},     SE = √( P̂(1−P̂)/B )", 11)
    rumus("Wilson:  [ P̂ + z²/(2B) ± z·√( P̂(1−P̂)/B + z²/(4B²) ) ] / (1 + z²/B)", 12)
    para("Selang Wilson 95% memakai z = 1,96. Bulan, tanggal, dan jam puncak ditaksir dari sebaran t*(b); modus tanggal dicari pada histogram yang dihaluskan dengan jendela ±3 hari:")
    rumus("h̃(d) = Σ_{j=−3}^{3} h(d + j)", "12a")
    doc.add_heading("4.6 Ketidakpastian parameter: Monte Carlo hierarkis", level=2)
    para(
        "Penyetaraan acuan ukur periode pasca-patahan adalah parameter yang ditaksir, bukan konstanta. "
        "Selisih rata-rata bulanan antara periode sebelum dan sesudah patahan menjadi taksiran offset, "
        "dan ketidakpastiannya diperoleh dengan bootstrap per tahun (tahun diacak dalam tiap periode):"
    )
    rumus("δ̂ = (1/12) Σ_{m=1}^{12} ( x̄^{pra}_{m} − x̄^{pasca}_{m} ),     δ*_{j} dari tahun yang diacak ulang", 13)
    rumus("δ_{j} = Q̂_δ( (j − 0,5)/J ),  j = 1, …, J;     P̂ = (1/J) Σ_{j} P̂_{j}", 14)
    para(
        f"Untuk tiap δⱼ (J = {nd} kuantil berstrata), data pasca-patahan digeser, model dilatih ulang, "
        f"dan {_ribu(max(1, n_sim_val // max(nd, 1)))} lintasan disimulasikan. Gabungan seluruh lintasan mewakili hukum probabilitas total."
    )
    doc.add_heading("4.7 Ukuran akurasi dan kalibrasi", level=2)
    rumus("e_{t} = y_{t} − ŷ_{t},     RMSE = √[ (1/n) Σ e_{t}² ]", 15)
    rumus("MAE = (1/n) Σ |e_{t}|,     MAPE = (100/n) Σ |e_{t}| / |y_{t}|", 16)
    rumus("Cakupan = (1/n) Σ 1{ l_{t} ≤ y_{t} ≤ u_{t} }", 17)
    rumus("IS = (u − l) + 20·(l − y)·1{y < l} + 20·(y − u)·1{y > u}", 18)
    rumus("KS = sup_{x} | F̂_{amatan}(x) − F̂_{simulasi}(x) |", 19)
    para(
        "RMSE menghukum galat besar, MAE adalah galat rata-rata mutlak, dan MAPE adalah galat relatif. "
        "Cakupan dan interval score (Gneiting dan Raftery, 2007; skor lebih kecil lebih baik) menilai kualitas interval 90%. "
        "Statistik KS membandingkan sebaran maksimum tahunan teramati dengan hasil simulasi."
    )
    doc.add_heading("4.8 Pembanding nilai ekstrem (Gumbel)", level=2)
    rumus("F(x) = exp{ −exp[ −(x − μ)/σ ] }", 20)
    rumus("P(M ≥ c) = 1 − F(c),     P(M_{5} ≥ c) = 1 − F(c)^{5},     T = 1/(1 − F(c))", 21)
    para(
        f"Distribusi Gumbel (Coles, 2001) dipasang pada {int(gum_data['n'])} maksimum tahunan sebagai pemeriksaan independen. "
        "Karena jumlah tahun historis terbatas, hasilnya bersifat indikatif dan selang kepercayaannya lebar."
    )

    # ================= 5 Prosedur
    doc.add_heading("5. Prosedur yang Diterapkan", level=1)
    bullet("Harmonisasi: ", "koreksi geser kolom 06:00, penyetaraan level datum pasca-patahan (beserta ketidakpastiannya), dan pembersihan lonjakan terisolasi.")
    bullet("Komponen musiman: ", f"regresi harmonik K = {int(md_data['K'])} ditambah efek jam; simpangan residual {float(md_data['rmse_resid']):.2f} m.")
    bullet("Resampling: ", f"seasonal block bootstrap, blok {l_blok_val} hari, jendela musim ±{JENDELA_MUSIM} hari, batas blok diacak per lintasan.")
    bullet("Monte Carlo hierarkis: ", f"{nd} offset berstrata x {max(1, n_sim_val // max(nd, 1))} lintasan = {_ribu(n_sim_val)} lintasan 3 pembacaan per hari untuk {pred_start}-{pred_end} (seed {int(md_data['seed'])}).")
    bullet("Ekstraksi puncak: ", "pembacaan tertinggi tiap lintasan, lalu ringkasan sebaran bulan, tanggal, jam, dan nilainya (juga per tahun).")
    bullet("Validasi: ", "backtest, pemilihan panjang blok, perbandingan dengan puncak teramati, pembanding Gumbel, dan uji konvergensi.")

    # ================= 6 Contoh manual
    doc.add_heading("6. Contoh Perhitungan Manual", level=1)
    doc.add_heading("6.1 Bootstrap miniatur: 4 lintasan, 6 hari, blok 3 hari", level=2)
    cm_tgl = [str(x) for x in cm_data["tanggal"]]
    cm_c = [float(x) for x in cm_data["c"]]
    cm_lb = int(cm_data["Lb"])
    cm_lint: list[dict[str, object]] = list(cm_data["lintasan"])
    if cm_tgl and cm_lint:
        para(
            f"Ambil jam 06:00 pada {cm_tgl[0]} s.d. {cm_tgl[-1]}. Komponen musiman dari persamaan (7) untuk keenam hari: "
            f"μ̂ = [{', '.join(f'{v:.2f}' for v in cm_c)}] m. Tiap lintasan terdiri dari {max(1, len(cm_tgl) // max(cm_lb, 1))} blok residual berurutan ({cm_lb} hari) "
            "yang awalnya dipilih acak dari musim yang sama pada riwayat historis. Lintasan = μ̂ + ε* (persamaan 9)."
        )
        rows_cm: list[list[object]] = []
        for i_c, o_c in enumerate(cm_lint, 1):
            mulai_b = [str(s) for s in o_c["mulai_blok"]]
            res_b = [float(v) for v in o_c["resid"]]
            y_b = [float(v) for v in o_c["y"]]
            rows_cm.append(
                [
                    i_c,
                    " ; ".join(mulai_b),
                    " ".join(f"{v:+.2f}" for v in res_b),
                    " ".join(f"{v:.2f}" for v in y_b),
                    f"{float(o_c['maks']):.2f} (hari ke-{int(o_c['hari_maks'])})",
                ]
            )
        tabel(
            ["b", "Awal blok 1 ; blok 2", "ε* hari 1-6 (m)", "y* = μ̂ + ε* hari 1-6 (m)", "M_b"],
            rows_cm,
            [0.8, 3.9, 4.4, 4.9, 2.6],
            size=8.5,
        )
        mk = [float(o["maks"]) for o in cm_lint]
        k_cm = sum(1 for v in mk if v >= float(cm_data["ambang"]))
        p_cm = k_cm / float(len(mk))
        se_cm = float(np.sqrt(p_cm * (1.0 - p_cm) / float(len(mk))))
        para(
            f"Penaksiran (persamaan 1 dan 11), B = {len(mk)}: rata-rata maksimum = ({' + '.join(f'{v:.2f}' for v in mk)}) / {len(mk)} = {float(cm_data['rata_maks']):.2f} m. "
            f"Peluang melampaui c = {float(cm_data['ambang']):.1f} m: P̂ = {k_cm}/{len(mk)} = {p_cm * 100.0:.0f}%, "
            f"dengan SE = √({p_cm:.2f} x {1.0 - p_cm:.2f} / {len(mk)}) = {se_cm:.2f}. "
            "Galat sebesar itu menunjukkan mengapa simulasi sebenarnya memakai ribuan lintasan."
        )

    doc.add_heading("6.2 Peluang dan galat Monte Carlo pada simulasi penuh", level=2)
    mc_p = float(mc_data["p"])
    mc_b = int(mc_data["B"])
    mc_k = int(mc_data["k"])
    se_mc = float(np.sqrt(mc_p * (1.0 - mc_p) / float(max(mc_b, 1))))
    konv_list: list[dict[str, object]] = list(mc_data["konvergensi"])
    para(
        f"Dari B = {_ribu(mc_b)} lintasan, {mc_k} lintasan memiliki maksimum >= {PEAK_TARGET_TMA:.2f} m. "
        f"Maka P̂ = {mc_k}/{_ribu(mc_b)} = {mc_p * 100.0:.2f}%, "
        f"SE = √({mc_p:.4f} x {1.0 - mc_p:.4f} / {_ribu(mc_b)}) = {se_mc * 100.0:.2f}%, "
        f"dan selang Wilson 95% = [{wilson[0] * 100.0:.1f}%; {wilson[1] * 100.0:.1f}%]. "
        "Konvergensi: "
        + ", ".join(
            f"B = {_ribu(int(d['B']))} -> {float(d['p']) * 100.0:.1f}%"
            for d in konv_list
        )
        + "."
    )

    doc.add_heading("6.3 Ukuran akurasi (RMSE, MAE, MAPE)", level=2)
    cmx: list[dict[str, object]] = list(bt_data["contoh_metrik"])
    if cmx:
        rows_mx: list[list[object]] = []
        se2, sab, sap = 0.0, 0.0, 0.0
        for o_m in cmx:
            akt = float(o_m["aktual"])
            prd = float(o_m["prediksi"])
            err = akt - prd
            rel = abs(err) / abs(akt) if abs(akt) > 0.0 else 0.0
            se2 += err * err
            sab += abs(err)
            sap += rel
            rows_mx.append(
                [
                    str(o_m["tanggal"]),
                    f"{akt:.2f}",
                    f"{prd:.2f}",
                    f"{err:+.2f}",
                    f"{abs(err):.2f}",
                    f"{err * err:.3f}",
                    f"{rel * 100.0:.2f}",
                ]
            )
        n_mx = len(cmx)
        rows_mx.append(["Jumlah", "", "", "", f"{sab:.2f}", f"{se2:.3f}", f"{sap * 100.0:.2f}"])
        tabel(
            ["Tanggal (uji)", "y aktual (m)", "ŷ prediksi (m)", "e = y − ŷ", "|e|", "e²", "|e|/y x 100"],
            rows_mx,
            [3.0, 2.4, 2.6, 2.2, 1.8, 1.8, 2.8],
            size=9,
            tebal_baris=[len(rows_mx) - 1],
        )
        para(
            f"RMSE = √({se2:.3f} / {n_mx}) = {float(np.sqrt(se2 / n_mx)):.2f} m;   "
            f"MAE = {sab:.2f} / {n_mx} = {sab / n_mx:.2f} m;   "
            f"MAPE = {sap * 100.0:.2f} / {n_mx} = {sap * 100.0 / n_mx:.2f}%. "
            "(Contoh ini memakai 4 hari rata-rata harian pada backtest; angka resmi memakai seluruh data uji pada bagian 8.1.)",
            size=10,
        )
    else:
        para("Data uji terlalu pendek untuk menampilkan contoh 4 hari pada pertengahan April.", size=10)

    # ================= 7 Hasil
    doc.add_heading("7. Hasil Prediksi dan Analisis", level=1)
    doc.add_heading("7.1 Grafik garis historis dan prediksi", level=2)
    gambar(
        png_line_bytes,
        lebar_cm,
        f"Gambar 1. Maksimum harian TMA: data historis (biru) menyambung ke prediksi {pred_start}-{pred_end} (merah) dalam satu garis; "
        f"belah ketupat hitam = rekor observasi {float(rekor_raw['nilai']):.2f} m. "
        "Garis merah adalah satu lintasan bootstrap yang puncaknya jatuh pada tanggal modus dan paling dekat dengan rata-rata seluruh lintasan, "
        "sehingga bentuknya setara data historis.",
    )
    tp = pd.Timestamp(str(pr_data["tanggal"]))
    pr_val = float(pr_data["nilai"])
    para(
        f"Pada lintasan representatif, puncak jatuh pada {tp.day} {BULAN_PANJANG[tp.month - 1]} {tp.year} pukul {pr_data['jam']} "
        f"sebesar {pr_val:.2f} m (bintang), yaitu {PEAK_TARGET_TMA - pr_val:.2f} m di bawah acuan {PEAK_TARGET_TMA:.2f} m: "
        "satu lintasan representatif menggambarkan bentuk tipikal, bukan skenario terburuk. "
        "Pola tahunan terbaca jelas: naik pada musim hujan, puncak pada akhir musim hujan, lalu turun pada musim kemarau."
    )
    doc.add_heading("7.2 Waktu terjadinya puncak", level=2)
    gambar(
        png_month_bytes,
        12.5,
        f"Gambar 2. Probabilitas bulan terjadinya TMA tertinggi dalam {n_yr} tahun (batang merah = bulan modus).",
    )
    tabel(
        [
            "Tahun",
            "Bulan modus (peluang)",
            "Tanggal modus",
            "Jam",
            "Median puncak tahunan (m)",
            "Rentang 90% (m)",
            f"P(>= {PEAK_TARGET_TMA:.2f})",
        ],
        [
            [
                int(y["tahun"]),
                f"{BULAN_PANJANG[int(y['bulan_modus']) - 1]} ({pc(float(y['p_bulan_modus']), 0)})",
                str(y["tanggal_modus"]),
                str(y["jam_modus"]),
                f2(float(y["median_maks"])),
                f"{f2(float(y['p05_maks']))} - {f2(float(y['p95_maks']))}",
                pc(float(y["p_ge_target"])),
            ]
            for y in per_tahun_list
        ],
        [1.4, 3.4, 2.6, 1.4, 2.9, 3.0, 1.9],
        size=9,
    )
    tiga = sum(hb[i] for i in (2, 3, 4))
    lima = sum(hb[i] for i in range(1, 6))
    para(
        f"Puncak terkonsentrasi pada akhir musim hujan: Maret-Mei menyumbang {pc(tiga)} dan Februari-Juni {pc(lima)} dari seluruh lintasan. "
        f"Dalam bulan {p_data['bulan_modus_nama']}, tanggal paling sering adalah sekitar {p_data['tanggal_modus_hari']}. "
        "Namun puncak tersebar luas, sehingga tanggal harus dibaca sebagai jendela beberapa minggu, bukan hari tunggal."
    )
    doc.add_heading("7.3 Besaran, peluang, dan uji sensitivitas", level=2)
    tabel(
        [f"Ambang TMA tertinggi {n_yr} tahun", "Peluang tercapai/terlampaui"],
        [
            [f">= {float(k):.2f} m", pc(float(v))]
            for k, v in sorted(prob_ambang.items(), key=lambda kv: float(kv[0]))
        ],
        [6.5, 5.5],
    )
    baris_s: list[list[object]] = [
        ["Model utama", pc(p_tgt), f2(float(nm["median"])), f2(float(nm["p95"]))]
    ]
    for k_s, v_s in sens_data.items():
        if isinstance(v_s, dict):
            baris_s.append(
                [
                    str(k_s),
                    pc(float(v_s["p_target"])),
                    f2(float(v_s["median_maks"])),
                    f2(float(v_s["p95_maks"])),
                ]
            )
    tabel(
        ["Skenario", f"P(>= {PEAK_TARGET_TMA:.2f} m)", "Median puncak (m)", "Persentil 95 (m)"],
        baris_s,
        [7.4, 3.0, 3.2, 3.0],
        size=9.5,
        tebal_baris=[0],
    )
    t_ulang_str = (
        f"sekitar {float(gum_data['periode_ulang']):.0f} tahun"
        if gum_data["periode_ulang"] is not None
        else "sangat jarang"
    )
    para(
        f"Pembanding independen (Gumbel, {int(gum_data['n'])} maksimum tahunan): μ = {float(gum_data['mu']):.2f} m, "
        f"σ = {float(gum_data['sigma']):.2f} m; peluang tahunan melampaui {PEAK_TARGET_TMA:.2f} m = {pc(float(gum_data['p_tahunan']))} "
        f"(periode ulang {t_ulang_str}), sehingga peluang {n_yr} tahun = {pc(float(gum_data['p_5tahun']))} "
        f"(CI 95% {pc(gum_ci[0])}-{pc(gum_ci[1])}).",
        size=10.5,
    )
    doc.add_heading("7.4 Analisis", level=2)
    prob_thn_vals = [float(v) for v in prob_tahun_dict.values()] or [0.0]
    bullet(
        "Waktu puncak cukup pasti, tahunnya tidak. ",
        f"Bulan dan tanggal mengikuti siklus musim ({p_data['bulan_modus_nama']}, sekitar tanggal {p_data['tanggal_modus_hari']}); "
        f"tahun tidak dapat dipilih karena peluangnya hampir sama ({pc(min(prob_thn_vals), 0)}-{pc(max(prob_thn_vals), 0)} per tahun).",
    )
    s_plus = sens_data.get("Offset datum +1 m dari estimasi")
    s_min = sens_data.get("Offset datum -1 m dari estimasi")
    p_plus = float(s_plus["p_target"]) if isinstance(s_plus, dict) else 0.0
    p_min = float(s_min["p_target"]) if isinstance(s_min, dict) else 0.0
    bullet(
        f"Peluang mencapai {PEAK_TARGET_TMA:.2f} m kecil tetapi tidak dapat diabaikan. ",
        f"Sekitar {pc(p_tgt)} dalam {n_yr} tahun. Bila offset dianggap pasti, peluangnya {pc(s_fix)}; "
        f"bila offset +1 m menjadi {pc(p_plus)}; bila -1 m menjadi {pc(p_min)}. Mengonfirmasi acuan ukur adalah langkah paling menentukan.",
    )
    p_blok_vals = [
        float(v["p_target"])
        for k, v in sens_data.items()
        if str(k).startswith("Panjang") and isinstance(v, dict)
    ] + [p_tgt]
    bullet(
        f"Hasil tidak lagi bergantung pada lonjakan {PEAK_TARGET_TMA:.2f} m. ",
        f"Dengan lonjakan dipertahankan atau dibersihkan, peluangnya {pc(s_sp)} vs {pc(p_tgt)}; "
        f"juga stabil terhadap panjang blok ({pc(min(p_blok_vals))}-{pc(max(p_blok_vals))}).",
    )
    efek_jam_dict = dict(res["efek_jam"]) if isinstance(res["efek_jam"], dict) else {}
    efek_12 = abs(float(efek_jam_dict.get("12:00", 0.0)))
    bullet(
        "Jam hampir tidak terbedakan. ",
        f"{nama_jam[urut_jam[0]]} unggul ({pc(jam_p[urut_jam[0]], 0)}) karena selisih rata-rata antar jam hanya sekitar {efek_12:.2f} m; "
        "jangan menafsirkannya sebagai hasil yang tajam.",
    )
    bullet(
        "Model tidak memiliki batas fisik atas. ",
        f"Persentil 95 puncak ({f2(float(nm['p95']))} m) dan nilai maksimum simulasi ({f2(float(nm['maks']))} m) dapat melampaui batas fisik waduk "
        "(misalnya elevasi puncak pelimpah). Bila batas itu diketahui, gunakan parameter batas_atas.",
    )
    bullet(
        "Praktis: ",
        f"perlakukan pertengahan {p_data['bulan_modus_nama']} sebagai saat paling berisiko muka air tertinggi, dengan jendela waspada Maret hingga Mei.",
    )

    # ================= 8 Validasi
    doc.add_heading("8. Validasi dan Akurasi (RMSE, MAE, MAPE)", level=1)
    doc.add_heading("8.1 Backtest utama dan dalam-sampel", level=2)
    para(
        f"Model dilatih pada {bt_data['periode_latih']} lalu menguji {bt_data['periode_uji']} dengan rata-rata ensemble "
        f"{_ribu(int(bt_data['n_sim']))} lintasan. Semua parameter (geser, offset, K, residual) hanya diestimasi dari data latih."
    )

    def br_row(nama_uji: str, m_obj: Mapping[str, object]) -> list[str]:
        return [
            nama_uji,
            f"{float(m_obj['RMSE']):.3f}",
            f"{float(m_obj['MAE']):.3f}",
            f"{float(m_obj['MAPE']):.3f}",
            _ribu(int(m_obj["n"])),
        ]

    tabel(
        ["Uji", "RMSE (m)", "MAE (m)", "MAPE (%)", "n"],
        [
            br_row(f"Backtest {bt_data['periode_uji']}, per pembacaan", bm),
            br_row(f"Backtest {bt_data['periode_uji']}, rata-rata harian", dict(bt_data["model_harian"])),
            br_row(f"Backtest {bt_data['periode_uji']}, rata-rata bulanan", dict(bt_data["model_bulanan"])),
            br_row("Pembanding: rata-rata latih konstan", bb),
            br_row("Dalam-sampel historis, per pembacaan", dict(ins_data["per_pembacaan"])),
            br_row("Dalam-sampel historis, rata-rata harian", dict(ins_data["harian"])),
        ],
        [7.4, 2.2, 2.2, 2.4, 2.4],
        size=9.5,
        tebal_baris=[0],
    )
    para(
        f"Kesalahan model per pembacaan: RMSE {bm_rmse:.2f} m, MAE {float(bm['MAE']):.2f} m, MAPE {float(bm['MAPE']):.2f}%, "
        f"sekitar {perbaikan:.0f}% lebih kecil (RMSE) dibanding pembanding rata-rata konstan. "
        f"Interval 90% menangkap {float(bt_data['cakupan_interval_90']):.1f}% data uji (target 90%)."
    )

    doc.add_heading("8.2 Backtest berulang (rolling origin, 1 tahun ke depan)", level=2)
    fl_raw = res["folds"]
    fl: list[dict[str, object]] = list(fl_raw) if isinstance(fl_raw, list) else []
    if fl:
        rows_fl: list[list[object]] = [
            [
                f"Latih s.d. {str(f['latih_s_d'])[:4]}, uji {f['uji']}",
                f"{float(f['RMSE']):.3f}",
                f"{float(f['MAE']):.3f}",
                f"{float(f['MAPE']):.3f}",
                f"{float(f['rmse_pembanding']):.3f}",
                f"{float(f['cakupan']):.0f}%",
                f"{float(f['skor']):.2f}",
            ]
            for f in fl
        ]
        rows_fl.append(
            [
                "Rata-rata",
                f"{float(np.mean([float(f['RMSE']) for f in fl])):.3f}",
                f"{float(np.mean([float(f['MAE']) for f in fl])):.3f}",
                f"{float(np.mean([float(f['MAPE']) for f in fl])):.3f}",
                f"{float(np.mean([float(f['rmse_pembanding']) for f in fl])):.3f}",
                f"{float(np.mean([float(f['cakupan']) for f in fl])):.0f}%",
                f"{float(np.mean([float(f['skor']) for f in fl])):.2f}",
            ]
        )
        tabel(
            ["Lipatan", "RMSE (m)", "MAE (m)", "MAPE (%)", "RMSE pembanding", "Cakupan 90%", "Interval score"],
            rows_fl,
            [5.0, 1.8, 1.8, 1.9, 2.3, 1.9, 1.9],
            size=9,
            tebal_baris=[len(rows_fl) - 1],
        )
    else:
        para("Rentang data historis belum mencukupi untuk backtest berulang multi-tahun.", size=10)

    doc.add_heading("8.3 Pemilihan panjang blok", level=2)
    if pilih_list:
        rows_pl: list[list[object]] = [
            [
                int(d["L"]),
                f"{float(d['cakupan']):.1f}%",
                f"{float(d['skor']):.3f}",
                f"{float(d['rmse']):.3f}",
                f"{float(d['ks']):.3f}",
                f"{float(d['p_ks']):.2f}",
                f"{float(d['median_maks_tahunan']):.2f}",
            ]
            for d in pilih_list
        ]
        ib = [i for i, d in enumerate(pilih_list) if int(d["L"]) == l_blok_val]
        tabel(
            ["ℓ (hari)", "Cakupan 90%", "Interval score", "RMSE (m)", "KS puncak tahunan", "p-KS", "Median puncak tahunan simulasi (m)"],
            rows_pl,
            [1.7, 2.3, 2.4, 2.0, 2.8, 1.6, 3.8],
            size=9,
            tebal_baris=ib,
        )
        p_ks_str = f"{float(l_row['p_ks']):.2f}" if l_row is not None else "—"
        para(
            f"Median puncak tahunan teramati = {float(np.median(mx_obs)):.2f} m. "
            f"Aturan pemilihan: ambil ℓ dengan KS terkecil di antara ℓ yang interval score-nya dalam 5% dari terbaik, "
            f"yaitu ℓ = {l_blok_val} hari (p-KS = {p_ks_str}).",
            size=10.5,
        )
    else:
        para(f"Panjang blok dipilih langsung dari peluruhan ACF sebesar ℓ = {l_blok_val} hari.", size=10.5)

    doc.add_heading(f"8.4 Kesesuaian waktu puncak dengan {len(hp)} puncak tahunan teramati", level=2)
    if hp:
        rows_hp: list[list[object]] = [
            [int(o["tahun"]), str(o["tanggal"]), str(o["jam"]), f"{float(o['nilai']):.2f}"]
            for o in hp
        ]
        tabel(["Tahun", "Tanggal puncak teramati", "Jam", "TMA puncak (m)"], rows_hp, [2.2, 5.0, 2.2, 3.4], size=9)
        obs_bln = np.bincount([int(o["bulan"]) for o in hp], minlength=13)[1:]
        grp = [
            ("Februari", [1]),
            ("Maret", [2]),
            ("April", [3]),
            ("Mei", [4]),
            ("Juni", [5]),
            ("Bulan lain", [0, 6, 7, 8, 9, 10, 11]),
        ]
        rows_grp: list[list[object]] = [
            [n_g, int(sum(int(obs_bln[i]) for i in ix)), f"{sum(hbt[i] for i in ix) * len(hp):.1f}"]
            for n_g, ix in grp
        ]
        tabel(
            ["Bulan", f"Teramati (dari {len(hp)} tahun)", f"Diharapkan model ({len(hp)} x peluang)"],
            rows_grp,
            [4.0, 4.6, 5.6],
            size=9,
        )
        lo_m = float(np.mean([float(y["p05_maks"]) for y in per_tahun_list])) if per_tahun_list else 0.0
        hi_m = float(np.mean([float(y["p95_maks"]) for y in per_tahun_list])) if per_tahun_list else 0.0
        dalam = int(np.sum((mx_obs >= lo_m) & (mx_obs <= hi_m)))
        mj = sum(hbt[i] for i in (2, 3, 4, 5)) * len(hp)
        para(
            f"Sebanyak {int(sum(int(obs_bln[i]) for i in (2, 3, 4, 5)))} dari {len(hp)} puncak teramati jatuh pada Maret-Juni "
            f"(harapan model {mj:.1f} dari {len(hp)}). Nilai puncak tahunan teramati bermedian {float(np.median(mx_obs)):.2f} m, "
            f"sedangkan median model {float(np.mean([float(y['median_maks']) for y in per_tahun_list])):.2f} m; "
            f"{dalam} dari {len(hp)} puncak teramati berada di dalam rentang 90% model ({lo_m:.2f}-{hi_m:.2f} m).",
            size=10.5,
        )

    doc.add_heading("8.5 Galat Monte Carlo", level=2)
    para(
        f"Dengan B = {_ribu(mc_b)}, galat baku estimasi P(>= {PEAK_TARGET_TMA:.2f} m) adalah {float(mc_data['se']) * 100.0:.2f} poin persen. "
        "Estimasi pada uji konvergensi: "
        + ", ".join(f"{float(d['p']) * 100.0:.1f}%" for d in konv_list)
        + f", sehingga B = {_ribu(mc_b)} memadai untuk presisi estimasi.",
        size=10.5,
    )
    rich(
        [
            ("Batas tafsir akurasi: ", True),
            (
                f"RMSE, MAE, dan MAPE menilai ketepatan level TMA, bukan ketepatan tanggal puncak. "
                f"Waktu puncak hanya dapat diuji pada {len(hp)} puncak tahunan, sehingga bersifat indikatif.",
                False,
            ),
        ]
    )

    # ================= 9 Keterbatasan
    doc.add_heading("9. Keterbatasan", level=1)
    bullet("Penyetaraan acuan ukur pasca-patahan adalah asumsi ", "bahwa pola musiman kedua periode setara. Bila acuan sebenarnya diketahui, konfirmasi offset ke pengelola data.")
    bullet("Koreksi geser 06:00 dan pembersihan lonjakan ", "disimpulkan otomatis dari data; keduanya dapat dikonfigurasi ulang.")
    bullet("Model mengasumsikan iklim dan pola operasi waduk stasioner ", f"selama {pred_start}-{pred_end}; perubahan kebijakan operasi, banjir ekstrem, atau perubahan sensor tidak tercakup, dan tidak ada batas fisik atas.")
    bullet(f"Riwayat terbatas ({len(hp)} tahun), ", "sehingga kejadian yang jauh melampaui riwayat tidak terwakili oleh bootstrap dan pembanding Gumbel memiliki selang yang lebar.")

    # ================= 10 Referensi
    doc.add_heading("10. Referensi", level=1)
    for r_ref in (
        "Coles, S. (2001). An Introduction to Statistical Modeling of Extreme Values. Springer.",
        "Efron, B. (1979). Bootstrap methods: another look at the jackknife. Annals of Statistics, 7(1), 1-26.",
        "Efron, B., dan Tibshirani, R. J. (1993). An Introduction to the Bootstrap. Chapman and Hall.",
        "Gneiting, T., dan Raftery, A. E. (2007). Strictly proper scoring rules, prediction, and estimation. Journal of the American Statistical Association, 102, 359-378.",
        "Künsch, H. R. (1989). The jackknife and the bootstrap for general stationary observations. Annals of Statistics, 17(3), 1217-1241.",
        "Metropolis, N., dan Ulam, S. (1949). The Monte Carlo method. Journal of the American Statistical Association, 44, 335-341.",
        "Politis, D. N., dan Romano, J. P. (1994). The stationary bootstrap. Journal of the American Statistical Association, 89, 1303-1313.",
        "Schwarz, G. (1978). Estimating the dimension of a model. Annals of Statistics, 6(2), 461-464.",
    ):
        para(r_ref, size=10, after=2)

    doc.add_heading("Lampiran: berkas keluaran program", level=1)
    para(
        "Grafik_Garis_TMA.png, Grafik_Sebaran_Bulan_Puncak.png, Hasil_Prediksi_TMA.xlsx "
        "(prediksi harian, puncak per tahun, sebaran bulan, akurasi, backtest berulang, pemilihan panjang blok, puncak tahunan teramati), "
        "hasil_prediksi.parquet, dan Analisis_Prediksi_TMA_Bootstrap_MonteCarlo.docx.",
        size=10,
    )

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _paths_to_sim_matrix(
    paths: npt.NDArray[np.float64],
    tgl_f: pd.DatetimeIndex,
    fut_df: pd.DataFrame,
) -> npt.NDArray[np.float64]:
    """Convert 3D `paths` (n_sim, n_days, 3) into 2D `sim_matrix` (len(fut_df), n_sim)."""
    fut_dates_col = pd.to_datetime(
        dict(year=fut_df["Tahun"], month=fut_df["Bulan"], day=fut_df["Hari"])
    )
    date_to_idx: dict[pd.Timestamp, int] = {
        pd.Timestamp(d): idx for idx, d in enumerate(tgl_f)
    }
    slot_to_idx: dict[str, int] = {sl: idx for idx, sl in enumerate(SLOTS)}
    fut_waktu_col = "Waktu_clean" if "Waktu_clean" in fut_df.columns else "Waktu"

    n_steps = len(fut_df)
    n_sim = int(paths.shape[0])
    sim_matrix: npt.NDArray[np.float64] = np.empty((n_steps, n_sim), dtype=float)
    for row_idx in range(n_steps):
        d_idx = date_to_idx[pd.Timestamp(fut_dates_col.iloc[row_idx])]
        w_val = str(fut_df[fut_waktu_col].iloc[row_idx]).strip()[:5]
        s_idx = slot_to_idx.get(w_val)
        if s_idx is not None:
            sim_matrix[row_idx, :] = paths[:, d_idx, s_idx]
        else:
            sim_matrix[row_idx, :] = np.mean(paths[:, d_idx, :], axis=1)
    return sim_matrix


def _dataframe_to_parquet_bytes(df: pd.DataFrame) -> bytes:
    """Serialize a DataFrame to in-memory Parquet bytes."""
    buf = io.BytesIO()
    df.to_parquet(buf, index=False)
    return buf.getvalue()


def _dataframes_to_excel_bytes(sheets: dict[str, pd.DataFrame]) -> bytes:
    """Serialize multiple DataFrames into an in-memory multi-sheet Excel workbook."""
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        for sheet_name, df in sheets.items():
            df.to_excel(writer, sheet_name=sheet_name, index=False)
    return buf.getvalue()


PG_SUMMARY_COLUMNS: list[str] = [
    "Datetime",
    "Tahun",
    "Bulan",
    "Bulan_Nama",
    "Hari",
    "Waktu_clean",
    "Mean",
    "P05",
    "P95",
    "Max_Sim",
    "run_id",
    "ingested_at",
]


def run_mc_tma_transform(
    raw_df: Optional[pd.DataFrame] = None,
    fut_df: Optional[pd.DataFrame] = None,
    run_id: Optional[str] = None,
    n_sim: int = DEFAULT_N_SIMULATIONS,
    seed: int = DEFAULT_SEED,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    forecast_years: Optional[int] = None,
    jam_list: Optional[Sequence[str]] = None,
    config: Optional[ConfigProtocol] = None,
    if_exists: IfExistsMode = "append",
    upload_plot: bool = False,
    upload_parquet: bool = False,
    bersih: bool = True,
    batas_atas: Optional[float] = None,
) -> pd.DataFrame:
    """Execute the TMA Hierarchical Seasonal Moving-Block Bootstrap Monte Carlo transform:
    1. Read `raw.tma_input` -> diagnose & harmonize (06:00 shift, datum break, isolated spikes)
    2. Select optimal block length & run Hierarchical Seasonal Moving-Block Bootstrap Monte Carlo
    3. Compute backtest accuracy, rolling-origin folds, sensitivity, Gumbel benchmark, MC error
    4. Persist summary to Postgres `intermediate.mc_tma_summary` and `run_metrics`
    5. Upload in-memory artifacts under `<bucket>/mc_tma/<run_id>/<filename>`:
       - `mc-plots`: `Grafik_Garis_TMA.png`, `Grafik_Sebaran_Bulan_Puncak.png`
       - `mc-parquet`: `Analisis_Prediksi_TMA_Bootstrap_MonteCarlo.docx`,
         `Hasil_Prediksi_TMA.xlsx` (7 sheets), `hasil_prediksi.parquet`
    """
    resolved_run_id = run_id if run_id is not None else str(uuid.uuid4())
    resolved_config: Optional[ConfigProtocol] = config

    if raw_df is not None:
        source_df = raw_df
    else:
        if resolved_config is None:
            resolved_config = load_config()
        source_df = read_table_from_postgres(
            "raw.tma_input", config=resolved_config, run_id=resolved_run_id
        )

    raw_parsed_df = _parse_raw_tma_df(source_df)
    hist_df = prepare_historical_tma(source_df)
    if len(hist_df) < MIN_RECOMMENDED_ROWS:
        print(
            "WARNING: You uploaded fewer than 100 rows. "
            "Please upload a full dataset for realistic Monte Carlo results."
        )

    # Build daily grid from RAW unshifted observations (identical to baca_data)
    raw_grid = _build_daily_grid(raw_parsed_df, value_col="TMA (m)")
    if raw_grid.empty or pd.isna(raw_grid.index.max()):
        raise ValueError(
            f"No valid historical TMA rows found for run_id={resolved_run_id!r}. "
            "Ensure raw ingestion (dag_ingest_raw) succeeded before running mc_tma."
        )
    akhir = pd.Timestamp(raw_grid.index.max())

    if fut_df is not None:
        target_fut_df = fut_df
    else:
        resolved_horizon = (
            int(forecast_years)
            if forecast_years is not None
            else (
                int(resolved_config.monte_carlo.forecast_years)
                if resolved_config is not None
                else 5
            )
        )
        resolved_horizon = max(1, resolved_horizon)

        if start_date is not None:
            resolved_start_date = start_date
            start_year = int(pd.Timestamp(start_date).year)
        else:
            start_year = int(akhir.year) + 1
            resolved_start_date = f"{start_year}-01-01"

        if end_date is not None:
            resolved_end_date = end_date
        else:
            end_year = start_year + resolved_horizon - 1
            resolved_end_date = f"{end_year}-12-31"

        target_fut_df = build_future_calendar(
            start_date=resolved_start_date,
            end_date=resolved_end_date,
            jam_list=jam_list,
        )

    g_h, prm = _siapkan_data(raw_grid, akhir, seed=seed)
    fut_dates_col = pd.to_datetime(
        dict(
            year=target_fut_df["Tahun"],
            month=target_fut_df["Bulan"],
            day=target_fut_df["Hari"],
        )
    )
    tgl_f = pd.date_range(fut_dates_col.min(), fut_dates_col.max(), freq="D")
    l_pilih, pilih_l_rows = _pilih_panjang_blok_detail(
        raw_grid, g_h, prm, bersih, akhir, tgl_f, seed
    )

    rng = np.random.default_rng(seed)
    ens = _ensemble(g_h, prm, bersih, akhir, tgl_f, n_sim, l_pilih, rng)
    paths = ens["paths"]
    if batas_atas is not None:
        paths = np.minimum(paths, float(batas_atas))
        ens["paths"] = paths

    sim_all = _paths_to_sim_matrix(paths, tgl_f, target_fut_df)
    summary_df = summarize_tma_simulations(
        target_fut_df, sim_all, run_id=resolved_run_id
    )

    if _supports_backtest(raw_grid):
        bt = _backtest(
            raw_grid,
            seed + 4,
            bersih,
            TRAIN_END_BACKTEST,
            TEST_START_BACKTEST,
            str(akhir.date()),
            block_len=l_pilih,
            n_sim=min(n_sim, N_SIM_BACKTEST),
            base_seed=seed,
        )
        bt_m = bt["model_per_pembacaan"]
        metrics: TmaEvaluationMetrics = {
            "RMSE_m": bt_m["RMSE_m"],
            "MAE_m": bt_m["MAE_m"],
            "MAPE_pct": bt_m["MAPE_pct"],
            "n_observasi": bt_m["n_observasi"],
            "PICP_pct": bt["cakupan_interval_90"],
        }
    else:
        metrics = evaluate_historical_accuracy(hist_df, summary_df)
        fallback_acc: AccuracyMetrics = {
            "RMSE_m": metrics["RMSE_m"],
            "MAE_m": metrics["MAE_m"],
            "MAPE_pct": metrics["MAPE_pct"],
            "n_observasi": metrics["n_observasi"],
        }
        bt = {
            "periode_latih": f"{raw_grid.index.min().date()} s.d. {akhir.date()}",
            "periode_uji": f"{raw_grid.index.min().date()} s.d. {akhir.date()}",
            "L_blok": l_pilih,
            "K_harmonik": ens["fit"]["K"],
            "n_sim": int(paths.shape[0]),
            "model_per_pembacaan": fallback_acc,
            "model_harian": fallback_acc,
            "model_bulanan": fallback_acc,
            "baseline_per_pembacaan": fallback_acc,
            "baseline_bulanan": fallback_acc,
            "cakupan_interval_90": metrics["PICP_pct"],
            "skor_interval": 0.0,
            "contoh_metrik": [],
        }

    pg_summary_df = summary_df[PG_SUMMARY_COLUMNS].copy()
    load_dataframe_to_postgres(
        pg_summary_df,
        "intermediate.mc_tma_summary",
        config=resolved_config,
        if_exists=if_exists,
        index=False,
    )

    resolved_forecast_years = int(target_fut_df["Tahun"].nunique())
    metrics_df = pd.DataFrame(
        [
            {
                "run_id": resolved_run_id,
                "forecast_method": "monte_carlo_tma",
                "forecast_years": resolved_forecast_years,
                "num_simulations": int(n_sim),
                "random_seed": int(seed),
                "mae": float(metrics["MAE_m"]),
                "rmse": float(metrics["RMSE_m"]),
                "mape": float(metrics["MAPE_pct"]),
                "created_at": datetime.now(timezone.utc),
            }
        ]
    )
    load_dataframe_to_postgres(
        metrics_df,
        "run_metrics",
        config=resolved_config,
        if_exists="append",
        index=False,
    )

    if upload_plot or upload_parquet:
        if resolved_config is None:
            resolved_config = load_config()

        g_clean = ens["g"]
        fit_main = ens["fit"]
        diganti = _bersihkan_spike(g_h)[1] if bersih else []
        spikes = _deteksi_spike(raw_grid)

        i_max_raw = raw_parsed_df["TMA (m)"].idxmax()
        rekor_row = raw_parsed_df.loc[i_max_raw]
        rekor_ts_raw = pd.Timestamp(
            year=int(rekor_row["Tahun"]),
            month=int(rekor_row["Bulan"]),
            day=int(rekor_row["Hari"]),
        )
        rekor_jam_raw = str(rekor_row["Waktu_clean"])
        rekor_val_raw = float(rekor_row["TMA (m)"])
        rekor_mentah: dict[str, object] = {
            "tanggal": str(rekor_ts_raw.date()),
            "jam": rekor_jam_raw,
            "nilai": rekor_val_raw,
        }
        tgl_rekor = rekor_ts_raw
        gs_rekor = prm["geser_0600"]
        if rekor_jam_raw == "06:00" and gs_rekor["jenis"] == "bulan":
            tgl_rekor = tgl_rekor + pd.DateOffset(months=gs_rekor["nilai"])
        elif rekor_jam_raw == "06:00" and gs_rekor["jenis"] == "hari":
            tgl_rekor = tgl_rekor + pd.Timedelta(days=gs_rekor["nilai"])
        prev_ts = tgl_rekor - pd.Timedelta(days=1)
        next_ts = tgl_rekor + pd.Timedelta(days=1)
        sebelum_val = (
            float(g_h.loc[prev_ts, rekor_jam_raw])
            if prev_ts in g_h.index and rekor_jam_raw in g_h.columns and not pd.isna(g_h.loc[prev_ts, rekor_jam_raw])
            else rekor_val_raw
        )
        sesudah_val = (
            float(g_h.loc[next_ts, rekor_jam_raw])
            if next_ts in g_h.index and rekor_jam_raw in g_h.columns and not pd.isna(g_h.loc[next_ts, rekor_jam_raw])
            else rekor_val_raw
        )
        diff_12 = g_h["12:00"].diff().abs().dropna()
        med_chg = float(diff_12.median()) if not diff_12.empty else 0.0
        ranking = g_h.stack().sort_values(ascending=False)
        top5: list[dict[str, object]] = [
            {
                "tanggal": str(pd.Timestamp(t[0]).date()),
                "jam": str(t[1]),
                "nilai": float(v),
            }
            for t, v in ranking.head(5).items()
        ]

        fit_in = _prediksi_musiman(fit_main, pd.DatetimeIndex(g_clean.index))
        ins = _safe_metrik(g_clean[SLOTS].to_numpy(dtype=float), fit_in)
        ins_d = _safe_metrik(
            np.nanmean(g_clean[SLOTS].to_numpy(dtype=float), axis=1),
            np.mean(fit_in, axis=1),
        )
        efek_jam: dict[str, float] = {
            "12:00": float(fit_main["beta"][-2]) if len(fit_main["beta"]) >= 2 else 0.0,
            "18:00": float(fit_main["beta"][-1]) if len(fit_main["beta"]) >= 1 else 0.0,
        }

        apk = _analisis_puncak(paths, tgl_f, target=PEAK_TARGET_TMA)
        mcerr = _galat_mc(apk["vmax"], PEAK_TARGET_TMA, np.random.default_rng(seed + 5))
        hist_pk = _puncak_historis(g_clean)
        n_yr_pred = max(1, int(tgl_f[-1].year) - int(tgl_f[0].year) + 1)
        gum = _cek_gumbel(
            [float(o["nilai"]) for o in hist_pk],
            PEAK_TARGET_TMA,
            n_tahun=n_yr_pred,
        )
        contoh = _contoh_manual(ens, start_year=int(tgl_f[0].year))

        i_rep = _pilih_lintasan_representatif_paths(paths, tgl_f, apk)
        path_rep = paths[i_rep]

        png_line_bytes, puncak_rep = render_tma_line_chart_png(
            g_h=g_h,
            tgl_f=tgl_f,
            path_rep=path_rep,
            rekor=(tgl_rekor, rekor_val_raw, rekor_jam_raw),
            n_hist_rows=len(hist_df),
        )
        png_month_bytes = render_tma_peak_month_png(
            ap=apk, n_sim=int(paths.shape[0]), n_years=n_yr_pred
        )

        if upload_plot:
            put_bytes(
                data=png_line_bytes,
                object_key=f"mc_tma/{resolved_run_id}/Grafik_Garis_TMA.png",
                bucket="mc-plots",
                content_type=PNG_CONTENT_TYPE,
                config=resolved_config,
            )
            put_bytes(
                data=png_month_bytes,
                object_key=f"mc_tma/{resolved_run_id}/Grafik_Sebaran_Bulan_Puncak.png",
                bucket="mc-plots",
                content_type=PNG_CONTENT_TYPE,
                config=resolved_config,
            )

        if upload_parquet or upload_plot:
            # Sensitivity scenarios
            sens: dict[str, SensitivityRow] = {}
            n_sens = min(n_sim, 1000)

            def _run_sk(
                nama: str,
                g_in: pd.DataFrame,
                prm_in: HarmonisasiParams,
                bers_in: bool,
                tend_in: pd.Timestamp,
                sk_seed: int,
                lx: Optional[int] = None,
            ) -> None:
                e_s = _ensemble(
                    g_in,
                    prm_in,
                    bers_in,
                    tend_in,
                    tgl_f,
                    n_sens,
                    lx if lx is not None else l_pilih,
                    np.random.default_rng(sk_seed),
                )
                vm = np.max(e_s["paths"].reshape(e_s["paths"].shape[0], -1), axis=1)
                sens[nama] = {
                    "p_target": float(np.mean(vm >= PEAK_TARGET_TMA)),
                    "median_maks": float(np.median(vm)),
                    "p95_maks": float(np.quantile(vm, 0.95)),
                }

            for lx_c in (60, 120):
                if lx_c != l_pilih and len(g_h) >= lx_c:
                    _run_sk(
                        f"Panjang blok {lx_c} hari",
                        g_h,
                        prm,
                        bersih,
                        akhir,
                        seed + 20 + lx_c,
                        lx=lx_c,
                    )
            prm_fix: HarmonisasiParams = {
                "patahan": prm["patahan"],
                "loncatan_bulanan": prm["loncatan_bulanan"],
                "geser_0600": prm["geser_0600"],
                "offset_datum": prm["offset_datum"],
                "se_offset_bulanan": prm["se_offset_bulanan"],
                "offset_se_bootstrap": prm["offset_se_bootstrap"],
                "offset_ci95": prm["offset_ci95"],
                "n_bulan_offset": prm["n_bulan_offset"],
                "draws": None,
            }
            _run_sk(
                "Offset tetap (tanpa ketidakpastian offset)",
                g_h,
                prm_fix,
                bersih,
                akhir,
                seed + 21,
            )
            if bersih:
                _run_sk(
                    "Lonjakan 138.96 dipertahankan di data",
                    g_h,
                    prm,
                    False,
                    akhir,
                    seed + 22,
                )
            brk_str = prm["patahan"]
            if brk_str is not None:
                brk_ts = pd.Timestamp(brk_str)
                for d_off in (-1.0, 1.0):
                    g2 = g_h.copy()
                    g2.loc[brk_ts:] = g2.loc[brk_ts:] + d_off
                    _run_sk(
                        f"Offset datum {d_off:+.0f} m dari estimasi",
                        g2,
                        prm_fix,
                        bersih,
                        akhir,
                        seed + 23,
                    )
                pre_end = brk_ts - pd.Timedelta(days=1)
                if len(g_h.loc[:pre_end]) >= 10:
                    prm_pre: HarmonisasiParams = {
                        **prm_fix,
                        "patahan": None,
                    }
                    _run_sk(
                        "Hanya data pra-patahan (tanpa penyetaraan)",
                        g_h,
                        prm_pre,
                        bersih,
                        pre_end,
                        seed + 24,
                    )

            # Rolling-origin folds
            folds: list[FoldResult] = []
            for te, a0, a1 in (
                ("2022-12-31", "2023-01-01", "2023-12-31"),
                ("2023-12-31", "2024-01-01", "2024-12-31"),
                ("2024-12-31", "2025-01-01", "2025-12-31"),
            ):
                if _supports_fold(raw_grid, te, a0, a1):
                    r_f = _backtest(
                        raw_grid,
                        seed + 30,
                        bersih,
                        te,
                        a0,
                        a1,
                        block_len=l_pilih,
                        n_sim=min(n_sim, 500),
                        base_seed=seed,
                    )
                    m_f = r_f["model_per_pembacaan"]
                    folds.append(
                        {
                            "latih_s_d": te,
                            "uji": a1[:4],
                            "RMSE": float(m_f["RMSE_m"]),
                            "MAE": float(m_f["MAE_m"]),
                            "MAPE": float(m_f["MAPE_pct"]),
                            "rmse_pembanding": float(
                                r_f["baseline_per_pembacaan"]["RMSE_m"]
                            ),
                            "cakupan": float(r_f["cakupan_interval_90"]),
                            "skor": float(r_f["skor_interval"]),
                        }
                    )

            # 7-sheet Excel workbook
            dm_paths = np.mean(paths, axis=2)
            tab_harian = pd.DataFrame(
                {
                    "Tanggal": tgl_f.date,
                    "TMA_ensemble_06:00": np.mean(paths[:, :, 0], axis=0),
                    "TMA_ensemble_12:00": np.mean(paths[:, :, 1], axis=0),
                    "TMA_ensemble_18:00": np.mean(paths[:, :, 2], axis=0),
                    "TMA_rata_ensemble_harian": np.mean(dm_paths, axis=0),
                    "P05_harian": np.quantile(dm_paths, 0.05, axis=0),
                    "P95_harian": np.quantile(dm_paths, 0.95, axis=0),
                    "Lintasan_representatif_06:00": path_rep[:, 0],
                    "Lintasan_representatif_12:00": path_rep[:, 1],
                    "Lintasan_representatif_18:00": path_rep[:, 2],
                }
            ).round(3)

            pt_df = pd.DataFrame(apk["per_tahun"])
            if not pt_df.empty and "bulan_modus" in pt_df.columns:
                pt_df["bulan_modus"] = pt_df["bulan_modus"].map(
                    lambda m_idx: BULAN_PANJANG[int(m_idx) - 1]
                )
            bulan_tab = pd.DataFrame(
                {
                    "Bulan": BULAN_PANJANG,
                    "Probabilitas_puncak_%": np.array(apk["hist_bulan"], dtype=float)
                    * 100.0,
                }
            ).round(2)

            bt_legacy: dict[str, object] = {
                "periode_latih": bt["periode_latih"],
                "periode_uji": bt["periode_uji"],
                "L_blok": bt["L_blok"],
                "K_harmonik": bt["K_harmonik"],
                "n_sim": bt["n_sim"],
                "model_per_pembacaan": _metric_to_legacy_dict(bt["model_per_pembacaan"]),
                "model_harian": _metric_to_legacy_dict(bt["model_harian"]),
                "model_bulanan": _metric_to_legacy_dict(bt["model_bulanan"]),
                "baseline_per_pembacaan": _metric_to_legacy_dict(
                    bt["baseline_per_pembacaan"]
                ),
                "baseline_bulanan": _metric_to_legacy_dict(bt["baseline_bulanan"]),
                "cakupan_interval_90": bt["cakupan_interval_90"],
                "skor_interval": bt["skor_interval"],
                "contoh_metrik": bt["contoh_metrik"],
            }
            ins_legacy = _metric_to_legacy_dict(ins)
            ins_d_legacy = _metric_to_legacy_dict(ins_d)

            akur_df = pd.DataFrame(
                [
                    {
                        "Uji": f"Backtest {bt['periode_uji']} (per pembacaan)",
                        **_metric_to_legacy_dict(bt["model_per_pembacaan"]),
                    },
                    {
                        "Uji": f"Backtest {bt['periode_uji']} (rata-rata harian)",
                        **_metric_to_legacy_dict(bt["model_harian"]),
                    },
                    {
                        "Uji": f"Backtest {bt['periode_uji']} (rata-rata bulanan)",
                        **_metric_to_legacy_dict(bt["model_bulanan"]),
                    },
                    {
                        "Uji": "Pembanding: rata-rata latih konstan (per pembacaan)",
                        **_metric_to_legacy_dict(bt["baseline_per_pembacaan"]),
                    },
                    {"Uji": "Dalam-sampel historis (per pembacaan)", **ins_legacy},
                    {"Uji": "Dalam-sampel historis (rata-rata harian)", **ins_d_legacy},
                ]
            ).round(4)

            folds_df = (
                pd.DataFrame(folds).round(4)
                if folds
                else pd.DataFrame(
                    columns=[
                        "latih_s_d",
                        "uji",
                        "RMSE",
                        "MAE",
                        "MAPE",
                        "rmse_pembanding",
                        "cakupan",
                        "skor",
                    ]
                )
            )
            pilih_df = (
                pd.DataFrame(pilih_l_rows).round(4)
                if pilih_l_rows
                else pd.DataFrame(
                    columns=[
                        "L",
                        "cakupan",
                        "skor",
                        "rmse",
                        "ks",
                        "p_ks",
                        "median_maks_tahunan",
                    ]
                )
            )
            hist_pk_df = pd.DataFrame(hist_pk)

            excel_bytes = _dataframes_to_excel_bytes(
                {
                    "Prediksi_Harian": tab_harian,
                    "Puncak_Per_Tahun": pt_df.round(4),
                    "Sebaran_Bulan_Puncak": bulan_tab,
                    "Akurasi": akur_df,
                    "Backtest_Rolling": folds_df,
                    "Pilih_Panjang_Blok": pilih_df,
                    "Puncak_Tahunan_Teramati": hist_pk_df,
                }
            )
            put_bytes(
                data=excel_bytes,
                object_key=f"mc_tma/{resolved_run_id}/Hasil_Prediksi_TMA.xlsx",
                bucket="mc-parquet",
                content_type=EXCEL_CONTENT_TYPE,
                config=resolved_config,
            )

            prm_json: dict[str, object] = {
                "patahan": prm["patahan"],
                "loncatan_bulanan": prm["loncatan_bulanan"],
                "geser_0600": prm["geser_0600"],
                "offset_datum": prm["offset_datum"],
                "se_offset_bulanan": prm["se_offset_bulanan"],
                "offset_se_bootstrap": prm["offset_se_bootstrap"],
                "offset_ci95": prm["offset_ci95"],
                "n_bulan_offset": prm["n_bulan_offset"],
            }
            puncak_json: dict[str, object] = {
                k: v
                for k, v in apk.items()
                if k not in ("vmax", "hari_idx", "slot_idx")
            }
            res_payload: dict[str, object] = {
                "data": {
                    "n_baris": int(len(hist_df)),
                    "awal": str(raw_grid.index.min().date()),
                    "akhir": str(akhir.date()),
                    "rekor_mentah": rekor_mentah,
                    "rekor_setelah_koreksi": str(tgl_rekor.date()),
                    "rekor_konteks": {
                        "sebelum": sebelum_val,
                        "sesudah": sesudah_val,
                        "median_perubahan_harian": med_chg,
                        "n_dibaca": int(len(hist_df)),
                        "n_seharusnya": int(3 * len(raw_grid)),
                    },
                    "spike": spikes[:5],
                    "top5_setelah_harmonisasi": top5,
                },
                "harmonisasi": prm_json,
                "spike_dibersihkan": diganti,
                "bersih": bersih,
                "efek_jam": efek_jam,
                "model": {
                    "K": int(fit_main["K"]),
                    "batas_atas": batas_atas,
                    "L_blok": int(l_pilih),
                    "L_acf": int(ens["L_acf"]),
                    "n_sim": int(paths.shape[0]),
                    "n_draw": N_DRAW,
                    "seed": int(seed),
                    "rmse_resid": float(ins["RMSE_m"]),
                    "forecast_years": int(n_yr_pred),
                },
                "puncak": puncak_json,
                "puncak_representatif": puncak_rep,
                "sensitivitas": sens,
                "backtest": bt_legacy,
                "folds": folds,
                "pilih_L": pilih_l_rows,
                "dalam_sampel": {
                    "per_pembacaan": ins_legacy,
                    "harian": ins_d_legacy,
                },
                "puncak_historis": hist_pk,
                "gumbel": gum,
                "galat_mc": mcerr,
                "contoh_manual": contoh,
                "versi_awal": VERSI_AWAL,
                "berkas": {
                    "grafik": f"mc-plots/mc_tma/{resolved_run_id}/Grafik_Garis_TMA.png",
                    "grafik2": f"mc-plots/mc_tma/{resolved_run_id}/Grafik_Sebaran_Bulan_Puncak.png",
                    "xlsx": f"mc-parquet/mc_tma/{resolved_run_id}/Hasil_Prediksi_TMA.xlsx",
                    "parquet": f"mc-parquet/mc_tma/{resolved_run_id}/hasil_prediksi.parquet",
                    "docx": f"mc-parquet/mc_tma/{resolved_run_id}/Analisis_Prediksi_TMA_Bootstrap_MonteCarlo.docx",
                },
            }

            parquet_bytes = _dict_to_parquet_bytes(res_payload)
            put_bytes(
                data=parquet_bytes,
                object_key=f"mc_tma/{resolved_run_id}/hasil_prediksi.parquet",
                bucket="mc-parquet",
                content_type=PARQUET_CONTENT_TYPE,
                config=resolved_config,
            )

            docx_bytes = build_tma_full_report_docx_bytes(
                res=res_payload,
                png_line_bytes=png_line_bytes,
                png_month_bytes=png_month_bytes,
                n_hist_rows=len(hist_df),
            )
            put_bytes(
                data=docx_bytes,
                object_key=f"mc_tma/{resolved_run_id}/Analisis_Prediksi_TMA_Bootstrap_MonteCarlo.docx",
                bucket="mc-parquet",
                content_type=DOCX_CONTENT_TYPE,
                config=resolved_config,
            )

    return summary_df
