from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from api.routers import artifacts, forecast_runoff, forecast_tma, runs


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Run on startup: make sure warehouse tables exist if ELT loader is accessible."""
    _ = app
    try:
        from elt.ingestion.loaders.postgres_loader import (
            ensure_artifacts_table,
            ensure_run_metrics_table,
        )

        ensure_artifacts_table()
        ensure_run_metrics_table()
        print("[startup] warehouse tables ready")
    except Exception as e:
        print(f"[startup] warning: could not ensure warehouse tables: {e}")
    yield


app = FastAPI(
    title="Monte Carlo ELT API",
    description="Read-only forecast & artifact API for the TMA / Runoff platform",
    version="0.1.0",
    lifespan=lifespan,
)


DEFAULT_ALLOWED_ORIGINS = (
    "http://localhost:5173,http://127.0.0.1:5173,http://localhost:8000"
)


def _get_allowed_origins() -> list[str]:
    """Read ALLOWED_ORIGINS (comma-separated) from env; fallback to safe local origins."""
    raw = os.environ.get("ALLOWED_ORIGINS") or DEFAULT_ALLOWED_ORIGINS
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


parsed_origins = _get_allowed_origins()

app.add_middleware(
    CORSMiddleware,
    allow_origins=parsed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(artifacts.router)
app.include_router(runs.router)
app.include_router(forecast_tma.router)
app.include_router(forecast_runoff.router)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "OK"}


@app.get("/")
def root() -> dict[str, object]:
    return {
        "service": "monte-carlo-api",
        "docs": "/docs",
        "health": "/health",
        "endpoints": {
            "manual_tma": "POST /api/runs/from-manual/tma",
            "manual_runoff": "POST /api/runs/from-manual/runoff",
            "excel": "POST /api/runs/from-excel",
            "forecast_tma": "GET /v1/forecast/tma",
            "forecast_runoff": "GET /v1/forecast/runoff",
        },
    }
