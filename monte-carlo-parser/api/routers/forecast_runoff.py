"""Read-only router for SCS-CN rainfall-runoff forecasts from `marts.*`."""
from typing import Literal

from fastapi import APIRouter, Query
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from api.dependencies import get_warehouse_engine
from api.utils.formatters import JsonSafeScalar, format_records

router = APIRouter(prefix="/v1/forecast/runoff", tags=["forecast_runoff"])


@router.get("")
def get_runoff_forecast(
    model: Literal["markov", "mc"] = Query("mc"),
    limit: int = Query(500, ge=1, le=5000),
) -> list[dict[str, JsonSafeScalar]]:
    """Read runoff forecast rows from `marts.forecast_runoff`."""
    engine = get_warehouse_engine()
    sql = text(
        """
        SELECT f.*, m.mae, m.rmse, m.mape,
               m.forecast_years, m.num_simulations, m.random_seed,
               m.curve_number, m.river_basin_area
        FROM marts.forecast_runoff f
        LEFT JOIN run_metrics m ON f.run_id = m.run_id
        WHERE f.model_type = :model
        ORDER BY f.ingested_at DESC
        LIMIT :limit
    """
    )
    try:
        with engine.connect() as conn:
            rows = (
                conn.execute(sql, {"model": model, "limit": limit})
                .mappings()
                .all()
            )
        return format_records(rows)
    except ProgrammingError:
        return []
