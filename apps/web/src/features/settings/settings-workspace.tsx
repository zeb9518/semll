"use client";

import { Card, Tabs } from "@heroui/react";
import { useRouter } from "next/navigation";
import { SourcesWorkspace } from "@/features/sources/sources-workspace";
import { AccountSettings } from "./account-settings";
import { AnalysisSettingsForm } from "./analysis-settings-form";
import { MessageSettingsForm } from "./message-settings-form";
import { RetentionSettingsForm } from "./retention-settings-form";

export function SettingsWorkspace({
  selectedTab,
}: {
  selectedTab: "telegram" | "ai" | "messages" | "account" | "retention";
}) {
  const router = useRouter();
  return (
    <>
      <div className="page-heading">
        <h1>设置</h1>
      </div>
      <Tabs
        className="settings-tabs"
        selectedKey={selectedTab}
        onSelectionChange={(key) => {
          if (
            key === "telegram" ||
            key === "ai" ||
            key === "messages" ||
            key === "account" ||
            key === "retention"
          )
            router.push(`/settings?tab=${key}`, { scroll: false });
        }}
      >
        <Tabs.ListContainer className="settings-tab-list">
          <Tabs.List aria-label="设置类别">
            <Tabs.Tab id="telegram">
              Telegram
              <Tabs.Indicator />
            </Tabs.Tab>
            <Tabs.Tab id="ai">
              AI
              <Tabs.Indicator />
            </Tabs.Tab>
            <Tabs.Tab id="messages">
              消息
              <Tabs.Indicator />
            </Tabs.Tab>
            <Tabs.Tab id="retention">
              数据清理
              <Tabs.Indicator />
            </Tabs.Tab>
            <Tabs.Tab id="account">
              账号
              <Tabs.Indicator />
            </Tabs.Tab>
          </Tabs.List>
        </Tabs.ListContainer>
        <Tabs.Panel id="telegram" className="settings-panel">
          {selectedTab === "telegram" && (
            <Card className="settings-card">
              <Card.Content>
                <SourcesWorkspace />
              </Card.Content>
            </Card>
          )}
        </Tabs.Panel>
        <Tabs.Panel id="messages" className="settings-panel">
          {selectedTab === "messages" && (
            <Card className="settings-card">
              <Card.Content>
                <MessageSettingsForm />
              </Card.Content>
            </Card>
          )}
        </Tabs.Panel>
        <Tabs.Panel id="retention" className="settings-panel">
          {selectedTab === "retention" && (
            <Card className="settings-card">
              <Card.Content>
                <RetentionSettingsForm />
              </Card.Content>
            </Card>
          )}
        </Tabs.Panel>
        <Tabs.Panel id="account" className="settings-panel">
          {selectedTab === "account" && (
            <Card className="settings-card">
              <Card.Content>
                <AccountSettings />
              </Card.Content>
            </Card>
          )}
        </Tabs.Panel>
        <Tabs.Panel id="ai" className="settings-panel">
          {selectedTab === "ai" && (
            <Card className="settings-card">
              <Card.Content>
                <AnalysisSettingsForm />
              </Card.Content>
            </Card>
          )}
        </Tabs.Panel>
      </Tabs>
    </>
  );
}
