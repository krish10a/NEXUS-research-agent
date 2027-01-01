"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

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
        <h1 className="text-2xl font-semibold text-white">Trends</h1>
        <p className="text-sm text-slate-400">
          What&apos;s rising, predictions &amp; benchmarks.
        </p>
      </div>

      <div className="inline-flex rounded-lg border border-slate-800 bg-slate-900 p-1">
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
            className={`rounded-md px-3 py-1.5 text-xs font-medium transition ${
              tab === t.id ? "bg-sky-500 text-slate-950" : "text-slate-300 hover:text-white"
            }`}
          >
            {t.label}
          </button>
        ))}
      </div>

      {tab === "RISING" && (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {trendsQ.data?.signals?.length ? (
            trendsQ.data.signals.slice(0, 8).map((s) => (
              <div
                key={s.id}
                className="rounded-xl border border-slate-800 bg-slate-900/50 p-4 space-y-3"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-medium text-white text-sm">{s.topic_key}</span>
                  <div className="flex gap-1 text-[10px]">
                    {s.hype_dominated && (
                      <span className="rounded bg-amber-500/20 px-1.5 py-0.5 text-amber-300">
                        Mostly Hype
                      </span>
                    )}
                    {s.cusum_alert && (
                      <span className="rounded bg-sky-500/20 px-1.5 py-0.5 text-sky-300">
                        Sudden Spike
                      </span>
                    )}
                    {s.insufficient_baseline && (
                      <span className="rounded bg-slate-800 px-1.5 py-0.5 text-slate-400">
                        Gathering Data (&lt;8 wks)
                      </span>
                    )}
                  </div>
                </div>
                <div className="grid grid-cols-2 gap-2 text-xs">
                  <div className="rounded bg-slate-950/60 p-2">
                    <div className="text-amber-300/80">Online Buzz</div>
                    <div className="text-white font-semibold">{s.attention_score}</div>
                  </div>
                  <div className="rounded bg-slate-950/60 p-2">
                    <div className="text-sky-300/80">Research Papers</div>
                    <div className="text-white font-semibold">{s.research_score}</div>
                  </div>
                  <div className="rounded bg-slate-950/60 p-2">
                    <div className="text-indigo-300/80">Developer Activity</div>
                    <div className="text-white font-semibold">{s.dev_adoption_score}</div>
                  </div>
                  <div className="rounded bg-slate-950/60 p-2">
                    <div className="text-emerald-300/80">Real-World Use</div>
                    <div className="text-white font-semibold">{s.prod_adoption_score}</div>
                  </div>
                </div>
              </div>
            ))
          ) : (
            <div className="col-span-full rounded-xl border border-slate-800 bg-slate-900/40 p-6 text-sm text-slate-400">
              Still gathering data. Check back after more updates.
            </div>
          )}
        </div>
      )}

      {tab === "PREDICTIONS" && (
        <section className="rounded-xl border border-slate-800 bg-slate-900/50 p-5 space-y-4">
          <div className="text-xs text-slate-400">
            {cal?.calibration_ready && cal.aggregate_brier !== null
              ? `Accuracy score: ${cal.aggregate_brier.toFixed(4)} (lower is better)`
              : `Score appears after 25 resolved predictions (${cal?.resolved_count ?? 0}/25).`}
          </div>
          <div className="flex flex-wrap gap-2">
            <input
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              placeholder="Write a clear yes/no prediction..."
              className="flex-1 min-w-60 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-white"
            />
            <select
              value={prob}
              onChange={(e) => setProb(Number(e.target.value))}
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200"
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
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200"
            />
            <button
              type="button"
              onClick={submitForecast}
              className="rounded-lg bg-sky-500 px-3 py-1.5 text-xs font-medium text-slate-950 hover:bg-sky-400"
            >
              Save
            </button>
          </div>
          <div className="divide-y divide-slate-800/80 text-xs">
            {forecastsQ.data?.forecasts?.map((f) => (
              <div key={f.id} className="flex flex-wrap items-center justify-between gap-2 py-2.5">
                <div>
                  <div className="text-slate-200">{f.question_text}</div>
                  <div className="text-slate-500">
                    {Math.round(f.p_forecast * 100)}% chance · Due {f.resolution_date}
                  </div>
                </div>
                {f.outcome === null ? (
                  <div className="flex gap-1.5">
                    <button
                      type="button"
                      onClick={() => resolveForecast(f.id, 1)}
                      className="rounded bg-emerald-500/20 px-2 py-1 text-emerald-300"
                    >
                      Yes
                    </button>
                    <button
                      type="button"
                      onClick={() => resolveForecast(f.id, 0)}
                      className="rounded bg-rose-500/20 px-2 py-1 text-rose-300"
                    >
                      No
                    </button>
                  </div>
                ) : (
                  <span className="text-slate-400">{f.outcome === 1 ? "Yes" : "No"}</span>
                )}
              </div>
            ))}
          </div>
        </section>
      )}

      {tab === "BENCHMARKS" && (
        <section className="space-y-4">
          <div className="flex gap-2">
            <button
              type="button"
              disabled={runningTpl !== null}
              onClick={() => runTemplate("embedding_recall")}
              className="rounded-lg bg-indigo-500 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-400 disabled:opacity-50"
            >
              {runningTpl === "embedding_recall" ? "Running..." : "Run Search Accuracy Test"}
            </button>
            <button
              type="button"
              disabled={runningTpl !== null}
              onClick={() => runTemplate("repo_velocity")}
              className="rounded-lg bg-indigo-500 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-400 disabled:opacity-50"
            >
              {runningTpl === "repo_velocity" ? "Running..." : "Run Repo Activity Test"}
            </button>
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            {expQ.data?.experiments?.map((ex) => {
              const ys = ex.chart_spec?.data?.[0]?.y ?? [];
              const maxY = Math.max(0.01, ...ys);
              return (
                <div
                  key={ex.id}
                  className="rounded-xl border border-slate-800 bg-slate-900/50 p-4 space-y-2 text-xs"
                >
                  <div className="flex justify-between">
                    <span className="text-slate-200 font-medium">
                      {ex.template_name === "embedding_recall"
                        ? "Search Accuracy Test"
                        : "Repo Activity Test"}
                    </span>
                    <span className="text-emerald-300">Done</span>
                  </div>
                  {ys.length > 0 && (
                    <svg viewBox="0 0 240 60" className="w-full h-16">
                      {ys.map((v, i) => {
                        const bw = Math.max(8, 220 / ys.length - 4);
                        const bh = (v / maxY) * 50;
                        return (
                          <rect
                            key={i}
                            x={10 + i * (bw + 4)}
                            y={56 - bh}
                            width={bw}
                            height={bh}
                            rx={2}
                            fill="#38bdf8"
                          />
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
