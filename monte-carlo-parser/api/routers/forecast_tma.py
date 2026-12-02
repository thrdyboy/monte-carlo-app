"""Read-only router for TMA water-level forecasts from `marts.*`."""
from typing import Optional

from fastapi import APIRouter, Query
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from api.dependencies import get_warehouse_engine
from api.utils.formatters import JsonSafeScalar, format_records

router = APIRouter(prefix="/v1/forecast/tma", tags=["forecast_tma"])


@router.get("")
def get_tma_forecast(
    start: Optional[str] = Query(None),
    end: Optional[str] = Query(None),
    granularity: str = Query("daily"),
    limit: int = Query(500, ge=1, le=5000),
) -> list[dict[str, JsonSafeScalar]]:
    """Read TMA Monte Carlo forecast rows from `marts.forecast_tma_daily`."""
    _ = (start, end, granularity)
    engine = get_warehouse_engine()
    sql = text(
        """
        SELECT f."Mean", f."P05", f."P95", f."Max_Sim", f.run_id, f.ingested_at,
               m.mae, m.rmse, m.mape,
               m.forecast_years, m.num_simulations, m.random_seed,
               m.curve_number, m.river_basin_area
        FROM marts.forecast_tma_daily f
        LEFT JOIN run_metrics m ON f.run_id = m.run_id
        ORDER BY f.ingested_at DESC
        LIMIT :limit
    """
    )
    try:
        with engine.connect() as conn:
            rows = conn.execute(sql, {"limit": limit}).mappings().all()
        return format_records(rows)
    except ProgrammingError:
        return []


@router.get("/peaks")
def get_tma_peaks(
    year: Optional[int] = Query(None),
) -> list[dict[str, JsonSafeScalar]]:
    """Read annual peak TMA forecasts from `marts.peak_annual`."""
    _ = year
    engine = get_warehouse_engine()
    sql = text(
        """
        SELECT run_id, peak_max_sim, peak_p95, peak_mean, ingested_at
        FROM marts.peak_annual
    """
    )
    try:
        with engine.connect() as conn:
            rows = conn.execute(sql).mappings().all()
        return format_records(rows)
    except ProgrammingError:
        return []
