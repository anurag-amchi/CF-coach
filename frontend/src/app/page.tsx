// Start page (slice 3d, #79). It only opens /u/<handle>; the profile page syncs and waits
// (spec §6). The landing page (Task 14) replaces the words around the box.
import { HandleForm } from "./handle-form";

export default function Home() {
  return (
    <main className="mx-auto w-full max-w-5xl px-4 py-16">
      <h1 className="text-3xl font-semibold">CF Coach</h1>
      <p className="mt-3 mb-6 max-w-xl text-muted">
        Enter your Codeforces handle. We read your submissions, measure your skill per topic,
        and show your profile.
      </p>
      <HandleForm />
    </main>
  );
}
