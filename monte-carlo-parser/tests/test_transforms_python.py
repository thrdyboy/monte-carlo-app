"""Pytest suite for `elt/transforms/python/mc_tma.py` using a 10-row fixture."""
from datetime import datetime
import os
import sys
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from elt.transforms.python.mc_tma import (
    bootstrap_monte_carlo,
    build_future_calendar,
    prepare_historical_tma,
    run_mc_tma_transform,
    summarize_tma_simulations,
)


@pytest.fixture
def tma_10_row_fixture() -> pd.DataFrame:
    """10-row historical `raw.tma_input` fixture matching TMA schema."""
    return pd.DataFrame(
        [
            {"Tahun": 2021, "Bulan_Nama": "Jan", "Hari": 1, "Waktu": "06:00", "TMA (m)": 133.20},
            {"Tahun": 2021, "Bulan_Nama": "Jan", "Hari": 1, "Waktu": "12:00", "TMA (m)": 133.35},
            {"Tahun": 2021, "Bulan_Nama": "Jan", "Hari": 1, "Waktu": "18:00", "TMA (m)": 133.40},
            {"Tahun": 2022, "Bulan_Nama": "Jan", "Hari": 1, "Waktu": "06:00", "TMA (m)": 134.10},
            {"Tahun": 2022, "Bulan_Nama": "Jan", "Hari": 1, "Waktu": "12:00", "TMA (m)": 134.25},
            {"Tahun": 2022, "Bulan_Nama": "Jan", "Hari": 1, "Waktu": "18:00", "TMA (m)": 134.30},
            {"Tahun": 2023, "Bulan_Nama": "Mar", "Hari": 16, "Waktu": "06:00", "TMA (m)": 137.80},
            {"Tahun": 2023, "Bulan_Nama": "Mar", "Hari": 16, "Waktu": "12:00", "TMA (m)": 138.10},
            {"Tahun": 2024, "Bulan_Nama": "Mar", "Hari": 16, "Waktu": "06:00", "TMA (m)": 138.50},
            {"Tahun": 2025, "Bulan_Nama": "Mar", "Hari": 16, "Waktu": "12:00", "TMA (m)": 138.90},
        ]
    )


def test_fixture_has_10_rows(tma_10_row_fixture):
    assert len(tma_10_row_fixture) == 10


def test_prepare_historical_tma_parses_datetime_and_sorts(tma_10_row_fixture):
    hist_df = prepare_historical_tma(tma_10_row_fixture)

    assert len(hist_df) == 10
    assert {"Bulan", "Waktu_clean", "Datetime", "TMA (m)"}.issubset(hist_df.columns)
    assert hist_df["Datetime"].is_monotonic_increasing


def test_bootstrap_monte_carlo_shape_and_reproducibility(tma_10_row_fixture):
    hist_df = prepare_historical_tma(tma_10_row_fixture)
    fut_df = build_future_calendar(start_date="2026-01-01", end_date="2026-01-02")

    sim_1 = bootstrap_monte_carlo(hist_df, fut_df, n_sim=100, seed=42)
    sim_2 = bootstrap_monte_carlo(hist_df, fut_df, n_sim=100, seed=42)

    assert sim_1.shape == (len(fut_df), 100)
    np.testing.assert_allclose(sim_1, sim_2)


def test_run_mc_tma_transform_writes_intermediate_summary(tma_10_row_fixture):
    """Verify `run_mc_tma_transform` computes Mean, P05, P95, Max_Sim, run_id, ingested_at and calls `postgres_loader`."""
    run_id = "11111111-2222-3333-4444-555555555555"

    with patch("elt.transforms.python.mc_tma.load_dataframe_to_postgres") as mock_loader:
        summary_df = run_mc_tma_transform(
            raw_df=tma_10_row_fixture,
            run_id=run_id,
            n_sim=100,
            seed=42,
            start_date="2026-01-01",
            end_date="2026-01-02",
        )

    required_cols = {"Mean", "P05", "P95", "Max_Sim", "run_id", "ingested_at"}
    assert required_cols.issubset(summary_df.columns)
    assert len(summary_df) == 6

    assert (summary_df["P05"] <= summary_df["Mean"]).all()
    assert (summary_df["Mean"] <= summary_df["P95"]).all()
    assert (summary_df["P95"] <= summary_df["Max_Sim"]).all()
    assert (summary_df["run_id"] == run_id).all()
    assert all(isinstance(ts, datetime) for ts in summary_df["ingested_at"])

    assert mock_loader.call_count == 2
    summary_call_args, _ = mock_loader.call_args_list[0]
    assert required_cols.issubset(summary_call_args[0].columns)
    pd.testing.assert_frame_equal(
        summary_call_args[0], summary_df[list(summary_call_args[0].columns)]
    )
    assert summary_call_args[1] == "intermediate.mc_tma_summary"

    metrics_call_args, metrics_call_kwargs = mock_loader.call_args_list[1]
    assert metrics_call_args[1] == "run_metrics"
    assert metrics_call_kwargs["if_exists"] == "append"
    metrics_df = metrics_call_args[0]
    assert len(metrics_df) == 1
    assert metrics_df.loc[0, "run_id"] == run_id
    assert metrics_df.loc[0, "forecast_method"] == "monte_carlo_tma"
    assert metrics_df.loc[0, "num_simulations"] == 100
    assert metrics_df.loc[0, "random_seed"] == 42
    assert isinstance(float(metrics_df.loc[0, "mae"]), float)
    assert isinstance(float(metrics_df.loc[0, "rmse"]), float)
    assert isinstance(float(metrics_df.loc[0, "mape"]), float)
    assert float(metrics_df.loc[0, "rmse"]) > 0.0
    assert float(metrics_df.loc[0, "mae"]) > 0.0
    assert float(metrics_df.loc[0, "mape"]) > 0.0


def test_run_mc_tma_transform_uploads_png_docx_xlsx_parquet(tma_10_row_fixture) -> None:
    """Verify `run_mc_tma_transform` uploads PNG, DOCX, XLSX, and Parquet in memory and computes metrics."""
    import io

    from elt.transforms.python.mc_tma import (
        hitung_cakupan_interval,
        hitung_metrik_akurasi,
    )

    # Verify accuracy metric helpers
    y_true = np.array([133.0, 134.0, 135.0], dtype=float)
    y_pred = np.array([133.5, 133.5, 135.0], dtype=float)
    acc = hitung_metrik_akurasi(y_true, y_pred)
    assert acc["n_observasi"] == 3
    assert acc["RMSE_m"] > 0.0
    assert acc["MAE_m"] > 0.0
    assert acc["MAPE_pct"] > 0.0
    assert hitung_cakupan_interval(y_true, y_pred - 1.0, y_pred + 1.0) == 100.0

    run_id = "22222222-3333-4444-5555-666666666666"
    with (
        patch("elt.transforms.python.mc_tma.load_dataframe_to_postgres") as mock_pg,
        patch("elt.transforms.python.mc_tma.put_bytes") as mock_put,
    ):
        summary_df = run_mc_tma_transform(
            raw_df=tma_10_row_fixture,
            run_id=run_id,
            n_sim=50,
            seed=42,
            start_date="2026-01-01",
            end_date="2026-01-02",
            upload_plot=True,
            upload_parquet=True,
        )

    assert len(summary_df) == 6
    assert mock_pg.call_count == 2
    assert mock_pg.call_args_list[0].args[1] == "intermediate.mc_tma_summary"
    assert mock_pg.call_args_list[1].args[1] == "run_metrics"
    assert mock_put.call_count == 5

    uploaded = {
        (c.kwargs["bucket"], c.kwargs["object_key"]): (
            c.kwargs["content_type"],
            c.kwargs["data"],
        )
        for c in mock_put.call_args_list
    }
    for plot_name in ("Grafik_Garis_TMA.png", "Grafik_Sebaran_Bulan_Puncak.png"):
        assert ("mc-plots", f"mc_tma/{run_id}/{plot_name}") in uploaded
        png_ct, png_bytes = uploaded[("mc-plots", f"mc_tma/{run_id}/{plot_name}")]
        assert png_ct == "image/png"
        assert png_bytes[:8] == b"\x89PNG\r\n\x1a\n"

    docx_key = f"mc_tma/{run_id}/Analisis_Prediksi_TMA_Bootstrap_MonteCarlo.docx"
    assert ("mc-parquet", docx_key) in uploaded
    docx_ct, docx_bytes = uploaded[("mc-parquet", docx_key)]
    assert (
        docx_ct
        == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    assert docx_bytes[:2] == b"PK"
    from docx import Document

    doc = Document(io.BytesIO(docx_bytes))
    full_docx_text = "\n".join(p.text for p in doc.paragraphs)
    assert "wonogiri" not in full_docx_text.lower()
    assert "WARNING: Very small dataset detected" in full_docx_text
    assert "1. Ringkasan Hasil" in full_docx_text

    xlsx_key = f"mc_tma/{run_id}/Hasil_Prediksi_TMA.xlsx"
    assert ("mc-parquet", xlsx_key) in uploaded
    xlsx_ct, xlsx_bytes = uploaded[("mc-parquet", xlsx_key)]
    assert (
        xlsx_ct
        == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    with pd.ExcelFile(io.BytesIO(xlsx_bytes)) as xls:
        assert xls.sheet_names == [
            "Prediksi_Harian",
            "Puncak_Per_Tahun",
            "Sebaran_Bulan_Puncak",
            "Akurasi",
            "Backtest_Rolling",
            "Pilih_Panjang_Blok",
            "Puncak_Tahunan_Teramati",
        ]

    pq_key = f"mc_tma/{run_id}/hasil_prediksi.parquet"
    assert ("mc-parquet", pq_key) in uploaded
    pq_ct, pq_bytes = uploaded[("mc-parquet", pq_key)]
    assert pq_ct == "application/octet-stream"
    pq_df = pd.read_parquet(io.BytesIO(pq_bytes))
    assert list(pq_df.columns) == ["section", "payload_json"]
    assert "puncak" in set(pq_df["section"].tolist())


def test_run_mc_tma_transform_respects_forecast_years_horizon(
    tma_10_row_fixture: pd.DataFrame,
) -> None:
    """Verify `forecast_years=10` (via param or config) generates a 10-year forecast (2026-2035)."""
    import io
    import json

    from elt.config.settings import load_config

    cfg = load_config()
    cfg.monte_carlo.forecast_years = 10
    run_id = "33333333-4444-5555-6666-777777777777"

    with (
        patch("elt.transforms.python.mc_tma.load_dataframe_to_postgres") as mock_pg,
        patch("elt.transforms.python.mc_tma.put_bytes") as mock_put,
    ):
        summary_df = run_mc_tma_transform(
            raw_df=tma_10_row_fixture,
            run_id=run_id,
            n_sim=20,
            seed=42,
            config=cfg,
            upload_plot=True,
            upload_parquet=True,
        )

    assert sorted(summary_df["Tahun"].unique().tolist()) == list(range(2026, 2036))

    metrics_df = mock_pg.call_args_list[1].args[0]
    assert int(metrics_df.loc[0, "forecast_years"]) == 10

    uploaded = {
        (c.kwargs["bucket"], c.kwargs["object_key"]): c.kwargs["data"]
        for c in mock_put.call_args_list
    }
    pq_bytes = uploaded[("mc-parquet", f"mc_tma/{run_id}/hasil_prediksi.parquet")]
    pq_df = pd.read_parquet(io.BytesIO(pq_bytes))
    sections = {
        str(row["section"]): json.loads(str(row["payload_json"]))
        for _, row in pq_df.iterrows()
    }
    assert sections["model"]["forecast_years"] == 10
    assert [int(r["tahun"]) for r in sections["puncak"]["per_tahun"]] == list(
        range(2026, 2036)
    )


@pytest.mark.parametrize(
    ("bulan_input", "expected_month"),
    [
        ("January", 1),
        ("Januari", 1),
        ("Jan", 1),
        ("JAN", 1),
        ("jan", 1),
        ("1", 1),
        ("01", 1),
        ("Agustus", 8),
        ("aug", 8),
        ("Okt", 10),
        ("December", 12),
        ("Desember", 12),
    ],
)
def test_prepare_historical_tma_maps_robust_bulan_nama(
    bulan_input: str, expected_month: int
) -> None:
    """Verify English, Indonesian, abbreviated, case-insensitive, and numeric month strings map to 1-12."""
    raw_df = pd.DataFrame(
        [
            {
                "Tahun": 2024,
                "Bulan_Nama": bulan_input,
                "Hari": 15,
                "Waktu": "06:00",
                "TMA (m)": 135.25,
            }
        ]
    )
    hist_df = prepare_historical_tma(raw_df)
    assert int(hist_df["Bulan"].iloc[0]) == expected_month


def test_prepare_historical_tma_rejects_invalid_bulan_nama() -> None:
    """Verify invalid month strings raise a clear ValueError."""
    raw_df = pd.DataFrame(
        [
            {
                "Tahun": 2024,
                "Bulan_Nama": "NotAMonth",
                "Hari": 15,
                "Waktu": "06:00",
                "TMA (m)": 135.25,
            }
        ]
    )
    with pytest.raises(ValueError, match="Invalid Bulan_Nama"):
        prepare_historical_tma(raw_df)


def test_pivot_rainfall_to_wide_from_long_format() -> None:
    """Verify long-format `raw.rainfall_input` pivots into Year x Months matrix."""
    from elt.config.settings import load_config
    from elt.transforms.python.markov_runoff import pivot_rainfall_to_wide

    cfg = load_config()
    cfg.columns.months = ["Jan", "Feb", "Mar"]
    long_df = pd.DataFrame(
        [
            {"Tahun": 2021, "Bulan": "Jan", "Curah_Hujan_mm": 110.0},
            {"Tahun": 2021, "Bulan": "Feb", "Curah_Hujan_mm": 120.0},
            {"Tahun": 2021, "Bulan": "Mar", "Curah_Hujan_mm": 130.0},
            {"Tahun": 2022, "Bulan": "1", "Curah_Hujan_mm": 210.0},
            {"Tahun": 2022, "Bulan": "2", "Curah_Hujan_mm": 220.0},
            {"Tahun": 2022, "Bulan": "3", "Curah_Hujan_mm": 230.0},
        ]
    )

    wide_df = pivot_rainfall_to_wide(long_df, cfg)
    assert list(wide_df.index) == [2021, 2022]
    assert list(wide_df.columns) == ["Jan", "Feb", "Mar"]
    assert float(wide_df.loc[2022, "Feb"]) == 220.0


def test_run_mc_runoff_transform_persists_and_uploads_in_memory() -> None:
    """Verify `run_mc_runoff_transform` writes Postgres and uploads 4 Parquets + Excel + 7 PNGs to MinIO."""
    import io

    from elt.config.settings import load_config
    from elt.transforms.python.mc_runoff import run_mc_runoff_transform

    cfg = load_config()
    cfg.columns.months = ["Jan", "Feb", "Mar"]
    cfg.monte_carlo.num_simulations = 10
    cfg.monte_carlo.forecast_years = 2

    raw_df = pd.DataFrame(
        [
            {"Tahun": 2020, "Jan": 100.0, "Feb": 150.0, "Mar": 80.0},
            {"Tahun": 2021, "Jan": 120.0, "Feb": 180.0, "Mar": 90.0},
            {"Tahun": 2022, "Jan": 140.0, "Feb": 200.0, "Mar": 110.0},
        ]
    )
    run_id = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"

    with (
        patch("elt.transforms.python.mc_runoff.load_dataframe_to_postgres") as mock_pg,
        patch("elt.transforms.python.mc_runoff.put_bytes") as mock_put,
    ):
        result = run_mc_runoff_transform(
            df_raw=raw_df,
            run_id=run_id,
            config=cfg,
            persist=True,
            upload_artifacts=True,
        )

    assert result["run_id"] == run_id
    assert len(result["df_runoff_details"]) == 6
    assert mock_pg.call_count == 2
    assert mock_pg.call_args_list[0].args[1] == "intermediate.mc_runoff_details"
    assert mock_pg.call_args_list[1].args[1] == "run_metrics"
    mc_metrics_df = mock_pg.call_args_list[1].args[0]
    assert len(mc_metrics_df) == 1
    assert mc_metrics_df.loc[0, "run_id"] == run_id
    assert mc_metrics_df.loc[0, "forecast_method"] == "monte_carlo_runoff"
    assert mc_metrics_df.loc[0, "mae"] == pytest.approx(
        result["forecast_result"]["metrics"]["MAE"]
    )
    assert mc_metrics_df.loc[0, "rmse"] == pytest.approx(
        result["forecast_result"]["metrics"]["RMSE"]
    )
    assert mc_metrics_df.loc[0, "mape"] == pytest.approx(
        result["forecast_result"]["metrics"]["MAPE"]
    )

    assert mock_put.call_count == 12
    uploaded = [
        (
            c.kwargs["bucket"],
            c.kwargs["object_key"],
            c.kwargs["content_type"],
            c.kwargs["data"],
        )
        for c in mock_put.call_args_list
    ]
    expected_parquet_keys = [
        f"mc_runoff/{run_id}/mc_combined.parquet",
        f"mc_runoff/{run_id}/rekap_bulanan.parquet",
        f"mc_runoff/{run_id}/rekap_tahunan.parquet",
        f"mc_runoff/{run_id}/runoff_details.parquet",
    ]
    assert [key for _, key, _, _ in uploaded[:4]] == expected_parquet_keys
    for bucket, _key, content_type, data in uploaded[:4]:
        assert bucket == "mc-parquet"
        assert content_type == "application/octet-stream"
        assert len(data) > 0

    excel_bucket, excel_key, excel_ct, excel_bytes = uploaded[4]
    assert excel_bucket == "mc-parquet"
    assert excel_key == f"mc_runoff/{run_id}/mc_runoff_results.xlsx"
    assert (
        excel_ct
        == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    with pd.ExcelFile(io.BytesIO(excel_bytes)) as xls:
        assert xls.sheet_names == [
            "mc_combined",
            "rekap_bulanan",
            "rekap_tahunan",
            "runoff_details",
        ]
        assert list(pd.read_excel(xls, sheet_name="mc_combined").columns) == [
            "Jan",
            "Feb",
            "Mar",
        ]
        assert "run_id" not in pd.read_excel(xls, sheet_name="runoff_details").columns

    expected_plot_keys = [
        f"mc_runoff/{run_id}/01_forecast_time_series.png",
        f"mc_runoff/{run_id}/02_forecast_heatmap_with_history.png",
        f"mc_runoff/{run_id}/03_forecast_heatmap_sample.png",
        f"mc_runoff/{run_id}/04_runoff_yearly.png",
        f"mc_runoff/{run_id}/05_runoff_time_series.png",
        f"mc_runoff/{run_id}/06_runoff_monthly_avg.png",
        f"mc_runoff/{run_id}/07_runoff_discharge.png",
    ]
    assert [key for _, key, _, _ in uploaded[5:]] == expected_plot_keys
    for bucket, _key, _ct, data in uploaded[5:]:
        assert bucket == "mc-plots"
        assert data[:8] == b"\x89PNG\r\n\x1a\n"


def test_run_markov_runoff_transform_persists_and_uploads_in_memory() -> None:
    """Verify `run_markov_runoff_transform` writes Postgres and uploads 7 Parquets + Excel + 6 PNGs to MinIO."""
    import io

    from elt.config.settings import load_config
    from elt.transforms.python.markov_runoff import run_markov_runoff_transform

    cfg = load_config()
    cfg.columns.months = ["Jan", "Feb", "Mar"]
    cfg.monte_carlo.num_simulations = 10
    cfg.monte_carlo.forecast_years = 2

    raw_df = pd.DataFrame(
        [
            {"Tahun": 2020, "Jan": 100.0, "Feb": 150.0, "Mar": 80.0},
            {"Tahun": 2021, "Jan": 120.0, "Feb": 180.0, "Mar": 90.0},
            {"Tahun": 2022, "Jan": 140.0, "Feb": 200.0, "Mar": 110.0},
            {"Tahun": 2023, "Jan": 90.0, "Feb": 160.0, "Mar": 70.0},
        ]
    )
    run_id = "bbbbbbbb-cccc-dddd-eeee-ffffffffffff"

    with (
        patch("elt.transforms.python.markov_runoff.load_dataframe_to_postgres") as mock_pg,
        patch("elt.transforms.python.markov_runoff.put_bytes") as mock_put,
    ):
        result = run_markov_runoff_transform(
            df_raw=raw_df,
            run_id=run_id,
            config=cfg,
            persist=True,
            upload_artifacts=True,
        )

    assert result["run_id"] == run_id
    assert len(result["df_runoff_details"]) == 6
    assert mock_pg.call_count == 2
    assert mock_pg.call_args_list[0].args[1] == "intermediate.markov_runoff_details"
    assert mock_pg.call_args_list[1].args[1] == "run_metrics"
    mk_metrics_df = mock_pg.call_args_list[1].args[0]
    assert len(mk_metrics_df) == 1
    assert mk_metrics_df.loc[0, "run_id"] == run_id
    assert mk_metrics_df.loc[0, "forecast_method"] == "markov_runoff"
    assert mk_metrics_df.loc[0, "mae"] == pytest.approx(
        result["forecast_result"]["metrics"]["MAE"]
    )
    assert mk_metrics_df.loc[0, "rmse"] == pytest.approx(
        result["forecast_result"]["metrics"]["RMSE"]
    )
    assert mk_metrics_df.loc[0, "mape"] == pytest.approx(
        result["forecast_result"]["metrics"]["MAPE"]
    )

    assert mock_put.call_count == 14
    uploaded = [
        (
            c.kwargs["bucket"],
            c.kwargs["object_key"],
            c.kwargs["content_type"],
            c.kwargs["data"],
        )
        for c in mock_put.call_args_list
    ]
    expected_parquet_keys = [
        f"markov_runoff/{run_id}/matriks_transisi.parquet",
        f"markov_runoff/{run_id}/mc_combined.parquet",
        f"markov_runoff/{run_id}/prob_sangat_basah.parquet",
        f"markov_runoff/{run_id}/prob_sangat_kering.parquet",
        f"markov_runoff/{run_id}/rekap_bulanan.parquet",
        f"markov_runoff/{run_id}/rekap_tahunan.parquet",
        f"markov_runoff/{run_id}/runoff_details.parquet",
    ]
    assert [key for _, key, _, _ in uploaded[:7]] == expected_parquet_keys
    for bucket, _key, content_type, data in uploaded[:7]:
        assert bucket == "mc-parquet"
        assert content_type == "application/octet-stream"
        assert len(data) > 0

    excel_bucket, excel_key, excel_ct, excel_bytes = uploaded[7]
    assert excel_bucket == "mc-parquet"
    assert excel_key == f"markov_runoff/{run_id}/markov_runoff_results.xlsx"
    assert (
        excel_ct
        == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    with pd.ExcelFile(io.BytesIO(excel_bytes)) as xls:
        assert xls.sheet_names == [
            "matriks_transisi",
            "mc_combined",
            "prob_sangat_basah",
            "prob_sangat_kering",
            "rekap_bulanan",
            "rekap_tahunan",
            "runoff_details",
        ]
        assert list(pd.read_excel(xls, sheet_name="matriks_transisi").columns) == [
            "Dari_State",
            "Sangat Kering",
            "Kering",
            "Normal",
            "Basah",
            "Sangat Basah",
        ]
        assert list(pd.read_excel(xls, sheet_name="mc_combined").columns) == [
            "Jan",
            "Feb",
            "Mar",
        ]
        assert list(pd.read_excel(xls, sheet_name="prob_sangat_basah").columns) == [
            "Tahun",
            "Jan",
            "Feb",
            "Mar",
        ]
        assert "run_id" not in pd.read_excel(xls, sheet_name="runoff_details").columns

    expected_plot_keys = [
        f"markov_runoff/{run_id}/01_markov_time_series.png",
        f"markov_runoff/{run_id}/02_ch_runoff_curve.png",
        f"markov_runoff/{run_id}/03_runoff_yearly.png",
        f"markov_runoff/{run_id}/04_runoff_discharge.png",
        f"markov_runoff/{run_id}/05_runoff_monthly_avg.png",
        f"markov_runoff/{run_id}/06_runoff_time_series.png",
    ]
    assert [key for _, key, _, _ in uploaded[8:]] == expected_plot_keys
    for bucket, _key, _ct, data in uploaded[8:]:
        assert bucket == "mc-plots"
        assert data[:8] == b"\x89PNG\r\n\x1a\n"
