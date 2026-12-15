"use client";

import {
  Button,
  Description,
  FieldError,
  Input,
  Label,
  Modal,
  Switch,
  TextField,
} from "@heroui/react";
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { noticeError, noticeSuccess } from "@/lib/notifications";
import { type ModelProfile, type ModelProfiles, modelApi, modelsKey } from "./model-profiles";

export function ModelProfileForm({
  profile,
  canDelete,
  onSaved,
  onDeleted,
  onBusyChange,
}: {
  profile: ModelProfile | null;
  canDelete: boolean;
  onSaved: (id: string) => void;
  onDeleted: () => void;
  onBusyChange: (busy: boolean) => void;
}) {
  const client = useQueryClient();
  const [nameDraft, setName] = useState<string | null>(null);
  const [modelDraft, setModel] = useState<string | null>(null);
  const [urlDraft, setUrl] = useState<string | null>(null);
  const [enabledDraft, setEnabled] = useState<boolean | null>(null);
  const [key, setKey] = useState("");
  const [operation, setOperation] = useState<"save" | "ping" | "delete" | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const inFlight = useRef(false),
    mounted = useRef(true);
  const name = nameDraft ?? profile?.name ?? "";
  const model = modelDraft ?? profile?.model_name ?? "";
  const url = urlDraft ?? profile?.base_url ?? "";
  const enabled = enabledDraft ?? profile?.enabled ?? false;
  const dirty =
    !profile ||
    name !== profile.name ||
    model !== profile.model_name ||
    url !== profile.base_url ||
    enabled !== profile.enabled ||
    key.length > 0;
  const busy = operation !== null;
  const canPing = profile?.configured && profile.api_key_configured && !dirty && !busy;
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  function start(action: "save" | "ping" | "delete") {
    if (inFlight.current) return false;
    inFlight.current = true;
    setOperation(action);
    onBusyChange(true);
    return true;
  }
  function end() {
    inFlight.current = false;
    setOperation(null);
    onBusyChange(false);
  }
  async function save() {
    if (!start("save")) return;
    try {
      await client.cancelQueries({ queryKey: modelsKey });
      const result = await modelApi.save(profile?.id ?? null, {
        name: name.trim(),
        model_name: model.trim(),
        base_url: url.trim(),
        enabled,
        ...(key.trim() ? { api_key: key.trim() } : {}),
      });
      setKey("");
      setName(null);
      setModel(null);
      setUrl(null);
      setEnabled(null);
      client.setQueryData<ModelProfiles>(modelsKey, (old) => ({
        items: old?.items.some((item) => item.id === result.id)
          ? old.items.map((item) => (item.id === result.id ? result : item))
          : [...(old?.items ?? []), result],
        default_profile_id: old?.default_profile_id ?? result.id,
      }));
      onSaved(result.id);
      void client.invalidateQueries({ queryKey: ["analysis-status"] });
      void client.invalidateQueries({ queryKey: ["analysis-usage"] });
      noticeSuccess("model-profile-save", "账号已保存，模型连接尚未验证。");
    } catch (error) {
      noticeError("model-profile-save", error, "保存模型账号失败");
    } finally {
      end();
    }
  }
  async function ping() {
    if (!profile || !canPing || !start("ping")) return;
    try {
      const result = await modelApi.ping(profile.id);
      if (mounted.current)
        noticeSuccess(
          "model-profile-ping",
          "连接正常",
          `${result.model_name} · ${Math.round(result.latency_ms)} ms`,
        );
    } catch (error) {
      if (mounted.current) noticeError("model-profile-ping", error, "连接检测失败");
    } finally {
      end();
    }
  }
  async function remove() {
    if (!profile || !canDelete || !start("delete")) return;
    try {
      await client.cancelQueries({ queryKey: modelsKey });
      await modelApi.delete(profile.id);
      client.setQueryData<ModelProfiles>(modelsKey, (old) => {
        const items = old?.items.filter((item) => item.id !== profile.id) ?? [];
        return {
          items,
          default_profile_id:
            old?.default_profile_id === profile.id
              ? (items[0]?.id ?? null)
              : (old?.default_profile_id ?? null),
        };
      });
      setKey("");
      setConfirmDelete(false);
      onDeleted();
      void client.invalidateQueries({ queryKey: ["analysis-settings"] });
      void client.invalidateQueries({ queryKey: ["analysis-status"] });
      noticeSuccess("model-profile-delete", "模型账号已删除，历史用量保留。");
    } catch (error) {
      noticeError("model-profile-delete", error, "删除模型账号失败");
    } finally {
      end();
    }
  }
  return (
    <section className="settings-section model-profile-form">
      <h2>{profile ? "账号配置" : "新增模型账号"}</h2>
      <form
        className="connection-form"
        onSubmit={(event) => {
          event.preventDefault();
          void save();
        }}
      >
        <TextField
          name="name"
          value={name}
          onChange={setName}
          isRequired
          isDisabled={busy}
          validate={(value) => (value.trim() ? null : "请输入配置名称")}
        >
          <Label>配置名称</Label>
          <Input maxLength={80} autoComplete="off" placeholder="例如：日常分析模型" />
          <FieldError />
        </TextField>
        <TextField
          name="model_name"
          value={model}
          onChange={setModel}
          isRequired={enabled}
          isDisabled={busy}
          validate={(value) => (enabled && !value.trim() ? "请输入模型名称后再启用" : null)}
        >
          <Label>模型名称</Label>
          <Input autoComplete="off" placeholder="服务商提供的模型名称" />
          <FieldError />
        </TextField>
        <TextField
          name="base_url"
          value={url}
          onChange={setUrl}
          isDisabled={busy}
          validate={(value) => {
            if (!value.trim()) return null;
            try {
              const parsed = new URL(value.trim());
              if (
                ["https:", "http:"].includes(parsed.protocol) &&
                !parsed.username &&
                !parsed.password &&
                !parsed.search &&
                !parsed.hash
              )
                return null;
            } catch {}
            return "请输入 HTTP 或 HTTPS 地址，不含账号、查询参数或锚点";
          }}
        >
          <Label>接口地址</Label>
          <Input type="url" autoComplete="off" placeholder="https://api.openai.com/v1" />
          <Description>留空使用 OpenAI 官方接口。</Description>
          <FieldError />
        </TextField>
        <TextField
          name="api_key"
          value={key}
          onChange={setKey}
          isRequired={enabled && !profile?.api_key_configured}
          isDisabled={busy}
        >
          <Label>API Key</Label>
          <Input
            type="password"
            autoComplete="new-password"
            placeholder={profile?.api_key_configured ? "已保存，留空保留" : "输入 API Key"}
          />
          <Description>
            {profile?.api_key_configured
              ? "留空保留已保存的密钥；更换接口地址时需重新填写。"
              : "密钥保存后不会显示在页面中。"}
          </Description>
          <FieldError />
        </TextField>
        <Switch isSelected={enabled} isDisabled={busy} onChange={setEnabled}>
          <Switch.Content>
            <Switch.Control>
              <Switch.Thumb />
            </Switch.Control>
            <Label>允许此账号参与分析</Label>
          </Switch.Content>
        </Switch>
        <p className="page-description">
          在 AI
          设置中选择普通与紧急任务使用的账号。测试连接会发起一次极短模型请求，可能产生少量费用。
        </p>
        {!canPing && !busy && (
          <p className="page-description">
            {dirty ? "请先保存配置，再测试连接。" : "请先填写并保存模型名称与 API Key。"}
          </p>
        )}
        <div className="inline-actions">
          <Button type="submit" isPending={operation === "save"} isDisabled={busy}>
            保存账号
          </Button>
          <Button
            type="button"
            variant="secondary"
            isPending={operation === "ping"}
            isDisabled={!canPing}
            onPress={() => void ping()}
          >
            测试连接
          </Button>
          {profile && canDelete && (
            <Button
              type="button"
              variant="danger"
              isDisabled={busy || !canDelete}
              onPress={() => setConfirmDelete(true)}
            >
              删除账号
            </Button>
          )}
        </div>
      </form>
      <Modal.Backdrop
        variant="opaque"
        isOpen={confirmDelete}
        onOpenChange={(open) => {
          if (!busy) setConfirmDelete(open);
        }}
      >
        <Modal.Container size="sm">
          <Modal.Dialog>
            <Modal.Header>
              <Modal.Heading>删除这个模型账号？</Modal.Heading>
            </Modal.Header>
            <Modal.Body>
              <p className="page-description">
                将移除保存的配置与密钥，历史用量仍保留。正在用于自动分析的账号需要先切换或停用。
              </p>
            </Modal.Body>
            <Modal.Footer>
              <Button variant="tertiary" isDisabled={busy} onPress={() => setConfirmDelete(false)}>
                取消
              </Button>
              <Button
                variant="danger"
                isPending={operation === "delete"}
                isDisabled={busy || !canDelete}
                onPress={() => void remove()}
              >
                确认删除
              </Button>
            </Modal.Footer>
          </Modal.Dialog>
        </Modal.Container>
      </Modal.Backdrop>
    </section>
  );
}
