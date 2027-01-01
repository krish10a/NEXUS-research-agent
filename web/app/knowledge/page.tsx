"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { MotionCard } from "@/components/MotionPrimitives";
import { nexusFetch } from "@/lib/api";
import { labelTrust } from "@/lib/labels";

interface ClaimsResponse {
  claims: Array<{
    id: string;
    statement: string;
    epistemic_status: string;
    indep_cluster_count: number;
  }>;
}

const FILTERS = [
  { value: "", label: "All" },
  { value: "INDEPENDENTLY_CORROBORATED", label: "Confirmed" },
  { value: "DISPUTED", label: "Conflicting" },
  { value: "SOURCE_ATTRIBUTED", label: "Single Source" },
];

const PAGE_SIZE = 15;

export default function LibraryPage() {
  const [statusFilter, setStatusFilter] = useState("");
  const [search, setSearch] = useState("");
  const [asOfDate, setAsOfDate] = useState("");
  const [page, setPage] = useState(1);

  const params = new URLSearchParams();
  if (statusFilter) params.set("status", statusFilter);
  if (asOfDate) params.set("as_of", `${asOfDate}T23:59:59Z`);

  const claimsQuery = useQuery({
    queryKey: ["claims", statusFilter, asOfDate],
    queryFn: () => nexusFetch<ClaimsResponse>(`/api/v1/claims?${params.toString()}`),
  });

  const filtered = (claimsQuery.data?.claims ?? []).filter((c) =>
    search.trim() ? c.statement.toLowerCase().includes(search.toLowerCase()) : true
  );
  const totalPages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  const safePage = Math.min(page, totalPages);
  const pageItems = filtered.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE);

  return (
    <div className="space-y-6">
      <div>
        <h1 className="font-[family-name:var(--font-jakarta)] text-[24px] font-semibold tracking-[-0.02em] text-[#F1F5F9]">
          Library
        </h1>
        <p className="text-[14px] text-[#94A3B8]">Verified facts, citations &amp; history.</p>
      </div>

      <div className="flex flex-wrap items-center gap-3">
        <input
          value={search}
          onChange={(e) => {
            setSearch(e.target.value);
            setPage(1);
          }}
          placeholder="Search saved facts..."
          className="flex-1 min-w-48 rounded-[10px] border border-[#1F2636] bg-[#121621] px-3.5 py-2 text-[13px] text-[#F1F5F9] placeholder:text-[#94A3B8]/70 focus:border-[#38BDF8] focus:outline-none"
        />
        <div className="flex flex-wrap gap-1.5">
          {FILTERS.map((f) => (
            <button
              key={f.value}
              type="button"
              onClick={() => {
                setStatusFilter(f.value);
                setPage(1);
              }}
              className={`rounded-full px-3.5 py-1.5 text-[12px] font-medium transition-colors ${
                statusFilter === f.value
                  ? "bg-[#38BDF8] text-[#001E2C]"
                  : "border border-[#1F2636] bg-[#121621] text-[#94A3B8] hover:text-[#F1F5F9]"
              }`}
            >
              {f.label}
            </button>
          ))}
        </div>
        <label className="flex items-center gap-2 text-[12px] text-[#94A3B8]">
          <span>Time Machine</span>
          <input
            type="date"
            value={asOfDate}
            onChange={(e) => setAsOfDate(e.target.value)}
            className="rounded-[10px] border border-[#1F2636] bg-[#121621] px-2.5 py-1.5 text-[#F1F5F9]"
          />
        </label>
      </div>

      <div className="space-y-2.5">
        {pageItems.length ? (
          pageItems.map((c, idx) => (
            <MotionCard
              key={c.id}
              delay={Math.min(idx * 0.025, 0.2)}
              className="rounded-[12px] border border-[#1F2636] bg-[#121621]/85 backdrop-blur-sm p-4 space-y-2 hover:bg-[#171D2B] transition-colors"
            >
              <div className="flex items-center gap-2">
                <span
                  className={`inline-block rounded-full px-2.5 py-0.5 text-[11px] font-medium ${
                    c.epistemic_status === "DISPUTED"
                      ? "bg-[#472A00] text-[#FFDDB8]"
                      : c.epistemic_status === "INDEPENDENTLY_CORROBORATED"
                        ? "bg-[#063225] text-[#A7F3D0]"
                        : "bg-[#00354A] text-[#C4E7FF]"
                  }`}
                >
                  {labelTrust(c.epistemic_status)}
                </span>
                <span className="font-[family-name:var(--font-jetbrains)] text-[11px] text-[#94A3B8]">
                  {c.indep_cluster_count} cluster{c.indep_cluster_count === 1 ? "" : "s"}
                </span>
              </div>
              <p className="text-[14px] leading-relaxed text-[#F1F5F9]">{c.statement}</p>
            </MotionCard>
          ))
        ) : (
          <div className="rounded-[12px] border border-[#1F2636] bg-[#121621] p-6 text-[14px] text-[#94A3B8]">
            No matching facts saved yet.
          </div>
        )}
      </div>

      {filtered.length > PAGE_SIZE && (
        <div className="flex items-center justify-between text-[12px] text-[#94A3B8]">
          <span>
            Page {safePage} of {totalPages} ({filtered.length} facts)
          </span>
          <div className="flex gap-2">
            <button
              type="button"
              disabled={safePage <= 1}
              onClick={() => setPage((p) => Math.max(1, p - 1))}
              className="rounded-[8px] border border-[#1F2636] bg-[#121621] px-3 py-1 disabled:opacity-40"
            >
              Prev
            </button>
            <button
              type="button"
              disabled={safePage >= totalPages}
              onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
              className="rounded-[8px] border border-[#1F2636] bg-[#121621] px-3 py-1 disabled:opacity-40"
            >
              Next
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
