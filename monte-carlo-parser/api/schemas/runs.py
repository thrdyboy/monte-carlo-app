from typing import Literal, Optional, Union

from pydantic import BaseModel, Field

DagConfValue = Union[str, int, float, list[str], None]
TmaRecordValue = Union[int, float, str, None]
RunoffForecastMethod = Literal["monte_carlo_runoff", "markov_runoff"]
RunInputData = Union[
    dict[str, dict[str, float]],
    list[dict[str, TmaRecordValue]],
    str,
]
RunParameters = dict[str, DagConfValue]
DEFAULT_SELECTED_MODELS: list[str] = ["mc_tma", "markov_runoff", "mc_runoff"]


class BaseManualRunRequest(BaseModel):
    """Shared forecast parameters for manual JSON pipeline runs."""

    forecast_years: Optional[int] = Field(None, ge=1, le=200)
    num_simulations: Optional[int] = Field(None, ge=1, le=100000)
    random_seed: Optional[int] = None
    curve_number: Optional[float] = Field(None, ge=1, le=100)
    river_basin_area: Optional[float] = Field(None, gt=0)
    runoff_scope: str = Field(
        "forecast", pattern="^(forecast|forecast_mean|combined|combined_mean)$"
    )


class ManualTMARequest(BaseManualRunRequest):
    """Body for POST /api/runs/from-manual/tma."""

    data: list[dict[str, TmaRecordValue]] = Field(
        ...,
        description=(
            "Time-series list of TMA record dicts with columns "
            "Tahun, Bulan_Nama, Hari, Waktu, and 'TMA (m)'."
        ),
    )
    forecast_method: Literal["monte_carlo_tma"] = Field("monte_carlo_tma")


class ManualRunoffRequest(BaseManualRunRequest):
    """Body for POST /api/runs/from-manual/runoff."""

    data: dict[str, dict[str, float]] = Field(
        ...,
        description="Nested year -> month -> rainfall value mapping.",
    )
    forecast_method: RunoffForecastMethod = Field("monte_carlo_runoff")


class RunResponse(BaseModel):
    status: str
    dag_run_id: str
    source: str
    input_path: Optional[str] = None
    selected_models: list[str] = Field(
        default_factory=lambda: list(DEFAULT_SELECTED_MODELS)
    )
    conf: dict[str, DagConfValue]
    input_data: Optional[RunInputData] = None
    parameters: Optional[RunParameters] = None
