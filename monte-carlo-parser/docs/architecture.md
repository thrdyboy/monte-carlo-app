# Architecture — TMA / Runoff Forecasting Platform

## ELT Pipeline Overview

The platform follows an **ELT (Extract → Load → Transform)** architecture:

1. **Extract & Load Raw (`ingestion/`)**
   - Extractors (`ingestion/extractors/excel_tma.py`, `ingestion/extractors/json_rainfall.py`) read raw Excel/JSON inputs.
   - Loaders (`ingestion/loaders/postgres_loader.py`, `ingestion/loaders/minio_loader.py`) persist 1:1 raw copies to `raw.*` in PostgreSQL and `s3://raw/` in MinIO before any mathematical transformation runs.
2. **Transform (`transforms/python/` & `transforms/dbt/`)**
   - **Python transforms (`transforms/python/`)**: Own all statistical and numerical modeling (`mc_tma.py`, `markov_runoff.py`, `mc_runoff.py`, `plotting.py`) and write outputs to `intermediate.*` keyed by `run_id` and `ingested_at`.
   - **dbt models (`transforms/dbt/`)**: Clean, join, aggregate, and promote `raw.*` and `intermediate.*` tables into API-facing `marts.*` tables.
3. **Orchestration (`orchestration/dags/`)**
   - Airflow DAGs (`dag_ingest_raw.py`, `dag_transform_models.py`, `dag_full_pipeline.py`) orchestrate ingestion, Python transforms, and dbt runs without embedding business math.
4. **Read-Only API (`api/`)**
   - FastAPI serves forecast results from `marts.*` and presigned MinIO URLs for plots.
