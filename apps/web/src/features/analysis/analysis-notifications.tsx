"use client";

import { Button, Modal, toast } from "@heroui/react";
import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { Bell } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import {
  noticeError,
  noticeSuccess,
  queryActionNotice,
  useQueryErrorNotice,
} from "@/lib/notifications";
import { AnalysisDetails } from "./analysis-details";
import { type AnalysisNotification, analysisApi } from "./api";
import { advanceCursor } from "./presentation";

const cursorKey = "smell.analysis.notification-cursor";
export function AnalysisNotifications() {
  const client = useQueryClient();
  const bellRef = useRef<HTMLButtonElement>(null);
  const [cursor, setCursor] = useState("0");
  const [ready, setReady] = useState(false);
  const [inboxOpen, setInboxOpen] = useState(false);
  const [eventId, setEventId] = useState<string | null>(null);
  const [marking, setMarking] = useState<string | null>(null);
  const baseline = useRef(true);
  const toastId = useRef<string | null>(null);
  const lastBatch = useRef("");
  useEffect(() => {
    try {
      const saved = localStorage.getItem(cursorKey);
      if (saved && /^\d+$/.test(saved)) setCursor(saved);
    } catch {
      /* Storage may be disabled; server read state remains durable. */
    }
    setReady(true);
  }, []);
  const polling = useQuery({
    queryKey: ["analysis-notification-poll", cursor],
    queryFn: ({ signal }) => analysisApi.notifications(cursor, false, signal),
    enabled: ready,
    refetchInterval: 2000,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    retry: false,
    gcTime: 0,
  });
  const inbox = useInfiniteQuery({
    queryKey: ["analysis-notification-inbox"],
    initialPageParam: "0",
    queryFn: ({ pageParam, signal }) => analysisApi.notifications(pageParam, true, signal),
    getNextPageParam: (last, _pages, param, params) =>
      last.next_cursor &&
      !params.includes(last.next_cursor) &&
      BigInt(last.next_cursor) > BigInt(param)
        ? last.next_cursor
        : undefined,
    enabled: inboxOpen,
    refetchOnWindowFocus: false,
    retry: false,
  });
  useQueryErrorNotice("analysis-notifications", polling, "读取站内通知失败");
  useQueryErrorNotice(
    "analysis-inbox",
    { ...inbox, isError: inboxOpen && inbox.isError, isSuccess: inboxOpen && inbox.isSuccess },
    "读取未读通知失败",
  );

  useEffect(() => {
    const data = polling.data;
    if (!data || !ready) return;
    const fresh = data.items.filter(
      (item) => /^\d+$/.test(item.id) && BigInt(item.id) > BigInt(cursor),
    );
    const next = advanceCursor(
      cursor,
      fresh.map((item) => item.id),
    );
    const unread = fresh.filter((item) => item.read_at === null);
    if (!baseline.current && unread.length > 0 && lastBatch.current !== next) {
      lastBatch.current = next;
      const latest = unread[unread.length - 1];
      const options = {
        timeout: 0,
        variant: "default" as const,
        indicator: <Bell size={16} aria-hidden="true" />,
        description: `${latest.title} · ${Array.from(latest.message).slice(0, 90).join("")} · 原文未独立核验${unread.length > 1 ? ` · 另有 ${unread.length - 1} 条` : ""}`,
        actionProps: {
          children: "查看详情",
          onPress: () => {
            setInboxOpen(false);
            setEventId(latest.event_id);
            if (toastId.current) toast.close(toastId.current);
          },
        },
      };
      toastId.current = toastId.current
        ? toast.update(toastId.current, "紧急消息提醒", options)
        : toast("紧急消息提醒", options);
      void client.invalidateQueries({ queryKey: ["analysis-notification-inbox"] });
    }
    if (next !== cursor) {
      try {
        localStorage.setItem(cursorKey, next);
      } catch {
        /* Only opaque IDs are persisted. */
      }
      setCursor(next);
    }
    if (!data.next_cursor) baseline.current = false;
  }, [polling.data, cursor, ready, client]);

  async function markRead(notification: AnalysisNotification) {
    if (marking) return;
    setMarking(notification.id);
    try {
      await analysisApi.readNotification(notification.id);
      await Promise.all([
        client.invalidateQueries({ queryKey: ["analysis-notification-inbox"] }),
        client.invalidateQueries({ queryKey: ["analysis-notification-poll"] }),
      ]);
      noticeSuccess("analysis-notification-read", "通知已标为已读。");
    } catch (error) {
      noticeError("analysis-notification-read", error, "标记已读失败");
    } finally {
      setMarking(null);
    }
  }
  async function markAllRead() {
    if (marking) return;
    setMarking("all");
    try {
      await analysisApi.readAllNotifications();
      if (toastId.current) {
        toast.close(toastId.current);
        toastId.current = null;
      }
      await Promise.all([
        client.invalidateQueries({ queryKey: ["analysis-notification-inbox"] }),
        client.invalidateQueries({ queryKey: ["analysis-notification-poll"] }),
      ]);
      noticeSuccess("analysis-notification-read", "站内通知已全部标为已读。");
    } catch (error) {
      noticeError("analysis-notification-read", error, "全部标为已读失败");
    } finally {
      setMarking(null);
    }
  }
  const unread = polling.data?.unread_count ?? inbox.data?.pages[0]?.unread_count ?? 0;
  const notifications = [
    ...new Map(
      inbox.data?.pages.flatMap((page) => page.items).map((item) => [item.id, item]) ?? [],
    ).values(),
  ];
  return (
    <>
      <Button
        ref={bellRef}
        className="notification-button"
        variant="tertiary"
        size="sm"
        aria-label={`站内通知${unread > 0 ? `，${unread} 条未读` : ""}`}
        onPress={() => setInboxOpen(true)}
      >
        <Bell size={17} strokeWidth={1.5} aria-hidden="true" />
        {unread > 0 && <span>{unread > 99 ? "99+" : unread}</span>}
      </Button>
      <Modal.Backdrop variant="opaque" isOpen={inboxOpen} onOpenChange={setInboxOpen}>
        <Modal.Container size="lg" placement="center" scroll="inside">
          <Modal.Dialog className="message-detail notification-inbox">
            <Modal.CloseTrigger aria-label="关闭通知" />
            <Modal.Header className="notification-inbox-header">
              <div className="notification-inbox-heading">
                <Modal.Heading>站内通知</Modal.Heading>
                <Button
                  size="sm"
                  variant="tertiary"
                  isDisabled={marking !== null || unread === 0}
                  isPending={marking === "all"}
                  onPress={() => void markAllRead()}
                >
                  全部已读
                </Button>
              </div>
              <p className="page-description">未读紧急线索保留在这里，原文未经独立核验。</p>
            </Modal.Header>
            <Modal.Body className="message-detail-body">
              {notifications.length === 0 ? (
                <div className="empty-state">
                  <p className="page-description">
                    {inbox.isPending
                      ? "正在读取通知"
                      : inbox.isError
                        ? "无法读取未读通知"
                        : "没有未读通知"}
                  </p>
                </div>
              ) : (
                notifications.map((notification) => (
                  <article className="notification-row" key={notification.id}>
                    <h3>{notification.title}</h3>
                    <p>{notification.message}</p>
                    <time dateTime={notification.created_at}>
                      {new Date(notification.created_at).toLocaleString("zh-CN")}
                    </time>
                    <div className="inline-actions">
                      <Button
                        size="sm"
                        variant="secondary"
                        onPress={() => {
                          setInboxOpen(false);
                          setEventId(notification.event_id);
                        }}
                      >
                        查看详情
                      </Button>
                      <Button
                        size="sm"
                        variant="tertiary"
                        isDisabled={marking !== null}
                        isPending={marking === notification.id}
                        onPress={() => void markRead(notification)}
                      >
                        标为已读
                      </Button>
                    </div>
                  </article>
                ))
              )}
              {inbox.isError && (
                <Button
                  variant="secondary"
                  onPress={() =>
                    void queryActionNotice(
                      "analysis-inbox",
                      () => inbox.refetch(),
                      "通知已更新。",
                      "读取未读通知失败",
                    )
                  }
                >
                  重试
                </Button>
              )}
              {inbox.hasNextPage && (
                <Button
                  variant="tertiary"
                  isDisabled={inbox.isFetchingNextPage}
                  onPress={() =>
                    void queryActionNotice(
                      "analysis-inbox",
                      () => inbox.fetchNextPage(),
                      "已加载更多通知。",
                      "读取未读通知失败",
                    )
                  }
                >
                  更多通知
                </Button>
              )}
            </Modal.Body>
          </Modal.Dialog>
        </Modal.Container>
      </Modal.Backdrop>
      <AnalysisDetails
        eventId={eventId}
        onClose={() => {
          setEventId(null);
          requestAnimationFrame(() => bellRef.current?.focus());
        }}
      />
    </>
  );
}
