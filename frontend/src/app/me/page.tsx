// Account page (spec §7, #81): the sign-in side; the profile (/u/<handle>) is the public one.
import { Account } from "./account";

export default function MePage() {
  return (
    <main className="mx-auto w-full max-w-5xl px-4 py-10">
      <h1 className="mb-6 text-2xl font-semibold">Account</h1>
      <Account />
    </main>
  );
}
