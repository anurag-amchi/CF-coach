"use client";
// Sign in / create account / Google / forgot password (decision #81). Bare skeleton.
//
// Every way in ends the same: Firebase signs the user in -> user.getIdToken() -> our
// POST /api/auth/session sets the httpOnly session cookie -> Firebase signs out again
// (the cookie is the session from now on; see lib/firebase.ts).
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

export function SignInForm() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Set when the API said "verify your email first": the Firebase user is kept signed in
  // (in memory) only so the "send the link again" button can use it.
  const [unverified, setUnverified] = useState<User | null>(null);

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
    try {
      await createSession(await user.getIdToken());
    } catch (err) {
      if (err instanceof ApiError && err.body.code === "email_not_verified") {
        setUnverified(user);
        throw err;
      }
      await signOut(firebaseAuth());
      throw err;
    }
    await signOut(firebaseAuth());
    router.push("/me");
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
      if (!email) throw new Error("type your email first");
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

  return (
    <div>
      <form
        onSubmit={(e) => {
          e.preventDefault(); // Enter = sign in
          signIn();
        }}
      >
        <p>
          <label htmlFor="email">Email </label>
          <input
            id="email"
            type="email"
            autoComplete="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            required
            className="border"
          />
        </p>
        <p>
          <label htmlFor="password">Password </label>
          <input
            id="password"
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
            minLength={6}
            className="border"
          />
        </p>
        <button type="submit" disabled={busy} className="mr-1 border px-2">
          Sign in
        </button>
        <button type="button" onClick={createAccount} disabled={busy} className="mr-1 border px-2">
          Create account
        </button>
        <button type="button" onClick={resetPassword} disabled={busy} className="border px-2">
          Forgot password
        </button>
      </form>
      <p>
        <button type="button" onClick={google} disabled={busy} className="border px-2">
          Continue with Google
        </button>
      </p>
      {notice && <p role="status">{notice}</p>}
      {error && <p role="alert">Error: {error}</p>}
      {unverified && (
        <button type="button" onClick={resendLink} disabled={busy} className="border px-2">
          Send the link again
        </button>
      )}
    </div>
  );
}
