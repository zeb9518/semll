"use client";

import { Link } from "@heroui/react";
import { usePathname } from "next/navigation";
import { AnalysisNotifications } from "@/features/analysis/analysis-notifications";

const navigation = [
  { href: "/feed", title: "消息" },
  { href: "/analysis", title: "风向分析" },
  { href: "/settings", title: "设置" },
];

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();

  return (
    <div className="app-shell">
      <Link className="skip-link" href="#main-content">
        跳到主要内容
      </Link>
      <header className="app-header">
        <div className="header-inner">
          <Link href="/feed" className="brand" aria-label="smell 首页">
            smell
          </Link>
          <nav className="navigation" aria-label="主导航">
            {navigation.map(({ href, title }) => (
              <Link
                key={href}
                href={href}
                className="nav-link"
                aria-current={pathname.startsWith(href) ? "page" : undefined}
              >
                {title}
              </Link>
            ))}
          </nav>
          <AnalysisNotifications />
        </div>
      </header>
      <main id="main-content" className="main-content">
        {children}
      </main>
    </div>
  );
}
