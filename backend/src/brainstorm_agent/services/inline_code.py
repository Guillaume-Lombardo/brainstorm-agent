"""Keep inline code as written while rules rewrite the template words around it.

Every character of a code span is moved to a private-use plane (U+F0000 and up) before the rules
run and moved back afterwards: no rule matches inside code. A span holding a bare name, as the
template quotes field names (`Required field `name` is still missing.`), stays readable: no rule
rewrites a name alone. Characters the document already held
in that plane are escaped first, so only the moved characters are moved back.
"""

from __future__ import annotations

import re
import string
from typing import Literal

# A fence may open a list item; a backtick fence has no backtick after it on its line: ```a```
# is inline code (CommonMark).
_FENCE = re.compile(r"^ {0,3}(?:(?:[-*+]|\d{1,9}[.)]) +)?(`{3,}(?=[^`]*$)|~{3,})")
# A line opening a block of its own: a code span never runs across it.
_BLOCK_START = re.compile(r"^\s*(#{1,6}\s|[-*+]\s)")
# An ordered list item: it opens a block only where CommonMark lets it interrupt a paragraph.
_ORDERED = re.compile(r"^\s*(\d+)[.)]\s")
# The delimiter row under a table's header: each row of the table is a block of its own.
_DELIMITER = re.compile(r"^ {0,3}\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$")
_CELL_PIPE = re.compile(r"(?<!\\)\|")
_NAME = re.compile(r"[A-Za-z0-9_]+")
_ESCAPE = "\ue000"
_SHIFT = 0xF0000
_LAST = 0xFFFD
_ESCAPED = re.compile(f"[{_ESCAPE}{chr(_SHIFT)}-{chr(_SHIFT + _LAST)}]")
_RESTORED = re.compile(
    f"{_ESCAPE}([{_ESCAPE}{chr(_SHIFT)}-{chr(_SHIFT + _LAST)}])|([{chr(_SHIFT)}-{chr(_SHIFT + _LAST)}])",
)


def code_spans(text: str) -> list[tuple[int, int]]:
    """Find the contents of the inline code spans of a block, as CommonMark reads them.

    A backtick escaped by a backslash opens no span; a run of backticks opens a span only when a
    run of the same length closes it later in the block; inside a span a backslash is literal.

    Args:
        text (str): Text of one block, its lines joined by newlines.

    Returns:
        list[tuple[int, int]]: Start and end offsets of each span's content, backticks excluded.
    """
    spans: list[tuple[int, int]] = []
    index = 0
    while index < len(text):
        if text[index] == "\\" and index + 1 < len(text) and text[index + 1] in string.punctuation:
            index += 2
            continue
        if text[index] != "`":
            index += 1
            continue
        opened = index
        while index < len(text) and text[index] == "`":
            index += 1
        run = index - opened
        closing = index
        while closing < len(text):
            if text[closing] != "`":
                closing += 1
                continue
            start = closing
            while closing < len(text) and text[closing] == "`":
                closing += 1
            if closing - start == run:
                spans.append((index, start))
                index = closing
                break
    return spans


def _hidden(code: str) -> str:
    """Move the characters of a code span where no rule matches them; lines stay lines.

    Args:
        code (str): Content of a code span, maybe over several lines.

    Returns:
        str: The content, moved to the private-use plane.
    """
    return "".join(
        chr(_SHIFT + ord(char)) if ord(char) <= _LAST and char not in {"\n", _ESCAPE} else char
        for char in code
    )


def _guard_block(text: str) -> str:
    """Hide the code spans of one block from the rules.

    Args:
        text (str): Text of one block.

    Returns:
        str: The block, its code spans hidden.
    """
    parts: list[str] = []
    last = 0
    for start, end in code_spans(text):
        code = text[start:end]
        parts.extend([text[last:start], code if _NAME.fullmatch(code) else _hidden(code)])
        last = end
    parts.append(text[last:])
    return "".join(parts)


def _cells(row: str) -> int:
    """Count the cells of a table row, as GitHub Flavored Markdown splits it.

    Args:
        row (str): Table row or delimiter row.

    Returns:
        int: Number of cells.
    """
    inner = row.strip().removeprefix("|")
    if inner.endswith("|") and not inner.endswith("\\|"):
        inner = inner[:-1]
    return len(_CELL_PIPE.split(inner))


def _starts_table(line: str, following: str) -> bool:
    """Tell whether a line is the header of a table: its delimiter row follows, as wide.

    Args:
        line (str): Line read.
        following (str): Next line.

    Returns:
        bool: Whether the line opens a table.
    """
    return (
        "|" in line
        and "|" in following
        and _DELIMITER.match(following) is not None
        and _cells(line) == _cells(following)
    )


def _opens_block(line: str, block: list[str]) -> bool:
    """Tell whether a line starts a new block after the lines of the current one.

    A heading or a bullet item always does. An ordered item does when it is numbered 1, when no
    paragraph is open, or beside other items of its list; otherwise it continues the paragraph.

    Args:
        line (str): Line read.
        block (list[str]): Lines of the current block.

    Returns:
        bool: Whether the line opens a block.
    """
    if not line.strip() or _BLOCK_START.match(line):
        return True
    if (ordered := _ORDERED.match(line)) is None:
        return False
    return (
        int(ordered.group(1)) == 1
        or not block
        or not block[-1].strip()
        or _ORDERED.match(block[0]) is not None
    )


# The fenced block open, if any (its marker, the indent of the list item it opened in, 0 outside a
# list, and how many quotes it opened in), the indent of the text of the list item open, 0 outside
# a list, and what the line before was: text, blank (an indented code block may open) or indented
# code.
type Fence = tuple[tuple[str, int, int] | None, int, Literal["text", "blank", "code"]]
NO_FENCE: Fence = (None, 0, "blank")
_ITEM = re.compile(r"^ {0,3}(?:[-*+]|\d{1,9}[.)]) +")
# The quote markers opening a line, after its indent; a nested marker may be indented three spaces.
_QUOTE = re.compile(r"^( *)(> ?(?: {0,3}> ?)*)")


def _unquoted(line: str, item: int, limit: int | None) -> tuple[str, int]:
    """Take the quote markers off a line, as CommonMark reads the blocks inside a quote.

    Args:
        line (str): Markdown line, its indent in spaces.
        item (int): Indent of the text of the list item open, 0 outside a list.
        limit (int | None): Most markers to take, as many as the line holds when None.

    Returns:
        tuple[str, int]: The line, its indent kept and its markers taken off, and how many were.
    """
    found = _QUOTE.match(line)
    if found is None or len(found.group(1)) >= item + 4 or limit == 0:
        return line, 0
    end = found.start(2)
    depth = 0
    while end < found.end(2) and (limit is None or depth < limit):
        end += len(line) - end - len(line[end:].lstrip(" "))
        end += 2 if line.startswith("> ", end) else 1
        depth += 1
    return found.group(1) + line[end:], depth


def _expanded_indent(line: str, start: int = 0) -> str:
    """Write the indent and quote markers of a line in spaces: a tab moves to the next multiple of four.

    CommonMark counts columns so, also in the indent after a quote marker (`>` then a tab).

    Args:
        line (str): Markdown line, one column per character before `start`.
        start (int): Where the indent starts, after a list item's bullet.

    Returns:
        str: The line, its indent and quote markers written in spaces and `>`.
    """
    end = start
    while end < len(line) and line[end] in " \t>":
        end += 1
    written = ""
    for char in line[start:end]:
        column = start + len(written)
        written += " " * ((column // 4 + 1) * 4 - column) if char == "\t" else char
    return line[:start] + written + line[end:]


def fenced(line: str, state: Fence) -> tuple[Fence, bool]:
    """Read one line against the fenced block and the list item open before it.

    A block opened in a list item (`- ```yaml`, or a fence under its text) ends with the item: a
    line indented less than the item's text closes it, as in CommonMark. A block opened in a quote
    (`> ```yaml`) ends with the quote. Elsewhere only its
    closing fence ends a block. After a blank line, a line indented four spaces past the item's
    text is indented code.

    Args:
        line (str): Markdown line.
        state (Fence): Block and list item open before the line.

    Returns:
        tuple[Fence, bool]: The block and list item open after the line, and whether the line is a
        fence or inside a block.
    """
    fence, item, before = state
    # A block opened in a quote takes as many markers off its lines; one opened outside, none.
    line, depth = _unquoted(_expanded_indent(line), item, None if fence is None else fence[2])
    lead = len(line) - len(line.lstrip(" "))
    if fence is not None and depth < fence[2]:
        # The quote the block opened in ended: the block with it.
        fence = None
    if fence is not None:
        marker, indent, _ = fence
        if not line.strip() or lead >= indent:
            # A fence in a list item is indented from the item's text.
            found = _FENCE.match(line[indent:])
            closes = (
                found is not None and found.group(1).startswith(marker) and line.strip() == found.group(1)
            )
            return ((None if closes else fence), item, "text"), True
        # Indented less than the item's text: the item ends, and the block with it.
        item = 0
    if not line.strip():
        return (None, item, "code" if before == "code" else "blank"), before == "code"
    if before != "text" and lead >= item + 4:
        return (None, item, "code"), True
    if (bullet := _ITEM.match(line)) is not None:
        item = bullet.end()
        # A quote may open the item's text (`- > ```yaml`): its blocks are read past its markers.
        rest, more = _unquoted(_expanded_indent(line, item)[item:], 0, None)
        line, depth = line[:item] + rest, depth + more
    elif line.strip() and lead < item:
        item = 0
    shift = item if item and lead >= item else 0
    found = _FENCE.match(line[shift:])
    if found is None:
        return (None, item, "text"), False
    # In a list item the block lasts while lines keep the indent of the item's text.
    block = (found.group(1), item if item and shift + found.start(1) >= item else 0, depth)
    return (block, item, "text"), True


def guard(markdown: str) -> str:
    """Hide every inline code span from the rules; fenced blocks are left as they are.

    The text keeps its lines.

    Args:
        markdown (str): Markdown text.

    Returns:
        str: The text, with private-use characters escaped and code spans hidden.
    """
    escaped = _ESCAPED.sub(lambda found: _ESCAPE + found.group(0), markdown)
    lines: list[str] = []
    block: list[str] = []
    fence = NO_FENCE

    def flush() -> None:
        if block:
            lines.extend(_guard_block("\n".join(block)).split("\n"))
            block.clear()

    source = escaped.split("\n")
    table = False
    for index, line in enumerate(source):
        fence, code = fenced(line, fence)
        if code:
            flush()
            table = False
            lines.append(line)
            continue
        # A line with a pipe is a table row only under a header followed by its delimiter row.
        following = source[index + 1] if index + 1 < len(source) else ""
        table = "|" in line and (table or _starts_table(line, following))
        if table or _opens_block(line, block):
            flush()
        block.append(line)
        if table:
            flush()
    flush()
    return "\n".join(lines)


def restore(text: str) -> str:
    """Give back what `guard` hid: the code spans, then the escaped characters.

    Args:
        text (str): Text guarded, maybe rewritten since.

    Returns:
        str: The text with its own characters.
    """
    return _RESTORED.sub(
        lambda found: found.group(1) or chr(ord(found.group(2)) - _SHIFT),
        text,
    )
