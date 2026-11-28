"use client";
// Start screen form (slice 3d, decision #79): handle -> start a sync -> poll its status ->
// open /u/<handle> when it's done. Bare skeleton: no styling on purpose (design comes later).
// A client component because it reacts to typing, clicks and a timer.
import { useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { ApiError, getSyncStatus, startSync, type SyncStatus } from "@/lib/api";

const POLL_MS = 1500;

export function HandleForm() {
  const router = useRouter();
  const [handle, setHandle] = useState("");
  const [status, setStatus] = useState<SyncStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // Set when the page unmounts, so a running poll loop stops instead of updating a dead page.
  const stopped = useRef(false);
  useEffect(() => {
    stopped.current = false;
    return () => {
      stopped.current = true;
    };
  }, []);

  async function onSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault(); // stay on the page; we drive the requests ourselves
    const h = handle.trim();
    if (!h) return;
    setBusy(true);
    setError(null);
    try {
      let s = await startSync(h);
      setStatus(s);
      // "queued" -> "running" -> "done" | "error". The worker does the work; we only ask.
      while ((s.state === "queued" || s.state === "running") && !stopped.current) {
        await new Promise((resolve) => setTimeout(resolve, POLL_MS));
        s = await getSyncStatus(h);
        setStatus(s);
      }
      if (s.state === "done") {
        router.push(`/u/${encodeURIComponent(s.handle)}`); // CF's own spelling of the handle
        return; // keep "busy" until the next page replaces this one
      }
      if (s.state === "error") setError(s.error ?? "the sync failed");
    } catch (err) {
      // 422 = not a valid handle; anything else = the API itself failed.
      setError(err instanceof ApiError ? err.body.message : "could not reach the server");
    }
    setBusy(false);
  }

  return (
    <form onSubmit={onSubmit}>
      <label htmlFor="handle">Codeforces handle </label>
      <input
        id="handle"
        name="handle"
        value={handle}
        onChange={(e) => setHandle(e.target.value)}
        required
        autoComplete="off"
        disabled={busy}
        className="border"
      />{" "}
      <button type="submit" disabled={busy} className="border px-2">
        Sync
      </button>
      {status && busy && (
        <p>
          Sync: {status.state}
          {status.state === "running" && " (about 2 s per page of 500 submissions)"}
        </p>
      )}
      {error && <p role="alert">Error: {error}</p>}
    </form>
  );
}
