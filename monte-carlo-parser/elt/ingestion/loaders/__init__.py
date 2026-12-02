"""Loaders for persisting raw and intermediate data to PostgreSQL and MinIO."""
from elt.ingestion.loaders.minio_loader import (
    _get_s3_client,
    put_object,
    upload_file_to_minio,
    upload_run_artifacts,
)
from elt.ingestion.loaders.postgres_loader import (
    ensure_artifacts_table,
    ensure_run_metrics_table,
    get_warehouse_engine,
    load_dataframe_to_postgres,
    read_table_from_postgres,
    register_artifacts,
    save_run_metrics,
)

__all__ = [
    "get_warehouse_engine",
    "load_dataframe_to_postgres",
    "read_table_from_postgres",
    "ensure_artifacts_table",
    "register_artifacts",
    "ensure_run_metrics_table",
    "save_run_metrics",
    "_get_s3_client",
    "put_object",
    "upload_file_to_minio",
    "upload_run_artifacts",
]
