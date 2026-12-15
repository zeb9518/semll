"use client";

import { Button, Chip, Modal } from "@heroui/react";
import { Maximize2 } from "lucide-react";
import { useLayoutEffect, useMemo, useRef, useState } from "react";
import type { RawMessage } from "@/lib/api";
import { extractMessageTags } from "./message-utils";

export function MessageRow({
  message,
  onOpenDetails,
}: {
  message: RawMessage;
  onOpenDetails: (message: RawMessage, trigger: Element) => void;
}) {
  const { tags, extraCount } = useMemo(() => extractMessageTags(message.text), [message.text]);
  const textRef = useRef<HTMLParagraphElement>(null);
  const [isOverflowing, setIsOverflowing] = useState(false);

  // biome-ignore lint/correctness/useExhaustiveDependencies: Text edits can change overflow without changing the clamped box size.
  useLayoutEffect(() => {
    const element = textRef.current;
    if (!element) return;
    const measure = () => setIsOverflowing(element.scrollHeight > element.clientHeight + 1);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [message.text]);
  const timestamp = new Date(message.published_at).toLocaleString("zh-CN");

  return (
    <article className="event-row" data-message-id={message.id}>
      <div className="message-row-heading">
        <div className="message-meta">
          <h2>{message.source}</h2>
          <time dateTime={message.published_at}>{timestamp}</time>
          {message.revision !== "original" && <span>已编辑</span>}
          {message.is_ad && <span>疑似广告</span>}
        </div>
        {isOverflowing && (
          <Button
            isIconOnly
            variant="tertiary"
            size="sm"
            aria-label="查看消息详情"
            onPress={(event) => onOpenDetails(message, event.target)}
          >
            <Maximize2 size={16} strokeWidth={1.5} aria-hidden="true" />
          </Button>
        )}
      </div>
      {tags.length > 0 && (
        <div className="message-tags">
          {tags.map((tag) => (
            <Chip
              key={tag}
              size="sm"
              className={tag.startsWith("$") ? "message-tag-ticker" : "message-tag-topic"}
              variant="soft"
              title={tag}
            >
              <Chip.Label>{tag}</Chip.Label>
            </Chip>
          ))}
          {extraCount > 0 && <span className="message-tag-count">+{extraCount}</span>}
        </div>
      )}
      <p ref={textRef} className="message-text">
        {message.text || "这条消息没有文字内容。"}
      </p>
      {message.is_ad && message.ad_reasons.length > 0 && (
        <p className="ad-reasons">识别依据：{message.ad_reasons.join("；")}</p>
      )}
    </article>
  );
}

export function MessageDetails({
  message,
  isOpen,
  onClose,
}: {
  message: RawMessage | null;
  isOpen: boolean;
  onClose: () => void;
}) {
  return (
    <Modal.Backdrop
      variant="opaque"
      isOpen={isOpen}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      {message && (
        <Modal.Container size="lg" placement="center" scroll="inside">
          <Modal.Dialog className="message-detail">
            <Modal.CloseTrigger aria-label="关闭详情" />
            <Modal.Header className="message-detail-header">
              <Modal.Heading>{message.source}</Modal.Heading>
              <p className="page-description">
                <time dateTime={message.published_at}>
                  {new Date(message.published_at).toLocaleString("zh-CN")}
                </time>
                {message.revision !== "original" ? " · 已编辑" : ""}
                {message.is_ad ? " · 疑似广告" : ""}
              </p>
            </Modal.Header>
            <Modal.Body className="message-detail-body">
              <p className="message-full-text">{message.text || "这条消息没有文字内容。"}</p>
              {message.is_ad && message.ad_reasons.length > 0 && (
                <p className="ad-reasons">识别依据：{message.ad_reasons.join("；")}</p>
              )}
            </Modal.Body>
          </Modal.Dialog>
        </Modal.Container>
      )}
    </Modal.Backdrop>
  );
}
