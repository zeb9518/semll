"use client";

import { Button, Card, Chip, Link } from "@heroui/react";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { queryActionNotice, useQueryErrorNotice } from "@/lib/notifications";
import { AnalysisDetails } from "./analysis-details";
import { analysisApi } from "./api";
import { ManualAnalysis } from "./manual-analysis";
import { availability, marketLabels, statusLabels, validNextCursor } from "./presentation";
import { SentimentChip } from "./sentiment-chip";

export function AnalysisList() {
  const [showTasks, setShowTasks] = useState(false);
  const [urgentOnly, setUrgentOnly] = useState(false);
  const [cursors, setCursors] = useState<(string | undefined)[]>([undefined]);
  const [eventId, setEventId] = useState<string | null>(null);
  const cursor = cursors[cursors.length - 1];
  const status = useQuery({
    queryKey: ["analysis-status"],
    queryFn: ({ signal }) => analysisApi.status(signal),
    refetchInterval: 15000,
    refetchOnWindowFocus: false,
  });
  const events = useQuery({
    queryKey: ["analysis-events", urgentOnly, cursor, showTasks],
    queryFn: ({ signal }) => analysisApi.events(cursor, urgentOnly, signal, showTasks),
    refetchInterval: cursor === undefined && eventId === null ? 10000 : false,
    refetchOnWindowFocus: false,
  });
  useQueryErrorNotice("analysis-status", status, "读取分析状态失败");
  useQueryErrorNotice("analysis-events", events, "读取分析列表失败");
  const data = events.data;
  return (
    <section className="analysis-list">
      <div className="analysis-toolbar">
        <p className="page-description">
          {status.data
            ? availability(status.data)
            : status.isError
              ? "暂时无法读取分析状态。"
              : "正在读取分析状态"}
        </p>
        <div className="inline-actions">
          <Button
            size="sm"
            variant="tertiary"
            aria-pressed={showTasks}
            onPress={() => {
              setShowTasks(!showTasks);
              setCursors([undefined]);
            }}
          >
            {showTasks ? "返回分析结果" : "查看任务记录"}
          </Button>
          <ManualAnalysis
            onQueued={() => {
              setUrgentOnly(false);
              setShowTasks(true);
              setCursors([undefined]);
              window.scrollTo(0, 0);
            }}
          />
          <Button
            size="sm"
            variant="tertiary"
            aria-pressed={urgentOnly}
            onPress={() => {
              setUrgentOnly(!urgentOnly);
              setCursors([undefined]);
            }}
          >
            {urgentOnly ? "全部消息" : "仅看紧急"}
          </Button>
          <Button
            size="sm"
            variant="tertiary"
            isDisabled={events.isFetching}
            onPress={() =>
              void queryActionNotice(
                "analysis-events",
                () => events.refetch(),
                "分析列表已更新。",
                "读取分析列表失败",
              )
            }
          >
            刷新
          </Button>
        </div>
      </div>
      {!data ? (
        <div className="empty-state">
          <h2>{events.isPending ? "正在读取分析" : "无法读取分析列表"}</h2>
          {events.isError && (
            <Button
              variant="secondary"
              onPress={() =>
                void queryActionNotice(
                  "analysis-events",
                  () => events.refetch(),
                  "分析列表已更新。",
                  "读取分析列表失败",
                )
              }
            >
              重试
            </Button>
          )}
        </div>
      ) : data.items.length === 0 ? (
        <div className="empty-state">
          <h2>{urgentOnly ? "暂无紧急分析" : "暂无分析结果"}</h2>
          <p className="page-description">
            先过滤低价值内容，再汇总相关消息；等待预算和失败原因可在“查看任务记录”中查看。
          </p>
          <Link href="/settings?tab=ai">查看分析设置</Link>
        </div>
      ) : (
        <div className="analysis-rows">
          {data.items.map((event) => {
            const result = event.result;
            const assets = [
              ...new Set(
                [
                  ...(result?.impacts.filter((impact) => impact.symbol) ?? []),
                  ...(result?.impacts.filter((impact) => !impact.symbol) ?? []),
                ].map(
                  (impact) =>
                    `${marketLabels[impact.market]}${impact.symbol ? ` · ${impact.symbol}` : ""}`,
                ),
              ),
            ].slice(0, 3);
            const publishedAt = event.published_at || event.created_at;
            return (
              <Card
                role="article"
                className="analysis-row"
                key={event.id}
                data-analysis-id={event.id}
              >
                <Card.Content>
                  <div className="message-tags">
                    {result ? (
                      <SentimentChip sentiment={result.sentiment} />
                    ) : (
                      <Chip size="sm" variant="soft">
                        {statusLabels[event.status]}
                      </Chip>
                    )}
                    {assets.map((asset) => (
                      <Chip key={asset} size="sm" variant="soft">
                        {asset}
                      </Chip>
                    ))}
                    {event.urgency === "urgent" && (
                      <Chip size="sm" variant="soft">
                        紧急
                      </Chip>
                    )}
                  </div>
                  <Button
                    className="analysis-title"
                    variant="tertiary"
                    onPress={() => setEventId(event.id)}
                  >
                    {event.title || "等待分析"}
                  </Button>
                  <p className="analysis-excerpt">
                    {result?.summary || event.summary || "尚未生成分析结果。"}
                  </p>
                  <p className="analysis-meta">
                    {event.is_backfill ? "历史补分析 · " : ""}
                    {result ? `重要度 ${result.importance}/100 · ` : ""}汇总 {event.message_count}{" "}
                    条消息 ·{" "}
                    <time
                      dateTime={publishedAt}
                      title={event.published_at ? "原文发布时间" : "收录时间"}
                    >
                      {new Date(publishedAt).toLocaleString("zh-CN")}
                    </time>
                    {result ? " · 原文未独立核验" : ""}
                  </p>
                </Card.Content>
              </Card>
            );
          })}
        </div>
      )}
      {(cursors.length > 1 || data?.next_cursor) && (
        <div className="analysis-pagination">
          <Button
            variant="secondary"
            size="sm"
            isDisabled={cursors.length === 1 || events.isFetching}
            onPress={() => {
              setCursors((current) => current.slice(0, -1));
              window.scrollTo(0, 0);
            }}
          >
            上一页
          </Button>
          <span>第 {cursors.length} 页</span>
          <Button
            variant="secondary"
            size="sm"
            isDisabled={
              events.isFetching || !data || !validNextCursor(cursor, data.next_cursor, cursors)
            }
            onPress={() => {
              if (data && validNextCursor(cursor, data.next_cursor, cursors)) {
                setCursors((current) => [...current, data.next_cursor as string]);
                window.scrollTo(0, 0);
              }
            }}
          >
            下一页
          </Button>
        </div>
      )}
      <AnalysisDetails eventId={eventId} onClose={() => setEventId(null)} />
    </section>
  );
}
