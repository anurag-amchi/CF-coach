import type { Metadata } from "next";
import { Geist, Geist_Mono } from "next/font/google";
import Link from "next/link";
import "./globals.css";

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

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html
      lang="en"
      className={`${geistSans.variable} ${geistMono.variable} h-full antialiased`}
    >
      <body className="min-h-full flex flex-col">
        {/* Bare navigation until the design pass (#79). */}
        <nav className="p-4 pb-0">
          <Link href="/" className="underline">Home</Link> ·{" "}
          <Link href="/plan" className="underline">Plan</Link> ·{" "}
          <Link href="/me" className="underline">Account</Link>
        </nav>
        {children}
      </body>
    </html>
  );
}
