"use client";
// The plan screen (decisions #80, #82; layout A: spec §8, #84). Left: the request box, the
// week's cards, "Adjust this plan". Right (sticky): what the AI coach does, live, then "How
// this plan was made"; the question chips and the coach's answer; today's budget.
// Phones (§10): while a run is live the terminal is on top; once the plan is in, the cards
// come first and the terminal folds to one line.
//
// Every run (plan, adjust or question), start to end:
//   1. POST /api/runs {kind, handle, request[, plan_id]} -> 202 {run_id, events_url}
//      (a guest gets the cfc_guest cookie on this reply, #65)
//   2. new EventSource(events_url): the browser keeps one GET open and calls our listeners
//      for each frame: step..., then plan or answer, then done (or error)
//   3. on done/error we close it; otherwise EventSource would reconnect and re-read
import { useCallback, useEffect, useRef, useState } from "react";
import { Terminal, TerminalLine } from "@/components/terminal";
import {
  ApiError,
  applyItemAction,
  getBudget,
  getCurrentPlan,
  getMe,
  getQuestions,
  startRun,
  type Budget,
  type DoneEvent,
  type ItemAction,
  type Me,
  type Plan,
  type RunEvent,
  type RunIn,
  type StepEvent,
} from "@/lib/api";
import { renderAnswer } from "@/lib/markdown";
import { useWide } from "@/lib/use-wide";
import { PlanCard } from "./plan-card";

type RunKind = RunIn["kind"];

export function PlanScreen({ initialHandle }: { initialHandle: string }) {
  const wide = useWide();
  const [me, setMe] = useState<Me | null>(null); // null = guest
  const [handle, setHandle] = useState(initialHandle);
  const [text, setText] = useState("plan my week");
  const [adjustText, setAdjustText] = useState("");
  const [plan, setPlan] = useState<Plan | null>(null);
  const [budget, setBudget] = useState<Budget | null>(null);
  const [questions, setQuestions] = useState<string[]>([]);
  // The latest run: what it was, its live steps, answer and totals.
  const [runKind, setRunKind] = useState<RunKind | null>(null);
  const [steps, setSteps] = useState<StepEvent[]>([]);
  const [answer, setAnswer] = useState<string | null>(null);
  const [done, setDone] = useState<DoneEvent | null>(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busyItem, setBusyItem] = useState<string | null>(null);
  const [unfolded, setUnfolded] = useState(false); // phones: the folded terminal, tapped open
  const source = useRef<EventSource | null>(null);

  const refreshBudget = useCallback(() => {
    getBudget().then(setBudget).catch(() => undefined); // the budget line is a nice-to-have
  }, []);

  // On load: who is this (account or guest), their current plan, today's budget, and the
  // question chips (only useful when signed in: guests can't ask, #65).
  useEffect(() => {
    getMe()
      .then((m) => {
        setMe(m);
        if (!initialHandle && m.handle) setHandle(m.handle);
        return getQuestions().then(setQuestions);
      })
      .catch(() => undefined); // 401 = guest
    getCurrentPlan()
      .then(setPlan)
      .catch((err) => {
        if (!(err instanceof ApiError && err.status === 404)) setError(message(err));
      });
    refreshBudget();
    return () => source.current?.close(); // leaving the page closes the stream
  }, [initialHandle, refreshBudget]);

  async function run(body: RunIn) {
    setError(null);
    setSteps([]);
    setAnswer(null);
    setDone(null);
    setRunKind(body.kind);
    setUnfolded(false);
    setRunning(true);
    try {
      const created = await startRun(body);
      listen(created.events_url);
    } catch (err) {
      setError(message(err)); // e.g. 429 guest_limit / rate_limited, 409 run_in_progress, 503
      setRunning(false);
    }
  }

  function listen(url: string) {
    const es = new EventSource(url);
    source.current = es;
    const finish = () => {
      es.close();
      setRunning(false);
      refreshBudget();
    };
    // The server names each frame ("event: step"), so we listen per name; onmessage would
    // only get unnamed frames.
    es.addEventListener("step", (ev) => {
      const step = JSON.parse(ev.data) as Extract<RunEvent, { type: "step" }>;
      setSteps((prev) => [...prev, step]);
    });
    es.addEventListener("plan", (ev) => {
      setPlan((JSON.parse(ev.data) as Extract<RunEvent, { type: "plan" }>).plan);
    });
    es.addEventListener("answer", (ev) => {
      setAnswer((JSON.parse(ev.data) as Extract<RunEvent, { type: "answer" }>).text);
    });
    es.addEventListener("done", (ev) => {
      setDone(JSON.parse(ev.data) as DoneEvent);
      finish();
    });
    // "error" is two things: our own `event: error` frame (a MessageEvent with data) and
    // EventSource's built-in connection error (a plain Event, no data). Tell them apart.
    es.addEventListener("error", (ev) => {
      if (ev instanceof MessageEvent && typeof ev.data === "string") {
        setError((JSON.parse(ev.data) as Extract<RunEvent, { type: "error" }>).error.message);
        finish();
      } else if (es.readyState === EventSource.CLOSED) {
        setError("lost the connection to the run");
        finish();
      }
      // else: CONNECTING = EventSource is retrying by itself, with Last-Event-ID (#63)
    });
  }

  async function onAction(itemId: string, action: ItemAction) {
    setBusyItem(itemId);
    setError(null);
    try {
      setPlan(await applyItemAction(itemId, action));
    } catch (err) {
      setError(message(err)); // 404 = no problem fits; the message says why
    }
    setBusyItem(null);
  }

  // A question is about the signed-in account's own handle (#63).
  const askHandle = me?.handle ?? handle.trim();
  // Phones: terminal first while it runs; after, the plan first and the terminal folded.
  const terminalFirst = !wide && running;
  const folded = !wide && !running && !unfolded && (steps.length > 0 || done !== null);

  return (
    <div className="grid gap-8 lg:grid-cols-[minmax(0,1fr)_22rem]">
      {/* ---------- left: the request, the week, adjust ---------- */}
      <div className="min-w-0 space-y-6">
        <Heading plan={plan} handle={handle} me={me} />

        <form
          className="flex flex-wrap items-center gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            run({ kind: "plan", handle: handle.trim(), request: text.trim() });
          }}
        >
          {!initialHandle && (
            <>
              <label htmlFor="handle" className="sr-only">
                Codeforces handle
              </label>
              <input
                id="handle"
                value={handle}
                onChange={(e) => setHandle(e.target.value)}
                placeholder="Codeforces handle"
                required
                disabled={running}
                className="w-40 rounded-md border border-line bg-panel px-3 py-2 font-mono text-sm text-ink"
              />
            </>
          )}
          <label htmlFor="request" className="sr-only">
            What do you want this week?
          </label>
          <input
            id="request"
            value={text}
            onChange={(e) => setText(e.target.value)}
            required
            maxLength={500}
            disabled={running}
            className="min-w-0 flex-1 basis-56 rounded-md border border-line bg-panel px-3 py-2 text-sm text-ink"
          />
          <button
            type="submit"
            disabled={running}
            className="rounded-md bg-go px-4 py-2 text-sm font-semibold text-white hover:bg-go-hover disabled:opacity-60"
          >
            {running && runKind === "plan" ? "Working…" : "Make a new plan"}
          </button>
        </form>

        {error && (
          <p role="alert" className="rounded-md border border-fail/40 px-3 py-2 text-sm text-fail">
            {error}
          </p>
        )}

        {plan && (
          <>
            <ol className="space-y-3">
              {plan.items.map((item) => (
                <PlanCard
                  key={item.id}
                  item={item}
                  difficulty={plan.difficulty}
                  busy={busyItem === item.id}
                  disabled={busyItem !== null || running}
                  onAction={(a) => onAction(item.id, a)}
                />
              ))}
            </ol>

            {/* Adjust = a short agent run on this saved plan (#72). Accounts only. */}
            {me && plan.saved ? (
              <form
                className="rounded-lg border border-line p-4"
                onSubmit={(e) => {
                  e.preventDefault();
                  run({ kind: "adjust", handle: plan.handle, request: adjustText.trim(), plan_id: plan.id });
                }}
              >
                <label htmlFor="adjust" className="text-sm font-semibold text-ink">
                  Adjust this plan
                </label>
                <div className="mt-2 flex flex-wrap gap-2">
                  <input
                    id="adjust"
                    value={adjustText}
                    onChange={(e) => setAdjustText(e.target.value)}
                    placeholder="e.g. swap the hardest one for a graphs problem"
                    required
                    maxLength={500}
                    disabled={running}
                    className="min-w-0 flex-1 basis-56 rounded-md border border-line bg-panel px-3 py-2 text-sm text-ink"
                  />
                  <button
                    type="submit"
                    disabled={running}
                    className="rounded-md border border-line px-4 py-2 text-sm text-ink hover:bg-panel disabled:opacity-60"
                  >
                    {running && runKind === "adjust" ? "Adjusting…" : "Adjust"}
                  </button>
                </div>
              </form>
            ) : (
              !me && (
                <p className="text-sm text-muted">
                  <a href="/signin" className="text-accent hover:underline">
                    Sign in
                  </a>{" "}
                  to keep this plan, adjust it and ask the coach questions.
                </p>
              )
            )}
          </>
        )}
      </div>

      {/* ---------- right: the coach at work, questions, budget ---------- */}
      <aside className={`min-w-0 space-y-4 lg:sticky lg:top-6 lg:self-start ${terminalFirst ? "order-first" : ""}`}>
        <CoachTerminal
          kind={runKind}
          steps={steps}
          done={done}
          running={running}
          folded={folded}
          onToggle={wide ? undefined : () => setUnfolded((u) => !u)}
          totalsInHead={!wide}
          emptyLine={plan?.summary}
        />

        {me && questions.length > 0 && (
          <section>
            <h2 className="mb-2 text-sm font-semibold text-ink">Ask the coach</h2>
            {/* one sideways-scrolling row on phones, wrapped on wide screens (§10) */}
            <div className="-mx-4 flex gap-2 overflow-x-auto px-4 pb-1 lg:mx-0 lg:flex-wrap lg:px-0">
              {questions.map((q) => (
                <button
                  key={q}
                  type="button"
                  onClick={() => run({ kind: "question", handle: askHandle, request: q })}
                  disabled={running || !askHandle}
                  className="shrink-0 whitespace-nowrap rounded-2xl border border-line px-3 py-1 text-sm text-muted hover:text-ink disabled:opacity-50 lg:shrink lg:whitespace-normal lg:text-left"
                >
                  {q}
                </button>
              ))}
            </div>
          </section>
        )}

        {answer && (
          <section className="rounded-lg border border-line bg-panel p-4 text-sm leading-6 text-ink">
            <h2 className="text-xs font-semibold text-run">The coach says</h2>
            {renderAnswer(answer)}
          </section>
        )}

        {budget && <BudgetLine budget={budget} />}
      </aside>
    </div>
  );
}

function Heading({ plan, handle, me }: { plan: Plan | null; handle: string; me: Me | null }) {
  if (!plan) {
    return <h1 className="text-2xl font-semibold">Your week{handle && <>, <span className="font-mono">{handle}</span></>}</h1>;
  }
  const ratings = plan.items.map((i) => i.rating);
  const low = Math.min(...ratings);
  const high = Math.max(...ratings);
  const when = new Date(plan.created_at).toLocaleDateString("en-GB", { day: "numeric", month: "short" });
  const kept = plan.saved
    ? `saved ${when}`
    : me
      ? `made ${when}`
      : `kept for 24 h without an account`;
  return (
    <div>
      <h1 className="text-2xl font-semibold">
        Your week, <span className="font-mono">{plan.handle}</span>
      </h1>
      <p className="mt-1 text-sm text-muted">
        {plan.items.length} problems · {low === high ? low : `${low} → ${high}`} ·{" "}
        {plan.difficulty} difficulty · {kept}
      </p>
    </div>
  );
}

const TITLES: Record<RunKind, [string, string]> = {
  // [while it runs, after]
  plan: ["The AI coach is making your plan", "How this plan was made"],
  adjust: ["The AI coach is adjusting your plan", "How this plan was adjusted"],
  question: ["The AI coach is looking it up", "How this answer was found"],
};

function CoachTerminal({
  kind,
  steps,
  done,
  running,
  folded,
  onToggle,
  emptyLine,
  totalsInHead,
}: {
  kind: RunKind | null;
  steps: StepEvent[];
  done: DoneEvent | null;
  running: boolean;
  folded: boolean;
  onToggle?: () => void;
  emptyLine?: string;
  totalsInHead: boolean; // phones: the folded line carries them (§10); wide: the last line
}) {
  const title = kind ? TITLES[kind][running ? 0 : 1] : "What the AI coach does";
  // done.steps = model calls; the lines also include the tools code ran by itself
  const totals = done
    ? `${done.steps} AI step${done.steps === 1 ? "" : "s"} · ${tokens(done.input_tokens + done.output_tokens)} tokens`
    : undefined;
  const footer = totalsInHead ? totals : undefined;
  return (
    <Terminal title={title} footer={footer} folded={folded} onToggle={onToggle}>
      {steps.length === 0 && !running && (
        <p className="text-dim">
          {emptyLine ?? "Make a plan and watch it work here: each tool the coach calls, and what came back."}
        </p>
      )}
      {steps.map((s) => (
        <TerminalLine key={s.step} mark={s.ok ? "ok" : "fail"}>
          {s.summary}
        </TerminalLine>
      ))}
      {running && <TerminalLine mark="run">thinking…</TerminalLine>}
      {done && (
        <p className="mt-1 text-dim">
          {OUTCOMES[done.outcome]} in {(done.latency_ms / 1000).toFixed(1)} s
          {!totalsInHead && ` · ${totals}`}
        </p>
      )}
    </Terminal>
  );
}

const OUTCOMES: Record<DoneEvent["outcome"], string> = {
  saved: "plan saved",
  answered: "answered",
  no_plan: "no plan made",
  max_steps: "stopped at the step limit",
  budget: "stopped at the token limit",
  error: "stopped by an error",
};

function BudgetLine({ budget }: { budget: Budget }) {
  return (
    <p className="text-xs text-dim">
      Today the site has used {tokens(budget.used_tokens)} of {tokens(budget.cap_tokens)} AI tokens
      {budget.guest_plans_left !== null &&
        ` · ${budget.guest_plans_left === 0 ? "your free plan for today is used" : "1 free plan for you today"}`}
      .
    </p>
  );
}

// 6512 -> "6.5k", 150000 -> "150k"
function tokens(n: number): string {
  if (n < 1000) return String(n);
  const k = n / 1000;
  return `${k < 10 ? k.toFixed(1) : Math.round(k)}k`;
}

function message(err: unknown): string {
  return err instanceof ApiError ? err.body.message : "could not reach the server";
}
