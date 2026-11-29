// Plan page, /plan?handle=<h> (#80; layout A, spec §8). The server part only reads
// ?handle=; everything else (the run, its live steps, the buttons) happens in the browser,
// in PlanScreen.
import { Suspense } from "react";
import { PlanScreen } from "./plan-screen";

export default function PlanPage({ searchParams }: PageProps<"/plan">) {
  return (
    <main className="mx-auto w-full max-w-5xl px-4 py-10">
      {/* searchParams is request data: with Cache Components it must be read in Suspense */}
      <Suspense fallback={<p className="text-muted">Loading…</p>}>
        {searchParams.then(({ handle }) => (
          <PlanScreen initialHandle={typeof handle === "string" ? handle : ""} />
        ))}
      </Suspense>
    </main>
  );
}
