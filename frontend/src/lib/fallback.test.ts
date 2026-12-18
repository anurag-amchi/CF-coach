// The plan page's two decisions about code-only plans (#98, fixed in #105). Plain
// TypeScript, so Node runs it with no test framework: `npm test`.
import { test } from "node:test";
import assert from "node:assert/strict";
import { AI_DOWN, aiOff, fallbackReason, hasAiRoom, replaceWarning } from "./fallback.ts";

test("a plan run that ends without a plan falls back", () => {
  for (const outcome of ["budget", "max_steps", "error"] as const) {
    assert.equal(fallbackReason("plan", false, { kind: "done", outcome }), AI_DOWN);
  }
  assert.equal(fallbackReason("plan", false, { kind: "error", code: "internal" }), AI_DOWN);
  assert.equal(fallbackReason("plan", false, { kind: "lost" }), AI_DOWN);
});

test("our own validation error is shown, never replaced by a code plan", () => {
  // e.g. "unknown tag 'dpp'" for an avoid tag: the user can fix it (#105 item 3)
  assert.equal(fallbackReason("plan", false, { kind: "error", code: "validation" }), null);
});

test("a run that made a plan, or wasn't a plan run, never falls back", () => {
  assert.equal(fallbackReason("plan", true, { kind: "done", outcome: "error" }), null);
  assert.equal(fallbackReason("plan", false, { kind: "done", outcome: "saved" }), null);
  assert.equal(fallbackReason("question", false, { kind: "lost" }), null);
  assert.equal(fallbackReason("adjust", false, { kind: "done", outcome: "budget" }), null);
});

test("a guest is asked before their AI plan is replaced, whatever its handle", () => {
  assert.equal(
    replaceWarning({ handle: "rainboy", made_by: "ai" }, false),
    "This replaces your plan for rainboy.",
  );
});

test("nothing to ask about: an empty slot or a code plan", () => {
  assert.equal(replaceWarning(null, false), null);
  assert.equal(replaceWarning({ handle: "rainboy", made_by: "code" }, false), null);
  assert.equal(replaceWarning({ handle: "TitanCoder1258", made_by: "code" }, true), null);
});

test("an account is asked too, and told the plan stays in its history", () => {
  // #105 minor: an account's AI plan was replaced by a code plan without a word
  assert.equal(
    replaceWarning({ handle: "TitanCoder1258", made_by: "ai" }, true),
    "This replaces your current plan for TitanCoder1258. It stays in your plan history.",
  );
});

test("a plan an MCP client's model made is asked about like an AI plan (#123)", () => {
  assert.equal(
    replaceWarning({ handle: "TitanCoder1258", made_by: "mcp" }, true),
    "This replaces your current plan for TitanCoder1258. It stays in your plan history.",
  );
});

test("room for an AI run: the site's budget and, for an account, its own", () => {
  const site = { used_tokens: 50_000, cap_tokens: 150_000 };
  assert.equal(hasAiRoom(null), true); // not loaded yet: let the API decide
  assert.equal(hasAiRoom({ ...site, my_tokens_left: null }), true); // a guest
  assert.equal(hasAiRoom({ ...site, my_tokens_left: 10_000 }), true); // exactly one run
  assert.equal(hasAiRoom({ ...site, my_tokens_left: 9_999 }), false); // the account's 40k
  assert.equal(hasAiRoom({ used_tokens: 140_001, cap_tokens: 150_000, my_tokens_left: null }), false);
});

test("the AI controls are off for token reasons, not after a model failure", () => {
  assert.equal(aiOff(true, null), false);
  assert.equal(aiOff(false, null), true); // no room
  assert.equal(aiOff(true, "You've used your AI tokens for today (back at 05:30 IST)."), true);
  assert.equal(aiOff(true, AI_DOWN), false); // Groq hiccup: the user may try again now
});
