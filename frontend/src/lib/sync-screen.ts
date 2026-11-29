// What the first-sync waiting screen shows (spec §6, #95). Pure, no imports: Node runs the
// tests on it directly (sync-screen.test.ts).

const PAGE = 500; // CF submissions per page the sync reads (sync.py)

// The sync status as the page sees it: the API's states + two of the page's own
// ("starting" before the first answer, "unreachable" when the API didn't answer).
export type SyncShown = {
  state: "starting" | "unreachable" | "never" | "queued" | "running" | "done" | "error";
  submissions_read?: number | null;
  error_kind?: "no_user" | "cf_down" | "ours" | null;
};

export type SyncScreen =
  | { kind: "waiting"; line: string }
  | { kind: "no_user" } //                a handle box: "No Codeforces user called x"
  | { kind: "retry"; ours: boolean }; //  "Try again"; ours = our side, else Codeforces

export function syncScreen(s: SyncShown): SyncScreen {
  switch (s.state) {
    case "error":
      return s.error_kind === "no_user" ? { kind: "no_user" } : { kind: "retry", ours: s.error_kind !== "cf_down" };
    case "unreachable":
      return { kind: "retry", ours: true };
    case "never":
      // The page started a sync, yet the API knows of none: the worker died and the status
      // expired. Without this the screen said "Starting…" forever (#105 minor).
      return { kind: "retry", ours: true };
    case "done":
      return { kind: "waiting", line: "Done. Opening the profile…" };
    case "queued":
      // Usually a second; up to ~40 s when the daily problemset refresh is ahead in line.
      return { kind: "waiting", line: "In the queue. It starts as soon as the worker is free…" };
  }
  const read = s.submissions_read ?? 0;
  if (read === 0) return { kind: "waiting", line: "Starting…" };
  if (read % PAGE !== 0) {
    // A short page was the last one: everything is read, now it's saved and scored.
    return { kind: "waiting", line: `All ${read.toLocaleString("en-US")} submissions read. Saving and scoring them…` };
  }
  return { kind: "waiting", line: `${read.toLocaleString("en-US")} submissions so far · about 2 s per ${PAGE}` };
}
