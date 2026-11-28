// Server-side calls to FastAPI (slice 3c, decision #76).
// Types come from api-types.ts, which is generated from openapi.json (npm run gen:api),
// so a renamed field in contract.py becomes a TypeScript error here, not a blank page.
import type { components } from "./api-types";

export type Profile = components["schemas"]["ProfileOut"];
export type Tag = components["schemas"]["TagOut"];
export type ApiErrorBody = components["schemas"]["ErrorBody"];
export type Progress = components["schemas"]["ProgressOut"];
export type SyncStatus = components["schemas"]["SyncStatusOut"];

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

async function request<T>(method: "GET" | "POST", path: string): Promise<T> {
  const res = await fetch(`${BASE}${path}`, { method, headers: { accept: "application/json" } });
  if (!res.ok) {
    // Every API error is ErrorOut (decision #58). Anything else (a proxy's HTML page,
    // an empty body) still becomes an ApiError, with code "internal".
    const data = await res.json().catch(() => null);
    throw new ApiError(
      res.status,
      data?.error ?? { code: "internal", message: res.statusText || "no error body" },
    );
  }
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

// 202: queued (or already running: one sync per handle at a time, #59).
export function startSync(handle: string): Promise<SyncStatus> {
  return request<SyncStatus>("POST", `${userPath(handle)}/sync`);
}

export function getSyncStatus(handle: string): Promise<SyncStatus> {
  return request<SyncStatus>("GET", `${userPath(handle)}/sync`);
}
