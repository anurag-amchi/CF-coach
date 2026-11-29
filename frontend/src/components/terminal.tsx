"use client";
// The "what the AI coach does" panel: the site's one signature element (#84). One component,
// four uses: the landing page's recorded run, a live run, a replay, and "How this plan was
// made". Plain words on mono lines; the footer carries the cost ("2 AI steps · 6.5k tokens").
// A client component because the folded form (phones, #84) opens with a tap.
import type { ReactNode } from "react";

export function Terminal({
  title,
  footer,
  folded = false,
  onToggle,
  children,
}: {
  title: string;
  footer?: ReactNode;
  folded?: boolean; // one tappable line instead of the whole panel
  onToggle?: () => void;
  children?: ReactNode;
}) {
  const dots = (
    <span aria-hidden className="flex gap-1.5">
      <span className="size-2.5 rounded-full bg-[#ff5f56]" />
      <span className="size-2.5 rounded-full bg-[#ffbd2e]" />
      <span className="size-2.5 rounded-full bg-[#27c93f]" />
    </span>
  );
  const head = (
    <>
      {dots}
      <span className="min-w-0 flex-1 truncate text-left">{title}</span>
      {/* May shrink (to about half the line) so the title and ▸ always fit on a phone. */}
      {footer && <span className="min-w-0 max-w-[55%] truncate font-mono text-dim">{footer}</span>}
    </>
  );

  if (folded) {
    return (
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={false}
        className="flex w-full items-center gap-2 rounded-lg border border-line bg-terminal-head px-3.5 py-2.5 text-xs text-muted hover:text-ink"
      >
        {head}
        <span aria-hidden>▸</span>
      </button>
    );
  }

  return (
    <section className="overflow-hidden rounded-lg border border-line bg-terminal">
      <div className="flex items-center gap-2 border-b border-[#21262d] bg-terminal-head px-3.5 py-2.5 text-xs text-muted">
        {onToggle ? (
          <button
            type="button"
            onClick={onToggle}
            aria-expanded
            className="flex min-w-0 flex-1 items-center gap-2 hover:text-ink"
          >
            {head}
            <span aria-hidden>▾</span>
          </button>
        ) : (
          head
        )}
      </div>
      <div className="px-3.5 py-3 font-mono text-[13px] leading-7 text-[#c9d1d9]">{children}</div>
    </section>
  );
}

const MARKS = {
  ok: { sign: "✓", className: "text-accent", label: "done" },
  run: { sign: "●", className: "text-run", label: "in progress" },
  fail: { sign: "✗", className: "text-fail", label: "failed" },
} as const;

// One step. The mark has a text label for screen readers: colour and symbol are not the
// only signal. With `detail` (a finished trace), the line opens to the exact tool call
// and its result (spec §9): a native <details>, so it works by keyboard too.
export function TerminalLine({
  mark,
  children,
  detail,
}: {
  mark: keyof typeof MARKS;
  children: ReactNode;
  detail?: { tool: string; call: string; result: string };
}) {
  const m = MARKS[mark];
  const line = (
    <>
      <span className={m.className} aria-label={m.label} role="img">
        {m.sign}
      </span>
      <span className="min-w-0 break-words">{children}</span>
    </>
  );
  if (!detail) return <div className="flex gap-2">{line}</div>;
  return (
    <details className="group">
      <summary className="flex cursor-pointer list-none gap-2 [&::-webkit-details-marker]:hidden">
        {line}
        <span aria-hidden className="ml-auto text-dim group-open:rotate-90">
          ▸
        </span>
      </summary>
      <div className="mb-2 ml-5 mt-1 space-y-1 text-xs leading-5">
        <p className="text-dim">
          call <span className="text-muted">{detail.tool}</span>
        </p>
        <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-all rounded bg-terminal-head p-2 text-[#c9d1d9]">
          {pretty(detail.call)}
        </pre>
        <p className="text-dim">result</p>
        <pre className="max-h-56 overflow-auto whitespace-pre-wrap break-all rounded bg-terminal-head p-2 text-[#c9d1d9]">
          {pretty(detail.result)}
        </pre>
      </div>
    </details>
  );
}

// JSON indented for reading; anything else (a cut result, plain text) as it is.
function pretty(text: string): string {
  try {
    return JSON.stringify(JSON.parse(text), null, 2);
  } catch {
    return text;
  }
}
