// src/types/api.ts
//
// Type definitions matching the FastAPI backend responses in monte-carlo-parser.

// ─────────────────────────────────────────────────────────────────────
// Shared / common
// ─────────────────────────────────────────────────────────────────────

export type RunoffScope =
    | "forecast"
    | "forecast_mean"
    | "combined"
    | "combined_mean";

export type RunSource = "file" | "manual" | "both";

export type ForecastMethod =
    | "monte_carlo_runoff"
    | "markov_runoff"
    | "monte_carlo_tma";

export type RunoffForecastMethod = "monte_carlo_runoff" | "markov_runoff";

// ─────────────────────────────────────────────────────────────────────
// POST /api/runs/from-manual/runoff & /api/runs/from-manual/tma
// ─────────────────────────────────────────────────────────────────────

/** Year -> month -> rainfall (mm). Example: { "2020": { Jan: 250, ... } } */
export type ManualRainfallData = Record<string, Record<string, number>>;

export interface ManualTMARecord {
    Tahun: number;
    Bulan_Nama: string;
    Hari: number;
    Waktu: string;
    "TMA (m)": number;
}

export interface ManualRunoffBody {
    data: ManualRainfallData;
    forecast_years?: number;
    num_simulations?: number;
    random_seed?: number;
    curve_number?: number;
    river_basin_area?: number;
    runoff_scope?: RunoffScope;
    forecast_method: RunoffForecastMethod;
}

export interface ManualTMABody {
    data: ManualTMARecord[];
    forecast_years?: number;
    num_simulations?: number;
    random_seed?: number;
    runoff_scope?: RunoffScope;
    forecast_method: "monte_carlo_tma";
}

export interface ExcelRunFormOptions {
    forecast_years?: number;
    num_simulations?: number;
    random_seed?: number;
    curve_number?: number;
    river_basin_area?: number;
    runoff_scope?: RunoffScope;
    forecast_method?: ForecastMethod;
}

// ─────────────────────────────────────────────────────────────────────
// Run response (shared by POST endpoints)
// ─────────────────────────────────────────────────────────────────────

export interface RunTriggeredResponse {
    status: "triggered";
    dag_run_id: string;
    source: RunSource;
    input_path?: string;
    selected_models?: string[];
    conf: Record<string, unknown>;
}

// ─────────────────────────────────────────────────────────────────────
// GET /v1/forecast/tma & GET /v1/forecast/runoff
// ─────────────────────────────────────────────────────────────────────

export interface ForecastTmaRow {
    Mean: number | null;
    P05: number | null;
    P95: number | null;
    Max_Sim: number | null;
    run_id: string;
    ingested_at: string | null;
    mae: number | null;
    rmse: number | null;
    mape: number | null;
    forecast_years: number | null;
    num_simulations: number | null;
    random_seed: number | null;
    curve_number: number | null;
    river_basin_area: number | null;
}

export interface ForecastRunoffRow {
    run_id: string;
    ingested_at: string | null;
    model_type: "mc" | "markov";
    details?: string | Record<string, unknown> | null;
    mae: number | null;
    rmse: number | null;
    mape: number | null;
    forecast_years: number | null;
    num_simulations: number | null;
    random_seed: number | null;
    curve_number: number | null;
    river_basin_area: number | null;
    [key: string]: unknown;
}

export interface RunMetrics {
    run_id: string;
    forecast_years: number | null;
    num_simulations: number | null;
    random_seed: number | null;
    curve_number: number | null;
    river_basin_area: number | null;
    forecast_method: ForecastMethod;
    mae: number | null;
    rmse: number | null;
    mape: number | null;
    created_at: string | null;
}

// ─────────────────────────────────────────────────────────────────────
// GET /api/artifacts/plots
// ─────────────────────────────────────────────────────────────────────

export interface PlotItem {
    id: number;
    name: string;
    size_bytes: number;
    view_url: string;
    download_url: string;
}

export interface LatestPlotsResponse {
    run_id: string;
    count: number;
    plots: PlotItem[];
}

// ─────────────────────────────────────────────────────────────────────
// Tables preview (built from /v1/forecast/* responses)
// ─────────────────────────────────────────────────────────────────────

export type TableRow = Record<string, string | number | boolean | null>;

export interface TablePreview {
    id: number;
    name: string;
    size_bytes: number;
    total_rows: number;
    total_columns: number;
    returned_rows: number;
    columns: string[];
    rows: TableRow[];
    download_url: string;
    error?: string;
}

export interface LatestTablesResponse {
    run_id: string;
    count: number;
    tables: TablePreview[];
}

export interface ForecastBundle {
    metrics: RunMetrics | null;
    tables: LatestTablesResponse | null;
    run_id: string | null;
}

// ─────────────────────────────────────────────────────────────────────
// GET /api/artifacts/tma-summary (from hasil_prediksi.parquet)
// ─────────────────────────────────────────────────────────────────────

export interface TmaPeakYearRow {
    tahun: number;
    bulan_modus: number;
    p_bulan_modus: number;
    tanggal_modus: string;
    jam_modus: string;
    median_maks: number;
    p05_maks: number;
    p95_maks: number;
    p_ge_target: number;
}

export interface TmaSummaryResponse {
    run_id: string;
    model?: {
        K: number;
        L_blok: number;
        L_acf: number;
        n_sim: number;
        n_draw: number;
        seed: number;
        rmse_resid: number;
        forecast_years?: number;
    };
    puncak?: {
        bulan_modus: number;
        bulan_modus_nama: string;
        p_bulan_modus: number;
        tanggal_modus_hari: number;
        tanggal_modus_bulan: string;
        jam_modus: string;
        nilai_maks: {
            rata: number;
            median: number;
            p05: number;
            p95: number;
            maks: number;
        };
        prob_ambang: Record<string, number>;
        per_tahun: TmaPeakYearRow[];
    };
    puncak_representatif?: {
        tanggal: string;
        jam: string;
        nilai: number;
    };
    gumbel?: {
        n: number;
        p_5tahun: number;
        ci95_5tahun: [number, number];
    };
    galat_mc?: {
        B: number;
        k: number;
        p: number;
        se: number;
        wilson: [number, number];
    };
    backtest?: {
        periode_uji: string;
        cakupan_interval_90: number;
    };
}

// ─────────────────────────────────────────────────────────────────────
// Error shape (produced by the axios response interceptor)
// ─────────────────────────────────────────────────────────────────────

export interface ApiError {
    status: number;
    message: string;
    raw?: unknown;
}
