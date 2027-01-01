"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { ActiveTabPill, MotionCard } from "@/components/MotionPrimitives";
import { nexusFetch } from "@/lib/api";

interface TrendsResponse {
  signals: Array<{
    id: string;
    topic_key: string;
    attention_score: number;
    research_score: number;
    dev_adoption_score: number;
    prod_adoption_score: number;
    hype_dominated: boolean;
    insufficient_baseline: boolean;
    cusum_alert: boolean;
  }>;
}

interface ForecastsResponse {
  forecasts: Array<{
    id: string;
    question_text: string;
    p_forecast: number;
    resolution_date: string | null;
    outcome: number | null;
    brier_score: number | null;
  }>;
  calibration_summary: {
    resolved_count: number;
    aggregate_brier: number | null;
    calibration_ready: boolean;
  };
}

interface ExperimentsResponse {
  experiments: Array<{
    id: string;
    template_name: string | null;
    status: string;
    chart_spec: { data?: Array<{ y?: number[] }> } | null;
  }>;
}

const PROB_BANDS = [0.1, 0.25, 0.5, 0.75, 0.9];

export default function TrendsPage() {
  const qc = useQueryClient();
  const [tab, setTab] = useState<"RISING" | "PREDICTIONS" | "BENCHMARKS">("RISING");
  const [question, setQuestion] = useState("");
  const [prob, setProb] = useState(0.5);
  const [resDate, setResDate] = useState("2027-06-01");
  const [runningTpl, setRunningTpl] = useState<string | null>(null);

  const trendsQ = useQuery({
    queryKey: ["trends"],
    queryFn: () => nexusFetch<TrendsResponse>("/api/v1/trends?window_days=30"),
  });
  const forecastsQ = useQuery({
    queryKey: ["forecasts"],
    queryFn: () => nexusFetch<ForecastsResponse>("/api/v1/forecasts"),
  });
  const expQ = useQuery({
    queryKey: ["experiments"],
    queryFn: () => nexusFetch<ExperimentsResponse>("/api/v1/experiments"),
  });

  async function submitForecast() {
    if (question.trim().length < 10) return;
    await nexusFetch("/api/v1/forecasts", {
      method: "POST",
      body: JSON.stringify({
        question_text: question.trim(),
        p_forecast: prob,
        resolution_date: resDate,
      }),
    });
    setQuestion("");
    await qc.invalidateQueries({ queryKey: ["forecasts"] });
  }

  async function resolveForecast(id: string, outcome: 0 | 1) {
    await nexusFetch(`/api/v1/forecasts/${id}/resolve`, {
      method: "POST",
      body: JSON.stringify({ outcome }),
    });
    await qc.invalidateQueries({ queryKey: ["forecasts"] });
  }

  async function runTemplate(templateName: string) {
    setRunningTpl(templateName);
    try {
      await nexusFetch("/api/v1/experiments/run", {
        method: "POST",
        body: JSON.stringify({ template_name: templateName, seed: 42 }),
      });
      await qc.invalidateQueries({ queryKey: ["experiments"] });
    } finally {
      setRunningTpl(null);
    }
  }

  const cal = forecastsQ.data?.calibration_summary;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="font-[family-name:var(--font-jakarta)] text-[24px] font-semibold tracking-[-0.02em] text-[#F1F5F9]">
          Trends
        </h1>
        <p className="text-[14px] text-[#94A3B8]">
          What&apos;s rising, predictions &amp; benchmarks.
        </p>
      </div>

      <div className="inline-flex rounded-[10px] border border-[#1F2636] bg-[#121621]/85 backdrop-blur-sm p-1">
        {(
          [
            { id: "RISING", label: "What's Rising" },
            { id: "PREDICTIONS", label: "Predictions" },
            { id: "BENCHMARKS", label: "Benchmarks" },
          ] as const
        ).map((t) => (
          <button
            key={t.id}
            type="button"
            onClick={() => setTab(t.id)}
            className={`relative z-0 rounded-[8px] px-3.5 py-1.5 text-[12px] font-medium transition-colors ${
              tab === t.id ? "text-[#001E2C]" : "text-[#94A3B8] hover:text-[#F1F5F9]"
            }`}
          >
            {tab === t.id && <ActiveTabPill layoutId="trends-active-tab" />}
            {t.label}
          </button>
        ))}
      </div>

      {tab === "RISING" && (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {trendsQ.data?.signals?.length ? (
            trendsQ.data.signals.slice(0, 8).map((s, idx) => (
              <MotionCard
                key={s.id}
                delay={Math.min(idx * 0.03, 0.2)}
                className="rounded-[12px] border border-[#1F2636] bg-[#121621]/85 backdrop-blur-sm p-5 space-y-3"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-[family-name:var(--font-jakarta)] font-semibold text-[#F1F5F9] text-[15px]">
                    {s.topic_key}
                  </span>
                  <div className="flex gap-1.5 text-[10px] font-medium">
                    {s.hype_dominated && (
                      <span className="rounded-full bg-[#472A00] px-2 py-0.5 text-[#FFDDB8]">
                        Mostly Hype
                      </span>
                    )}
                    {s.cusum_alert && (
                      <span className="rounded-full bg-[#00354A] px-2 py-0.5 text-[#C4E7FF]">
                        Sudden Spike
                      </span>
                    )}
                    {s.insufficient_baseline && (
                      <span className="rounded-full bg-[#171D2B] px-2 py-0.5 text-[#94A3B8]">
                        &lt;8 wks data
                      </span>
                    )}
                  </div>
                </div>
                <div className="grid grid-cols-2 gap-2 text-[12px]">
                  {[
                    { label: "Online Buzz", val: s.attention_score, color: "text-[#F59E0B]" },
                    { label: "Research Papers", val: s.research_score, color: "text-[#38BDF8]" },
                    { label: "Developer Activity", val: s.dev_adoption_score, color: "text-indigo-300" },
                    { label: "Real-World Use", val: s.prod_adoption_score, color: "text-[#10B981]" },
                  ].map((ch) => (
                    <div
                      key={ch.label}
                      className="rounded-[8px] border border-[#1F2636] bg-[#0D1017] p-2.5"
                    >
                      <div className={`${ch.color} text-[11px]`}>{ch.label}</div>
                      <div className="font-[family-name:var(--font-jetbrains)] text-[#F1F5F9] font-semibold mt-0.5">
                        {ch.val}
                      </div>
                    </div>
                  ))}
                </div>
              </MotionCard>
            ))
          ) : (
            <div className="col-span-full rounded-[12px] border border-[#1F2636] bg-[#121621] p-6 text-[14px] text-[#94A3B8]">
              Still gathering data. Check back after more updates.
            </div>
          )}
        </div>
      )}

      {tab === "PREDICTIONS" && (
        <section className="rounded-[12px] border border-[#1F2636] bg-[#121621] p-5 space-y-4">
          <div className="font-[family-name:var(--font-jetbrains)] text-[12px] text-[#94A3B8]">
            {cal?.calibration_ready && cal.aggregate_brier !== null
              ? `Brier accuracy: ${cal.aggregate_brier.toFixed(4)} (lower is better)`
              : `Calibration score activates at 25 resolved predictions (${cal?.resolved_count ?? 0}/25).`}
          </div>
          <div className="flex flex-wrap gap-2">
            <input
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              placeholder="Write a clear yes/no prediction..."
              className="flex-1 min-w-60 rounded-[10px] border border-[#1F2636] bg-[#0D1017] px-3 py-2 text-[13px] text-[#F1F5F9]"
            />
            <select
              value={prob}
              onChange={(e) => setProb(Number(e.target.value))}
              className="rounded-[10px] border border-[#1F2636] bg-[#0D1017] px-2.5 py-2 text-[13px] text-[#F1F5F9]"
            >
              {PROB_BANDS.map((b) => (
                <option key={b} value={b}>
                  {Math.round(b * 100)}%
                </option>
              ))}
            </select>
            <input
              type="date"
              value={resDate}
              onChange={(e) => setResDate(e.target.value)}
              className="rounded-[10px] border border-[#1F2636] bg-[#0D1017] px-2.5 py-2 text-[13px] text-[#F1F5F9]"
            />
            <button
              type="button"
              onClick={submitForecast}
              className="rounded-[10px] bg-[#38BDF8] px-4 py-2 text-[13px] font-semibold text-[#001E2C] hover:bg-[#5ecbff]"
            >
              Save
            </button>
          </div>
          <div className="divide-y divide-[#1F2636] text-[13px]">
            {forecastsQ.data?.forecasts?.map((f) => (
              <div key={f.id} className="flex flex-wrap items-center justify-between gap-2 py-3">
                <div>
                  <div className="text-[#F1F5F9]">{f.question_text}</div>
                  <div className="font-[family-name:var(--font-jetbrains)] text-[11px] text-[#94A3B8]">
                    {Math.round(f.p_forecast * 100)}% chance · Due {f.resolution_date}
                  </div>
                </div>
                {f.outcome === null ? (
                  <div className="flex gap-1.5">
                    <button
                      type="button"
                      onClick={() => resolveForecast(f.id, 1)}
                      className="rounded-full bg-[#063225] px-3 py-1 text-[12px] text-[#A7F3D0]"
                    >
                      Yes
                    </button>
                    <button
                      type="button"
                      onClick={() => resolveForecast(f.id, 0)}
                      className="rounded-full bg-[#410002] px-3 py-1 text-[12px] text-[#FF5449]"
                    >
                      No
                    </button>
                  </div>
                ) : (
                  <span className="text-[#94A3B8]">{f.outcome === 1 ? "Yes" : "No"}</span>
                )}
              </div>
            ))}
          </div>
        </section>
      )}

      {tab === "BENCHMARKS" && (
        <section className="space-y-4">
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              disabled={runningTpl !== null}
              onClick={() => runTemplate("embedding_recall")}
              className="rounded-[10px] bg-[#38BDF8] px-3.5 py-2 text-[12px] font-semibold text-[#001E2C] hover:bg-[#5ecbff] disabled:opacity-50"
            >
              {runningTpl === "embedding_recall" ? "Running..." : "Run Search Accuracy Test"}
            </button>
            <button
              type="button"
              disabled={runningTpl !== null}
              onClick={() => runTemplate("repo_velocity")}
              className="rounded-[10px] border border-[#1F2636] bg-[#121621] px-3.5 py-2 text-[12px] font-medium text-[#F1F5F9] hover:bg-[#171D2B] disabled:opacity-50"
            >
              {runningTpl === "repo_velocity" ? "Running..." : "Run Repo Activity Test"}
            </button>
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            {expQ.data?.experiments?.map((ex) => {
              const series = ex.chart_spec?.data?.[0] as
                | { x?: string[]; y?: number[]; name?: string }
                | undefined;
              const xs = series?.x ?? [];
              const ys = series?.y ?? [];
              const maxY = Math.max(0.01, ...ys);
              const isRecall = ex.template_name === "embedding_recall";
              return (
                <div
                  key={ex.id}
                  className="rounded-[12px] border border-[#1F2636] bg-[#121621] p-5 space-y-3 text-xs"
                >
                  <div className="flex justify-between items-start gap-2">
                    <div>
                      <div className="font-[family-name:var(--font-jakarta)] text-[#F1F5F9] font-semibold text-[15px]">
                        {isRecall ? "Search Accuracy Test" : "Repo Activity Test"}
                      </div>
                      <div className="text-[12px] text-[#94A3B8]">
                        {isRecall
                          ? "Compares hybrid search accuracy against keyword-only lookup."
                          : "Tracks weekly commit momentum and trend slope."}
                      </div>
                    </div>
                    <span className="rounded-full bg-[#063225] px-2.5 py-0.5 text-[10px] font-medium text-[#A7F3D0]">
                      Done
                    </span>
                  </div>
                  {ys.length > 0 && (
                    <svg viewBox="0 0 320 120" className="w-full h-32">
                      <line x1="28" y1="15" x2="28" y2="95" stroke="#1F2636" strokeWidth="1" />
                      <line x1="28" y1="95" x2="310" y2="95" stroke="#1F2636" strokeWidth="1" />
                      <text x="4" y="20" fill="#94A3B8" fontSize="9">
                        {maxY.toFixed(1)}
                      </text>
                      <text x="12" y="95" fill="#94A3B8" fontSize="9">
                        0
                      </text>
                      {ys.map((v, i) => {
                        const slot = 270 / ys.length;
                        const bw = Math.max(10, slot - 8);
                        const bh = (v / maxY) * 72;
                        const x = 36 + i * slot;
                        const y = 95 - bh;
                        return (
                          <g key={i}>
                            <rect x={x} y={y} width={bw} height={bh} rx={4} fill="#38BDF8">
                              <title>{`${xs[i] ?? i + 1}: ${v}`}</title>
                            </rect>
                            <text
                              x={x + bw / 2}
                              y={y - 4}
                              textAnchor="middle"
                              fill="#F1F5F9"
                              fontSize="9"
                            >
                              {v.toFixed(v < 2 ? 2 : 0)}
                            </text>
                            <text
                              x={x + bw / 2}
                              y="110"
                              textAnchor="middle"
                              fill="#94A3B8"
                              fontSize="9"
                            >
                              {xs[i] ?? `#${i + 1}`}
                            </text>
                          </g>
                        );
                      })}
                    </svg>
                  )}
                </div>
              );
            })}
          </div>
        </section>
      )}
    </div>
  );
}
