// Sign-in page (spec §7, #81). The account is private; the profile (/u/<handle>) is public.
import { SignInForm } from "./signin-form";

export default function SignInPage() {
  return (
    <main className="mx-auto w-full max-w-sm px-4 py-16">
      <SignInForm />
    </main>
  );
}
