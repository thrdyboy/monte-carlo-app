import os
import sys
from unittest.mock import MagicMock

import numpy as np
import pandas as pd
import pytest

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from elt.transforms.python.monte_carlo import (
    _calculate_mape,
    run_monte_carlo,
    run_monte_carlo_iterations,
)
from elt.transforms.python.runoff_measurement_scs_cn import (
    _scs_cn_params,
    build_rekap_bulanan,
    build_rekap_tahunan,
    calculate_runoff_details,
    calculate_runoff_wide,
    hitung_runoff_mm,
)


@pytest.fixture
def mock_config():
    config = MagicMock()
    config.columns.months = ["Jan", "Feb", "Mar"]
    config.columns.index = "Tahun"
    config.monte_carlo.forecast_years = 2
    config.monte_carlo.random_seed = 42
    config.monte_carlo.num_simulations = 50
    config.runoff.curve_number = 75
    config.runoff.river_basin_area = 58.87
    return config


@pytest.fixture
def df_hist():
    df = pd.DataFrame(
        {
            "Jan": [10.0, 20.0, 30.0],
            "Feb": [100.0, 200.0, 300.0],
            "Mar": [5.0, 15.0, 25.0],
        },
        index=[2020, 2021, 2022],
    )
    df.index.name = "Tahun"
    return df


def test_run_monte_carlo_returns_expected_keys(mock_config, df_hist):
    result = run_monte_carlo(df_hist, config=mock_config)

    assert set(result.keys()) == {
        "df_combined", "df_hist", "df_pred",
        "ts_hist", "ts_pred", "ts_pred_std", "ts_pred_conn",
        "metrics", "config",
    }


def test_run_monte_carlo_pred_years_and_shape(mock_config, df_hist):
    result = run_monte_carlo(df_hist, config=mock_config)

    assert result["df_pred"].shape == (2, 3)
    assert list(result["df_pred"].index) == [2023, 2024]
    assert list(result["df_pred"].columns) == ["Jan", "Feb", "Mar"]


def test_run_monte_carlo_combined_shape(mock_config, df_hist):
    result = run_monte_carlo(df_hist, config=mock_config)

    assert result["df_combined"].shape == (5, 3)
    assert list(result["df_combined"].index) == [2020, 2021, 2022, 2023, 2024]


def test_run_monte_carlo_is_deterministic_with_same_seed(mock_config, df_hist):
    r1 = run_monte_carlo(df_hist, config=mock_config)
    r2 = run_monte_carlo(df_hist, config=mock_config)

    pd.testing.assert_frame_equal(r1["df_pred"], r2["df_pred"])


def test_run_monte_carlo_metrics_are_floats(mock_config, df_hist):
    result = run_monte_carlo(df_hist, config=mock_config)

    for k in ("MAE", "RMSE", "MAPE"):
        assert k in result["metrics"]
        assert isinstance(result["metrics"][k], float)


def test_run_monte_carlo_ts_pred_conn_length(mock_config, df_hist):
    result = run_monte_carlo(df_hist, config=mock_config)

    assert len(result["ts_pred_conn"]) == 1 + 2 * 3


def test_iterations_default_uses_num_simulations(mock_config, df_hist):
    result = run_monte_carlo_iterations(df_hist, config=mock_config)

    assert len(result["df_pred_all"]) == mock_config.monte_carlo.num_simulations


def test_iterations_respects_explicit_count(mock_config, df_hist):
    result = run_monte_carlo_iterations(df_hist, n_iterations=10, config=mock_config)

    assert len(result["df_pred_all"]) == 10


def test_iterations_produce_different_draws(mock_config, df_hist):
    result = run_monte_carlo_iterations(df_hist, n_iterations=20, config=mock_config)

    assert (result["df_pred_std"].fillna(0) > 0).any().any()


def test_iterations_mean_shape_matches_single(mock_config, df_hist):
    result = run_monte_carlo_iterations(df_hist, n_iterations=10, config=mock_config)

    assert result["df_pred_mean"].shape == (2, 3)
    assert result["df_pred_std"].shape == (2, 3)
    assert list(result["df_pred_mean"].index) == [2023, 2024]


def test_iterations_combined_uses_mean(mock_config, df_hist):
    result = run_monte_carlo_iterations(df_hist, n_iterations=10, config=mock_config)

    expected = pd.concat([df_hist, result["df_pred_mean"]])
    pd.testing.assert_frame_equal(result["df_combined"], expected)


def test_calculate_mape_handles_zeros():
    assert _calculate_mape([0, 0], [1, 1]) == 0.0
    assert _calculate_mape([100], [110]) == pytest.approx(10.0)


def test_scs_cn_params_from_cn_75():
    S, Ia = _scs_cn_params(75)

    assert S == pytest.approx(84.6667, rel=1e-4)
    assert Ia == pytest.approx(16.9333, rel=1e-4)


def test_runoff_zero_when_below_ia():
    S, Ia = _scs_cn_params(75)
    assert hitung_runoff_mm(10, Ia, S) == 0.0
    assert hitung_runoff_mm(Ia, Ia, S) == 0.0


def test_runoff_formula_matches_scs_cn():
    S, Ia = _scs_cn_params(75)
    Q = hitung_runoff_mm(100, Ia, S)

    assert Q == pytest.approx(41.135, rel=1e-3)


def test_runoff_handles_nan():
    S, Ia = _scs_cn_params(75)
    assert hitung_runoff_mm(np.nan, Ia, S) == 0.0


def test_calculate_runoff_wide_preserves_shape(mock_config, df_hist):
    df_runoff = calculate_runoff_wide(df_hist, config=mock_config)

    assert df_runoff.shape == df_hist.shape
    assert list(df_runoff.columns) == list(df_hist.columns)
    assert list(df_runoff.index) == list(df_hist.index)


def test_calculate_runoff_wide_values_all_non_negative(mock_config, df_hist):
    df_runoff = calculate_runoff_wide(df_hist, config=mock_config)

    assert (df_runoff >= 0).all().all()


def test_calculate_runoff_details_columns(mock_config, df_hist):
    details = calculate_runoff_details(df_hist, config=mock_config)

    expected_cols = {
        "Tahun", "Bulan", "No_Bulan", "Curah_Hujan_mm",
        "Runoff_mm", "Volume_m3", "Debit_m3_per_s", "Koefisien_Limpasan",
    }
    assert set(details.columns) == expected_cols


def test_calculate_runoff_details_row_count(mock_config, df_hist):
    details = calculate_runoff_details(df_hist, config=mock_config)
    assert len(details) == 9


def test_calculate_runoff_details_koef_limpasan(mock_config, df_hist):
    details = calculate_runoff_details(df_hist, config=mock_config)

    mask = details["Curah_Hujan_mm"] > 16.9333
    if mask.any():
        expected = (
            details.loc[mask, "Runoff_mm"] / details.loc[mask, "Curah_Hujan_mm"]
        )
        np.testing.assert_allclose(
            details.loc[mask, "Koefisien_Limpasan"].values,
            expected.values,
            rtol=1e-9,
        )

    mask_zero = details["Curah_Hujan_mm"] <= 16.9333
    assert (details.loc[mask_zero, "Koefisien_Limpasan"] == 0.0).all()


def test_build_rekap_tahunan_shape(mock_config, df_hist):
    details = calculate_runoff_details(df_hist, config=mock_config)
    rekap = build_rekap_tahunan(details, index_col="Tahun")

    assert len(rekap) == 3
    assert "Total_Hujan_mm" in rekap.columns
    assert "Koefisien_Limpasan_Tahunan" in rekap.columns


def test_build_rekap_bulanan_shape(mock_config, df_hist):
    details = calculate_runoff_details(df_hist, config=mock_config)
    rekap = build_rekap_bulanan(details)

    assert len(rekap) == 3
    assert list(rekap["No_Bulan"]) == [1, 2, 3]


def test_pipeline_mc_then_runoff_shapes_align(mock_config, df_hist):
    mc = run_monte_carlo_iterations(df_hist, n_iterations=10, config=mock_config)
    df_runoff = calculate_runoff_wide(mc["df_combined"], config=mock_config)

    assert df_runoff.shape == mc["df_combined"].shape
    assert list(df_runoff.index) == list(mc["df_combined"].index)
    assert list(df_runoff.columns) == list(mc["df_combined"].columns)


def test_pipeline_produces_5_hist_plus_pred_rows(mock_config, df_hist):
    mc = run_monte_carlo_iterations(df_hist, n_iterations=10, config=mock_config)
    details = calculate_runoff_details(mc["df_combined"], config=mock_config)

    assert len(details) == 5 * 3
    assert sorted(details["Tahun"].unique()) == [2020, 2021, 2022, 2023, 2024]
