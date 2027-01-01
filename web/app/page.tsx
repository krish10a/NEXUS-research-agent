"use client";

import { useEffect, useRef, useState } from "react";
import {
  BookOpen,
  Check,
  CheckCircle2,
  ChevronRight,
  Copy,
  Download,
  ExternalLink,
  List,
  Loader2,
  Send,
  Sparkles,
  X,
  XCircle,
} from "lucide-react";

import { useChatContext, type Citation, type MonitorEvent } from "./chat-context";
import { ActiveTabPill, RevealSection } from "@/components/MotionPrimitives";
import { MarkdownView, slugifyHeading } from "@/components/MarkdownView";
import { getApiBase } from "@/lib/api";

type ChatMode = "auto" | "quick" | "videos";

const STARTERS = [
  "What are the biggest AI model releases this week?",
  "Compare recent open-source local LLM engines",
  "Summarize top research papers on LLM agents",
];

function upsertEvent(existing: MonitorEvent[], incoming: MonitorEvent): MonitorEvent[] {
  const key = `${incoming.stage}:${incoming.agent}`;
  const idx = existing.findIndex((e) => `${e.stage}:${e.agent}` === key);
  if (idx === -1) return [...existing, incoming];
  const copy = [...existing];
  copy[idx] = incoming;
  return copy;
}

function extractHeadings(md: string): { label: string; id: string }[] {
  const out: { label: string; id: string }[] = [];
  for (const m of md.matchAll(/^##\s+(.+)$/gm)) {
    const label = m[1].trim();
    if (label) out.push({ label, id: slugifyHeading(label) });
  }
  return out;
}

function groupByStage(events: MonitorEvent[]): Array<[string, MonitorEvent[]]> {
  const map = new Map<string, MonitorEvent[]>();
  for (const ev of events) {
    const key = ev.stage || "run";
    const list = map.get(key) ?? [];
    list.push(ev);
    map.set(key, list);
  }
  return Array.from(map.entries());
}

function formatRouteLabel(route?: string): string {
  if (route === "DIRECT_CROSS_QUESTION") return "Follow-Up Answer";
  if (route === "SURGICAL_FOLLOWUP") return "Deep Follow-Up";
  return "Deep Dossier";
}

export default function ChatHomePage() {
  const {
    activeId,
    turns,
    loadingTurns,
    startNewChat,
    refreshSessions,
    updateTurns,
    setActiveIdDirect,
    pendingQuestion,
    setPendingQuestion,
  } = useChatContext();
  const [mode, setMode] = useState<ChatMode>("auto");
  const [input, setInput] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [drawerCitations, setDrawerCitations] = useState<Citation[] | null>(null);
  const [highlightedCite, setHighlightedCite] = useState<number | null>(null);
  const [copiedIdx, setCopiedIdx] = useState<number | null>(null);
  const endRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [turns.length]);

  // Auto-run question sent from Daily Brief Open Questions.
  useEffect(() => {
    if (pendingQuestion && !streaming) {
      const q = pendingQuestion;
      setPendingQuestion(null);
      void sendQuestion(q);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pendingQuestion]);

  function openProofDrawer(citations: Citation[], focusIdx?: number) {
    setDrawerCitations(citations);
    setHighlightedCite(focusIdx ?? null);
  }

  function copyMarkdown(content: string, idx: number) {
    navigator.clipboard?.writeText(content).catch(() => undefined);
    setCopiedIdx(idx);
    window.setTimeout(() => setCopiedIdx(null), 1500);
  }

  function exportMarkdown(content: string, idx: number) {
    const blob = new Blob([content], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `nexus-dossier-${activeId ?? "report"}-${idx}.md`;
    a.click();
    URL.revokeObjectURL(url);
  }

  async function sendQuestion(textOverride?: string) {
    const msg = (textOverride ?? input).trim();
    if (!msg || streaming) return;
    setInput("");
    setStreaming(true);

    let sessionId = activeId;
    if (!sessionId) {
      sessionId = await startNewChat();
    }
    if (!sessionId) {
      sessionId =
        typeof crypto !== "undefined" && crypto.randomUUID
          ? crypto.randomUUID()
          : `00000000-0000-0000-0000-${String(Date.now()).slice(-12)}`;
      setActiveIdDirect(sessionId);
    }

    const assistantIdx = turns.length + 1;
    updateTurns((prev) => [
      ...prev,
      { role: "user", content: msg },
      { role: "assistant", content: "", events: [], citations: [], finished: false },
    ]);

    try {
      const headers: Record<string, string> = { "Content-Type": "application/json" };
      const envKey = process.env.NEXT_PUBLIC_NEXUS_API_KEY ?? "";
      const storedKey =
        typeof window !== "undefined" ? window.localStorage.getItem("nexus_dev_key") ?? "" : "";
      if (envKey || storedKey) headers["X-NEXUS-KEY"] = envKey || storedKey;

      const res = await fetch(`${getApiBase()}/api/v1/chats/${sessionId}/messages/stream`, {
        method: "POST",
        headers,
        credentials: "include",
        body: JSON.stringify({ message: msg, mode }),
      });
      if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`);

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const parts = buf.split("\n\n");
        buf = parts.pop() ?? "";

        for (const chunk of parts) {
          const dataLine = chunk.split("\n").find((l) => l.startsWith("data: "));
          if (!dataLine) continue;
          const evt = JSON.parse(dataLine.slice(6)) as MonitorEvent;

          if (evt.event_type === "done" && evt.meta?.session_id) {
            setActiveIdDirect(evt.meta.session_id);
          }

          updateTurns((prev) => {
            const copy = [...prev];
            const turn = copy[assistantIdx];
            if (!turn) return prev;
            let nextEvents = turn.events ?? [];
            if (evt.event_type === "stage" || evt.event_type === "subagent") {
              nextEvents = upsertEvent(nextEvents, evt);
            }
            const isTerminal = evt.event_type === "done" || evt.event_type === "error";
            if (isTerminal) {
              nextEvents = nextEvents.map((e) =>
                e.status === "started"
                  ? { ...e, status: evt.event_type === "error" ? "failed" : "done" }
                  : e
              );
            }
            copy[assistantIdx] = {
              ...turn,
              events: nextEvents,
              content: evt.event_type === "answer" ? evt.detail ?? "" : turn.content,
              citations:
                evt.event_type === "answer" && evt.meta?.citations
                  ? evt.meta.citations
                  : turn.citations,
              followUps:
                evt.event_type === "answer" && evt.meta?.follow_ups
                  ? evt.meta.follow_ups
                  : turn.followUps,
              platformCounts:
                evt.event_type === "answer" && evt.meta?.platform_counts
                  ? evt.meta.platform_counts
                  : turn.platformCounts,
              route:
                evt.event_type === "answer" && evt.meta?.route
                  ? evt.meta.route
                  : turn.route,
              chunksIndexed:
                evt.event_type === "answer" && typeof evt.meta?.chunks_indexed === "number"
                  ? evt.meta.chunks_indexed
                  : turn.chunksIndexed,
              backends:
                evt.event_type === "answer" && evt.meta?.backends
                  ? evt.meta.backends
                  : turn.backends,
              agentReachHits:
                evt.event_type === "answer" && typeof evt.meta?.agent_reach_hits === "number"
                  ? evt.meta.agent_reach_hits
                  : turn.agentReachHits,
              agentReachChannelsUsed:
                evt.event_type === "answer" && evt.meta?.agent_reach_channels_used
                  ? evt.meta.agent_reach_channels_used
                  : turn.agentReachChannelsUsed,
              elapsedMs: evt.elapsed_ms,
              finished: isTerminal ? true : turn.finished,
            };
            return copy;
          });
        }
      }
      await refreshSessions();
    } catch (err) {
      updateTurns((prev) => {
        const copy = [...prev];
        if (copy[assistantIdx]) {
          copy[assistantIdx] = {
            ...copy[assistantIdx],
            finished: true,
            events: (copy[assistantIdx].events ?? []).map((e) =>
              e.status === "started" ? { ...e, status: "failed" } : e
            ),
            content: `Could not complete research right now (${err instanceof Error ? err.message : "error"}).`,
          };
        }
        return copy;
      });
    } finally {
      setStreaming(false);
    }
  }

  return (
    <div className="flex flex-col h-full min-h-0 overflow-hidden gap-3">
      <div className="flex-1 min-h-0 overflow-y-auto space-y-6 pr-1">
        {loadingTurns ? (
          <div className="max-w-[860px] mx-auto py-16 text-center text-sm text-[#94A3B8]">
            Loading saved conversation...
          </div>
        ) : turns.length === 0 ? (
          <RevealSection className="max-w-[860px] mx-auto rounded-[12px] border border-[#1F2636] bg-[#121621]/82 backdrop-blur-sm p-10 text-center space-y-5 mt-8">
            <div className="inline-flex items-center gap-1.5 rounded-full border border-[#38BDF8]/30 bg-[#00354A] px-3 py-1 font-[family-name:var(--font-jetbrains)] text-[11px] text-[#C4E7FF]">
              <Sparkles className="h-3 w-3" />
              Persistent Research Library
            </div>
            <h1 className="font-[family-name:var(--font-jakarta)] text-[30px] font-bold tracking-[-0.025em] text-[#F1F5F9]">
              What would you like to research?
            </h1>
            <p className="text-[14px] text-[#94A3B8] max-w-xl mx-auto leading-relaxed">
              Deep, source-verified dossiers across YouTube transcripts, GitHub, Reddit, web news,
              and your Library — saved automatically until you delete them.
            </p>
            <div className="flex flex-wrap justify-center gap-2 pt-2">
              {STARTERS.map((s) => (
                <button
                  key={s}
                  type="button"
                  onClick={() => sendQuestion(s)}
                  className="rounded-full border border-[#1F2636] bg-[#0D1017] px-4 py-2 text-[13px] text-[#F1F5F9] hover:border-[#38BDF8]/60 hover:bg-[#171D2B] transition-colors"
                >
                  {s}
                </button>
              ))}
            </div>
          </RevealSection>
        ) : (
          turns.map((turn, idx) => {
            const headings =
              turn.role === "assistant" && turn.content ? extractHeadings(turn.content) : [];
            const platformSummary = Object.entries(turn.platformCounts ?? {})
              .map(([plat, cnt]) => `${cnt} ${plat}`)
              .join(" · ");
            const groupedEvents = turn.events ? groupByStage(turn.events) : [];
            const cits = turn.citations ?? [];
            const arHits = turn.agentReachHits ?? 0;

            return turn.role === "user" ? (
              <div key={idx} className="max-w-[860px] mx-auto flex justify-end">
                <div className="max-w-2xl rounded-[12px] border border-[#1F2636] bg-[#121621] px-4 py-3 text-[14px] text-[#F1F5F9]">
                  {turn.content}
                </div>
              </div>
            ) : (
              <article key={idx} className="max-w-[860px] mx-auto space-y-3">
                {groupedEvents.length > 0 &&
                  (turn.finished ? (
                    <details className="group text-xs text-[#94A3B8]">
                      <summary className="inline-flex cursor-pointer list-none items-center gap-1.5 rounded-full border border-[#1F2636] bg-[#0D1017] px-3 py-1 text-[11px] hover:text-[#F1F5F9] transition-colors">
                        <CheckCircle2 className="h-3.5 w-3.5 text-[#10B981]" />
                        <span>
                          {cits.length} sources
                          {arHits > 0 ? ` · Agent-Reach v1.6.3 (${arHits} reads)` : ""}
                          {turn.elapsedMs ? ` · ${(turn.elapsedMs / 1000).toFixed(0)}s` : ""}
                        </span>
                        <ChevronRight className="h-3 w-3 transition-transform group-open:rotate-90" />
                      </summary>
                      <div className="mt-2 space-y-1.5 rounded-[12px] border border-[#1F2636] bg-[#0D1017] p-3">
                        {groupedEvents.map(([stage, evs]) => (
                          <div key={stage} className="flex flex-wrap items-center gap-1.5">
                            <span className="font-[family-name:var(--font-jetbrains)] text-[10px] font-semibold uppercase tracking-wider text-[#94A3B8]/70 w-16 shrink-0">
                              {stage}
                            </span>
                            {evs.map((ev, eIdx) => (
                              <span
                                key={eIdx}
                                className="inline-flex items-center gap-1 rounded-full border border-[#1F2636] bg-[#121621] px-2 py-0.5 text-[11px] text-[#F1F5F9]"
                              >
                                {ev.status === "done" ? (
                                  <CheckCircle2 className="h-3 w-3 text-[#10B981]" />
                                ) : (
                                  <XCircle className="h-3 w-3 text-[#FF5449]" />
                                )}
                                {ev.label}
                                {ev.detail ? ` · ${ev.detail}` : ""}
                              </span>
                            ))}
                          </div>
                        ))}
                      </div>
                    </details>
                  ) : (
                    <div className="space-y-1.5 rounded-[12px] border border-[#1F2636] bg-[#0D1017] p-3">
                      {groupedEvents.map(([stage, evs]) => (
                        <div key={stage} className="flex flex-wrap items-center gap-1.5">
                          <span className="font-[family-name:var(--font-jetbrains)] text-[10px] font-semibold uppercase tracking-wider text-[#94A3B8]/70 w-16 shrink-0">
                            {stage}
                          </span>
                          {evs.map((ev, eIdx) => (
                            <span
                              key={eIdx}
                              className="inline-flex items-center gap-1 rounded-full border border-[#1F2636] bg-[#121621] px-2 py-0.5 text-[11px] text-[#F1F5F9]"
                            >
                              {ev.status === "done" ? (
                                <CheckCircle2 className="h-3 w-3 text-[#10B981]" />
                              ) : ev.status === "failed" ? (
                                <XCircle className="h-3 w-3 text-[#FF5449]" />
                              ) : (
                                <Loader2 className="h-3 w-3 animate-spin text-[#38BDF8]" />
                              )}
                              {ev.label}
                              {ev.detail ? ` · ${ev.detail}` : ""}
                            </span>
                          ))}
                        </div>
                      ))}
                    </div>
                  ))}

                {turn.content && (
                  <div className="flex flex-wrap items-center justify-between gap-2 pb-2.5 border-b border-[#1F2636]">
                    <div className="flex flex-wrap items-center gap-2 text-[12px] text-[#94A3B8]">
                      <span className="inline-flex items-center gap-1 rounded-full border border-[#38BDF8]/30 bg-[#00354A] px-2.5 py-0.5 font-[family-name:var(--font-jetbrains)] text-[11px] text-[#C4E7FF]">
                        <Sparkles className="h-3 w-3" />
                        {formatRouteLabel(turn.route)}
                      </span>
                      {platformSummary && <span>{platformSummary}</span>}
                      {arHits > 0 && (
                        <span className="rounded-full border border-[#10B981]/30 bg-[#063225] px-2 py-0.5 font-[family-name:var(--font-jetbrains)] text-[11px] text-[#A7F3D0]">
                          Agent-Reach · {arHits} reads
                        </span>
                      )}
                    </div>

                    <div className="flex items-center gap-1.5">
                      {headings.length > 0 && (
                        <details className="relative">
                          <summary className="inline-flex cursor-pointer list-none items-center gap-1 rounded-[8px] border border-[#1F2636] bg-[#121621] px-2.5 py-1 text-[12px] text-[#94A3B8] hover:text-[#F1F5F9]">
                            <List className="h-3.5 w-3.5" />
                            Contents
                          </summary>
                          <div className="absolute right-0 mt-1.5 z-30 w-64 rounded-[12px] border border-[#1F2636] bg-[#0D1017] p-2 shadow-2xl space-y-0.5">
                            {headings.map((h) => (
                              <a
                                key={h.id}
                                href={`#${h.id}`}
                                className="block rounded-[8px] px-2.5 py-1.5 text-[12px] text-[#94A3B8] hover:bg-[#171D2B] hover:text-[#38BDF8] truncate"
                              >
                                {h.label}
                              </a>
                            ))}
                          </div>
                        </details>
                      )}
                      {cits.length > 0 && (
                        <button
                          type="button"
                          onClick={() => openProofDrawer(cits)}
                          className="inline-flex items-center gap-1 rounded-[8px] border border-[#38BDF8]/30 bg-[#00354A] px-2.5 py-1 text-[12px] font-medium text-[#C4E7FF] hover:bg-[#004560]"
                        >
                          <BookOpen className="h-3.5 w-3.5" />
                          Sources ({cits.length})
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={() => copyMarkdown(turn.content, idx)}
                        className="inline-flex items-center gap-1 rounded-[8px] border border-[#1F2636] bg-[#121621] px-2 py-1 text-[12px] text-[#94A3B8] hover:text-[#F1F5F9]"
                      >
                        {copiedIdx === idx ? (
                          <Check className="h-3.5 w-3.5 text-[#10B981]" />
                        ) : (
                          <Copy className="h-3.5 w-3.5" />
                        )}
                        {copiedIdx === idx ? "Copied" : "Copy"}
                      </button>
                      <button
                        type="button"
                        onClick={() => exportMarkdown(turn.content, idx)}
                        className="inline-flex items-center gap-1 rounded-[8px] border border-[#1F2636] bg-[#121621] px-2 py-1 text-[12px] text-[#94A3B8] hover:text-[#F1F5F9]"
                      >
                        <Download className="h-3.5 w-3.5" />
                        .md
                      </button>
                    </div>
                  </div>
                )}

                {turn.content ? (
                  <MarkdownView
                    content={turn.content}
                    onCiteClick={(citIdx) => openProofDrawer(cits, citIdx)}
                  />
                ) : (
                  !turn.finished && (
                    <div className="text-[14px] text-[#94A3B8]">
                      Running specialist analysts &amp; composing report with topic visuals...
                    </div>
                  )
                )}

                {turn.finished && turn.followUps && turn.followUps.length > 0 && (
                  <div className="pt-4 mt-4 border-t border-[#1F2636] space-y-2">
                    <div className="text-[11px] font-semibold uppercase tracking-[0.06em] text-[#94A3B8]/80">
                      Suggested Follow-Up Questions
                    </div>
                    <div className="flex flex-wrap gap-2">
                      {turn.followUps.slice(0, 3).map((fq) => (
                        <button
                          key={fq}
                          type="button"
                          disabled={streaming}
                          onClick={() => sendQuestion(fq)}
                          className="rounded-full border border-[#1F2636] bg-[#121621] px-3.5 py-1.5 text-[12px] text-[#C4E7FF] hover:border-[#38BDF8]/60 hover:bg-[#171D2B] disabled:opacity-50 transition-colors"
                        >
                          {fq}
                        </button>
                      ))}
                    </div>
                  </div>
                )}
              </article>
            );
          })
        )}
        <div ref={endRef} />
      </div>

      {/* Docked Bottom Composer */}
      <div className="shrink-0 max-w-[860px] w-full mx-auto bg-[#090B10] space-y-2 border-t border-[#1F2636] pt-3">
        <div className="flex gap-1.5">
          {(
            [
              { id: "auto", label: "Auto Research" },
              { id: "quick", label: "Quick Library" },
              { id: "videos", label: "Compare Videos" },
            ] as const
          ).map((m) => (
            <button
              key={m.id}
              type="button"
              onClick={() => setMode(m.id)}
              className={`relative z-0 rounded-full px-3 py-1 text-[12px] font-medium transition-colors ${
                mode === m.id
                  ? "text-[#001E2C]"
                  : "border border-[#1F2636] bg-[#121621]/85 text-[#94A3B8] hover:text-[#F1F5F9]"
              }`}
            >
              {mode === m.id && <ActiveTabPill layoutId="chat-mode-pill" />}
              {m.label}
            </button>
          ))}
        </div>

        <div className="flex gap-2">
          <input
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                void sendQuestion();
              }
            }}
            placeholder="Ask any AI or tech question — or cross-question the report above..."
            className="flex-1 rounded-[10px] border border-[#1F2636] bg-[#121621] px-4 py-2.5 text-[14px] text-[#F1F5F9] placeholder:text-[#94A3B8]/70 focus:border-[#38BDF8] focus:outline-none"
          />
          <button
            type="button"
            disabled={streaming || !input.trim()}
            onClick={() => void sendQuestion()}
            className="inline-flex items-center justify-center rounded-[10px] bg-[#38BDF8] px-4 py-2.5 text-[#001E2C] hover:bg-[#5ecbff] disabled:opacity-50 transition-colors"
          >
            <Send className="h-4 w-4" />
          </button>
        </div>
      </div>

      {/* Slide-over Sources & Proof Drawer */}
      {drawerCitations && (
        <div className="fixed inset-y-0 right-0 z-40 w-[400px] max-w-[92vw] border-l border-[#1F2636] bg-[#0D1017] p-4 shadow-2xl flex flex-col gap-3">
          <div className="flex items-center justify-between border-b border-[#1F2636] pb-3">
            <div className="font-[family-name:var(--font-jakarta)] text-[15px] font-semibold text-[#F1F5F9]">
              Sources &amp; Proof ({drawerCitations.length})
            </div>
            <button
              type="button"
              onClick={() => setDrawerCitations(null)}
              className="rounded-[8px] p-1 text-[#94A3B8] hover:bg-[#171D2B] hover:text-[#F1F5F9]"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
          <div className="flex-1 overflow-y-auto space-y-2.5 pr-1">
            {drawerCitations.map((c) => {
              const isFocus = highlightedCite === c.index;
              return (
                <div
                  key={c.index}
                  className={`rounded-[12px] border p-3.5 space-y-2 text-[12px] ${
                    isFocus
                      ? "border-[#38BDF8] bg-[#00354A]/40"
                      : "border-[#1F2636] bg-[#121621]"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="rounded-full bg-[#00354A] px-2 py-0.5 font-[family-name:var(--font-jetbrains)] text-[11px] font-medium text-[#C4E7FF]">
                      [{c.index}] {c.source_kind}
                    </span>
                    <span className="text-[11px] text-[#94A3B8]">{c.read_mode}</span>
                  </div>
                  <div className="font-medium text-[#F1F5F9] leading-snug">{c.title}</div>
                  <blockquote className="rounded-r-[8px] border-l-2 border-[#38BDF8] bg-[#090B10] p-2.5 text-[12px] text-[#94A3B8] italic leading-relaxed">
                    &ldquo;{c.quote}&rdquo;
                  </blockquote>
                  <a
                    href={c.url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center gap-1 text-[12px] text-[#38BDF8] hover:underline"
                  >
                    Open {c.domain}
                    <ExternalLink className="h-3 w-3" />
                  </a>
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
