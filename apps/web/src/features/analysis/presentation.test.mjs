import assert from "node:assert/strict";
import test from "node:test";
import { advanceCursor, availability, validNextCursor } from "./presentation.ts";

test("notification cursor preserves 64-bit precision and ignores invalid/repeated IDs", () => {
  assert.equal(
    advanceCursor("9007199254740993", [
      "9007199254740992",
      "9007199254740993",
      "invalid",
      "9007199254740994",
    ]),
    "9007199254740994",
  );
  assert.equal(advanceCursor("invalid", []), "0");
});
test("analysis pagination rejects loops and cursors moving in the wrong direction", () => {
  assert.equal(validNextCursor(undefined, "9007199254740993", [undefined]), true);
  assert.equal(
    validNextCursor("9007199254740993", "9007199254740992", [undefined, "9007199254740993"]),
    true,
  );
  for (const candidate of ["9007199254740993", "9007199254740994", "broken", null])
    assert.equal(
      validNextCursor("9007199254740993", candidate, [undefined, "9007199254740993"]),
      false,
    );
});
test("availability does not claim analysis is running with disabled models or offline worker", () => {
  const status = {
    enabled: true,
    model_ready: true,
    worker_state: "running",
    queue: { budget_wait: 0 },
    message: null,
  };
  assert.match(availability({ ...status, enabled: false }), /未开启/);
  assert.match(availability({ ...status, model_ready: false }), /尚未就绪/);
  assert.match(availability({ ...status, worker_state: "offline" }), /离线/);
  assert.match(availability({ ...status, queue: { budget_wait: 1 } }), /等待可用预算/);
});
