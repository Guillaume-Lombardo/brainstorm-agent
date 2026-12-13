/**
 * Keeps inline code as written while rules rewrite the template words around it, as the backend
 * exports do (`services/inline_code.py`). Separators inside code spans are replaced by private-use
 * characters, given back afterwards; private-use characters the text already held are escaped
 * first, so only the replaced separators come back as separators.
 */

const SEPARATORS = ":|?;";
const ESCAPE = "\ue000";
const GUARDS = [...SEPARATORS].map((_, index) => String.fromCharCode(0xe001 + index));
const KEPT = Array.from({ length: GUARDS.length + 1 }, (_, index) =>
  String.fromCharCode(0xe010 + index),
);
const FENCE = /^ {0,3}(`{3,}|~{3,})/;
/** A line opening a block of its own: a code span never runs across it. */
const BLOCK_START = /^\s*(#{1,6}\s|[-*+]\s|\d+[.)]\s)/;
/** The delimiter row under a table's header: each row of the table is a block of its own. */
const DELIMITER = /^ {0,3}\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;
const PUNCTUATION = /[!-/:-@[-`{-~]/;

/** Start and end of each code span's content in one block, as CommonMark reads them. */
export function codeSpans(text: string): [number, number][] {
  const spans: [number, number][] = [];
  let index = 0;
  while (index < text.length) {
    if (text[index] === "\\" && PUNCTUATION.test(text[index + 1] ?? "")) {
      index += 2;
      continue;
    }
    if (text[index] !== "`") {
      index += 1;
      continue;
    }
    const opened = index;
    while (text[index] === "`") index += 1;
    const run = index - opened;
    let closing = index;
    while (closing < text.length) {
      if (text[closing] !== "`") {
        closing += 1;
        continue;
      }
      const start = closing;
      while (text[closing] === "`") closing += 1;
      if (closing - start === run) {
        spans.push([index, start]);
        index = closing;
        break;
      }
    }
  }
  return spans;
}

function guardBlock(text: string): string {
  let guarded = "";
  let last = 0;
  for (const [start, end] of codeSpans(text)) {
    guarded +=
      text.slice(last, start) +
      [...text.slice(start, end)]
        .map((char) => (SEPARATORS.includes(char) ? GUARDS[SEPARATORS.indexOf(char)] : char))
        .join("");
    last = end;
  }
  return guarded + text.slice(last);
}

/** Guards the separators of every inline code span; fenced blocks stay as they are. Keeps lines. */
export function guardCode(markdown: string): string {
  const escaped = markdown.replace(
    /[\ue000-\ue004]/g,
    (char) => ESCAPE + KEPT[char.charCodeAt(0) - 0xe000],
  );
  const lines: string[] = [];
  const block: string[] = [];
  let fence = "";
  const flush = () => {
    if (block.length > 0) {
      lines.push(...guardBlock(block.join("\n")).split("\n"));
      block.length = 0;
    }
  };
  const source = escaped.split("\n");
  let table = false;
  source.forEach((line, index) => {
    const marker = FENCE.exec(line)?.[1];
    if (fence || marker) {
      flush();
      table = false;
      if (fence && marker?.startsWith(fence) && line.trim() === marker) {
        fence = "";
      } else if (!fence) {
        fence = marker ?? "";
      }
      lines.push(line);
      return;
    }
    // A line with a pipe is a table row only under a header followed by its delimiter row.
    const next = source[index + 1] ?? "";
    table = line.includes("|") && (table || (next.includes("|") && DELIMITER.test(next)));
    if (!line.trim() || table || BLOCK_START.test(line)) flush();
    block.push(line);
    if (table) flush();
  });
  flush();
  return lines.join("\n");
}

/** Gives back what `guardCode` replaced: the code separators, then the escaped characters. */
export function restoreCode(text: string): string {
  return text
    .replace(/[\ue001-\ue004]/g, (char) => SEPARATORS[GUARDS.indexOf(char)])
    .replace(/\ue000([\ue010-\ue014])/g, (_, kept: string) =>
      String.fromCharCode(0xe000 + KEPT.indexOf(kept)),
    );
}
