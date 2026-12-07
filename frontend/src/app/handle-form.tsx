"use client";
// The handle box (spec §6): it only opens /u/<handle>. The profile page does the waiting:
// it shows the stored profile at once, or a waiting screen the first time (SyncGate).
// Used on the start page and under "No Codeforces user called x" on the profile page.
import { useState } from "react";
import { useRouter } from "next/navigation";

export function HandleForm({ button = "Show my profile" }: { button?: string }) {
  const router = useRouter();
  const [handle, setHandle] = useState("");

  function onSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault(); // stay in the app: a client-side navigation, not a form post
    const h = handle.trim();
    if (h) router.push(`/u/${encodeURIComponent(h)}`);
  }

  return (
    <form onSubmit={onSubmit} className="flex flex-wrap items-center gap-2">
      <label htmlFor="handle" className="sr-only">
        Codeforces username
      </label>
      <input
        id="handle"
        name="handle"
        value={handle}
        onChange={(e) => setHandle(e.target.value)}
        required
        autoComplete="off"
        spellCheck={false}
        placeholder="Codeforces username"
        className="w-56 rounded-md border border-line bg-panel px-3 py-2 font-mono text-sm text-ink placeholder:font-sans placeholder:text-dim"
      />
      <button
        type="submit"
        className="rounded-md bg-go px-4 py-2 text-sm font-semibold text-white hover:bg-go-hover"
      >
        {button}
      </button>
    </form>
  );
}
