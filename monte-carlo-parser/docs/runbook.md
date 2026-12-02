# Runbook — TMA / Runoff Forecasting Platform

## Running Tests

```bash
pytest tests/test_transforms_python.py
pytest tests/
```

## Airflow DAGs

1. `dag_ingest_raw`: Extracts raw Excel/JSON inputs, uploads to `s3://raw/`, and loads `raw.tma_input` / `raw.rainfall_input`.
2. `dag_transform_models`: Runs Python transforms (`mc_tma`, `markov_runoff`, `mc_runoff`), then executes `dbt run` and `dbt test`.
3. `dag_full_pipeline`: End-to-end orchestration (`ingest -> transform -> notify`).
