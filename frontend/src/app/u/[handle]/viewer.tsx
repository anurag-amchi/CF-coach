"use client";
// Who is looking at this profile: a guest, or an account (with or without a linked
// handle). The page itself is rendered on the server the same for everyone (spec §5); the
// parts that depend on the visitor ask once from the browser, which carries the session
// cookie. One /api/me call per page view (~17 ms, #83), shared through a context.
import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { getMe, type Me } from "@/lib/api";

export type Viewer = { kind: "loading" } | { kind: "guest" } | { kind: "account"; me: Me };

const ViewerContext = createContext<Viewer>({ kind: "loading" });

export function ViewerProvider({ children }: { children: ReactNode }) {
  const [viewer, setViewer] = useState<Viewer>({ kind: "loading" });
  useEffect(() => {
    getMe()
      .then((me) => setViewer({ kind: "account", me }))
      // 401 = not signed in. Anything else: treat as a guest, the page works the same.
      .catch(() => setViewer({ kind: "guest" }));
  }, []);
  return <ViewerContext.Provider value={viewer}>{children}</ViewerContext.Provider>;
}

export function useViewer(): Viewer {
  return useContext(ViewerContext);
}

// Handles are case-insensitive everywhere (#59): /u/titancoder1258 is TitanCoder1258.
export function sameHandle(a: string, b: string): boolean {
  return a.toLowerCase() === b.toLowerCase();
}
