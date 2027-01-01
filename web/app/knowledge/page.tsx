"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { nexusFetch } from "@/lib/api";

interface ClaimsResponse {
  claims: Array<{
    id: string;
    statement: string;
    epistemic_status: string;
    extracted_by_family: string;
    audited_by_family: string | null;
    indep_cluster_count: number;
    contradiction_count: number;
    recorded_at: string | null;
    subject_entity_id: string | null;
  }>;
}

interface GraphResponse {
  nodes: Array<{ id: string; name: string; entity_type: string }>;
  edges: Array<{ id: string; source: string; target: string; rel_type: string }>;
}

export default function KnowledgePage() {
  const [statusFilter, setStatusFilter] = useState("");
  const [asOfDate, setAsOfDate] = useState("");
  const [selectedEntityId, setSelectedEntityId] = useState<string | null>(null);

  const queryParams = new URLSearchParams();
  if (statusFilter) queryParams.set("status", statusFilter);
  if (asOfDate) queryParams.set("as_of", `${asOfDate}T23:59:59Z`);

  const claimsQuery = useQuery({
    queryKey: ["claims", statusFilter, asOfDate],
    queryFn: () => nexusFetch<ClaimsResponse>(`/api/v1/claims?${queryParams.toString()}`),
  });

  const graphQuery = useQuery({
    queryKey: ["graph", selectedEntityId],
    queryFn: () =>
      nexusFetch<GraphResponse>(`/api/v1/graph/neighbors?entity_id=${selectedEntityId}&depth=2`),
    enabled: Boolean(selectedEntityId),
  });

  const claims = claimsQuery.data?.claims ?? [];
  const disputed = claims.filter((c) => c.epistemic_status === "DISPUTED");

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-white">World Memory</h1>
        <p className="text-sm text-slate-400">
          Bi-temporal claim ledger with cross-family audit trails and 2-hop graph viewer.
        </p>
      </div>

      <div className="flex flex-wrap gap-3 items-center rounded-xl border border-slate-800 bg-slate-900/50 p-4 text-sm">
        <select
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
          className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-slate-200"
        >
          <option value="">All epistemic statuses</option>
          <option value="SOURCE_ATTRIBUTED">SOURCE_ATTRIBUTED</option>
          <option value="INDEPENDENTLY_CORROBORATED">INDEPENDENTLY_CORROBORATED</option>
          <option value="DISPUTED">DISPUTED</option>
          <option value="REPRODUCED_EMPIRICALLY">REPRODUCED_EMPIRICALLY</option>
          <option value="SUPERSEDED">SUPERSEDED</option>
        </select>

        <label className="flex items-center gap-2 text-xs text-slate-400">
          <span>As-of date</span>
          <input
            type="date"
            value={asOfDate}
            onChange={(e) => setAsOfDate(e.target.value)}
            className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-slate-200"
          />
        </label>
      </div>

      {disputed.length > 0 && (
        <section className="rounded-xl border border-amber-500/30 bg-amber-500/5 p-4 space-y-2">
          <h2 className="text-sm font-semibold text-amber-300">Disputed Claims</h2>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            {disputed.map((d) => (
              <div
                key={d.id}
                className="rounded-lg border border-amber-500/20 bg-slate-950/60 p-3 text-xs text-slate-200"
              >
                {d.statement}
              </div>
            ))}
          </div>
        </section>
      )}

      <div className="overflow-x-auto rounded-xl border border-slate-800 bg-slate-900/50">
        <table className="w-full text-left text-xs">
          <thead className="border-b border-slate-800 text-slate-400">
            <tr>
              <th className="px-4 py-3">Statement</th>
              <th className="px-4 py-3">Status</th>
              <th className="px-4 py-3">Extracted / Audited</th>
              <th className="px-4 py-3">Clusters</th>
              <th className="px-4 py-3">Graph</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800/80">
            {claims.map((c) => (
              <tr key={c.id} className="hover:bg-slate-800/30">
                <td className="px-4 py-3 text-slate-200 max-w-md">{c.statement}</td>
                <td className="px-4 py-3">
                  <span className="rounded bg-slate-800 px-2 py-0.5 text-sky-300">
                    {c.epistemic_status}
                  </span>
                </td>
                <td className="px-4 py-3 text-slate-400">
                  {c.extracted_by_family} / {c.audited_by_family ?? "pending"}
                </td>
                <td className="px-4 py-3 text-slate-300">{c.indep_cluster_count}</td>
                <td className="px-4 py-3">
                  {c.subject_entity_id ? (
                    <button
                      type="button"
                      onClick={() => setSelectedEntityId(c.subject_entity_id)}
                      className="text-sky-400 hover:underline"
                    >
                      View 2-hop
                    </button>
                  ) : (
                    <span className="text-slate-600">—</span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {graphQuery.data && (
        <section className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
          <h2 className="text-sm font-semibold text-slate-200 mb-3">
            2-Hop Entity Neighborhood ({graphQuery.data.nodes.length} nodes,{" "}
            {graphQuery.data.edges.length} edges)
          </h2>
          <svg viewBox="0 0 600 220" className="w-full h-56 rounded-lg bg-slate-950/70">
            {graphQuery.data.edges.map((e, i) => {
              const sIdx = graphQuery.data.nodes.findIndex((n) => n.id === e.source);
              const tIdx = graphQuery.data.nodes.findIndex((n) => n.id === e.target);
              const sx = 80 + ((sIdx * 130) % 440);
              const sy = 60 + ((sIdx * 55) % 120);
              const tx = 80 + ((tIdx * 130) % 440);
              const ty = 60 + ((tIdx * 55) % 120);
              return (
                <g key={e.id || i}>
                  <line x1={sx} y1={sy} x2={tx} y2={ty} stroke="#38bdf8" strokeOpacity="0.4" />
                </g>
              );
            })}
            {graphQuery.data.nodes.map((n, i) => {
              const x = 80 + ((i * 130) % 440);
              const y = 60 + ((i * 55) % 120);
              return (
                <g key={n.id}>
                  <circle cx={x} cy={y} r="10" fill="#0ea5e9" />
                  <text x={x + 14} y={y + 4} fill="#e2e8f0" fontSize="11">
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
