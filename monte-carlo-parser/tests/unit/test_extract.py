import os
import sys
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from elt.ingestion.extractors.build_from_file import build_from_file
from elt.ingestion.extractors.build_year_month_df import build_year_month_df


@pytest.fixture
def mock_config():
    """Fake config matching montecarlo.yaml (uses 'Tahun')."""
    config = MagicMock()
    config.columns.months = ["Jan", "Feb", "Mar"]
    config.columns.index = "Tahun"
    config.data.default_sheet_name = "Historical"
    return config


def test_manual_data_perfect_match(mock_config):
    manual_data = {
        2020: {"Jan": 10, "Feb": 20, "Mar": 30},
        2021: {"Jan": 15, "Feb": 25, "Mar": 35},
    }
    df = build_year_month_df(manual_data, config=mock_config)

    assert df.shape == (2, 3)
    assert df.index.name == "Tahun"
    assert list(df.columns) == ["Jan", "Feb", "Mar"]
    assert df.index.tolist() == [2020, 2021]
    assert df.iloc[0]["Jan"] == 10
    assert df.iloc[1]["Mar"] == 35


def test_manual_data_sorted_by_year(mock_config):
    manual_data = {
        2022: {"Jan": 30, "Feb": 40, "Mar": 50},
        2020: {"Jan": 10, "Feb": 20, "Mar": 30},
        2021: {"Jan": 20, "Feb": 30, "Mar": 40},
    }
    df = build_year_month_df(manual_data, config=mock_config)

    assert df.index.tolist() == [2020, 2021, 2022]


def test_manual_data_missing_months_padded_with_na(mock_config):
    manual_data = {2020: {"Jan": 10}}
    df = build_year_month_df(manual_data, config=mock_config)

    assert list(df.columns) == ["Jan", "Feb", "Mar"]
    assert pd.isna(df.iloc[0]["Feb"])
    assert pd.isna(df.iloc[0]["Mar"])


def test_manual_data_reordered_months(mock_config):
    manual_data = {
        2020: {"Mar": 30, "Jan": 10, "Feb": 20},
    }
    df = build_year_month_df(manual_data, config=mock_config)

    assert list(df.columns) == ["Jan", "Feb", "Mar"]
    assert df.iloc[0]["Jan"] == 10
    assert df.iloc[0]["Feb"] == 20
    assert df.iloc[0]["Mar"] == 30


def test_manual_data_does_not_trim_history(mock_config):
    manual_data = {
        2018: {"Jan": 1, "Feb": 2, "Mar": 3},
        2019: {"Jan": 4, "Feb": 5, "Mar": 6},
        2020: {"Jan": 7, "Feb": 8, "Mar": 9},
        2021: {"Jan": 10, "Feb": 11, "Mar": 12},
        2022: {"Jan": 13, "Feb": 14, "Mar": 15},
    }
    df = build_year_month_df(manual_data, config=mock_config)

    assert df.index.tolist() == [2018, 2019, 2020, 2021, 2022]
    assert len(df) == 5


@patch("elt.ingestion.extractors.build_year_month_df.load_config")
def test_manual_data_loads_config_when_not_provided(mock_load_config, mock_config):
    mock_load_config.return_value = mock_config

    manual_data = {2020: {"Jan": 10, "Feb": 20, "Mar": 30}}
    df = build_year_month_df(manual_data)

    mock_load_config.assert_called_once()
    assert df.shape == (1, 3)


@patch("elt.ingestion.extractors.build_from_file.pd.read_excel")
def test_file_reads_with_config_sheet_name(mock_read_excel, mock_config):
    mock_read_excel.return_value = pd.DataFrame({
        "Tahun": [2020, 2021],
        "Jan": [10, 15],
        "Feb": [20, 25],
        "Mar": [30, 35],
    })

    build_from_file("dummy.xlsx", config=mock_config)

    mock_read_excel.assert_called_once_with("dummy.xlsx", sheet_name="Historical")


@patch("elt.ingestion.extractors.build_from_file.pd.read_excel")
def test_file_reorders_and_indexes_columns(mock_read_excel, mock_config):
    mock_read_excel.return_value = pd.DataFrame({
        "Mar": [30, 35],
        "Jan": [10, 15],
        "Unused": ["A", "B"],
        "Feb": [20, 25],
        "Tahun": [2021, 2020],
    })

    df = build_from_file("dummy.xlsx", config=mock_config)

    assert list(df.columns) == ["Jan", "Feb", "Mar"]
    assert df.index.name == "Tahun"
    assert df.index.tolist() == [2020, 2021]
    assert df.iloc[0]["Jan"] == 15
    assert df.iloc[1]["Jan"] == 10


@patch("elt.ingestion.extractors.build_from_file.pd.read_excel")
def test_file_returns_raw_df_when_columns_dont_match(mock_read_excel, mock_config):
    raw = pd.DataFrame({"Something": [1, 2], "Else": [3, 4]})
    mock_read_excel.return_value = raw

    df = build_from_file("dummy.xlsx", config=mock_config)

    pd.testing.assert_frame_equal(df, raw)


@patch("elt.ingestion.extractors.build_from_file.load_config")
@patch("elt.ingestion.extractors.build_from_file.pd.read_excel")
def test_file_loads_config_when_not_provided(mock_read_excel, mock_load_config, mock_config):
    mock_load_config.return_value = mock_config
    mock_read_excel.return_value = pd.DataFrame({
        "Tahun": [2020],
        "Jan": [10], "Feb": [20], "Mar": [30],
    })

    build_from_file("dummy.xlsx")

    mock_load_config.assert_called_once()
