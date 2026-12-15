"use client";

import { Link } from "@heroui/react";

export default function NotFound() {
  return (
    <div className="empty-state">
      <h1>没有找到这个页面</h1>
      <p className="page-description">请检查地址，或返回工作台。</p>
      <Link href="/feed">返回工作台</Link>
    </div>
  );
}
