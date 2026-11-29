// Public profile page, /u/<handle> (slice 3c, decisions #51 + #76; layout: spec §5, #84).
// Top to bottom: who it is → what the submissions say (insight cards, code-written) → the
// suggested week + plan button → the chart → progress → every topic. Jobs: tell the
// visitor a few things, suggest what to work on (no LLM), push them to make a plan.
//
// A server component: it fetches the profile on the server and sends finished HTML, so the
// link is shareable and works with JavaScript off. No "use cache": the profile is computed
// live from submissions and changes after every sync.
import Link from "next/link";
import { Suspense } from "react";
import { Handle } from "@/components/handle";
import {
  ApiError,
  DEFAULT_START_RATING,
  getProfile,
  getProgress,
  type Profile,
  type Progress,
  type Tag,
} from "@/lib/api";
import { ratingColor, ratingTitle } from "@/lib/rating";
import { InsightCards } from "./insight-cards";
import { PlanBox, SuggestedWeek } from "./plan-box";
import { SyncGate } from "./sync-gate";
import { TagSkillChart } from "./tag-skill-chart";
import { ViewerProvider } from "./viewer";
import { YouLine } from "./you-line";

// Not async. With cacheComponents on, reading params or fetching uncached data must happen
// inside <Suspense>, so Next can send the page shell first and stream the profile in.
export default function ProfilePage({ params, searchParams }: PageProps<"/u/[handle]">) {
  // ?since=YYYY-MM-DD picks the progress window; anything else (missing, repeated) = default.
  const since = searchParams.then(({ since }) => (typeof since === "string" ? since : undefined));
  return (
    <main className="mx-auto w-full max-w-5xl px-4 py-10">
      <Suspense fallback={<p className="text-muted">Loading profile…</p>}>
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
    // 404 = never synced: the waiting screen syncs it, then the page renders again (§6).
    // 422 = not a valid handle: say so. Anything else (API down, 500) is a real failure:
    // let Next's error page show it.
    if (err instanceof ApiError && err.status === 404) {
      return <SyncGate handle={handle} first />;
    }
    if (err instanceof ApiError && err.status === 422) {
      return <Notice title={handle} message={err.body.message} />;
    }
    throw err;
  }
  // ViewerProvider: one /api/me call in the browser, for the "This is you" line and the
  // plan box button. Everything inside still renders on the server.
  return (
    <ViewerProvider>
      <div className="space-y-12">
        <Header profile={profile} />

        <section>
          <h2 className="text-lg font-semibold">What your submissions say</h2>
          <p className="mb-4 text-sm text-dim">worked out from your submissions · 0 AI tokens</p>
          <InsightCards insights={profile.insights} />
        </section>

        {/* Its own boundary: the week pick reads the problemset (~0.5 s), the cards don't wait.
            While it loads, the button already works. */}
        <Suspense
          fallback={
            <PlanBox handle={profile.handle}>
              <p className="mb-4 text-sm text-muted">Working out this week&apos;s topics…</p>
            </PlanBox>
          }
        >
          <SuggestedWeek handle={profile.handle} />
        </Suspense>

        {profile.tags.length > 0 && (
          <section>
            <h2 className="mb-3 text-lg font-semibold">Every topic vs your rating</h2>
            <TagSkillChart
              tags={profile.tags}
              base={profile.rating ?? DEFAULT_START_RATING}
              floor={profile.measured_floor}
            />
          </section>
        )}

        <Suspense fallback={<p className="text-muted">Loading progress…</p>}>
          {since.then((s) => (
            <ProgressSection handle={profile.handle} since={s} lastSolved={profile.last_solved_on} />
          ))}
        </Suspense>

        <TagTable tags={profile.tags} />
      </div>
    </ViewerProvider>
  );
}

function Header({ profile }: { profile: Profile }) {
  const measured = profile.tags.filter((t) => t.attempts >= profile.measured_floor).length;
  const stats = [
    { label: "problems solved", value: profile.solved_total },
    { label: "topics measured", value: measured },
    { label: "to upsolve", value: profile.backlog_total },
    {
      label: "median contest solve",
      value:
        profile.median_solve_minutes === null ? "—" : `${Math.round(profile.median_solve_minutes)} min`,
    },
  ];
  const synced = new Date(profile.synced_at);
  return (
    <header>
      <h1 className="text-3xl">
        <Handle name={profile.handle} rating={profile.rating} />
      </h1>
      <p className="mt-1 text-sm text-muted">
        {ratingTitle(profile.rating)}
        {profile.rating !== null && <> · rating {profile.rating}</>} ·{" "}
        <time
          dateTime={profile.synced_at}
          title={synced.toLocaleString("en-IN", { timeZone: "Asia/Kolkata" })}
        >
          synced {timeAgo(synced)}
        </time>
        {/* Syncs again in the background if the last one is 10+ min old (§6). */}
        <SyncGate handle={profile.handle} />
      </p>
      <YouLine handle={profile.handle} />
      <dl className="mt-6 grid grid-cols-2 gap-x-6 gap-y-4 sm:grid-cols-4">
        {stats.map((s) => (
          <div key={s.label}>
            <dd className="font-mono text-2xl font-semibold tabular-nums text-ink">{s.value}</dd>
            <dt className="text-sm text-muted">{s.label}</dt>
          </div>
        ))}
      </dl>
    </header>
  );
}

// "5 min ago", "3 h ago", "2 days ago". Worked out on the server when the page is made,
// which is when the numbers on it were computed.
function timeAgo(then: Date): string {
  const minutes = Math.round((Date.now() - then.getTime()) / 60_000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  const days = Math.round(hours / 24);
  return `${days} day${days === 1 ? "" : "s"} ago`;
}

// "2025-01-21" -> "21 Jan 2025". Read as UTC: the API's dates are UTC days.
function longDate(day: string): string {
  return new Date(`${day}T00:00:00Z`).toLocaleDateString("en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  });
}

const MAX_SOLVED_ROWS = 20;

async function ProgressSection({
  handle,
  since,
  lastSolved,
}: {
  handle: string;
  since?: string;
  lastSolved: string | null;
}) {
  let progress: Progress;
  try {
    progress = await getProgress(handle, since);
  } catch (err) {
    // 422 = a bad or future ?since=: show the API's message next to the date picker.
    if (err instanceof ApiError && err.status === 422) {
      return (
        <section>
          <ProgressHeader handle={handle} since={since} />
          <p className="text-sm text-fail">{err.body.message}</p>
        </section>
      );
    }
    throw err;
  }

  if (progress.solved_total === 0) {
    const when = since === undefined ? "in the last 7 days" : `since ${longDate(progress.since)}`;
    return (
      <section>
        <ProgressHeader handle={handle} since={progress.since} />
        <p className="text-sm text-muted">
          {lastSolved === null ? (
            "Nothing solved yet."
          ) : lastSolved < progress.since ? (
            <>
              Nothing solved {when}. Your last solve was {longDate(lastSolved)}.{" "}
              <Link
                href={`/u/${encodeURIComponent(handle)}?since=${lastSolved}`}
                className="text-accent hover:underline"
              >
                Show progress since then →
              </Link>
            </>
          ) : (
            // Progress counts first solves only: re-solving an old problem isn't new.
            `No new problems solved ${when}.`
          )}
        </p>
      </section>
    );
  }

  const shown = progress.solved.slice(0, MAX_SOLVED_ROWS);
  return (
    <section>
      <ProgressHeader handle={handle} since={progress.since} />
      <p className="mb-4 text-sm">
        <span className="font-mono text-2xl font-semibold tabular-nums">{progress.solved_total}</span>{" "}
        <span className="text-muted">
          problems solved
          {progress.skill_changes.length > 0 && `, ${progress.skill_changes.length} topics changed`}
        </span>
      </p>
      <div className="grid gap-8 sm:grid-cols-2">
        <SkillChanges changes={progress.skill_changes} />
        {/* min-w-0: a grid/flex child is otherwise as wide as its longest line, so
            `truncate` never kicks in and the page scrolls sideways on a phone. */}
        <div className="min-w-0">
          <h3 className="mb-2 text-sm font-medium text-muted">Solved</h3>
          <ul className="space-y-1 text-sm tabular-nums">
            {shown.map((p) => (
              <li key={p.id} className="flex gap-3">
                <span className="w-12 shrink-0 font-mono text-dim">{p.solved_on.slice(5)}</span>
                <span
                  className="w-14 shrink-0 font-mono font-semibold"
                  style={{ color: ratingColor(p.rating) }}
                >
                  {p.id}
                </span>
                <span className="w-10 shrink-0 text-right font-mono">{p.rating ?? "—"}</span>
                <span className="min-w-0 truncate text-muted" title={p.tags.join(", ")}>
                  {p.tags.join(", ")}
                </span>
              </li>
            ))}
          </ul>
          {progress.solved.length > shown.length && (
            <p className="mt-2 text-xs text-dim">and {progress.solved.length - shown.length} more</p>
          )}
        </div>
      </div>
    </section>
  );
}

// A plain HTML form: submitting reloads /u/<handle>?since=..., which the server renders.
// No client JavaScript is needed to change the window.
function ProgressHeader({ handle, since }: { handle: string; since?: string }) {
  return (
    <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
      <h2 className="text-lg font-semibold">
        Progress{since && ` since ${longDate(since)}`}
      </h2>
      <form action={`/u/${encodeURIComponent(handle)}`} className="flex items-center gap-2 text-sm">
        <label htmlFor="since" className="text-muted">
          Since
        </label>
        <input
          id="since"
          name="since"
          type="date"
          defaultValue={since}
          className="rounded-md border border-line bg-panel px-2 py-1 text-ink [color-scheme:dark]"
        />
        <button
          type="submit"
          className="rounded-md border border-line px-3 py-1 text-ink hover:bg-panel"
        >
          Show
        </button>
      </form>
    </div>
  );
}

function SkillChanges({ changes }: { changes: Progress["skill_changes"] }) {
  if (changes.length === 0) {
    return <p className="text-sm text-muted">No topic&apos;s skill changed.</p>;
  }
  return (
    <div className="min-w-0">
      <h3 className="mb-2 text-sm font-medium text-muted">Skill changes</h3>
      <ul className="space-y-1 text-sm tabular-nums">
        {changes.map((c) => {
          const delta = c.after - c.before;
          return (
            <li key={c.tag} className="flex gap-3">
              <span className="min-w-0 flex-1 truncate">{c.tag}</span>
              <span className="font-mono text-muted">
                {c.before} → {c.after}
              </span>
              {/* The arrow carries the direction, so it never relies on colour alone. */}
              <span className={`w-14 text-right font-mono ${delta >= 0 ? "text-accent" : "text-fail"}`}>
                {delta >= 0 ? "▲" : "▼"} {Math.abs(delta)}
              </span>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

// Every topic. Phones keep Topic · Skill · Tries · Gave up; the other three columns come
// back from sm (640 px) up (spec §5).
function TagTable({ tags }: { tags: Tag[] }) {
  if (tags.length === 0) {
    return <p className="text-muted">No rated attempts yet, so there is no per-topic skill.</p>;
  }
  const pct = (x: number) => `${Math.round(x * 100)}%`;
  const wide = "hidden sm:table-cell";
  return (
    <section>
      <h2 className="mb-3 text-lg font-semibold">All topics</h2>
      <div className="overflow-x-auto">
        <table className="w-full text-sm tabular-nums">
          <thead className="text-left text-xs text-muted">
            <tr className="border-b border-line">
              <th className="py-2 pr-4 font-medium">Topic</th>
              <th className="py-2 pr-4 text-right font-medium">Skill</th>
              <th className="py-2 pr-4 text-right font-medium">Tries</th>
              <th className={`py-2 pr-4 text-right font-medium ${wide}`}>Solved</th>
              <th className="py-2 pr-4 text-right font-medium">Gave up</th>
              <th className={`py-2 pr-4 text-right font-medium ${wide}`}>Wrong before AC</th>
              <th className={`py-2 text-right font-medium ${wide}`}>To upsolve</th>
            </tr>
          </thead>
          <tbody className="font-mono">
            {tags.map((t) => (
              <tr key={t.tag} className="border-b border-line/50">
                <td className="py-2 pr-4 font-sans text-ink">{t.tag}</td>
                <td className="py-2 pr-4 text-right">{t.skill}</td>
                <td className="py-2 pr-4 text-right">{t.attempts}</td>
                <td className={`py-2 pr-4 text-right ${wide}`}>{t.solved}</td>
                <td className="py-2 pr-4 text-right">{pct(t.abandon_rate)}</td>
                <td className={`py-2 pr-4 text-right ${wide}`}>
                  {t.avg_wrong_before_ac === null ? "—" : t.avg_wrong_before_ac.toFixed(1)}
                </td>
                <td className={`py-2 text-right ${wide}`}>{t.backlog}</td>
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
      <h1 className="font-mono text-3xl font-semibold">{title}</h1>
      <p className="mt-3 text-muted">{message}</p>
    </div>
  );
}
