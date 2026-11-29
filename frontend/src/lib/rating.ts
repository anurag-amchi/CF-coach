// Codeforces ratings -> CF's title and the site's colour for it (decision #84: handles and
// problem ids in rating colours). The colours are CSS tokens in globals.css, tuned for the
// dark page; the bands are Codeforces' own.

type Band = { below: number; title: string; colour: string };

// Ordered: the first band whose `below` is above the rating wins.
const BANDS: Band[] = [
  { below: 1200, title: "Newbie", colour: "var(--cf-newbie)" },
  { below: 1400, title: "Pupil", colour: "var(--cf-pupil)" },
  { below: 1600, title: "Specialist", colour: "var(--cf-specialist)" },
  { below: 1900, title: "Expert", colour: "var(--cf-expert)" },
  { below: 2100, title: "Candidate Master", colour: "var(--cf-candidate-master)" },
  { below: 2300, title: "Master", colour: "var(--cf-master)" },
  { below: 2400, title: "International Master", colour: "var(--cf-master)" },
  { below: 2600, title: "Grandmaster", colour: "var(--cf-grandmaster)" },
  { below: 3000, title: "International Grandmaster", colour: "var(--cf-grandmaster)" },
  { below: Infinity, title: "Legendary Grandmaster", colour: "var(--cf-grandmaster)" },
];

function band(rating: number): Band {
  return BANDS.find((b) => rating < b.below) ?? BANDS[BANDS.length - 1];
}

// null = unrated (never in a rated contest): grey, like CF shows it.
export function ratingColor(rating: number | null | undefined): string {
  return rating == null ? "var(--cf-newbie)" : band(rating).colour;
}

export function ratingTitle(rating: number | null | undefined): string {
  return rating == null ? "Unrated" : band(rating).title;
}
