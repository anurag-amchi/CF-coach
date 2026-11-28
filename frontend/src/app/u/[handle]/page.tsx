// Public profile page, /u/<handle> (slice 3c, decisions #51 + #76).
// A server component: it fetches the profile on the server and sends finished HTML, so the
// link is shareable and works with JavaScript off. No "use cache": the profile is computed
// live from submissions and changes after every sync.
import Link from "next/link";
import { Suspense } from "react";
import {
  ApiError,
  DEFAULT_START_RATING,
  getProfile,
  getProgress,
  type Profile,
  type Progress,
  type Tag,
} from "@/lib/api";
import { TagSkillChart } from "./tag-skill-chart";

// Not async. With cacheComponents on, reading params or fetching uncached data must happen
// inside <Suspense>, so Next can send the page shell first and stream the profile in.
export default function ProfilePage({ params, searchParams }: PageProps<"/u/[handle]">) {
  // ?since=YYYY-MM-DD picks the progress window; anything else (missing, repeated) = default.
  const since = searchParams.then(({ since }) => (typeof since === "string" ? since : undefined));
  return (
    <main className="mx-auto w-full max-w-4xl px-4 py-10">
      <Suspense fallback={<p className="text-zinc-500">Loading profile…</p>}>
        {params.then(({ handle }) => (
          <ProfileContent handle={handle} since={since} />
        ))}
      </Suspense>
    </main>
  );
}

async function ProfileContent({ handle, since }: { handle: string; since: Promise<string | undefined> }) {
  let profile: Profile;
  try {
    profile = await getProfile(handle);
  } catch (err) {
    // 404 = never synced, 422 = not a valid handle: say so on the page.
    // Anything else (API down, 500) is a real failure: let Next's error page show it.
    if (err instanceof ApiError && (err.status === 404 || err.status === 422)) {
      return <Notice title={handle} message={err.body.message} />;
    }
    throw err;
  }
  return (
    <>
      <Header profile={profile} />
      {profile.tags.length > 0 && (
        <section className="mb-10">
          <h2 className="mb-3 text-lg font-semibold">Skill per tag vs your rating</h2>
          <TagSkillChart tags={profile.tags} base={profile.rating ?? DEFAULT_START_RATING} />
        </section>
      )}
      {/* Its own boundary: the profile shows while progress is still loading. */}
      <Suspense fallback={<p className="mb-10 text-zinc-500">Loading progress…</p>}>
        {since.then((s) => (
          <ProgressSection handle={profile.handle} since={s} />
        ))}
      </Suspense>
      <TagTable tags={profile.tags} />
    </>
  );
}

const MAX_SOLVED_ROWS = 20;

async function ProgressSection({ handle, since }: { handle: string; since?: string }) {
  let progress: Progress;
  try {
    progress = await getProgress(handle, since);
  } catch (err) {
    // 422 = a bad or future ?since=: show the API's message next to the date picker.
    if (err instanceof ApiError && err.status === 422) {
      return (
        <section className="mb-10">
          <ProgressHeader handle={handle} since={since} />
          <p className="text-sm text-red-600 dark:text-red-400">{err.body.message}</p>
        </section>
      );
    }
    throw err;
  }
  const shown = progress.solved.slice(0, MAX_SOLVED_ROWS);
  return (
    <section className="mb-10">
      <ProgressHeader handle={handle} since={progress.since} />
      <p className="mb-4 text-sm">
        <span className="text-2xl font-semibold tabular-nums">{progress.solved_total}</span>{" "}
        <span className="text-zinc-500">
          problems solved since {progress.since}
          {progress.skill_changes.length > 0 &&
            `, ${progress.skill_changes.length} tags changed`}
        </span>
      </p>
      {progress.solved_total === 0 ? (
        <p className="text-sm text-zinc-500">
          Nothing solved in this window. Pick an earlier date to see older progress.
        </p>
      ) : (
        <div className="grid gap-8 sm:grid-cols-2">
          <SkillChanges changes={progress.skill_changes} />
          {/* min-w-0: a grid/flex child is otherwise as wide as its longest line, so
              `truncate` never kicks in and the page scrolls sideways on a phone. */}
          <div className="min-w-0">
            <h3 className="mb-2 text-sm font-medium text-zinc-500">Solved</h3>
            <ul className="space-y-1 text-sm">
              {shown.map((p) => (
                <li key={p.id} className="flex gap-3 tabular-nums">
                  <span className="w-12 shrink-0 text-zinc-500">{p.solved_on.slice(5)}</span>
                  <span className="w-14 shrink-0 font-medium">{p.id}</span>
                  <span className="w-10 shrink-0 text-right">{p.rating ?? "—"}</span>
                  <span className="min-w-0 truncate text-zinc-500" title={p.tags.join(", ")}>
                    {p.tags.join(", ")}
                  </span>
                </li>
              ))}
            </ul>
            {progress.solved.length > shown.length && (
              <p className="mt-2 text-xs text-zinc-500">
                and {progress.solved.length - shown.length} more
              </p>
            )}
          </div>
        </div>
      )}
    </section>
  );
}

// A plain HTML form: submitting reloads /u/<handle>?since=..., which the server renders.
// No client JavaScript is needed to change the window.
function ProgressHeader({ handle, since }: { handle: string; since?: string }) {
  return (
    <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
      <h2 className="text-lg font-semibold">Progress</h2>
      <form action={`/u/${encodeURIComponent(handle)}`} className="flex items-center gap-2 text-sm">
        <label htmlFor="since" className="text-zinc-500">
          Since
        </label>
        <input
          id="since"
          name="since"
          type="date"
          defaultValue={since}
          className="rounded-md border border-zinc-300 bg-transparent px-2 py-1 dark:border-zinc-700"
        />
        <button
          type="submit"
          className="rounded-md border border-zinc-300 px-3 py-1 hover:bg-zinc-100 dark:border-zinc-700 dark:hover:bg-zinc-900"
        >
          Show
        </button>
      </form>
    </div>
  );
}

function SkillChanges({ changes }: { changes: Progress["skill_changes"] }) {
  if (changes.length === 0) {
    return <p className="text-sm text-zinc-500">No tag skill changed.</p>;
  }
  return (
    <div className="min-w-0">
      <h3 className="mb-2 text-sm font-medium text-zinc-500">Skill changes</h3>
      <ul className="space-y-1 text-sm tabular-nums">
        {changes.map((c) => {
          const delta = c.after - c.before;
          return (
            <li key={c.tag} className="flex gap-3">
              <span className="min-w-0 flex-1 truncate">{c.tag}</span>
              <span className="text-zinc-500">
                {c.before} → {c.after}
              </span>
              {/* The arrow carries the direction, so it never relies on color alone. */}
              <span
                className={`w-14 text-right ${delta >= 0 ? "text-blue-600 dark:text-blue-400" : "text-red-600 dark:text-red-400"}`}
              >
                {delta >= 0 ? "▲" : "▼"} {Math.abs(delta)}
              </span>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

function Header({ profile }: { profile: Profile }) {
  const stats = [
    { label: "Rating", value: profile.rating ?? "unrated" },
    { label: "Solved", value: profile.solved_total },
    { label: "Upsolve backlog", value: profile.backlog_total },
    {
      label: "Median contest solve",
      value:
        profile.median_solve_minutes === null
          ? "—"
          : `${Math.round(profile.median_solve_minutes)} min`,
    },
  ];
  return (
    <header className="mb-8">
      <h1 className="text-3xl font-semibold tracking-tight">{profile.handle}</h1>
      <Link href={`/plan?handle=${encodeURIComponent(profile.handle)}`} className="underline">
        Make a weekly plan
      </Link>
      <p className="mt-1 text-sm text-zinc-500">
        Synced {new Date(profile.synced_at).toLocaleString("en-IN", { timeZone: "Asia/Kolkata" })}
      </p>
      <dl className="mt-6 grid grid-cols-2 gap-4 sm:grid-cols-4">
        {stats.map((s) => (
          <div key={s.label} className="rounded-lg border border-zinc-200 p-4 dark:border-zinc-800">
            <dt className="text-xs text-zinc-500">{s.label}</dt>
            <dd className="mt-1 text-2xl font-semibold tabular-nums">{s.value}</dd>
          </div>
        ))}
      </dl>
    </header>
  );
}

function TagTable({ tags }: { tags: Tag[] }) {
  if (tags.length === 0) {
    return <p className="text-zinc-500">No rated attempts yet, so there is no per-tag skill.</p>;
  }
  const pct = (x: number) => `${Math.round(x * 100)}%`;
  return (
    <section>
      <h2 className="mb-3 text-lg font-semibold">All tags</h2>
      <div className="overflow-x-auto">
        <table className="w-full text-sm tabular-nums">
          <thead className="text-left text-xs text-zinc-500">
            <tr className="border-b border-zinc-200 dark:border-zinc-800">
              <th className="py-2 pr-4 font-medium">Tag</th>
              <th className="py-2 pr-4 text-right font-medium">Skill</th>
              <th className="py-2 pr-4 text-right font-medium">Level</th>
              <th className="py-2 pr-4 text-right font-medium">Tries</th>
              <th className="py-2 pr-4 text-right font-medium">Solved</th>
              <th className="py-2 pr-4 text-right font-medium">Abandoned</th>
              <th className="py-2 pr-4 text-right font-medium">WA before AC</th>
              <th className="py-2 text-right font-medium">Backlog</th>
            </tr>
          </thead>
          <tbody>
            {tags.map((t) => (
              <tr key={t.tag} className="border-b border-zinc-100 dark:border-zinc-900">
                <td className="py-2 pr-4">{t.tag}</td>
                <td className="py-2 pr-4 text-right">{t.skill}</td>
                <td className="py-2 pr-4 text-right">{t.level}</td>
                <td className="py-2 pr-4 text-right">{t.attempts}</td>
                <td className="py-2 pr-4 text-right">{t.solved}</td>
                <td className="py-2 pr-4 text-right">{pct(t.abandon_rate)}</td>
                <td className="py-2 pr-4 text-right">
                  {t.avg_wrong_before_ac === null ? "—" : t.avg_wrong_before_ac.toFixed(1)}
                </td>
                <td className="py-2 text-right">{t.backlog}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function Notice({ title, message }: { title: string; message: string }) {
  return (
    <div>
      <h1 className="text-3xl font-semibold tracking-tight">{title}</h1>
      <p className="mt-3 text-zinc-600 dark:text-zinc-400">{message}</p>
    </div>
  );
}
