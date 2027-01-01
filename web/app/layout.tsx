import type { Metadata } from "next";
import Link from "next/link";
import {
  Activity,
  BookOpen,
  Database,
  FlaskConical,
  Newspaper,
  TrendingUp,
} from "lucide-react";
import type { ReactNode } from "react";

import "./globals.css";
import { AuthGate } from "./auth-gate";
import { Providers } from "./providers";

export const metadata: Metadata = {
  title: "NEXUS v4.0 — Intelligence Studio",
  description: "Deterministic bi-temporal AI research workstation",
};

const NAV_ITEMS = [
  { href: "/", label: "Daily Briefing", icon: Newspaper },
  { href: "/investigate", label: "Research Lab", icon: FlaskConical },
  { href: "/knowledge", label: "World Memory", icon: BookOpen },
  { href: "/sources", label: "Sources & Watchlists", icon: Database },
  { href: "/trends", label: "Trends & Forecasts", icon: TrendingUp },
  { href: "/ops", label: "Control Cockpit", icon: Activity },
];

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en" className="dark">
      <body className="min-h-screen bg-[#090d14] text-slate-100 antialiased">
        <Providers>
          <div className="flex min-h-screen">
            <aside className="w-60 shrink-0 border-r border-slate-800/80 bg-[#0d131d] p-4 flex flex-col">
              <div className="mb-6 px-2">
                <div className="text-xs font-semibold uppercase tracking-widest text-sky-400">
                  NEXUS v4.0
                </div>
                <div className="text-sm font-medium text-slate-300">
                  Intelligence Studio
                </div>
              </div>
              <nav className="space-y-1 flex-1">
                {NAV_ITEMS.map((item) => {
                  const Icon = item.icon;
                  return (
                    <Link
                      key={item.href}
                      href={item.href}
                      className="flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm text-slate-300 hover:bg-slate-800/80 hover:text-white transition-colors"
                    >
                      <Icon className="h-4 w-4 text-slate-400" />
                      <span>{item.label}</span>
                    </Link>
                  );
                })}
              </nav>
              <div className="mt-6 rounded-lg border border-slate-800 bg-slate-900/60 px-3 py-2 text-xs text-slate-400">
                Truth Firewall Active
              </div>
            </aside>

            <div className="flex-1 flex flex-col min-w-0">
              <header className="h-14 border-b border-slate-800/80 bg-[#0d131d]/70 backdrop-blur px-6 flex items-center justify-between">
                <div className="text-sm text-slate-400">
                  Deterministic PostgreSQL Control Plane
                </div>
                <div className="flex items-center gap-3 text-xs">
                  <span className="inline-flex items-center gap-1.5 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-1 text-emerald-300">
                    <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" />
                    RLS Enforced
                  </span>
                  <Link
                    href="/ops"
                    className="rounded-full border border-slate-700 bg-slate-800/80 px-2.5 py-1 text-slate-300 hover:border-sky-500/50"
                  >
                    Live Ops
                  </Link>
                </div>
              </header>
              <main className="flex-1 p-6 max-w-6xl w-full mx-auto">
                <AuthGate>{children}</AuthGate>
              </main>
            </div>
          </div>
        </Providers>
      </body>
    </html>
  );
}
