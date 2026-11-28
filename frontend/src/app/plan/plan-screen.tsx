"use client";
// The plan screen (decisions #80, #82): show the current plan, make a new one with a live
// run, swap / easier / harder each item, and, when signed in, adjust the plan, ask the
// one-tap questions and see how a run was made. Bare skeleton: no styling on purpose.
//
// Every run (plan, adjust or question), start to end:
//   1. POST /api/runs {kind, handle, request[, plan_id]} -> 202 {run_id, events_url}
//      (a guest gets the cfc_guest cookie on this reply, #65)
//   2. new EventSource(events_url): the browser keeps one GET open and calls our listeners
//      for each frame: step..., then plan or answer, then done (or error)
//   3. on done/error we close it; otherwise EventSource would reconnect and re-read
import { useCallback, useEffect, useRef, useState } from "react";
import {
  ApiError,
  applyItemAction,
  getBudget,
  getCurrentPlan,
  getMe,
  getQuestions,
  getRunTrace,
  startRun,
  type Budget,
  type DoneEvent,
  type ItemAction,
  type Me,
  type Plan,
  type RunEvent,
  type RunIn,
  type RunTrace,
  type StepEvent,
} from "@/lib/api";

const ACTIONS: ItemAction[] = ["swap", "easier", "harder"];

export function PlanScreen({ initialHandle }: { initialHandle: string }) {
  const [me, setMe] = useState<Me | null>(null); // null = guest
  const [handle, setHandle] = useState(initialHandle);
  const [text, setText] = useState("plan my week");
  const [adjustText, setAdjustText] = useState("");
  const [plan, setPlan] = useState<Plan | null>(null);
  const [budget, setBudget] = useState<Budget | null>(null);
  const [questions, setQuestions] = useState<string[]>([]);
  // The latest run: its id (for the trace), live steps, answer and totals.
  const [runId, setRunId] = useState<string | null>(null);
  const [steps, setSteps] = useState<StepEvent[]>([]);
  const [answer, setAnswer] = useState<string | null>(null);
  const [done, setDone] = useState<DoneEvent | null>(null);
  const [trace, setTrace] = useState<RunTrace | null>(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busyItem, setBusyItem] = useState<string | null>(null);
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
    setTrace(null);
    setRunning(true);
    try {
      const created = await startRun(body);
      setRunId(created.run_id);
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

  async function onShowTrace() {
    if (!runId) return;
    try {
      setTrace(await getRunTrace(runId));
    } catch (err) {
      setError(message(err));
    }
  }

  // A question is about the signed-in account's own handle (#63).
  const askHandle = me?.handle ?? handle.trim();

  return (
    <div>
      {budget && (
        <p>
          Today: {budget.used_tokens} / {budget.cap_tokens} tokens used on the site
          {budget.guest_plans_left !== null &&
            ` · guest plans left for you today: ${budget.guest_plans_left}`}
          {me ? ` · signed in as ${me.email}` : " · not signed in"}
        </p>
      )}

      <form
        onSubmit={(e) => {
          e.preventDefault();
          run({ kind: "plan", handle: handle.trim(), request: text.trim() });
        }}
      >
        <p>
          <label htmlFor="handle">Handle </label>
          <input
            id="handle"
            value={handle}
            onChange={(e) => setHandle(e.target.value)}
            required
            disabled={running}
            className="border"
          />
        </p>
        <p>
          <label htmlFor="request">What do you want? </label>
          <input
            id="request"
            value={text}
            onChange={(e) => setText(e.target.value)}
            required
            maxLength={500}
            disabled={running}
            className="w-96 border"
          />
        </p>
        <button type="submit" disabled={running} className="border px-2">
          {running ? "Working…" : "Make a new plan"}
        </button>
      </form>

      {error && <p role="alert">Error: {error}</p>}

      {(steps.length > 0 || done) && (
        <section>
          <h2>Run</h2>
          <ol>
            {steps.map((s) => (
              <li key={s.step}>
                {s.step}. {s.tool}: {s.summary} {s.ok ? "" : "(failed)"}
              </li>
            ))}
          </ol>
          {answer && <p>Answer: {answer}</p>}
          {done && (
            <p>
              {/* done.steps = model calls; the list above also has the tools code ran itself */}
              Done: {done.outcome} · {done.steps} model steps ·{" "}
              {done.input_tokens + done.output_tokens} tokens · {(done.latency_ms / 1000).toFixed(1)} s{" "}
              <button type="button" onClick={onShowTrace} className="border px-2">
                How this was made
              </button>
            </p>
          )}
        </section>
      )}

      {trace && (
        <section>
          <h2>How this was made (run {trace.id}, {trace.kind})</h2>
          <ol>
            {trace.steps.map((s) => (
              <li key={s.step}>
                {s.step}. {s.tool}: {s.summary} {s.ok ? "" : "(failed)"}
              </li>
            ))}
          </ol>
          <p>
            {trace.done.outcome} · {trace.done.steps} model steps · in {trace.done.input_tokens} /
            out {trace.done.output_tokens} tokens · {(trace.done.latency_ms / 1000).toFixed(1)} s ·{" "}
            {trace.created_at}
          </p>
        </section>
      )}

      {me && questions.length > 0 && (
        <section>
          <h2>Ask about {askHandle || "your handle"}</h2>
          {questions.map((q) => (
            <button
              key={q}
              type="button"
              onClick={() => run({ kind: "question", handle: askHandle, request: q })}
              disabled={running || !askHandle}
              className="mb-1 mr-1 border px-2"
            >
              {q}
            </button>
          ))}
        </section>
      )}

      {plan && (
        <section>
          <h2>Current plan</h2>
          <p>
            {plan.handle} · {plan.summary} ·{" "}
            {plan.saved ? `saved plan ${plan.id}` : `guest plan, expires ${plan.expires_at}`}
          </p>
          <ol>
            {plan.items.map((item) => (
              <li key={item.id}>
                <a href={item.url} target="_blank" rel="noreferrer" className="underline">
                  {item.id} {item.name}
                </a>{" "}
                · {item.rating} · {item.tag}
                {item.solved && " · solved"}
                <br />
                {item.facts}
                <br />
                {item.reason}
                <br />
                {ACTIONS.map((a) => (
                  <button
                    key={a}
                    type="button"
                    onClick={() => onAction(item.id, a)}
                    disabled={busyItem !== null || running}
                    className="mr-1 border px-2"
                  >
                    {a}
                  </button>
                ))}
              </li>
            ))}
          </ol>

          {/* Adjust = a short agent run on this saved plan (#72). Accounts only. */}
          {me && plan.saved ? (
            <form
              onSubmit={(e) => {
                e.preventDefault();
                run({
                  kind: "adjust",
                  handle: plan.handle,
                  request: adjustText.trim(),
                  plan_id: plan.id,
                });
              }}
            >
              <label htmlFor="adjust">Adjust this plan </label>
              <input
                id="adjust"
                value={adjustText}
                onChange={(e) => setAdjustText(e.target.value)}
                placeholder="e.g. swap the hardest one for a graphs problem"
                required
                maxLength={500}
                disabled={running}
                className="w-96 border"
              />{" "}
              <button type="submit" disabled={running} className="border px-2">
                Adjust
              </button>
            </form>
          ) : (
            !me && <p>Sign in to adjust this plan, ask questions, and keep it.</p>
          )}
        </section>
      )}
    </div>
  );
}

function message(err: unknown): string {
  return err instanceof ApiError ? err.body.message : "could not reach the server";
}
