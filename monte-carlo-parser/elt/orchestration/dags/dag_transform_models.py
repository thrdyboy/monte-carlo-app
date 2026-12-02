"""Airflow DAG 2: Transform models (`dag_transform_models`).

Flow:
    gate_mc_tma        >> python_transform_mc_tma        >> dbt_run >> dbt_test
    gate_mc_runoff     >> python_transform_mc_runoff     >> dbt_run >> dbt_test
    gate_markov_runoff >> python_transform_markov_runoff >> dbt_run >> dbt_test

Dynamically skips unselected models based on `dag_run.conf["forecast_method"]`.
Contains no business math; imports callables from `elt.transforms.python`.
"""
from collections.abc import Mapping
from datetime import datetime, timedelta
import os
import sys

from airflow import DAG
from airflow.operators.bash import BashOperator # type: ignore
from airflow.operators.python import PythonOperator, ShortCircuitOperator # type: ignore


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


def _extract_dag_conf(context: Mapping[str, object]) -> dict[str, object]:
    """Return a plain dict copy of `dag_run.conf` from an Airflow task context."""
    dag_run = context.get("dag_run")
    raw_conf = getattr(dag_run, "conf", None)
    if isinstance(raw_conf, Mapping):
        return {str(k): v for k, v in raw_conf.items()}
    return {}


def check_method(target_method: str, **context: object) -> bool:
    """Return True if `dag_run.conf['forecast_method']` matches `target_method`."""
    conf = _extract_dag_conf(context)
    selected_method = str(conf.get("forecast_method", "monte_carlo_tma"))
    return selected_method == target_method


def _build_runtime_config(context: Mapping[str, object]) -> object:
    """Load config and apply numeric overrides from `dag_run.conf`."""
    from elt.config.settings import load_config

    config = load_config()
    conf = _extract_dag_conf(context)

    forecast_years = conf.get("forecast_years")
    if isinstance(forecast_years, (int, float, str)):
        config.monte_carlo.forecast_years = int(forecast_years)

    num_simulations = conf.get("num_simulations")
    if isinstance(num_simulations, (int, float, str)):
        config.monte_carlo.num_simulations = int(num_simulations)

    random_seed = conf.get("random_seed")
    if isinstance(random_seed, (int, float, str)):
        config.monte_carlo.random_seed = int(random_seed)

    curve_number = conf.get("curve_number")
    if isinstance(curve_number, (int, float, str)):
        config.runoff.curve_number = float(curve_number)

    river_basin_area = conf.get("river_basin_area")
    if isinstance(river_basin_area, (int, float, str)):
        config.runoff.river_basin_area = float(river_basin_area)

    return config


def _run_mc_tma(**context: object) -> None:
    from elt.config.settings import AppSettings
    from elt.transforms.python.mc_tma import (
        DEFAULT_N_SIMULATIONS,
        DEFAULT_SEED,
        run_mc_tma_transform,
    )

    cfg = _build_runtime_config(context)
    assert isinstance(cfg, AppSettings)
    conf = _extract_dag_conf(context)

    raw_n_sim = conf.get("num_simulations")
    n_sim = (
        int(raw_n_sim)
        if isinstance(raw_n_sim, (int, float, str))
        else DEFAULT_N_SIMULATIONS
    )
    raw_seed = conf.get("random_seed")
    seed = (
        int(raw_seed)
        if isinstance(raw_seed, (int, float, str))
        else DEFAULT_SEED
    )

    run_mc_tma_transform(
        run_id=str(context["run_id"]),
        n_sim=n_sim,
        seed=seed,
        forecast_years=int(cfg.monte_carlo.forecast_years),
        config=cfg,
        upload_plot=True,
        upload_parquet=True,
    )


def _run_markov_runoff(**context: object) -> None:
    from elt.config.settings import AppSettings
    from elt.transforms.python.markov_runoff import run_markov_runoff_transform

    cfg = _build_runtime_config(context)
    assert isinstance(cfg, AppSettings)
    run_markov_runoff_transform(
        run_id=str(context["run_id"]), config=cfg, upload_artifacts=True
    )


def _run_mc_runoff(**context: object) -> None:
    from elt.config.settings import AppSettings
    from elt.transforms.python.mc_runoff import run_mc_runoff_transform

    cfg = _build_runtime_config(context)
    assert isinstance(cfg, AppSettings)
    run_mc_runoff_transform(
        run_id=str(context["run_id"]), config=cfg, upload_artifacts=True
    )


default_args: dict[str, object] = {
    "owner": "elt",
    "depends_on_past": False,
    "retries": 2,
    "retry_delay": timedelta(minutes=2),
}

DBT_DIR = os.path.join(PROJECT_ROOT, "elt", "transforms", "dbt")
PROFILES_DIR = os.path.join(PROJECT_ROOT, "elt", "config", "dbt")
DBT_FLAGS = (
    f'--project-dir "{DBT_DIR}" '
    f'--profiles-dir "{PROFILES_DIR}" '
    '--target-path "/tmp/dbt_target" '
    '--log-path "/tmp/dbt_logs"'
)

with DAG(
    dag_id="dag_transform_models",
    description="Conditionally run Python transforms based on forecast_method followed by dbt run & test",
    default_args=default_args,
    schedule=None,
    start_date=datetime(2024, 1, 1),
    catchup=False,
    is_paused_upon_creation=False,
    tags=["elt", "transforms", "dbt"],
) as dag:
    gate_mc_tma = ShortCircuitOperator(
        task_id="gate_mc_tma",
        python_callable=check_method,
        op_kwargs={"target_method": "monte_carlo_tma"},
        ignore_downstream_trigger_rules=False,
    )
    gate_mc_runoff = ShortCircuitOperator(
        task_id="gate_mc_runoff",
        python_callable=check_method,
        op_kwargs={"target_method": "monte_carlo_runoff"},
        ignore_downstream_trigger_rules=False,
    )
    gate_markov_runoff = ShortCircuitOperator(
        task_id="gate_markov_runoff",
        python_callable=check_method,
        op_kwargs={"target_method": "markov_runoff"},
        ignore_downstream_trigger_rules=False,
    )

    t_mc_tma = PythonOperator(
        task_id="python_transform_mc_tma",
        python_callable=_run_mc_tma,
    )
    t_mc_runoff = PythonOperator(
        task_id="python_transform_mc_runoff",
        python_callable=_run_mc_runoff,
    )
    t_markov_runoff = PythonOperator(
        task_id="python_transform_markov_runoff",
        python_callable=_run_markov_runoff,
    )

    dbt_run = BashOperator(
        task_id="dbt_run",
        bash_command=f"dbt run {DBT_FLAGS}",
        trigger_rule="none_failed_min_one_success",
    )
    dbt_test = BashOperator(
        task_id="dbt_test",
        bash_command=f"dbt test {DBT_FLAGS}",
    )

    gate_mc_tma >> t_mc_tma >> dbt_run
    gate_mc_runoff >> t_mc_runoff >> dbt_run
    gate_markov_runoff >> t_markov_runoff >> dbt_run
    dbt_run >> dbt_test
