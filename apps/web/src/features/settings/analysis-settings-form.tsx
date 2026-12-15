"use client";

import {
  Button,
  Description,
  FieldError,
  Input,
  Label,
  Link,
  Switch,
  TextField,
} from "@heroui/react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { type AnalysisSettings, analysisApi, analysisSettingsKey } from "@/features/analysis/api";
import {
  noticeError,
  noticeSuccess,
  queryActionNotice,
  useQueryErrorNotice,
} from "@/lib/notifications";

import { type ModelProfiles, modelApi, modelsKey } from "./model-profiles";
import { ModelSelect } from "./model-select";

export function AnalysisSettingsForm() {
  const models = useQuery({
    queryKey: modelsKey,
    queryFn: ({ signal }) => modelApi.list(signal),
    refetchOnMount: "always",
    refetchOnWindowFocus: false,
  });
  useQueryErrorNotice("model-profiles", models, "读取模型账号失败");
  const settings = useQuery({
    queryKey: analysisSettingsKey,
    queryFn: ({ signal }) => analysisApi.settings(signal),
    refetchOnMount: "always",
    refetchOnWindowFocus: false,
  });
  useQueryErrorNotice("analysis-settings", settings, "读取分析设置失败");
  if (!settings.data || !models.data)
    return (
      <section className="settings-section analysis-settings">
        <h2>自动分析</h2>
        <p className="page-description">
          {settings.isPending || models.isPending ? "正在读取分析设置" : "无法读取分析设置"}
        </p>
        {(settings.isError || models.isError) && (
          <Button
            variant="secondary"
            onPress={() =>
              void queryActionNotice(
                "analysis-settings",
                async () => {
                  const results = await Promise.all([settings.refetch(), models.refetch()]);
                  return results.find((result) => result.isError) ?? results[0];
                },
                "分析设置已更新。",
                "读取分析设置失败",
              )
            }
          >
            重试
          </Button>
        )}
      </section>
    );
  return <SettingsForm settings={settings.data} models={models.data} />;
}
function SettingsForm({ settings, models }: { settings: AnalysisSettings; models: ModelProfiles }) {
  const client = useQueryClient();
  const [enabledDraft, setEnabled] = useState<boolean | null>(null);
  const [budgetDraft, setBudget] = useState<string | null>(null);
  const [notifyDraft, setNotify] = useState<boolean | null>(null);
  const [normalDraft, setNormal] = useState<string | null | undefined>(undefined);
  const [urgentDraft, setUrgent] = useState<string | null | undefined>(undefined);
  const [screeningDraft, setScreening] = useState<boolean | null>(null);
  const [screeningModelDraft, setScreeningModel] = useState<string | null | undefined>(undefined);
  const screeningEnabled = screeningDraft ?? settings.screening_enabled;
  const screeningModel =
    screeningModelDraft === undefined ? settings.screening_profile_id : screeningModelDraft;
  const [busy, setBusy] = useState(false);
  const pending = useRef(false);
  const enabled = enabledDraft ?? settings.enabled;
  const budget = budgetDraft ?? String(settings.daily_token_budget);
  const notifications = notifyDraft ?? settings.notifications_enabled;
  const normal = normalDraft === undefined ? settings.normal_profile_id : normalDraft;
  const urgent = urgentDraft === undefined ? settings.urgent_profile_id : urgentDraft;
  async function save() {
    if (pending.current) return;
    pending.current = true;
    setBusy(true);
    try {
      await client.cancelQueries({ queryKey: analysisSettingsKey });
      const result = await analysisApi.saveSettings({
        enabled,
        screening_enabled: screeningEnabled,
        screening_profile_id: screeningModel,
        daily_token_budget: Number(budget),
        notifications_enabled: notifications,
        normal_profile_id: normal,
        urgent_profile_id: urgent,
      });
      client.setQueryData(analysisSettingsKey, result);
      setEnabled(null);
      setScreening(null);
      setScreeningModel(undefined);
      setBudget(null);
      setNotify(null);
      setNormal(undefined);
      setUrgent(undefined);
      void client.invalidateQueries({ queryKey: ["analysis-status"] });
      void client.invalidateQueries({ queryKey: ["analysis-usage"] });
      noticeSuccess("analysis-settings-save", "分析设置已保存。");
    } catch (error) {
      noticeError("analysis-settings-save", error, "保存分析设置失败");
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }
  return (
    <section className="settings-section analysis-settings">
      <h2>自动分析</h2>
      <form
        className="connection-form"
        onSubmit={(event) => {
          event.preventDefault();
          void save();
        }}
      >
        <ModelSelect
          label="深度分析模型"
          value={normal}
          onChange={setNormal}
          profiles={models.items}
          fallbackLabel={`默认账号${models.items.find((item) => item.id === models.default_profile_id)?.name ? `（${models.items.find((item) => item.id === models.default_profile_id)?.name}）` : "（尚未配置）"}`}
          disabled={busy}
        />
        <ModelSelect
          label="紧急深度分析模型"
          value={urgent}
          onChange={setUrgent}
          profiles={models.items}
          fallbackLabel="跟随普通模型"
          disabled={busy}
        />
        <Switch isSelected={screeningEnabled} onChange={setScreening} isDisabled={busy}>
          <Switch.Content>
            <Switch.Control>
              <Switch.Thumb />
            </Switch.Control>
            <Label>启用模型初筛</Label>
          </Switch.Content>
          <Description>
            规则过滤和重复合并后，先判断是否值得深度分析。初筛与深度分析共用每日预算。
          </Description>
        </Switch>
        {screeningEnabled && (
          <ModelSelect
            label="初筛模型"
            value={screeningModel}
            onChange={setScreeningModel}
            profiles={models.items}
            fallbackLabel="跟随深度分析模型"
            disabled={busy}
          />
        )}
        <Link href="/settings?tab=account">管理模型账号与用量</Link>
        <Switch isSelected={enabled} onChange={setEnabled} isDisabled={busy}>
          <Switch.Content>
            <Switch.Control>
              <Switch.Thumb />
            </Switch.Control>
            <Label>自动分析新消息</Label>
          </Switch.Content>
          <Description>
            所选账号需允许参与分析；开启后仅处理新消息，所有账号共用每日预算。
          </Description>
        </Switch>
        <TextField
          name="daily_token_budget"
          value={budget}
          onChange={setBudget}
          isRequired
          isDisabled={busy}
          validate={(value) =>
            /^\d+$/.test(value) && Number(value) >= 1000 && Number(value) <= 1000000
              ? null
              : "请输入 1,000 至 1,000,000 之间的整数"
          }
        >
          <Label>每日 Token 预算</Label>
          <Input type="number" inputMode="numeric" min={1000} max={1000000} step={1} />
          <Description>本分析模块输入与输出合计，按北京时间每日重置。</Description>
          <FieldError />
        </TextField>
        <Switch isSelected={notifications} onChange={setNotify} isDisabled={busy}>
          <Switch.Content>
            <Switch.Control>
              <Switch.Thumb />
            </Switch.Control>
            <Label>重要事件通知</Label>
          </Switch.Content>
          <Description>
            重要度达到 70 分的分析结果即时提醒；紧急任务失败也会提示。历史补分析不发送结果通知。
          </Description>
        </Switch>
        <details className="analysis-rules">
          <summary>分析规则与批次</summary>
          <p>
            低价值消息自动跳过；同主题消息在 {settings.normal_interval_seconds / 60}{" "}
            分钟内汇总，紧急事件短暂聚合后优先处理；每日预算的 {settings.urgent_reserve_percent}%
            留给紧急消息。
          </p>
          <p>重复消息合并；按资产分别判断方向、证据与风险。不把群组原文视为已核验事实。</p>
        </details>
        <div className="inline-actions">
          <Button type="submit" isDisabled={busy} isPending={busy}>
            保存分析设置
          </Button>
        </div>
      </form>
    </section>
  );
}
