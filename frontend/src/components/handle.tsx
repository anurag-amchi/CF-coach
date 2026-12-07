// A Codeforces handle in its rating colour, monospace (it's data, #84). The title shows the
// CF title on hover, so the colour never carries the meaning alone.
import { ratingColor, ratingTitle } from "@/lib/rating";

export function Handle({
  name,
  rating,
  className = "",
}: {
  name: string;
  rating: number | null | undefined;
  className?: string;
}) {
  return (
    <span
      className={`font-mono font-semibold ${className}`}
      style={{ color: ratingColor(rating) }}
      title={ratingTitle(rating)}
    >
      {name}
    </span>
  );
}
