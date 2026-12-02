"""Airflow DAG 1: EXTRACT + LOAD raw only (`dag_ingest_raw`).

Flow: extract -> upload to MinIO raw -> load to Postgres raw.*
Contains no business math; imports callables from `elt.ingestion`.
"""
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
import json
import os
import sys
import tempfile
from typing import Optional, Protocol

from airflow import DAG
from airflow.operators.python import PythonOperator # type: ignore


def _resolve_project_root() -> str:
    """Resolve the repository root in both Docker (`/app`) and local dev."""
    env_root = os.environ.get("PROJECT_ROOT")
    if env_root and os.path.isdir(os.path.join(env_root, "elt")):
        return env_root
    if os.path.isdir("/app/elt"):
        return "/app"
    return os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))


PROJECT_ROOT = _resolve_project_root()
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


class _DagRunProtocol(Protocol):
    conf: Optional[Mapping[str, object]]


def _extract_dag_conf(context: Mapping[str, object]) -> dict[str, object]:
    """Return a plain dict copy of `dag_run.conf` from an Airflow task context."""
    dag_run = context.get("dag_run")
    raw_conf = getattr(dag_run, "conf", None)
    if isinstance(raw_conf, Mapping):
        return {str(k): v for k, v in raw_conf.items()}
    return {}


_METHOD_TO_S3_PREFIX: dict[str, str] = {
    "monte_carlo_tma": "mc_tma",
    "monte_carlo_runoff": "mc_runoff",
    "markov_runoff": "markov_runoff",
}


def _resolve_s3_key(raw_key: str, forecast_method: str) -> str:
    """Ensure the S3 key is scoped under `<model_name>/...` when no folder prefix is present."""
    model_prefix = _METHOD_TO_S3_PREFIX.get(forecast_method)
    if model_prefix and "/" not in raw_key:
        return f"{model_prefix}/{raw_key}"
    return raw_key


def _ingest_raw_task(**context: object) -> None:
    """Read `dag_run.conf`, fetch manual JSON or Excel from MinIO/local disk,
    and insert into Postgres `raw.tma_input` or `raw.rainfall_input`.
    """
    import pandas as pd

    from elt.config.settings import load_config
    from elt.ingestion.extractors.build_from_file import build_from_file
    from elt.ingestion.extractors.excel_tma import extract_excel_tma
    from elt.ingestion.extractors.json_rainfall import extract_json_rainfall
    from elt.ingestion.loaders.minio_loader import _get_s3_client, put_object
    from elt.ingestion.loaders.postgres_loader import load_dataframe_to_postgres

    config = load_config()
    run_id = str(context["run_id"])
    conf = _extract_dag_conf(context)
    source = str(conf.get("source", "manual"))
    forecast_method = str(conf.get("forecast_method", "monte_carlo_tma"))

    if source == "manual" or bool(conf.get("manual_data_s3_key")):
        bucket = str(conf.get("manual_data_s3_bucket", "artifacts"))
        key_obj = conf.get("manual_data_s3_key")
        if not isinstance(key_obj, str) or not key_obj:
            raise ValueError(
                "source='manual' requires 'manual_data_s3_key' in dag_run.conf."
            )
        resolved_key = _resolve_s3_key(key_obj, forecast_method)

        s3 = _get_s3_client(config)
        obj = s3.get_object(Bucket=bucket, Key=resolved_key)
        parsed: object = json.loads(obj["Body"].read().decode("utf-8"))
        raw_data: object = (
            parsed["data"]
            if isinstance(parsed, dict) and "data" in parsed
            else parsed
        )

        if forecast_method == "monte_carlo_tma":
            if not isinstance(raw_data, list):
                raise ValueError(
                    "forecast_method='monte_carlo_tma' requires a JSON list of TMA records."
                )
            df_tma = pd.DataFrame(raw_data)
            expected_cols = ["Tahun", "Bulan_Nama", "Hari", "Waktu", "TMA (m)"]
            missing = [c for c in expected_cols if c not in df_tma.columns]
            if missing:
                raise ValueError(f"Missing required TMA columns in JSON list: {missing}")

            df_tma = df_tma[expected_cols].copy()
            df_tma["run_id"] = run_id
            df_tma["ingested_at"] = datetime.now(timezone.utc)
            load_dataframe_to_postgres(
                df_tma,
                "raw.tma_input",
                config=config,
                if_exists="append",
            )
            print(
                f"[ingest] Loaded TMA JSON list s3://{bucket}/{key_obj} -> "
                f"raw.tma_input ({len(df_tma)} rows)"
            )
            return

        if forecast_method in ("monte_carlo_runoff", "markov_runoff"):
            if not isinstance(raw_data, dict):
                raise ValueError(
                    f"forecast_method={forecast_method!r} requires a nested year->month JSON dict."
                )
            df_rainfall = extract_json_rainfall(raw_data, run_id=run_id, config=config)
            load_dataframe_to_postgres(
                df_rainfall,
                "raw.rainfall_input",
                config=config,
                if_exists="append",
            )
            print(
                f"[ingest] Loaded runoff JSON dict s3://{bucket}/{key_obj} -> "
                f"raw.rainfall_input ({len(df_rainfall)} rows)"
            )
            return

        raise ValueError(
            f"Unsupported forecast_method in dag_run.conf: {forecast_method!r}"
        )

    def _ingest_excel_file(local_excel_path: str, original_name: str) -> None:
        put_object(
            local_path=local_excel_path,
            object_key=f"runs/{run_id}/{original_name}",
            bucket="raw",
            config=config,
        )
        if forecast_method in ("monte_carlo_runoff", "markov_runoff"):
            df_rainfall = build_from_file(local_excel_path, config=config).reset_index()
            df_rainfall["run_id"] = run_id
            df_rainfall["ingested_at"] = datetime.now(timezone.utc)
            load_dataframe_to_postgres(
                df_rainfall,
                "raw.rainfall_input",
                config=config,
                if_exists="append",
            )
            print(
                f"[ingest] Loaded rainfall Excel {original_name} -> "
                f"raw.rainfall_input ({len(df_rainfall)} rows)"
            )
            return

        if forecast_method == "monte_carlo_tma":
            df_raw = extract_excel_tma(
                file_path=local_excel_path, run_id=run_id, config=config
            )
            expected_cols = ["Tahun", "Bulan_Nama", "Hari", "Waktu", "TMA (m)"]
            missing = [c for c in expected_cols if c not in df_raw.columns]
            if missing:
                raise ValueError(
                    f"Missing required TMA columns in Excel file {original_name!r}: {missing}. "
                    "For monthly rainfall data (Tahun, Jan..Des), choose 'Monte Carlo (Runoff)' "
                    "or 'Markov Chain (Runoff)'."
                )
            df_tma = df_raw[expected_cols + ["run_id", "ingested_at"]].copy()
            load_dataframe_to_postgres(
                df_tma,
                "raw.tma_input",
                config=config,
                if_exists="append",
            )
            print(
                f"[ingest] Loaded TMA Excel {original_name} -> "
                f"raw.tma_input ({len(df_tma)} rows)"
            )
            return

        raise ValueError(
            f"Unsupported forecast_method in dag_run.conf: {forecast_method!r}"
        )

    s3_bucket = str(conf.get("input_file_s3_bucket", "artifacts"))
    s3_key = conf.get("input_file_s3_key")
    if isinstance(s3_key, str) and s3_key:
        resolved_s3_key = _resolve_s3_key(s3_key, forecast_method)
        s3 = _get_s3_client(config)
        suffix = os.path.splitext(resolved_s3_key)[1] or ".xlsx"
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            tmp_path = tmp.name
        try:
            s3.download_file(s3_bucket, resolved_s3_key, tmp_path)
            _ingest_excel_file(tmp_path, os.path.basename(resolved_s3_key))
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        return

    file_path = str(
        conf.get(
            "file_path",
            os.path.join(PROJECT_ROOT, "data", "raw", "uploads", "excel_latest.xlsx"),
        )
    )
    if os.path.exists(file_path):
        _ingest_excel_file(file_path, os.path.basename(file_path))


default_args: dict[str, object] = {
    "owner": "elt",
    "depends_on_past": False,
    "retries": 2,
    "retry_delay": timedelta(minutes=2),
}

with DAG(
    dag_id="dag_ingest_raw",
    description="Extract raw inputs and load to MinIO raw + Postgres raw.*",
    default_args=default_args,
    schedule=None,
    start_date=datetime(2024, 1, 1),
    catchup=False,
    is_paused_upon_creation=False,
    tags=["elt", "ingestion", "raw"],
) as dag:
    ingest_raw = PythonOperator(
        task_id="ingest_raw",
        python_callable=_ingest_raw_task,
    )
