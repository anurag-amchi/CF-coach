// When the plan page makes a code-only plan, and when it asks first (#98, fixed in #105).
// Pure functions, no imports: Node runs the tests on this file directly (fallback.test.ts).

export const AI_DOWN = "The AI coach isn't answering right now.";

type RunKind = "plan" | "adjust" | "question";
type Outcome = "saved" | "answered" | "no_plan" | "max_steps" | "budget" | "error";

// How a run's event stream ended.
export type RunEnd =
  | { kind: "done"; outcome: Outcome }
  | { kind: "error"; code: string } // our `event: error` frame: validation or internal
  | { kind: "lost" }; //               the connection closed with no closing frame

/**
 * The reason to show with a code-only plan, or null = no fallback.
 * Only a plan run that produced no plan falls back, and only when the AI failed: a step
 * or token limit, a crash, or a lost stream. A `validation` error is ours and says what
 * to fix (an unknown avoid tag), so it is shown instead.
 */
export function fallbackReason(kind: RunKind, gotPlan: boolean, end: RunEnd): string | null {
  if (kind !== "plan" || gotPlan) return null;
  switch (end.kind) {
    case "done":
      return end.outcome === "budget" || end.outcome === "max_steps" || end.outcome === "error"
        ? AI_DOWN
        : null;
    case "error":
      return end.code === "validation" ? null : AI_DOWN;
    case "lost":
      return AI_DOWN;
  }
}

/**
 * What to ask before the current plan is overwritten (by a code-only plan or a showcase
 * copy), or null = go ahead. `slot` is the plan really in use now (GET /api/plans/current),
 * not what's on screen. Only an AI plan is worth asking about. A guest has one slot (#64)
 * and may lose today's free plan; an account keeps the old plan in its history (#82), and
 * is told so (#105 minor).
 */
export function replaceWarning(
  slot: { handle: string; made_by: "ai" | "code" | "mcp" } | null,
  signedIn: boolean,
): string | null {
  if (slot === null || slot.made_by === "code") return null;   // "mcp" = an AI plan too (#123)
  return signedIn
    ? `This replaces your current plan for ${slot.handle}. It stays in your plan history.`
    : `This replaces your plan for ${slot.handle}.`;
}

// What a run usually costs (RUN_RESERVE in budget.py): below this the API refuses a run.
const RUN_RESERVE = 10_000;

/**
 * Is there room for an AI run today? The site's budget, and for an account its own daily
 * share too (my_tokens_left; null for guests). null budget = not loaded yet: say yes and
 * let the API decide.
 */
export function hasAiRoom(
  budget: { used_tokens: number; cap_tokens: number; my_tokens_left?: number | null } | null,
): boolean {
  if (budget === null) return true;
  const site = budget.used_tokens + RUN_RESERVE <= budget.cap_tokens;
  const mine = budget.my_tokens_left == null || budget.my_tokens_left >= RUN_RESERVE;
  return site && mine;
}

/**
 * Are adjust and the question chips greyed out ("back at 05:30 IST")? When there's no
 * room, or a run was just refused for tokens. Not after a model failure (AI_DOWN): that
 * may pass in a minute, and "back at 05:30" would be wrong.
 */
export function aiOff(room: boolean, fallbackReasonShown: string | null): boolean {
  return !room || (fallbackReasonShown !== null && fallbackReasonShown !== AI_DOWN);
}
