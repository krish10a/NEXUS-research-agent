"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { RotateCcw, Sparkles } from "lucide-react";

import { nexusFetch, type OpsHealthResponse } from "@/lib/api";

export default function StatusPage() {
  const qc = useQueryClient();
  const { data, isLoading } = useQuery({
    queryKey: ["ops", "health"],
    queryFn: () => nexusFetch<OpsHealthResponse>("/api/v1/ops/health"),
    refetchInterval: 15_000,
  });

  async function replayTask(taskId: string) {
    await nexusFetch(`/api/v1/ops/dlq/${taskId}/replay`, { method: "POST" });
    await qc.invalidateQueries({ queryKey: ["ops", "health"] });
  }

  async function cleanStorage() {
    await nexusFetch("/api/v1/ops/compact", {
      method: "POST",
      body: JSON.stringify({ aggressive: false }),
    });
    await qc.invalidateQueries({ queryKey: ["ops", "health"] });
  }

  const readyModels = data?.providers.filter((p) => !p.is_disabled && p.circuit_state === "CLOSED").length ?? 0;
  const dbPct = data ? Math.min(100, (data.db_size_mb / data.db_cap_mb) * 100) : 0;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-white">Status</h1>
        <p className="text-sm text-slate-400">AI models, storage &amp; health.</p>
      </div>

      {isLoading && <div className="text-sm text-slate-400">Checking system health...</div>}

      {data && (
        <>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
            <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-5">
              <div className="text-xs text-slate-400">AI Models</div>
              <div className="mt-1 text-xl font-semibold text-emerald-300">
                {readyModels} Ready
              </div>
            </div>

            <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-5 space-y-2">
              <div className="flex items-center justify-between">
                <span className="text-xs text-slate-400">Storage Space</span>
                <button
                  type="button"
                  onClick={cleanStorage}
                  className="inline-flex items-center gap-1 text-[11px] text-sky-400 hover:underline"
                >
                  <Sparkles className="h-3 w-3" />
                  Clean Up Storage
                </button>
              </div>
              <div className="text-xl font-semibold text-white">
                {data.db_size_mb} / {data.db_cap_mb} MB
              </div>
              <div className="h-1.5 rounded bg-slate-800 overflow-hidden">
                <div className="h-full bg-sky-500" style={{ width: `${dbPct}%` }} />
              </div>
            </div>

            <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-5">
              <div className="text-xs text-slate-400">Failed Tasks</div>
              <div className="mt-1 text-xl font-semibold text-white">
                {data.dead_letter_tasks.length}
              </div>
            </div>
          </div>

          {data.dead_letter_tasks.length > 0 && (
            <section className="rounded-xl border border-slate-800 bg-slate-900/50 p-5 space-y-2">
              <h2 className="text-sm font-semibold text-rose-300">Failed Tasks</h2>
              {data.dead_letter_tasks.map((t) => (
                <div
                  key={t.id}
                  className="flex items-center justify-between rounded-lg border border-slate-800 bg-slate-950/60 px-4 py-2 text-xs"
                >
                  <span className="text-slate-200">{t.task_key}</span>
                  <button
                    type="button"
                    onClick={() => replayTask(t.id)}
                    className="inline-flex items-center gap-1.5 rounded bg-sky-500 px-3 py-1 font-medium text-slate-950 hover:bg-sky-400"
                  >
                    <RotateCcw className="h-3.5 w-3.5" />
                    Retry
                  </button>
                </div>
              ))}
            </section>
          )}

          <details className="rounded-xl border border-slate-800 bg-slate-900/40 p-4 text-xs text-slate-400">
            <summary className="cursor-pointer font-medium text-slate-300">
              Advanced Technical Details
            </summary>
            <div className="mt-3 overflow-x-auto">
              <table className="w-full text-left">
                <thead className="border-b border-slate-800 text-slate-500">
                  <tr>
                    <th className="py-2 pr-4">Model Key</th>
                    <th className="py-2 pr-4">Family</th>
                    <th className="py-2 pr-4">Breaker</th>
                    <th className="py-2 pr-4">RPM / TPM</th>
                    <th className="py-2">Daily Used</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/80">
                  {data.providers.map((p) => (
                    <tr key={p.provider_key}>
                      <td className="py-2 pr-4 text-slate-200">{p.provider_key}</td>
                      <td className="py-2 pr-4">{p.model_family}</td>
                      <td className="py-2 pr-4">{p.is_disabled ? "DISABLED" : p.circuit_state}</td>
                      <td className="py-2 pr-4">
                        {p.rpm_tokens_avail.toFixed(1)}/{p.rpm_limit} ·{" "}
                        {Math.round(p.tpm_tokens_avail)}/{p.tpm_limit}
                      </td>
                      <td className="py-2">
                        {p.rpd_used}/{p.rpd_limit || "∞"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </details>
        </>
      )}
    </div>
  );
}
