"""Airflow DAG 3: Full ELT pipeline (`dag_full_pipeline`).

Orchestrates the modular ELT DAGs end-to-end:
    trigger_ingest_raw (`dag_ingest_raw`)
        >> trigger_transform_models (`dag_transform_models`)
        >> notify
"""
from datetime import datetime, timedelta
import os
import sys
from typing import cast

from airflow import DAG
from airflow.operators.python import PythonOperator # type: ignore
from airflow.operators.trigger_dagrun import TriggerDagRunOperator # type: ignore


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


def _notify(**context: object) -> None:
    run_id = str(context["run_id"])
    print(f"[ops] Full ELT pipeline completed for run_id={run_id}")


default_args: dict[str, object] = {
    "owner": "elt",
    "depends_on_past": False,
    "retries": 2,
    "retry_delay": timedelta(minutes=2),
}

with DAG(
    dag_id="dag_full_pipeline",
    description="End-to-end ELT pipeline orchestrating dag_ingest_raw -> dag_transform_models -> notify",
    default_args=default_args,
    schedule=None,
    start_date=datetime(2024, 1, 1),
    catchup=False,
    is_paused_upon_creation=False,
    render_template_as_native_obj=True,
    tags=["elt", "full_pipeline"],
) as dag:
    trigger_ingest_raw = TriggerDagRunOperator(
        task_id="trigger_ingest_raw",
        trigger_dag_id="dag_ingest_raw",
        trigger_run_id="{{ run_id }}",
        conf=cast(dict[str, object], "{{ dag_run.conf }}"),
        wait_for_completion=True,
        reset_dag_run=True,
        poke_interval=5,
    )

    trigger_transform_models = TriggerDagRunOperator(
        task_id="trigger_transform_models",
        trigger_dag_id="dag_transform_models",
        trigger_run_id="{{ run_id }}",
        conf=cast(dict[str, object], "{{ dag_run.conf }}"),
        wait_for_completion=True,
        reset_dag_run=True,
        poke_interval=5,
    )

    notify = PythonOperator(
        task_id="notify",
        python_callable=_notify,
    )

    trigger_ingest_raw >> trigger_transform_models >> notify
