"use client";

import {
  Button,
  Description,
  FieldError,
  Input,
  Label,
  Spinner,
  Switch,
  TextField,
} from "@heroui/react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { api, errorMessage, type MessageSettings, messageSettingsKey } from "@/lib/api";
import {
  noticeError,
  noticeSuccess,
  queryActionNotice,
  useQueryErrorNotice,
} from "@/lib/notifications";

export function MessageSettingsForm() {
  const settings = useQuery({
    queryKey: messageSettingsKey,
    queryFn: ({ signal }) => api.messageSettings(signal),
    refetchOnMount: "always",
    refetchOnWindowFocus: false,
  });
  useQueryErrorNotice("message-settings-query", settings, "读取消息设置失败");

  if (settings.isPending)
    return (
      <div className="empty-state">
        <Spinner size="sm" aria-label="正在读取消息设置" />
        <p className="page-description">正在读取消息设置</p>
      </div>
    );

  if (!settings.data)
    return (
      <div className="empty-state">
        <p className="page-description">{errorMessage(settings.error)}</p>
        <Button
          variant="secondary"
          onPress={() =>
            void queryActionNotice(
              "message-settings-query",
              () => settings.refetch(),
              "消息设置已更新。",
              "读取消息设置失败",
            )
          }
        >
          重试
        </Button>
      </div>
    );

  return <PreferencesForm settings={settings.data} />;
}

function PreferencesForm({ settings }: { settings: MessageSettings }) {
  const client = useQueryClient();
  const [filterDraft, setFilterDraft] = useState<boolean | null>(null);
  const [intervalDraft, setIntervalDraft] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);
  const filterAds = filterDraft ?? settings.filter_ads;
  const interval = intervalDraft ?? String(settings.refresh_interval_seconds);

  async function save() {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    try {
      await client.cancelQueries({ queryKey: messageSettingsKey });
      const result = await api.saveMessageSettings({
        filter_ads: filterAds,
        refresh_interval_seconds: Number(interval),
      });
      client.setQueryData(messageSettingsKey, result);
      setFilterDraft(null);
      setIntervalDraft(null);
      noticeSuccess("message-settings-save", "消息设置已保存。");
    } catch (cause) {
      noticeError("message-settings-save", cause, "保存消息设置失败");
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }

  return (
    <section className="settings-section message-settings">
      <h2>消息偏好</h2>
      <form
        className="connection-form"
        onSubmit={(event) => {
          event.preventDefault();
          void save();
        }}
      >
        <Switch isSelected={filterAds} isDisabled={busy} onChange={setFilterDraft}>
          <Switch.Content>
            <Switch.Control>
              <Switch.Thumb />
            </Switch.Control>
            <Label>过滤广告</Label>
          </Switch.Content>
          <Description>规则识别，可能误判；不消耗 Token，不删除原文。</Description>
        </Switch>
        <TextField
          name="refresh_interval_seconds"
          value={interval}
          onChange={setIntervalDraft}
          isRequired
          isDisabled={busy}
          validate={(value) => {
            const seconds = Number(value);
            return /^\d+$/.test(value) &&
              (seconds === 0 || (Number.isInteger(seconds) && seconds >= 5 && seconds <= 3600))
              ? null
              : "请输入 0，或 5 至 3600 之间的整数";
          }}
        >
          <Label>刷新间隔（秒）</Label>
          <Input type="number" inputMode="numeric" min={0} max={3600} step={1} />
          <Description>0 表示手动刷新；阅读历史或详情时暂缓自动更新。</Description>
          <FieldError />
        </TextField>
        <div className="inline-actions">
          <Button type="submit" isDisabled={busy} isPending={busy}>
            保存
          </Button>
        </div>
      </form>
    </section>
  );
}
