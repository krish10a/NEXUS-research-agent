"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import {
  Activity,
  BookOpen,
  Compass,
  LogOut,
  MessageSquare,
  Newspaper,
  Pencil,
  Pin,
  PinOff,
  Plus,
  Send,
  Trash2,
  TrendingUp,
} from "lucide-react";
import { MotionConfig } from "motion/react";
import { useRef, useState, type ReactNode } from "react";

import "./globals.css";
import { AuthGate } from "./auth-gate";
import { ChatProvider, useChatContext } from "./chat-context";
import { Providers } from "./providers";
import { AmbientShader } from "@/components/AmbientShader";
import { PageTransition, ScrollProgressBar } from "@/components/MotionPrimitives";
import { nexusFetch, type AuthMeResponse, type ChatSessionSummary } from "@/lib/api";

const NAV_ITEMS = [
  { href: "/brief", label: "Daily Brief", icon: Newspaper },
  { href: "/knowledge", label: "Library", icon: BookOpen },
  { href: "/trends", label: "Trends", icon: TrendingUp },
  { href: "/sources", label: "Following", icon: Compass },
  { href: "/ops", label: "Status", icon: Activity },
];

function groupSessions(sessions: ChatSessionSummary[]) {
  const now = new Date();
  const startToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const startYesterday = startToday - 86_400_000;
  const startWeek = startToday - 7 * 86_400_000;

  const groups: Record<string, ChatSessionSummary[]> = {
    Pinned: [],
    Today: [],
    Yesterday: [],
    "Previous 7 Days": [],
    Older: [],
  };

  for (const s of sessions) {
    if (s.pinned) {
      groups.Pinned.push(s);
      continue;
    }
    const ts = s.updated_at ? new Date(s.updated_at).getTime() : 0;
    if (ts >= startToday) groups.Today.push(s);
    else if (ts >= startYesterday) groups.Yesterday.push(s);
    else if (ts >= startWeek) groups["Previous 7 Days"].push(s);
    else groups.Older.push(s);
  }
  return Object.entries(groups).filter(([, list]) => list.length > 0);
}

function Shell({ children }: { children: ReactNode }) {
  const router = useRouter();
  const pathname = usePathname();
  const qc = useQueryClient();
  const {
    sessions,
    activeId,
    startNewChat,
    selectSession,
    renameSession,
    togglePinSession,
    removeSession,
  } = useChatContext();
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editDraft, setEditDraft] = useState("");
  const mainRef = useRef<HTMLElement | null>(null);

  const meQuery = useQuery({
    queryKey: ["auth", "me"],
    queryFn: () => nexusFetch<AuthMeResponse>("/api/v1/auth/me"),
    retry: false,
  });

  async function logout() {
    if (typeof window !== "undefined") {
      window.localStorage.removeItem("nexus_dev_key");
    }
    await nexusFetch("/api/v1/auth/logout", { method: "POST" }).catch(() => undefined);
    await qc.invalidateQueries();
  }

  const grouped = groupSessions(sessions);

  return (
    <div className="relative flex h-screen overflow-hidden bg-transparent text-[#F1F5F9]">
      <AmbientShader />
      {/* Fixed 260px Stitch Sidebar */}
      <aside className="relative z-10 w-[260px] shrink-0 border-r border-[#1F2636] bg-[#0D1017]/82 backdrop-blur-md flex flex-col">
        <div className="p-4 pb-3 flex items-center justify-between">
          <div>
            <div className="font-[family-name:var(--font-jakarta)] text-xs font-bold uppercase tracking-[0.14em] text-[#38BDF8]">
              NEXUS
            </div>
            <div className="text-[12px] text-[#94A3B8]">Research Workstation</div>
          </div>
        </div>

        <div className="px-3 pb-3">
          <button
            type="button"
            onClick={async () => {
              await startNewChat();
              router.push("/");
            }}
            className="w-full flex items-center justify-center gap-2 rounded-[10px] bg-[#38BDF8] px-3 py-2 text-[13px] font-semibold text-[#001E2C] hover:bg-[#5ecbff] transition-colors"
          >
            <Plus className="h-4 w-4" />
            New Chat
          </button>
        </div>

        <div className="flex-1 overflow-y-auto px-3 space-y-4 pb-3">
          {grouped.length === 0 ? (
            <div className="px-2 py-4 text-[12px] text-[#94A3B8]/70">
              Your saved chats will appear here.
            </div>
          ) : (
            grouped.map(([groupName, list]) => (
              <div key={groupName} className="space-y-0.5">
                <div className="px-2 pb-1 text-[10px] font-semibold uppercase tracking-[0.08em] text-[#94A3B8]/70">
                  {groupName}
                </div>
                {list.map((s) => {
                  const isActive = pathname === "/" && s.id === activeId;
                  return (
                    <div
                      key={s.id}
                      className={`group flex items-center gap-1.5 rounded-[10px] px-2.5 py-1.5 text-[13px] transition-colors ${
                        isActive
                          ? "bg-[#171D2B] text-[#F1F5F9]"
                          : "text-[#94A3B8] hover:bg-[#121621] hover:text-[#F1F5F9]"
                      }`}
                    >
                      {editingId === s.id ? (
                        <input
                          autoFocus
                          value={editDraft}
                          onChange={(e) => setEditDraft(e.target.value)}
                          onBlur={() => {
                            renameSession(s.id, editDraft);
                            setEditingId(null);
                          }}
                          onKeyDown={(e) => {
                            if (e.key === "Enter") {
                              renameSession(s.id, editDraft);
                              setEditingId(null);
                            } else if (e.key === "Escape") {
                              setEditingId(null);
                            }
                          }}
                          className="w-full rounded bg-[#090B10] border border-[#38BDF8] px-1.5 py-0.5 text-xs text-[#F1F5F9] focus:outline-none"
                        />
                      ) : (
                        <>
                          <button
                            type="button"
                            onClick={async () => {
                              await selectSession(s.id);
                              router.push(`/?chat=${s.id}`);
                            }}
                            className="flex items-center gap-2 min-w-0 flex-1 text-left"
                          >
                            {s.channel === "telegram" ? (
                              <Send className="h-3 w-3 shrink-0 text-[#38BDF8]" />
                            ) : (
                              <MessageSquare className="h-3.5 w-3.5 shrink-0 opacity-70" />
                            )}
                            <span className="truncate">{s.title}</span>
                          </button>
                          <div className="hidden group-hover:flex items-center gap-0.5 shrink-0">
                            <button
                              type="button"
                              title={s.pinned ? "Unpin" : "Pin"}
                              onClick={() => togglePinSession(s.id, !s.pinned)}
                              className="p-1 rounded hover:bg-[#1F2636] text-[#94A3B8] hover:text-[#38BDF8]"
                            >
                              {s.pinned ? (
                                <PinOff className="h-3 w-3" />
                              ) : (
                                <Pin className="h-3 w-3" />
                              )}
                            </button>
                            <button
                              type="button"
                              title="Rename"
                              onClick={() => {
                                setEditingId(s.id);
                                setEditDraft(s.title);
                              }}
                              className="p-1 rounded hover:bg-[#1F2636] text-[#94A3B8] hover:text-[#F1F5F9]"
                            >
                              <Pencil className="h-3 w-3" />
                            </button>
                            <button
                              type="button"
                              title="Delete"
                              onClick={() => removeSession(s.id)}
                              className="p-1 rounded hover:bg-[#1F2636] text-[#94A3B8] hover:text-[#FF5449]"
                            >
                              <Trash2 className="h-3 w-3" />
                            </button>
                          </div>
                        </>
                      )}
                    </div>
                  );
                })}
              </div>
            ))
          )}
        </div>

        <div className="border-t border-[#1F2636] p-3 space-y-0.5">
          <div className="px-2 pb-1 text-[10px] font-semibold uppercase tracking-[0.08em] text-[#94A3B8]/70">
            Workspace
          </div>
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const active = pathname === item.href;
            return (
              <Link
                key={item.href}
                href={item.href}
                className={`flex items-center gap-2.5 rounded-[10px] px-2.5 py-2 text-[13px] font-medium transition-colors ${
                  active
                    ? "bg-[#171D2B] text-[#38BDF8]"
                    : "text-[#94A3B8] hover:bg-[#121621] hover:text-[#F1F5F9]"
                }`}
              >
                <Icon className="h-4 w-4" />
                <span>{item.label}</span>
              </Link>
            );
          })}
        </div>
      </aside>

      {/* 3-row Main Column */}
      <div className="relative z-10 flex-1 flex flex-col min-w-0">
        <header className="h-[52px] shrink-0 border-b border-[#1F2636] bg-[#0D1017]/75 backdrop-blur-md px-6 flex items-center justify-between">
          <div className="text-[13px] text-[#94A3B8] font-medium">
            Autonomous AI Research Workstation
          </div>
          <div className="flex items-center gap-2.5">
            {meQuery.data?.auth_mode === "local_dev" && (
              <span className="rounded-full border border-[#38BDF8]/30 bg-[#00354A] px-2.5 py-0.5 font-[family-name:var(--font-jetbrains)] text-[11px] text-[#C4E7FF]">
                Local Dev
              </span>
            )}
            <Link
              href="/ops"
              className="inline-flex items-center gap-1.5 rounded-full border border-[#10B981]/30 bg-[#063225] px-3 py-1 text-[12px] font-medium text-[#A7F3D0] hover:bg-[#084433] transition-colors"
            >
              <span className="h-1.5 w-1.5 rounded-full bg-[#10B981]" />
              All Systems Ready
            </Link>
            {meQuery.data?.authenticated && meQuery.data.auth_mode !== "local_dev" && (
              <button
                type="button"
                onClick={logout}
                className="inline-flex items-center gap-1 rounded-full border border-[#1F2636] bg-[#121621] px-2.5 py-1 text-[12px] text-[#94A3B8] hover:text-[#FF5449]"
              >
                <LogOut className="h-3 w-3" />
                Sign out
              </button>
            )}
          </div>
        </header>

        <ScrollProgressBar containerRef={mainRef} />

        <main
          ref={mainRef}
          className="flex-1 min-h-0 overflow-y-auto px-6 pt-5 pb-6 bg-transparent"
        >
          <div className="max-w-5xl w-full h-full mx-auto">
            <AuthGate>
              <PageTransition routeKey={pathname}>{children}</PageTransition>
            </AuthGate>
          </div>
        </main>
      </div>
    </div>
  );
}

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en" className="dark">
      <head>
        <link rel="preconnect" href="https://fonts.googleapis.com" />
        <link rel="preconnect" href="https://fonts.gstatic.com" crossOrigin="anonymous" />
        <link
          href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600&family=JetBrains+Mono:wght@400;500&family=Plus+Jakarta+Sans:wght@600;700&display=swap"
          rel="stylesheet"
        />
      </head>
      <body className="min-h-screen bg-[#090B10] text-[#F1F5F9] font-[family-name:var(--font-inter)] antialiased selection:bg-[#00354A] selection:text-[#C4E7FF]">
        <MotionConfig reducedMotion="user">
          <Providers>
            <ChatProvider>
              <Shell>{children}</Shell>
            </ChatProvider>
          </Providers>
        </MotionConfig>
      </body>
    </html>
  );
}
