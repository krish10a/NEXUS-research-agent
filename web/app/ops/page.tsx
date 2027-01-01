"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { RotateCcw } from "lucide-react";

import { nexusFetch, type OpsHealthResponse } from "@/lib/api";

export default function OpsPage() {
  const qc = useQueryClient();
  const { data, isLoading } = useQuery({
    queryKey: ["ops", "health"],
    queryFn: () => nexusFetch<OpsHealthResponse>("/api/v1/ops/health"),
    refetchInterval: 10_000,
  });

  async function replayTask(taskId: string) {
    await nexusFetch(`/api/v1/ops/dlq/${taskId}/replay`, { method: "POST" });
    await qc.invalidateQueries({ queryKey: ["ops", "health"] });
  }

  const dbPct = data ? Math.min(100, (data.db_size_mb / data.db_cap_mb) * 100) : 0;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-white">Control Cockpit</h1>
        <p className="text-sm text-slate-400">
          Live provider buckets, circuit breakers, queue depth, DB size, and DLQ replay.
        </p>
      </div>

      {isLoading && <div className="text-sm text-slate-400">Loading ops telemetry...</div>}

      {data && (
        <>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
            <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
              <div className="text-xs text-slate-400">Postgres Storage</div>
              <div className="mt-1 text-xl font-semibold text-white">
                {data.db_size_mb} / {data.db_cap_mb} MB
              </div>
              <div className="mt-2 h-2 rounded bg-slate-800 overflow-hidden">
                <div className="h-full bg-sky-500" style={{ width: `${dbPct}%` }} />
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
              <div className="text-xs text-slate-400">Rejected Quote Rate</div>
              <div className="mt-1 text-xl font-semibold text-white">
                {(data.rejected_quote_rate * 100).toFixed(2)}%
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
              <div className="text-xs text-slate-400">Queue Breakdown</div>
              <div className="mt-1 flex flex-wrap gap-1.5 text-xs">
                {Object.entries(data.queue_by_status).map(([st, cnt]) => (
                  <span key={st} className="rounded bg-slate-800 px-2 py-0.5 text-slate-200">
                    {st}: {cnt}
                  </span>
                ))}
              </div>
            </div>
          </div>

          <section className="rounded-xl border border-slate-800 bg-slate-900/50 overflow-hidden">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-800 text-slate-400">
                <tr>
                  <th className="px-4 py-3">Provider</th>
                  <th className="px-4 py-3">Family</th>
                  <th className="px-4 py-3">Circuit</th>
                  <th className="px-4 py-3">RPM / TPM</th>
                  <th className="px-4 py-3">RPD Used</th>
                  <th className="px-4 py-3">Media Sec</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/80">
                {data.providers.map((p) => (
                  <tr key={p.provider_key}>
                    <td className="px-4 py-3 font-medium text-white">{p.provider_key}</td>
                    <td className="px-4 py-3 text-slate-400">{p.model_family}</td>
                    <td className="px-4 py-3">
                      <span
                        className={`rounded px-2 py-0.5 ${
                          p.circuit_state === "CLOSED"
                            ? "bg-emerald-500/20 text-emerald-300"
                            : "bg-rose-500/20 text-rose-300"
                        }`}
                      >
                        {p.circuit_state}
                      </span>
                    </td>
                    <td className="px-4 py-3 text-slate-300">
                      {p.rpm_tokens_avail.toFixed(1)}/{p.rpm_limit} ·{" "}
                      {Math.round(p.tpm_tokens_avail)}/{p.tpm_limit}
                    </td>
                    <td className="px-4 py-3 text-slate-300">
                      {p.rpd_used}/{p.rpd_limit || "∞"}
                    </td>
                    <td className="px-4 py-3 text-slate-300">
                      {p.media_sec_used}/{p.media_sec_limit || "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>

          <section className="rounded-xl border border-slate-800 bg-slate-900/50 p-5 space-y-3">
            <h2 className="text-sm font-semibold text-rose-300">Dead-Letter Queue</h2>
            {data.dead_letter_tasks.length ? (
              <div className="space-y-2">
                {data.dead_letter_tasks.map((t) => (
                  <div
                    key={t.id}
                    className="flex items-center justify-between rounded-lg border border-slate-800 bg-slate-950/60 px-4 py-2 text-xs"
                  >
                    <div>
                      <div className="text-slate-200">
                        {t.task_key} ({t.task_class})
                      </div>
                      <div className="text-slate-500">{t.error_detail}</div>
                    </div>
                    <button
                      type="button"
                      onClick={() => replayTask(t.id)}
                      className="inline-flex items-center gap-1.5 rounded bg-sky-500 px-3 py-1 font-medium text-slate-950 hover:bg-sky-400"
                    >
                      <RotateCcw className="h-3.5 w-3.5" />
                      Replay
                    </button>
                  </div>
                ))}
              </div>
            ) : (
              <p className="text-xs text-slate-500">Dead-letter queue is empty.</p>
            )}
          </section>
        </>
      )}
    </div>
  );
}
