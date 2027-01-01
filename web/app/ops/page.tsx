"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { RotateCcw, Sparkles } from "lucide-react";

import { MotionCard } from "@/components/MotionPrimitives";
import { nexusFetch, type OpsHealthResponse } from "@/lib/api";
import { labelModelName } from "@/lib/labels";

interface ExtendedOpsResponse extends OpsHealthResponse {
  ready_count?: number;
  total_configured?: number;
}

function modelStateLabel(circuit: string, isDisabled: boolean): { text: string; cls: string } {
  if (isDisabled || circuit === "DISABLED_AUTH") {
    return { text: "Key Issue", cls: "bg-[#410002] text-[#FF5449]" };
  }
  if (circuit === "OPEN" || circuit === "HALF_OPEN") {
    return { text: "Cooling Down", cls: "bg-[#472A00] text-[#FFDDB8]" };
  }
  return { text: "Ready", cls: "bg-[#063225] text-[#A7F3D0]" };
}

export default function StatusPage() {
  const qc = useQueryClient();
  const { data, isLoading } = useQuery({
    queryKey: ["ops", "health"],
    queryFn: () => nexusFetch<ExtendedOpsResponse>("/api/v1/ops/health"),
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

  const readyCount =
    data?.ready_count ??
    data?.providers.filter((p) => !p.is_disabled && p.circuit_state === "CLOSED").length ??
    0;
  const totalCount = data?.total_configured ?? data?.providers.length ?? 0;
  const dbPct = data ? Math.min(100, (data.db_size_mb / data.db_cap_mb) * 100) : 0;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="font-[family-name:var(--font-jakarta)] text-[24px] font-semibold tracking-[-0.02em] text-[#F1F5F9]">
          Status
        </h1>
        <p className="text-[14px] text-[#94A3B8]">AI models, database storage &amp; task health.</p>
      </div>

      {isLoading && <div className="text-sm text-[#94A3B8]">Checking system health...</div>}

      {data && (
        <>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
            <MotionCard className="rounded-[12px] border border-[#1F2636] bg-[#121621]/85 backdrop-blur-sm p-5">
              <div className="text-[12px] text-[#94A3B8]">AI Models</div>
              <div className="mt-1 font-[family-name:var(--font-jetbrains)] text-xl font-semibold text-[#10B981]">
                {readyCount} / {totalCount} Ready
              </div>
            </MotionCard>

            <MotionCard delay={0.04} className="rounded-[12px] border border-[#1F2636] bg-[#121621]/85 backdrop-blur-sm p-5 space-y-2">
              <div className="flex items-center justify-between">
                <span className="text-[12px] text-[#94A3B8]">Storage Used</span>
                <button
                  type="button"
                  onClick={cleanStorage}
                  className="inline-flex items-center gap-1 text-[12px] text-[#38BDF8] hover:underline"
                >
                  <Sparkles className="h-3 w-3" />
                  Clean Up
                </button>
              </div>
              <div className="font-[family-name:var(--font-jetbrains)] text-xl font-semibold text-[#F1F5F9]">
                {data.db_size_mb} / {data.db_cap_mb} MB
              </div>
              <div className="h-1.5 rounded-full bg-[#171D2B] overflow-hidden">
                <div className="h-full bg-[#38BDF8]" style={{ width: `${dbPct}%` }} />
              </div>
            </MotionCard>

            <MotionCard delay={0.08} className="rounded-[12px] border border-[#1F2636] bg-[#121621]/85 backdrop-blur-sm p-5">
              <div className="text-[12px] text-[#94A3B8]">Failed Tasks</div>
              <div className="mt-1 font-[family-name:var(--font-jetbrains)] text-xl font-semibold text-[#F1F5F9]">
                {data.dead_letter_tasks.length}
              </div>
            </MotionCard>
          </div>

          <section className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
            {data.providers.map((p) => {
              const badge = modelStateLabel(p.circuit_state, p.is_disabled);
              return (
                <div
                  key={p.provider_key}
                  className="flex items-center justify-between rounded-[12px] border border-[#1F2636] bg-[#121621] px-4 py-3 text-[13px]"
                >
                  <span className="font-medium text-[#F1F5F9]">
                    {labelModelName(p.provider_key)}
                  </span>
                  <span className={`rounded-full px-2.5 py-0.5 text-[11px] font-medium ${badge.cls}`}>
                    {badge.text}
                  </span>
                </div>
              );
            })}
          </section>

          {data.dead_letter_tasks.length > 0 && (
            <section className="rounded-[12px] border border-[#1F2636] bg-[#121621] p-5 space-y-2">
              <h2 className="text-[14px] font-semibold text-[#FF5449]">Failed Tasks</h2>
              {data.dead_letter_tasks.map((t) => (
                <div
                  key={t.id}
                  className="flex items-center justify-between rounded-[10px] border border-[#1F2636] bg-[#0D1017] px-4 py-2.5 text-[13px]"
                >
                  <span className="text-[#F1F5F9]">{t.task_key}</span>
                  <button
                    type="button"
                    onClick={() => replayTask(t.id)}
                    className="inline-flex items-center gap-1.5 rounded-[8px] bg-[#38BDF8] px-3 py-1 text-[12px] font-semibold text-[#001E2C] hover:bg-[#5ecbff]"
                  >
                    <RotateCcw className="h-3.5 w-3.5" />
                    Retry
                  </button>
                </div>
              ))}
            </section>
          )}

          <details className="rounded-[12px] border border-[#1F2636] bg-[#121621] p-4 text-[12px] text-[#94A3B8]">
            <summary className="cursor-pointer font-medium text-[#F1F5F9]">
              Advanced Technical Details
            </summary>
            <div className="mt-3 overflow-x-auto">
              <table className="w-full text-left">
                <thead className="border-b border-[#1F2636] text-[#94A3B8]/80">
                  <tr>
                    <th className="py-2 pr-4">Model Key</th>
                    <th className="py-2 pr-4">Family</th>
                    <th className="py-2 pr-4">Breaker</th>
                    <th className="py-2 pr-4">RPM / TPM</th>
                    <th className="py-2">Daily Used</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#1F2636]">
                  {data.providers.map((p) => (
                    <tr key={p.provider_key}>
                      <td className="py-2 pr-4 font-[family-name:var(--font-jetbrains)] text-[#F1F5F9]">
                        {p.provider_key}
                      </td>
                      <td className="py-2 pr-4">{p.model_family}</td>
                      <td className="py-2 pr-4">{p.is_disabled ? "DISABLED" : p.circuit_state}</td>
                      <td className="py-2 pr-4 font-[family-name:var(--font-jetbrains)]">
                        {p.rpm_tokens_avail.toFixed(1)}/{p.rpm_limit} ·{" "}
                        {Math.round(p.tpm_tokens_avail)}/{p.tpm_limit}
                      </td>
                      <td className="py-2 font-[family-name:var(--font-jetbrains)]">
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
