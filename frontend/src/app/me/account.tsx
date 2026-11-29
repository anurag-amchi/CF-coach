"use client";
// The signed-in account (spec §7, #81): who you are, your Codeforces username, sign out,
// and your plan history grouped by week. A client component: it reads /api/me and
// /api/plans with the browser's session cookie. No new endpoint: weeks are worked out here.
import { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  ApiError,
  getCurrentPlan,
  getMe,
  getPlans,
  logout,
  setHandle,
  type Me,
  type Plan,
} from "@/lib/api";
import { ratingColor } from "@/lib/rating";

const PROVIDERS: Record<Me["sign_in_provider"], string> = {
  password: "email and password",
  "google.com": "Google",
};

export function Account() {
  const router = useRouter();
  const [me, setMe] = useState<Me | null>(null);
  const [signedOut, setSignedOut] = useState(false);
  const [handle, setHandleText] = useState("");
  const [editing, setEditing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [plans, setPlans] = useState<Plan[]>([]);
  // The active plan (the one /plan shows). Not simply the newest: an older plan can be the
  // active one again (put back by hand, as after a live check).
  const [currentId, setCurrentId] = useState<string | null>(null);

  // An account with no handle yet has no plans: /api/plans answers 404, which is "none".
  function loadPlans() {
    getPlans()
      .then(setPlans)
      .catch((err) => {
        if (err instanceof ApiError && err.status === 404) setPlans([]);
        else setError(err instanceof ApiError ? err.body.message : "could not load plans");
      });
    getCurrentPlan()
      .then((p) => setCurrentId(p.id))
      .catch(() => setCurrentId(null)); // 404 = no active plan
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
      setEditing(false);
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
      <p className="text-muted">
        You&apos;re not signed in.{" "}
        <Link href="/signin" className="text-accent hover:underline">
          Sign in
        </Link>
      </p>
    );
  }
  if (!me) return <p className="text-muted">{error ?? "Loading…"}</p>;

  return (
    <div className="space-y-10">
      <section className="space-y-4">
        <p className="text-sm text-muted">
          <span className="text-ink">{me.email}</span> · signed in with {PROVIDERS[me.sign_in_provider]}
          {!me.email_verified && " · email not verified"}
        </p>

        {me.handle && !editing ? (
          <p className="text-sm text-muted">
            Codeforces username:{" "}
            <Link href={`/u/${encodeURIComponent(me.handle)}`} className="font-mono text-ink hover:underline">
              {me.handle}
            </Link>{" "}
            ·{" "}
            <button type="button" onClick={() => setEditing(true)} className="text-accent hover:underline">
              Change
            </button>
          </p>
        ) : (
          <form onSubmit={onSaveHandle} className="flex flex-wrap items-center gap-2">
            <label htmlFor="handle" className="text-sm text-muted">
              Your Codeforces username
            </label>
            <input
              id="handle"
              value={handle}
              onChange={(e) => setHandleText(e.target.value)}
              required
              autoComplete="off"
              spellCheck={false}
              className="w-48 rounded-md border border-line bg-panel px-3 py-2 font-mono text-sm text-ink"
            />
            <button
              type="submit"
              disabled={busy}
              className="rounded-md bg-go px-4 py-2 text-sm font-semibold text-white hover:bg-go-hover disabled:opacity-60"
            >
              Save
            </button>
          </form>
        )}

        {error && (
          <p role="alert" className="text-sm text-fail">
            {error}
          </p>
        )}
        <button
          type="button"
          onClick={onSignOut}
          disabled={busy}
          className="rounded-md border border-line px-4 py-2 text-sm text-ink hover:bg-panel disabled:opacity-60"
        >
          Sign out
        </button>
      </section>

      {me.handle && (
        <section>
          <h2 className="mb-3 text-lg font-semibold">Your plans</h2>
          {plans.length === 0 ? (
            <p className="text-sm text-muted">
              No plans yet.{" "}
              <Link href={`/plan?handle=${encodeURIComponent(me.handle)}`} className="text-accent hover:underline">
                Make this week&apos;s plan
              </Link>
            </p>
          ) : (
            <Weeks plans={plans} currentId={currentId} />
          )}
        </section>
      )}
    </div>
  );
}

// ---------- plan history as weeks ----------

const IST = "Asia/Kolkata";
const DAY_MS = 86_400_000;

// The Monday (in India) of the week a plan was made, as "YYYY-MM-DD": the group key.
function weekKey(iso: string): string {
  // en-CA formats as YYYY-MM-DD; read in IST so a plan made at 01:00 IST Monday counts
  // for that Monday, not the Sunday it still is in UTC.
  const day = new Date(iso).toLocaleDateString("en-CA", { timeZone: IST });
  const d = new Date(`${day}T00:00:00Z`);
  const sinceMonday = (d.getUTCDay() + 6) % 7; // Monday 0 ... Sunday 6
  return new Date(d.getTime() - sinceMonday * DAY_MS).toISOString().slice(0, 10);
}

const solvedOf = (p: Plan) => p.items.filter((i) => i.solved).length;

function Weeks({ plans, currentId }: { plans: Plan[]; currentId: string | null }) {
  // plans come newest first, so weeks (and the plans in each) stay newest first.
  const weeks = new Map<string, Plan[]>();
  for (const p of plans) {
    const key = weekKey(p.created_at);
    weeks.set(key, [...(weeks.get(key) ?? []), p]);
  }
  return (
    <ol className="space-y-6">
      {[...weeks].map(([monday, list]) => {
        // the plan in use that week: the active one if it is here, else the newest
        const latest = list.find((p) => p.id === currentId) ?? list[0];
        return (
          <li key={monday}>
            <h3 className="text-sm font-semibold text-ink">
              Week of{" "}
              {new Date(`${monday}T00:00:00Z`).toLocaleDateString("en-GB", {
                day: "numeric",
                month: "short",
                timeZone: "UTC",
              })}{" "}
              <span className="font-normal text-muted">
                · {solvedOf(latest)} of {latest.items.length} solved
              </span>
            </h3>
            <ul className="mt-2 space-y-2">
              {list.map((p) => (
                <PlanRow key={p.id} plan={p} current={p.id === currentId} />
              ))}
            </ul>
          </li>
        );
      })}
    </ol>
  );
}

function PlanRow({ plan, current }: { plan: Plan; current: boolean }) {
  const [open, setOpen] = useState(false);
  const made = new Date(plan.created_at).toLocaleString("en-GB", {
    weekday: "short",
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
    timeZone: IST,
  });
  return (
    <li className="rounded-lg border border-line bg-panel">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        className="flex w-full flex-wrap items-center gap-x-3 gap-y-1 px-4 py-3 text-left text-sm"
      >
        <span aria-hidden className="text-dim">
          {open ? "▾" : "▸"}
        </span>
        <span className="text-ink">{made}</span>
        <span className="text-muted">
          {solvedOf(plan)} of {plan.items.length} solved · {plan.difficulty}
        </span>
        {plan.made_by === "code" && (
          <span className="rounded border border-line px-1.5 font-mono text-xs text-muted">no AI</span>
        )}
        {current && <span className="text-xs text-accent">current</span>}
      </button>
      {open && (
        <ul className="space-y-1 border-t border-line px-4 py-3 text-sm">
          {plan.items.map((i) => (
            <li key={i.id} className="flex flex-wrap gap-x-3">
              <a href={i.url} target="_blank" rel="noreferrer" className="hover:underline">
                <span className="font-mono font-semibold" style={{ color: ratingColor(i.rating) }}>
                  {i.id}
                </span>{" "}
                <span className="text-ink">{i.name}</span>
              </a>
              <span className="text-muted">{i.tag}</span>
              {i.solved && <span className="text-accent">✓ solved</span>}
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}
