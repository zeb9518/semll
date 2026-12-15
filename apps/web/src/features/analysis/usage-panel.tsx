"use client";

import { Button } from "@heroui/react";
import { useQuery } from "@tanstack/react-query";
import { queryActionNotice, useQueryErrorNotice } from "@/lib/notifications";
import { analysisApi } from "./api";

const number = (value: number) => value.toLocaleString("zh-CN");
export function UsagePanel({
  profileId,
  credentialVersion,
}: {
  profileId: string;
  credentialVersion: string;
}) {
  const usage = useQuery({
    queryKey: ["analysis-usage", profileId, credentialVersion],
    queryFn: ({ signal }) => analysisApi.usage({ profileId, credentialVersion, signal }),
    refetchInterval: 15000,
    refetchOnWindowFocus: false,
  });
  useQueryErrorNotice("analysis-usage", usage, "读取分析用量失败");
  const data = usage.data;
  if (!data)
    return (
      <div className="empty-state">
        <p className="page-description">
          {usage.isPending ? "正在读取此账号用量" : "无法读取此账号用量"}
        </p>
        {usage.isError && (
          <Button
            variant="secondary"
            onPress={() =>
              void queryActionNotice(
                "analysis-usage",
                () => usage.refetch(),
                "用量已更新。",
                "读取分析用量失败",
              )
            }
          >
            重试
          </Button>
        )}
      </div>
    );
  const accountRows = [
    ["已记账 Token", data.consumed_tokens],
    ["输入 Token（已知）", data.input_tokens],
    ["输出 Token（已知）", data.output_tokens],
    ["保守估算 Token", data.estimated_tokens],
    ["请求中预占", data.reserved_tokens],
    ["初筛调用", data.screening_calls],
    ["深度分析调用", data.analysis_calls],
    ["初筛 Token", data.screening_tokens],
    ["完成调用", data.calls_completed],
    ["失败调用", data.calls_failed],
  ] as const;
  const sharedRows = [
    ["剩余预算", data.remaining_tokens],
    ["紧急保留预算", data.urgent_reserve_tokens],
    ["普通分析可用", data.regular_remaining_tokens],
    ["合并重复消息", data.duplicate_messages],
    ["预筛选跳过消息", data.skipped_messages],
  ] as const;
  return (
    <section className="usage-panel">
      <div className="section-heading">
        <h2>当前 Key 的今日用量</h2>
        <Button
          size="sm"
          variant="tertiary"
          isDisabled={usage.isFetching}
          onPress={() =>
            void queryActionNotice(
              "analysis-usage",
              () => usage.refetch(),
              "用量已更新。",
              "读取分析用量失败",
            )
          }
        >
          刷新
        </Button>
      </div>
      <p className="page-description">{data.day} · 北京时间 · 仅本分析模块</p>
      <dl className="usage-values">
        {accountRows.map(([label, value]) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd>{number(value)}</dd>
          </div>
        ))}
      </dl>
      <p className="page-description">
        按当前账号与已保存的 Key 统计；更换 Key 后切换到新 Key 的用量。未知用量按保守估算记账。
      </p>
      <h2>全部账号共享预算</h2>
      <div className="budget-summary">
        <p>
          {number(data.total_accounted_tokens)} / {number(data.budget_tokens)} Token
        </p>
        <progress
          aria-label="全部账号今日分析预算占用"
          max={Math.max(1, data.budget_tokens)}
          value={Math.min(data.total_accounted_tokens, data.budget_tokens)}
        />
      </div>
      <dl className="usage-values">
        {sharedRows.map(([label, value]) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd>{number(value)}</dd>
          </div>
        ))}
      </dl>
      <p className="page-description">
        共享预算包含全部账号的已记账与请求中预占，更换 Key
        不会重置。重复合并节省的是调用，不推算节省 Token。
      </p>
      <p className="page-description">
        不含测试连接、手动预览或模型账户的其他调用，不是服务商账户账单。
      </p>
    </section>
  );
}
