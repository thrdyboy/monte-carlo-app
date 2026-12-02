import os
from typing import Mapping, Optional, Union

from fastapi import HTTPException
import requests

AIRFLOW_API_URL = os.environ.get("AIRFLOW_API_URL", "http://airflow-webserver:8080")
DAG_ID = os.environ.get("AIRFLOW_DAG_ID", "dag_full_pipeline")

DagConfValue = Union[str, int, float, list[str], None]


def _get_credentials() -> tuple[str, str]:
    """Read Airflow credentials from env. Fail loudly if missing."""
    user = os.environ.get("AIRFLOW_API_USER")
    password = os.environ.get("AIRFLOW_API_PASSWORD")
    if not user or not password:
        raise RuntimeError(
            "Missing AIRFLOW_API_USER and/or AIRFLOW_API_PASSWORD environment variables. "
            "These must be set in docker-compose.yaml under the 'api' service, sourced from .env. "
            "Run: docker compose up -d --force-recreate api"
        )
    return user, password


def trigger_dag(
    conf: Mapping[str, DagConfValue],
    dag_run_id: Optional[str] = None,
) -> dict[str, object]:
    """Trigger the Monte Carlo DAG via Airflow's REST API."""
    user, password = _get_credentials()

    url = f"{AIRFLOW_API_URL}/api/v1/dags/{DAG_ID}/dagRuns"
    payload: dict[str, object] = {"conf": conf}
    if dag_run_id:
        payload["dag_run_id"] = dag_run_id

    try:
        resp = requests.post(
            url,
            json=payload,
            auth=(user, password),
            timeout=15,
        )
    except requests.RequestException as e:
        raise HTTPException(status_code=502, detail=f"Cannot reach Airflow: {e}")

    if resp.status_code >= 400:
        raise HTTPException(
            status_code=502,
            detail=f"Airflow rejected the trigger ({resp.status_code}): {resp.text}",
        )

    body = resp.json()
    return dict(body) if isinstance(body, dict) else {}
