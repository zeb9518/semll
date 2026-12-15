"use client";

import { Button } from "@heroui/react";
import { useQuery } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import { useState } from "react";
import { UsagePanel } from "@/features/analysis/usage-panel";
import { queryActionNotice, useQueryErrorNotice } from "@/lib/notifications";
import { ModelProfileForm } from "./model-profile-form";
import { modelApi, modelsKey } from "./model-profiles";
import { ModelSelect } from "./model-select";

export function AccountSettings() {
  const models = useQuery({
    queryKey: modelsKey,
    queryFn: ({ signal }) => modelApi.list(signal),
    refetchOnMount: "always",
    refetchOnWindowFocus: false,
  });
  const [selection, setSelection] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useQueryErrorNotice("model-profiles", models, "读取模型账号失败");
  if (!models.data)
    return (
      <div className="empty-state">
        <p className="page-description">
          {models.isPending ? "正在读取模型账号" : "无法读取模型账号"}
        </p>
        {models.isError && (
          <Button
            variant="secondary"
            onPress={() =>
              void queryActionNotice(
                "model-profiles",
                () => models.refetch(),
                "模型账号已更新。",
                "读取模型账号失败",
              )
            }
          >
            重试
          </Button>
        )}
      </div>
    );
  const data = models.data;
  const profile =
    selection === "__new__"
      ? null
      : (data.items.find((item) => item.id === (selection ?? data.default_profile_id)) ??
        data.items[0] ??
        null);
  return (
    <div className="account-settings">
      <section className="account-picker" aria-label="模型账号管理">
        <div className="account-picker-heading">
          <div className="account-picker-title">
            <h2>模型账号</h2>
            <span className="page-description">{data.items.length} 个账号</span>
          </div>
          {selection === "__new__" && data.items.length > 0 ? (
            <Button
              size="sm"
              variant="tertiary"
              isDisabled={busy}
              onPress={() => setSelection(null)}
            >
              取消新增
            </Button>
          ) : (
            <Button
              size="sm"
              variant="secondary"
              isDisabled={busy || data.items.length >= 20}
              onPress={() => setSelection("__new__")}
            >
              <Plus size={15} aria-hidden="true" />
              新增账号
            </Button>
          )}
        </div>
        {selection !== "__new__" && data.items.length > 0 && (
          <ModelSelect
            label="模型账号"
            hideLabel
            value={profile?.id ?? null}
            onChange={setSelection}
            profiles={data.items}
            disabled={busy}
          />
        )}
      </section>
      <ModelProfileForm
        key={profile?.id ?? "new"}
        profile={profile}
        canDelete={data.items.length > 1}
        onSaved={setSelection}
        onDeleted={() => setSelection(null)}
        onBusyChange={setBusy}
      />
      {profile && (
        <UsagePanel profileId={profile.id} credentialVersion={profile.credential_version} />
      )}
    </div>
  );
}
