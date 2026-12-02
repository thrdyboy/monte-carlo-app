import os
from typing import Optional, Protocol, Sequence, Union

from pydantic import BaseModel, ConfigDict, Field
import yaml


class DataConfigProtocol(Protocol):
    @property
    def raw_dir(self) -> str: ...

    @property
    def processed_path(self) -> str: ...

    @property
    def default_sheet_name(self) -> Union[str, int]: ...


class MonteCarloConfigProtocol(Protocol):
    @property
    def num_simulations(self) -> int: ...

    @property
    def forecast_years(self) -> int: ...

    @property
    def random_seed(self) -> int: ...


class ColumnConfigProtocol(Protocol):
    @property
    def index(self) -> str: ...

    @property
    def months(self) -> Sequence[str]: ...


class RunoffConfigProtocol(Protocol):
    @property
    def curve_number(self) -> float: ...

    @property
    def river_basin_area(self) -> float: ...


class DatabaseConfigProtocol(Protocol):
    @property
    def host(self) -> str: ...

    @property
    def port(self) -> int: ...

    @property
    def name(self) -> str: ...

    @property
    def user(self) -> str: ...

    @property
    def password(self) -> str: ...

    @property
    def db_schema(self) -> str: ...


class MinioConfigProtocol(Protocol):
    @property
    def endpoint(self) -> str: ...

    @property
    def access_key(self) -> str: ...

    @property
    def secret_key(self) -> str: ...

    @property
    def bucket_parquet(self) -> str: ...

    @property
    def bucket_plots(self) -> str: ...

    @property
    def secure(self) -> bool: ...


class ConfigProtocol(Protocol):
    @property
    def data(self) -> DataConfigProtocol: ...

    @property
    def monte_carlo(self) -> MonteCarloConfigProtocol: ...

    @property
    def columns(self) -> ColumnConfigProtocol: ...

    @property
    def runoff(self) -> RunoffConfigProtocol: ...

    @property
    def database(self) -> DatabaseConfigProtocol: ...

    @property
    def minio(self) -> MinioConfigProtocol: ...


class DataConfig(BaseModel):
    raw_dir: str = "data/raw/"
    processed_path: str = "data/processed/simulations_result.csv"
    default_sheet_name: Union[str, int] = 0


class MonteCarloConfig(BaseModel):
    num_simulations: int = 1000
    forecast_years: int = 5
    random_seed: int = 42


class ColumnConfig(BaseModel):
    index: str = "Tahun"
    months: list[str] = [
        "Jan",
        "Feb",
        "Mar",
        "Apr",
        "Mei",
        "Jun",
        "Jul",
        "Agu",
        "Sep",
        "Okt",
        "Nov",
        "Des",
    ]


class RunoffConfig(BaseModel):
    curve_number: float = 75.0
    river_basin_area: float = 58.87


class DatabaseConfig(BaseModel):
    host: str = "warehouse-postgres"
    port: int = 5432
    name: str = "warehouse"
    user: str = "postgres"
    password: str = ""
    db_schema: str = Field(default="public", alias="schema")

    model_config = ConfigDict(populate_by_name=True)


class MinioConfig(BaseModel):
    endpoint: str = "minio:9000"
    access_key: str = ""
    secret_key: str = ""
    bucket_parquet: str = "mc-parquet"
    bucket_plots: str = "mc-plots"
    secure: bool = False


class AppSettings(BaseModel):
    data: DataConfig
    monte_carlo: MonteCarloConfig
    columns: ColumnConfig
    runoff: RunoffConfig
    database: DatabaseConfig
    minio: MinioConfig


_DEFAULT_YAML_PATH = os.path.join(os.path.dirname(__file__), "montecarlo.yaml")


def load_config(path: Optional[str] = None) -> AppSettings:
    resolved_path = path or _DEFAULT_YAML_PATH
    if not os.path.exists(resolved_path):
        resolved_path = _DEFAULT_YAML_PATH

    with open(resolved_path, "r", encoding="utf-8") as f:
        raw_yaml = yaml.safe_load(f)

    config_data: dict[str, dict[str, object]] = (
        dict(raw_yaml) if isinstance(raw_yaml, dict) else {}
    )
    db_section: dict[str, object] = dict(config_data.get("database", {}))
    minio_section: dict[str, object] = dict(config_data.get("minio", {}))

    if os.getenv("WAREHOUSE_DB_HOST"):
        db_section["host"] = os.environ["WAREHOUSE_DB_HOST"]
    if os.getenv("WAREHOUSE_DB_PORT"):
        db_section["port"] = int(os.environ["WAREHOUSE_DB_PORT"])
    if os.getenv("WAREHOUSE_DB_USER"):
        db_section["user"] = os.environ["WAREHOUSE_DB_USER"]
    if os.getenv("WAREHOUSE_DB_PASSWORD"):
        db_section["password"] = os.environ["WAREHOUSE_DB_PASSWORD"]
    if os.getenv("WAREHOUSE_DB_NAME"):
        db_section["name"] = os.environ["WAREHOUSE_DB_NAME"]

    if os.getenv("MINIO_ENDPOINT"):
        minio_section["endpoint"] = os.environ["MINIO_ENDPOINT"]
    if os.getenv("MINIO_ROOT_USER"):
        minio_section["access_key"] = os.environ["MINIO_ROOT_USER"]
    if os.getenv("MINIO_ROOT_PASSWORD"):
        minio_section["secret_key"] = os.environ["MINIO_ROOT_PASSWORD"]

    return AppSettings(
        data=DataConfig.model_validate(config_data.get("data", {})),
        monte_carlo=MonteCarloConfig.model_validate(config_data.get("monte_carlo", {})),
        columns=ColumnConfig.model_validate(config_data.get("columns", {})),
        runoff=RunoffConfig.model_validate(config_data.get("runoff", {})),
        database=DatabaseConfig.model_validate(db_section),
        minio=MinioConfig.model_validate(minio_section),
    )
