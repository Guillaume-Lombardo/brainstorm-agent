import { describe, expect, it } from "vitest";

import { codeSpans, guardCode, restoreCode } from "./inline-code";

describe("codeSpans", () => {
  it.each([
    ["a `b: c` d", ["b: c"]],
    // An escaped backtick opens nothing; an escaped backslash leaves the backtick open.
    ["a \\` b `c|d`", ["c|d"]],
    ["a \\\\`c|d`", ["c|d"]],
    // A run closes only on a run of its own length.
    ["``a ` b`` and `c`", ["a ` b", "c"]],
    ["an ` alone", []],
  ])("reads %j as CommonMark does", (text, spans) => {
    expect(codeSpans(text).map(([start, end]) => text.slice(start, end))).toEqual(spans);
  });
});

describe("guardCode", () => {
  it("keeps lines and code, and gives back private characters", () => {
    const markdown = "* Why?: `a |\nOptions: b`  kept \ue001\n- `x\n\n- y: z`\n```\n`k: v`\n```";
    const guarded = guardCode(markdown);
    const lines = guarded.split("\n");
    expect(lines).toHaveLength(markdown.split("\n").length);
    // The span over two lines of one item is guarded; a backtick left open at a block end is not.
    expect(lines[1].split("`")[0]).not.toContain(":");
    expect(lines[4]).toBe("- y: z`");
    // Fenced code is left as it is.
    expect(lines[6]).toBe("`k: v`");
    expect(restoreCode(guarded)).toBe(markdown);
  });

  it("keeps a pipe line in its block unless it is a table row", () => {
    // A continuation line starting with a pipe keeps the span the line above opened.
    const item = "- Data loss `sample\n  | sample | impact: kept` | impact: high";
    expect(guardCode(item).split("\n")[1].split("`")[0]).not.toContain(":");
    // Each row of a table is a block of its own: no span runs across two rows.
    const table = "| Risk | Note |\n| --- | --- |\n| `a | b: c |\n| d: e` | f |";
    expect(guardCode(table)).toBe(table);
  });

  it("hides all of the code but bare names, and gives back plane characters", () => {
    const markdown = "- `a (to confirm)\nb` `field_name` \u{F0041} \ue000 `\u{F0042}`";
    const guarded = guardCode(markdown);
    expect(guarded).not.toContain("(to confirm)");
    expect(guarded).toContain("`field_name`");
    expect(restoreCode(guarded)).toBe(markdown);
  });

  it("reads lines with pipes as wide as no delimiter row as no table", () => {
    const item = "- Data loss `sample\n| a | b | impact: kept\n| --- |\nend` | impact: high";
    expect(guardCode(item)).not.toContain("impact: kept");
  });

  it("lets an ordered item interrupt a paragraph only from one or in its list", () => {
    expect(guardCode("- Steps `a\n2. Wait (to confirm)`")).not.toContain("(to confirm)");
    // Numbered 1, or beside other items of its list, an item starts its own block.
    for (const markdown of ["Steps `a\n1. Wait (to confirm)`", "1. a `b\n2. Wait (to confirm)`"]) {
      expect(guardCode(markdown)).toBe(markdown);
    }
  });

  it("reads three backticks closed on their line as inline code, not a fence", () => {
    const markdown = "```deploy --dry-run```\n\nRun `make all` first.";
    const guarded = guardCode(markdown);
    expect(guarded).not.toContain("make all");
    expect(restoreCode(guarded)).toBe(markdown);
  });

  it("ends a code block left open in a bullet with the bullet", () => {
    const markdown = "- ```yaml\n  a: b\n- Run `make all` first.";
    const guarded = guardCode(markdown);
    expect(guarded).not.toContain("make all");
    expect(restoreCode(guarded)).toBe(markdown);
  });

  it("ends an indented code block outside a list only on its closing fence", () => {
    const markdown = "  ```md\n`a b`\n  ```\nRun `make all` first.";
    const guarded = guardCode(markdown);
    expect(guarded).toContain("\n`a b`\n");
    expect(guarded).not.toContain("make all");
    expect(restoreCode(guarded)).toBe(markdown);
  });

  it("reads a code block opened under a bullet text from that text", () => {
    const markdown =
      "- Stubs: config\n  \n    ```yaml\n    id: `a b`\n  \n    action: `c d`\n    ```\n- Run `make all`.";
    const guarded = guardCode(markdown);
    expect(guarded).toContain("id: `a b`");
    expect(guarded).toContain("action: `c d`");
    expect(guarded).not.toContain("make all");
    expect(restoreCode(guarded)).toBe(markdown);
  });

  it("reads an indented code block under a bullet text as code", () => {
    const markdown =
      "- Stubs: config\n  \n      id: `a b`\n  \n      action: `c d`\n  Run `make all`.";
    const guarded = guardCode(markdown);
    expect(guarded).toContain("id: `a b`");
    expect(guarded).toContain("action: `c d`");
    expect(guarded).not.toContain("make all");
    expect(restoreCode(guarded)).toBe(markdown);
    expect(guardCode("- Stubs: config\n      id: `a b`")).not.toContain("a b");
  });

  it("ends a code block indented inside a bullet with the bullet text", () => {
    const markdown = "- Steps\n   ```yaml\n  action: `a b`\n  ```\n- Run `make all` first.";
    const guarded = guardCode(markdown);
    expect(guarded).toContain("action: `a b`");
    expect(guarded).not.toContain("make all");
  });
});
