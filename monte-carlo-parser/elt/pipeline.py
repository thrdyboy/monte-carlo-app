import os
import subprocess
from pathlib import Path
from typing import Optional

import pandas as pd

from elt.config.settings import ConfigProtocol, load_config
from elt.ingestion.extractors.build_from_file import build_from_file
from elt.ingestion.extractors.build_year_month_df import (
    ManualYearData,
    build_year_month_df,
)
from elt.transforms.python.markov_chain import run_markov_chain_iterations
from elt.transforms.python.monte_carlo import run_monte_carlo_iterations
from elt.transforms.python.plot_ch_runoff_curve import plot_ch_runoff_curve
from elt.transforms.python.plot_forecast import (
    plot_forecast_heatmap,
    plot_forecast_time_series,
)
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
)
from elt.transforms.python.runoff_measurement_scs_cn import (
    build_rekap_bulanan,
    build_rekap_tahunan,
)
from elt.transforms.python.runoff_monte_carlo import (
    calculate_runoff_details_monte_carlo,
)


def run_full_pipeline(
    output_dir: str,
    input_file_path: Optional[str] = None,
    manual_data: Optional[ManualYearData] = None,
    config: Optional[ConfigProtocol] = None,
    runoff_scope: str = "forecast",
    forecast_method: str = "monte_carlo",
) -> str:
    """Unified ELT Pipeline runner."""
    resolved_config: ConfigProtocol = config if config is not None else load_config()

    print("--- 1. EXTRACT ---")
    if manual_data is not None:
        df_hist = build_year_month_df(manual_data, resolved_config)
    elif input_file_path is not None:
        df_hist = build_from_file(input_file_path, resolved_config)
    else:
        raise ValueError("You must provide either 'manual_data' or 'input_file_path'")

    method = (forecast_method or "monte_carlo").lower()
    if method == "markov":
        forecast_result = run_markov_chain_iterations(df_hist, config=resolved_config)
    elif method == "monte_carlo":
        forecast_result = run_monte_carlo_iterations(df_hist, config=resolved_config)
    else:
        raise ValueError(
            f"Invalid forecast_method: {forecast_method!r}. "
            "Use 'monte_carlo' or 'markov'."
        )

    if runoff_scope == "forecast":
        df_for_runoff = forecast_result["df_pred_sample"]
    elif runoff_scope == "forecast_mean":
        df_for_runoff = forecast_result["df_pred_mean"]
    elif runoff_scope == "combined":
        df_for_runoff = pd.concat(
            [forecast_result["df_hist"], forecast_result["df_pred_sample"]]
        )
    elif runoff_scope == "combined_mean":
        df_for_runoff = pd.concat(
            [forecast_result["df_hist"], forecast_result["df_pred_mean"]]
        )
    else:
        raise ValueError(
            f"Invalid runoff_scope: {runoff_scope!r}. "
            "Use 'forecast', 'forecast_mean', 'combined', or 'combined_mean'."
        )

    if method == "monte_carlo":
        df_runoff_details = calculate_runoff_details_monte_carlo(
            df_for_runoff,
            resolved_config,
            n_iterations=int(resolved_config.monte_carlo.num_simulations),
        )
    elif method == "markov":
        df_runoff_details = calculate_runoff_details_markov(
            df_for_runoff, resolved_config
        )
        df_runoff_details = add_kategori_column(
            df_runoff_details,
            thr_wet=forecast_result["thr_wet"],
            thr_dry=forecast_result["thr_dry"],
        )
    else:
        raise ValueError(f"Unknown forecast method: {forecast_method}")

    rekap_tahunan = build_rekap_tahunan(df_runoff_details, resolved_config)
    rekap_bulanan = build_rekap_bulanan(df_runoff_details, resolved_config)

    os.makedirs(output_dir, exist_ok=True)
    df_runoff_details.to_parquet(
        os.path.join(output_dir, "runoff_details.parquet"), index=False
    )
    rekap_tahunan.to_parquet(
        os.path.join(output_dir, "rekap_tahunan.parquet"), index=False
    )
    rekap_bulanan.to_parquet(
        os.path.join(output_dir, "rekap_bulanan.parquet"), index=False
    )
    forecast_result["df_combined"].to_parquet(
        os.path.join(output_dir, "mc_combined.parquet")
    )

    if method == "markov":
        months = list(resolved_config.columns.months)
        year_col = resolved_config.columns.index
        pred_index = forecast_result["df_pred"].index

        forecast_result["transition_df"].rename_axis(
            "Dari_State"
        ).reset_index().to_parquet(
            os.path.join(output_dir, "matriks_transisi.parquet"), index=False
        )
        pd.DataFrame(
            forecast_result["p_ext_wet"], columns=months, index=pred_index
        ).rename_axis(year_col).reset_index().to_parquet(
            os.path.join(output_dir, "prob_sangat_basah.parquet"), index=False
        )
        pd.DataFrame(
            forecast_result["p_ext_dry"], columns=months, index=pred_index
        ).rename_axis(year_col).reset_index().to_parquet(
            os.path.join(output_dir, "prob_sangat_kering.parquet"), index=False
        )

    plots_dir = os.path.join(output_dir, "plots")
    os.makedirs(plots_dir, exist_ok=True)

    def _save_plot_bytes(filename: str, png_bytes: bytes) -> None:
        with open(os.path.join(plots_dir, filename), "wb") as f:
            f.write(png_bytes)

    if method == "monte_carlo":
        _save_plot_bytes(
            "mc_time_series.png",
            plot_forecast_time_series(forecast_result, config=resolved_config),
        )
        _save_plot_bytes(
            "mc_heatmap.png",
            plot_forecast_heatmap(
                forecast_result,
                config=resolved_config,
                include_history=False,
                use_sample=True,
            ),
        )
        _save_plot_bytes(
            "mc_heatmap_combined.png",
            plot_forecast_heatmap(
                forecast_result,
                config=resolved_config,
                include_history=True,
                use_sample=True,
            ),
        )
    elif method == "markov":
        _save_plot_bytes(
            "markov_time_series.png",
            plot_markov_time_series(forecast_result, config=resolved_config),
        )
        _save_plot_bytes(
            "kurva_ch_runoff.png",
            plot_ch_runoff_curve(config=resolved_config),
        )

    runoff_result_dict: dict[str, pd.DataFrame] = {
        "df_details": df_runoff_details,
        "rekap_tahunan": rekap_tahunan,
        "rekap_bulanan": rekap_bulanan,
    }

    _save_plot_bytes(
        "runoff_ts.png",
        plot_runoff_time_series(runoff_result_dict, config=resolved_config),
    )
    _save_plot_bytes(
        "runoff_monthly.png",
        plot_runoff_monthly_avg(runoff_result_dict, config=resolved_config),
    )
    _save_plot_bytes(
        "runoff_discharge.png",
        plot_runoff_discharge(runoff_result_dict, config=resolved_config),
    )
    _save_plot_bytes(
        "runoff_yearly.png",
        plot_runoff_yearly(runoff_result_dict, config=resolved_config),
    )

    run_id = os.path.basename(output_dir.rstrip("/\\"))

    from elt.ingestion.loaders.minio_loader import upload_run_artifacts
    from elt.ingestion.loaders.postgres_loader import (
        ensure_artifacts_table,
        ensure_run_metrics_table,
        load_dataframe_to_postgres,
        register_artifacts,
        save_run_metrics,
    )

    ensure_artifacts_table(resolved_config)
    ensure_run_metrics_table(resolved_config)

    load_dataframe_to_postgres(
        forecast_result["df_combined"],
        "mc_combined",
        resolved_config,
        if_exists="replace",
        index=True,
    )
    load_dataframe_to_postgres(
        df_runoff_details, "runoff_details", resolved_config, if_exists="replace"
    )
    load_dataframe_to_postgres(
        rekap_tahunan, "rekap_tahunan", resolved_config, if_exists="replace"
    )
    load_dataframe_to_postgres(
        rekap_bulanan, "rekap_bulanan", resolved_config, if_exists="replace"
    )

    save_run_metrics(
        run_id=run_id,
        metrics=forecast_result["metrics"],
        config=resolved_config,
        runoff_scope=runoff_scope,
        forecast_method=method,
    )

    artifacts = upload_run_artifacts(output_dir, run_id, resolved_config)
    register_artifacts(artifacts, run_id, resolved_config)

    dbt_dir: Path = Path(__file__).resolve().parents / "transforms" / "dbt"

    if not dbt_dir.exists():
        raise FileNotFoundError(f"dbt directory not found at: {dbt_dir}")

    subprocess.run(
        ["dbt", "run", "--project-dir", str(dbt_dir), "--profiles-dir", str(dbt_dir)],
        check=True,
    )

    return "Pipeline Completed Successfully"
