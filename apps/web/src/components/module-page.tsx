"use client";

import { Link } from "@heroui/react";

interface ModulePageProps {
  title: string;
  description: string;
  action?: { label: string; href: string };
}

export function ModulePage({ title, description, action }: ModulePageProps) {
  return (
    <>
      <header className="page-heading">
        <h1>{title}</h1>
      </header>
      <section className="empty-state">
        <p className="page-description">{description}</p>
        {action && <Link href={action.href}>{action.label}</Link>}
      </section>
    </>
  );
}
