from collections.abc import Iterator
import io
import json
import os
from typing import Literal, Optional, TypedDict
from urllib.parse import quote

from botocore.exceptions import ClientError, EndpointConnectionError
from fastapi import APIRouter, HTTPException, Query
import pandas as pd
from pydantic import BaseModel
from sqlalchemy import text
from starlette.responses import StreamingResponse

from api.dependencies import get_s3_client, get_warehouse_engine

router = APIRouter(prefix="/api/artifacts", tags=["artifacts"])

ForecastMethodParam = Literal[
    "monte_carlo_runoff", "markov_runoff", "monte_carlo_tma"
]

_METHOD_TO_PLOT_PREFIX: dict[str, str] = {
    "monte_carlo_runoff": "mc_runoff/",
    "markov_runoff": "markov_runoff/",
    "monte_carlo_tma": "mc_tma/",
}

_METHOD_TO_EXCEL_FILENAME: dict[str, str] = {
    "monte_carlo_runoff": "mc_runoff_results.xlsx",
    "markov_runoff": "markov_runoff_results.xlsx",
    "monte_carlo_tma": "Hasil_Prediksi_TMA.xlsx",
}

_METHOD_TO_DOCX_FILENAME: dict[str, str] = {
    "monte_carlo_tma": "Analisis_Prediksi_TMA_Bootstrap_MonteCarlo.docx",
}

_ALLOWED_READ_BUCKETS: frozenset[str] = frozenset({"mc-plots", "mc-parquet"})

CHUNK_SIZE = 64 * 1024

_EXT_TO_CONTENT_TYPE: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".parquet": "application/octet-stream",
    ".json": "application/json",
    ".csv": "text/csv",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


class ArtifactRow(TypedDict):
    id: int
    bucket: Optional[str]
    object_key: Optional[str]
    artifact_type: str
    file_size_bytes: Optional[int]
    run_id: str
    s3_uri: Optional[str]
    local_path: Optional[str]


def _fetch_artifact_row(artifact_id: int) -> ArtifactRow:
    """Load one row from the artifacts table."""
    engine = get_warehouse_engine()
    sql = text(
        """
        SELECT id, bucket, object_key, artifact_type,
               file_size_bytes, run_id, s3_uri, local_path
        FROM artifacts
        WHERE id = :id
    """
    )
    with engine.connect() as conn:
        row = conn.execute(sql, {"id": artifact_id}).mappings().first()

    if not row:
        raise HTTPException(
            status_code=404, detail=f"Artifact {artifact_id} not found"
        )

    return {
        "id": int(row["id"]),
        "bucket": str(row["bucket"]) if row["bucket"] is not None else None,
        "object_key": str(row["object_key"]) if row["object_key"] is not None else None,
        "artifact_type": str(row["artifact_type"]),
        "file_size_bytes": (
            int(row["file_size_bytes"])
            if row["file_size_bytes"] is not None
            else None
        ),
        "run_id": str(row["run_id"]),
        "s3_uri": str(row["s3_uri"]) if row["s3_uri"] is not None else None,
        "local_path": str(row["local_path"]) if row["local_path"] is not None else None,
    }


def _guess_content_type(object_key: str) -> str:
    """Infer content type from file extension."""
    ext = os.path.splitext(object_key or "")[1].lower()
    return _EXT_TO_CONTENT_TYPE.get(ext, "application/octet-stream")


def _stream_s3_object(bucket: str, key: str) -> Iterator[bytes]:
    """Yield chunks from a MinIO object."""
    s3 = get_s3_client()
    try:
        obj = s3.get_object(Bucket=bucket, Key=key)
    except s3.exceptions.NoSuchKey:
        raise HTTPException(
            status_code=404, detail=f"Object not found in storage: {key}"
        )
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Storage error: {e}")

    body = obj["Body"]

    def _iterator() -> Iterator[bytes]:
        try:
            while True:
                chunk = body.read(CHUNK_SIZE)
                if not chunk:
                    break
                yield chunk
        finally:
            body.close()

    return _iterator()


class PlotItemResponse(BaseModel):
    id: int
    name: str
    size_bytes: int
    view_url: str
    download_url: str


class LatestPlotsApiResponse(BaseModel):
    run_id: str
    count: int
    plots: list[PlotItemResponse]


@router.get("/plots")
def list_latest_plots(
    method: ForecastMethodParam = Query("monte_carlo_runoff"),
    run_id: Optional[str] = Query(None),
) -> LatestPlotsApiResponse:
    """List PNG plots stored in MinIO (`mc-plots/<model>/<run_id>/`) for the selected method."""
    prefix = _METHOD_TO_PLOT_PREFIX[method]
    s3 = get_s3_client()
    list_prefix = f"{prefix}{run_id}/" if run_id else prefix
    try:
        resp = s3.list_objects_v2(Bucket="mc-plots", Prefix=list_prefix)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Storage error: {e}")

    contents = resp.get("Contents", [])
    png_objs = [
        obj
        for obj in contents
        if isinstance(obj.get("Key"), str)
        and str(obj["Key"]).lower().endswith(".png")
    ]

    # Fallback to model root prefix when a specific run_id has legacy flat filenames
    if not png_objs and run_id:
        try:
            resp = s3.list_objects_v2(Bucket="mc-plots", Prefix=prefix)
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Storage error: {e}")
        png_objs = [
            obj
            for obj in resp.get("Contents", [])
            if isinstance(obj.get("Key"), str)
            and str(obj["Key"]).lower().endswith(".png")
            and os.path.basename(str(obj["Key"])).startswith(f"{run_id}_")
        ]

    if not png_objs:
        return LatestPlotsApiResponse(run_id=run_id or "", count=0, plots=[])

    resolved_run_id = run_id or ""
    if not resolved_run_id:
        latest_obj = max(
            png_objs,
            key=lambda o: str(o.get("LastModified", "")),
        )
        latest_key = str(latest_obj["Key"])
        rel_key = latest_key[len(prefix) :] if latest_key.startswith(prefix) else latest_key
        if "/" in rel_key:
            resolved_run_id = rel_key.split("/", 1)[0]
            png_objs = [
                obj
                for obj in png_objs
                if str(obj["Key"]).startswith(f"{prefix}{resolved_run_id}/")
            ]
        else:
            latest_base = os.path.basename(latest_key)
            parts = latest_base.split("_0", 1)
            if len(parts) == 2:
                resolved_run_id = parts[0]
                png_objs = [
                    obj
                    for obj in png_objs
                    if os.path.basename(str(obj["Key"])).startswith(
                        f"{resolved_run_id}_"
                    )
                ]

    png_objs.sort(key=lambda o: str(o.get("Key", "")))

    plots: list[PlotItemResponse] = []
    for idx, obj in enumerate(png_objs, start=1):
        key = str(obj["Key"])
        base_name = os.path.basename(key)
        display_name = (
            base_name[len(resolved_run_id) + 1 :]
            if resolved_run_id and base_name.startswith(f"{resolved_run_id}_")
            else base_name
        )
        encoded_key = quote(key, safe="/")
        plots.append(
            PlotItemResponse(
                id=idx,
                name=display_name,
                size_bytes=int(obj.get("Size", 0) or 0),
                view_url=f"/api/artifacts/object/mc-plots/{encoded_key}",
                download_url=f"/api/artifacts/object/mc-plots/{encoded_key}?download=true",
            )
        )

    return LatestPlotsApiResponse(
        run_id=resolved_run_id,
        count=len(plots),
        plots=plots,
    )


@router.get("/excel")
def download_latest_excel(
    method: ForecastMethodParam = Query("monte_carlo_runoff"),
    run_id: Optional[str] = Query(None),
) -> StreamingResponse:
    """Stream the latest (or run-specific) Excel workbook from MinIO (`mc-parquet/<model>/<run_id>/...xlsx`)."""
    model_prefix = _METHOD_TO_PLOT_PREFIX[method]
    filename = _METHOD_TO_EXCEL_FILENAME[method]

    if run_id:
        object_key = f"{model_prefix}{run_id}/{filename}"
    else:
        s3 = get_s3_client()
        try:
            resp = s3.list_objects_v2(Bucket="mc-parquet", Prefix=model_prefix)
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Storage error: {e}")

        xlsx_objs = [
            obj
            for obj in resp.get("Contents", [])
            if isinstance(obj.get("Key"), str)
            and os.path.basename(str(obj["Key"])) == filename
        ]
        if not xlsx_objs:
            xlsx_objs = [
                obj
                for obj in resp.get("Contents", [])
                if isinstance(obj.get("Key"), str)
                and str(obj["Key"]).lower().endswith(".xlsx")
            ]
        if not xlsx_objs:
            raise HTTPException(
                status_code=404,
                detail=f"Excel workbook not found in storage for method={method}",
            )
        latest_obj = max(
            xlsx_objs,
            key=lambda o: str(o.get("LastModified", "")),
        )
        object_key = str(latest_obj["Key"])
        filename = os.path.basename(object_key)

    headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
    return StreamingResponse(
        _stream_s3_object("mc-parquet", object_key),
        media_type=_EXT_TO_CONTENT_TYPE[".xlsx"],
        headers=headers,
    )


@router.get("/docx")
def download_latest_docx(
    method: ForecastMethodParam = Query("monte_carlo_tma"),
    run_id: Optional[str] = Query(None),
) -> StreamingResponse:
    """Stream the latest (or run-specific) Word (.docx) analysis report from MinIO."""
    model_prefix = _METHOD_TO_PLOT_PREFIX[method]
    default_filename = _METHOD_TO_DOCX_FILENAME.get(method)
    if not default_filename:
        raise HTTPException(
            status_code=404,
            detail=f"Word report is not available for method={method}",
        )

    filename = default_filename
    if run_id:
        object_key = f"{model_prefix}{run_id}/{filename}"
    else:
        s3 = get_s3_client()
        try:
            resp = s3.list_objects_v2(Bucket="mc-parquet", Prefix=model_prefix)
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Storage error: {e}")

        docx_objs = [
            obj
            for obj in resp.get("Contents", [])
            if isinstance(obj.get("Key"), str)
            and str(obj["Key"]).lower().endswith(".docx")
        ]
        if not docx_objs:
            raise HTTPException(
                status_code=404,
                detail=f"Word report not found in storage for method={method}",
            )
        latest_obj = max(
            docx_objs,
            key=lambda o: str(o.get("LastModified", "")),
        )
        object_key = str(latest_obj["Key"])
        filename = os.path.basename(object_key)

    headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
    return StreamingResponse(
        _stream_s3_object("mc-parquet", object_key),
        media_type=_EXT_TO_CONTENT_TYPE[".docx"],
        headers=headers,
    )


@router.get("/tma-summary")
def get_tma_summary(
    run_id: Optional[str] = Query(None),
) -> dict[str, object]:
    """Read-only summary parsed from `mc-parquet/mc_tma/<run_id>/hasil_prediksi.parquet`."""
    model_prefix = _METHOD_TO_PLOT_PREFIX["monte_carlo_tma"]
    s3 = get_s3_client()

    if run_id:
        object_key = f"{model_prefix}{run_id}/hasil_prediksi.parquet"
        resolved_run_id = run_id
    else:
        try:
            resp = s3.list_objects_v2(Bucket="mc-parquet", Prefix=model_prefix)
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Storage error: {e}")

        pq_objs = [
            obj
            for obj in resp.get("Contents", [])
            if isinstance(obj.get("Key"), str)
            and os.path.basename(str(obj["Key"])) == "hasil_prediksi.parquet"
        ]
        if not pq_objs:
            raise HTTPException(
                status_code=404,
                detail="TMA hasil_prediksi.parquet not found in storage",
            )
        latest_obj = max(pq_objs, key=lambda o: str(o.get("LastModified", "")))
        object_key = str(latest_obj["Key"])
        rel = object_key[len(model_prefix) :]
        resolved_run_id = rel.split("/", 1)[0] if "/" in rel else ""

    try:
        obj = s3.get_object(Bucket="mc-parquet", Key=object_key)
    except s3.exceptions.NoSuchKey:
        raise HTTPException(
            status_code=404,
            detail=f"TMA summary not found in storage: {object_key}",
        )
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Storage error: {e}")

    df = pd.read_parquet(io.BytesIO(obj["Body"].read()))
    if "section" not in df.columns or "payload_json" not in df.columns:
        raise HTTPException(
            status_code=500,
            detail="Unexpected schema in hasil_prediksi.parquet",
        )

    parsed: dict[str, object] = {"run_id": resolved_run_id}
    for _, row in df.iterrows():
        section_name = str(row["section"])
        parsed[section_name] = json.loads(str(row["payload_json"]))
    return parsed


@router.get("/object/{bucket}/{object_key:path}")
def stream_minio_object(
    bucket: str,
    object_key: str,
    download: bool = Query(False),
) -> StreamingResponse:
    """Read-only proxy for MinIO objects in allowlisted buckets (`mc-plots`, `mc-parquet`)."""
    if bucket not in _ALLOWED_READ_BUCKETS:
        raise HTTPException(status_code=403, detail=f"Bucket not allowed: {bucket}")
    if ".." in object_key.split("/"):
        raise HTTPException(status_code=400, detail="Invalid object key")

    s3 = get_s3_client()
    try:
        obj = s3.get_object(Bucket=bucket, Key=object_key)
    except s3.exceptions.NoSuchKey:
        raise HTTPException(
            status_code=404, detail=f"Object not found in storage: {object_key}"
        )
    except (ClientError, EndpointConnectionError):
        raise HTTPException(
            status_code=502, detail="Failed to fetch image from MinIO"
        )

    body = obj["Body"]

    def _iter_body() -> Iterator[bytes]:
        try:
            while True:
                chunk = body.read(CHUNK_SIZE)
                if not chunk:
                    break
                yield chunk
        finally:
            body.close()

    content_type = _guess_content_type(object_key)
    filename = os.path.basename(object_key)
    disposition = "attachment" if download else "inline"
    headers = {"Content-Disposition": f'{disposition}; filename="{filename}"'}
    return StreamingResponse(
        _iter_body(),
        media_type=content_type,
        headers=headers,
    )


@router.get("/{artifact_id}/view")
def view_artifact(artifact_id: int) -> StreamingResponse:
    """Serve the artifact inline. Works for <img src=...> with PNGs."""
    row = _fetch_artifact_row(artifact_id)
    bucket = row["bucket"]
    object_key = row["object_key"]
    if not bucket or not object_key:
        raise HTTPException(
            status_code=404, detail="Artifact has no bucket/object_key"
        )

    content_type = _guess_content_type(object_key)
    filename = os.path.basename(object_key)
    headers = {"Content-Disposition": f'inline; filename="{filename}"'}

    return StreamingResponse(
        _stream_s3_object(bucket, object_key),
        media_type=content_type,
        headers=headers,
    )


@router.get("/{artifact_id}/download")
def download_artifact(artifact_id: int) -> StreamingResponse:
    """Serve the artifact as a download attachment."""
    row = _fetch_artifact_row(artifact_id)
    bucket = row["bucket"]
    object_key = row["object_key"]
    if not bucket or not object_key:
        raise HTTPException(
            status_code=404, detail="Artifact has no bucket/object_key"
        )

    content_type = _guess_content_type(object_key)
    filename = os.path.basename(object_key)
    headers = {"Content-Disposition": f'attachment; filename="{filename}"'}

    return StreamingResponse(
        _stream_s3_object(bucket, object_key),
        media_type=content_type,
        headers=headers,
    )


@router.get("/{artifact_id}/excel")
def download_artifact_as_excel(artifact_id: int) -> StreamingResponse:
    """Convert a .parquet artifact to .xlsx and stream it as a download."""
    row = _fetch_artifact_row(artifact_id)
    bucket = row["bucket"]
    object_key = row["object_key"]
    if not bucket or not object_key:
        raise HTTPException(
            status_code=404, detail="Artifact has no bucket/object_key"
        )

    if not object_key.lower().endswith(".parquet"):
        raise HTTPException(
            status_code=400,
            detail=f"Only .parquet artifacts can be converted to Excel (got: {object_key})",
        )

    s3 = get_s3_client()
    try:
        obj = s3.get_object(Bucket=bucket, Key=object_key)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Storage error: {e}")

    parquet_buf = io.BytesIO(obj["Body"].read())
    df = pd.read_parquet(parquet_buf)

    xlsx_buf = io.BytesIO()
    with pd.ExcelWriter(xlsx_buf, engine="xlsxwriter") as writer:
        df.to_excel(writer, sheet_name="Data", index=False)

        meta = pd.DataFrame(
            [
                {"key": "source_artifact_id", "value": str(row["id"])},
                {"key": "source_object_key", "value": object_key},
                {"key": "source_run_id", "value": str(row["run_id"])},
                {"key": "row_count", "value": str(len(df))},
                {"key": "column_count", "value": str(len(df.columns))},
            ]
        )
        meta.to_excel(writer, sheet_name="Metadata", index=False)

    xlsx_buf.seek(0)

    base = os.path.splitext(os.path.basename(object_key))[0]
    filename = f"{base}.xlsx"
    headers = {"Content-Disposition": f'attachment; filename="{filename}"'}

    return StreamingResponse(
        xlsx_buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers=headers,
    )
