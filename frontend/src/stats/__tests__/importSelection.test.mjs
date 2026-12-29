import assert from "node:assert/strict";
import test from "node:test";
import { importCount } from "../importSelection.ts";

test("custom count is an exact positive integer, all is unbounded", () => {
  for (const text of ["", "0", "1e2", "1.5", "-3", "9007199254740992"]) {
    assert.equal(importCount("custom", text), 0);
  }
  assert.equal(importCount("custom", "1234"), 1234);
  assert.equal(importCount("all", ""), null);
  for (const n of [10, 25, 50, 100, 200]) assert.equal(importCount(String(n), ""), n);
});
