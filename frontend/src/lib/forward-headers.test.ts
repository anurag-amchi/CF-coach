// The headers the Vercel proxy adds for the API's guest cap (#115). `npm test`.
import { test } from "node:test";
import assert from "node:assert/strict";
import {
  apiRequestHeaders,
  CLIENT_IP_HEADER,
  PROXY_SECRET_HEADER,
  visitorIp,
} from "./forward-headers.ts";

test("the visitor IP is Vercel's x-real-ip, else the first x-forwarded-for entry", () => {
  assert.equal(visitorIp(new Headers({ "x-real-ip": "203.0.113.7" })), "203.0.113.7");
  assert.equal(visitorIp(new Headers({ "x-forwarded-for": "203.0.113.7, 10.0.0.1" })), "203.0.113.7");
  assert.equal(visitorIp(new Headers()), null);
});

test("with a secret, the IP and the secret go to the API, the cookies too", () => {
  const out = apiRequestHeaders(
    new Headers({ "x-real-ip": "203.0.113.7", cookie: "cfc_guest=abc" }),
    "s3cret",
  );
  assert.equal(out.get(CLIENT_IP_HEADER), "203.0.113.7");
  assert.equal(out.get(PROXY_SECRET_HEADER), "s3cret");
  assert.equal(out.get("cookie"), "cfc_guest=abc");
});

test("headers the browser typed itself never reach the API", () => {
  const typed = new Headers({
    "x-real-ip": "203.0.113.7",
    [CLIENT_IP_HEADER]: "6.6.6.6",
    [PROXY_SECRET_HEADER]: "guess",
  });
  assert.equal(apiRequestHeaders(typed, "s3cret").get(CLIENT_IP_HEADER), "203.0.113.7");
  const noSecret = apiRequestHeaders(typed, undefined);   // local dev: no secret set
  assert.equal(noSecret.get(CLIENT_IP_HEADER), null);
  assert.equal(noSecret.get(PROXY_SECRET_HEADER), null);
});
