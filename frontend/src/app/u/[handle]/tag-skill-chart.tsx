"use client";
// Per-tag skill as a diverging bar chart (slice 3c-2, decision #78).
// Each bar = tag skill minus the user's rating, so 0 is "at your rating": bars to the right
// (blue) are stronger tags, bars to the left (red) are weaker ones. Plotting raw skills
// would need an axis that doesn't start at 0, which makes small gaps look huge.
// A client component because Recharts draws with browser JavaScript (hover, resize).
import { useSyncExternalStore } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type { Tag } from "@/lib/api";

const ROW_HEIGHT = 24; // px per tag; bars are 14 px thick, the rest is air

type Row = Tag & { gap: number; measured: boolean };

// floor = the profile's measured_floor: below it a topic's skill is mostly the start value,
// and the cards ignore it too (#87). The bar is drawn faded.
export function TagSkillChart({ tags, base, floor }: { tags: Tag[]; base: number; floor: number }) {
  const wide = useWide();
  const rows: Row[] = tags.map((t) => ({
    ...t,
    gap: t.skill - base,
    measured: t.attempts >= floor,
  }));
  // A symmetric axis, so left and right bars of the same length mean the same gap.
  // Rounded up to a multiple of 50, with ticks at 0, ±half and ±limit (e.g. 0, ±75, ±150).
  const widest = Math.max(50, ...rows.map((r) => Math.abs(r.gap)));
  const limit = Math.ceil(widest / 50) * 50;
  const ticks = [-limit, -limit / 2, 0, limit / 2, limit];

  return (
    <figure className="viz-root">
      {wide ? (
      <div style={{ height: rows.length * ROW_HEIGHT + 40 }}>
        <ResponsiveContainer width="100%" height="100%">
          <BarChart data={rows} layout="vertical" margin={{ top: 4, right: 16, bottom: 4, left: 8 }}>
            <CartesianGrid horizontal={false} stroke="var(--viz-grid)" />
            <XAxis
              type="number"
              domain={[-limit, limit]}
              ticks={ticks}
              tickFormatter={(v: number) => (v > 0 ? `+${v}` : `${v}`)}
              tick={{ fill: "var(--viz-text-secondary)", fontSize: 12 }}
              axisLine={false}
              tickLine={false}
            />
            <YAxis
              type="category"
              dataKey="tag"
              width={170}
              interval={0}
              tick={{ fill: "var(--viz-text-primary)", fontSize: 12 }}
              axisLine={false}
              tickLine={false}
            />
            <ReferenceLine x={0} stroke="var(--viz-baseline)" />
            <Tooltip cursor={{ fill: "var(--viz-hover)" }} content={<SkillTooltip base={base} />} />
            <Bar dataKey="gap" barSize={14} radius={[0, 4, 4, 0]} isAnimationActive={false}>
              {rows.map((r) => (
                <Cell
                  key={r.tag}
                  className={r.gap >= 0 ? "viz-above" : "viz-below"}
                  fillOpacity={r.measured ? 1 : 0.5}
                />
              ))}
            </Bar>
          </BarChart>
        </ResponsiveContainer>
      </div>
      ) : (
        <PhoneBars rows={rows} limit={limit} />
      )}
      <figcaption className="mt-3 flex flex-wrap gap-x-5 gap-y-1 text-xs text-muted">
        <span className="flex items-center gap-1.5">
          <span className="viz-swatch viz-above" /> stronger than your rating ({base})
        </span>
        <span className="flex items-center gap-1.5">
          <span className="viz-swatch viz-below" /> weaker
        </span>
        <span className="flex items-center gap-1.5">
          <span className="viz-swatch viz-above opacity-50" /> faded = fewer than{" "}
          {floor} tries (skill is mostly the starting value)
        </span>
      </figcaption>
    </figure>
  );
}

// Recharts passes `active` and `payload` (the hovered row) to a custom tooltip.
function SkillTooltip({
  active,
  payload,
  base,
}: {
  active?: boolean;
  payload?: { payload: Row }[];
  base: number;
}) {
  if (!active || !payload?.length) return null;
  const r = payload[0].payload;
  const sign = r.gap > 0 ? "+" : "";
  return (
    <div className="rounded-md border border-line bg-panel px-3 py-2 text-xs">
      <div className="text-sm font-semibold tabular-nums">
        {r.skill}{" "}
        <span className="font-normal text-muted">
          ({sign}
          {r.gap} vs {base})
        </span>
      </div>
      <div className="mt-0.5 text-ink">{r.tag}</div>
      <div className="mt-1 tabular-nums text-muted">
        {r.attempts} tries · {r.solved} solved{r.measured ? "" : " · few tries, not measured yet"}
      </div>
    </div>
  );
}

// Phones (below Tailwind's sm, 640 px): a 170 px label column would leave the bars ~150 px,
// so each topic's name goes above its bar instead (spec §5). Plain HTML: same gap, same
// symmetric axis, same colours and fading as the wide chart.
function PhoneBars({ rows, limit }: { rows: Row[]; limit: number }) {
  return (
    <ul className="space-y-2.5">
      {rows.map((r) => {
        const half = (Math.abs(r.gap) / limit) * 50; // % of the track, from the middle
        const sign = r.gap > 0 ? "+" : "";
        return (
          <li key={r.tag}>
            <div className="flex justify-between gap-3 text-xs">
              <span className="min-w-0 truncate text-ink">{r.tag}</span>
              <span className="shrink-0 font-mono text-muted">
                {r.skill} ({sign}
                {r.gap}){r.measured ? "" : " · few tries"}
              </span>
            </div>
            <div className="relative mt-1 h-3">
              <div className="absolute inset-y-0 left-1/2 w-px bg-[var(--viz-baseline)]" />
              <div
                className={`absolute inset-y-0 rounded-sm ${r.gap >= 0 ? "viz-above" : "viz-below"}`}
                style={{
                  left: r.gap >= 0 ? "50%" : `${50 - half}%`,
                  width: `${half}%`,
                  opacity: r.measured ? 1 : 0.5,
                }}
              />
            </div>
          </li>
        );
      })}
    </ul>
  );
}

// true at 640 px and up. The server can't know the width, so it renders the wide chart
// (Recharts draws nothing until it measures anyway) and a phone switches after hydration.
const WIDE = "(min-width: 640px)";
function subscribe(onChange: () => void) {
  const m = window.matchMedia(WIDE);
  m.addEventListener("change", onChange);
  return () => m.removeEventListener("change", onChange);
}
function useWide(): boolean {
  return useSyncExternalStore(subscribe, () => window.matchMedia(WIDE).matches, () => true);
}
