// src/services/api.ts
import axiosInstance from "./axios_service";
import type {
    ApiError,
    ExcelRunFormOptions,
    ForecastBundle,
    ForecastMethod,
    ForecastRunoffRow,
    ForecastTmaRow,
    LatestPlotsResponse,
    LatestTablesResponse,
    ManualRunoffBody,
    ManualTMABody,
    RunMetrics,
    RunTriggeredResponse,
    TableRow,
    TmaSummaryResponse,
} from "../types/api";

// ─────────────────────────────────────────────────────────────────────
// 1. Trigger Pipeline Runs (POST /api/runs/*)
// ─────────────────────────────────────────────────────────────────────

export async function triggerRunFromManualRunoff(
    body: ManualRunoffBody,
): Promise<RunTriggeredResponse> {
    const { data } = await axiosInstance.post<RunTriggeredResponse>(
        "/api/runs/from-manual/runoff",
        body,
    );
    return data;
}

export async function triggerRunFromManualTma(
    body: ManualTMABody,
): Promise<RunTriggeredResponse> {
    const { data } = await axiosInstance.post<RunTriggeredResponse>(
        "/api/runs/from-manual/tma",
        body,
    );
    return data;
}

export async function triggerRunFromExcel(
    file: File,
    options: ExcelRunFormOptions = {},
): Promise<RunTriggeredResponse> {
    const form = new FormData();
    form.append("file", file);

    if (options.forecast_years != null)
        form.append("forecast_years", String(options.forecast_years));
    if (options.num_simulations != null)
        form.append("num_simulations", String(options.num_simulations));
    if (options.random_seed != null)
        form.append("random_seed", String(options.random_seed));
    if (options.curve_number != null)
        form.append("curve_number", String(options.curve_number));
    if (options.river_basin_area != null)
        form.append("river_basin_area", String(options.river_basin_area));
    if (options.runoff_scope != null)
        form.append("runoff_scope", options.runoff_scope);
    if (options.forecast_method != null)
        form.append("forecast_method", options.forecast_method);

    const { data } = await axiosInstance.post<RunTriggeredResponse>(
        "/api/runs/from-excel",
        form,
    );
    return data;
}

// ─────────────────────────────────────────────────────────────────────
// 2. Read Forecast Data & Metrics (GET /v1/forecast/*)
// ─────────────────────────────────────────────────────────────────────

function parseDetailsObject(
    raw: string | Record<string, unknown> | null | undefined,
): Record<string, unknown> | null {
    if (!raw) return null;
    if (typeof raw === "object") return raw;
    try {
        return JSON.parse(raw) as Record<string, unknown>;
    } catch {
        // Fallback for Python single-quoted dict stringified by formatters
        try {
            const normalized = raw
                .replace(/'/g, '"')
                .replace(/\bNone\b/g, "null")
                .replace(/\bTrue\b/g, "true")
                .replace(/\bFalse\b/g, "false");
            return JSON.parse(normalized) as Record<string, unknown>;
        } catch {
            return null;
        }
    }
}

function toTableRow(obj: Record<string, unknown>): TableRow {
    const out: TableRow = {};
    for (const [k, v] of Object.entries(obj)) {
        if (
            v === null ||
            typeof v === "string" ||
            typeof v === "number" ||
            typeof v === "boolean"
        ) {
            out[k] = v;
        } else if (v !== undefined) {
            out[k] = JSON.stringify(v);
        }
    }
    return out;
}

export async function getForecastBundle(
    method: ForecastMethod,
    limit = 200,
): Promise<ForecastBundle> {
    if (method === "monte_carlo_tma") {
        const { data } = await axiosInstance.get<ForecastTmaRow[]>(
            "/v1/forecast/tma",
            { params: { limit } },
        );
        if (!data || data.length === 0) {
            return { metrics: null, tables: null, run_id: null };
        }
        const first = data[0];
        const latestRunId = first.run_id;
        const latestRows = data.filter((r) => r.run_id === latestRunId);

        const metrics: RunMetrics = {
            run_id: latestRunId,
            forecast_method: "monte_carlo_tma",
            forecast_years: first.forecast_years,
            num_simulations: first.num_simulations,
            random_seed: first.random_seed,
            curve_number: first.curve_number,
            river_basin_area: first.river_basin_area,
            mae: first.mae,
            rmse: first.rmse,
            mape: first.mape,
            created_at: first.ingested_at,
        };

        const tableRows: TableRow[] = latestRows.map((r) => ({
            Mean: r.Mean,
            P05: r.P05,
            P95: r.P95,
            Max_Sim: r.Max_Sim,
            ingested_at: r.ingested_at,
        }));
        const columns = ["Mean", "P05", "P95", "Max_Sim", "ingested_at"];

        const tables: LatestTablesResponse = {
            run_id: latestRunId,
            count: 1,
            tables: [
                {
                    id: 1,
                    name: "forecast_tma_daily",
                    size_bytes: 0,
                    total_rows: tableRows.length,
                    total_columns: columns.length,
                    returned_rows: tableRows.length,
                    columns,
                    rows: tableRows,
                    download_url: `/api/artifacts/excel?method=${method}`,
                },
            ],
        };

        return { metrics, tables, run_id: latestRunId };
    }

    const modelParam = method === "markov_runoff" ? "markov" : "mc";
    const { data } = await axiosInstance.get<ForecastRunoffRow[]>(
        "/v1/forecast/runoff",
        { params: { model: modelParam, limit } },
    );
    if (!data || data.length === 0) {
        return { metrics: null, tables: null, run_id: null };
    }

    const first = data[0];
    const latestRunId = first.run_id;
    const latestRows = data.filter((r) => r.run_id === latestRunId);

    const metrics: RunMetrics = {
        run_id: latestRunId,
        forecast_method: method,
        forecast_years: first.forecast_years,
        num_simulations: first.num_simulations,
        random_seed: first.random_seed,
        curve_number: first.curve_number,
        river_basin_area: first.river_basin_area,
        mae: first.mae,
        rmse: first.rmse,
        mape: first.mape,
        created_at: first.ingested_at,
    };

    const hiddenKeys = new Set(["run_id", "ingested_at"]);
    const tableRows: TableRow[] = latestRows.map((row) => {
        const parsed = parseDetailsObject(row.details);
        const source = parsed ?? row;
        const filtered: Record<string, unknown> = {};
        for (const [k, v] of Object.entries(source)) {
            if (!hiddenKeys.has(k)) {
                filtered[k] = v;
            }
        }
        return toTableRow(filtered);
    });

    const columns =
        tableRows.length > 0 ? Object.keys(tableRows[0]) : [];

    const tables: LatestTablesResponse = {
        run_id: latestRunId,
        count: 1,
        tables: [
            {
                id: 1,
                name:
                    method === "markov_runoff"
                        ? "markov_runoff_details"
                        : "mc_runoff_details",
                size_bytes: 0,
                total_rows: tableRows.length,
                total_columns: columns.length,
                returned_rows: tableRows.length,
                columns,
                rows: tableRows,
                download_url: `/api/artifacts/excel?method=${method}`,
            },
        ],
    };

    return { metrics, tables, run_id: latestRunId };
}

// ─────────────────────────────────────────────────────────────────────
// 3. GET /api/artifacts/plots
// ─────────────────────────────────────────────────────────────────────

export async function getLatestPlots(
    method: ForecastMethod,
    runId?: string | null,
): Promise<LatestPlotsResponse> {
    const { data } = await axiosInstance.get<LatestPlotsResponse>(
        "/api/artifacts/plots",
        {
            params: {
                method,
                ...(runId ? { run_id: runId } : {}),
            },
        },
    );
    return data;
}

// ─────────────────────────────────────────────────────────────────────
// 4. GET /api/artifacts/excel (browser file download)
// ─────────────────────────────────────────────────────────────────────

export async function downloadLatestExcel(
    method: ForecastMethod,
    runId?: string | null,
): Promise<void> {
    const res = await axiosInstance.get("/api/artifacts/excel", {
        responseType: "blob",
        params: {
            method,
            ...(runId ? { run_id: runId } : {}),
        },
    });

    const cd = res.headers["content-disposition"] as string | undefined;
    const match = cd?.match(/filename="?([^"]+)"?/);
    const filename = match?.[1] ?? `${method}_results.xlsx`;

    const url = URL.createObjectURL(res.data);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
}

export async function downloadLatestDocx(
    method: ForecastMethod,
    runId?: string | null,
): Promise<void> {
    const res = await axiosInstance.get("/api/artifacts/docx", {
        responseType: "blob",
        params: {
            method,
            ...(runId ? { run_id: runId } : {}),
        },
    });

    const cd = res.headers["content-disposition"] as string | undefined;
    const match = cd?.match(/filename="?([^"]+)"?/);
    const filename =
        match?.[1] ?? "Analisis_Prediksi_TMA_Bootstrap_MonteCarlo.docx";

    const url = URL.createObjectURL(res.data);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
}

export async function getTmaSummary(
    runId?: string | null,
): Promise<TmaSummaryResponse> {
    const { data } = await axiosInstance.get<TmaSummaryResponse>(
        "/api/artifacts/tma-summary",
        {
            params: runId ? { run_id: runId } : {},
        },
    );
    return data;
}

// ─────────────────────────────────────────────────────────────────────
// Helper — normalize errors thrown by axios into ApiError
// ─────────────────────────────────────────────────────────────────────

export function toApiError(err: unknown): ApiError {
    if (
        err &&
        typeof err === "object" &&
        "status" in err &&
        "message" in err
    ) {
        return err as ApiError;
    }
    return { status: 0, message: String(err), raw: err };
}
