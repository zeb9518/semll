"use client";

import { Button, Chip, Modal } from "@heroui/react";
import { useQuery } from "@tanstack/react-query";
import { queryActionNotice, useQueryErrorNotice } from "@/lib/notifications";
import { analysisApi } from "./api";
import { marketLabels, statusLabels } from "./presentation";
import { SentimentChip } from "./sentiment-chip";

const horizonLabels = { short: "短期", medium: "中期", long: "长期", unknown: "未明确" };
export function AnalysisDetails({
  eventId,
  onClose,
}: {
  eventId: string | null;
  onClose: () => void;
}) {
  const detail = useQuery({
    queryKey: ["analysis-event", eventId],
    queryFn: ({ signal }) => analysisApi.event(eventId as string, signal),
    enabled: eventId !== null,
    refetchOnWindowFocus: false,
    refetchInterval: (query) =>
      ["pending", "processing"].includes(query.state.data?.status ?? "") ? 2000 : false,
  });
  useQueryErrorNotice(
    "analysis-detail",
    {
      ...detail,
      isError: eventId !== null && detail.isError,
      isSuccess: eventId !== null && detail.isSuccess,
    },
    "读取分析详情失败",
  );
  const event = detail.data,
    result = event?.result;
  return (
    <Modal.Backdrop
      variant="opaque"
      isOpen={eventId !== null}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <Modal.Container size="lg" placement="center" scroll="inside">
        <Modal.Dialog className="message-detail analysis-detail">
          <Modal.CloseTrigger aria-label="关闭分析详情" />
          <Modal.Header className="message-detail-header">
            <Modal.Heading>{event?.title || "分析详情"}</Modal.Heading>
            <p className="page-description">原文未独立核验 · 模型判断可能有误</p>
          </Modal.Header>
          <Modal.Body className="message-detail-body analysis-detail-body">
            {!event ? (
              <div className="empty-state">
                <p>{detail.isPending ? "正在读取详情" : "无法读取分析详情"}</p>
                {detail.isError && (
                  <Button
                    variant="secondary"
                    onPress={() =>
                      void queryActionNotice(
                        "analysis-detail",
                        () => detail.refetch(),
                        "详情已更新。",
                        "读取分析详情失败",
                      )
                    }
                  >
                    重试
                  </Button>
                )}
              </div>
            ) : (
              <>
                <div className="message-tags">
                  {event.is_backfill && (
                    <Chip size="sm" variant="soft">
                      历史补分析
                    </Chip>
                  )}
                  {result ? (
                    <SentimentChip sentiment={result.sentiment} />
                  ) : (
                    <Chip size="sm" variant="soft">
                      {statusLabels[event.status]}
                    </Chip>
                  )}
                  {event.urgency === "urgent" && (
                    <Chip size="sm" variant="soft">
                      紧急
                    </Chip>
                  )}
                </div>
                <p className="analysis-summary">
                  {result?.summary || event.summary || "尚未生成分析结果。"}
                </p>
                {event.screening && (
                  <p className="page-description">
                    初筛：
                    {
                      { high: "高优先级", medium: "中优先级", low: "低优先级" }[
                        event.screening.priority
                      ]
                    }
                    {" · "}
                    {event.screening.escalate ? "升级深度分析" : "保留原文"}
                    {event.screening.uncertain ? " · 信息待确认" : ""}
                    {" · "}
                    {event.screening.reason}
                  </p>
                )}
                {event.error && <p className="page-description">{event.error}</p>}
                {result && (
                  <>
                    <p className="page-description">
                      重要度 {result.importance}/100 · 模型置信度 {result.confidence}/100 · 影响周期{" "}
                      {horizonLabels[result.horizon]}
                    </p>
                    <section>
                      <h3>资产影响</h3>
                      {result.impacts.length === 0 ? (
                        <p className="page-description">无法确定具体资产归属。</p>
                      ) : (
                        result.impacts.map((impact) => (
                          <div
                            className="asset-impact"
                            key={`${impact.market}-${impact.symbol}-${impact.name}-${impact.reason}`}
                          >
                            <div className="message-tags">
                              <Chip size="sm" variant="soft">
                                {marketLabels[impact.market]}
                              </Chip>
                              <SentimentChip sentiment={impact.sentiment} />
                              <span>
                                {impact.name}
                                {impact.symbol ? ` · ${impact.symbol}` : ""}
                              </span>
                            </div>
                            <p>{impact.reason}</p>
                          </div>
                        ))
                      )}
                    </section>
                    <section>
                      <h3>原文依据</h3>
                      <ul className="analysis-points">
                        {[...new Set(result.evidence)].map((item) => (
                          <li key={item}>{item}</li>
                        ))}
                      </ul>
                    </section>
                    <section>
                      <h3>风险与不确定性</h3>
                      {result.risks.length > 0 ? (
                        <ul className="analysis-points">
                          {[...new Set(result.risks)].map((item) => (
                            <li key={item}>{item}</li>
                          ))}
                        </ul>
                      ) : (
                        <p className="page-description">模型未列出额外风险，不代表没有风险。</p>
                      )}
                    </section>
                  </>
                )}
                {event.input_truncated && (
                  <p className="page-description">
                    原文较长，模型仅分析了截取内容；原始消息仍完整保留。
                  </p>
                )}
                <section>
                  <h3>消息来源</h3>
                  <p className="page-description">
                    {event.source_count} 个来源 · 汇总 {event.message_count} 条消息
                  </p>
                  <ul className="analysis-sources">
                    {event.sources.map((source) => (
                      <li key={source.raw_message_id}>
                        <span>{source.source}</span>
                        <time dateTime={source.published_at}>
                          {new Date(source.published_at).toLocaleString("zh-CN")}
                        </time>
                      </li>
                    ))}
                  </ul>
                  {event.sources_has_more && (
                    <p className="page-description">
                      已显示前 {event.sources.length} 条来源，其余来源已合并保留。
                    </p>
                  )}
                </section>
                <details className="analysis-original">
                  <summary>查看原始消息</summary>
                  <p className="message-full-text">{event.raw_text || "这条消息没有文字内容。"}</p>
                  {event.message_count > 1 && (
                    <p className="page-description">此处展示合并消息中的一条原文。</p>
                  )}
                </details>
                <p className="page-description">
                  收录于 {new Date(event.created_at).toLocaleString("zh-CN")}
                  {event.completed_at
                    ? ` · 分析于 ${new Date(event.completed_at).toLocaleString("zh-CN")}`
                    : ""}
                </p>
              </>
            )}
          </Modal.Body>
        </Modal.Dialog>
      </Modal.Container>
    </Modal.Backdrop>
  );
}
