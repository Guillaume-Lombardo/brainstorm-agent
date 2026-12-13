"""Keep inline code as written while rules rewrite the template words around it.

Separators inside code spans (`:`, `|`, `?`, `;`) are replaced by private-use characters before
the rules run and given back afterwards. Private-use characters the document already held are
escaped first, so only the replaced separators are given back as separators.
"""

from __future__ import annotations

import re
import string

_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
# A line opening a block of its own: a code span never runs across it.
_BLOCK_START = re.compile(r"^\s*(#{1,6}\s|[-*+]\s|\d+[.)]\s)")
# The delimiter row under a table's header: each row of the table is a block of its own.
_DELIMITER = re.compile(r"^ {0,3}\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$")
_SEPARATORS = ":|?;"
_ESCAPE = "\ue000"
_GUARDS = "".join(chr(0xE001 + index) for index in range(len(_SEPARATORS)))
_KEPT = "".join(chr(0xE010 + index) for index in range(len(_GUARDS) + 1))
_GUARDED = str.maketrans(dict(zip(_SEPARATORS, _GUARDS, strict=True)))
_RESTORED = str.maketrans(dict(zip(_GUARDS, _SEPARATORS, strict=True)))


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


def _guard_block(text: str) -> str:
    """Replace the separators inside the code spans of one block.

    Args:
        text (str): Text of one block.

    Returns:
        str: The block, its code spans guarded.
    """
    parts: list[str] = []
    last = 0
    for start, end in code_spans(text):
        parts.extend([text[last:start], text[start:end].translate(_GUARDED)])
        last = end
    parts.append(text[last:])
    return "".join(parts)


def guard(markdown: str) -> str:
    """Guard the separators of every inline code span; fenced blocks are left as they are.

    The text keeps its lines: each replaced character stands for one character.

    Args:
        markdown (str): Markdown text.

    Returns:
        str: The text, with private-use characters escaped and code separators replaced.
    """
    escaped = "".join(
        f"{_ESCAPE}{_KEPT[ord(char) - 0xE000]}" if _ESCAPE <= char <= _GUARDS[-1] else char
        for char in markdown
    )
    lines: list[str] = []
    block: list[str] = []
    fence = ""

    def flush() -> None:
        if block:
            lines.extend(_guard_block("\n".join(block)).split("\n"))
            block.clear()

    source = escaped.split("\n")
    table = False
    for index, line in enumerate(source):
        marker = found.group(1) if (found := _FENCE.match(line)) else None
        if fence or marker:
            flush()
            table = False
            if fence and marker and marker.startswith(fence) and line.strip() == marker:
                fence = ""
            elif not fence:
                fence = marker or ""
            lines.append(line)
            continue
        # A line with a pipe is a table row only under a header followed by its delimiter row.
        following = source[index + 1] if index + 1 < len(source) else ""
        table = "|" in line and (table or ("|" in following and _DELIMITER.match(following) is not None))
        if not line.strip() or table or _BLOCK_START.match(line):
            flush()
        block.append(line)
        if table:
            flush()
    flush()
    return "\n".join(lines)


def restore(text: str) -> str:
    """Give back what `guard` replaced: the code separators, then the escaped characters.

    Args:
        text (str): Text guarded, maybe rewritten since.

    Returns:
        str: The text with its own characters.
    """
    restored = text.translate(_RESTORED)
    return re.sub(f"{_ESCAPE}([{_KEPT}])", lambda found: chr(0xE000 + _KEPT.index(found.group(1))), restored)
