/**
 * Keeps inline code as written while rules rewrite the template words around it, as the backend
 * exports do (`services/inline_code.py`). Every character of a code span is moved to a private-use
 * plane (U+F0000 and up) while the rules run, so no rule matches inside code; characters the text
 * already held in that plane are escaped first. A span holding a bare name, as the template quotes
 * field names, stays readable: no rule rewrites a name alone.
 */

const ESCAPE = "\ue000";
const SHIFT = 0xf0000;
const LAST = 0xfffd;
const ESCAPED = /[\ue000\u{F0000}-\u{FFFFD}]/gu;
const RESTORED = /\ue000([\ue000\u{F0000}-\u{FFFFD}])|([\u{F0000}-\u{FFFFD}])/gu;
const NAME = /^[A-Za-z0-9_]+$/;
const CELL_PIPE = /(?<!\\)\|/;
/**
 * A fence may open a list item; a backtick fence has no backtick after it on its line: ```a```
 * is inline code (CommonMark).
 */
const FENCE = /^ {0,3}(?:(?:[-*+]|\d{1,9}[.)]) +)?(`{3,}(?=[^`]*$)|~{3,})/;
/** A line opening a block of its own: a code span never runs across it. */
const BLOCK_START = /^\s*(#{1,6}\s|[-*+]\s)/;
/** An ordered list item: it opens a block only where CommonMark lets it interrupt a paragraph. */
const ORDERED = /^\s*(\d+)[.)]\s/;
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

/** Moves the characters of a code span where no rule matches them; lines stay lines. */
function hidden(code: string): string {
  return [...code]
    .map((char) => {
      const point = char.codePointAt(0) ?? 0;
      return point <= LAST && char !== "\n" && char !== ESCAPE
        ? String.fromCodePoint(SHIFT + point)
        : char;
    })
    .join("");
}

function guardBlock(text: string): string {
  let guarded = "";
  let last = 0;
  for (const [start, end] of codeSpans(text)) {
    const code = text.slice(start, end);
    guarded += text.slice(last, start) + (NAME.test(code) ? code : hidden(code));
    last = end;
  }
  return guarded + text.slice(last);
}

/** Cells of a table row, as GitHub Flavored Markdown splits it. */
function cells(row: string): number {
  let inner = row.trim().replace(/^\|/, "");
  if (inner.endsWith("|") && !inner.endsWith("\\|")) {
    inner = inner.slice(0, -1);
  }
  return inner.split(CELL_PIPE).length;
}

/** Whether a line is the header of a table: its delimiter row follows, as wide. */
function startsTable(line: string, next: string): boolean {
  return (
    line.includes("|") && next.includes("|") && DELIMITER.test(next) && cells(line) === cells(next)
  );
}

/**
 * Whether a line starts a new block after the lines of the current one: a heading or a bullet item
 * always does; an ordered item when numbered 1, when no paragraph is open, or beside other items
 * of its list.
 */
function opensBlock(line: string, block: readonly string[]): boolean {
  if (!line.trim() || BLOCK_START.test(line)) {
    return true;
  }
  const ordered = ORDERED.exec(line);
  if (!ordered) {
    return false;
  }
  return (
    Number(ordered[1]) === 1 ||
    block.length === 0 ||
    !block[block.length - 1].trim() ||
    ORDERED.test(block[0])
  );
}

/**
 * The fenced block open, if any (its marker, the indent of the list item it opened in, 0 outside a
 * list, and how many quotes it opened in), the indent of the text of the list item open, 0 outside
 * a list, and what the line before was: text, blank (an indented code block may open) or indented
 * code.
 */
export type Fence = {
  block: { marker: string; indent: number; quote: number } | null;
  item: number;
  before: "text" | "blank" | "code";
};
export const NO_FENCE: Fence = { block: null, item: 0, before: "blank" };
const ITEM = /^ {0,3}(?:[-*+]|\d{1,9}[.)]) +/;
/** The quote markers opening a line, after its indent; a nested marker may be indented three spaces. */
const QUOTE = /^( *)(> ?(?: {0,3}> ?)*)/;

/**
 * Takes the quote markers off a line (at most `limit`, all when null), as CommonMark reads the
 * blocks inside a quote: the line, its indent kept, and how many markers were taken.
 */
function unquoted(line: string, item: number, limit: number | null): [string, number] {
  const found = QUOTE.exec(line);
  if (!found || found[1].length >= item + 4 || limit === 0) return [line, 0];
  const last = found[0].length;
  let end = found[1].length;
  let depth = 0;
  while (end < last && (limit === null || depth < limit)) {
    end += /^ */.exec(line.slice(end))?.[0].length ?? 0;
    end += line.startsWith("> ", end) ? 2 : 1;
    depth += 1;
  }
  return [found[1] + line.slice(end), depth];
}

/** Writes the indent and quote markers of a line (from `start`) in spaces and `>`: a tab moves to the next multiple of four, as in CommonMark. */
function expandedIndent(line: string, start = 0): string {
  const indent = /^[ \t>]*/.exec(line.slice(start))?.[0] ?? "";
  let written = "";
  for (const char of indent) {
    const column = start + written.length;
    written += char === "\t" ? " ".repeat((Math.floor(column / 4) + 1) * 4 - column) : char;
  }
  return line.slice(0, start) + written + line.slice(start + indent.length);
}

/**
 * Reads one line against the fenced block and the list item open before it: what is open after
 * the line, and whether the line is a fence or inside a block. A block opened in a list item
 * (`- ```yaml`, or a fence under its text) ends with the item: a line indented less than the
 * item's text closes it, as in CommonMark; one opened in a quote (`> ```yaml`, or `- > ```yaml` in a list item) ends with the quote. Elsewhere only
 * its closing fence ends a block. After a
 * blank line, a line indented four spaces past the item's text is indented code.
 */
export function fenced(text: string, { block: opened, item, before }: Fence): [Fence, boolean] {
  // A block opened in a quote takes as many markers off its lines; one opened outside, none.
  let [line, depth] = unquoted(expandedIndent(text), item, opened ? opened.quote : null);
  const lead = line.length - line.replace(/^ +/, "").length;
  // The quote the block opened in ended: the block with it.
  const block = opened && depth >= opened.quote ? opened : null;
  let open = item;
  if (block) {
    if (!line.trim() || lead >= block.indent) {
      // A fence in a list item is indented from the item's text.
      const found = FENCE.exec(line.slice(block.indent));
      const closes =
        found !== null && found[1].startsWith(block.marker) && line.trim() === found[1];
      return [{ block: closes ? null : block, item, before: "text" }, true];
    }
    // Indented less than the item's text: the item ends, and the block with it.
    open = 0;
  }
  if (!line.trim()) {
    return [
      { block: null, item: open, before: before === "code" ? "code" : "blank" },
      before === "code",
    ];
  }
  if (before !== "text" && lead >= open + 4) {
    return [{ block: null, item: open, before: "code" }, true];
  }
  const bullet = ITEM.exec(line);
  if (bullet) {
    open = bullet[0].length;
    // A quote may open the item's text (`- > ```yaml`): its blocks are read past its markers.
    const [rest, more] = unquoted(expandedIndent(line, open).slice(open), 0, null);
    line = line.slice(0, open) + rest;
    depth += more;
  } else if (line.trim() && lead < open) {
    open = 0;
  }
  const shift = open > 0 && lead >= open ? open : 0;
  const found = FENCE.exec(line.slice(shift));
  if (!found) {
    return [{ block: null, item: open, before: "text" }, false];
  }
  // In a list item the block lasts while lines keep the indent of the item's text.
  const inItem = open > 0 && shift + found[0].length - found[1].length >= open;
  return [
    {
      block: { marker: found[1], indent: inItem ? open : 0, quote: depth },
      item: open,
      before: "text",
    },
    true,
  ];
}

/** Hides every inline code span from the rules; fenced blocks stay as they are. Keeps lines. */
export function guardCode(markdown: string): string {
  const escaped = markdown.replace(ESCAPED, (char) => ESCAPE + char);
  const lines: string[] = [];
  const block: string[] = [];
  let fence = NO_FENCE;
  const flush = () => {
    if (block.length > 0) {
      lines.push(...guardBlock(block.join("\n")).split("\n"));
      block.length = 0;
    }
  };
  const source = escaped.split("\n");
  let table = false;
  source.forEach((line, index) => {
    const [open, code] = fenced(line, fence);
    fence = open;
    if (code) {
      flush();
      table = false;
      lines.push(line);
      return;
    }
    // A line with a pipe is a table row only under a header followed by its delimiter row.
    const next = source[index + 1] ?? "";
    table = line.includes("|") && (table || startsTable(line, next));
    if (table || opensBlock(line, block)) flush();
    block.push(line);
    if (table) flush();
  });
  flush();
  return lines.join("\n");
}

/** Gives back what `guardCode` hid: the code spans, then the escaped characters. */
export function restoreCode(text: string): string {
  return text.replace(
    RESTORED,
    (_, kept: string | undefined, moved: string | undefined) =>
      kept ?? String.fromCodePoint((moved?.codePointAt(0) ?? SHIFT) - SHIFT),
  );
}
