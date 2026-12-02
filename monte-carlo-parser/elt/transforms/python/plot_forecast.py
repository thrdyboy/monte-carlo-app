import io
from typing import Mapping, Optional, Union

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd
import seaborn as sns

from elt.config.settings import ConfigProtocol, load_config
from elt.transforms.python.monte_carlo import ForecastResult


def plot_forecast_time_series(
    forecast_result: Union[ForecastResult, Mapping[str, pd.DataFrame]],
    config: Optional[ConfigProtocol] = None,
) -> bytes:
    """Historical + forecast with uncertainty band + one sample trajectory as PNG bytes."""
    _ = config if config is not None else load_config()
    ts_hist = forecast_result["ts_hist"]
    ts_sample = forecast_result.get("ts_pred_sample")

    fig, ax = plt.subplots(figsize=(11, 4.2))

    ax.plot(
        ts_hist["Tanggal"],
        ts_hist["Nilai"],
        label="Historical",
        color="#4C72B0",
        linewidth=1.2,
    )

    if isinstance(ts_sample, pd.DataFrame):
        ax.plot(
            ts_sample["Tanggal"],
            ts_sample["Nilai"],
            color="#EF0911",
            linestyle="--",
            linewidth=1.0,
            alpha=0.75,
            label="Forecast Prediction",
            zorder=3,
        )

    ax.axvline(
        ts_hist["Tanggal"].iloc[-1],
        color="gray",
        linestyle=":",
        linewidth=0.8,
    )

    ax.set_xlabel("Tanggal")
    ax.set_ylabel("Curah Hujan (mm)")
    ax.set_title("Historical vs Forecast Rainfall")
    ax.legend(loc="upper left", fontsize=9)
    ax.grid(alpha=0.3)
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=170)
    plt.close(fig)
    return buf.getvalue()


def plot_forecast_heatmap(
    forecast_result: Union[ForecastResult, Mapping[str, pd.DataFrame]],
    config: Optional[ConfigProtocol] = None,
    include_history: bool = False,
    use_sample: bool = True,
) -> bytes:
    """Heatmap of rainfall: rows = years, cols = months, returned as PNG bytes."""
    resolved_config: ConfigProtocol = config if config is not None else load_config()

    df_forecast: Optional[pd.DataFrame]
    if use_sample:
        cand = forecast_result.get("df_pred_sample")
        if not isinstance(cand, pd.DataFrame):
            cand = forecast_result.get("df_pred_mean")
        if not isinstance(cand, pd.DataFrame):
            cand = forecast_result.get("df_pred")
        df_forecast = cand if isinstance(cand, pd.DataFrame) else None
        subtitle = "Sample Simulation"
    else:
        cand = forecast_result.get("df_pred_mean")
        if not isinstance(cand, pd.DataFrame):
            cand = forecast_result.get("df_pred")
        df_forecast = cand if isinstance(cand, pd.DataFrame) else None
        subtitle = "Mean Forecast"

    if df_forecast is None:
        raise KeyError(
            "forecast_result must contain 'df_pred_sample', 'df_pred_mean', or 'df_pred'"
        )

    if include_history:
        df_hist = forecast_result.get("df_hist")
        if not isinstance(df_hist, pd.DataFrame):
            raise KeyError(
                "include_history=True but 'df_hist' not found in forecast_result"
            )
        df_plot = pd.concat([df_hist, df_forecast])
        title = f"Historical + {subtitle} Heatmap"
    else:
        df_plot = df_forecast
        title = f"{subtitle} Heatmap"

    months = list(resolved_config.columns.months)

    fig, ax = plt.subplots(figsize=(10, max(2.5, 0.4 * len(df_plot))))
    sns.heatmap(
        df_plot[months],
        annot=True,
        fmt=".1f",
        cmap="YlGnBu",
        cbar_kws={"label": "Rainfall (mm)"},
        ax=ax,
    )
    ax.set_title(title)
    ax.set_xlabel("Bulan")
    ax.set_ylabel(resolved_config.columns.index)
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=170)
    plt.close(fig)
    return buf.getvalue()
