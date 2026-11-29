"use client";
// Replays a recorded AI run in the terminal (spec §9): the stored steps one by one. The
// trace has no per-step times (agent_runs keeps only the total), so the steps are spaced
// evenly over the real total time, and the panel says so. No fake delay: the whole replay
// lasts exactly as long as the real run did.
import { useEffect, useState } from "react";
import type { RunTrace } from "@/lib/api";
import { Terminal, TerminalLine } from "./terminal";

export function Replay({
  trace,
  recordedAt,
  title = "How this plan was made",
  autoPlay = false,
  folded = false,
  onToggle,
}: {
  trace: RunTrace;
  recordedAt: string;
  title?: string;
  autoPlay?: boolean; // the landing page: plays once by itself, from the first step
  folded?: boolean;
  onToggle?: () => void;
}) {
  const total = trace.steps.length;
  // Before ▶: the finished run, every step. autoPlay: start empty and play.
  const [shown, setShown] = useState(autoPlay ? 0 : total);
  const [playing, setPlaying] = useState(autoPlay && total > 0); // 0 steps: nothing to play
  const gapMs = Math.max(150, trace.done.latency_ms / Math.max(1, total));

  useEffect(() => {
    if (!playing || shown >= total) return;
    const t = setTimeout(() => {
      setShown(shown + 1);
      if (shown + 1 >= total) setPlaying(false); // the last step: the replay is over
    }, gapMs);
    return () => clearTimeout(t); // pause (or leaving) stops the next step
  }, [playing, shown, total, gapMs]);

  const tokens = trace.done.input_tokens + trace.done.output_tokens;
  const day = new Date(recordedAt).toLocaleDateString("en-GB", { day: "numeric", month: "short" });
  const footer = `recorded ${day} · ${trace.done.steps} AI steps · ${(tokens / 1000).toFixed(1)}k tokens`;

  function onPlay() {
    if (shown >= total) setShown(0); // start over
    setPlaying((p) => !p);
  }

  return (
    <div className="space-y-2">
      <Terminal title={title} footer={folded ? footer : undefined} folded={folded} onToggle={onToggle}>
        {trace.steps.slice(0, shown).map((s) => (
          <TerminalLine
            key={s.step}
            mark={s.ok ? "ok" : "fail"}
            // While it plays, plain lines; once still, each opens to its call + result.
            detail={playing ? undefined : { tool: s.tool, call: s.call, result: s.result }}
          >
            {s.summary}
          </TerminalLine>
        ))}
        {playing && shown < total && <TerminalLine mark="run">thinking…</TerminalLine>}
        <p className="mt-1 text-dim">{footer}</p>
      </Terminal>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-dim">
        <button
          type="button"
          onClick={() => {
            onPlay();
            if (folded) onToggle?.(); // phones: replay opens the folded terminal (§10)
          }}
          className="rounded-md border border-line px-3 py-1 text-sm text-ink hover:bg-panel"
        >
          {playing ? "❚❚ Pause" : shown > 0 && shown < total ? "▶ Resume" : "▶ Replay this run"}
        </button>
        <span>
          steps spaced evenly; the real run took {(trace.done.latency_ms / 1000).toFixed(1)} s
        </span>
      </div>
    </div>
  );
}
