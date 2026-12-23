import assert from "node:assert/strict";
import test from "node:test";
import { importCount, matchedSelection } from "../importSelection.ts";

test("custom count is an exact positive integer, all is unbounded", () => {
  for (const text of ["", "0", "1e2", "1.5", "-3", "9007199254740992"]) {
    assert.equal(importCount("custom", text), 0);
  }
  assert.equal(importCount("custom", "1234"), 1234);
  assert.equal(importCount("all", ""), null);
  for (const n of [10, 25, 50, 100, 200]) assert.equal(importCount(String(n), ""), n);
});

test("combined limit and isolated platform failure", () => {
  const request = { count: 25, chesscom_username: "white", lichess_username: "black" };
  const chess = { source: "chesscom", count: 22 };
  const lichess = { source: "lichess", count: 18 };
  assert.equal(matchedSelection(request, [chess, lichess]).matches, 25);
  for (const failed of [chess, lichess]) {
    const other = failed === chess ? lichess : chess;
    const result = matchedSelection(request, [{ ...failed, failed: true }, other]);
    assert.equal(result.matches, other.count);
    assert.equal(result.selected[failed.source + "_username"], null);
    assert.ok(result.selected[other.source + "_username"]);
  }
});
