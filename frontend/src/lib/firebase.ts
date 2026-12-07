// Firebase in the browser: only for signing in (decision #81). Browser-only module.
//
// Firebase proves who the user is and hands us an ID token; our API turns that into its own
// httpOnly session cookie (POST /api/auth/session). After that the cookie is the session,
// so Firebase keeps nothing: in-memory persistence = no Firebase login saved in
// localStorage/IndexedDB, nothing for an injected script to read, and a reload starts
// signed out on Firebase's side (but still signed in to our API through the cookie).
import { getApp, getApps, initializeApp } from "firebase/app";
import {
  browserPopupRedirectResolver,
  inMemoryPersistence,
  initializeAuth,
  type Auth,
} from "firebase/auth";

// Public values from .env.local (copied into the bundle at build time).
const config = {
  apiKey: process.env.NEXT_PUBLIC_FIREBASE_API_KEY,
  authDomain: process.env.NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN,
  projectId: process.env.NEXT_PUBLIC_FIREBASE_PROJECT_ID,
  appId: process.env.NEXT_PUBLIC_FIREBASE_APP_ID,
};

let auth: Auth | null = null;

// Created on first use, once per page load (hot reload in dev would otherwise make a second
// app and throw "already exists").
export function firebaseAuth(): Auth {
  if (auth) return auth;
  const app = getApps().length ? getApp() : initializeApp(config);
  auth = initializeAuth(app, {
    persistence: inMemoryPersistence,
    popupRedirectResolver: browserPopupRedirectResolver, // needed for the Google popup
  });
  return auth;
}

// Firebase's error codes -> one plain sentence. Anything else shows Firebase's own message.
const MESSAGES: Record<string, string> = {
  "auth/invalid-credential": "wrong email or password",
  "auth/invalid-email": "that email address isn't valid",
  "auth/email-already-in-use": "an account with this email already exists; sign in instead",
  "auth/weak-password": "the password needs at least 6 characters",
  "auth/too-many-requests": "too many tries; wait a minute and try again",
  "auth/popup-blocked": "the browser blocked the Google window; allow pop-ups and retry",
};

export function firebaseMessage(err: unknown): string {
  const code = (err as { code?: string })?.code;
  if (code && MESSAGES[code]) return MESSAGES[code];
  return err instanceof Error ? err.message : "sign-in failed";
}
