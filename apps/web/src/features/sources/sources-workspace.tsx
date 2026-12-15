"use client";

import {
  Button,
  FieldError,
  Input,
  Label,
  Link,
  Modal,
  Separator,
  Spinner,
  Switch,
  TextField,
} from "@heroui/react";
import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { ApiError, api, errorMessage, type TelegramStatus } from "@/lib/api";
import {
  noticeError,
  noticeSuccess,
  queryActionNotice,
  useQueryErrorNotice,
} from "@/lib/notifications";

const statusKey = ["telegram-status"] as const;

export function SourcesWorkspace() {
  const client = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [search, setSearch] = useState("");
  const inFlight = useRef(false);
  const status = useQuery({
    queryKey: statusKey,
    queryFn: ({ signal }) => api.telegramStatus(signal),
    refetchInterval: busy ? false : 15_000,
    refetchOnWindowFocus: !busy,
    refetchOnMount: "always",
  });
  const connected = status.data?.state === "connected";
  const sources = useQuery({
    queryKey: ["sources"],
    queryFn: ({ signal }) => api.sources(signal),
    enabled: connected,
    refetchInterval: 20_000,
  });
  const dialogs = useInfiniteQuery({
    queryKey: ["telegram-dialogs"],
    queryFn: ({ pageParam, signal }) => api.dialogs(pageParam, signal),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
    enabled: connected && pickerOpen,
    staleTime: 60_000,
    retry: false,
  });
  useQueryErrorNotice("telegram-status", status, "读取 Telegram 状态失败");
  useQueryErrorNotice(
    "telegram-sources",
    {
      isError: connected && sources.isError,
      isSuccess: connected && sources.isSuccess,
      error: sources.error,
    },
    "读取消息源失败",
  );
  useQueryErrorNotice(
    "telegram-dialogs",
    {
      isError: connected && pickerOpen && dialogs.isError,
      isSuccess: connected && pickerOpen && dialogs.isSuccess,
      error: dialogs.error,
    },
    "读取群组列表失败",
  );
  const [apiId, setApiId] = useState("");
  const [apiHash, setApiHash] = useState("");
  const [phone, setPhone] = useState("");
  const [code, setCode] = useState("");
  const [password, setPassword] = useState("");
  const [editingCredentials, setEditingCredentials] = useState(false);
  const [retrySeconds, setRetrySeconds] = useState(0);

  useEffect(() => {
    if (retrySeconds <= 0) return;
    const timeout = setTimeout(() => setRetrySeconds((seconds) => Math.max(0, seconds - 1)), 1000);
    return () => clearTimeout(timeout);
  }, [retrySeconds]);

  async function run(
    operation: () => Promise<unknown>,
    onSuccess?: () => void,
    successMessage?: string,
  ) {
    if (inFlight.current || retrySeconds > 0) return;
    inFlight.current = true;
    setBusy(true);
    try {
      await client.cancelQueries({ queryKey: statusKey });
      const result = await operation();
      if (result && typeof result === "object" && "state" in result)
        client.setQueryData(statusKey, result as TelegramStatus);
      onSuccess?.();
      const state = result && typeof result === "object" && "state" in result ? result.state : null;
      noticeSuccess(
        "telegram-action",
        successMessage ??
          (state === "password_required"
            ? "验证码已验证，请继续两步验证。"
            : state === "connected"
              ? "Telegram 已连接。"
              : "连接状态已更新。"),
      );
      await Promise.all([
        client.invalidateQueries({ queryKey: statusKey }),
        client.invalidateQueries({ queryKey: ["sources"] }),
        client.invalidateQueries({ queryKey: ["messages"] }),
      ]);
    } catch (cause) {
      noticeError("telegram-action", cause, "Telegram 操作失败");
      if (cause instanceof ApiError && cause.retryAfter)
        setRetrySeconds(Math.ceil(cause.retryAfter));
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }

  async function refreshDialogs() {
    try {
      await client.resetQueries({ queryKey: ["telegram-dialogs"] }, { throwOnError: true });
      noticeSuccess("telegram-dialogs", "群组列表已刷新。");
    } catch (cause) {
      noticeError("telegram-dialogs", cause, "读取群组列表失败");
    }
  }

  const clearSecrets = () => {
    setApiId("");
    setApiHash("");
    setPhone("");
    setCode("");
    setPassword("");
  };
  const disabled = busy || retrySeconds > 0;
  const savedIds = new Set(sources.data?.items.map((source) => source.chat_id) ?? []);
  const available = [
    ...new Map(
      dialogs.data?.pages.flatMap((page) => page.items).map((dialog) => [dialog.chat_id, dialog]),
    ).values(),
  ].filter((dialog) => !savedIds.has(dialog.chat_id));

  const query = search.trim().toLocaleLowerCase();
  const matchingDialogs = available.filter((dialog) =>
    `${dialog.title} ${dialog.username ?? ""}`.toLocaleLowerCase().includes(query),
  );

  if (status.isPending)
    return (
      <div className="empty-state">
        <Spinner size="sm" aria-label="正在读取连接状态" />
        <p className="page-description">正在读取连接状态</p>
      </div>
    );
  if (!status.data)
    return (
      <div className="empty-state">
        <p className="page-description">{errorMessage(status.error)}</p>
        <Button
          variant="secondary"
          onPress={() =>
            void queryActionNotice(
              "telegram-status",
              () => status.refetch(),
              "连接状态已刷新。",
              "读取 Telegram 状态失败",
            )
          }
        >
          重试
        </Button>
      </div>
    );
  const current = status.data;

  return (
    <>
      <div className="settings-toolbar">
        <div className="inline-actions">
          <Button
            variant="tertiary"
            size="sm"
            isDisabled={busy || status.isFetching}
            onPress={() =>
              void queryActionNotice(
                "telegram-status",
                () => status.refetch(),
                "连接状态已刷新。",
                "读取 Telegram 状态失败",
              )
            }
          >
            刷新状态
          </Button>
          {connected && current.user && (
            <Button
              variant="tertiary"
              size="sm"
              isDisabled={disabled}
              onPress={() =>
                void run(
                  api.telegramLogout,
                  () => {
                    clearSecrets();
                    client.removeQueries({ queryKey: ["telegram-dialogs"] });
                  },
                  "已退出 Telegram 登录。",
                )
              }
            >
              退出登录
            </Button>
          )}
        </div>
      </div>
      {current.error && <p className="page-description">{current.error}</p>}
      {retrySeconds > 0 && (
        <p className="page-description" role="status">
          请等待 {retrySeconds} 秒后重试。
        </p>
      )}

      {!current.configured || editingCredentials ? (
        <section className="settings-section">
          <h2>连接 Telegram</h2>
          <p className="page-description">
            使用你自己的 API 凭据。可在{" "}
            <Link href="https://my.telegram.org/apps" target="_blank" rel="noreferrer">
              my.telegram.org
            </Link>{" "}
            申请。
          </p>
          <form
            className="connection-form"
            onSubmit={(event) => {
              event.preventDefault();
              void run(
                () => api.configureTelegram(Number(apiId), apiHash.trim()),
                () => {
                  clearSecrets();
                  setEditingCredentials(false);
                },
                "Telegram API 凭据已保存。",
              );
            }}
          >
            <TextField
              name="api_id"
              value={apiId}
              onChange={setApiId}
              isRequired
              isDisabled={disabled}
              validate={(value) =>
                /^\d+$/.test(value) && Number.isSafeInteger(Number(value)) && Number(value) > 0
                  ? null
                  : "请输入有效的 API ID"
              }
            >
              <Label>API ID</Label>
              <Input inputMode="numeric" autoComplete="off" placeholder="数字 ID" />
              <FieldError />
            </TextField>
            <TextField
              name="api_hash"
              value={apiHash}
              onChange={setApiHash}
              isRequired
              isDisabled={disabled}
              validate={(value) =>
                /^[a-f0-9]{32}$/i.test(value.trim()) ? null : "请输入 32 位 API Hash"
              }
            >
              <Label>API Hash</Label>
              <Input type="password" autoComplete="new-password" />
              <FieldError />
            </TextField>
            <div className="inline-actions">
              <Button type="submit" isPending={busy} isDisabled={disabled}>
                保存并继续
              </Button>
              {current.configured && (
                <Button
                  variant="tertiary"
                  isDisabled={busy}
                  onPress={() => {
                    clearSecrets();
                    setEditingCredentials(false);
                  }}
                >
                  取消
                </Button>
              )}
            </div>
          </form>
        </section>
      ) : current.state === "disconnected" ? (
        <section className="settings-section">
          <h2>登录 Telegram</h2>
          <p className="page-description">输入带国家区号的手机号，验证码会由 Telegram 发送。</p>
          <form
            className="connection-form"
            onSubmit={(event) => {
              event.preventDefault();
              void run(
                () => api.sendLoginCode(phone.trim()),
                () => setPhone(""),
                "验证码已发送。",
              );
            }}
          >
            <TextField
              name="phone"
              value={phone}
              onChange={setPhone}
              isRequired
              isDisabled={disabled}
              validate={(value) =>
                /^\+[1-9]\d{6,14}$/.test(value.trim())
                  ? null
                  : "请输入带国家区号的手机号，例如 +8613800000000"
              }
            >
              <Label>手机号</Label>
              <Input type="tel" autoComplete="off" placeholder="+86" />
              <FieldError />
            </TextField>
            <div className="inline-actions">
              <Button type="submit" isPending={busy} isDisabled={disabled}>
                发送验证码
              </Button>
              <Button
                variant="tertiary"
                isDisabled={disabled}
                onPress={() => void run(api.telegramReconnect)}
              >
                恢复已有会话
              </Button>
            </div>
          </form>
          <Button
            variant="tertiary"
            size="sm"
            isDisabled={disabled}
            onPress={() => {
              setEditingCredentials(true);
            }}
          >
            修改 API 凭据
          </Button>
        </section>
      ) : current.state === "code_required" ? (
        <section className="settings-section">
          <h2>输入验证码</h2>
          <p className="page-description">查看 Telegram 客户端或短信中的登录验证码。</p>
          <form
            className="connection-form"
            onSubmit={(event) => {
              event.preventDefault();
              void run(
                () => api.verifyLoginCode(code.trim()),
                () => setCode(""),
              );
            }}
          >
            <TextField
              name="code"
              value={code}
              onChange={setCode}
              isRequired
              isDisabled={disabled}
              validate={(value) => (/^\d{4,8}$/.test(value.trim()) ? null : "请输入有效验证码")}
            >
              <Label>验证码</Label>
              <Input inputMode="numeric" autoComplete="one-time-code" />
              <FieldError />
            </TextField>
            <div className="inline-actions">
              <Button type="submit" isPending={busy} isDisabled={disabled}>
                验证并登录
              </Button>
              <Button
                variant="tertiary"
                isDisabled={disabled}
                onPress={() => void run(api.telegramLogout, clearSecrets, "请重新输入手机号。")}
              >
                重新输入手机号
              </Button>
            </div>
          </form>
        </section>
      ) : current.state === "password_required" ? (
        <section className="settings-section">
          <h2>两步验证</h2>
          <p className="page-description">此账号开启了两步验证，请输入 Telegram 密码。</p>
          <form
            className="connection-form"
            onSubmit={(event) => {
              event.preventDefault();
              void run(
                () => api.verifyPassword(password),
                () => setPassword(""),
              );
            }}
          >
            <TextField
              name="password"
              value={password}
              onChange={setPassword}
              isRequired
              isDisabled={disabled}
            >
              <Label>两步验证密码</Label>
              <Input type="password" autoComplete="off" />
              <FieldError />
            </TextField>
            <div className="inline-actions">
              <Button type="submit" isPending={busy} isDisabled={disabled}>
                完成登录
              </Button>
              <Button
                variant="tertiary"
                isDisabled={disabled}
                onPress={() => void run(api.telegramLogout, clearSecrets, "请重新登录 Telegram。")}
              >
                重新登录
              </Button>
            </div>
          </form>
        </section>
      ) : connected ? (
        <>
          <section className="settings-section">
            <div className="section-heading">
              <div>
                <h2>{current.user?.display_name ?? "Telegram 已连接"}</h2>
                <p className="page-description">
                  {current.user?.username ? `@${current.user.username} · ` : ""}
                  {current.collector.state === "listening"
                    ? "正在监听已启用的消息源"
                    : current.collector.state === "error"
                      ? "采集异常"
                      : "等待启用消息源"}
                </p>
              </div>
            </div>
            {current.collector.message && (
              <p className="page-description">{current.collector.message}</p>
            )}
            {current.collector.state === "error" && (
              <Button
                variant="secondary"
                isDisabled={disabled}
                onPress={() => void run(api.telegramReconnect)}
              >
                重新连接
              </Button>
            )}
          </section>
          <Separator />
          <section className="settings-section source-section">
            <div className="section-heading">
              <h2>已添加的消息源</h2>
              <Button
                size="sm"
                variant="secondary"
                onPress={() => {
                  setSearch("");
                  setPickerOpen(true);
                }}
              >
                添加消息源
              </Button>
            </div>
            {sources.isPending ? (
              <p className="page-description">正在读取消息源</p>
            ) : sources.isError && !sources.data ? (
              <div className="inline-actions">
                <p role="alert" className="page-description">
                  {errorMessage(sources.error)}
                </p>
                <Button
                  variant="tertiary"
                  size="sm"
                  onPress={() =>
                    void queryActionNotice(
                      "telegram-sources",
                      () => sources.refetch(),
                      "消息源已更新。",
                      "读取消息源失败",
                    )
                  }
                >
                  重试
                </Button>
              </div>
            ) : sources.data.items.length === 0 ? (
              <p className="page-description">点击“添加消息源”选择要监听的群组或频道。</p>
            ) : (
              <ul className="source-list">
                {sources.data.items.map((source) => (
                  <li key={source.chat_id} className="source-row">
                    <div className="source-description">
                      <h3 title={source.title}>{source.title}</h3>
                      <p className="page-description">
                        {source.kind === "channel" ? "频道" : "群组"} · {source.message_count}{" "}
                        条消息
                        {source.latest_message_at
                          ? ` · ${new Date(source.latest_message_at).toLocaleString("zh-CN", {
                              month: "2-digit",
                              day: "2-digit",
                              hour: "2-digit",
                              minute: "2-digit",
                              hour12: false,
                            })}`
                          : ""}
                      </p>
                    </div>
                    <Switch
                      size="sm"
                      isSelected={source.enabled}
                      isDisabled={disabled}
                      aria-label={`${source.enabled ? "暂停" : "启用"} ${source.title} 的监听`}
                      onChange={(enabled) =>
                        void run(
                          () => api.toggleSource(source.chat_id, enabled),
                          undefined,
                          enabled ? "已启用消息源监听。" : "已暂停消息源监听。",
                        )
                      }
                    >
                      <Switch.Content>
                        <Switch.Control>
                          <Switch.Thumb />
                        </Switch.Control>
                        <Label>{source.enabled ? "监听中" : "已暂停"}</Label>
                      </Switch.Content>
                    </Switch>
                  </li>
                ))}
              </ul>
            )}
          </section>
          <Modal.Backdrop variant="opaque" isOpen={pickerOpen} onOpenChange={setPickerOpen}>
            <Modal.Container size="lg" placement="center" scroll="inside">
              <Modal.Dialog className="message-detail source-picker">
                <Modal.CloseTrigger aria-label="关闭群组选择" />
                <Modal.Header className="message-detail-header">
                  <Modal.Heading>选择群组或频道</Modal.Heading>
                  <p className="page-description">点击“监听”立即添加，可连续添加多个消息源。</p>
                  <TextField value={search} onChange={setSearch} aria-label="搜索群组或频道">
                    <Input placeholder="搜索已加载的名称或用户名" />
                  </TextField>
                </Modal.Header>
                <Modal.Body
                  className="message-detail-body source-picker-body"
                  aria-busy={dialogs.isFetching}
                >
                  {dialogs.isPending ? (
                    <div className="source-picker-loading" role="status">
                      <Spinner size="sm" aria-label="正在加载群组与频道" />
                      <p className="page-description">正在获取 Telegram 群组与频道…</p>
                    </div>
                  ) : dialogs.isError && !dialogs.data ? (
                    <div className="inline-actions">
                      <p role="alert" className="page-description">
                        {errorMessage(dialogs.error)}
                      </p>
                      <Button variant="tertiary" size="sm" onPress={() => void refreshDialogs()}>
                        重新获取
                      </Button>
                    </div>
                  ) : matchingDialogs.length === 0 ? (
                    <p className="page-description">
                      {query
                        ? "已加载的列表中没有匹配结果，可尝试加载更多或更换关键词。"
                        : "已加载的列表中没有可添加的群组或频道。"}
                    </p>
                  ) : (
                    <ul className="source-list">
                      {matchingDialogs.map((dialog) => (
                        <li key={dialog.chat_id} className="source-row">
                          <div className="source-description">
                            <h3 title={dialog.title}>{dialog.title}</h3>
                            <p className="page-description">
                              {dialog.kind === "channel" ? "频道" : "群组"}
                              {dialog.username ? ` · @${dialog.username}` : ""}
                            </p>
                          </div>
                          <Button
                            size="sm"
                            variant="secondary"
                            isDisabled={disabled || sources.isPending || sources.isError}
                            aria-label={`添加并监听 ${dialog.title}`}
                            onPress={() =>
                              void run(
                                () => api.addSource(dialog.chat_id),
                                undefined,
                                "已添加消息源并启用监听。",
                              )
                            }
                          >
                            监听
                          </Button>
                        </li>
                      ))}
                    </ul>
                  )}
                  {dialogs.hasNextPage && (
                    <Button
                      variant="tertiary"
                      isDisabled={disabled || dialogs.isFetching}
                      isPending={dialogs.isFetchingNextPage}
                      onPress={() =>
                        void queryActionNotice(
                          "telegram-dialogs",
                          () => dialogs.fetchNextPage(),
                          "群组列表已更新。",
                          "读取群组列表失败",
                        )
                      }
                    >
                      {dialogs.isFetchingNextPage ? "正在加载更多…" : "加载更多群组"}
                    </Button>
                  )}
                </Modal.Body>
                <Modal.Footer>
                  <Button
                    variant="tertiary"
                    isDisabled={disabled || dialogs.isFetching}
                    isPending={dialogs.isFetching && !dialogs.isFetchingNextPage}
                    onPress={() => void refreshDialogs()}
                  >
                    {dialogs.isFetching && !dialogs.isFetchingNextPage ? "正在加载…" : "刷新列表"}
                  </Button>
                  <Button onPress={() => setPickerOpen(false)}>完成</Button>
                </Modal.Footer>
              </Modal.Dialog>
            </Modal.Container>
          </Modal.Backdrop>
        </>
      ) : null}
    </>
  );
}
