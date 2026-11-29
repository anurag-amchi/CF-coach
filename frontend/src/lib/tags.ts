// Codeforces tags as words in a sentence. CF writes every tag in lower case; these few are
// written the way people write them. A copy of TAG_NAMES in analytics/insights.py (the
// cards' sentences use that one): keep the two the same.
const TAG_NAMES: Record<string, string> = {
  dp: "DP",
  dsu: "DSU",
  fft: "FFT",
  "2-sat": "2-SAT",
  "dfs and similar": "DFS and similar",
  "chinese remainder theorem": "Chinese remainder theorem",
};

export function tagName(tag: string): string {
  return TAG_NAMES[tag] ?? tag;
}

// ["a"] -> "a", ["a", "b"] -> "a and b", ["a", "b", "c"] -> "a, b and c"
export function joinWords(words: string[]): string {
  if (words.length <= 1) return words.join("");
  return `${words.slice(0, -1).join(", ")} and ${words[words.length - 1]}`;
}
