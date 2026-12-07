// The coach's answers arrive as a little markdown ("**geometry**", "- a list"). This shows
// that small part of it and everything else as plain text (spec §11.2). It builds React
// elements, never an HTML string, so nothing in an answer can become markup or a script:
// no dangerouslySetInnerHTML anywhere.
//   **bold**                 -> <strong>
//   lines starting "- " / "* " -> one <ul>;  "1. " -> one <ol>
//   blank line               -> new paragraph; a single line break -> <br>
import type { ReactNode } from "react";

type Block =
  | { kind: "p"; lines: string[] }
  | { kind: "ul"; items: string[] }
  | { kind: "ol"; items: string[] };

const BULLET = /^\s*[-*]\s+(.*)$/;
const NUMBERED = /^\s*\d+[.)]\s+(.*)$/;

function blocks(text: string): Block[] {
  const out: Block[] = [];
  for (const raw of text.replace(/\r\n?/g, "\n").split("\n")) {
    const last = out[out.length - 1];
    const bullet = raw.match(BULLET);
    const numbered = raw.match(NUMBERED);
    if (bullet) {
      if (last?.kind === "ul") last.items.push(bullet[1]);
      else out.push({ kind: "ul", items: [bullet[1]] });
    } else if (numbered) {
      if (last?.kind === "ol") last.items.push(numbered[1]);
      else out.push({ kind: "ol", items: [numbered[1]] });
    } else if (raw.trim() === "") {
      out.push({ kind: "p", lines: [] }); // ends the current block; empty ones are dropped
    } else if (last?.kind === "p") {
      last.lines.push(raw);
    } else {
      out.push({ kind: "p", lines: [raw] });
    }
  }
  return out.filter((b) => (b.kind === "p" ? b.lines.length > 0 : true));
}

// "a **b** c" -> ["a ", <strong>b</strong>, " c"]. An unmatched "**" stays as text.
function inline(line: string): ReactNode[] {
  return line.split(/\*\*(.+?)\*\*/g).map((part, i) => (i % 2 === 1 ? <strong key={i}>{part}</strong> : part));
}

export function renderAnswer(text: string): ReactNode {
  return blocks(text).map((b, i) => {
    if (b.kind === "ul" || b.kind === "ol") {
      const List = b.kind;
      return (
        <List key={i} className={`my-2 space-y-1 pl-5 ${b.kind === "ul" ? "list-disc" : "list-decimal"}`}>
          {b.items.map((item, j) => (
            <li key={j}>{inline(item)}</li>
          ))}
        </List>
      );
    }
    return (
      <p key={i} className="my-2">
        {b.lines.map((line, j) => (
          <span key={j}>
            {j > 0 && <br />}
            {inline(line)}
          </span>
        ))}
      </p>
    );
  });
}
