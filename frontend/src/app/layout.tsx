import type { Metadata, Viewport } from "next";
import { Geist, Geist_Mono } from "next/font/google";
import Link from "next/link";
import "./globals.css";

// Geist for sentences, Geist Mono for data only (handles, problem ids, numbers): #84.
const geistSans = Geist({
  variable: "--font-geist-sans",
  subsets: ["latin"],
});

const geistMono = Geist_Mono({
  variable: "--font-geist-mono",
  subsets: ["latin"],
});

export const metadata: Metadata = {
  title: "CF Coach",
  description: "An agentic practice coach for Codeforces",
};

export const viewport: Viewport = {
  themeColor: "#0f141a", // the page colour: phone browsers tint their bars with it
};

// Where "How it's built" points (#84: ARCHITECTURE.md in the repo, written by Anurag).
const REPO_URL = process.env.NEXT_PUBLIC_REPO_URL ?? "https://github.com/anurag-amchi/CF-coach";

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html
      lang="en"
      // `dark`: the site is dark only (#84); the pages' dark: classes key off this class
      className={`dark ${geistSans.variable} ${geistMono.variable} h-full antialiased`}
    >
      <body className="flex min-h-full flex-col bg-page text-ink">
        <header className="border-b border-line">
          <nav className="mx-auto flex w-full max-w-5xl items-center gap-5 px-4 py-3 text-sm">
            <Link href="/" className="mr-auto font-semibold text-ink">
              <span className="font-mono text-accent" aria-hidden>
                &gt;_
              </span>{" "}
              CF Coach
            </Link>
            <Link href="/plan" className="text-muted hover:text-ink">
              Plan
            </Link>
            <Link href="/me" className="text-muted hover:text-ink">
              Account
            </Link>
          </nav>
        </header>
        <div className="flex-1">{children}</div>
        <footer className="border-t border-line">
          <div className="mx-auto flex w-full max-w-5xl flex-wrap gap-x-5 gap-y-1 px-4 py-4 text-sm text-muted">
            <a href={`${REPO_URL}/blob/main/ARCHITECTURE.md`} className="hover:text-ink">
              How it&apos;s built →
            </a>
            <a href={REPO_URL} className="hover:text-ink">
              Source on GitHub
            </a>
          </div>
        </footer>
      </body>
    </html>
  );
}
