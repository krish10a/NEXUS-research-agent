"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Search, ShieldAlert, Video } from "lucide-react";

import { nexusFetch } from "@/lib/api";
import { useAdaptivePoll } from "@/lib/useAdaptivePoll";

type ResearchMode = "FAST" | "DEEP" | "VIDEO";

interface FastResult {
  query: string;
  chunks: Array<{
    chunk_id: string;
    source_id: string;
    text_content: string;
    section_path: string;
    rrf_score: number;
    rerank_score: number | null;
  }>;
  claims: Array<{
    id: string;
    statement: string;
    epistemic_status: string;
    indep_cluster_count: number;
  }>;
}

interface RunDetail {
  run: { id: string; status: string; query_text: string };
  tasks: Array<{
    id: string;
    task_key: string;
    task_class: string;
    status: string;
    wait_reason: string | null;
  }>;
  report_markdown: string | null;
}

export default function InvestigatePage() {
  const [mode, setMode] = useState<ResearchMode>("FAST");
  const [query, setQuery] = useState("");
  const [videoUrls, setVideoUrls] = useState("");
  const [activeRunId, setActiveRunId] = useState<string | null>(null);
  const [fastResult, setFastResult] = useState<FastResult | null>(null);
  const [selectedClaim, setSelectedClaim] = useState<FastResult["claims"][number] | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const pollMode = activeRunId ? "RUNNING" : "IDLE";
  const refetchInterval = useAdaptivePoll(pollMode);

  const runQuery = useQuery({
    queryKey: ["run", activeRunId],
    queryFn: () => nexusFetch<RunDetail>(`/api/v1/runs/${activeRunId}`),
    enabled: Boolean(activeRunId),
    refetchInterval: (q) => {
      const status = q.state.data?.run?.status;
      if (status && ["COMPLETED", "PARTIAL", "FAILED", "CANCELLED"].includes(status)) {
        return false;
      }
      return refetchInterval;
    },
  });

  async function handleSubmit() {
    setSubmitting(true);
    try {
      if (mode === "FAST") {
        const res = await nexusFetch<FastResult>("/api/v1/query/fast", {
          method: "POST",
          body: JSON.stringify({ query, top_k: 8, rerank: true }),
        });
        setFastResult(res);
      } else if (mode === "DEEP") {
        const res = await nexusFetch<{ run_id: string }>("/api/v1/runs", {
          method: "POST",
          body: JSON.stringify({ mode: "INVESTIGATE", query_text: query }),
        });
        setActiveRunId(res.run_id);
      } else {
        const urls = videoUrls
          .split("\n")
          .map((u) => u.trim())
          .filter(Boolean);
        const res = await nexusFetch<{ run_id: string }>("/api/v1/videos/compare", {
          method: "POST",
          body: JSON.stringify({ urls, query_text: query || "Multi-video comparison" }),
        });
        setActiveRunId(res.run_id);
      }
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-white">Research Lab</h1>
        <p className="text-sm text-slate-400">
          Switch between instant hybrid lookup, bounded deep investigation, and video compare.
        </p>
      </div>

      <div className="inline-flex rounded-lg border border-slate-800 bg-slate-900 p-1">
        {(
          [
            { id: "FAST", label: "Fast-Path KB Lookup" },
            { id: "DEEP", label: "Deep Investigate" },
            { id: "VIDEO", label: "Video Compare" },
          ] as const
        ).map((tab) => (
          <button
            key={tab.id}
            type="button"
            onClick={() => setMode(tab.id)}
            className={`rounded-md px-3 py-1.5 text-xs font-medium transition ${
              mode === tab.id ? "bg-sky-500 text-slate-950" : "text-slate-300 hover:text-white"
            }`}
          >
            {tab.label}
          </button>
        ))}
      </div>

      <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4 space-y-3">
        <div className="flex gap-3">
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Ask a research question..."
            className="flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
          />
          <button
            type="button"
            disabled={submitting || (!query && mode !== "VIDEO")}
            onClick={handleSubmit}
            className="inline-flex items-center gap-2 rounded-lg bg-sky-500 px-4 py-2 text-sm font-medium text-slate-950 hover:bg-sky-400 disabled:opacity-50"
          >
            {mode === "VIDEO" ? <Video className="h-4 w-4" /> : <Search className="h-4 w-4" />}
            Run
          </button>
        </div>

        {mode === "VIDEO" && (
          <textarea
            value={videoUrls}
            onChange={(e) => setVideoUrls(e.target.value)}
            rows={4}
            placeholder="Paste one public YouTube URL per line..."
            className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-200 placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
          />
        )}
      </div>

      {mode === "FAST" && fastResult && (
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
          <div className="lg:col-span-2 space-y-3">
            <h2 className="text-sm font-semibold text-slate-300">Ranked Evidence Chunks</h2>
            {fastResult.chunks.map((ch) => (
              <div
                key={ch.chunk_id}
                className="rounded-lg border border-slate-800 bg-slate-900/60 p-4 text-sm text-slate-200"
              >
                <div className="mb-1 flex items-center justify-between text-xs text-slate-400">
                  <span>{ch.section_path || "Root section"}</span>
                  <span>
                    RRF {ch.rrf_score.toFixed(4)}
                    {ch.rerank_score !== null ? ` · Rerank ${ch.rerank_score.toFixed(2)}` : ""}
                  </span>
                </div>
                <p>{ch.text_content}</p>
              </div>
            ))}
          </div>

          <div className="space-y-3">
            <h2 className="text-sm font-semibold text-slate-300">Matched Claims</h2>
            {fastResult.claims.map((cl) => (
              <button
                key={cl.id}
                type="button"
                onClick={() => setSelectedClaim(cl)}
                className="w-full text-left rounded-lg border border-slate-800 bg-slate-900/60 p-3 hover:border-sky-500/50"
              >
                <div className="text-xs font-medium text-sky-300">{cl.epistemic_status}</div>
                <div className="mt-1 text-xs text-slate-200">{cl.statement}</div>
              </button>
            ))}

            {selectedClaim && (
              <div className="rounded-xl border border-sky-500/40 bg-sky-500/10 p-4 text-xs space-y-1">
                <div className="flex items-center gap-1.5 font-semibold text-sky-300">
                  <ShieldAlert className="h-4 w-4" />
                  Citation Drawer
                </div>
                <div className="text-slate-200">{selectedClaim.statement}</div>
                <div className="text-slate-400">
                  Claim ID: <code>{selectedClaim.id}</code>
                </div>
                <div className="text-slate-400">
                  Independent clusters: {selectedClaim.indep_cluster_count}
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      {runQuery.data && (
        <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-5 space-y-4">
          <div className="flex items-center justify-between">
            <div className="text-sm font-medium text-white">
              Run <code>{runQuery.data.run.id.slice(0, 8)}</code>
            </div>
            <span className="rounded-full border border-slate-700 bg-slate-800 px-2.5 py-0.5 text-xs text-slate-200">
              {runQuery.data.run.status}
            </span>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
            {runQuery.data.tasks.map((t) => (
              <div
                key={t.id}
                className="flex items-center justify-between rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2 text-xs"
              >
                <span className="text-slate-200">
                  {t.task_key} <span className="text-slate-500">({t.task_class})</span>
                </span>
                <div className="flex items-center gap-2">
                  {t.wait_reason && (
                    <span className="rounded bg-amber-500/20 px-1.5 py-0.5 text-[10px] text-amber-300">
                      {t.wait_reason}
                    </span>
                  )}
                  <span className="text-sky-300">{t.status}</span>
                </div>
              </div>
            ))}
          </div>

          {runQuery.data.report_markdown && (
            <pre className="whitespace-pre-wrap rounded-lg border border-slate-800 bg-slate-950/60 p-4 font-sans text-sm text-slate-200">
              {runQuery.data.report_markdown}
            </pre>
          )}
        </div>
      )}
    </div>
  );
}
