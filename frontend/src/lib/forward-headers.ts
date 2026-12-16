// What the Vercel proxy (src/proxy.ts) sends to FastAPI with each /api/* request (#115).
// FastAPI's guest cap counts plans per visitor IP. Behind Vercel the API only sees Vercel's
// machines, so the proxy names the visitor's IP itself, with a shared secret to prove the
// header came from us (guest.vouched_ip in the API checks both).
// Plain TypeScript with no imports, so `npm test` runs it with Node alone.

export const CLIENT_IP_HEADER = "x-cfc-client-ip";
export const PROXY_SECRET_HEADER = "x-cfc-proxy-secret";

// The visitor's IP as Vercel's edge saw it. Vercel writes x-real-ip and x-forwarded-for
// itself and replaces whatever the visitor sent, so on Vercel these can't be faked.
export function visitorIp(incoming: Headers): string | null {
  const real = incoming.get("x-real-ip")?.trim();
  if (real) return real;
  const first = incoming.get("x-forwarded-for")?.split(",")[0]?.trim();
  return first || null;
}

// The request headers to send on: the browser's own (cookies included) plus ours.
// Any x-cfc-* header the browser sent is dropped first: only this code may set them.
// No secret (local dev) = no IP header either; the API then uses its own rules.
export function apiRequestHeaders(incoming: Headers, secret: string | undefined): Headers {
  const out = new Headers(incoming);
  out.delete(CLIENT_IP_HEADER);
  out.delete(PROXY_SECRET_HEADER);
  const ip = visitorIp(incoming);
  if (secret && ip) {
    out.set(CLIENT_IP_HEADER, ip);
    out.set(PROXY_SECRET_HEADER, secret);
  }
  return out;
}
