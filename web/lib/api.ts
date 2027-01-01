export interface ApiErrorPayload {
  error: {
    code: string;
    message: string;
    retry_after_sec: number | null;
  };
}

export class NexusApiError extends Error {
  public readonly code: string;
  public readonly status: number;
  public readonly retryAfterSec: number | null;

  constructor(status: number, code: string, message: string, retryAfterSec: number | null) {
    super(message);
    this.status = status;
    this.code = code;
    this.retryAfterSec = retryAfterSec;
  }
}

export function getApiBase(): string {
  if (process.env.NEXT_PUBLIC_API_URL !== undefined) {
    return process.env.NEXT_PUBLIC_API_URL;
  }
  if (typeof window !== "undefined" && window.location.hostname === "localhost") {
    return "http://localhost:8000";
  }
  return "";
}

export async function nexusFetch<T>(
  path: string,
  init: RequestInit = {}
): Promise<T> {
  const headers = new Headers(init.headers);
  if (!headers.has("Content-Type") && init.body) {
    headers.set("Content-Type", "application/json");
  }
  const envKey = process.env.NEXT_PUBLIC_NEXUS_API_KEY ?? "";
  const storedKey =
    typeof window !== "undefined" ? window.localStorage.getItem("nexus_dev_key") ?? "" : "";
  const apiKey = envKey || storedKey;
  if (apiKey && !headers.has("X-NEXUS-KEY")) {
    headers.set("X-NEXUS-KEY", apiKey);
  }

  const res = await fetch(`${getApiBase()}${path}`, {
    ...init,
    headers,
    credentials: "include",
    cache: "no-store",
  });

  if (!res.ok) {
    let code = `HTTP_${res.status}`;
    let message = res.statusText;
    let retryAfter: number | null = null;
    try {
      const payload = (await res.json()) as Partial<ApiErrorPayload>;
      if (payload.error) {
        code = payload.error.code;
        message = payload.error.message;
        retryAfter = payload.error.retry_after_sec ?? null;
      }
    } catch {
      // keep default error metadata
    }
    throw new NexusApiError(res.status, code, message, retryAfter);
  }

  return (await res.json()) as T;
}

export interface AuthMeResponse {
  authenticated: boolean;
  login: string | null;
  auth_mode: string | null;
  oauth_configured: boolean;
}

export interface OpsHealthResponse {
  providers: Array<{
    provider_key: string;
    model_family: string;
    rpm_limit: number;
    rpm_tokens_avail: number;
    tpm_limit: number;
    tpm_tokens_avail: number;
    rpd_limit: number;
    rpd_used: number;
    media_sec_limit: number;
    media_sec_used: number;
    inflight_count: number;
    max_concurrency: number;
    circuit_state: string;
    is_disabled: boolean;
    cooldown_until: string | null;
  }>;
  queue_by_status: Record<string, number>;
  dead_letter_tasks: Array<{
    id: string;
    run_id: string;
    task_key: string;
    task_class: string;
    attempt_count: number;
    error_detail: string | null;
  }>;
  db_size_mb: number;
  db_cap_mb: number;
  rejected_quote_rate: number;
}

export interface ChatSessionSummary {
  id: string;
  title: string;
  channel: "web" | "telegram";
  external_chat_id?: string | null;
  pinned: boolean;
  created_at: string | null;
  updated_at: string | null;
  message_count: number;
  last_preview: string;
}

export interface ChatMessageDTO {
  id: string;
  role: "user" | "assistant";
  content_md: string;
  route_mode: string | null;
  status: string;
  monitor_events: Array<Record<string, unknown>>;
  citations: Array<Record<string, unknown>>;
  sources_used: Array<Record<string, unknown>>;
  follow_ups: string[];
  meta_json: Record<string, unknown>;
  created_at: string | null;
}

export interface ChatSessionDetail {
  id: string;
  title: string;
  channel: "web" | "telegram";
  pinned: boolean;
  created_at: string | null;
  updated_at: string | null;
  messages: ChatMessageDTO[];
}

export function listChats(): Promise<{ chats: ChatSessionSummary[] }> {
  return nexusFetch<{ chats: ChatSessionSummary[] }>("/api/v1/chats");
}

export function createChat(title = "New Chat", channel: "web" | "telegram" = "web") {
  return nexusFetch<ChatSessionSummary>("/api/v1/chats", {
    method: "POST",
    body: JSON.stringify({ title, channel }),
  });
}

export function getChat(sessionId: string): Promise<ChatSessionDetail> {
  return nexusFetch<ChatSessionDetail>(`/api/v1/chats/${sessionId}`);
}

export function patchChat(sessionId: string, body: { title?: string; pinned?: boolean }) {
  return nexusFetch<ChatSessionSummary>(`/api/v1/chats/${sessionId}`, {
    method: "PATCH",
    body: JSON.stringify(body),
  });
}

export function deleteChat(sessionId: string): Promise<{ deleted: boolean }> {
  return nexusFetch<{ deleted: boolean }>(`/api/v1/chats/${sessionId}`, {
    method: "DELETE",
  });
}
