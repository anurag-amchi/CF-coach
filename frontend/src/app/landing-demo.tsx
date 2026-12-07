"use client";
// The landing page's live parts (spec §4): "Not sure? Try one:" from the stored showcase
// plans, a recorded run of the first one playing once by itself, and today's AI budget.
// Client-side so the page itself stays static and instant; these come in a moment later.
import Link from "next/link";
import { useEffect, useState } from "react";
import { Replay } from "@/components/replay";
import { getBudget, getRunTrace, getShowcases, type Budget, type RunTrace, type Showcase } from "@/lib/api";

// A line per showcase handle; a handle without one (the friend's, until it's written)
// shows just its name.
const LINES: Record<string, string> = {
  tourist: "see the legend",
  rainboy: "you're in for a surprise",
};

export function TryOne() {
  const [showcases, setShowcases] = useState<Showcase[]>([]);
  useEffect(() => {
    getShowcases()
      .then(setShowcases)
      .catch(() => undefined); // no showcases = no "Try one" line, the box still works
  }, []);
  if (showcases.length === 0) return null;
  return (
    <div className="text-sm text-muted">
      <p>Not sure? Try one:</p>
      <ul className="mt-2 space-y-1">
        {showcases.map((s) => (
          <li key={s.handle}>
            <Link href={`/u/${encodeURIComponent(s.handle)}`} className="font-mono text-accent hover:underline">
              {s.handle}
            </Link>
            {LINES[s.handle.toLowerCase()] && <span> · {LINES[s.handle.toLowerCase()]}</span>}
          </li>
        ))}
      </ul>
    </div>
  );
}

export function RecordedRun() {
  const [run, setRun] = useState<{ showcase: Showcase; trace: RunTrace } | null>(null);
  const [budget, setBudget] = useState<Budget | null>(null);
  useEffect(() => {
    getShowcases()
      .then(async (list) => {
        const first = list[0];
        if (first) setRun({ showcase: first, trace: await getRunTrace(first.run_id) });
      })
      .catch(() => undefined);
    getBudget().then(setBudget).catch(() => undefined);
  }, []);

  return (
    <div className="space-y-3">
      {run && (
        <>
          <p className="text-xs text-dim">
            a recorded run: the AI coach planning a week for{" "}
            <span className="font-mono text-muted">{run.showcase.handle}</span>
          </p>
          <Replay trace={run.trace} recordedAt={run.showcase.recorded_at} title="What the AI coach does" autoPlay />
        </>
      )}
      {budget && (
        <p className="text-xs text-dim">
          AI budget today: {Math.round(budget.used_tokens / 1000)}k / {Math.round(budget.cap_tokens / 1000)}k
          tokens
        </p>
      )}
    </div>
  );
}
