"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useState,
  type ReactNode,
} from "react";

import {
  createChat,
  deleteChat,
  getChat,
  listChats,
  patchChat,
  type ChatMessageDTO,
  type ChatSessionSummary,
} from "@/lib/api";

export interface MonitorEvent {
  event_type: string;
  stage: string;
  agent: string;
  status: string;
  label: string;
  detail?: string;
  elapsed_ms: number;
  meta?: {
    citations?: Citation[];
    follow_ups?: string[];
    platform_counts?: Record<string, number>;
    route?: string;
    chunks_indexed?: number;
    backends?: string;
    agent_reach_hits?: number;
    agent_reach_channels_used?: string[];
    session_id?: string;
    session_title?: string;
    message_id?: string;
  };
}

export interface Citation {
  index: number;
  title: string;
  url: string;
  domain: string;
  source_kind: string;
  quote: string;
  trust_label: string;
  coi_flag: boolean;
  read_mode: string;
}

export interface ChatTurn {
  role: "user" | "assistant";
  content: string;
  events?: MonitorEvent[];
  citations?: Citation[];
  followUps?: string[];
  platformCounts?: Record<string, number>;
  route?: string;
  chunksIndexed?: number;
  backends?: string;
  agentReachHits?: number;
  agentReachChannelsUsed?: string[];
  elapsedMs?: number;
  finished?: boolean;
}

interface ChatContextValue {
  sessions: ChatSessionSummary[];
  activeId: string | null;
  turns: ChatTurn[];
  loadingSessions: boolean;
  loadingTurns: boolean;
  refreshSessions: () => Promise<void>;
  startNewChat: () => Promise<string | null>;
  selectSession: (id: string) => Promise<void>;
  renameSession: (id: string, title: string) => Promise<void>;
  togglePinSession: (id: string, pinned: boolean) => Promise<void>;
  removeSession: (id: string) => Promise<void>;
  updateTurns: (updater: (prev: ChatTurn[]) => ChatTurn[]) => void;
  setActiveIdDirect: (id: string) => void;
  pendingQuestion: string | null;
  setPendingQuestion: (q: string | null) => void;
}

const ChatContext = createContext<ChatContextValue | null>(null);

function dtoToTurn(m: ChatMessageDTO): ChatTurn {
  const meta = m.meta_json ?? {};
  return {
    role: m.role,
    content: m.content_md,
    route: m.route_mode ?? undefined,
    events: (m.monitor_events ?? []) as unknown as MonitorEvent[],
    citations: (m.citations ?? []) as unknown as Citation[],
    followUps: m.follow_ups ?? [],
    platformCounts: (meta.platform_counts as Record<string, number>) ?? undefined,
    agentReachHits:
      typeof meta.agent_reach_hits === "number" ? meta.agent_reach_hits : undefined,
    agentReachChannelsUsed: Array.isArray(meta.agent_reach_channels_used)
      ? (meta.agent_reach_channels_used as string[])
      : undefined,
    chunksIndexed:
      typeof meta.chunks_indexed === "number" ? meta.chunks_indexed : undefined,
    elapsedMs: typeof meta.elapsed_ms === "number" ? meta.elapsed_ms : undefined,
    finished: m.status !== "streaming",
  };
}

function syncUrlChat(id: string | null) {
  if (typeof window === "undefined") return;
  const url = new URL(window.location.href);
  if (url.pathname !== "/") return;
  if (id) {
    url.searchParams.set("chat", id);
  } else {
    url.searchParams.delete("chat");
  }
  window.history.replaceState({}, "", url.toString());
}

export function ChatProvider({ children }: { children: ReactNode }) {
  const [sessions, setSessions] = useState<ChatSessionSummary[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const [loadingSessions, setLoadingSessions] = useState(true);
  const [loadingTurns, setLoadingTurns] = useState(false);
  const [pendingQuestion, setPendingQuestion] = useState<string | null>(null);

  const refreshSessions = useCallback(async () => {
    try {
      const res = await listChats();
      setSessions(res.chats ?? []);
    } catch {
      // unauthenticated or offline
    } finally {
      setLoadingSessions(false);
    }
  }, []);

  const selectSession = useCallback(async (id: string) => {
    setActiveId(id);
    syncUrlChat(id);
    setLoadingTurns(true);
    try {
      const detail = await getChat(id);
      setTurns((detail.messages ?? []).map(dtoToTurn));
    } catch {
      setTurns([]);
    } finally {
      setLoadingTurns(false);
    }
  }, []);

  useEffect(() => {
    let active = true;
    (async () => {
      await refreshSessions();
      if (!active || typeof window === "undefined") return;
      const fromUrl = new URLSearchParams(window.location.search).get("chat");
      if (fromUrl) {
        await selectSession(fromUrl);
      }
    })();
    return () => {
      active = false;
    };
  }, [refreshSessions, selectSession]);

  const startNewChat = useCallback(async (): Promise<string | null> => {
    try {
      const created = await createChat("New Chat", "web");
      setSessions((prev) => [created, ...prev.filter((s) => s.id !== created.id)]);
      setActiveId(created.id);
      setTurns([]);
      syncUrlChat(created.id);
      return created.id;
    } catch {
      setActiveId(null);
      setTurns([]);
      syncUrlChat(null);
      return null;
    }
  }, []);

  const renameSession = useCallback(async (id: string, title: string) => {
    const clean = title.trim();
    if (!clean) return;
    setSessions((prev) => prev.map((s) => (s.id === id ? { ...s, title: clean } : s)));
    await patchChat(id, { title: clean }).catch(() => undefined);
  }, []);

  const togglePinSession = useCallback(
    async (id: string, pinned: boolean) => {
      setSessions((prev) => prev.map((s) => (s.id === id ? { ...s, pinned } : s)));
      await patchChat(id, { pinned }).catch(() => undefined);
      await refreshSessions();
    },
    [refreshSessions]
  );

  const removeSession = useCallback(
    async (id: string) => {
      setSessions((prev) => prev.filter((s) => s.id !== id));
      if (activeId === id) {
        setActiveId(null);
        setTurns([]);
        syncUrlChat(null);
      }
      await deleteChat(id).catch(() => undefined);
    },
    [activeId]
  );

  const updateTurns = useCallback((updater: (prev: ChatTurn[]) => ChatTurn[]) => {
    setTurns((prev) => updater(prev));
  }, []);

  const setActiveIdDirect = useCallback((id: string) => {
    setActiveId(id);
    syncUrlChat(id);
  }, []);

  return (
    <ChatContext.Provider
      value={{
        sessions,
        activeId,
        turns,
        loadingSessions,
        loadingTurns,
        refreshSessions,
        startNewChat,
        selectSession,
        renameSession,
        togglePinSession,
        removeSession,
        updateTurns,
        setActiveIdDirect,
        pendingQuestion,
        setPendingQuestion,
      }}
    >
      {children}
    </ChatContext.Provider>
  );
}

export function useChatContext(): ChatContextValue {
  const ctx = useContext(ChatContext);
  if (!ctx) throw new Error("useChatContext must be used inside ChatProvider");
  return ctx;
}
