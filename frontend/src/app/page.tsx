// Start page (slice 3d, decision #79): enter a handle, sync it, land on its profile.
// Bare skeleton: the design pass comes after every screen works.
import { HandleForm } from "./handle-form";

export default function Home() {
  return (
    <main className="p-4">
      <h1>CF Coach</h1>
      <p>
        Enter your Codeforces handle. We fetch your submissions, measure your skill per tag,
        and show your profile.
      </p>
      <HandleForm />
    </main>
  );
}
