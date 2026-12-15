"use client";

import { Button, Description, Label, Spinner, Switch } from "@heroui/react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { errorMessage, request, write } from "@/lib/api";
import { noticeError, noticeSuccess, useQueryErrorNotice } from "@/lib/notifications";
import { QueueRetentionPanel } from "./queue-retention-panel";
import { RetentionDatePicker } from "./retention-date-picker";

type Counts = { messages: number; analyses: number; notifications: number; usage_calls: number };
type Preferences = {
  retention_days: 7 | 15;
  auto_cleanup: boolean;
  last_cleanup_at: string | null;
  last_result: Counts | null;
};
type Storage = {
  table_bytes: { messages: number; analyses: number };
  history_bytes: number;
  database_bytes: number;
  api_memory_bytes: number | null;
  counts: { messages: number; analyses: number };
  measured_at: string;
};
type Preview = { counts: Counts; cutoff: string; retention_days: number; generated_at: string };
const key = ["retention-settings"];
const countLabels = {
  messages: "消息",
  analyses: "分析结果",
  notifications: "关联通知",
  usage_calls: "用量记录",
};
function bytes(value: number | null | undefined) {
  if (value == null) return "暂不可用";
  if (value < 1024) return `${value} B`;
  const unit = Math.min(Math.floor(Math.log(value) / Math.log(1024)), 4);
  return `${(value / 1024 ** unit).toFixed(1)} ${["B", "KB", "MB", "GB", "TB"][unit]}`;
}
function dateTime(value: string) {
  return new Date(value).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", hour12: false });
}

export function RetentionSettingsForm() {
  const query = useQuery({
    queryKey: key,
    queryFn: ({ signal }) => request<Preferences>("/settings/retention", { signal }),
    refetchOnMount: "always",
  });
  useQueryErrorNotice("retention-query", query, "读取清理设置失败");
  if (query.isPending) return <Spinner aria-label="正在读取清理设置" />;
  if (!query.data)
    return (
      <div className="empty-state">
        <p>{errorMessage(query.error)}</p>
        <Button onPress={() => void query.refetch()}>重试</Button>
      </div>
    );
  return <RetentionForm settings={query.data} />;
}

function RetentionForm({ settings }: { settings: Preferences }) {
  const client = useQueryClient();
  const storage = useQuery({
    queryKey: ["retention-storage"],
    queryFn: ({ signal }) => request<Storage>("/settings/retention/storage", { signal }),
  });
  useQueryErrorNotice("retention-storage", storage, "读取存储占用失败");
  const [days, setDays] = useState<7 | 15>(settings.retention_days);
  const [automatic, setAutomatic] = useState(settings.auto_cleanup);
  const [mode, setMode] = useState<"expired" | "range">("expired");
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [busy, setBusy] = useState<"save" | "preview" | "cleanup" | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [confirm, setConfirm] = useState(false);
  const inFlight = useRef(false);
  const dirty = days !== settings.retention_days || automatic !== settings.auto_cleanup;
  const invalidRange = mode === "range" && (!start || !end || start > end);
  const total = preview ? Object.values(preview.counts).reduce((a, b) => a + b, 0) : 0;
  const filters = mode === "range" ? { start_date: start, end_date: end } : {};
  function resetPreview() {
    setPreview(null);
    setConfirm(false);
  }

  async function execute(action: "save" | "preview" | "cleanup") {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(action);
    try {
      if (action === "preview") {
        setPreview(null);
        setConfirm(false);
        setPreview(await write<Preview>("/settings/retention/preview", filters));
        return;
      }
      await client.cancelQueries({ queryKey: key });
      const result = await write<Preferences>(
        action === "cleanup" ? "/settings/retention/cleanup" : "/settings/retention",
        action === "cleanup" ? filters : { retention_days: days, auto_cleanup: automatic },
      );
      client.setQueryData(key, result);
      resetPreview();
      noticeSuccess(
        "retention-action",
        action === "cleanup"
          ? `清理完成：删除 ${result.last_result?.messages ?? 0} 条消息、${result.last_result?.analyses ?? 0} 条分析。`
          : "清理设置已保存。",
      );
      if (action === "cleanup") await client.invalidateQueries();
    } catch (cause) {
      noticeError(
        "retention-action",
        cause,
        action === "preview" ? "预览失败" : action === "cleanup" ? "清理失败" : "保存失败",
      );
    } finally {
      inFlight.current = false;
      setBusy(null);
    }
  }

  return (
    <section className="retention-workspace">
      <header className="retention-heading">
        <div>
          <h2>数据清理</h2>
          <p>查看占用，预览范围，让历史数据保持轻量。</p>
        </div>
        <Button
          size="sm"
          variant="secondary"
          isDisabled={storage.isFetching || !!busy}
          onPress={() => void storage.refetch()}
        >
          刷新占用
        </Button>
      </header>
      <div className="retention-stats" aria-busy={storage.isFetching}>
        {[
          [
            "历史数据存储",
            storage.data?.history_bytes,
            storage.data
              ? `${storage.data.counts.messages.toLocaleString()} 条消息 · ${storage.data.counts.analyses.toLocaleString()} 条分析`
              : "消息、分析及关联数据",
          ],
          ["消息数据", storage.data?.table_bytes.messages, "包含原文、广告分类与索引"],
          ["数据库总大小", storage.data?.database_bytes, "包含其他表、索引和可复用空间"],
          ["API 进程内存", storage.data?.api_memory_bytes, "当前进程驻留内存，不含数据库与队列"],
        ].map(([label, value, hint]) => (
          <div className="retention-stat" key={String(label)}>
            <span>{label}</span>
            <strong>
              {storage.isPending ? "读取中…" : bytes(value as number | null | undefined)}
            </strong>
            <small>{hint}</small>
          </div>
        ))}
      </div>
      {storage.isError && (
        <p role="alert" className="status-error">
          存储占用读取失败，请点击“刷新占用”重试。
        </p>
      )}
      <div className="retention-layout">
        <section className="retention-block">
          <div className="retention-block-heading">
            <span className="retention-step">01</span>
            <div>
              <h3>手动清理</h3>
              <p>先筛选和预览，再确认删除。</p>
            </div>
          </div>
          <fieldset disabled={!!busy} className="retention-options">
            <legend>清理范围</legend>
            {(
              [
                ["expired", "全部过期数据", `按已保存的 ${settings.retention_days} 天保留规则筛选`],
                ["range", "指定日期范围", "只清理所选日期内的过期数据"],
              ] as const
            ).map(([value, label, hint]) => (
              <label className="retention-option" key={value} data-selected={mode === value}>
                <input
                  type="radio"
                  name="cleanup-mode"
                  checked={mode === value}
                  onChange={() => {
                    setMode(value);
                    resetPreview();
                  }}
                />
                <span>
                  <strong>{label}</strong>
                  <small>{hint}</small>
                </span>
              </label>
            ))}
          </fieldset>
          {mode === "range" && (
            <div>
              <div className="retention-dates">
                <RetentionDatePicker
                  label="开始日期"
                  value={start}
                  max={end || undefined}
                  disabled={!!busy}
                  onChange={(value) => {
                    setStart(value);
                    resetPreview();
                  }}
                />
                <RetentionDatePicker
                  label="结束日期"
                  value={end}
                  min={start || undefined}
                  disabled={!!busy}
                  onChange={(value) => {
                    setEnd(value);
                    resetPreview();
                  }}
                />
              </div>
              <p className="retention-help">
                北京时间，包含结束当天。消息按发布时间、分析及用量按创建时间筛选；通知随分析清理。
              </p>
              {start && end && start > end && (
                <p role="alert" className="status-error">
                  结束日期不能早于开始日期。
                </p>
              )}
            </div>
          )}
          <div className="retention-protection">
            始终保留最近 {settings.retention_days} 天的数据，以及正在分析的关联消息。
          </div>
          <Button
            variant="secondary"
            isDisabled={!!busy || dirty || invalidRange}
            isPending={busy === "preview"}
            onPress={() => void execute("preview")}
          >
            预览可清理数据
          </Button>
          {dirty && <p className="retention-help">保留规则已修改，请先保存再预览。</p>}
          <div className="retention-preview" aria-live="polite">
            {preview ? (
              <>
                <div className="retention-preview-title">
                  <strong>
                    {total ? `预计清理 ${total.toLocaleString()} 条记录` : "当前范围无需清理"}
                  </strong>
                  <span>只统计可安全删除的数据</span>
                </div>
                <div className="retention-counts">
                  {(Object.keys(countLabels) as (keyof Counts)[]).map((name) => (
                    <div key={name}>
                      <strong>{preview.counts[name].toLocaleString()}</strong>
                      <span>{countLabels[name]}</span>
                    </div>
                  ))}
                </div>
                <p className="retention-help">
                  保护时间：{dateTime(preview.cutoff)} 之后。预览于 {dateTime(preview.generated_at)}
                  ，执行时重新核算，以实际结果为准。
                </p>
              </>
            ) : (
              <p className="retention-help">
                {busy === "preview"
                  ? "正在计算可清理数量…"
                  : "选择范围后点击预览，查看各类数据的清理数量。"}
              </p>
            )}
          </div>
          {preview && total > 0 && !confirm && (
            <div className="retention-footer">
              <span>删除后无法恢复</span>
              <Button isDisabled={!!busy || dirty} onPress={() => setConfirm(true)}>
                清理这些数据
              </Button>
            </div>
          )}
          {confirm && preview && (
            <div className="retention-confirm" role="alert">
              <strong>确认清理{mode === "range" ? ` ${start} 至 ${end}` : "全部过期"}数据？</strong>
              <p>
                预计删除 {total.toLocaleString()} 条记录，其中 {preview.counts.messages} 条消息、
                {preview.counts.analyses} 条分析。此操作无法撤销。
              </p>
              <div className="inline-actions">
                <Button
                  isDisabled={!!busy || dirty}
                  isPending={busy === "cleanup"}
                  onPress={() => void execute("cleanup")}
                >
                  确认删除
                </Button>
                <Button variant="secondary" isDisabled={!!busy} onPress={() => setConfirm(false)}>
                  取消
                </Button>
              </div>
            </div>
          )}
        </section>
        <div className="retention-sidebar">
          <section className="retention-block">
            <div className="retention-block-heading">
              <span className="retention-step">02</span>
              <div>
                <h3>保留与自动清理</h3>
                <p>为手动和自动清理设置保护期限。</p>
              </div>
            </div>
            <fieldset disabled={!!busy} className="retention-period">
              <legend>保留最近</legend>
              {([7, 15] as const).map((value) => (
                <label key={value} data-selected={days === value}>
                  <input
                    type="radio"
                    name="retention-days"
                    checked={days === value}
                    onChange={() => {
                      setDays(value);
                      resetPreview();
                    }}
                  />
                  <span>{value} 天</span>
                </label>
              ))}
            </fieldset>
            <Switch
              isSelected={automatic}
              isDisabled={!!busy}
              onChange={(value) => {
                setAutomatic(value);
                resetPreview();
              }}
            >
              <Switch.Content>
                <Switch.Control>
                  <Switch.Thumb />
                </Switch.Control>
                <Label>每天自动清理</Label>
              </Switch.Content>
              <Description>
                服务运行时每天执行一次，重启后补上到期清理。日期筛选仅用于手动清理。
              </Description>
            </Switch>
            <Button
              isDisabled={!!busy || !dirty}
              isPending={busy === "save"}
              onPress={() => void execute("save")}
            >
              {dirty ? "保存规则" : "规则已保存"}
            </Button>
          </section>
          <section className="retention-block retention-history">
            <h3>最近一次清理</h3>
            {settings.last_cleanup_at ? (
              <>
                <p>{dateTime(settings.last_cleanup_at)}</p>
                <dl>
                  <div>
                    <dt>消息</dt>
                    <dd>{settings.last_result?.messages ?? 0} 条</dd>
                  </div>
                  <div>
                    <dt>分析结果</dt>
                    <dd>{settings.last_result?.analyses ?? 0} 条</dd>
                  </div>
                </dl>
              </>
            ) : (
              <p>尚未执行清理。完成后会在这里显示时间与结果。</p>
            )}
          </section>
        </div>
      </div>
      <QueueRetentionPanel
        key={`${mode}:${start}:${end}:${settings.retention_days}:${dirty}`}
        filters={filters}
        disabled={!!busy || dirty || invalidRange}
        rangeLabel={mode === "range" ? `${start || "待选"} 至 ${end || "待选"}` : "全部过期数据"}
        days={settings.retention_days}
      />
      <p className="retention-help">
        存储统计包含索引及已分配空间；删除后空间可被数据库复用，磁盘占用不一定立即下降。清理历史不会直接释放进程内存。Redis
        队列使用上方独立的清理入口。
        {storage.data && ` 统计于 ${dateTime(storage.data.measured_at)}。`}
      </p>
    </section>
  );
}
