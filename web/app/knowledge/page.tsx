"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { nexusFetch } from "@/lib/api";
import { labelTrust } from "@/lib/labels";

interface ClaimsResponse {
  claims: Array<{
    id: string;
    statement: string;
    epistemic_status: string;
    indep_cluster_count: number;
    subject_entity_id: string | null;
  }>;
}

interface GraphResponse {
  nodes: Array<{ id: string; name: string }>;
  edges: Array<{ id: string; source: string; target: string }>;
}

const FILTERS = [
  { value: "", label: "All" },
  { value: "INDEPENDENTLY_CORROBORATED", label: "Confirmed (2+ Sources)" },
  { value: "REPRODUCED_EMPIRICALLY", label: "Tested & Verified" },
  { value: "DISPUTED", label: "Conflicting Reports" },
  { value: "SOURCE_ATTRIBUTED", label: "Single Source" },
];

export default function LibraryPage() {
  const [statusFilter, setStatusFilter] = useState("");
  const [asOfDate, setAsOfDate] = useState("");
  const [selectedEntityId, setSelectedEntityId] = useState<string | null>(null);

  const params = new URLSearchParams();
  if (statusFilter) params.set("status", statusFilter);
  if (asOfDate) params.set("as_of", `${asOfDate}T23:59:59Z`);

  const claimsQuery = useQuery({
    queryKey: ["claims", statusFilter, asOfDate],
    queryFn: () => nexusFetch<ClaimsResponse>(`/api/v1/claims?${params.toString()}`),
  });

  const graphQuery = useQuery({
    queryKey: ["graph", selectedEntityId],
    queryFn: () =>
      nexusFetch<GraphResponse>(`/api/v1/graph/neighbors?entity_id=${selectedEntityId}&depth=2`),
    enabled: Boolean(selectedEntityId),
  });

  const claims = claimsQuery.data?.claims ?? [];

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-white">Library</h1>
        <p className="text-sm text-slate-400">Verified facts &amp; history.</p>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap gap-1.5">
          {FILTERS.map((f) => (
            <button
              key={f.value}
              type="button"
              onClick={() => setStatusFilter(f.value)}
              className={`rounded-full px-3 py-1 text-xs transition ${
                statusFilter === f.value
                  ? "bg-sky-500 text-slate-950 font-medium"
                  : "border border-slate-700 bg-slate-900 text-slate-300 hover:text-white"
              }`}
            >
              {f.label}
            </button>
          ))}
        </div>

        <label className="flex items-center gap-2 text-xs text-slate-400">
          <span>Time Machine</span>
          <input
            type="date"
            value={asOfDate}
            onChange={(e) => setAsOfDate(e.target.value)}
            className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1 text-slate-200"
          />
        </label>
      </div>

      <div className="space-y-2">
        {claims.length ? (
          claims.map((c) => (
            <div
              key={c.id}
              className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-slate-900/50 p-4 text-sm"
            >
              <div className="space-y-1 max-w-2xl">
                <span className="inline-block rounded bg-slate-800 px-2 py-0.5 text-[11px] text-sky-300">
                  {labelTrust(c.epistemic_status)}
                </span>
                <p className="text-slate-200">{c.statement}</p>
              </div>
              {c.subject_entity_id && (
                <button
                  type="button"
                  onClick={() =>
                    setSelectedEntityId(
                      selectedEntityId === c.subject_entity_id ? null : c.subject_entity_id
                    )
                  }
                  className="text-xs text-sky-400 hover:underline"
                >
                  {selectedEntityId === c.subject_entity_id ? "Hide Connections" : "Show Connections"}
                </button>
              )}
            </div>
          ))
        ) : (
          <div className="rounded-xl border border-slate-800 bg-slate-900/40 p-6 text-sm text-slate-400">
            No facts saved yet.
          </div>
        )}
      </div>

      {graphQuery.data && selectedEntityId && (
        <section className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
          <h2 className="text-sm font-semibold text-slate-200 mb-3">Connected Topics</h2>
          <svg viewBox="0 0 600 200" className="w-full h-48 rounded-lg bg-slate-950/70">
            {graphQuery.data.edges.map((e, i) => {
              const sIdx = graphQuery.data.nodes.findIndex((n) => n.id === e.source);
              const tIdx = graphQuery.data.nodes.findIndex((n) => n.id === e.target);
              const sx = 80 + ((sIdx * 130) % 440);
              const sy = 55 + ((sIdx * 50) % 100);
              const tx = 80 + ((tIdx * 130) % 440);
              const ty = 55 + ((tIdx * 50) % 100);
              return (
                <line
                  key={e.id || i}
                  x1={sx}
                  y1={sy}
                  x2={tx}
                  y2={ty}
                  stroke="#38bdf8"
                  strokeOpacity="0.4"
                />
              );
            })}
            {graphQuery.data.nodes.map((n, i) => {
              const x = 80 + ((i * 130) % 440);
              const y = 55 + ((i * 50) % 100);
              return (
                <g key={n.id}>
                  <circle cx={x} cy={y} r="9" fill="#0ea5e9" />
                  <text x={x + 13} y={y + 4} fill="#e2e8f0" fontSize="11">
                    {n.name.slice(0, 20)}
                  </text>
                </g>
              );
            })}
          </svg>
        </section>
      )}
    </div>
  );
}
