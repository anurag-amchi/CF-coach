"use client";
// Under the plan button, for guests only: how many free plans are left today (#65: 1 per
// day). The profile is rendered on the server the same for everyone, so who is looking is
// asked from the browser, which carries the cookies. Accounts get null and see nothing.
import Link from "next/link";
import { useEffect, useState } from "react";
import { getBudget } from "@/lib/api";

export function GuestNote() {
  const [left, setLeft] = useState<number | null>(null);
  useEffect(() => {
    getBudget()
      .then((b) => setLeft(b.guest_plans_left))
      .catch(() => {}); // the note is extra: no note beats a broken box
  }, []);

  if (left === null) return null;
  if (left > 0) return <p className="text-sm text-muted">1 free plan per day without an account</p>;
  return (
    <p className="text-sm text-muted">
      Today&apos;s free plan is used.{" "}
      <Link href="/signin" className="text-accent hover:underline">
        Sign in to make more
      </Link>
    </p>
  );
}
