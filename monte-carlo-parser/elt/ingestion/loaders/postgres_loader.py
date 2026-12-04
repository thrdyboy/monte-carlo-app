"""PostgreSQL loader for raw and intermediate ELT warehouse tables."""
from typing import Literal, Mapping, Optional, Sequence, Union

import numpy as np
import pandas as pd
from pandas.api.types import (
    is_bool_dtype,
    is_datetime64_any_dtype,
    is_datetime64tz_dtype,
    is_float_dtype,
    is_integer_dtype,
)
from psycopg2.extras import execute_values
from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Float,
    MetaData,
    Table,
    Text,
    create_engine,
    inspect,
    text,
)
from sqlalchemy.engine import Engine

from elt.config.settings import ConfigProtocol, load_config
from elt.ingestion.loaders.minio_loader import UploadedArtifact

IfExistsMode = Literal["fail", "replace", "append"]
SqlColumnType = Union[Boolean, BigInteger, Float, DateTime, Text]


def _quote_ident(ident: str) -> str:
    """Safely double-quote a PostgreSQL identifier."""
    return '"' + ident.replace('"', '""') + '"'


def _sqlalchemy_type_for_series(series: pd.Series) -> SqlColumnType:
    """Map a pandas Series dtype to a SQLAlchemy column type."""
    if is_bool_dtype(series.dtype):
        return Boolean()
    if is_integer_dtype(series.dtype):
        return BigInteger()
    if is_float_dtype(series.dtype):
        return Float()
    if is_datetime64tz_dtype(series.dtype):
        return DateTime(timezone=True)
    if is_datetime64_any_dtype(series.dtype):
        return DateTime(timezone=False)
    return Text()


def _normalize_cell(val: object) -> object:
    """Convert pandas/NumPy scalars and NA values to DBAPI-safe Python values."""
    if val is None:
        return None
    if isinstance(val, pd.Timestamp):
        if pd.isna(val):
            return None
        return val.to_pydatetime()
    if isinstance(val, (np.bool_, bool)):
        return bool(val)
    if isinstance(val, np.integer):
        return int(val)
    if isinstance(val, np.floating):
        return None if np.isnan(val) else float(val)
    if isinstance(val, float) and np.isnan(val):
        return None
    try:
        if pd.isna(val):
            return None
    except (TypeError, ValueError):
        pass
    return val


def _column_to_dbapi_values(series: pd.Series) -> list[object]:
    """Convert a pandas Series into DBAPI-safe Python values."""
    if is_datetime64_any_dtype(series.dtype):
        return [None if pd.isna(v) else v.to_pydatetime() for v in series]
    if is_bool_dtype(series.dtype):
        return [None if pd.isna(v) else bool(v) for v in series]
    if is_integer_dtype(series.dtype):
        return [None if pd.isna(v) else int(v) for v in series]
    if is_float_dtype(series.dtype):
        return [None if pd.isna(v) else float(v) for v in series]
    return [_normalize_cell(v) for v in series]


def _write_dataframe(
    engine: Engine,
    df: pd.DataFrame,
    target_schema: str,
    target_table: str,
    if_exists: IfExistsMode,
    chunksize: int = 5000,
) -> None:
    """Write a DataFrame via SQLAlchemy DDL + psycopg2 execute_values (compatible with Pandas 3.x & SQLAlchemy 1.4/2.x)."""
    quoted_schema = _quote_ident(target_schema)
    quoted_table = _quote_ident(target_table)

    with engine.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {quoted_schema}"))

        table_exists = inspect(conn).has_table(target_table, schema=target_schema)
        if table_exists and if_exists == "fail":
            raise ValueError(f"Table {target_schema}.{target_table} already exists.")
        if table_exists and if_exists == "replace":
            conn.execute(text(f"DROP TABLE IF EXISTS {quoted_schema}.{quoted_table}"))
            table_exists = False

        if not table_exists:
            metadata = MetaData()
            columns = [
                Column(str(col), _sqlalchemy_type_for_series(df[col]))
                for col in df.columns
            ]
            table = Table(target_table, metadata, *columns, schema=target_schema)
            metadata.create_all(conn, tables=[table])

    if df.empty:
        return

    quoted_cols = ", ".join(_quote_ident(str(col)) for col in df.columns)
    insert_sql = (
        f"INSERT INTO {quoted_schema}.{quoted_table} ({quoted_cols}) VALUES %s"
    )
    rows = zip(*(_column_to_dbapi_values(df[col]) for col in df.columns))

    raw_conn = engine.raw_connection()
    try:
        with raw_conn.cursor() as cur:
            execute_values(cur, insert_sql, rows, page_size=max(1, chunksize))
        raw_conn.commit()
    except Exception:
        raw_conn.rollback()
        raise
    finally:
        raw_conn.close()


def get_warehouse_engine(
    config: Optional[ConfigProtocol] = None, echo: bool = False
) -> Engine:
    """Create a SQLAlchemy engine for the warehouse Postgres."""
    resolved_config: ConfigProtocol = config if config is not None else load_config()

    db = resolved_config.database
    url = (
        f"postgresql+psycopg2://{db.user}:{db.password}"
        f"@{db.host}:{db.port}/{db.name}"
    )
    return create_engine(url, echo=echo)


def _resolve_schema_and_table(
    table_name: str,
    config: Optional[ConfigProtocol] = None,
    schema: Optional[str] = None,
) -> tuple[str, str]:
    """Split `<schema>.<table>` if present, or fall back to explicit/config schema."""
    if "." in table_name and schema is None:
        parsed_schema, parsed_table = table_name.split(".", 1)
        return parsed_schema, parsed_table
    target_schema = schema or (
        config.database.db_schema if config is not None else "public"
    )
    return target_schema, table_name


def load_dataframe_to_postgres(
    df: pd.DataFrame,
    table_name: str,
    config: Optional[ConfigProtocol] = None,
    if_exists: IfExistsMode = "replace",
    index: bool = False,
    schema: Optional[str] = None,
) -> None:
    """Load a DataFrame into a warehouse table (supports `schema.table` notation)."""
    resolved_config: ConfigProtocol = config if config is not None else load_config()

    target_schema, target_table = _resolve_schema_and_table(
        table_name, config=resolved_config, schema=schema
    )
    engine = get_warehouse_engine(resolved_config)

    df_to_save = df.copy()
    if index and df_to_save.index.name:
        df_to_save = df_to_save.reset_index()

    try:
        _write_dataframe(
            engine=engine,
            df=df_to_save,
            target_schema=target_schema,
            target_table=target_table,
            if_exists=if_exists,
            chunksize=5000,
        )
        print(
            f"[postgres] Loaded {len(df_to_save)} rows -> "
            f"{target_schema}.{target_table} ({if_exists})"
        )
    finally:
        engine.dispose()


def read_table_from_postgres(
    table_name: str,
    config: Optional[ConfigProtocol] = None,
    schema: Optional[str] = None,
    run_id: Optional[str] = None,
) -> pd.DataFrame:
    """Read a table from the warehouse Postgres (supports `schema.table` notation)."""
    resolved_config: ConfigProtocol = config if config is not None else load_config()

    target_schema, target_table = _resolve_schema_and_table(
        table_name, config=resolved_config, schema=schema
    )
    quoted_schema = _quote_ident(target_schema)
    quoted_table = _quote_ident(target_table)
    engine = get_warehouse_engine(resolved_config)
    try:
        with engine.connect() as conn:
            if run_id is not None:
                query = text(
                    f"SELECT * FROM {quoted_schema}.{quoted_table} "
                    "WHERE run_id = :run_id"
                )
                result = conn.execute(query, {"run_id": str(run_id)})
            else:
                query = text(f"SELECT * FROM {quoted_schema}.{quoted_table}")
                result = conn.execute(query)
            rows = result.fetchall()
            columns = list(result.keys())
        return pd.DataFrame(rows, columns=columns)
    finally:
        engine.dispose()


def ensure_artifacts_table(config: Optional[ConfigProtocol] = None) -> None:
    """Create the artifacts tracking table if it doesn't exist."""
    resolved_config: ConfigProtocol = config if config is not None else load_config()

    engine = get_warehouse_engine(resolved_config)
    ddl = f"""
    CREATE TABLE IF NOT EXISTS {resolved_config.database.db_schema}.artifacts (
        id SERIAL PRIMARY KEY,
        run_id VARCHAR(128) NOT NULL,
        artifact_type VARCHAR(20) NOT NULL,
        bucket VARCHAR(64),
        object_key TEXT,
        s3_uri TEXT,
        local_path TEXT,
        file_size_bytes BIGINT,
        created_at TIMESTAMP DEFAULT NOW()
    );
    """
    with engine.begin() as conn:
        conn.execute(text(ddl))
    engine.dispose()
    print("[postgres] artifacts table ready")


def register_artifacts(
    artifacts: Sequence[UploadedArtifact],
    run_id: str,
    config: Optional[ConfigProtocol] = None,
) -> None:
    """Insert artifact metadata rows into the artifacts table."""
    resolved_config: ConfigProtocol = config if config is not None else load_config()

    if not artifacts:
        print("[postgres] No artifacts to register")
        return

    engine = get_warehouse_engine(resolved_config)
    df = pd.DataFrame(
        [
            {
                "run_id": run_id,
                "artifact_type": a.get("artifact_type", "unknown"),
                "bucket": a.get("bucket"),
                "object_key": a.get("key"),
                "s3_uri": a.get("s3_uri"),
                "local_path": a.get("local_path"),
                "file_size_bytes": a.get("size_bytes"),
            }
            for a in artifacts
        ]
    )
    try:
        _write_dataframe(
            engine=engine,
            df=df,
            target_schema=resolved_config.database.db_schema,
            target_table="artifacts",
            if_exists="append",
        )
        print(f"[postgres] Registered {len(df)} artifacts")
    finally:
        engine.dispose()


def ensure_run_metrics_table(config: Optional[ConfigProtocol] = None) -> None:
    """Create the run_metrics tracking table if it doesn't exist."""
    resolved_config: ConfigProtocol = config if config is not None else load_config()

    engine = get_warehouse_engine(resolved_config)
    ddl = f"""
    CREATE TABLE IF NOT EXISTS {resolved_config.database.db_schema}.run_metrics (
        id SERIAL PRIMARY KEY,
        run_id VARCHAR(128) NOT NULL,
        dag_run_id VARCHAR(128),
        forecast_years INT,
        num_simulations INT,
        random_seed INT,
        curve_number DOUBLE PRECISION,
        river_basin_area DOUBLE PRECISION,
        runoff_scope VARCHAR(32),
        forecast_method VARCHAR(32),
        mae DOUBLE PRECISION,
        rmse DOUBLE PRECISION,
        mape DOUBLE PRECISION,
        created_at TIMESTAMP DEFAULT NOW()
    );
    """
    with engine.begin() as conn:
        conn.execute(text(ddl))
        conn.execute(
            text(
                f"ALTER TABLE {resolved_config.database.db_schema}.run_metrics "
                f"ADD COLUMN IF NOT EXISTS forecast_method VARCHAR(32)"
            )
        )
    engine.dispose()
    print("[postgres] run_metrics table ready")


def save_run_metrics(
    run_id: str,
    metrics: Mapping[str, float],
    config: Optional[ConfigProtocol] = None,
    dag_run_id: Optional[str] = None,
    runoff_scope: Optional[str] = None,
    forecast_method: Optional[str] = None,
) -> None:
    """Persist one row of metrics + config metadata."""
    resolved_config: ConfigProtocol = config if config is not None else load_config()

    engine = get_warehouse_engine(resolved_config)
    mae_val = float(metrics.get("MAE", 0.0))
    rmse_val = float(metrics.get("RMSE", 0.0))
    mape_val = float(metrics.get("MAPE", 0.0))
    df = pd.DataFrame(
        [
            {
                "run_id": run_id,
                "dag_run_id": dag_run_id,
                "forecast_years": int(resolved_config.monte_carlo.forecast_years),
                "num_simulations": int(resolved_config.monte_carlo.num_simulations),
                "random_seed": int(resolved_config.monte_carlo.random_seed),
                "curve_number": float(resolved_config.runoff.curve_number),
                "river_basin_area": float(resolved_config.runoff.river_basin_area),
                "runoff_scope": runoff_scope,
                "forecast_method": forecast_method,
                "mae": mae_val,
                "rmse": rmse_val,
                "mape": mape_val,
            }
        ]
    )
    try:
        _write_dataframe(
            engine=engine,
            df=df,
            target_schema=resolved_config.database.db_schema,
            target_table="run_metrics",
            if_exists="append",
        )
        print(
            f"[postgres] Saved metrics for {run_id}: "
            f"MAE={mae_val:.2f}, RMSE={rmse_val:.2f}, MAPE={mape_val:.2f}%"
        )
    finally:
        engine.dispose()
