# Data Contracts

All warehouse tables include `run_id` (`uuid` / `varchar`) and `ingested_at` (`timestamptz`).

## `raw` Schema

### `raw.tma_input`
1:1 raw water level (TMA — Tinggi Muka Air) input records from Excel (`TMA_*.xlsx`).

| Column | Type | Description |
|--------|------|-------------|
| `Tanggal` / `date` | `date` / `timestamp` | Observation date or timestamp |
| `TMA` / month columns | `double precision` | Observed water level (m) |
| `run_id` | `uuid` | Pipeline execution identifier |
| `ingested_at` | `timestamptz` | Ingestion timestamp (UTC) |

### `raw.rainfall_input`
1:1 raw rainfall input records (historical Year × Month or daily rainfall).

| Column | Type | Description |
|--------|------|-------------|
| `Tahun` | `integer` | Historical year |
| `Jan`..`Des` | `double precision` | Monthly rainfall (mm) |
| `run_id` | `uuid` | Pipeline execution identifier |
| `ingested_at` | `timestamptz` | Ingestion timestamp (UTC) |

## `intermediate` Schema

### `intermediate.mc_tma_summary`
Bootstrap Monte Carlo summary statistics for TMA water-level simulation (`transforms/python/mc_tma.py`).

| Column | Type | Description |
|--------|------|-------------|
| `Tanggal` | `timestamp` / `date` | Forecast timestamp / date |
| `Mean` | `double precision` | Mean simulated TMA across Monte Carlo draws |
| `P05` | `double precision` | 5th percentile simulated TMA |
| `P95` | `double precision` | 95th percentile simulated TMA |
| `Max_Sim` | `double precision` | Maximum simulated TMA across draws |
| `run_id` | `uuid` | Pipeline execution identifier |
| `ingested_at` | `timestamptz` | Transform completion timestamp (UTC) |

### `intermediate.markov_runoff_details`
5-state Markov Chain rainfall and event-based SCS-CN runoff output (`transforms/python/markov_runoff.py`).

### `intermediate.mc_runoff_details`
Block-bootstrap Monte Carlo rainfall and probabilistic SCS-CN runoff output (`transforms/python/mc_runoff.py`).

## `marts` Schema

- `marts.forecast_tma_daily` (`mart_forecast_tma`)
- `marts.forecast_runoff` (`mart_forecast_runoff`)
- `marts.peak_annual` (`mart_peak_annual`)
