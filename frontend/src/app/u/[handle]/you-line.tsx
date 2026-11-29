"use client";
// The parts of the profile that depend on who is looking (spec §5, "This is you" line).
//   YouLine    under the header: "This is you · this week's plan: 2 of 5 solved",
//              "This is you · no plan yet", or "Is this you?" for an account with no handle.
//   PlanAction the plan box's button; signed in on someone else's profile, a note instead
//              (POST /api/runs takes only the account's own handle: it would 422).
// Guests see exactly what the server rendered: no line, the button.
import Link from "next/link";
import { useEffect, useState } from "react";
import { ApiError, getCurrentPlan, type Plan } from "@/lib/api";
import { GuestNote } from "./guest-note";
import { sameHandle, useViewer } from "./viewer";

const link = "text-accent hover:underline";

export function YouLine({ handle }: { handle: string }) {
  const viewer = useViewer();
  if (viewer.kind !== "account") return null;
  const mine = viewer.me.handle;
  if (mine === null) {
    return (
      <Line>
        Is this you?{" "}
        <Link href="/me" className={link}>
          Link it in Account →
        </Link>
      </Line>
    );
  }
  if (!sameHandle(mine, handle)) return null; // the plan box says it instead
  return <OwnPlan handle={handle} />;
}

// undefined = still loading, null = no plan (404, or a plan for another handle).
function OwnPlan({ handle }: { handle: string }) {
  const [plan, setPlan] = useState<Plan | null | undefined>(undefined);
  useEffect(() => {
    getCurrentPlan()
      .then((p) => setPlan(sameHandle(p.handle, handle) ? p : null))
      .catch((err) => {
        if (!(err instanceof ApiError && err.status === 404)) console.error("current plan:", err);
        setPlan(null);
      });
  }, [handle]);

  const planHref = `/plan?handle=${encodeURIComponent(handle)}`;
  return (
    <Line>
      <span className="font-semibold text-accent">This is you</span>
      {plan === null && (
        <>
          {" "}
          · no plan yet ·{" "}
          <Link href={planHref} className={link}>
            Make this week&apos;s plan →
          </Link>
        </>
      )}
      {plan && (
        <>
          {" "}
          · this week&apos;s plan: {plan.items.filter((i) => i.solved).length} of{" "}
          {plan.items.length} solved ·{" "}
          <Link href={planHref} className={link}>
            Open plan →
          </Link>
        </>
      )}
    </Line>
  );
}

function Line({ children }: { children: React.ReactNode }) {
  return <p className="mt-3 text-sm text-muted">{children}</p>;
}

export function PlanAction({ handle }: { handle: string }) {
  const viewer = useViewer();
  if (
    viewer.kind === "account" &&
    (viewer.me.handle === null || !sameHandle(viewer.me.handle, handle))
  ) {
    const mine = viewer.me.handle;
    return (
      <p className="text-sm text-muted">
        Plans are made for your own username →{" "}
        {mine === null ? (
          <Link href="/me" className={link}>
            link it in Account
          </Link>
        ) : (
          <Link href={`/u/${encodeURIComponent(mine)}`} className={`font-mono ${link}`}>
            {mine}
          </Link>
        )}
      </p>
    );
  }
  // Guests, your own profile, and while /api/me is on its way: the button.
  return (
    <>
      <Link
        href={`/plan?handle=${encodeURIComponent(handle)}`}
        className="rounded-md bg-go px-4 py-2 text-sm font-semibold text-white hover:bg-go-hover"
      >
        Make this week&apos;s plan
      </Link>
      {/* Accounts have no guest cap: skip the /api/budget call. */}
      {viewer.kind !== "account" && <GuestNote />}
    </>
  );
}
