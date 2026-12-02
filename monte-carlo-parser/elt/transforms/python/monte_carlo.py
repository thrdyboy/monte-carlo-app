from typing import Optional, Sequence, TypedDict, Union

import numpy as np
import numpy.typing as npt
import pandas as pd
from sklearn.metrics import mean_absolute_error, mean_squared_error

from elt.config.settings import ConfigProtocol, load_config

FloatArrayLike = Union[Sequence[float], npt.NDArray[np.float64]]


class ForecastResult(TypedDict, total=False):
    df_combined: pd.DataFrame
    df_hist: pd.DataFrame
    df_pred: pd.DataFrame
    df_pred_mean: pd.DataFrame
    df_pred_std: pd.DataFrame
    df_pred_sample: pd.DataFrame
    df_pred_all: list[pd.DataFrame]
    ts_hist: pd.DataFrame
    ts_pred: pd.DataFrame
    ts_pred_std: Optional[pd.DataFrame]
    ts_pred_sample: pd.DataFrame
    ts_pred_conn: pd.DataFrame
    metrics: dict[str, float]
    transition_matrix: npt.NDArray[np.float64]
    transition_df: pd.DataFrame
    thresholds: dict[str, dict[str, float]]
    thr_wet: float
    thr_dry: float
    ro_hist: pd.DataFrame
    ro_df: pd.DataFrame
    p_ext_wet: npt.NDArray[np.float64]
    p_ext_dry: npt.NDArray[np.float64]
    df_prob_wet: pd.DataFrame
    df_prob_dry: pd.DataFrame
    config: ConfigProtocol


def _calculate_mape(actual: FloatArrayLike, pred: FloatArrayLike) -> float:
    actual_arr = np.asarray(actual, dtype=float)
    pred_arr = np.asarray(pred, dtype=float)
    mask: np = actual_arr != 0
    if int(mask.sum()) == 0:
        return 0.0
    return float(
        np.mean(np.abs((actual_arr[mask] - pred_arr[mask]) / actual_arr[mask])) * 100.0
    )


def _create_ts(df: pd.DataFrame, months: Sequence[str]) -> pd.DataFrame:
    """Convert a wide year-by-month DataFrame into a long time-series DataFrame."""
    series: list[dict[str, object]] = []
    for yr in df.index:
        for m_idx, m_name in enumerate(months):
            series.append(
                {
                    "Tanggal": pd.to_datetime(f"{yr}-{m_idx + 1}-01"),
                    "Nilai": df.loc[yr, m_name],
                }
            )
    return pd.DataFrame(series)


def _simulate_once(df_hist: pd.DataFrame, config: ConfigProtocol) -> pd.DataFrame:
    """One Monte Carlo draw using BLOCK BOOTSTRAP."""
    months = list(config.columns.months)
    index_col = config.columns.index
    forecast_years = int(config.monte_carlo.forecast_years)

    last_year = int(df_hist.index.max())
    pred_years = list(range(last_year + 1, last_year + 1 + forecast_years))

    hist_values: npt.NDArray[np.float64] = np.asarray(
        df_hist[months].dropna(how="all").values, dtype=float
    )

    if len(hist_values) == 0:
        raise ValueError("No historical rows to sample from.")

    pred_list: list[npt.NDArray[np.float64]] = []
    for _yr in pred_years:
        chosen_idx = int(np.random.randint(0, len(hist_values)))
        pred_list.append(hist_values[chosen_idx])

    df_pred = pd.DataFrame(pred_list, columns=months, index=pred_years)
    df_pred.index.name = index_col
    return df_pred


def _compute_metrics(
    df_hist: pd.DataFrame, df_pred: pd.DataFrame, months: Sequence[str]
) -> dict[str, float]:
    actual_mean: npt.NDArray[np.float64] = np.asarray(
        df_hist[list(months)].mean().values, dtype=float
    )
    predictions: npt.NDArray[np.float64] = np.asarray(
        df_pred[list(months)].mean().values, dtype=float
    )

    mae = float(mean_absolute_error(actual_mean, predictions))
    rmse = float(np.sqrt(mean_squared_error(actual_mean, predictions)))
    mape = _calculate_mape(actual_mean, predictions)
    return {"MAE": mae, "RMSE": rmse, "MAPE": mape}


def run_monte_carlo(
    df_hist: pd.DataFrame,
    config: Optional[ConfigProtocol] = None,
) -> ForecastResult:
    """Single Monte Carlo simulation (block bootstrap)."""
    resolved_config: ConfigProtocol = config if config is not None else load_config()

    months = list(resolved_config.columns.months)
    seed = int(resolved_config.monte_carlo.random_seed)

    np.random.seed(seed)
    df_pred = _simulate_once(df_hist, resolved_config)

    df_combined = pd.concat([df_hist, df_pred])
    metrics = _compute_metrics(df_hist, df_pred, months)

    ts_hist = _create_ts(df_hist, months)
    ts_pred = _create_ts(df_pred, months)

    last_hist = ts_hist.iloc[[-1]]
    ts_pred_conn = pd.concat([last_hist, ts_pred], ignore_index=True)

    return {
        "df_combined": df_combined,
        "df_hist": df_hist,
        "df_pred": df_pred,
        "ts_hist": ts_hist,
        "ts_pred": ts_pred,
        "ts_pred_std": None,
        "ts_pred_conn": ts_pred_conn,
        "metrics": metrics,
        "config": resolved_config,
    }


def run_monte_carlo_iterations(
    df_hist: pd.DataFrame,
    n_iterations: Optional[int] = None,
    config: Optional[ConfigProtocol] = None,
) -> ForecastResult:
    """Run N block-bootstrap simulations and aggregate."""
    resolved_config: ConfigProtocol = config if config is not None else load_config()
    resolved_iterations = (
        n_iterations
        if n_iterations is not None
        else int(resolved_config.monte_carlo.num_simulations)
    )

    months = list(resolved_config.columns.months)
    seed = int(resolved_config.monte_carlo.random_seed)

    np.random.seed(seed)
    all_preds = [
        _simulate_once(df_hist, resolved_config) for _ in range(resolved_iterations)
    ]

    stacked = pd.concat(all_preds, keys=range(resolved_iterations))
    df_pred_mean = stacked.groupby(level=1).mean()
    df_pred_std = stacked.groupby(level=1).std()

    alpha_params = 5.0
    weights = np.random.gamma(shape=alpha_params, scale=1.0, size=resolved_iterations)
    weights = weights / weights.sum()

    sample_idx = int(np.random.choice(resolved_iterations, p=weights))
    df_pred_sample = all_preds[sample_idx]

    df_combined = pd.concat([df_hist, df_pred_mean])
    metrics = _compute_metrics(df_hist, df_pred_sample, months)

    ts_hist = _create_ts(df_hist, months)
    ts_pred = _create_ts(df_pred_mean, months)
    ts_pred_std = _create_ts(df_pred_std, months)
    ts_pred_sample = _create_ts(df_pred_sample, months)
    ts_pred_conn = pd.concat([ts_hist.iloc[[-1]], ts_pred], ignore_index=True)

    return {
        "df_hist": df_hist,
        "df_pred_mean": df_pred_mean,
        "df_pred_std": df_pred_std,
        "df_pred_sample": df_pred_sample,
        "df_pred_all": all_preds,
        "df_combined": df_combined,
        "ts_hist": ts_hist,
        "ts_pred": ts_pred,
        "ts_pred_std": ts_pred_std,
        "ts_pred_sample": ts_pred_sample,
        "ts_pred_conn": ts_pred_conn,
        "metrics": metrics,
        "config": resolved_config,
    }
