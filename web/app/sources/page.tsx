"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { nexusFetch } from "@/lib/api";

interface SourcesResponse {
  sources: Array<{
    id: string;
    source_kind: string;
    canonical_url: string;
    title: string;
    root_domain: string | null;
    coverage_mode: string | null;
    cluster_member_count: number;
    injection_suspected: boolean;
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

export default function SourcesPage() {
  const qc = useQueryClient();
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
        <h1 className="text-2xl font-semibold text-white">Sources & Watchlists</h1>
        <p className="text-sm text-slate-400">
          Collapsed syndication clusters, multimodal coverage honesty badges, and watchlist feeds.
        </p>
      </div>

      <section className="rounded-xl border border-slate-800 bg-slate-900/50 p-5 space-y-3">
        <h2 className="text-sm font-semibold text-slate-200">Watchlists</h2>
        <div className="flex flex-wrap gap-2">
          <select
            value={kind}
            onChange={(e) => setKind(e.target.value)}
            className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200"
          >
            <option value="ARXIV">ARXIV</option>
            <option value="RSS">RSS</option>
            <option value="GITHUB">GITHUB</option>
            <option value="YOUTUBE">YOUTUBE</option>
          </select>
          <input
            value={identifier}
            onChange={(e) => setIdentifier(e.target.value)}
            placeholder="cs.AI / feed URL / owner/repo"
            className="flex-1 min-w-48 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-white"
          />
          <input
            value={label}
            onChange={(e) => setLabel(e.target.value)}
            placeholder="Label"
            className="w-40 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-white"
          />
          <button
            type="button"
            onClick={addWatchlist}
            className="rounded-lg bg-sky-500 px-3 py-1.5 text-xs font-medium text-slate-950 hover:bg-sky-400"
          >
            Add
          </button>
        </div>
        <div className="divide-y divide-slate-800/80">
          {watchlistsQuery.data?.watchlists.map((w) => (
            <div key={w.id} className="flex items-center justify-between py-2 text-xs">
              <div>
                <span className="font-medium text-slate-200">{w.label}</span>{" "}
                <span className="text-slate-500">
                  ({w.source_kind}: {w.identifier})
                </span>
              </div>
              <button
                type="button"
                onClick={() => toggleWatchlist(w.id, w.is_enabled)}
                className={`rounded px-2 py-0.5 ${
                  w.is_enabled
                    ? "bg-emerald-500/20 text-emerald-300"
                    : "bg-slate-800 text-slate-400"
                }`}
              >
                {w.is_enabled ? "Enabled" : "Paused"}
              </button>
            </div>
          ))}
        </div>
      </section>

      <section className="rounded-xl border border-slate-800 bg-slate-900/50 overflow-hidden">
        <table className="w-full text-left text-xs">
          <thead className="border-b border-slate-800 text-slate-400">
            <tr>
              <th className="px-4 py-3">Title</th>
              <th className="px-4 py-3">Type</th>
              <th className="px-4 py-3">Syndication Cluster</th>
              <th className="px-4 py-3">Coverage Mode</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800/80">
            {sourcesQuery.data?.sources.map((s) => (
              <tr key={s.id} className="hover:bg-slate-800/30">
                <td className="px-4 py-3 text-slate-200">{s.title}</td>
                <td className="px-4 py-3 text-slate-400">{s.source_kind}</td>
                <td className="px-4 py-3">
                  {s.cluster_member_count > 1 ? (
                    <span className="rounded bg-indigo-500/20 px-2 py-0.5 text-indigo-300">
                      1 primary + {s.cluster_member_count - 1} derivatives
                    </span>
                  ) : (
                    <span className="text-slate-500">Unique</span>
                  )}
                </td>
                <td className="px-4 py-3 text-sky-300">{s.coverage_mode ?? "TEXT"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </div>
  );
}
