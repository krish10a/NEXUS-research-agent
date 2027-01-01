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
    entropy_bits: number;
    hype_dominated: boolean;
    insufficient_baseline: boolean;
    cusum_alert: boolean;
    cusum_stat: number;
  }>;
  research_gaps: Array<{
    entity_id: string;
    entity_name: string;
    disputed_claims: number;
    attention_score: number;
    dev_adoption_score: number;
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
    total_forecasts: number;
    resolved_count: number;
    aggregate_brier: number | null;
    baseline_brier: number;
    calibration_ready: boolean;
  };
}

interface ExperimentsResponse {
  experiments: Array<{
    id: string;
    template_name: string | null;
    status: string;
    code_sha256: string | null;
    dataset_sha256: string | null;
    seed: number;
    metrics_json: Record<string, number>;
    chart_spec: {
      data?: Array<{ name?: string; x?: string[]; y?: number[] }>;
    } | null;
  }>;
}

const PROB_BANDS = [0.1, 0.25, 0.5, 0.75, 0.9];

export default function TrendsPage() {
  const qc = useQueryClient();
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

  async function recomputeTrends() {
    await nexusFetch("/api/v1/trends/recompute", { method: "POST" });
    await qc.invalidateQueries({ queryKey: ["trends"] });
  }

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
    <div className="space-y-8">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-semibold text-white">
            Trends, Forecasts &amp; Experiments
          </h1>
          <p className="text-sm text-slate-400">
            Four orthogonal signal channels, Brier calibration, and air-gapped sandbox runs.
          </p>
        </div>
        <button
          type="button"
          onClick={recomputeTrends}
          className="rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs text-slate-200 hover:border-sky-500/50"
        >
          Recompute Trends
        </button>
      </div>

      {/* 4-Channel Signals */}
      <section className="space-y-3">
        <h2 className="text-sm font-semibold uppercase tracking-wider text-slate-400">
          4-Channel Orthogonal Trend Signals
        </h2>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {trendsQ.data?.signals?.length ? (
            trendsQ.data.signals.slice(0, 6).map((s) => (
              <div
                key={s.id}
                className="rounded-xl border border-slate-800 bg-slate-900/50 p-4 space-y-3"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-medium text-white text-sm">{s.topic_key}</span>
                  <div className="flex flex-wrap gap-1 text-[10px]">
                    {s.hype_dominated && (
                      <span className="rounded bg-amber-500/20 px-1.5 py-0.5 text-amber-300">
                        HYPE_DOMINATED
                      </span>
                    )}
                    {s.cusum_alert && (
                      <span className="rounded bg-sky-500/20 px-1.5 py-0.5 text-sky-300">
                        CUSUM SHIFT ({s.cusum_stat.toFixed(1)})
                      </span>
                    )}
                    {s.insufficient_baseline && (
                      <span className="rounded bg-slate-800 px-1.5 py-0.5 text-slate-400">
                        Insufficient Baseline (&lt;8w)
                      </span>
                    )}
                  </div>
                </div>
                <div className="grid grid-cols-2 gap-2 text-xs">
                  <div className="rounded bg-slate-950/60 p-2">
                    <div className="text-amber-300/80">Attention [Hype]</div>
                    <div className="text-white font-semibold">{s.attention_score}</div>
                  </div>
                  <div className="rounded bg-slate-950/60 p-2">
                    <div className="text-sky-300/80">Research</div>
                    <div className="text-white font-semibold">{s.research_score}</div>
                  </div>
                  <div className="rounded bg-slate-950/60 p-2">
                    <div className="text-indigo-300/80">Dev Adoption</div>
                    <div className="text-white font-semibold">{s.dev_adoption_score}</div>
                  </div>
                  <div className="rounded bg-slate-950/60 p-2">
                    <div className="text-emerald-300/80">Prod Adoption</div>
                    <div className="text-white font-semibold">{s.prod_adoption_score}</div>
                  </div>
                </div>
              </div>
            ))
          ) : (
            <div className="col-span-full rounded-xl border border-slate-800 bg-slate-900/40 p-6 text-sm text-slate-400">
              No trend signals yet. Click <strong>Recompute Trends</strong> after ingesting sources.
            </div>
          )}
        </div>
      </section>

      {/* Research Gaps */}
      <section className="rounded-xl border border-slate-800 bg-slate-900/50 p-5 space-y-2">
        <h2 className="text-sm font-semibold text-amber-300">Research Gaps</h2>
        {trendsQ.data?.research_gaps?.length ? (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-2 text-xs">
            {trendsQ.data.research_gaps.map((g) => (
              <div
                key={g.entity_id}
                className="flex items-center justify-between rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2"
              >
                <span className="text-slate-200">{g.entity_name}</span>
                <span className="text-amber-300">{g.disputed_claims} disputed</span>
              </div>
            ))}
          </div>
        ) : (
          <p className="text-xs text-slate-500">No high-signal research gaps flagged.</p>
        )}
      </section>

      {/* Forecasts & Calibration */}
      <section className="rounded-xl border border-slate-800 bg-slate-900/50 p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-white">Forecast Ledger &amp; Calibration</h2>
          <div className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1 text-xs text-slate-300">
            {cal?.calibration_ready && cal.aggregate_brier !== null
              ? `Brier: ${cal.aggregate_brier.toFixed(4)} (baseline ${cal.baseline_brier})`
              : `Needs 25+ resolved forecasts (${cal?.resolved_count ?? 0}/25)`}
          </div>
        </div>

        <div className="flex flex-wrap gap-2">
          <input
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            placeholder="Falsifiable forecast question (min 10 chars)..."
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
            Add Forecast
          </button>
        </div>

        <div className="divide-y divide-slate-800/80 text-xs">
          {forecastsQ.data?.forecasts?.map((f) => (
            <div key={f.id} className="flex flex-wrap items-center justify-between gap-2 py-2.5">
              <div className="space-y-0.5">
                <div className="text-slate-200">{f.question_text}</div>
                <div className="text-slate-500">
                  Band: {Math.round(f.p_forecast * 100)}% · Due: {f.resolution_date}
                  {f.brier_score !== null ? ` · Brier: ${f.brier_score.toFixed(4)}` : ""}
                </div>
              </div>
              {f.outcome === null ? (
                <div className="flex gap-1.5">
                  <button
                    type="button"
                    onClick={() => resolveForecast(f.id, 1)}
                    className="rounded bg-emerald-500/20 px-2 py-1 text-emerald-300 hover:bg-emerald-500/30"
                  >
                    True
                  </button>
                  <button
                    type="button"
                    onClick={() => resolveForecast(f.id, 0)}
                    className="rounded bg-rose-500/20 px-2 py-1 text-rose-300 hover:bg-rose-500/30"
                  >
                    False
                  </button>
                </div>
              ) : (
                <span className="rounded bg-slate-800 px-2 py-0.5 text-slate-300">
                  Resolved: {f.outcome === 1 ? "True" : "False"}
                </span>
              )}
            </div>
          ))}
        </div>
      </section>

      {/* Experiments Lab */}
      <section className="rounded-xl border border-slate-800 bg-slate-900/50 p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-white">Air-Gapped Experiments Lab</h2>
          <div className="flex gap-2">
            {["embedding_recall", "repo_velocity"].map((tpl) => (
              <button
                key={tpl}
                type="button"
                disabled={runningTpl !== null}
                onClick={() => runTemplate(tpl)}
                className="rounded-lg bg-indigo-500 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-400 disabled:opacity-50"
              >
                {runningTpl === tpl ? "Running..." : `Run ${tpl}`}
              </button>
            ))}
          </div>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {expQ.data?.experiments?.map((ex) => {
            const firstSeries = ex.chart_spec?.data?.[0];
            const ys = firstSeries?.y ?? [];
            const maxY = Math.max(0.01, ...ys);
            return (
              <div
                key={ex.id}
                className="rounded-lg border border-slate-800 bg-slate-950/60 p-4 space-y-3 text-xs"
              >
                <div className="flex items-center justify-between">
                  <span className="font-medium text-slate-200">{ex.template_name}</span>
                  <span className="text-emerald-300">{ex.status}</span>
                </div>
                <div className="text-[10px] text-slate-500 break-all">
                  code_sha256: {ex.code_sha256?.slice(0, 16)} · dataset_sha256:{" "}
                  {ex.dataset_sha256?.slice(0, 16)}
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
    </div>
  );
}
