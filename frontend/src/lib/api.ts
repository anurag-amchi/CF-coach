// Server-side calls to FastAPI (slice 3c, decision #76).
// Types come from api-types.ts, which is generated from openapi.json (npm run gen:api),
// so a renamed field in contract.py becomes a TypeScript error here, not a blank page.
import type { components } from "./api-types";

export type Profile = components["schemas"]["ProfileOut"];
export type Tag = components["schemas"]["TagOut"];
export type ApiErrorBody = components["schemas"]["ErrorBody"];
export type Progress = components["schemas"]["ProgressOut"];
export type SyncStatus = components["schemas"]["SyncStatusOut"];
export type Plan = components["schemas"]["PlanOut"];
export type PlanItem = components["schemas"]["PlanItemOut"];
export type RunIn = components["schemas"]["RunIn"];
export type RunCreated = components["schemas"]["RunCreatedOut"];
export type ItemAction = components["schemas"]["ItemActionIn"]["action"];
// A live step (SSE). OpenAPI only sees it inside the trace, as TraceStepOut, which adds
// the call + result: the live frame is that step without them.
export type TraceStep = components["schemas"]["TraceStepOut"];
export type StepEvent = Omit<TraceStep, "call" | "result">;
export type DoneEvent = components["schemas"]["DoneEvent"];
export type Me = components["schemas"]["MeOut"];
export type Budget = components["schemas"]["BudgetOut"];
export type RunTrace = components["schemas"]["RunOut"];
export type Insight = components["schemas"]["InsightOut"];
export type Suggestion = components["schemas"]["SuggestionOut"];
export type CodePlanIn = components["schemas"]["CodePlanIn"];
export type Showcase = components["schemas"]["ShowcaseOut"];

// The SSE frames of a run (contract.py RunEvent). OpenAPI can't describe a stream's frames,
// so step/done come from the generated types (the trace uses them) and the other three are
// written here, built only from generated pieces (PlanOut, ErrorBody).
export type RunEvent =
  | StepEvent
  | DoneEvent
  | { type: "plan"; plan: Plan }
  | { type: "answer"; text: string }
  | { type: "error"; error: ApiErrorBody };

// The API's starting skill for an unrated user (analytics, decision #22).
export const DEFAULT_START_RATING = 1400;

// Server components talk to FastAPI directly (server to server). The browser instead goes
// through the /api/* rewrite in next.config.ts, so it only ever sees one site.
export const API_URL = process.env.API_URL ?? "http://127.0.0.1:8000";

// A non-2xx reply, carrying the API's own { error: { code, message } } body.
export class ApiError extends Error {
  constructor(
    public status: number,
    public body: ApiErrorBody,
  ) {
    super(`${status} ${body.code}: ${body.message}`);
  }
}

// On the server: FastAPI's own address. In the browser: "" = this site's /api/..., which the
// rewrite forwards (and which carries the browser's cookies).
const BASE = typeof window === "undefined" ? API_URL : "";

async function request<T>(
  method: "GET" | "POST" | "PATCH",
  path: string,
  body?: unknown,
): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    method,
    headers: {
      accept: "application/json",
      ...(body === undefined ? {} : { "content-type": "application/json" }),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) {
    // Every API error is ErrorOut (decision #58). Anything else (a proxy's HTML page,
    // an empty body) still becomes an ApiError, with code "internal".
    const data = await res.json().catch(() => null);
    throw new ApiError(
      res.status,
      data?.error ?? { code: "internal", message: res.statusText || "no error body" },
    );
  }
  if (res.status === 204) return undefined as T; // no body (logout)
  return (await res.json()) as T;
}

const userPath = (handle: string) => `/api/users/${encodeURIComponent(handle)}`;

export function getProfile(handle: string): Promise<Profile> {
  return request<Profile>("GET", `${userPath(handle)}/profile`);
}

// since = "YYYY-MM-DD"; left out, the API uses the last 7 days.
export function getProgress(handle: string, since?: string): Promise<Progress> {
  const query = since ? `?since=${encodeURIComponent(since)}` : "";
  return request<Progress>("GET", `${userPath(handle)}/progress${query}`);
}

// The topics a "plan my week" run would pick, code only (0 tokens, #86). 404 = not enough
// problems to suggest a week: the page then shows only the plan button.
export function getSuggestion(handle: string): Promise<Suggestion> {
  return request<Suggestion>("GET", `${userPath(handle)}/suggestion`);
}

// 202: queued (or already running: one sync per handle at a time, #59).
export function startSync(handle: string): Promise<SyncStatus> {
  return request<SyncStatus>("POST", `${userPath(handle)}/sync`);
}

export function getSyncStatus(handle: string): Promise<SyncStatus> {
  return request<SyncStatus>("GET", `${userPath(handle)}/sync`);
}

// Browser only from here: these rely on the session or guest cookie, which the browser
// sends to /api/... on this site by itself.

// The account's active plan, or the guest cookie's plan. 404 = none yet.
export function getCurrentPlan(): Promise<Plan> {
  return request<Plan>("GET", "/api/plans/current");
}

// 202 + where to read the run's events. Guests: kind "plan" only, 1 per IP per day (#65).
export function startRun(body: RunIn): Promise<RunCreated> {
  return request<RunCreated>("POST", "/api/runs", body);
}

// ---------- auth (#60, #81) ----------

// Trade a fresh Firebase ID token for our session cookie (set by the reply). Also claims a
// guest plan made in this browser (#66). 403 email_not_verified for an unverified password
// account; 401 if the sign-in is older than 5 minutes.
export function createSession(idToken: string): Promise<Me> {
  return request<Me>("POST", "/api/auth/session", { id_token: idToken });
}

// Deletes the cookie and revokes the account's sessions everywhere. Never fails on 401.
export function logout(): Promise<void> {
  return request<void>("POST", "/api/auth/logout");
}

// 401 sign_in_required = not signed in.
export function getMe(): Promise<Me> {
  return request<Me>("GET", "/api/me");
}

export function setHandle(handle: string): Promise<Me> {
  return request<Me>("PATCH", "/api/me", { handle });
}

// ---------- the account-only parts of the plan page (#72, #73) ----------

// Saved plans, newest 20 (account only).
export function getPlans(): Promise<Plan[]> {
  return request<{ plans: Plan[] }>("GET", "/api/plans").then((r) => r.plans);
}

// Today's token budget; guest_plans_left is a number for guests, null for accounts.
export function getBudget(): Promise<Budget> {
  return request<Budget>("GET", "/api/budget");
}

// The one-tap question chips.
export function getQuestions(): Promise<string[]> {
  return request<{ questions: string[] }>("GET", "/api/questions").then((r) => r.questions);
}

// "How this plan was made": a finished run's steps + totals, from agent_runs (#71).
export function getRunTrace(runId: string): Promise<RunTrace> {
  return request<RunTrace>("GET", `/api/runs/${encodeURIComponent(runId)}`);
}

// swap / easier / harder: code only, 0 tokens (#67). Returns the whole updated plan.
export function applyItemAction(itemId: string, action: ItemAction): Promise<Plan> {
  return request<Plan>("POST", `/api/plans/current/items/${encodeURIComponent(itemId)}`, {
    action,
  });
}

// A plan made by code only, 0 tokens (#89): the fallback when the AI can't run (budget out,
// the guest's free plan used, the model failing). Saved like any plan: an account's active
// plan, or the guest's one slot. Does not use a guest's free AI plan.
export function makeCodePlan(body: CodePlanIn): Promise<Plan> {
  return request<Plan>("POST", "/api/plans/code", body);
}

// ---------- showcase plans (#90): real stored AI plans for a few public handles ----------

// The stored plan for one showcase handle. 404 = not a showcase handle (or none stored yet).
export function getShowcaseFor(handle: string): Promise<Showcase> {
  return request<Showcase>("GET", `/api/showcase/${encodeURIComponent(handle)}`);
}

// Copies the showcase plan into this guest's own slot (0 tokens), so swap / easier / harder
// change the copy and never the stored plan. Sets the guest cookie.
export function copyShowcase(handle: string): Promise<Plan> {
  return request<Plan>("POST", `/api/showcase/${encodeURIComponent(handle)}/copy`);
}

// Every showcase handle with a stored plan, in SHOWCASE_HANDLES order (the landing page).
export function getShowcases(): Promise<Showcase[]> {
  return request<{ showcases: Showcase[] }>("GET", "/api/showcase").then((r) => r.showcases);
}
