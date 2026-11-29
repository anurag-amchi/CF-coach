// Landing page (spec §4, #84). Explain in two lines, take a username, offer the showcase
// handles, and show the AI coach at work (a recorded run, playing once). The username box
// only opens /u/<handle>; the profile page syncs and waits (§6).
import { HandleForm } from "./handle-form";
import { RecordedRun, TryOne } from "./landing-demo";

const REPO_URL = process.env.NEXT_PUBLIC_REPO_URL ?? "https://github.com/anurag-amchi/CF-coach";

export default function Home() {
  return (
    <main className="mx-auto grid w-full max-w-5xl gap-12 px-4 py-16 lg:grid-cols-[minmax(0,1fr)_24rem] lg:py-24">
      <div className="min-w-0 space-y-6">
        <h1 className="text-4xl font-semibold leading-tight tracking-tight sm:text-5xl">
          Find your weak topics. Practise them in a week.
        </h1>
        <p className="max-w-xl text-lg text-muted">
          Type any Codeforces username. An AI coach reads its history and picks a week of problems
          that climbs from easy to hard.
        </p>
        <HandleForm button="Go" />
        <TryOne />
        <p className="text-sm">
          <a href={`${REPO_URL}/blob/main/ARCHITECTURE.md`} className="text-accent hover:underline">
            How it&apos;s built →
          </a>
        </p>
      </div>
      {/* Right on wide screens, below on phones (§10). */}
      <RecordedRun />
    </main>
  );
}
