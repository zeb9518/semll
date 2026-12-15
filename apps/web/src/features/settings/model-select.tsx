"use client";

import { Label, ListBox, Select } from "@heroui/react";
import type { ModelProfile } from "./model-profiles";

export function ModelSelect({
  label,
  value,
  onChange,
  profiles,
  fallbackLabel,
  disabled = false,
  hideLabel = false,
}: {
  label: string;
  value: string | null;
  onChange: (value: string | null) => void;
  profiles: ModelProfile[];
  fallbackLabel?: string;
  disabled?: boolean;
  hideLabel?: boolean;
}) {
  return (
    <Select
      aria-label={hideLabel ? label : undefined}
      fullWidth
      value={value ?? (fallbackLabel ? "__default__" : null)}
      onChange={(key) => onChange(typeof key === "string" && key !== "__default__" ? key : null)}
      placeholder="选择模型账号"
      isDisabled={disabled}
    >
      {!hideLabel && <Label>{label}</Label>}
      <Select.Trigger>
        <Select.Value />
        <Select.Indicator />
      </Select.Trigger>
      <Select.Popover>
        <ListBox>
          {fallbackLabel && (
            <ListBox.Item id="__default__" textValue={fallbackLabel}>
              {fallbackLabel}
              <ListBox.ItemIndicator />
            </ListBox.Item>
          )}
          {profiles.map((profile) => (
            <ListBox.Item id={profile.id} key={profile.id} textValue={profile.name}>
              {profile.name}
              {!profile.enabled ? " · 未启用" : !profile.configured ? " · 未配完整" : ""}
              <ListBox.ItemIndicator />
            </ListBox.Item>
          ))}
        </ListBox>
      </Select.Popover>
    </Select>
  );
}
