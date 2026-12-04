"""MinIO loader for persisting raw inputs and plot artifacts."""
import io
import os
import urllib.parse
from typing import Optional, Protocol, TypedDict

import boto3
from botocore.client import Config as BotoConfig

from elt.config.settings import ConfigProtocol, load_config


class S3ObjectResponse(TypedDict):
    Body: io.BufferedReader


class S3ClientProtocol(Protocol):
    def upload_file(self, Filename: str, Bucket: str, Key: str) -> None: ...

    def download_file(self, Bucket: str, Key: str, Filename: str) -> None: ...

    def get_object(self, Bucket: str, Key: str) -> S3ObjectResponse: ...

    def put_object(
        self, Bucket: str, Key: str, Body: bytes, ContentType: str
    ) -> None: ...


class UploadedArtifact(TypedDict, total=False):
    bucket: str
    key: str
    size_bytes: int
    local_path: str
    s3_uri: str
    artifact_type: str


def _get_s3_client(config: Optional[ConfigProtocol] = None) -> S3ClientProtocol:
    """Build a boto3 S3 client pointed at MinIO."""
    resolved_config: ConfigProtocol = config if config is not None else load_config()

    endpoint = os.environ.get(
        "MINIO_ENDPOINT", resolved_config.minio.endpoint or "minio:9000"
    )

    parsed = urllib.parse.urlparse(endpoint)
    if parsed.scheme in ("http", "https"):
        endpoint_url = endpoint
    else:
        scheme = "https" if resolved_config.minio.secure else "http"
        endpoint_url = f"{scheme}://{endpoint}"

    client: S3ClientProtocol = boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        aws_access_key_id=resolved_config.minio.access_key,
        aws_secret_access_key=resolved_config.minio.secret_key,
        config=BotoConfig(signature_version="s3v4"),
        region_name="us-east-1",
    )
    return client


def upload_file_to_minio(
    local_path: str,
    object_key: str,
    bucket: str,
    config: Optional[ConfigProtocol] = None,
) -> UploadedArtifact:
    """Upload a single file and return its metadata."""
    resolved_config: ConfigProtocol = config if config is not None else load_config()

    s3 = _get_s3_client(resolved_config)
    s3.upload_file(local_path, bucket, object_key)

    return {
        "bucket": bucket,
        "key": object_key,
        "size_bytes": os.path.getsize(local_path),
        "local_path": local_path,
        "s3_uri": f"s3://{bucket}/{object_key}",
    }


def put_object(
    local_path: str,
    object_key: str,
    bucket: str = "raw",
    config: Optional[ConfigProtocol] = None,
) -> UploadedArtifact:
    """Upload an object to a MinIO bucket (`raw` or `artifacts`)."""
    resolved_config: ConfigProtocol = config if config is not None else load_config()
    return upload_file_to_minio(
        local_path=local_path,
        object_key=object_key,
        bucket=bucket,
        config=resolved_config,
    )


def put_bytes(
    data: bytes,
    object_key: str,
    bucket: str = "artifacts",
    content_type: str = "image/png",
    config: Optional[ConfigProtocol] = None,
) -> UploadedArtifact:
    """Upload raw in-memory bytes directly to a MinIO bucket without writing to disk."""
    resolved_config: ConfigProtocol = config if config is not None else load_config()
    s3 = _get_s3_client(resolved_config)
    s3.put_object(
        Bucket=bucket,
        Key=object_key,
        Body=data,
        ContentType=content_type,
    )
    return {
        "bucket": bucket,
        "key": object_key,
        "size_bytes": len(data),
        "s3_uri": f"s3://{bucket}/{object_key}",
    }


def upload_run_artifacts(
    output_dir: str,
    run_id: str,
    config: Optional[ConfigProtocol] = None,
) -> list[UploadedArtifact]:
    """Upload all .parquet and .png files from a run directory to MinIO."""
    resolved_config: ConfigProtocol = config if config is not None else load_config()

    uploaded: list[UploadedArtifact] = []

    for fname in sorted(os.listdir(output_dir)):
        if fname.endswith(".parquet"):
            local = os.path.join(output_dir, fname)
            key = f"runs/{run_id}/{fname}"
            meta = upload_file_to_minio(
                local, key, resolved_config.minio.bucket_parquet, resolved_config
            )
            parquet_entry: UploadedArtifact = {
                **meta,
                "artifact_type": "parquet",
            }
            uploaded.append(parquet_entry)

    plots_dir = os.path.join(output_dir, "plots")
    if os.path.isdir(plots_dir):
        for fname in sorted(os.listdir(plots_dir)):
            if fname.endswith(".png"):
                local = os.path.join(plots_dir, fname)
                key = f"runs/{run_id}/{fname}"
                meta = upload_file_to_minio(
                    local, key, resolved_config.minio.bucket_plots, resolved_config
                )
                png_entry: UploadedArtifact = {
                    **meta,
                    "artifact_type": "png",
                }
                uploaded.append(png_entry)

    return uploaded
