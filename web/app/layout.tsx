import type { Metadata } from "next";
import Link from "next/link";
import {
  Activity,
  BookOpen,
  Compass,
  FlaskConical,
  Newspaper,
  TrendingUp,
} from "lucide-react";
import type { ReactNode } from "react";

import "./globals.css";
import { AuthGate } from "./auth-gate";
import { Providers } from "./providers";

export const metadata: Metadata = {
  title: "NEXUS — Daily AI & Tech Brief",
  description: "Your personal AI & tech research assistant",
};

const NAV_ITEMS = [
  { href: "/", label: "Today", icon: Newspaper },
  { href: "/investigate", label: "Ask & Research", icon: FlaskConical },
  { href: "/knowledge", label: "Library", icon: BookOpen },
  { href: "/trends", label: "Trends", icon: TrendingUp },
  { href: "/sources", label: "Following", icon: Compass },
  { href: "/ops", label: "Status", icon: Activity },
];

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en" className="dark">
      <body className="min-h-screen bg-[#090d14] text-slate-100 antialiased">
        <Providers>
          <div className="flex min-h-screen">
            <aside className="w-56 shrink-0 border-r border-slate-800/80 bg-[#0d131d] p-4 flex flex-col">
              <div className="mb-6 px-2">
                <div className="text-xs font-semibold uppercase tracking-widest text-sky-400">
                  NEXUS
                </div>
                <div className="text-sm font-medium text-slate-300">
                  AI &amp; Tech Brief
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
            </aside>

            <div className="flex-1 flex flex-col min-w-0">
              <header className="h-14 border-b border-slate-800/80 bg-[#0d131d]/70 backdrop-blur px-6 flex items-center justify-between">
                <div className="text-sm text-slate-400">Personal Research Workspace</div>
                <Link
                  href="/ops"
                  className="inline-flex items-center gap-1.5 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-3 py-1 text-xs text-emerald-300 hover:bg-emerald-500/20"
                >
                  <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" />
                  All Systems Ready
                </Link>
              </header>
              <main className="flex-1 p-6 max-w-5xl w-full mx-auto">
                <AuthGate>{children}</AuthGate>
              </main>
            </div>
          </div>
        </Providers>
      </body>
    </html>
  );
}
