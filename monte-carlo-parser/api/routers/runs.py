import json
from typing import Optional
import uuid

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from api.airflow_client import DagConfValue, trigger_dag
from api.dependencies import get_s3_client
from api.schemas import (
    BaseManualRunRequest,
    ManualRunoffRequest,
    ManualTMARequest,
    RunInputData,
    RunParameters,
    RunResponse,
)
from api.utils.formatters import sanitize_filename

router = APIRouter(prefix="/api/runs", tags=["runs"])

_RUNOFF_METHOD_TO_MODEL: dict[str, str] = {
    "monte_carlo_runoff": "mc_runoff",
    "markov_runoff": "markov_runoff",
}

_METHOD_TO_S3_PREFIX: dict[str, str] = {
    "monte_carlo_tma": "mc_tma",
    "monte_carlo_runoff": "mc_runoff",
    "markov_runoff": "markov_runoff",
}

_RAW_ARTIFACTS_BUCKET = "artifacts"


def _resolve_model_s3_prefix(forecast_method: str) -> str:
    """Map a forecast_method to its MinIO model subfolder (`mc_tma`, `mc_runoff`, `markov_runoff`)."""
    prefix = _METHOD_TO_S3_PREFIX.get(forecast_method)
    if prefix is None:
        raise HTTPException(
            status_code=400,
            detail=(
                "Invalid forecast_method. Must be one of: "
                "'monte_carlo_tma', 'monte_carlo_runoff', 'markov_runoff'."
            ),
        )
    return prefix


def _upload_and_trigger_manual(
    *,
    payload_bytes: bytes,
    key_prefix: str,
    body: BaseManualRunRequest,
    input_data: RunInputData,
    forecast_method: str,
    selected_models: list[str],
) -> RunResponse:
    """Upload a manual JSON payload to MinIO (`artifacts/<model>/<run_id>/`) and trigger the Airflow DAG."""
    run_id = str(uuid.uuid4())
    model_folder = _resolve_model_s3_prefix(forecast_method)
    object_key = f"{model_folder}/{run_id}/{key_prefix}.json"

    s3 = get_s3_client()
    try:
        s3.put_object(
            Bucket=_RAW_ARTIFACTS_BUCKET,
            Key=object_key,
            Body=payload_bytes,
            ContentType="application/json",
        )
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"MinIO upload failed: {e}")

    conf: dict[str, DagConfValue] = {
        "source": "manual",
        "manual_data_s3_bucket": _RAW_ARTIFACTS_BUCKET,
        "manual_data_s3_key": object_key,
        "runoff_scope": body.runoff_scope,
        "forecast_method": forecast_method,
        "selected_models": selected_models,
    }
    if body.forecast_years is not None:
        conf["forecast_years"] = body.forecast_years
    if body.num_simulations is not None:
        conf["num_simulations"] = body.num_simulations
    if body.random_seed is not None:
        conf["random_seed"] = body.random_seed
    if body.curve_number is not None:
        conf["curve_number"] = body.curve_number
    if body.river_basin_area is not None:
        conf["river_basin_area"] = body.river_basin_area

    parameters: RunParameters = {
        "forecast_years": body.forecast_years,
        "num_simulations": body.num_simulations,
        "random_seed": body.random_seed,
        "curve_number": body.curve_number,
        "river_basin_area": body.river_basin_area,
        "forecast_method": forecast_method,
    }

    result = trigger_dag(conf, dag_run_id=run_id)
    dag_run_id = str(result.get("dag_run_id", run_id))
    return RunResponse(
        status="triggered",
        dag_run_id=dag_run_id,
        source="manual",
        input_path=f"s3://{_RAW_ARTIFACTS_BUCKET}/{object_key}",
        selected_models=selected_models,
        conf=conf,
        input_data=input_data,
        parameters=parameters,
    )


@router.post("/from-manual/tma", response_model=RunResponse)
def run_from_manual_tma(body: ManualTMARequest) -> RunResponse:
    """Upload manual time-series TMA JSON records to MinIO and trigger the `mc_tma` Airflow pipeline."""
    payload = json.dumps({"data": body.data}, indent=2).encode("utf-8")
    return _upload_and_trigger_manual(
        payload_bytes=payload,
        key_prefix="manual_tma",
        body=body,
        input_data=body.data,
        forecast_method="monte_carlo_tma",
        selected_models=["mc_tma"],
    )


@router.post("/from-manual/runoff", response_model=RunResponse)
def run_from_manual_runoff(body: ManualRunoffRequest) -> RunResponse:
    """Upload manual nested year/month rainfall JSON to MinIO and trigger the selected runoff Airflow pipeline."""
    json_safe = {str(year): months for year, months in body.data.items()}
    payload = json.dumps(json_safe, indent=2).encode("utf-8")
    selected_models = [_RUNOFF_METHOD_TO_MODEL[body.forecast_method]]
    return _upload_and_trigger_manual(
        payload_bytes=payload,
        key_prefix="manual_runoff",
        body=body,
        input_data=body.data,
        forecast_method=body.forecast_method,
        selected_models=selected_models,
    )


@router.post("/from-excel", response_model=RunResponse)
async def run_from_excel(
    file: UploadFile = File(...),
    forecast_years: Optional[int] = Form(None),
    num_simulations: Optional[int] = Form(None),
    random_seed: Optional[int] = Form(None),
    curve_number: Optional[float] = Form(None),
    river_basin_area: Optional[float] = Form(None),
    runoff_scope: str = Form("forecast"),
    forecast_method: str = Form("monte_carlo_runoff"),
) -> RunResponse:
    """Upload Excel to MinIO, then trigger the Airflow DAG."""
    if runoff_scope not in (
        "forecast",
        "forecast_mean",
        "combined",
        "combined_mean",
    ):
        raise HTTPException(status_code=400, detail="Invalid runoff_scope")
    if forecast_method not in (
        "monte_carlo_tma",
        "monte_carlo_runoff",
        "markov_runoff",
    ):
        raise HTTPException(
            status_code=400,
            detail=(
                "Invalid forecast_method. Must be one of: "
                "'monte_carlo_tma', 'monte_carlo_runoff', 'markov_runoff'."
            ),
        )

    model_folder = _resolve_model_s3_prefix(forecast_method)
    run_id = str(uuid.uuid4())
    safe_name = sanitize_filename(file.filename, fallback="upload.xlsx")
    object_key = f"{model_folder}/{run_id}/{safe_name}"

    content = await file.read()

    s3 = get_s3_client()
    try:
        s3.put_object(
            Bucket=_RAW_ARTIFACTS_BUCKET,
            Key=object_key,
            Body=content,
            ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"MinIO upload failed: {e}")

    conf: dict[str, DagConfValue] = {
        "source": "file",
        "input_file_s3_bucket": _RAW_ARTIFACTS_BUCKET,
        "input_file_s3_key": object_key,
        "runoff_scope": runoff_scope,
        "forecast_method": forecast_method,
    }
    if forecast_years is not None:
        conf["forecast_years"] = forecast_years
    if num_simulations is not None:
        conf["num_simulations"] = num_simulations
    if random_seed is not None:
        conf["random_seed"] = random_seed
    if curve_number is not None:
        conf["curve_number"] = curve_number
    if river_basin_area is not None:
        conf["river_basin_area"] = river_basin_area

    parameters: RunParameters = {
        "forecast_years": forecast_years,
        "num_simulations": num_simulations,
        "random_seed": random_seed,
        "curve_number": curve_number,
        "river_basin_area": river_basin_area,
        "forecast_method": forecast_method,
    }

    result = trigger_dag(conf, dag_run_id=run_id)
    dag_run_id = str(result.get("dag_run_id", run_id))
    return RunResponse(
        status="triggered",
        dag_run_id=dag_run_id,
        source="file",
        input_path=f"s3://{_RAW_ARTIFACTS_BUCKET}/{object_key}",
        conf=conf,
        input_data=safe_name,
        parameters=parameters,
    )
