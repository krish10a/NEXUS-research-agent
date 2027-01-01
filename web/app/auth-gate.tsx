"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Github } from "lucide-react";
import { useState, type ReactNode } from "react";

import { getApiBase, nexusFetch, type AuthMeResponse } from "@/lib/api";

export function AuthGate({ children }: { children: ReactNode }) {
  const qc = useQueryClient();
  const [showDev, setShowDev] = useState(false);
  const [devKey, setDevKey] = useState("");

  const meQuery = useQuery({
    queryKey: ["auth", "me"],
    queryFn: () => nexusFetch<AuthMeResponse>("/api/v1/auth/me"),
    retry: false,
  });

  async function saveDevKey() {
    if (typeof window !== "undefined") {
      window.localStorage.setItem("nexus_dev_key", devKey.trim());
    }
    await qc.invalidateQueries();
  }

  if (meQuery.isLoading) {
    return (
      <div className="flex min-h-[60vh] items-center justify-center text-sm text-slate-400">
        Loading workspace...
      </div>
    );
  }

  if (meQuery.error || !meQuery.data?.authenticated) {
    const loginUrl = `${getApiBase()}/api/v1/auth/github/login`;
    return (
      <div className="flex min-h-[60vh] items-center justify-center p-6">
        <div className="w-full max-w-sm rounded-2xl border border-slate-800 bg-[#0d131d] p-6 space-y-5">
          <div>
            <div className="text-xs font-semibold uppercase tracking-widest text-sky-400">
              NEXUS
            </div>
            <h1 className="mt-1 text-xl font-semibold text-white">Research Assistant</h1>
            <p className="mt-1 text-xs text-slate-400">
              Restricted workspace. Owner login required.
            </p>
          </div>

          <a
            href={loginUrl}
            className="flex w-full items-center justify-center gap-2 rounded-lg bg-white px-4 py-2.5 text-sm font-medium text-slate-950 hover:bg-slate-200 transition"
          >
            <Github className="h-4 w-4" />
            Sign in with GitHub (krish10a)
          </a>

          <div className="pt-2 border-t border-slate-800/80">
            <button
              type="button"
              onClick={() => setShowDev((v) => !v)}
              className="text-xs text-slate-400 hover:text-slate-200"
            >
              {showDev ? "Hide dev API key" : "Use dev API key"}
            </button>
            {showDev && (
              <div className="mt-2 flex gap-2">
                <input
                  type="password"
                  value={devKey}
                  onChange={(e) => setDevKey(e.target.value)}
                  placeholder="X-NEXUS-KEY"
                  className="flex-1 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white"
                />
                <button
                  type="button"
                  onClick={saveDevKey}
                  className="rounded-lg bg-sky-500 px-3 py-1.5 text-xs font-medium text-slate-950"
                >
                  Save
                </button>
              </div>
            )}
          </div>
        </div>
      </div>
    );
  }

  return <>{children}</>;
}
