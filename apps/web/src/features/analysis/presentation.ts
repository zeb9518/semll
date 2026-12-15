import type { AnalysisStatus, EventStatus, Market, Sentiment } from "./api";

export const sentimentLabels: Record<Sentiment, string> = {
  bullish: "利好",
  bearish: "利空",
  neutral: "中性",
  mixed: "分歧",
  uncertain: "不确定",
};
export const marketLabels: Record<Market, string> = {
  crypto: "加密资产",
  us_stock: "美股",
  market: "市场",
};
export const statusLabels: Record<EventStatus, string> = {
  pending: "等待分析",
  processing: "正在分析",
  completed: "分析完成",
  failed: "分析失败",
  budget_wait: "等待预算",
  cancelled: "已取消",
};
export function availability(status: AnalysisStatus) {
  if (!status.enabled) return "自动分析未开启，可前往设置开启。";
  if (!status.model_ready) return "模型尚未就绪，请在账号设置中检查配置与启用状态。";
  if (status.worker_state === "offline") return "分析服务当前离线，新消息暂未处理。";
  if (status.message) return status.message;
  if (status.queue.budget_wait > 0) return "部分消息正在等待可用预算。";
  return status.message || "自动分析已开启。";
}
export function advanceCursor(current: string, ids: readonly string[]) {
  let next = /^\d+$/.test(current) ? current : "0";
  for (const id of ids) if (/^\d+$/.test(id) && BigInt(id) > BigInt(next)) next = id;
  return next;
}
export function validNextCursor(
  current: string | undefined,
  next: string | null,
  visited: readonly (string | undefined)[],
) {
  return (
    next !== null &&
    /^\d+$/.test(next) &&
    !visited.includes(next) &&
    (!current || BigInt(next) < BigInt(current))
  );
}
