import { SettingsWorkspace } from "@/features/settings/settings-workspace";

export default async function SettingsPage({
  searchParams,
}: {
  searchParams: Promise<{ tab?: string | string[] }>;
}) {
  const { tab } = await searchParams;
  return (
    <SettingsWorkspace
      selectedTab={
        tab === "ai" || tab === "messages" || tab === "account" || tab === "retention"
          ? tab
          : "telegram"
      }
    />
  );
}
