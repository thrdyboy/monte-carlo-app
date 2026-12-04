from functools import lru_cache
import io
import os
from typing import Protocol, TypedDict

import boto3
from botocore.client import Config as BotoConfig
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine


class S3StreamBodyProtocol(Protocol):
    def read(self, amt: int | None = None) -> bytes: ...

    def close(self) -> None: ...


class S3GetObjectOutput(TypedDict):
    Body: S3StreamBodyProtocol


class S3ExceptionsProtocol(Protocol):
    NoSuchKey: type[Exception]


class ApiS3ClientProtocol(Protocol):
    exceptions: S3ExceptionsProtocol

    def get_object(self, Bucket: str, Key: str) -> S3GetObjectOutput: ...

    def put_object(
        self, Bucket: str, Key: str, Body: bytes, ContentType: str
    ) -> None: ...


@lru_cache(maxsize=1)
def get_warehouse_engine() -> Engine:
    """SQLAlchemy engine for the warehouse Postgres (cached)."""
    user = os.environ["WAREHOUSE_DB_USER"]
    password = os.environ["WAREHOUSE_DB_PASSWORD"]
    name = os.environ["WAREHOUSE_DB_NAME"]
    host = os.environ.get("WAREHOUSE_DB_HOST", "warehouse-postgres")
    port = int(os.environ.get("WAREHOUSE_DB_PORT", "5432"))

    url = f"postgresql+psycopg2://{user}:{password}@{host}:{port}/{name}"
    return create_engine(url)


@lru_cache(maxsize=1)
def get_s3_client() -> ApiS3ClientProtocol:
    """boto3 S3 client pointed at MinIO (cached)."""
    endpoint = (
        os.environ.get("MINIO_ENDPOINT")
        or os.environ.get("S3_ENDPOINT")
        or "minio:9000"
    )
    if endpoint.startswith(("http://", "https://")):
        formatted_endpoint_url = endpoint
    else:
        secure = os.environ.get("MINIO_SECURE", "").lower() in ("1", "true", "yes")
        scheme = "https" if secure else "http"
        formatted_endpoint_url = f"{scheme}://{endpoint}"

    access = os.environ["MINIO_ROOT_USER"]
    secret = os.environ["MINIO_ROOT_PASSWORD"]
    client: ApiS3ClientProtocol = boto3.client(
        "s3",
        endpoint_url=formatted_endpoint_url,
        aws_access_key_id=access,
        aws_secret_access_key=secret,
        config=BotoConfig(signature_version="s3v4"),
        region_name="us-east-1",
    )
    return client


__all__ = [
    "ApiS3ClientProtocol",
    "S3GetObjectOutput",
    "S3StreamBodyProtocol",
    "get_s3_client",
    "get_warehouse_engine",
    "io",
]
