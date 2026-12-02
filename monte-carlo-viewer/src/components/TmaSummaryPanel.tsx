import type { TmaSummaryResponse } from "../types/api";

const BULAN_NAMA = [
    "Januari",
    "Februari",
    "Maret",
    "April",
    "Mei",
    "Juni",
    "Juli",
    "Agustus",
    "September",
    "Oktober",
    "November",
    "Desember",
];

function pct(v: number | null | undefined, digits = 1): string {
    if (v == null || !Number.isFinite(v)) return "—";
    return `${(v * 100).toFixed(digits)}%`;
}

function fmt2(v: number | null | undefined): string {
    if (v == null || !Number.isFinite(v)) return "—";
    return v.toFixed(2);
}

export default function TmaSummaryPanel({
    summary,
}: {
    summary: TmaSummaryResponse | null;
}) {
    if (!summary || !summary.puncak) {
        return null;
    }

    const { puncak, puncak_representatif, model, gumbel, galat_mc, backtest } =
        summary;
    const pTarget = puncak.prob_ambang?.["138.96"];
    const wilson = galat_mc?.wilson;
    const horizonYears =
        model?.forecast_years ??
        (puncak.per_tahun && puncak.per_tahun.length > 0
            ? puncak.per_tahun.length
            : 5);

    return (
        <div className="bg-white border border-slate-200 rounded-xl p-5 space-y-5">
            <div className="flex items-baseline justify-between">
                <div>
                    <h3 className="text-sm font-semibold text-slate-700">
                        TMA Peak Forecast Summary — Hierarchical Bootstrap Monte Carlo
                    </h3>
                    <p className="text-xs text-slate-400 mt-0.5">
                        Parsed from hasil_prediksi.parquet · K={model?.K ?? "—"} harmonics ·
                        Block L={model?.L_blok ?? "—"} days
                        {backtest?.cakupan_interval_90 != null
                            ? ` · 90% Interval Coverage: ${backtest.cakupan_interval_90.toFixed(1)}%`
                            : ""}
                    </p>
                </div>
                <span className="text-xs text-slate-400 font-mono truncate max-w-[40%]">
                    {summary.run_id}
                </span>
            </div>

            {/* Key KPI cards */}
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
                <div className="bg-slate-50 rounded-lg px-3.5 py-2.5 border border-slate-100">
                    <div className="text-[11px] uppercase tracking-wide text-slate-500">
                        Modal Peak Month
                    </div>
                    <div className="text-lg font-semibold text-slate-800 mt-0.5">
                        {puncak.bulan_modus_nama}
                        <span className="text-xs font-normal text-indigo-600 ml-1.5">
                            ({pct(puncak.p_bulan_modus)})
                        </span>
                    </div>
                    <div className="text-[11px] text-slate-500 mt-0.5">
                        ~{puncak.tanggal_modus_hari} {puncak.tanggal_modus_bulan},{" "}
                        {puncak.jam_modus}
                    </div>
                </div>

                <div className="bg-slate-50 rounded-lg px-3.5 py-2.5 border border-slate-100">
                    <div className="text-[11px] uppercase tracking-wide text-slate-500">
                        {horizonYears}-Year Peak (Median)
                    </div>
                    <div className="text-lg font-semibold text-slate-800 mt-0.5">
                        {fmt2(puncak.nilai_maks.median)}
                        <span className="text-xs font-normal text-slate-500 ml-1">m</span>
                    </div>
                    <div className="text-[11px] text-slate-500 mt-0.5">
                        P05–P95: {fmt2(puncak.nilai_maks.p05)} – {fmt2(puncak.nilai_maks.p95)} m
                    </div>
                </div>

                <div className="bg-slate-50 rounded-lg px-3.5 py-2.5 border border-slate-100">
                    <div className="text-[11px] uppercase tracking-wide text-slate-500">
                        P(TMA ≥ 138.96 m)
                    </div>
                    <div className="text-lg font-semibold text-rose-700 mt-0.5">
                        {pct(pTarget)}
                    </div>
                    <div className="text-[11px] text-slate-500 mt-0.5">
                        {wilson
                            ? `Wilson 95%: ${pct(wilson[0])}–${pct(wilson[1])}`
                            : ""}
                        {gumbel != null ? ` · Gumbel: ${pct(gumbel.p_5tahun)}` : ""}
                    </div>
                </div>

                <div className="bg-slate-50 rounded-lg px-3.5 py-2.5 border border-slate-100">
                    <div className="text-[11px] uppercase tracking-wide text-slate-500">
                        Representative Peak
                    </div>
                    <div className="text-lg font-semibold text-amber-700 mt-0.5">
                        {fmt2(puncak_representatif?.nilai)}
                        <span className="text-xs font-normal text-slate-500 ml-1">m</span>
                    </div>
                    <div className="text-[11px] text-slate-500 mt-0.5">
                        {puncak_representatif
                            ? `${puncak_representatif.tanggal} · ${puncak_representatif.jam}`
                            : "—"}
                    </div>
                </div>
            </div>

            {/* Annual peak breakdown table */}
            {puncak.per_tahun && puncak.per_tahun.length > 0 && (
                <div>
                    <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-500 mb-2">
                        Puncak Per Tahun (Annual Peak Distribution)
                    </h4>
                    <div className="overflow-x-auto border border-slate-200 rounded-lg">
                        <table className="min-w-full text-xs">
                            <thead className="bg-slate-50 text-slate-600">
                                <tr>
                                    <th className="px-3 py-2 text-left font-medium">Tahun</th>
                                    <th className="px-3 py-2 text-left font-medium">
                                        Bulan Modus
                                    </th>
                                    <th className="px-3 py-2 text-left font-medium">
                                        Tanggal Modus
                                    </th>
                                    <th className="px-3 py-2 text-left font-medium">Jam</th>
                                    <th className="px-3 py-2 text-right font-medium">
                                        Median Puncak (m)
                                    </th>
                                    <th className="px-3 py-2 text-right font-medium">
                                        Rentang 90% (m)
                                    </th>
                                    <th className="px-3 py-2 text-right font-medium">
                                        P(≥ 138.96 m)
                                    </th>
                                </tr>
                            </thead>
                            <tbody>
                                {puncak.per_tahun.map((row, i) => (
                                    <tr
                                        key={row.tahun}
                                        className={
                                            i % 2 === 0 ? "bg-white" : "bg-slate-50/50"
                                        }
                                    >
                                        <td className="px-3 py-1.5 font-medium text-slate-800">
                                            {row.tahun}
                                        </td>
                                        <td className="px-3 py-1.5 text-slate-700">
                                            {BULAN_NAMA[row.bulan_modus - 1] ?? row.bulan_modus}{" "}
                                            ({pct(row.p_bulan_modus, 0)})
                                        </td>
                                        <td className="px-3 py-1.5 text-slate-700">
                                            {row.tanggal_modus}
                                        </td>
                                        <td className="px-3 py-1.5 text-slate-700">
                                            {row.jam_modus}
                                        </td>
                                        <td className="px-3 py-1.5 text-right text-slate-700">
                                            {fmt2(row.median_maks)}
                                        </td>
                                        <td className="px-3 py-1.5 text-right text-slate-700">
                                            {fmt2(row.p05_maks)} – {fmt2(row.p95_maks)}
                                        </td>
                                        <td className="px-3 py-1.5 text-right text-slate-700">
                                            {pct(row.p_ge_target)}
                                        </td>
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    </div>
                </div>
            )}
        </div>
    );
}
