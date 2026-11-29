// "What your submissions say": the profile's insight cards (spec §5, #85). Every word on a
// card is written by code (analytics/insights.py), so the page shows them as they come.
// A rule with nothing to say sends no card, so there are 1 to 7 of them.
import type { Insight } from "@/lib/api";

// The label names the kind in words; the colour only repeats it.
const KINDS: Record<Insight["kind"], { label: string; colour: string }> = {
  weakest: { label: "Weakest topic", colour: "text-fail" }, // true even when it is above the rating
  strongest: { label: "Most solid", colour: "text-accent" },
  gives_up: { label: "Often given up", colour: "text-[var(--cf-master)]" },
  upsolve: { label: "To upsolve", colour: "text-[var(--cf-expert)]" },
  rusty: { label: "Out of practice", colour: "text-[var(--cf-master)]" },
  never_tried: { label: "Never tried", colour: "text-run" },
  not_enough_data: { label: "Not enough data", colour: "text-muted" },
};

export function InsightCards({ insights }: { insights: Insight[] }) {
  return (
    <ul className="grid gap-3 sm:grid-cols-2 md:grid-cols-3">
      {insights.map((i) => {
        const kind = KINDS[i.kind];
        return (
          <li key={`${i.kind}:${i.tag ?? ""}`} className="rounded-lg border border-line bg-panel p-4">
            <p className={`text-xs font-semibold ${kind.colour}`}>{kind.label}</p>
            <p className="mt-2 text-sm leading-6 text-ink">{i.text}</p>
            <p className="mt-2 font-mono text-xs leading-5 text-dim">{i.facts}</p>
          </li>
        );
      })}
    </ul>
  );
}
