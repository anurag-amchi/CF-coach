// Plan page, /plan?handle=<h> (slice 5/6 frontend, decision #80). Bare skeleton.
// The server part only reads ?handle=; everything else (the run, its live steps, the
// buttons) happens in the browser, in PlanScreen.
import { Suspense } from "react";
import { PlanScreen } from "./plan-screen";

export default function PlanPage({ searchParams }: PageProps<"/plan">) {
  return (
    <main className="p-4">
      <h1>Weekly plan</h1>
      {/* searchParams is request data: with Cache Components it must be read in Suspense */}
      <Suspense fallback={<p>Loading…</p>}>
        {searchParams.then(({ handle }) => (
          <PlanScreen initialHandle={typeof handle === "string" ? handle : ""} />
        ))}
      </Suspense>
    </main>
  );
}
