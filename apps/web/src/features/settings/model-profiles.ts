import { type AiPingResponse, request, write } from "@/lib/api";

export interface ModelProfile {
  id: string;
  name: string;
  model_name: string;
  base_url: string;
  enabled: boolean;
  configured: boolean;
  api_key_configured: boolean;
  credential_version: string;
}
export interface ModelProfiles {
  items: ModelProfile[];
  default_profile_id: string | null;
}
export interface ProfileInput {
  name: string;
  model_name: string;
  base_url: string;
  enabled: boolean;
  api_key?: string;
}
export const modelsKey = ["model-profiles"] as const;
export const modelApi = {
  list: (signal?: AbortSignal) => request<ModelProfiles>("/settings/models", { signal }),
  save: (id: string | null, input: ProfileInput) =>
    write<ModelProfile>(
      id ? `/settings/models/${encodeURIComponent(id)}` : "/settings/models",
      input,
    ),
  ping: (id: string) => write<AiPingResponse>(`/settings/models/${encodeURIComponent(id)}/ping`),
  delete: (id: string) =>
    write<{ deleted: true }>(`/settings/models/${encodeURIComponent(id)}/delete`),
};
