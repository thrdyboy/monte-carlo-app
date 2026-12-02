"""Monte Carlo + SCS-CN rainfall-runoff transform (`model.mc_runoff`)."""
from datetime import datetime, timezone
import io
from typing import Optional
import uuid

import pandas as pd

from elt.config.settings import ConfigProtocol, load_config
from elt.ingestion.loaders.minio_loader import put_bytes
from elt.ingestion.loaders.postgres_loader import (
    load_dataframe_to_postgres,
    read_table_from_postgres,
)
from elt.transforms.python.markov_runoff import (
    RunoffTransformResult,
    pivot_rainfall_to_wide,
)
from elt.transforms.python.monte_carlo import (
    run_monte_carlo,
    run_monte_carlo_iterations,
)
from elt.transforms.python.plot_forecast import (
    plot_forecast_heatmap,
    plot_forecast_time_series,
)
from elt.transforms.python.plot_runoff import (
    plot_runoff_discharge,
    plot_runoff_monthly_avg,
    plot_runoff_time_series,
    plot_runoff_yearly,
)
from elt.transforms.python.runoff_measurement_scs_cn import (
    _scs_cn_params,
    build_rekap_bulanan,
    build_rekap_tahunan,
    calculate_runoff_details,
    calculate_runoff_wide,
    hitung_runoff_mm,
)
from elt.transforms.python.runoff_monte_carlo import (
    calculate_runoff_details_monte_carlo,
)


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


def run_mc_runoff_transform(
    df_raw: Optional[pd.DataFrame] = None,
    run_id: Optional[str] = None,
    config: Optional[ConfigProtocol] = None,
    persist: bool = True,
    upload_artifacts: bool = False,
) -> RunoffTransformResult:
    """Read `raw.rainfall_input`, run Monte Carlo + SCS-CN, write `intermediate.mc_runoff_details`,
    and optionally upload Parquet/Excel (`mc-parquet/mc_runoff/`) and PNGs (`mc-plots/mc_runoff/`).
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

    forecast_result = run_monte_carlo_iterations(df_hist, config=resolved_config)
    df_details = calculate_runoff_details_monte_carlo(
        forecast_result["df_pred_sample"],
        config=resolved_config,
        n_iterations=int(resolved_config.monte_carlo.num_simulations),
    )
    rekap_bulanan = build_rekap_bulanan(df_details, config=resolved_config)
    rekap_tahunan = build_rekap_tahunan(df_details, config=resolved_config)
    runoff_details_export = df_details.copy()
    runoff_result: dict[str, pd.DataFrame] = {
        "df_details": df_details,
        "rekap_bulanan": rekap_bulanan,
        "rekap_tahunan": rekap_tahunan,
    }

    ingested_at = datetime.now(timezone.utc)
    df_details["run_id"] = resolved_run_id
    df_details["ingested_at"] = ingested_at

    if persist:
        load_dataframe_to_postgres(
            df_details,
            "intermediate.mc_runoff_details",
            config=resolved_config,
            if_exists="append",
        )
        raw_metrics = forecast_result["metrics"]
        metrics_df = pd.DataFrame(
            [
                {
                    "run_id": resolved_run_id,
                    "forecast_method": "monte_carlo_runoff",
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
        export_tables: dict[str, pd.DataFrame] = {
            "mc_combined": forecast_result["df_combined"].reset_index(drop=True),
            "rekap_bulanan": rekap_bulanan,
            "rekap_tahunan": rekap_tahunan,
            "runoff_details": runoff_details_export,
        }
        for table_name, table_df in export_tables.items():
            put_bytes(
                data=_dataframe_to_parquet_bytes(table_df),
                object_key=f"mc_runoff/{resolved_run_id}/{table_name}.parquet",
                bucket="mc-parquet",
                content_type=PARQUET_CONTENT_TYPE,
                config=resolved_config,
            )
        put_bytes(
            data=_dataframes_to_excel_bytes(export_tables),
            object_key=f"mc_runoff/{resolved_run_id}/mc_runoff_results.xlsx",
            bucket="mc-parquet",
            content_type=EXCEL_CONTENT_TYPE,
            config=resolved_config,
        )
        mc_plots: list[tuple[str, bytes]] = [
            (
                "01_forecast_time_series.png",
                plot_forecast_time_series(forecast_result, config=resolved_config),
            ),
            (
                "02_forecast_heatmap_with_history.png",
                plot_forecast_heatmap(
                    forecast_result,
                    config=resolved_config,
                    include_history=True,
                    use_sample=True,
                ),
            ),
            (
                "03_forecast_heatmap_sample.png",
                plot_forecast_heatmap(
                    forecast_result,
                    config=resolved_config,
                    include_history=False,
                    use_sample=True,
                ),
            ),
            (
                "04_runoff_yearly.png",
                plot_runoff_yearly(runoff_result, config=resolved_config),
            ),
            (
                "05_runoff_time_series.png",
                plot_runoff_time_series(runoff_result, config=resolved_config),
            ),
            (
                "06_runoff_monthly_avg.png",
                plot_runoff_monthly_avg(runoff_result, config=resolved_config),
            ),
            (
                "07_runoff_discharge.png",
                plot_runoff_discharge(runoff_result, config=resolved_config),
            ),
        ]
        for filename, png_bytes in mc_plots:
            put_bytes(
                data=png_bytes,
                object_key=f"mc_runoff/{resolved_run_id}/{filename}",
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
    "run_monte_carlo",
    "run_monte_carlo_iterations",
    "calculate_runoff_details_monte_carlo",
    "calculate_runoff_details",
    "calculate_runoff_wide",
    "build_rekap_tahunan",
    "build_rekap_bulanan",
    "hitung_runoff_mm",
    "_scs_cn_params",
    "run_mc_runoff_transform",
]
