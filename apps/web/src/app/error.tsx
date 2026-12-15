"use client";

import { Button } from "@heroui/react";

export default function ErrorPage({ reset }: { reset: () => void }) {
  return (
    <div className="empty-state">
      <h1>页面暂时无法加载</h1>
      <p className="page-description">请稍后重试。</p>
      <Button variant="secondary" onPress={reset}>
        重试
      </Button>
    </div>
  );
}
