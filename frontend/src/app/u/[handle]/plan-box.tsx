// The profile's plan box (spec §5): what this week's plan would cover, and the button.
// The topics are what pick_week would choose for a plain "plan my week" run (#86), so the
// promise here is the plan the button makes. Code only, 0 AI tokens.
import Link from "next/link";
import { ApiError, getSuggestion, type Suggestion } from "@/lib/api";
import { joinWords, tagName } from "@/lib/tags";
import { GuestNote } from "./guest-note";

// The box itself; `children` is the suggestion line, or a loading line while it comes.
export function PlanBox({ handle, children }: { handle: string; children?: React.ReactNode }) {
  return (
    <section className="rounded-lg border border-go bg-panel p-5">
      {children}
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <Link
          href={`/plan?handle=${encodeURIComponent(handle)}`}
          className="rounded-md bg-go px-4 py-2 text-sm font-semibold text-white hover:bg-go-hover"
        >
          Make this week&apos;s plan
        </Link>
        <GuestNote />
      </div>
    </section>
  );
}

export async function SuggestedWeek({ handle }: { handle: string }) {
  let s: Suggestion;
  try {
    s = await getSuggestion(handle);
  } catch (err) {
    // 404 = no week to suggest: the box keeps only the button. Anything else (Codeforces
    // down for the running-contest check) must not break the profile: same, but logged.
    if (!(err instanceof ApiError && err.status === 404)) console.error("suggestion:", err);
    return <PlanBox handle={handle} />;
  }
  // A starter week (#56) is all new topics: say so once instead of after every name.
  const allNew = s.new_tags.length === s.tags.length;
  const topics = s.tags.map((t) =>
    !allNew && s.new_tags.includes(t) ? `${tagName(t)} (new to you)` : tagName(t),
  );
  const band = s.low === s.high ? `rated ${s.low}` : `rated ${s.low} to ${s.high}`;
  return (
    <PlanBox handle={handle}>
      <p className="text-ink">
        Suggested this week{allNew && ", all new to you"}: {joinWords(topics)}, {band}.
      </p>
      <p className="mt-1 mb-4 text-sm text-muted">
        The plan starts from these. The AI coach picks the problems and explains each one.
      </p>
    </PlanBox>
  );
}
