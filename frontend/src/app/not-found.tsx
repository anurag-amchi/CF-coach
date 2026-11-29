// Any URL with no page (a real 404: nothing streams first). Next's default 404 follows the
// OS colour scheme and ignores our dark-only <html> class, so the site has its own (#84).
import Link from "next/link";

export default function NotFound() {
  return (
    <main className="mx-auto w-full max-w-5xl px-4 py-16">
      <h1 className="text-2xl font-semibold">There&apos;s no page here</h1>
      <p className="mt-3 text-muted">
        <Link href="/" className="text-accent hover:underline">
          Go to the start page
        </Link>{" "}
        and type a Codeforces username.
      </p>
    </main>
  );
}
