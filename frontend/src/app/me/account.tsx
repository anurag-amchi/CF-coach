"use client";
// The signed-in account: who you are, your CF handle, sign out (decision #81).
// A client component: it reads /api/me with the browser's session cookie. (A server
// component would have to forward the cookie itself; that comes with the design pass.)
import { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ApiError, getMe, getPlans, logout, setHandle, type Me, type Plan } from "@/lib/api";

export function Account() {
  const router = useRouter();
  const [me, setMe] = useState<Me | null>(null);
  const [signedOut, setSignedOut] = useState(false);
  const [handle, setHandleText] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [plans, setPlans] = useState<Plan[]>([]);

  // An account with no handle yet has no plans: /api/plans answers 404, which is "none".
  function loadPlans() {
    getPlans()
      .then(setPlans)
      .catch((err) => {
        if (err instanceof ApiError && err.status === 404) setPlans([]);
        else setError(err instanceof ApiError ? err.body.message : "could not load plans");
      });
  }

  useEffect(() => {
    getMe()
      .then((m) => {
        setMe(m);
        setHandleText(m.handle ?? "");
        if (m.handle) loadPlans();
      })
      .catch((err) => {
        // 401 = no session (sign_in_required) or an ended one (unauthorized)
        if (err instanceof ApiError && err.status === 401) setSignedOut(true);
        else setError(err instanceof ApiError ? err.body.message : "could not reach the server");
      });
  }, []);

  async function onSaveHandle(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      setMe(await setHandle(handle.trim()));
      loadPlans(); // a new handle = that handle's plans
    } catch (err) {
      setError(err instanceof ApiError ? err.body.message : "could not save");
    }
    setBusy(false);
  }

  async function onSignOut() {
    setBusy(true);
    await logout().catch(() => undefined); // signing out never fails from the user's side
    router.push("/");
  }

  if (signedOut) {
    return (
      <p>
        Not signed in. <Link href="/signin" className="underline">Sign in</Link>
      </p>
    );
  }
  if (!me) return <p>{error ? `Error: ${error}` : "Loading…"}</p>;

  return (
    <div>
      <p>
        {me.email} · signed in with {me.sign_in_provider}
        {me.email_verified ? "" : " · email not verified"}
      </p>
      <form onSubmit={onSaveHandle}>
        <label htmlFor="handle">Codeforces handle </label>
        <input
          id="handle"
          value={handle}
          onChange={(e) => setHandleText(e.target.value)}
          required
          className="border"
        />{" "}
        <button type="submit" disabled={busy} className="border px-2">
          Save
        </button>
      </form>
      {me.handle && (
        <p>
          <Link href={`/u/${encodeURIComponent(me.handle)}`} className="underline">
            Profile
          </Link>{" "}
          ·{" "}
          <Link href={`/plan?handle=${encodeURIComponent(me.handle)}`} className="underline">
            Plan
          </Link>
        </p>
      )}
      {error && <p role="alert">Error: {error}</p>}
      <button type="button" onClick={onSignOut} disabled={busy} className="border px-2">
        Sign out
      </button>

      <h2>Saved plans</h2>
      {plans.length === 0 ? (
        <p>None yet.</p>
      ) : (
        <ol>
          {/* newest first; the first one is the active plan shown on /plan */}
          {plans.map((p) => (
            <li key={p.id}>
              Plan {p.id} · {p.created_at.slice(0, 16).replace("T", " ")} · {p.handle} ·{" "}
              {p.items.map((i) => i.id).join(", ")}
              <br />
              {p.summary}
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}
