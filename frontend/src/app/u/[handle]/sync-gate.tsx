"use client";
// Keeps the profile up to date (spec §6). Every profile view POSTs a sync once; the server
// decides what that means (#84, 10-minute skip):
//   synced < 10 min ago -> "done" at once: nothing to show.
//   synced earlier      -> the stored profile is already on the page; this adds
//                          "· updating…" next to "synced 3 days ago", polls, and refreshes
//                          the page (router.refresh: the server renders it again) when done.
//   never synced        -> `first`: the whole page is the waiting screen until it's done.
// A failed sync saves nothing (#17), so on an error the stored profile stays as it was.
import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { HandleForm } from "@/app/handle-form";
import { getSyncStatus, startSync, type SyncStatus } from "@/lib/api";

const POLL_MS = 1500;
const PAGE = 500; // CF submissions per page the sync reads (sync.py)

type Shown = SyncStatus | { state: "starting" } | { state: "unreachable" };

export function SyncGate({ handle, first = false }: { handle: string; first?: boolean }) {
  const router = useRouter();
  const [status, setStatus] = useState<Shown>({ state: "starting" });
  const [attempt, setAttempt] = useState(0); // "Try again" bumps it, which re-runs the effect

  useEffect(() => {
    let stopped = false; // the page went away (or React re-ran the effect): stop polling
    (async () => {
      try {
        let s = await startSync(handle);
        if (!stopped && s.state === "done" && !first) return setStatus(s); // fresh: nothing to do
        while (!stopped && (s.state === "queued" || s.state === "running")) {
          setStatus(s);
          await new Promise((resolve) => setTimeout(resolve, POLL_MS));
          s = await getSyncStatus(handle);
        }
        if (stopped) return;
        setStatus(s);
        if (s.state === "done") router.refresh();
      } catch {
        if (!stopped) setStatus({ state: "unreachable" });
      }
    })();
    return () => {
      stopped = true;
    };
  }, [handle, first, attempt, router]);

  const retry = () => {
    setStatus({ state: "starting" });
    setAttempt((n) => n + 1);
  };
  return first ? (
    <Waiting handle={handle} status={status} onRetry={retry} />
  ) : (
    <Updating status={status} onRetry={retry} />
  );
}

// Inline, after "synced 3 days ago" in the header.
function Updating({ status, onRetry }: { status: Shown; onRetry: () => void }) {
  if (status.state === "queued" || status.state === "running") {
    return <span className="text-run"> · updating…</span>;
  }
  if (status.state === "error" || status.state === "unreachable") {
    const why = status.state === "error" ? status.error : "the server didn't answer";
    return (
      <span>
        {" "}
        · couldn&apos;t update ({why}) ·{" "}
        <button type="button" onClick={onRetry} className="text-accent hover:underline">
          Try again
        </button>
      </span>
    );
  }
  return null; // starting, done, never
}

// The whole page, the first time a handle is opened.
function Waiting({
  handle,
  status,
  onRetry,
}: {
  handle: string;
  status: Shown;
  onRetry: () => void;
}) {
  if (status.state === "error" && status.error_kind === "no_user") {
    return (
      <div>
        {/* The browser learns this only after the sync, so the HTTP status was long since
            200 (#103). React puts this tag in <head>: search engines skip the page. */}
        <meta name="robots" content="noindex" />
        <h1 className="text-2xl font-semibold">
          No Codeforces user called <span className="font-mono">{handle}</span>
        </h1>
        <p className="mt-2 mb-4 text-muted">Check the spelling, or try another handle.</p>
        <HandleForm button="Show profile" />
      </div>
    );
  }
  if (status.state === "error" || status.state === "unreachable") {
    const ours = status.state === "unreachable" || status.error_kind === "ours";
    return (
      <div>
        <h1 className="font-mono text-2xl font-semibold">{handle}</h1>
        <p className="mt-2 mb-4 text-muted">
          {ours
            ? "Something went wrong on our side. Try again in a minute."
            : "Codeforces isn't answering right now. Try again in a minute."}
        </p>
        <button
          type="button"
          onClick={onRetry}
          className="rounded-md border border-line px-4 py-2 text-sm text-ink hover:bg-panel"
        >
          Try again
        </button>
      </div>
    );
  }

  const read = "submissions_read" in status ? status.submissions_read : null;
  let line: string;
  if (status.state === "done") {
    line = "Done. Opening the profile…"; // while router.refresh() renders it on the server
  } else if (status.state === "queued") {
    // Usually a second; up to ~40 s when the daily problemset refresh is ahead in line.
    line = "In the queue. It starts as soon as the worker is free…";
  } else if (read == null || read === 0) {
    line = "Starting…";
  } else if (read % PAGE !== 0) {
    // A short page was the last one: everything is read, now it's saved and scored.
    line = `All ${read.toLocaleString("en-US")} submissions read. Saving and scoring them…`;
  } else {
    line = `${read.toLocaleString("en-US")} submissions so far · about 2 s per ${PAGE}`;
  }
  return (
    <div role="status" aria-live="polite">
      <h1 className="text-2xl font-semibold">
        Reading <span className="font-mono">{handle}</span>&apos;s submissions from Codeforces…
      </h1>
      <p className="mt-3 font-mono text-sm text-ink">
        <span className="text-run" aria-hidden>
          ●{" "}
        </span>
        {line}
      </p>
      <p className="mt-2 text-sm text-dim">First time only. Next visits take a few seconds.</p>
    </div>
  );
}
