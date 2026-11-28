"use client";
// The plan screen (decision #80): show the current plan, make a new one with a live run,
// and swap / easier / harder each item. Bare skeleton: no styling on purpose.
//
// A run, start to end:
//   1. POST /api/runs {kind: "plan", handle, request} -> 202 {run_id, events_url}
//      (a guest gets the cfc_guest cookie on this reply, #65)
//   2. new EventSource(events_url): the browser keeps one GET open and calls our listeners
//      for each frame: step..., then plan, then done (or error)
//   3. on done/error we close it; otherwise EventSource would reconnect and re-read
import { useEffect, useRef, useState } from "react";
import {
  ApiError,
  applyItemAction,
  getCurrentPlan,
  startRun,
  type DoneEvent,
  type ItemAction,
  type Plan,
  type RunEvent,
  type StepEvent,
} from "@/lib/api";

const ACTIONS: ItemAction[] = ["swap", "easier", "harder"];

export function PlanScreen({ initialHandle }: { initialHandle: string }) {
  const [handle, setHandle] = useState(initialHandle);
  const [text, setText] = useState("plan my week");
  const [plan, setPlan] = useState<Plan | null>(null);
  const [steps, setSteps] = useState<StepEvent[]>([]);
  const [done, setDone] = useState<DoneEvent | null>(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busyItem, setBusyItem] = useState<string | null>(null);
  const source = useRef<EventSource | null>(null);

  // On load: the plan this browser already has (account or guest cookie). 404 = none yet.
  useEffect(() => {
    getCurrentPlan()
      .then(setPlan)
      .catch((err) => {
        if (!(err instanceof ApiError && err.status === 404)) setError(message(err));
      });
    return () => source.current?.close(); // leaving the page closes the stream
  }, []);

  async function onGenerate(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setError(null);
    setSteps([]);
    setDone(null);
    setRunning(true);
    try {
      const run = await startRun({ kind: "plan", handle: handle.trim(), request: text.trim() });
      listen(run.events_url);
    } catch (err) {
      setError(message(err)); // e.g. 429 guest_limit, 409 run_in_progress, 503 budget
      setRunning(false);
    }
  }

  function listen(url: string) {
    const es = new EventSource(url);
    source.current = es;
    const finish = () => {
      es.close();
      setRunning(false);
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

  return (
    <div>
      <form onSubmit={onGenerate}>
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
          {running ? "Planning…" : "Make a plan"}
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
          {done && (
            <p>
              {/* done.steps = model calls; the list above also has the tools code ran itself */}
              Done: {done.outcome} · {done.steps} model steps ·{" "}
              {done.input_tokens + done.output_tokens} tokens · {(done.latency_ms / 1000).toFixed(1)} s
            </p>
          )}
        </section>
      )}

      {plan && (
        <section>
          <h2>Current plan</h2>
          <p>
            {plan.handle} · {plan.summary} · {plan.saved ? "saved" : `guest plan, expires ${plan.expires_at}`}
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
        </section>
      )}
    </div>
  );
}

function message(err: unknown): string {
  return err instanceof ApiError ? err.body.message : "could not reach the server";
}
