import os
import sys
import pandas as pd
import pytest

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from elt.ingestion.extractors.build_from_file import build_from_file
from elt.ingestion.extractors.build_year_month_df import build_year_month_df
from elt.transforms.python.markov_chain import run_markov_chain_iterations
from elt.transforms.python.monte_carlo import run_monte_carlo_iterations
from elt.transforms.python.plot_ch_runoff_curve import plot_ch_runoff_curve
from elt.transforms.python.plot_forecast import plot_forecast_heatmap, plot_forecast_time_series
from elt.transforms.python.plot_markov import plot_markov_time_series
from elt.transforms.python.plot_runoff import (
    plot_runoff_discharge,
    plot_runoff_monthly_avg,
    plot_runoff_time_series,
    plot_runoff_yearly,
)
from elt.transforms.python.runoff_markov import calculate_runoff_details_markov
from elt.transforms.python.runoff_measurement_scs_cn import (
    build_rekap_bulanan,
    build_rekap_tahunan,
)
from elt.transforms.python.runoff_monte_carlo import calculate_runoff_details_monte_carlo

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _assert_valid_png_bytes(data: bytes) -> None:
    assert isinstance(data, bytes), f"Expected bytes, got {type(data)}"
    assert len(data) > 0, "PNG bytes empty"
    assert data[:8] == PNG_MAGIC, "Not a valid PNG"


def _run_full_pipeline(df_hist, config, tmp_path, forecast_method):
    _ = tmp_path
    if forecast_method == "monte_carlo":
        forecast_result = run_monte_carlo_iterations(df_hist, config=config)
    elif forecast_method == "markov":
        forecast_result = run_markov_chain_iterations(df_hist, config=config)
    else:
        raise ValueError(f"Unknown forecast_method: {forecast_method}")

    if forecast_method == "monte_carlo":
        details = calculate_runoff_details_monte_carlo(
            forecast_result["df_combined"],
            config=config,
            n_iterations=config.monte_carlo.num_simulations,
        )
    elif forecast_method == "markov":
        details = calculate_runoff_details_markov(
            forecast_result["df_combined"], config=config
        )
    else:
        raise ValueError(f"Unknown forecast_method: {forecast_method}")

    runoff_result = {
        "df_details": details,
        "rekap_tahunan": build_rekap_tahunan(details, config=config),
        "rekap_bulanan": build_rekap_bulanan(details, config=config),
    }

    outputs = {}
    if forecast_method == "monte_carlo":
        outputs["fc_ts"] = plot_forecast_time_series(forecast_result, config=config)
        outputs["fc_hm"] = plot_forecast_heatmap(forecast_result, config=config)
    elif forecast_method == "markov":
        outputs["fc_ts"] = plot_markov_time_series(forecast_result, config=config)
        outputs["fc_curve"] = plot_ch_runoff_curve(config=config)

    outputs.update({
        "ro_ts":  plot_runoff_time_series(runoff_result, config=config),
        "ro_avg": plot_runoff_monthly_avg(runoff_result, config=config),
        "ro_dis": plot_runoff_discharge(runoff_result, config=config),
        "ro_yr":  plot_runoff_yearly(runoff_result, config=config),
    })

    return forecast_result, runoff_result, outputs


@pytest.mark.parametrize("forecast_method", ["monte_carlo", "markov"])
def test_pipeline_from_manual_data(config, tmp_path, forecast_method):
    manual = {
        2020: {"Jan": 10.0, "Feb": 100.0, "Mar": 5.0},
        2021: {"Jan": 20.0, "Feb": 200.0, "Mar": 15.0},
        2022: {"Jan": 30.0, "Feb": 300.0, "Mar": 25.0},
    }
    df_hist = build_year_month_df(manual, config=config)

    forecast_result, runoff, outputs = _run_full_pipeline(df_hist, config, tmp_path, forecast_method)

    assert forecast_result["df_combined"].shape[1] == 3
    standard_cols = {
        "Tahun", "Bulan", "No_Bulan", "Curah_Hujan_mm",
        "Runoff_mm", "Volume_m3", "Debit_m3_per_s", "Koefisien_Limpasan",
    }
    assert standard_cols.issubset(set(runoff["df_details"].columns))
    if forecast_method == "monte_carlo":
        assert "Runoff_Std_Dev" in runoff["df_details"].columns
    elif forecast_method == "markov":
        assert set(runoff["df_details"].columns) == standard_cols
        assert forecast_result["transition_matrix"].shape == (5, 5)
        assert {"thr_wet", "thr_dry", "ro_hist", "ro_df", "p_ext_wet", "p_ext_dry"}.issubset(set(forecast_result.keys()))

    for png_bytes in outputs.values():
        _assert_valid_png_bytes(png_bytes)


@pytest.fixture
def sample_excel(tmp_path):
    df = pd.DataFrame({
        "Tahun": [2020, 2021, 2022],
        "Jan":   [10.0, 20.0, 30.0],
        "Feb":   [100.0, 200.0, 300.0],
        "Mar":   [5.0, 15.0, 25.0],
    })
    path = tmp_path / "hist.xlsx"
    df.to_excel(path, sheet_name="Sheet1", index=False)
    return str(path)


@pytest.mark.parametrize("forecast_method", ["monte_carlo", "markov"])
def test_pipeline_from_excel(config, sample_excel, tmp_path, forecast_method):
    df_hist = build_from_file(sample_excel, config=config)

    assert not df_hist.empty
    assert df_hist.index.name == "Tahun"

    forecast_result, runoff, outputs = _run_full_pipeline(df_hist, config, tmp_path, forecast_method)

    assert forecast_result["df_combined"].shape[1] == 3
    standard_cols = {
        "Tahun", "Bulan", "No_Bulan", "Curah_Hujan_mm",
        "Runoff_mm", "Volume_m3", "Debit_m3_per_s", "Koefisien_Limpasan",
    }
    assert standard_cols.issubset(set(runoff["df_details"].columns))
    if forecast_method == "monte_carlo":
        assert "Runoff_Std_Dev" in runoff["df_details"].columns
    elif forecast_method == "markov":
        assert set(runoff["df_details"].columns) == standard_cols
        assert forecast_result["transition_matrix"].shape == (5, 5)
        assert {"thr_wet", "thr_dry", "ro_hist", "ro_df", "p_ext_wet", "p_ext_dry"}.issubset(set(forecast_result.keys()))

    for png_bytes in outputs.values():
        _assert_valid_png_bytes(png_bytes)


def test_manual_and_excel_agree(config, sample_excel):
    manual = {
        2020: {"Jan": 10.0, "Feb": 100.0, "Mar": 5.0},
        2021: {"Jan": 20.0, "Feb": 200.0, "Mar": 15.0},
        2022: {"Jan": 30.0, "Feb": 300.0, "Mar": 25.0},
    }
    from_manual = build_year_month_df(manual, config=config)
    from_excel = build_from_file(sample_excel, config=config)

    pd.testing.assert_frame_equal(from_manual, from_excel)
