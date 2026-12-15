const urlPattern =
  /(?:https?:\/\/|tg:\/\/|www\.)[^\s<>"']+|(?:[\p{L}\p{N}-]+\.)+[\p{L}]{2,}[/?#][^\s<>"']*/giu;

/** Labels are hints extracted from text, not verified instruments or AI classifications. */
export function extractMessageTags(text: string): { tags: string[]; extraCount: number } {
  const withoutUrls = text.replace(urlPattern, (url) => " ".repeat(url.length));
  const tokens = /\$[A-Za-z]{1,6}(?:[._-][A-Za-z0-9]{1,4})?|#[\p{L}\p{M}\p{N}_]+/gu;
  const found = new Map<string, string>();

  for (const match of withoutUrls.matchAll(tokens)) {
    const token = match[0];
    const start = match.index;
    const before = withoutUrls[start - 1] ?? "";
    const after = withoutUrls[start + token.length] ?? "";
    if (/[A-Za-z0-9_/#$]/.test(before)) continue;

    if (token.startsWith("$")) {
      const next = withoutUrls[start + token.length + 1] ?? "";
      if (/[A-Za-z0-9_]/.test(after) || (/[._-]/.test(after) && /[A-Za-z0-9._-]/.test(next)))
        continue;
      const ticker = token.toUpperCase();
      found.set(ticker, ticker);
    } else {
      if (!/\p{L}/u.test(token) || Array.from(token).length > 65) continue;
      const normalized = token.normalize("NFC");
      const key = normalized.toLowerCase();
      if (!found.has(key)) found.set(key, normalized);
    }
  }

  const all = [...found.values()];
  return { tags: all.slice(0, 6), extraCount: Math.max(0, all.length - 6) };
}

export function previewMessage(text: string, maxCharacters = 280): string {
  const characters = Array.from(text);
  return characters.length <= maxCharacters
    ? text
    : `${characters.slice(0, maxCharacters).join("")}…`;
}

/** undefined means the latest page is not loaded; null means it was loaded and empty. */
export function isNewerMessageId(
  candidate: string | null | undefined,
  anchor: string | null | undefined,
): boolean {
  if (!candidate || anchor === undefined) return false;
  if (anchor === null) return true;
  if (!/^\d+$/.test(candidate) || !/^\d+$/.test(anchor)) return false;
  return BigInt(candidate) > BigInt(anchor);
}

/** Stop malformed, repeated, or non-descending cursors before scheduling another request. */
export function nextMessageCursor(
  cursor: string | null,
  requestedCursors: readonly (string | undefined)[],
): string | undefined {
  if (!cursor || !/^\d+$/.test(cursor) || requestedCursors.includes(cursor)) return undefined;
  const previous = requestedCursors.at(-1);
  if (previous && (!/^\d+$/.test(previous) || BigInt(cursor) >= BigInt(previous))) return undefined;
  return cursor;
}
