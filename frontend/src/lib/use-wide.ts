"use client";
// true at Tailwind's sm breakpoint (640 px) and up. For layouts CSS alone can't switch
// (the profile chart, the plan page's folded terminal). The server can't know the width,
// so it renders the wide layout and a phone switches right after hydration.
import { useSyncExternalStore } from "react";

const WIDE = "(min-width: 640px)";

function subscribe(onChange: () => void) {
  const m = window.matchMedia(WIDE);
  m.addEventListener("change", onChange);
  return () => m.removeEventListener("change", onChange);
}

export function useWide(): boolean {
  return useSyncExternalStore(subscribe, () => window.matchMedia(WIDE).matches, () => true);
}
