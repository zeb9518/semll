import { Chip } from "@heroui/react";
import type { Sentiment } from "./api";
import { sentimentLabels } from "./presentation";

const colors = {
  bullish: "success",
  bearish: "danger",
  mixed: "warning",
  uncertain: "accent",
  neutral: "default",
} as const;
export function SentimentChip({ sentiment }: { sentiment: Sentiment }) {
  return (
    <Chip
      size="sm"
      variant="soft"
      color={colors[sentiment]}
      className={sentiment === "uncertain" ? "sentiment-uncertain" : undefined}
    >
      {sentimentLabels[sentiment]}
    </Chip>
  );
}
