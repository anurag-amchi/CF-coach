"use client";
// Sign in / create account / Google / forgot password (spec §7, #81).
//
// Every way in ends the same: Firebase signs the user in -> user.getIdToken() -> our
// POST /api/auth/session sets the httpOnly session cookie -> Firebase signs out again
// (the cookie is the session from now on; see lib/firebase.ts). Then: no Codeforces
// username linked yet -> the one "Which username is yours?" step; else its profile.
import { useState } from "react";
import { useRouter } from "next/navigation";
import {
  GoogleAuthProvider,
  createUserWithEmailAndPassword,
  sendEmailVerification,
  sendPasswordResetEmail,
  signInWithEmailAndPassword,
  signInWithPopup,
  signOut,
  type User,
} from "firebase/auth";
import { ApiError, createSession } from "@/lib/api";
import { firebaseAuth, firebaseMessage } from "@/lib/firebase";
import { LinkHandle } from "./link-handle";

type Mode = "signin" | "create";

export function SignInForm() {
  const router = useRouter();
  const [mode, setMode] = useState<Mode>("signin");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Set when the API said "verify your email first": the Firebase user is kept signed in
  // (in memory) only so the "send the link again" button can use it.
  const [unverified, setUnverified] = useState<User | null>(null);
  const [needsHandle, setNeedsHandle] = useState(false); // signed in, no username linked

  // Wraps every button: one action at a time, messages cleared first.
  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await action();
    } catch (err) {
      setError(err instanceof ApiError ? err.body.message : firebaseMessage(err));
    }
    setBusy(false);
  }

  // The common last step of every sign-in.
  async function finish(user: User) {
    let handle: string | null;
    try {
      // Also claims a guest plan made in this browser, which can link its handle (#66).
      handle = (await createSession(await user.getIdToken())).handle;
    } catch (err) {
      if (err instanceof ApiError && err.body.code === "email_not_verified") {
        setUnverified(user);
        throw err;
      }
      await signOut(firebaseAuth());
      throw err;
    }
    await signOut(firebaseAuth());
    if (handle === null) setNeedsHandle(true);
    else router.push(`/u/${encodeURIComponent(handle)}`);
  }

  const signIn = () =>
    run(async () => {
      const cred = await signInWithEmailAndPassword(firebaseAuth(), email, password);
      await finish(cred.user);
    });

  // A new password account must verify its email before the API gives it a session.
  const createAccount = () =>
    run(async () => {
      const cred = await createUserWithEmailAndPassword(firebaseAuth(), email, password);
      await sendEmailVerification(cred.user);
      await signOut(firebaseAuth());
      setMode("signin");
      setNotice(`We sent a link to ${email}. Open it, then sign in here.`);
    });

  // Google accounts arrive verified, so no email step.
  const google = () =>
    run(async () => {
      const cred = await signInWithPopup(firebaseAuth(), new GoogleAuthProvider());
      await finish(cred.user);
    });

  const resetPassword = () =>
    run(async () => {
      if (!email) throw new Error("type your email first, then press this again");
      await sendPasswordResetEmail(firebaseAuth(), email);
      setNotice(`If ${email} has an account, a reset link is on its way.`);
    });

  const resendLink = () =>
    run(async () => {
      if (!unverified) return;
      await sendEmailVerification(unverified);
      await signOut(firebaseAuth());
      setUnverified(null);
      setNotice(`Sent again to ${email}. Open it, then sign in.`);
    });

  if (needsHandle) return <LinkHandle />;

  const input =
    "w-full rounded-md border border-line bg-panel px-3 py-2 text-sm text-ink placeholder:text-dim";
  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold">{mode === "signin" ? "Sign in" : "Create an account"}</h1>
        <p className="mt-2 text-sm text-muted">
          Sign in to keep your plans, adjust them, and ask the coach questions.
        </p>
      </div>

      <button
        type="button"
        onClick={google}
        disabled={busy}
        className="w-full rounded-md border border-line bg-panel px-4 py-2.5 text-sm font-semibold text-ink hover:border-muted disabled:opacity-60"
      >
        Continue with Google
      </button>

      <div className="flex items-center gap-3 text-xs text-dim" aria-hidden>
        <span className="h-px flex-1 bg-line" /> or with email <span className="h-px flex-1 bg-line" />
      </div>

      <form
        className="space-y-3"
        onSubmit={(e) => {
          e.preventDefault(); // Enter = the form's one action
          if (mode === "signin") signIn();
          else createAccount();
        }}
      >
        {/* The switch: one form, two jobs. */}
        <div className="flex rounded-md border border-line p-0.5 text-sm" role="group" aria-label="Sign in or create an account">
          {(["signin", "create"] as const).map((m) => (
            <button
              key={m}
              type="button"
              onClick={() => {
                setMode(m);
                setError(null);
              }}
              aria-pressed={mode === m}
              className={`flex-1 rounded px-3 py-1.5 ${mode === m ? "bg-line font-semibold text-ink" : "text-muted hover:text-ink"}`}
            >
              {m === "signin" ? "Sign in" : "Create account"}
            </button>
          ))}
        </div>
        <label htmlFor="email" className="sr-only">
          Email
        </label>
        <input
          id="email"
          type="email"
          autoComplete="email"
          placeholder="Email"
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          required
          className={input}
        />
        <label htmlFor="password" className="sr-only">
          Password
        </label>
        <input
          id="password"
          type="password"
          autoComplete={mode === "signin" ? "current-password" : "new-password"}
          placeholder={mode === "signin" ? "Password" : "Password (6+ characters)"}
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          required
          minLength={6}
          className={input}
        />
        <button
          type="submit"
          disabled={busy}
          className="w-full rounded-md bg-go px-4 py-2.5 text-sm font-semibold text-white hover:bg-go-hover disabled:opacity-60"
        >
          {mode === "signin" ? "Sign in" : "Create account"}
        </button>
        {mode === "signin" && (
          <button type="button" onClick={resetPassword} disabled={busy} className="text-xs text-muted hover:text-ink">
            Forgot password?
          </button>
        )}
      </form>

      {notice && (
        <p role="status" className="text-sm text-accent">
          {notice}
        </p>
      )}
      {error && (
        <p role="alert" className="text-sm text-fail">
          {error}
        </p>
      )}
      {unverified && (
        <button
          type="button"
          onClick={resendLink}
          disabled={busy}
          className="rounded-md border border-line px-4 py-2 text-sm text-ink hover:bg-panel"
        >
          Send the link again
        </button>
      )}
    </div>
  );
}
