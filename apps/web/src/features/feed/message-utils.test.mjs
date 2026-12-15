import assert from "node:assert/strict";
import test from "node:test";
import {
  extractMessageTags,
  isNewerMessageId,
  nextMessageCursor,
  previewMessage,
} from "./message-utils.ts";

test("extracts and deduplicates stock tickers and multilingual hashtags", () => {
  assert.deepEqual(
    extractMessageTags("$nvda $NVDA #比特币 #比特币 #AI #ai $BRK.B $ABC_DEF $BRK-B"),
    {
      tags: ["$NVDA", "#比特币", "#AI", "$BRK.B", "$ABC_DEF", "$BRK-B"],
      extraCount: 0,
    },
  );
});

test("skips prices, numeric hashtags, embedded tokens and URL fragments", () => {
  const text =
    "$199 $199.99 #123 abc$NVDA https://example.com/#比特币 https://x.test/$TSLA www.a.test/#AI example.com#BTC $TOOLONGTICKER";
  assert.deepEqual(extractMessageTags(text), { tags: [], extraCount: 0 });
});

test("keeps punctuation boundaries and tags next to Chinese prose", () => {
  assert.deepEqual(extractMessageTags("关注$NVDA，( $TSLA. ) #比特币上涨 #café #cafe\u0301"), {
    tags: ["$NVDA", "$TSLA", "#比特币上涨", "#café"],
    extraCount: 0,
  });
});

test("caps visible labels and counts only additional unique tags", () => {
  assert.deepEqual(extractMessageTags("#一 #二 #三 #四 #五 #六 #七 #八 #八"), {
    tags: ["#一", "#二", "#三", "#四", "#五", "#六"],
    extraCount: 2,
  });
});

test("does not extract a truncated ticker from malformed symbols", () => {
  assert.deepEqual(extractMessageTags("$NVDA20 $BRK.BBBBB $AAPL--B $ABC_DEF12"), {
    tags: [],
    extraCount: 0,
  });
});

test("previews keep short text exact and never split a Unicode surrogate pair", () => {
  const text = "😀".repeat(281);
  assert.equal(previewMessage("$NVDA\n#比特币"), "$NVDA\n#比特币");
  assert.equal(previewMessage(text), `${"😀".repeat(280)}…`);
  assert.equal(Array.from(text).length, 281);
});

test("compares 64-bit ids without rounding or false positives from older pages", () => {
  assert.equal(isNewerMessageId("9007199254740993", "9007199254740992"), true);
  assert.equal(isNewerMessageId("9007199254740992", "9007199254740993"), false);
  assert.equal(isNewerMessageId("9223372036854775807", "9223372036854775807"), false);
});

test("distinguishes an empty latest page from an uninitialized anchor", () => {
  assert.equal(isNewerMessageId("123", null), true);
  assert.equal(isNewerMessageId("123", undefined), false);
  assert.equal(isNewerMessageId(null, "123"), false);
  assert.equal(isNewerMessageId("unexpected-id", "123"), false);
});

test("pagination stops repeated, cyclic and non-descending cursors", () => {
  assert.equal(nextMessageCursor("80", [undefined, "100", "80"]), undefined);
  assert.equal(nextMessageCursor("100", [undefined, "100", "80"]), undefined);
  assert.equal(nextMessageCursor("120", [undefined, "100"]), undefined);
  assert.equal(nextMessageCursor("0100", [undefined, "100"]), undefined);
  assert.equal(nextMessageCursor(null, [undefined]), undefined);
  assert.equal(nextMessageCursor("invalid", [undefined]), undefined);
});

test("pagination preserves valid 64-bit descending cursors without rounding", () => {
  assert.equal(nextMessageCursor("9007199254740993", [undefined]), "9007199254740993");
  assert.equal(
    nextMessageCursor("9007199254740992", [undefined, "9007199254740993"]),
    "9007199254740992",
  );
});
