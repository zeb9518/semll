"use client";

import { defaultRangeExtractor, type Range, useWindowVirtualizer } from "@tanstack/react-virtual";
import { type RefObject, useCallback, useLayoutEffect, useRef, useState } from "react";
import type { RawMessage } from "@/lib/api";
import { MessageDetails, MessageRow } from "./message-row";

export function VirtualMessageList({
  items,
  onDetailOpenChange,
  fallbackFocusRef,
}: {
  items: RawMessage[];
  onDetailOpenChange: (open: boolean) => void;
  fallbackFocusRef: RefObject<HTMLButtonElement | null>;
}) {
  const listRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLElement | null>(null);
  const [scrollMargin, setScrollMargin] = useState(0);
  const [selectedMessage, setSelectedMessage] = useState<RawMessage | null>(null);
  const [isDetailOpen, setIsDetailOpen] = useState(false);
  const [pinnedId, setPinnedId] = useState<string | null>(null);
  const pinnedIndex = items.findIndex((item) => item.id === pinnedId);
  const getItemKey = useCallback((index: number) => items[index].id, [items]);
  const rangeExtractor = useCallback(
    (range: Range) => {
      const indexes = defaultRangeExtractor(range);
      // Keep at most one focused trigger mounted so the dialog can restore focus safely.
      if (pinnedIndex >= 0 && !indexes.includes(pinnedIndex))
        return [...indexes, pinnedIndex].sort((left, right) => left - right);
      return indexes;
    },
    [pinnedIndex],
  );
  const virtualizer = useWindowVirtualizer({
    count: items.length,
    getItemKey,
    estimateSize: () => 220,
    overscan: 4,
    scrollMargin,
    rangeExtractor,
    useFlushSync: false,
  });

  useLayoutEffect(() => {
    const list = listRef.current;
    if (!list) return;
    const measureOffset = () => {
      const top = list.getBoundingClientRect().top + window.scrollY;
      setScrollMargin((previous) => (Math.abs(previous - top) < 0.5 ? previous : top));
    };
    measureOffset();
    const observer = new ResizeObserver(measureOffset);
    observer.observe(list.closest("main") ?? list.parentElement ?? list);
    const header = document.querySelector(".app-header");
    if (header) observer.observe(header);
    window.addEventListener("resize", measureOffset);
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", measureOffset);
    };
  }, []);

  const openDetails = useCallback(
    (message: RawMessage, trigger: Element) => {
      triggerRef.current = trigger instanceof HTMLElement ? trigger : null;
      setPinnedId(message.id);
      setSelectedMessage(message);
      setIsDetailOpen(true);
      onDetailOpenChange(true);
    },
    [onDetailOpenChange],
  );

  return (
    <>
      <div
        ref={listRef}
        className="event-list virtual-message-list"
        data-loaded-count={items.length}
        style={{ height: virtualizer.getTotalSize() }}
      >
        {virtualizer.getVirtualItems().map((row) => (
          <div
            key={row.key}
            ref={virtualizer.measureElement}
            data-index={row.index}
            className="virtual-message-row"
            style={{ transform: `translateY(${row.start - scrollMargin}px)` }}
          >
            <MessageRow message={items[row.index]} onOpenDetails={openDetails} />
          </div>
        ))}
      </div>
      <MessageDetails
        message={selectedMessage}
        isOpen={isDetailOpen}
        onClose={() => {
          // Keep dialog content mounted through the overlay exit animation.
          setIsDetailOpen(false);
          onDetailOpenChange(false);
          requestAnimationFrame(() => {
            const trigger = triggerRef.current;
            if (trigger?.isConnected) trigger.focus({ preventScroll: true });
            else fallbackFocusRef.current?.focus({ preventScroll: true });
          });
        }}
      />
    </>
  );
}
