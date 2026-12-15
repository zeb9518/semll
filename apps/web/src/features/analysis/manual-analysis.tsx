"use client";

import { Button, Label, Link, ListBox, Modal, Select } from "@heroui/react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import {
  noticeError,
  noticeSuccess,
  queryActionNotice,
  useQueryErrorNotice,
} from "@/lib/notifications";
import { analysisApi, type BackfillResponse } from "./api";
import { validNextCursor } from "./presentation";

const ranges = [
  { id: "24", label: "最近 24 小时", hours: 24 },
  { id: "168", label: "最近 7 天", hours: 168 },
  { id: "720", label: "最近 30 天", hours: 720 },
  { id: "all", label: "全部历史", hours: null },
] as const;

export function ManualAnalysis({ onQueued }: { onQueued: () => void }) {
  const client = useQueryClient();
  const [open, setOpen] = useState(false);
  const [range, setRange] = useState("168");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<BackfillResponse | null>(null);
  const [lastCursor, setLastCursor] = useState<string | undefined>(undefined);
  const [visited, setVisited] = useState<string[]>([]);
  const pending = useRef(false);
  const status = useQuery({
    queryKey: ["analysis-status"],
    queryFn: ({ signal }) => analysisApi.status(signal),
    enabled: open,
    refetchOnWindowFocus: false,
  });
  const usage = useQuery({
    queryKey: ["analysis-usage", "overview"],
    queryFn: ({ signal }) => analysisApi.usageOverview(signal),
    enabled: open,
    refetchOnWindowFocus: false,
  });
  useQueryErrorNotice(
    "analysis-manual-usage",
    { ...usage, isError: open && usage.isError, isSuccess: open && usage.isSuccess },
    "读取普通分析额度失败",
  );
  const allowed = status.data?.enabled && status.data.normal_model_ready;
  const continues = result?.has_more === true;
  const canContinue = result !== null && validNextCursor(lastCursor, result.next_cursor, visited);

  function show() {
    setOpen(true);
    void client.invalidateQueries({ queryKey: ["analysis-status"] });
    void client.invalidateQueries({ queryKey: ["analysis-usage", "overview"] });
  }
  async function start() {
    if (pending.current || !allowed || (continues && !canContinue)) return;
    const cursor = continues ? result.next_cursor : null;
    const hours = ranges.find((item) => item.id === range)?.hours ?? (range === "all" ? null : 168);
    pending.current = true;
    setBusy(true);
    try {
      const response = await analysisApi.backfill({ hours, cursor });
      setResult(response);
      setLastCursor(cursor ?? undefined);
      setVisited((old) => (cursor ? [...old, cursor] : []));
      onQueued();
      void client.invalidateQueries({ queryKey: ["analysis-events"] });
      void client.invalidateQueries({ queryKey: ["analysis-status"] });
      void client.invalidateQueries({ queryKey: ["analysis-usage"] });
      noticeSuccess(
        "analysis-backfill",
        response.queued > 0 ? "已加入普通分析队列" : "本批历史消息已扫描",
        `扫描 ${response.scanned} 条 · 新排队 ${response.queued} · 过滤 ${response.filtered} · 重复复用 ${response.duplicates} · 已关联 ${response.already_linked}`,
      );
    } catch (error) {
      noticeError("analysis-backfill", error, "历史消息排队失败");
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }
  const blocked = !status.data
    ? "暂时无法确认分析状态。"
    : !status.data.enabled
      ? "请先在 AI 设置中开启自动分析。"
      : !status.data.normal_model_ready
        ? "普通模型尚未就绪，请检查账号配置与启用状态。"
        : null;
  return (
    <>
      <Button size="sm" variant="secondary" onPress={show}>
        手动分析
      </Button>
      <Modal.Backdrop variant="opaque" isOpen={open} onOpenChange={setOpen}>
        <Modal.Container size="md" placement="center" scroll="inside">
          <Modal.Dialog className="message-detail manual-analysis-dialog">
            <Modal.CloseTrigger aria-label="关闭手动分析" />
            <Modal.Header className="message-detail-header">
              <Modal.Heading>手动分析历史消息</Modal.Heading>
              <p className="page-description">先在本地过滤、去重，再按普通优先级排队。</p>
            </Modal.Header>
            <Modal.Body className="message-detail-body manual-analysis-body">
              <Select
                fullWidth
                value={range}
                isDisabled={busy}
                onChange={(key) => {
                  if (typeof key === "string") {
                    setRange(key);
                    setResult(null);
                    setLastCursor(undefined);
                    setVisited([]);
                  }
                }}
              >
                <Label>消息范围</Label>
                <Select.Trigger>
                  <Select.Value />
                  <Select.Indicator />
                </Select.Trigger>
                <Select.Popover>
                  <ListBox>
                    {ranges.map((item) => (
                      <ListBox.Item id={item.id} key={item.id} textValue={item.label}>
                        {item.label}
                        <ListBox.ItemIndicator />
                      </ListBox.Item>
                    ))}
                  </ListBox>
                </Select.Popover>
              </Select>
              <p className="page-description">
                每次最多扫描 100 条原文、新增 10 项分析。任务立即排入普通队列，共用每日预算，保留
                20% 紧急额度，不触发紧急通知。
              </p>
              <div className="manual-budget">
                <p>
                  {usage.data
                    ? `当前普通剩余额度 ${usage.data.regular_remaining_tokens.toLocaleString("zh-CN")} Token`
                    : usage.isPending
                      ? "正在读取普通剩余额度"
                      : "暂时无法读取普通剩余额度"}
                </p>
                {usage.data && usage.data.regular_remaining_tokens === 0 && (
                  <p className="page-description">普通额度已用尽，新任务将等待可用预算。</p>
                )}
                {usage.isError && (
                  <Button
                    size="sm"
                    variant="tertiary"
                    onPress={() =>
                      void queryActionNotice(
                        "analysis-manual-usage",
                        () => usage.refetch(),
                        "额度已更新。",
                        "读取普通分析额度失败",
                      )
                    }
                  >
                    重试读取额度
                  </Button>
                )}
              </div>
              {blocked && (
                <p className="page-description">
                  {status.isPending ? "正在读取分析状态" : blocked}{" "}
                  <Link href="/settings?tab=ai">查看 AI 设置</Link>
                </p>
              )}
              {status.data?.worker_state === "offline" && (
                <p className="page-description">分析服务当前离线，排队任务将在服务恢复后处理。</p>
              )}
              {result && (
                <div className="manual-batch-summary">
                  <dl className="manual-batch-values">
                    <div>
                      <dt>本批扫描</dt>
                      <dd>{result.scanned} 条</dd>
                    </div>
                    <div>
                      <dt>新增排队</dt>
                      <dd>{result.queued} 项</dd>
                    </div>
                    <div>
                      <dt>过滤</dt>
                      <dd>{result.filtered} 条</dd>
                    </div>
                    <div>
                      <dt>重复复用</dt>
                      <dd>{result.duplicates} 条</dd>
                    </div>
                    <div>
                      <dt>已关联</dt>
                      <dd>{result.already_linked} 条</dd>
                    </div>
                  </dl>
                  <p className="page-description">
                    {continues
                      ? canContinue
                        ? "仍有更早消息，点击继续才会扫描下一批。"
                        : "续查位置无效，请重新选择范围。"
                      : "所选范围已扫描完。"}{" "}
                    排队不代表分析已完成。
                  </p>
                </div>
              )}
            </Modal.Body>
            <Modal.Footer>
              <Button
                isDisabled={busy || !allowed || (continues && !canContinue)}
                isPending={busy}
                onPress={() => void start()}
              >
                {continues ? "继续分析更早消息" : result ? "重新扫描最新消息" : "开始分析"}
              </Button>
            </Modal.Footer>
          </Modal.Dialog>
        </Modal.Container>
      </Modal.Backdrop>
    </>
  );
}
