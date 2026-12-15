export interface HealthResponse {
  status: string;
  app: string;
  version: string;
}

export interface IntelligenceEvent {
  id: string;
  title: string;
  summary: string;
  created_at?: string;
}

export interface EventsResponse {
  items: IntelligenceEvent[];
  total: number;
  mode: string;
}

export interface TelegramStatus {
  state: "unconfigured" | "disconnected" | "code_required" | "password_required" | "connected";
  configured: boolean;
  user: { id: string; display_name: string; username: string | null } | null;
  error: string | null;
  collector: { state: "stopped" | "listening" | "error"; message: string | null };
}

export interface TelegramDialog {
  chat_id: string;
  title: string;
  username: string | null;
  kind: "group" | "channel";
  enabled: boolean;
}

export interface Source extends TelegramDialog {
  message_count: number;
  latest_message_at: string | null;
}

export interface RawMessage {
  id: string;
  chat_id: string;
  message_id: string;
  text: string;
  source: string;
  published_at: string;
  received_at: string;
  revision: string;
  is_ad: boolean;
  ad_reasons: string[];
}

export type AdFilter = "exclude" | "all" | "only";

export interface MessagesResponse {
  items: RawMessage[];
  next_cursor: string | null;
  total: number;
  ad_total: number;
  unfiltered_total: number;
  ad_filter: AdFilter;
  mode: "messages";
}

export interface SystemResponse {
  integrations: Record<string, string>;
  capabilities: Record<string, boolean>;
}

export interface AiSettings {
  model_name: string;
  base_url: string;
  api_key_configured: boolean;
  enabled: boolean;
  configured: boolean;
}

export interface AiSettingsInput {
  model_name: string;
  base_url: string;
  api_key?: string;
  enabled: boolean;
}

export interface AiPingResponse {
  status: "ok";
  model_name: string;
  latency_ms: number;
}

export interface MessageSettings {
  filter_ads: boolean;
  refresh_interval_seconds: number;
}

export const messageSettingsKey = ["message-settings"] as const;

export class ApiError extends Error {
  constructor(
    public readonly status: number,
    message: string,
    public readonly code?: string,
    public readonly retryAfter?: number,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`/api/v1${path}`, {
      ...options,
      credentials: "same-origin",
      headers: { Accept: "application/json", ...options.headers },
      cache: "no-store",
    });
  } catch (error) {
    if (options.signal?.aborted) throw error;
    throw new ApiError(0, "无法连接服务，请确认后端正在运行。");
  }
  if (!response.ok) {
    const body: unknown = await response.json().catch(() => null);
    const detail = body && typeof body === "object" && "detail" in body ? body.detail : null;
    if (
      detail &&
      typeof detail === "object" &&
      "message" in detail &&
      typeof detail.message === "string"
    ) {
      throw new ApiError(
        response.status,
        detail.message,
        "code" in detail && typeof detail.code === "string" ? detail.code : undefined,
        "retry_after" in detail && typeof detail.retry_after === "number"
          ? detail.retry_after
          : undefined,
      );
    }
    throw new ApiError(
      response.status,
      response.status === 422
        ? "输入格式不正确，请检查后重试。"
        : `接口暂时不可用（HTTP ${response.status}）`,
    );
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

export function write<T>(path: string, body?: unknown, method = "POST") {
  return request<T>(path, {
    method,
    headers: { "Content-Type": "application/json", "X-Smell-Request": "1" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

export const api = {
  health: (signal?: AbortSignal) => request<HealthResponse>("/health", { signal }),
  events: (signal?: AbortSignal) => request<EventsResponse>("/events", { signal }),
  system: (signal?: AbortSignal) => request<SystemResponse>("/system", { signal }),
  aiSettings: (signal?: AbortSignal) => request<AiSettings>("/settings/ai", { signal }),
  saveAiSettings: (settings: AiSettingsInput) => write<AiSettings>("/settings/ai", settings),
  pingAiSettings: () => write<AiPingResponse>("/settings/ai/ping"),
  messageSettings: (signal?: AbortSignal) =>
    request<MessageSettings>("/settings/messages", { signal }),
  saveMessageSettings: (settings: MessageSettings) =>
    write<MessageSettings>("/settings/messages", settings),
  telegramStatus: (signal?: AbortSignal) => request<TelegramStatus>("/telegram/status", { signal }),
  configureTelegram: (api_id: number, api_hash: string) =>
    write<TelegramStatus>("/telegram/config", { api_id, api_hash }),
  sendLoginCode: (phone: string) => write<TelegramStatus>("/telegram/login/code", { phone }),
  verifyLoginCode: (code: string) => write<TelegramStatus>("/telegram/login/verify", { code }),
  verifyPassword: (password: string) =>
    write<TelegramStatus>("/telegram/login/password", { password }),
  telegramLogout: () => write<TelegramStatus>("/telegram/logout"),
  telegramReconnect: () => write<TelegramStatus>("/telegram/reconnect"),
  dialogs: (cursor?: string, signal?: AbortSignal) =>
    request<{ items: TelegramDialog[]; next_cursor?: string | null }>(
      `/telegram/dialogs${cursor ? `?cursor=${encodeURIComponent(cursor)}` : ""}`,
      { signal },
    ),
  sources: (signal?: AbortSignal) => request<{ items: Source[] }>("/sources", { signal }),
  addSource: (chat_id: string) => write<unknown>("/sources", { chat_id, enabled: true }),
  toggleSource: (chat_id: string, enabled: boolean) =>
    write<unknown>(`/sources/${encodeURIComponent(chat_id)}`, { enabled }, "PATCH"),
  messages: ({
    beforeId,
    adFilter,
    limit = 20,
    signal,
  }: {
    beforeId?: string;
    adFilter?: AdFilter;
    limit?: number;
    signal?: AbortSignal;
  } = {}) => {
    const params = new URLSearchParams({ limit: String(limit) });
    if (adFilter) params.set("ad_filter", adFilter);
    if (beforeId) params.set("before_id", beforeId);
    return request<MessagesResponse>(`/messages?${params}`, { signal });
  },
};

export function errorMessage(error: unknown) {
  return error instanceof ApiError ? error.message : "操作失败，请稍后重试。";
}
