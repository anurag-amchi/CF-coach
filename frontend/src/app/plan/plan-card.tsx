// One problem of the week (spec §8): the id in its rating colour + the name (a link to
// Codeforces), its role in the week, its topic; the coach's "why" large, the code's facts
// small and mono; then the three 0-token buttons (#67).
import type { ItemAction, Plan, PlanItem } from "@/lib/api";
import { ratingColor } from "@/lib/rating";

// Same as DIFFICULTY_GAPS in analytics/selection.py: the band's ends, as gaps above the
// topic's level. The bottom is the warm-up, the top the stretch (role_word in tools.py).
const BAND: Record<Plan["difficulty"], [number, number]> = {
  normal: [0, 200],
  harder: [100, 300],
  easier: [-100, 100],
};

const ROLES = {
  "Warm-up": "border-[var(--cf-pupil)] text-[var(--cf-pupil)]",
  // Spec §3: green / yellow / red. Yellow is its own (not a rating colour), so a Step-up
  // badge never looks like an expert-rated problem id.
  "Step-up": "border-[#e3b341] text-[#e3b341]",
  Stretch: "border-fail text-fail",
} as const;

export function roleOf(gap: number, difficulty: Plan["difficulty"]): keyof typeof ROLES {
  const [low, high] = BAND[difficulty];
  return gap <= low ? "Warm-up" : gap >= high ? "Stretch" : "Step-up";
}

const BUTTONS: { action: ItemAction; label: string; title: string }[] = [
  { action: "swap", label: "↻ Swap", title: "Another problem at the same level" },
  { action: "easier", label: "↓ Easier", title: "One rated 100 lower" },
  { action: "harder", label: "↑ Harder", title: "One rated 100 higher" },
];

export function PlanCard({
  item,
  difficulty,
  codeOnly = false,
  busy,
  disabled,
  onAction,
}: {
  item: PlanItem;
  difficulty: Plan["difficulty"];
  codeOnly?: boolean; // made without the AI (#89): no "why" sentence, the facts are the text
  busy: boolean; // this card's button was pressed and the reply isn't back yet
  disabled: boolean;
  onAction: (action: ItemAction) => void;
}) {
  const role = roleOf(item.gap, difficulty);
  return (
    <li className={`rounded-lg border border-line bg-panel p-4 ${busy ? "opacity-60" : ""}`}>
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <a href={item.url} target="_blank" rel="noreferrer" className="group min-w-0">
          <span className="font-mono font-semibold" style={{ color: ratingColor(item.rating) }}>
            {item.id}
          </span>{" "}
          <span className="font-semibold text-ink group-hover:underline">{item.name}</span>
        </a>
        <span className={`rounded-full border px-2 text-xs ${ROLES[role]}`}>{role}</span>
        <span className="text-sm text-muted">{item.tag}</span>
        {item.solved && <span className="text-sm text-accent">✓ solved</span>}
      </div>
      {codeOnly ? (
        <p className="mt-3 font-mono text-sm leading-6 text-ink">{item.facts}</p>
      ) : (
        <>
          <p className="mt-3 leading-7 text-ink">{item.reason}</p>
          <p className="mt-2 font-mono text-xs leading-5 text-dim">{item.facts}</p>
        </>
      )}
      <div className="mt-3 flex gap-2">
        {BUTTONS.map((b) => (
          <button
            key={b.action}
            type="button"
            title={b.title}
            onClick={() => onAction(b.action)}
            disabled={disabled}
            className="rounded-md border border-line px-3 py-1 text-sm text-muted hover:text-ink disabled:opacity-50 disabled:hover:text-muted"
          >
            {b.label}
          </button>
        ))}
      </div>
    </li>
  );
}
