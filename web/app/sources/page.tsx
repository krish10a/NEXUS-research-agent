"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ExternalLink, Plus, Trash2 } from "lucide-react";
import { useState } from "react";

import { ActiveTabPill, MotionCard } from "@/components/MotionPrimitives";
import { nexusFetch } from "@/lib/api";
import { labelSourceType } from "@/lib/labels";

interface SourcesResponse {
  sources: Array<{
    id: string;
    source_kind: string;
    canonical_url: string;
    title: string;
    root_domain: string | null;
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

  async function removeWatchlist(id: string) {
    await nexusFetch(`/api/v1/watchlists/${id}`, { method: "DELETE" });
    await qc.invalidateQueries({ queryKey: ["watchlists"] });
  }

  return (
    <div className="space-y-6">
      <div>
        <h1 className="font-[family-name:var(--font-jakarta)] text-[24px] font-semibold tracking-[-0.02em] text-[#F1F5F9]">
          Following
        </h1>
        <p className="text-[14px] text-[#94A3B8]">
          Monitored websites, repositories &amp; YouTube channels.
        </p>
      </div>

      <div className="inline-flex rounded-[10px] border border-[#1F2636] bg-[#121621]/85 backdrop-blur-sm p-1">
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
            className={`relative z-0 rounded-[8px] px-3.5 py-1.5 text-[12px] font-medium transition-colors ${
              tab === t.id ? "text-[#001E2C]" : "text-[#94A3B8] hover:text-[#F1F5F9]"
            }`}
          >
            {tab === t.id && <ActiveTabPill layoutId="sources-active-tab" />}
            {t.label}
          </button>
        ))}
      </div>

      {tab === "FOLLOWING" ? (
        <section className="rounded-[12px] border border-[#1F2636] bg-[#121621] p-5 space-y-4">
          <div className="flex flex-wrap gap-2">
            <select
              value={kind}
              onChange={(e) => setKind(e.target.value)}
              className="rounded-[10px] border border-[#1F2636] bg-[#0D1017] px-2.5 py-2 text-[13px] text-[#F1F5F9]"
            >
              <option value="ARXIV">Paper</option>
              <option value="RSS">Blog</option>
              <option value="GITHUB">GitHub</option>
              <option value="YOUTUBE">YouTube</option>
            </select>
            <input
              value={identifier}
              onChange={(e) => setIdentifier(e.target.value)}
              placeholder="cs.AI, feed URL, or owner/repo"
              className="flex-1 min-w-48 rounded-[10px] border border-[#1F2636] bg-[#0D1017] px-3.5 py-2 text-[13px] text-[#F1F5F9]"
            />
            <input
              value={label}
              onChange={(e) => setLabel(e.target.value)}
              placeholder="Short name"
              className="w-40 rounded-[10px] border border-[#1F2636] bg-[#0D1017] px-3.5 py-2 text-[13px] text-[#F1F5F9]"
            />
            <button
              type="button"
              onClick={addWatchlist}
              className="inline-flex items-center gap-1.5 rounded-[10px] bg-[#38BDF8] px-3.5 py-2 text-[13px] font-semibold text-[#001E2C] hover:bg-[#5ecbff]"
            >
              <Plus className="h-3.5 w-3.5" />
              Follow
            </button>
          </div>
          <div className="divide-y divide-[#1F2636]">
            {watchlistsQuery.data?.watchlists.map((w) => (
              <div key={w.id} className="flex items-center justify-between py-3 text-[13px]">
                <div className="space-y-0.5">
                  <div className="flex items-center gap-2">
                    <span className="rounded-full bg-[#00354A] px-2.5 py-0.5 text-[10px] font-medium text-[#C4E7FF]">
                      {labelSourceType(w.source_kind)}
                    </span>
                    <span className="font-medium text-[#F1F5F9]">{w.label}</span>
                  </div>
                  <div className="font-[family-name:var(--font-jetbrains)] text-[11px] text-[#94A3B8]">
                    {w.identifier}
                  </div>
                </div>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => toggleWatchlist(w.id, w.is_enabled)}
                    className={`rounded-full px-3 py-1 text-[11px] font-medium ${
                      w.is_enabled
                        ? "bg-[#063225] text-[#A7F3D0]"
                        : "bg-[#171D2B] text-[#94A3B8]"
                    }`}
                  >
                    {w.is_enabled ? "Active" : "Paused"}
                  </button>
                  <button
                    type="button"
                    onClick={() => removeWatchlist(w.id)}
                    className="rounded-[8px] p-1.5 text-[#94A3B8] hover:bg-[#171D2B] hover:text-[#FF5449]"
                    title="Remove"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                </div>
              </div>
            ))}
          </div>
        </section>
      ) : (
        <section className="space-y-2.5">
          {sourcesQuery.data?.sources?.length ? (
            sourcesQuery.data.sources.map((s, idx) => (
              <MotionCard
                key={s.id}
                delay={Math.min(idx * 0.02, 0.16)}
                className="flex flex-wrap items-center justify-between gap-2 rounded-[12px] border border-[#1F2636] bg-[#121621]/85 backdrop-blur-sm px-4 py-3 text-[13px]"
              >
                <div className="flex items-center gap-2.5">
                  <span className="rounded-full bg-[#00354A] px-2.5 py-0.5 text-[11px] text-[#C4E7FF]">
                    {labelSourceType(s.source_kind)}
                  </span>
                  <a
                    href={s.canonical_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center gap-1 text-[#F1F5F9] hover:text-[#38BDF8] font-medium"
                  >
                    {s.title}
                    <ExternalLink className="h-3 w-3 text-[#94A3B8]" />
                  </a>
                </div>
                <div className="flex items-center gap-2 text-[#94A3B8]">
                  {s.cluster_member_count > 1 && (
                    <span className="rounded-full bg-[#00354A] px-2 py-0.5 text-[11px] text-[#C4E7FF]">
                      Merged {s.cluster_member_count} duplicates
                    </span>
                  )}
                  <span className="font-[family-name:var(--font-jetbrains)] text-[11px]">
                    {s.root_domain}
                  </span>
                </div>
              </MotionCard>
            ))
          ) : (
            <div className="rounded-[12px] border border-[#1F2636] bg-[#121621] p-6 text-[14px] text-[#94A3B8]">
              No items collected yet.
            </div>
          )}
        </section>
      )}
    </div>
  );
}
