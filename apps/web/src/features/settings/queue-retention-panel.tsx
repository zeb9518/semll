"use client";

import { Button } from "@heroui/react";
import { useQuery } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { request, write } from "@/lib/api";
import { noticeError, noticeSuccess, useQueryErrorNotice } from "@/lib/notifications";

type Result = { count: number; inspected: number; generated_at: string };
type QueueStorage = {
  stream_bytes: number;
  dead_letter_bytes: number;
  redis_memory_bytes: number | null;
  aof_bytes: number | null;
  entries: number;
  dead_letter_entries: number;
  groups: { name: string; pending: number; lag: number | null }[];
  cleanup_available: boolean;
  last_cleanup: Result | null;
};
function bytes(value: number | null | undefined) {
  if (value == null) return "暂不可用";
  if (value < 1024) return `${value} B`;
  const power = Math.min(Math.floor(Math.log(value) / Math.log(1024)), 4);
  return `${(value / 1024 ** power).toFixed(1)} ${["B", "KB", "MB", "GB", "TB"][power]}`;
}

export function QueueRetentionPanel({
  filters,
  disabled,
  rangeLabel,
  days,
}: {
  filters: { start_date?: string; end_date?: string };
  disabled: boolean;
  rangeLabel: string;
  days: number;
}) {
  const query = useQuery({
    queryKey: ["queue-retention-storage"],
    queryFn: ({ signal }) => request<QueueStorage>("/settings/retention/queue/storage", { signal }),
    refetchOnMount: "always",
  });
  useQueryErrorNotice("queue-storage", query, "读取 Redis 占用失败");
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);
  const [preview, setPreview] = useState<Result | null>(null);
  const [confirm, setConfirm] = useState(false);
  const [result, setResult] = useState<Result | null>(null);
  async function run(cleanup: boolean) {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setConfirm(false);
    setPreview(null);
    try {
      const response = await write<Result>(
        `/settings/retention/queue/${cleanup ? "cleanup" : "preview"}`,
        filters,
      );
      if (cleanup) {
        setResult(response);
        noticeSuccess("queue-cleanup", `已清理 ${response.count} 条已处理的队列历史记录。`);
        await query.refetch();
      } else setPreview(response);
    } catch (cause) {
      noticeError("queue-cleanup", cause, cleanup ? "队列清理未完成" : "队列预览失败");
      if (cleanup) await query.refetch();
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }
  const last = result ?? query.data?.last_cleanup;
  return (
    <section className="retention-block queue-retention">
      <div className="retention-heading">
        <div>
          <h3>Redis 队列</h3>
          <p>清理已完成的历史记录，保留仍在等待处理的消息。</p>
        </div>
        <Button
          size="sm"
          variant="secondary"
          isDisabled={busy || query.isFetching}
          onPress={() => void query.refetch()}
        >
          刷新队列
        </Button>
      </div>
      <div className="retention-stats">
        {[
          [
            "采集队列内存",
            query.data?.stream_bytes,
            `${query.data?.entries.toLocaleString() ?? "—"} 条记录（含已处理历史）`,
          ],
          [
            "死信队列内存",
            query.data?.dead_letter_bytes,
            `${query.data?.dead_letter_entries.toLocaleString() ?? "—"} 条异常记录，仅统计、不清理`,
          ],
          ["Redis 总内存", query.data?.redis_memory_bytes, "整个 Redis 实例，不仅是采集队列"],
          ["AOF 文件大小", query.data?.aof_bytes, "实例级持久化文件，清理后不一定立即缩小"],
        ].map(([label, value, hint]) => (
          <div className="retention-stat" key={String(label)}>
            <span>{label}</span>
            <strong>
              {query.isPending ? "读取中…" : bytes(value as number | null | undefined)}
            </strong>
            <small>{hint}</small>
          </div>
        ))}
      </div>
      {query.isError && (
        <p className="status-error" role="alert">
          Redis 暂不可用，请刷新重试。数据库清理仍可独立使用。
        </p>
      )}
      {!!query.data?.groups.length && (
        <div className="queue-groups">
          {query.data.groups.map((group) => (
            <div key={group.name}>
              <span>{group.name}</span>
              <span>
                待确认 / 处理中 <strong>{group.pending}</strong>
              </span>
              <span>
                未消费 <strong>{group.lag ?? "未知"}</strong>
              </span>
            </div>
          ))}
        </div>
      )}
      <p className="retention-protection">
        仅删除所有消费组均已确认完成、且入队超过 {days}{" "}
        天的记录。未消费、待确认和处理中消息不会删除。
      </p>
      <div className="retention-footer">
        <span>当前范围：{rangeLabel} · 按入队时间筛选</span>
        <Button
          variant="secondary"
          isDisabled={disabled || busy || !query.data?.cleanup_available}
          isPending={busy}
          onPress={() => void run(false)}
        >
          预览队列清理
        </Button>
      </div>
      {disabled && <p className="retention-help">请先补全上方日期范围并保存保留规则。</p>}
      {query.data && !query.data.cleanup_available && (
        <p className="retention-help">尚无法确认采集消费组状态，已暂停清理以保护队列记录。</p>
      )}
      {preview && (
        <div className="retention-preview" aria-live="polite">
          <strong>可清理 {preview.count.toLocaleString()} 条已处理历史记录</strong>
          <p className="retention-help">
            已检查范围内 {preview.inspected.toLocaleString()}{" "}
            条记录；执行时会再次核验消费状态，以实际清理数量为准。
          </p>
          {preview.count > 0 && !confirm && (
            <Button
              className="queue-cleanup-action"
              isDisabled={disabled || busy}
              onPress={() => setConfirm(true)}
            >
              清理队列历史
            </Button>
          )}
        </div>
      )}
      {confirm && preview && (
        <div className="retention-confirm" role="alert">
          <strong>确认清理 {preview.count.toLocaleString()} 条已处理的队列历史记录？</strong>
          <p>只删除 Redis 中的历史副本，不删除数据库消息和分析。此操作无法撤销。</p>
          <div className="inline-actions">
            <Button isDisabled={disabled || busy} onPress={() => void run(true)}>
              确认清理队列
            </Button>
            <Button variant="secondary" isDisabled={busy} onPress={() => setConfirm(false)}>
              取消
            </Button>
          </div>
        </div>
      )}
      {last && (
        <p className="retention-help" aria-live="polite">
          上次队列清理：
          {new Date(last.generated_at).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" })}
          ，实际删除 {last.count} 条。
        </p>
      )}
      <p className="retention-help">
        开启“每天自动清理”后，队列也会按保留期限定期清理。队列清理分批执行；服务中断时已完成批次不会回滚，可重新预览后继续。
      </p>
    </section>
  );
}
