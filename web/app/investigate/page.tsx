"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Search, Video } from "lucide-react";

import { nexusFetch } from "@/lib/api";
import { labelStatus, labelTrust } from "@/lib/labels";
import { useAdaptivePoll } from "@/lib/useAdaptivePoll";

type ResearchMode = "FAST" | "DEEP" | "VIDEO";

interface FastResult {
  query: string;
  chunks: Array<{
    chunk_id: string;
    text_content: string;
    section_path: string;
  }>;
  claims: Array<{
    id: string;
    statement: string;
    epistemic_status: string;
    indep_cluster_count: number;
  }>;
}

interface RunDetail {
  run: { id: string; status: string };
  tasks: Array<{
    id: string;
    task_key: string;
    status: string;
    wait_reason: string | null;
  }>;
  report_markdown: string | null;
}

const STEPS = ["Planning", "Reading", "Fact-Checking", "Writing"];

export default function InvestigatePage() {
  const [mode, setMode] = useState<ResearchMode>("FAST");
  const [query, setQuery] = useState("");
  const [videoUrls, setVideoUrls] = useState("");
  const [activeRunId, setActiveRunId] = useState<string | null>(null);
  const [fastResult, setFastResult] = useState<FastResult | null>(null);
  const [selectedClaim, setSelectedClaim] = useState<FastResult["claims"][number] | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const refetchInterval = useAdaptivePoll(activeRunId ? "RUNNING" : "IDLE");

  const runQuery = useQuery({
    queryKey: ["run", activeRunId],
    queryFn: () => nexusFetch<RunDetail>(`/api/v1/runs/${activeRunId}`),
    enabled: Boolean(activeRunId),
    refetchInterval: (q) => {
      const st = q.state.data?.run?.status;
      if (st && ["COMPLETED", "PARTIAL", "FAILED", "CANCELLED"].includes(st)) return false;
      return refetchInterval;
    },
  });

  async function handleSubmit() {
    setSubmitting(true);
    try {
      if (mode === "FAST") {
        setFastResult(
          await nexusFetch<FastResult>("/api/v1/query/fast", {
            method: "POST",
            body: JSON.stringify({ query, top_k: 8, rerank: true }),
          })
        );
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
          body: JSON.stringify({ urls, query_text: query || "Video comparison" }),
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
        <h1 className="text-2xl font-semibold text-white">Ask &amp; Research</h1>
        <p className="text-sm text-slate-400">
          Quick search, deep research, or compare videos.
        </p>
      </div>

      <div className="inline-flex rounded-lg border border-slate-800 bg-slate-900 p-1">
        {(
          [
            { id: "FAST", label: "Quick Search" },
            { id: "DEEP", label: "Deep Research" },
            { id: "VIDEO", label: "Compare Videos" },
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
            placeholder="Ask a question about AI or tech..."
            className="flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
          />
          <button
            type="button"
            disabled={submitting || (!query && mode !== "VIDEO")}
            onClick={handleSubmit}
            className="inline-flex items-center gap-2 rounded-lg bg-sky-500 px-4 py-2 text-sm font-medium text-slate-950 hover:bg-sky-400 disabled:opacity-50"
          >
            {mode === "VIDEO" ? <Video className="h-4 w-4" /> : <Search className="h-4 w-4" />}
            Go
          </button>
        </div>

        {mode === "VIDEO" && (
          <textarea
            value={videoUrls}
            onChange={(e) => setVideoUrls(e.target.value)}
            rows={3}
            placeholder="Paste one public YouTube link per line..."
            className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-200 placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
          />
        )}
      </div>

      {mode === "FAST" && fastResult && (
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
          <div className="lg:col-span-2 space-y-3">
            <h2 className="text-sm font-semibold text-slate-300">Matching Excerpts</h2>
            {fastResult.chunks.map((ch) => (
              <div
                key={ch.chunk_id}
                className="rounded-lg border border-slate-800 bg-slate-900/60 p-4 text-sm text-slate-200"
              >
                {ch.section_path && (
                  <div className="mb-1 text-xs text-slate-500">{ch.section_path}</div>
                )}
                <p>{ch.text_content}</p>
              </div>
            ))}
          </div>

          <div className="space-y-3">
            <h2 className="text-sm font-semibold text-slate-300">Key Findings</h2>
            {fastResult.claims.map((cl) => (
              <button
                key={cl.id}
                type="button"
                onClick={() => setSelectedClaim(cl)}
                className="w-full text-left rounded-lg border border-slate-800 bg-slate-900/60 p-3 hover:border-sky-500/50"
              >
                <div className="text-xs font-medium text-sky-300">
                  {labelTrust(cl.epistemic_status)}
                </div>
                <div className="mt-1 text-xs text-slate-200">{cl.statement}</div>
              </button>
            ))}

            {selectedClaim && (
              <div className="rounded-xl border border-sky-500/40 bg-sky-500/10 p-4 text-xs space-y-1">
                <div className="font-semibold text-sky-300">Proof &amp; Details</div>
                <div className="text-slate-200">{selectedClaim.statement}</div>
                <div className="text-slate-400">
                  Confirmed by {selectedClaim.indep_cluster_count} independent source(s).
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      {runQuery.data && (
        <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-5 space-y-4">
          <div className="flex items-center justify-between">
            <span className="text-sm font-medium text-white">Research Progress</span>
            <span className="rounded-full border border-slate-700 bg-slate-800 px-2.5 py-0.5 text-xs text-slate-200">
              {labelStatus(runQuery.data.run.status)}
            </span>
          </div>

          <div className="grid grid-cols-4 gap-2 text-center text-xs">
            {STEPS.map((step) => (
              <div
                key={step}
                className="rounded-lg border border-slate-800 bg-slate-950/60 py-2 text-slate-300"
              >
                {step}
              </div>
            ))}
          </div>

          {runQuery.data.report_markdown && (
            <pre className="whitespace-pre-wrap rounded-lg border border-slate-800 bg-slate-950/60 p-4 font-sans text-sm text-slate-200">
              {runQuery.data.report_markdown}
            </pre>
          )}

          <details className="text-xs text-slate-400">
            <summary className="cursor-pointer hover:text-slate-200">View Proof &amp; Details</summary>
            <div className="mt-2 space-y-1">
              {runQuery.data.tasks.map((t) => (
                <div key={t.id} className="flex justify-between rounded bg-slate-950/60 px-3 py-1.5">
                  <span>{t.task_key}</span>
                  <span>
                    {labelStatus(t.status)}
                    {t.wait_reason ? ` · ${t.wait_reason}` : ""}
                  </span>
                </div>
              ))}
            </div>
          </details>
        </div>
      )}
    </div>
  );
}
