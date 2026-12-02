"""Markov Chain rainfall-runoff transform (`model.markov_runoff`)."""
from datetime import datetime, timezone
import io
from typing import Optional, TypedDict
import uuid

import numpy as np
import pandas as pd

from elt.config.settings import ConfigProtocol, load_config
from elt.ingestion.loaders.minio_loader import put_bytes
from elt.ingestion.loaders.postgres_loader import (
    load_dataframe_to_postgres,
    read_table_from_postgres,
)
from elt.transforms.python.markov_chain import (
    run_markov_chain,
    run_markov_chain_iterations,
)
from elt.transforms.python.mc_tma import BULAN_MAP
from elt.transforms.python.monte_carlo import ForecastResult
from elt.transforms.python.plot_ch_runoff_curve import plot_ch_runoff_curve
from elt.transforms.python.plot_markov import plot_markov_time_series
from elt.transforms.python.plot_runoff import (
    plot_runoff_discharge,
    plot_runoff_monthly_avg,
    plot_runoff_time_series,
    plot_runoff_yearly,
)
from elt.transforms.python.runoff_markov import (
    add_kategori_column,
    calculate_runoff_details_markov,
    runoff_bulanan,
    runoff_matrix,
    scs_event,
    scs_lumped,
)
from elt.transforms.python.runoff_measurement_scs_cn import (
    build_rekap_bulanan,
    build_rekap_tahunan,
)


class RunoffTransformResult(TypedDict):
    forecast_result: ForecastResult
    df_runoff_details: pd.DataFrame
    run_id: str
    ingested_at: datetime


PARQUET_CONTENT_TYPE = "application/octet-stream"
EXCEL_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
)


def _dataframe_to_parquet_bytes(df: pd.DataFrame) -> bytes:
    """Serialize a DataFrame to in-memory Parquet bytes."""
    buf = io.BytesIO()
    df.to_parquet(buf, index=False)
    return buf.getvalue()


def _dataframes_to_excel_bytes(sheets: dict[str, pd.DataFrame]) -> bytes:
    """Serialize multiple DataFrames to an in-memory multi-sheet Excel workbook."""
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        for sheet_name, df in sheets.items():
            df.to_excel(writer, sheet_name=sheet_name, index=False)
    return buf.getvalue()


def _normalize_month_label(value: object, months: list[str]) -> Optional[str]:
    """Map a month name or number (1..12) to its configured month column label."""
    if pd.isna(value):
        return None
    raw = str(value).strip()
    if not raw:
        return None
    upper_to_month = {m.upper(): m for m in months}
    if raw.upper() in upper_to_month:
        return upper_to_month[raw.upper()]
    if raw.upper() in BULAN_MAP:
        month_num = BULAN_MAP[raw.upper()]
        if 1 <= month_num <= len(months):
            return months[month_num - 1]
    try:
        month_num = int(float(raw))
        if 1 <= month_num <= len(months):
            return months[month_num - 1]
    except ValueError:
        pass
    return None


def pivot_rainfall_to_wide(
    source_df: pd.DataFrame,
    config: ConfigProtocol,
) -> pd.DataFrame:
    """Map Postgres `raw.rainfall_input` (wide or long) to a Year x Months matrix."""
    df = source_df.copy()
    index_col = config.columns.index
    months = list(config.columns.months)

    col_lookup: dict[str, str] = {str(c).strip().lower(): str(c) for c in df.columns}
    present_months = [m for m in months if m in df.columns]

    if present_months:
        if index_col in df.columns:
            df = df.set_index(index_col)
        else:
            for candidate in (index_col.lower(), "tahun", "year"):
                if candidate in col_lookup:
                    df = df.set_index(col_lookup[candidate])
                    break
        df_wide = df[present_months].apply(pd.to_numeric, errors="coerce")
        df_wide.index.name = index_col
        return df_wide.sort_index()

    year_col: Optional[str] = None
    for candidate in (index_col.lower(), "tahun", "year"):
        if candidate in col_lookup:
            year_col = col_lookup[candidate]
            break

    month_col: Optional[str] = None
    for candidate in ("bulan", "bulan_nama", "month", "no_bulan"):
        if candidate in col_lookup:
            month_col = col_lookup[candidate]
            break

    val_col: Optional[str] = None
    for candidate in (
        "curah_hujan_mm",
        "curah_hujan",
        "rainfall_mm",
        "rainfall",
        "nilai",
        "value",
    ):
        if candidate in col_lookup:
            val_col = col_lookup[candidate]
            break

    if val_col is None:
        excluded = {year_col, month_col, "run_id", "ingested_at", "id"}
        numeric_candidates = [
            str(c)
            for c in df.select_dtypes(include=["number"]).columns
            if str(c) not in excluded
        ]
        if numeric_candidates:
            val_col = numeric_candidates[0]

    if year_col is None or month_col is None or val_col is None:
        raise ValueError(
            "Unable to pivot raw.rainfall_input to wide format: expected either "
            f"month columns {months} or long columns (year, month, rainfall)."
        )

    df["_month_canonical"] = df[month_col].map(
        lambda v: _normalize_month_label(v, months)
    )
    df[val_col] = pd.to_numeric(df[val_col], errors="coerce")
    df_pivoted = df.dropna(subset=["_month_canonical"]).pivot_table(
        index=year_col,
        columns="_month_canonical",
        values=val_col,
        aggfunc="mean",
    )
    ordered_cols = [m for m in months if m in df_pivoted.columns]
    df_wide = df_pivoted[ordered_cols].copy()
    df_wide.columns.name = None
    df_wide.index.name = index_col
    return df_wide.sort_index()


def run_markov_runoff_transform(
    df_raw: Optional[pd.DataFrame] = None,
    run_id: Optional[str] = None,
    config: Optional[ConfigProtocol] = None,
    persist: bool = True,
    upload_artifacts: bool = False,
) -> RunoffTransformResult:
    """Read `raw.rainfall_input`, run Markov Chain + SCS-CN, write `intermediate.markov_runoff_details`,
    and optionally upload Parquet (`mc-parquet/markov_runoff/`) and PNGs (`mc-plots/markov_runoff/`).
    """
    resolved_config: ConfigProtocol = config if config is not None else load_config()
    resolved_run_id = run_id if run_id is not None else str(uuid.uuid4())
    source_df = (
        df_raw
        if df_raw is not None
        else read_table_from_postgres(
            "raw.rainfall_input", config=resolved_config, run_id=resolved_run_id
        )
    )

    df_hist = pivot_rainfall_to_wide(source_df, resolved_config)

    forecast_result = run_markov_chain_iterations(df_hist, config=resolved_config)
    df_details = calculate_runoff_details_markov(
        forecast_result["df_pred_sample"], config=resolved_config
    )
    df_details = add_kategori_column(
        df_details,
        thr_wet=forecast_result["thr_wet"],
        thr_dry=forecast_result["thr_dry"],
    )
    rekap_tahunan = build_rekap_tahunan(df_details, config=resolved_config)
    rekap_bulanan = build_rekap_bulanan(df_details, config=resolved_config)
    runoff_details_export = df_details.copy()
    runoff_result: dict[str, pd.DataFrame] = {
        "df_details": df_details,
        "rekap_tahunan": rekap_tahunan,
        "rekap_bulanan": rekap_bulanan,
    }

    ingested_at = datetime.now(timezone.utc)
    df_details["run_id"] = resolved_run_id
    df_details["ingested_at"] = ingested_at

    if persist:
        load_dataframe_to_postgres(
            df_details,
            "intermediate.markov_runoff_details",
            config=resolved_config,
            if_exists="append",
        )
        raw_metrics = forecast_result["metrics"]
        metrics_df = pd.DataFrame(
            [
                {
                    "run_id": resolved_run_id,
                    "forecast_method": "markov_runoff",
                    "forecast_years": int(resolved_config.monte_carlo.forecast_years),
                    "num_simulations": int(resolved_config.monte_carlo.num_simulations),
                    "random_seed": int(resolved_config.monte_carlo.random_seed),
                    "curve_number": float(resolved_config.runoff.curve_number),
                    "river_basin_area": float(resolved_config.runoff.river_basin_area),
                    "mae": float(
                        raw_metrics["MAE"]
                        if "MAE" in raw_metrics
                        else raw_metrics["mae"]
                    ),
                    "rmse": float(
                        raw_metrics["RMSE"]
                        if "RMSE" in raw_metrics
                        else raw_metrics["rmse"]
                    ),
                    "mape": float(
                        raw_metrics["MAPE"]
                        if "MAPE" in raw_metrics
                        else raw_metrics["mape"]
                    ),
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

    if upload_artifacts:
        year_col = resolved_config.columns.index
        matriks_transisi = (
            forecast_result["transition_df"].rename_axis("Dari_State").reset_index()
        )
        prob_sangat_basah = (
            forecast_result["df_prob_wet"].rename_axis(year_col).reset_index()
        )
        prob_sangat_kering = (
            forecast_result["df_prob_dry"].rename_axis(year_col).reset_index()
        )
        export_tables: dict[str, pd.DataFrame] = {
            "matriks_transisi": matriks_transisi,
            "mc_combined": forecast_result["df_combined"].reset_index(drop=True),
            "prob_sangat_basah": prob_sangat_basah,
            "prob_sangat_kering": prob_sangat_kering,
            "rekap_bulanan": rekap_bulanan,
            "rekap_tahunan": rekap_tahunan,
            "runoff_details": runoff_details_export,
        }
        for table_name, table_df in export_tables.items():
            put_bytes(
                data=_dataframe_to_parquet_bytes(table_df),
                object_key=f"markov_runoff/{resolved_run_id}/{table_name}.parquet",
                bucket="mc-parquet",
                content_type=PARQUET_CONTENT_TYPE,
                config=resolved_config,
            )
        put_bytes(
            data=_dataframes_to_excel_bytes(export_tables),
            object_key=f"markov_runoff/{resolved_run_id}/markov_runoff_results.xlsx",
            bucket="mc-parquet",
            content_type=EXCEL_CONTENT_TYPE,
            config=resolved_config,
        )
        df_pred_all = forecast_result.get("df_pred_all")
        df_pred_stochastic = (
            df_pred_all[0] if df_pred_all else forecast_result["df_pred_sample"]
        )
        plot_forecast_result: ForecastResult = {
            **forecast_result,
            "df_pred": df_pred_stochastic,
            "df_pred_sample": df_pred_stochastic,
            "ro_df": pd.DataFrame(
                runoff_matrix(
                    np.asarray(df_pred_stochastic.values, dtype=float),
                    cn=float(resolved_config.runoff.curve_number),
                ),
                index=df_pred_stochastic.index,
                columns=df_pred_stochastic.columns,
            ).round(2),
        }
        markov_plots: list[tuple[str, bytes]] = [
            (
                "01_markov_time_series.png",
                plot_markov_time_series(plot_forecast_result, config=resolved_config),
            ),
            (
                "02_ch_runoff_curve.png",
                plot_ch_runoff_curve(config=resolved_config),
            ),
            (
                "03_runoff_yearly.png",
                plot_runoff_yearly(runoff_result, config=resolved_config),
            ),
            (
                "04_runoff_discharge.png",
                plot_runoff_discharge(runoff_result, config=resolved_config),
            ),
            (
                "05_runoff_monthly_avg.png",
                plot_runoff_monthly_avg(runoff_result, config=resolved_config),
            ),
            (
                "06_runoff_time_series.png",
                plot_runoff_time_series(runoff_result, config=resolved_config),
            ),
        ]
        for filename, png_bytes in markov_plots:
            put_bytes(
                data=png_bytes,
                object_key=f"markov_runoff/{resolved_run_id}/{filename}",
                bucket="mc-plots",
                content_type="image/png",
                config=resolved_config,
            )

    return {
        "forecast_result": forecast_result,
        "df_runoff_details": df_details,
        "run_id": resolved_run_id,
        "ingested_at": ingested_at,
    }


__all__ = [
    "RunoffTransformResult",
    "pivot_rainfall_to_wide",
    "run_markov_chain",
    "run_markov_chain_iterations",
    "calculate_runoff_details_markov",
    "add_kategori_column",
    "runoff_bulanan",
    "runoff_matrix",
    "scs_event",
    "scs_lumped",
    "run_markov_runoff_transform",
]
