// What the first-sync waiting screen shows for each sync status (#95, #105 minor).
import { test } from "node:test";
import assert from "node:assert/strict";
import { syncScreen } from "./sync-screen.ts";

test("while it reads, the count; a short last page means saving", () => {
  assert.deepEqual(syncScreen({ state: "running", submissions_read: 3500 }), {
    kind: "waiting",
    line: "3,500 submissions so far · about 2 s per 500",
  });
  assert.deepEqual(syncScreen({ state: "running", submissions_read: 4219 }), {
    kind: "waiting",
    line: "All 4,219 submissions read. Saving and scoring them…",
  });
  assert.equal(syncScreen({ state: "queued" }).kind, "waiting");
  assert.deepEqual(syncScreen({ state: "starting" }), { kind: "waiting", line: "Starting…" });
});

test("errors: no such user gets a handle box, anything else Try again", () => {
  assert.deepEqual(syncScreen({ state: "error", error_kind: "no_user" }), { kind: "no_user" });
  assert.deepEqual(syncScreen({ state: "error", error_kind: "cf_down" }), { kind: "retry", ours: false });
  assert.deepEqual(syncScreen({ state: "unreachable" }), { kind: "retry", ours: true });
});

test("a sync that vanished (the worker died, its status expired) offers Try again", () => {
  // Before: "never" fell through to "Starting…" forever (#105 minor).
  assert.deepEqual(syncScreen({ state: "never" }), { kind: "retry", ours: true });
});
