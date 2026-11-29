"use client";
// The one step after a first sign-in with no Codeforces username linked (spec §7): ask
// which one is yours, save it (PATCH /api/me), and open its profile, which then shows the
// "This is you" line. Skippable: the account page can link it later.
import { useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ApiError, setHandle } from "@/lib/api";

export function LinkHandle() {
  const router = useRouter();
  const [handle, setHandleText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function onSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const me = await setHandle(handle.trim());
      router.push(`/u/${encodeURIComponent(me.handle ?? handle.trim())}`);
      return; // stay "busy" until the profile replaces this page
    } catch (err) {
      setError(err instanceof ApiError ? err.body.message : "could not save; try again");
    }
    setBusy(false);
  }

  return (
    <div className="space-y-4">
      <h1 className="text-2xl font-semibold">Which Codeforces username is yours?</h1>
      <p className="text-sm text-muted">
        Your plans are made for it, and its profile will say &ldquo;This is you&rdquo;.
      </p>
      <form onSubmit={onSubmit} className="flex flex-wrap items-center gap-2">
        <label htmlFor="cf-handle" className="sr-only">
          Codeforces username
        </label>
        <input
          id="cf-handle"
          value={handle}
          onChange={(e) => setHandleText(e.target.value)}
          required
          autoFocus
          autoComplete="off"
          spellCheck={false}
          placeholder="Codeforces username"
          className="w-56 rounded-md border border-line bg-panel px-3 py-2 font-mono text-sm text-ink placeholder:font-sans placeholder:text-dim"
        />
        <button
          type="submit"
          disabled={busy}
          className="rounded-md bg-go px-4 py-2 text-sm font-semibold text-white hover:bg-go-hover disabled:opacity-60"
        >
          Save
        </button>
      </form>
      {error && (
        <p role="alert" className="text-sm text-fail">
          {error}
        </p>
      )}
      <p className="text-sm">
        <Link href="/me" className="text-muted hover:text-ink">
          Skip for now
        </Link>
      </p>
    </div>
  );
}
