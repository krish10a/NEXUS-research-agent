"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { AlertTriangle, ArrowRight, HelpCircle } from "lucide-react";

import { nexusFetch } from "@/lib/api";

interface BriefingResponse {
  briefing: {
    run_id: string | null;
    content: { report_markdown?: string };
    created_at: string | null;
  } | null;
  disputed_claims: Array<{
    id: string;
    statement: string;
    contradiction_count: number;
  }>;
  open_questions: Array<{
    id: string;
    question_text: string;
  }>;
}

export default function TodayPage() {
  const { data, isLoading } = useQuery({
    queryKey: ["briefings", "latest"],
    queryFn: () => nexusFetch<BriefingResponse>("/api/v1/briefings/latest"),
  });

  const updatedLabel = data?.briefing?.created_at
    ? new Date(data.briefing.created_at).toLocaleString()
    : null;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold text-white">Today</h1>
          <p className="text-sm text-slate-400">Daily AI &amp; tech brief.</p>
        </div>
        <Link
          href="/investigate"
          className="inline-flex items-center gap-2 rounded-lg bg-sky-500 px-4 py-2 text-sm font-medium text-slate-950 hover:bg-sky-400"
        >
          Ask a Question
          <ArrowRight className="h-4 w-4" />
        </Link>
      </div>

      {isLoading && (
        <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-6 text-sm text-slate-400">
          Loading today&apos;s brief...
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        <section className="lg:col-span-2 rounded-xl border border-slate-800 bg-slate-900/50 p-6 space-y-3">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-slate-200">Latest Brief</h2>
            {updatedLabel && (
              <span className="text-xs text-slate-500">Updated {updatedLabel}</span>
            )}
          </div>
          {data?.briefing?.content?.report_markdown ? (
            <pre className="whitespace-pre-wrap font-sans text-sm text-slate-200 leading-relaxed">
              {data.briefing.content.report_markdown}
            </pre>
          ) : (
            <p className="text-sm text-slate-400">
              No brief yet. Your next automatic update will bring in fresh AI &amp; tech news.
            </p>
          )}
        </section>

        <div className="space-y-4">
          <section className="rounded-xl border border-slate-800 bg-slate-900/50 p-5">
            <h2 className="flex items-center gap-2 text-sm font-semibold text-amber-300 mb-3">
              <AlertTriangle className="h-4 w-4" />
              Conflicting Reports
            </h2>
            <div className="space-y-2">
              {data?.disputed_claims?.length ? (
                data.disputed_claims.map((c) => (
                  <div
                    key={c.id}
                    className="rounded-lg border border-amber-500/20 bg-amber-500/5 p-3 text-xs text-slate-200"
                  >
                    {c.statement}
                  </div>
                ))
              ) : (
                <p className="text-xs text-slate-500">Nothing conflicting right now.</p>
              )}
            </div>
          </section>

          <section className="rounded-xl border border-slate-800 bg-slate-900/50 p-5">
            <h2 className="flex items-center gap-2 text-sm font-semibold text-sky-300 mb-3">
              <HelpCircle className="h-4 w-4" />
              Open Questions
            </h2>
            <div className="space-y-2">
              {data?.open_questions?.length ? (
                data.open_questions.map((q) => (
                  <div
                    key={q.id}
                    className="rounded-lg border border-slate-800 bg-slate-950/50 p-3 text-xs text-slate-300"
                  >
                    {q.question_text}
                  </div>
                ))
              ) : (
                <p className="text-xs text-slate-500">No open questions right now.</p>
              )}
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}
