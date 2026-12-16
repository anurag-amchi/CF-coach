// Every /api/* request from the browser goes on to FastAPI from here (#51, #115).
// It used to be a rewrite in next.config.ts. That rewrite can't add request headers, and
// the API needs one: the visitor's IP for the guest cap (see lib/forward-headers.ts).
// NextResponse.rewrite only names the target: Vercel's network does the forwarding, so
// the response (the SSE stream included) goes back to the browser as it arrives.
import { NextResponse, type NextRequest } from "next/server";
import { API_URL } from "@/lib/api";
import { apiRequestHeaders } from "@/lib/forward-headers";

export function proxy(request: NextRequest) {
  const target = new URL(request.nextUrl.pathname + request.nextUrl.search, API_URL);
  return NextResponse.rewrite(target, {
    request: { headers: apiRequestHeaders(request.headers, process.env.PROXY_SECRET) },
  });
}

export const config = { matcher: "/api/:path*" };
