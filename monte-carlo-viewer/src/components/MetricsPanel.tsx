import type { RunMetrics } from "../types/api";

function fmt(n: number | null | undefined, digits = 4) {
    if (n == null || !Number.isFinite(n)) return "—";
    return n.toLocaleString(undefined, {
        minimumFractionDigits: digits,
        maximumFractionDigits: digits,
    });
}

export default function MetricsPanel({ metrics }: { metrics: RunMetrics | null }) {
    if (!metrics) {
        return (
            <div className="bg-white border border-slate-200 rounded-xl p-6 text-center text-slate-400 text-sm">
                No metrics recorded yet. Trigger a run to populate this panel.
            </div>
        );
    }

    const isTma = metrics.forecast_method === "monte_carlo_tma";
    const errUnit = isTma ? "m" : "mm";

    type MetricCard = { label: string; value: string; unit?: string };

    const baseCards: MetricCard[] = [
        { label: "MAE", value: fmt(metrics.mae, 4), unit: errUnit },
        { label: "RMSE", value: fmt(metrics.rmse, 4), unit: errUnit },
        { label: "MAPE", value: fmt(metrics.mape, 2), unit: "%" },
        {
            label: "Sims",
            value:
                metrics.num_simulations != null
                    ? metrics.num_simulations.toLocaleString()
                    : "—",
        },
        {
            label: "Horizon",
            value:
                metrics.forecast_years != null
                    ? `${metrics.forecast_years}y`
                    : "—",
        },
        {
            label: "Seed",
            value:
                metrics.random_seed != null
                    ? String(metrics.random_seed)
                    : "—",
        },
    ];

    const runoffOnlyCards: MetricCard[] = [
        {
            label: "CN",
            value:
                metrics.curve_number != null
                    ? String(metrics.curve_number)
                    : "—",
        },
        {
            label: "Area",
            value:
                metrics.river_basin_area != null
                    ? `${metrics.river_basin_area} km²`
                    : "—",
        },
    ];

    const cards = isTma ? baseCards : [...baseCards, ...runoffOnlyCards];

    return (
        <div className="bg-white border border-slate-200 rounded-xl p-5">
            <div className="flex items-baseline justify-between mb-4">
                <h3 className="text-sm font-semibold text-slate-700">
                    Metrics — latest run
                </h3>
                <span className="text-xs text-slate-400 font-mono truncate max-w-[60%]">
                    {metrics.run_id}
                </span>
            </div>

            <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
                {cards.map((c) => (
                    <div
                        key={c.label}
                        className="bg-slate-50 rounded-lg px-3 py-2 border border-slate-100"
                    >
                        <div className="text-[11px] uppercase tracking-wide text-slate-500">
                            {c.label}
                        </div>
                        <div className="text-lg font-semibold text-slate-800">
                            {c.value}
                            {c.unit && c.value !== "—" && (
                                <span className="text-xs font-normal text-slate-500 ml-1">
                                    {c.unit}
                                </span>
                            )}
                        </div>
                    </div>
                ))}
            </div>
        </div>
    );
}
