"use client";

import { Button, Link, Separator, Spinner } from "@heroui/react";
import {
  type InfiniteData,
  useInfiniteQuery,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  type AdFilter,
  api,
  errorMessage,
  type MessageSettings,
  type MessagesResponse,
  messageSettingsKey,
} from "@/lib/api";
import {
  noticeError,
  noticeRecovered,
  noticeSuccess,
  queryActionNotice,
  useQueryErrorNotice,
} from "@/lib/notifications";
import { isNewerMessageId, nextMessageCursor } from "./message-utils";
import { VirtualMessageList } from "./virtual-message-list";

const PAGE_SIZE = 20;
const TOP_THRESHOLD = 48;
type MessageBatch = MessagesResponse & { fetchedAt: number };

export function FeedWorkspace() {
  const settings = useQuery({
    queryKey: messageSettingsKey,
    queryFn: ({ signal }) => api.messageSettings(signal),
    refetchOnMount: "always",
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  useQueryErrorNotice("message-settings-query", settings, "读取消息设置失败");

  if (!settings.data)
    return (
      <>
        <div className="page-heading">
          <h1>消息</h1>
        </div>
        <div className="empty-state">
          {settings.isPending ? (
            <Spinner size="sm" aria-label="正在读取消息设置" />
          ) : (
            <Button
              variant="secondary"
              onPress={() =>
                void queryActionNotice(
                  "message-settings-query",
                  () => settings.refetch(),
                  "消息设置已更新。",
                  "读取消息设置失败",
                )
              }
            >
              重试
            </Button>
          )}
          <p className="page-description">
            {settings.isPending ? "正在读取消息设置" : errorMessage(settings.error)}
          </p>
        </div>
      </>
    );

  return <ConfiguredFeed key={String(settings.data.filter_ads)} settings={settings.data} />;
}

function ConfiguredFeed({ settings }: { settings: MessageSettings }) {
  const [showOnlyAds, setShowOnlyAds] = useState(false);
  const adFilter: AdFilter = showOnlyAds ? "only" : settings.filter_ads ? "exclude" : "all";

  return (
    <MessageStream
      key={adFilter}
      adFilter={adFilter}
      intervalSeconds={settings.refresh_interval_seconds}
      onToggleAds={() => {
        setShowOnlyAds((value) => !value);
        window.scrollTo(0, 0);
      }}
    />
  );
}

function MessageStream({
  adFilter,
  intervalSeconds,
  onToggleAds,
}: {
  adFilter: AdFilter;
  intervalSeconds: number;
  onToggleAds: () => void;
}) {
  const client = useQueryClient();
  const streamKey = useMemo(() => ["messages", "stream", adFilter] as const, [adFilter]);
  const headKey = useMemo(() => ["message-head", adFilter] as const, [adFilter]);
  const [refreshing, setRefreshing] = useState(false);
  const refreshInFlight = useRef(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const loadInFlight = useRef(false);
  const [atTop, setAtTop] = useState(true);
  const [detailOpen, setDetailOpen] = useState(false);
  const detailOpenRef = useRef(false);
  const refreshButtonRef = useRef<HTMLButtonElement>(null);
  const autoAttemptVersion = useRef(0);
  const messages = useInfiniteQuery({
    queryKey: streamKey,
    queryFn: async ({ pageParam, signal }): Promise<MessageBatch> => {
      const result = await api.messages({
        beforeId: pageParam,
        adFilter,
        limit: PAGE_SIZE,
        signal,
      });
      return { ...result, fetchedAt: Date.now() };
    },
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (lastPage, allPages, _lastParam, allParams) => {
      if (lastPage.items.length === 0) return undefined;
      if (allPages.length > 1) {
        const earlierIds = new Set(
          allPages.slice(0, -1).flatMap((page) => page.items.map((item) => item.id)),
        );
        if (lastPage.items.every((item) => earlierIds.has(item.id))) return undefined;
      }
      return nextMessageCursor(lastPage.next_cursor, allParams);
    },
    staleTime: "static",
    retry: false,
    refetchOnMount: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    refetchInterval: false,
  });
  useQueryErrorNotice(`feed-stream:${adFilter}`, messages, "读取消息失败");
  const firstPage = messages.data?.pages[0];
  const anchor = firstPage ? (firstPage.items[0]?.id ?? null) : undefined;
  const head = useQuery({
    queryKey: headKey,
    queryFn: async ({ signal }) => {
      const latest = await api.messages({ adFilter, limit: 1, signal });
      return latest.items[0]?.id ?? null;
    },
    enabled: intervalSeconds > 0 && anchor !== undefined,
    staleTime: 0,
    retry: false,
    refetchInterval: intervalSeconds > 0 ? intervalSeconds * 1000 : false,
    refetchOnMount: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  useQueryErrorNotice(
    `feed-check:${adFilter}`,
    {
      isError: intervalSeconds > 0 && head.isError,
      isSuccess: intervalSeconds > 0 && head.isSuccess,
      error: head.error,
    },
    "自动检查失败",
  );
  const items = useMemo(
    () => [
      ...new Map(
        messages.data?.pages.flatMap((page) => page.items).map((item) => [item.id, item]),
      ).values(),
    ],
    [messages.data],
  );
  const adCount = firstPage?.ad_total ?? 0;
  const nothingCollected = (firstPage?.unfiltered_total ?? 0) === 0;
  const showOnlyAds = adFilter === "only";
  const lastRefreshAt = firstPage?.fetchedAt;

  useEffect(() => {
    const updatePosition = () => setAtTop(window.scrollY <= TOP_THRESHOLD);
    updatePosition();
    window.addEventListener("scroll", updatePosition, { passive: true });
    return () => window.removeEventListener("scroll", updatePosition);
  }, []);

  const onDetailOpenChange = useCallback((open: boolean) => {
    detailOpenRef.current = open;
    setDetailOpen(open);
  }, []);

  const refreshLatest = useCallback(
    async (automatic = false) => {
      if (refreshInFlight.current) return;
      if (automatic && (window.scrollY > TOP_THRESHOLD || detailOpenRef.current)) {
        autoAttemptVersion.current = 0;
        return;
      }
      autoAttemptVersion.current = head.dataUpdatedAt;
      refreshInFlight.current = true;
      setRefreshing(true);
      try {
        await client.cancelQueries({ queryKey: streamKey, exact: true });
        const result = await api.messages({ adFilter, limit: PAGE_SIZE });
        // A user may begin reading while the automatic request is in flight.
        if (automatic && (window.scrollY > TOP_THRESHOLD || detailOpenRef.current)) {
          autoAttemptVersion.current = 0;
          return;
        }
        const latest: MessageBatch = { ...result, fetchedAt: Date.now() };
        client.setQueryData<InfiniteData<MessageBatch, string | undefined>>(streamKey, {
          pages: [latest],
          pageParams: [undefined],
        });
        client.setQueryData(headKey, latest.items[0]?.id ?? null);
        setLoadError(null);
        noticeRecovered(`feed-refresh:${adFilter}`);
        if (!automatic) {
          window.scrollTo(0, 0);
          noticeSuccess(`feed-refresh:${adFilter}`, "消息已刷新。");
        }
      } catch (cause) {
        noticeError(`feed-refresh:${adFilter}`, cause, "刷新失败，已保留当前消息", automatic);
      } finally {
        refreshInFlight.current = false;
        setRefreshing(false);
      }
    },
    [adFilter, client, head.dataUpdatedAt, headKey, streamKey],
  );

  useEffect(() => {
    if (
      intervalSeconds <= 0 ||
      !atTop ||
      detailOpen ||
      refreshing ||
      messages.isFetching ||
      !isNewerMessageId(head.data, anchor) ||
      !head.dataUpdatedAt ||
      autoAttemptVersion.current === head.dataUpdatedAt
    )
      return;
    autoAttemptVersion.current = head.dataUpdatedAt;
    void refreshLatest(true);
  }, [
    intervalSeconds,
    atTop,
    detailOpen,
    refreshing,
    messages.isFetching,
    head.data,
    head.dataUpdatedAt,
    anchor,
    refreshLatest,
  ]);

  const loadMore = useCallback(
    async (retry = false) => {
      if (
        loadInFlight.current ||
        refreshInFlight.current ||
        detailOpenRef.current ||
        !messages.hasNextPage ||
        messages.isFetching ||
        (!retry && (loadError || messages.isFetchNextPageError))
      )
        return;
      loadInFlight.current = true;
      setLoadError(null);
      try {
        const result = await messages.fetchNextPage({ cancelRefetch: false });
        if (result.isError) {
          setLoadError(errorMessage(result.error));
          noticeError(`feed-stream:${adFilter}`, result.error, "读取消息失败", !retry);
        } else if (result.isSuccess) {
          noticeRecovered(`feed-stream:${adFilter}`);
          if (retry) noticeSuccess(`feed-stream:${adFilter}`, "已加载更多消息。");
        }
      } catch (cause) {
        setLoadError(errorMessage(cause));
        noticeError(`feed-stream:${adFilter}`, cause, "读取消息失败", !retry);
      } finally {
        loadInFlight.current = false;
      }
    },
    [
      messages.hasNextPage,
      messages.isFetching,
      messages.isFetchNextPageError,
      messages.fetchNextPage,
      loadError,
      adFilter,
    ],
  );

  const canAutoLoad = Boolean(
    messages.hasNextPage &&
      !messages.isFetching &&
      !messages.isFetchNextPageError &&
      !loadError &&
      !refreshing &&
      !detailOpen,
  );

  return (
    <>
      <section className="page-heading feed-heading">
        <div className="feed-heading-copy">
          <div className="feed-title-line">
            <h1>消息</h1>
            <Button variant="tertiary" size="sm" onPress={onToggleAds}>
              {showOnlyAds ? "返回消息" : `查看广告${adCount > 0 ? `（${adCount}）` : ""}`}
            </Button>
          </div>
          <p className="feed-refresh-meta">
            <span>原始消息 · 未经 AI 分析</span>
            <span>{intervalSeconds > 0 ? `每 ${intervalSeconds} 秒自动刷新` : "手动刷新"}</span>
            <span>
              {lastRefreshAt ? (
                <>
                  上次刷新{" "}
                  <time
                    dateTime={new Date(lastRefreshAt).toISOString()}
                    title={new Date(lastRefreshAt).toLocaleString("zh-CN")}
                  >
                    {new Date(lastRefreshAt).toLocaleTimeString("zh-CN", { hour12: false })}
                  </time>
                </>
              ) : (
                "尚未刷新"
              )}
            </span>
          </p>
        </div>
        <Button
          ref={refreshButtonRef}
          variant="tertiary"
          size="sm"
          onPress={() => void refreshLatest()}
          isPending={refreshing}
          isDisabled={refreshing || messages.isFetching}
        >
          {refreshing ? "刷新中" : "刷新"}
        </Button>
      </section>
      <Separator />
      <section
        aria-label={showOnlyAds ? "疑似广告消息" : "已采集消息"}
        aria-busy={messages.isFetching || refreshing}
      >
        {messages.isPending ? (
          <div className="empty-state">
            <Spinner size="sm" aria-label="正在加载消息" />
            <p className="page-description">正在加载</p>
          </div>
        ) : !messages.data ? (
          <div className="empty-state">
            <h2>暂时无法读取消息</h2>
            <p className="page-description">{errorMessage(messages.error)}</p>
            <Button
              variant="secondary"
              onPress={() =>
                void queryActionNotice(
                  `feed-stream:${adFilter}`,
                  () => messages.refetch(),
                  "消息已加载。",
                  "读取消息失败",
                )
              }
            >
              重试
            </Button>
          </div>
        ) : items.length === 0 ? (
          <div className="empty-state">
            <h2>
              {nothingCollected
                ? "暂无消息"
                : showOnlyAds
                  ? "暂无疑似广告"
                  : "当前消息均被标记为疑似广告"}
            </h2>
            <p className="page-description">
              {nothingCollected
                ? "登录 Telegram 并启用消息源后，新消息会显示在这里。"
                : showOnlyAds
                  ? "当前消息中没有被规则标记的广告。"
                  : "原文仍然保留，可通过上方入口查看。"}
            </p>
            {nothingCollected && <Link href="/settings?tab=telegram">连接消息源</Link>}
          </div>
        ) : (
          <>
            <div className="list-status">
              <p className="page-description">
                {firstPage?.total ?? items.length} 条{showOnlyAds ? "疑似广告" : "消息"} · 已加载{" "}
                {items.length} 条
              </p>
            </div>
            <VirtualMessageList
              items={items}
              onDetailOpenChange={onDetailOpenChange}
              fallbackFocusRef={refreshButtonRef}
            />
            <LoadMoreStatus
              canAutoLoad={canAutoLoad}
              loading={messages.isFetchingNextPage}
              hasNextPage={messages.hasNextPage}
              error={
                loadError ?? (messages.isFetchNextPageError ? errorMessage(messages.error) : null)
              }
              onLoadMore={loadMore}
            />
          </>
        )}
      </section>
    </>
  );
}

function LoadMoreStatus({
  canAutoLoad,
  loading,
  hasNextPage,
  error,
  onLoadMore,
}: {
  canAutoLoad: boolean;
  loading: boolean;
  hasNextPage: boolean;
  error: string | null;
  onLoadMore: (retry?: boolean) => Promise<void>;
}) {
  const sentinelRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const sentinel = sentinelRef.current;
    if (!sentinel || !canAutoLoad) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) void onLoadMore();
      },
      { rootMargin: "160px 0px" },
    );
    observer.observe(sentinel);
    return () => observer.disconnect();
  }, [canAutoLoad, onLoadMore]);

  return (
    <div ref={sentinelRef} className="feed-load-more">
      {error ? (
        <div className="inline-actions">
          <Button variant="secondary" size="sm" onPress={() => void onLoadMore(true)}>
            重试加载
          </Button>
        </div>
      ) : loading ? (
        <Spinner size="sm" aria-label="正在加载更早消息" />
      ) : (
        <p className="page-description">{hasNextPage ? "继续向下滚动加载" : "已显示全部消息"}</p>
      )}
    </div>
  );
}
