"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { nexusFetch } from "@/lib/api";
import { labelVideo } from "@/lib/labels";

interface SourcesResponse {
  sources: Array<{
    id: string;
    source_kind: string;
    title: string;
    coverage_mode: string | null;
    cluster_member_count: number;
  }>;
}

interface WatchlistsResponse {
  watchlists: Array<{
    id: string;
    source_kind: string;
    identifier: string;
    label: string;
    is_enabled: boolean;
  }>;
}

export default function FollowingPage() {
  const qc = useQueryClient();
  const [tab, setTab] = useState<"FOLLOWING" | "COLLECTED">("FOLLOWING");
  const [kind, setKind] = useState("ARXIV");
  const [identifier, setIdentifier] = useState("");
  const [label, setLabel] = useState("");

  const sourcesQuery = useQuery({
    queryKey: ["sources"],
    queryFn: () => nexusFetch<SourcesResponse>("/api/v1/sources"),
  });

  const watchlistsQuery = useQuery({
    queryKey: ["watchlists"],
    queryFn: () => nexusFetch<WatchlistsResponse>("/api/v1/watchlists"),
  });

  async function addWatchlist() {
    if (!identifier || !label) return;
    await nexusFetch("/api/v1/watchlists", {
      method: "POST",
      body: JSON.stringify({ source_kind: kind, identifier, label }),
    });
    setIdentifier("");
    setLabel("");
    await qc.invalidateQueries({ queryKey: ["watchlists"] });
  }

  async function toggleWatchlist(id: string, isEnabled: boolean) {
    await nexusFetch(`/api/v1/watchlists/${id}`, {
      method: "PATCH",
      body: JSON.stringify({ is_enabled: !isEnabled }),
    });
    await qc.invalidateQueries({ queryKey: ["watchlists"] });
  }

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-white">Following</h1>
        <p className="text-sm text-slate-400">Sites, repos &amp; channels.</p>
      </div>

      <div className="inline-flex rounded-lg border border-slate-800 bg-slate-900 p-1">
        {(
          [
            { id: "FOLLOWING", label: "What NEXUS Follows" },
            { id: "COLLECTED", label: "Recently Collected" },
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

      {tab === "FOLLOWING" ? (
        <section className="rounded-xl border border-slate-800 bg-slate-900/50 p-5 space-y-4">
          <div className="flex flex-wrap gap-2">
            <select
              value={kind}
              onChange={(e) => setKind(e.target.value)}
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200"
            >
              <option value="ARXIV">Research Topic</option>
              <option value="RSS">Blog / Feed</option>
              <option value="GITHUB">GitHub Repo</option>
              <option value="YOUTUBE">YouTube Channel</option>
            </select>
            <input
              value={identifier}
              onChange={(e) => setIdentifier(e.target.value)}
              placeholder="cs.AI, feed URL, or owner/repo"
              className="flex-1 min-w-48 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-white"
            />
            <input
              value={label}
              onChange={(e) => setLabel(e.target.value)}
              placeholder="Short name"
              className="w-40 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-white"
            />
            <button
              type="button"
              onClick={addWatchlist}
              className="rounded-lg bg-sky-500 px-3 py-1.5 text-xs font-medium text-slate-950 hover:bg-sky-400"
            >
              Follow
            </button>
          </div>
          <div className="divide-y divide-slate-800/80">
            {watchlistsQuery.data?.watchlists.map((w) => (
              <div key={w.id} className="flex items-center justify-between py-2.5 text-xs">
                <div>
                  <div className="font-medium text-slate-200">{w.label}</div>
                  <div className="text-slate-500">{w.identifier}</div>
                </div>
                <button
                  type="button"
                  onClick={() => toggleWatchlist(w.id, w.is_enabled)}
                  className={`rounded px-2.5 py-1 ${
                    w.is_enabled
                      ? "bg-emerald-500/20 text-emerald-300"
                      : "bg-slate-800 text-slate-400"
                  }`}
                >
                  {w.is_enabled ? "Active" : "Paused"}
                </button>
              </div>
            ))}
          </div>
        </section>
      ) : (
        <section className="space-y-2">
          {sourcesQuery.data?.sources?.length ? (
            sourcesQuery.data.sources.map((s) => (
              <div
                key={s.id}
                className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800 bg-slate-900/50 px-4 py-3 text-xs"
              >
                <span className="text-slate-200 font-medium">{s.title}</span>
                <div className="flex items-center gap-2">
                  {s.cluster_member_count > 1 && (
                    <span className="rounded bg-indigo-500/20 px-2 py-0.5 text-indigo-300">
                      Merged {s.cluster_member_count} duplicate articles
                    </span>
                  )}
                  <span className="rounded bg-slate-800 px-2 py-0.5 text-sky-300">
                    {labelVideo(s.coverage_mode)}
                  </span>
                </div>
              </div>
            ))
          ) : (
            <div className="rounded-xl border border-slate-800 bg-slate-900/40 p-6 text-sm text-slate-400">
              No articles collected yet.
            </div>
          )}
        </section>
      )}
    </div>
  );
}
