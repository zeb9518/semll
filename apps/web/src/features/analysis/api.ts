import { request, write } from "@/lib/api";

export interface AnalysisSettingsInput {
  enabled: boolean;
  daily_token_budget: number;
  notifications_enabled: boolean;
  screening_enabled: boolean;
  screening_profile_id: string | null;
  normal_profile_id: string | null;
  urgent_profile_id: string | null;
}
export interface AnalysisSettings extends AnalysisSettingsInput {
  timezone: string;
  urgent_reserve_percent: number;
  normal_interval_seconds: number;
  low_interval_seconds: number;
  batch_size: number;
}
export interface AnalysisStatus {
  enabled: boolean;
  model_ready: boolean;
  normal_model_ready: boolean;
  worker_state: "running" | "offline";
  worker_last_seen_at: string | null;
  queue: { pending: number; processing: number; budget_wait: number; failed: number };
  message: string | null;
}
export const analysisSettingsKey = ["analysis-settings"] as const;
export const analysisApi = {
  settings: (signal?: AbortSignal) => request<AnalysisSettings>("/settings/analysis", { signal }),
  saveSettings: (input: AnalysisSettingsInput) =>
    write<AnalysisSettings>("/settings/analysis", input),
  events: (
    cursor: string | undefined,
    urgentOnly: boolean,
    signal?: AbortSignal,
    showTasks = false,
  ) => {
    const params = new URLSearchParams({ limit: "20" });
    if (!showTasks) params.set("status", "completed");
    if (cursor) params.set("cursor", cursor);
    if (urgentOnly) params.set("urgency", "urgent");
    return request<{ items: AnalysisEvent[]; total: number; next_cursor: string | null }>(
      `/analysis/events?${params}`,
      { signal },
    );
  },
  event: (id: string, signal?: AbortSignal) =>
    request<AnalysisEventDetail>(`/analysis/events/${encodeURIComponent(id)}`, { signal }),
  usageOverview: (signal?: AbortSignal) => request<AnalysisUsage>("/analysis/usage", { signal }),
  backfill: (input: BackfillInput) => write<BackfillResponse>("/analysis/backfill", input),
  usage: ({
    profileId,
    credentialVersion,
    signal,
  }: {
    profileId: string;
    credentialVersion: string;
    signal?: AbortSignal;
  }) => {
    const params = new URLSearchParams({
      profile_id: profileId,
      credential_version: credentialVersion,
    });
    return request<AnalysisUsage>(`/analysis/usage?${params}`, { signal });
  },
  notifications: (afterId = "0", unreadOnly = false, signal?: AbortSignal) =>
    request<NotificationsResponse>(
      `/analysis/notifications?after_id=${encodeURIComponent(afterId)}&limit=50${unreadOnly ? "&unread_only=true" : ""}`,
      { signal },
    ),
  readAllNotifications: () =>
    write<{ updated: number; read_at: string }>("/analysis/notifications/read-all"),
  readNotification: (id: string) =>
    write<{ id: string; read_at: string }>(
      `/analysis/notifications/${encodeURIComponent(id)}/read`,
    ),
  status: (signal?: AbortSignal) => request<AnalysisStatus>("/analysis/status", { signal }),
};

export interface AnalysisUsage {
  profile_id: string | null;
  credential_version: string | null;
  day: string;
  timezone: string;
  budget_tokens: number;
  urgent_reserve_tokens: number;
  consumed_tokens: number;
  reserved_tokens: number;
  total_accounted_tokens: number;
  remaining_tokens: number;
  regular_remaining_tokens: number;
  input_tokens: number;
  output_tokens: number;
  estimated_tokens: number;
  screening_calls: number;
  analysis_calls: number;
  screening_tokens: number;
  calls_completed: number;
  calls_failed: number;
  duplicate_messages: number;
  skipped_messages: number;
}
export interface AnalysisNotification {
  id: string;
  event_id: string;
  title: string;
  message: string;
  created_at: string;
  read_at: string | null;
}
export interface NotificationsResponse {
  items: AnalysisNotification[];
  next_cursor: string | null;
  unread_count: number;
}

export type Sentiment = "bullish" | "bearish" | "neutral" | "mixed" | "uncertain";
export type Market = "crypto" | "us_stock" | "market";
export type EventStatus =
  | "pending"
  | "processing"
  | "completed"
  | "failed"
  | "budget_wait"
  | "cancelled";
export interface AnalysisResult {
  title: string;
  summary: string;
  sentiment: Sentiment;
  importance: number;
  confidence: number;
  horizon: "short" | "medium" | "long" | "unknown";
  impacts: {
    market: Market;
    symbol: string | null;
    name: string;
    sentiment: Sentiment;
    reason: string;
  }[];
  evidence: string[];
  risks: string[];
  source_status: "unverified";
}
export interface AnalysisEvent {
  screening: {
    priority: "high" | "medium" | "low";
    escalate: boolean;
    uncertain: boolean;
    reason: string;
    model_name: string;
  } | null;
  id: string;
  status: EventStatus;
  urgency: "urgent" | "normal" | "low";
  title: string;
  summary: string;
  result: AnalysisResult | null;
  input_truncated: boolean;
  is_backfill: boolean;
  source_count: number;
  message_count: number;
  created_at: string;
  published_at: string | null;
  completed_at: string | null;
  error: string | null;
}
export interface AnalysisEventDetail extends AnalysisEvent {
  raw_text: string;
  sources_has_more: boolean;
  sources: {
    raw_message_id: string;
    chat_id: string;
    message_id: string;
    source: string;
    published_at: string;
  }[];
}

export interface BackfillInput {
  hours: 24 | 168 | 720 | null;
  cursor: string | null;
}
export interface BackfillResponse {
  scanned: number;
  queued: number;
  duplicates: number;
  already_linked: number;
  filtered: number;
  next_cursor: string | null;
  has_more: boolean;
}
