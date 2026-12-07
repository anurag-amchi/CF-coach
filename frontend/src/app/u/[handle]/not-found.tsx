// /u/<something that can't be a Codeforces username> (the API says 422: too short, too
// long, or characters CF never allows). The page calls notFound() inside its streamed part:
// the status stays 200 (the shell already went out, #103) but Next adds
// <meta name="robots" content="noindex">, so search engines skip it.
import { HandleForm } from "@/app/handle-form";

export default function HandleNotFound() {
  return (
    // Its own <main>: this replaces the whole page, wrapper and all.
    <main className="mx-auto w-full max-w-5xl px-4 py-10">
      <h1 className="text-2xl font-semibold">That isn&apos;t a Codeforces username</h1>
      <p className="mt-2 mb-4 text-muted">
        Usernames are 3 to 24 letters, digits, underscores, dots or hyphens. Try another:
      </p>
      <HandleForm button="Show profile" />
    </main>
  );
}
