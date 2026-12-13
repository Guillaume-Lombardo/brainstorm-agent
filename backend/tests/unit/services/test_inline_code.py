from __future__ import annotations

import pytest

from brainstorm_agent.services.inline_code import code_spans, guard, restore


@pytest.mark.parametrize(
    ("text", "spans"),
    [
        ("a `b: c` d", ["b: c"]),
        # An escaped backtick opens nothing; an escaped backslash leaves the backtick open.
        ("a \\` b `c|d`", ["c|d"]),
        ("a \\\\`c|d`", ["c|d"]),
        # A run closes only on a run of its own length.
        ("``a ` b`` and `c`", ["a ` b", "c"]),
        ("an ` alone", []),
    ],
)
def test_code_spans_follow_commonmark(text: str, spans: list[str]) -> None:
    assert [text[start:end] for start, end in code_spans(text)] == spans


def test_guard_keeps_lines_and_code_and_gives_back_private_characters() -> None:
    markdown = "* Why?: `a |\nOptions: b` \ue001 kept\n- `x\n\n- y: z`\n```\n`k: v`\n```"
    guarded = guard(markdown)
    assert guarded.count("\n") == markdown.count("\n")
    # The span over two lines of one item is guarded; a backtick left open at a block end is not.
    lines = guarded.split("\n")
    assert ":" not in lines[1].split("`")[0]
    assert lines[4] == "- y: z`"
    # Fenced code is left as it is.
    assert lines[6] == "`k: v`"
    assert restore(guarded) == markdown


def test_a_pipe_line_continues_its_block_unless_it_is_a_table_row() -> None:
    # A continuation line starting with a pipe keeps the span the line above opened.
    item = "- Data loss `sample\n  | sample | impact: kept` | impact: high"
    assert ":" not in guard(item).split("\n")[1].split("`")[0]
    # Each row of a table is a block of its own: no span runs across two rows.
    table = "| Risk | Note |\n| --- | --- |\n| `a | b: c |\n| d: e` | f |"
    assert guard(table) == table


def test_guard_hides_all_of_the_code_but_bare_names_and_gives_back_plane_characters() -> None:
    markdown = "- `a (to confirm)\nb` `field_name` \U000f0041 \ue000 `\U000f0042`"
    guarded = guard(markdown)
    assert "(to confirm)" not in guarded
    assert "`field_name`" in guarded
    assert restore(guarded) == markdown


def test_lines_with_pipes_as_wide_as_no_delimiter_row_are_no_table() -> None:
    item = "- Data loss `sample\n| a | b | impact: kept\n| --- |\nend` | impact: high"
    assert "impact: kept" not in guard(item)


def test_an_ordered_item_interrupts_a_paragraph_only_from_one_or_in_its_list() -> None:
    assert "(to confirm)" not in guard("- Steps `a\n2. Wait (to confirm)`")
    # Numbered 1, or after a blank line, an item starts its own block: no span runs into it.
    for markdown in ("Steps `a\n1. Wait (to confirm)`", "1. a `b\n2. Wait (to confirm)`"):
        assert guard(markdown) == markdown


def test_three_backticks_closed_on_their_line_are_inline_code_not_a_fence() -> None:
    markdown = "```deploy --dry-run```\n\nRun `make all` first."
    guarded = guard(markdown)
    assert "make all" not in guarded
    assert restore(guarded) == markdown


def test_a_code_block_left_open_in_a_bullet_ends_with_the_bullet() -> None:
    markdown = "- ```yaml\n  a: b\n- Run `make all` first."
    guarded = guard(markdown)
    assert "make all" not in guarded
    assert restore(guarded) == markdown


def test_an_indented_code_block_outside_a_list_ends_only_on_its_closing_fence() -> None:
    markdown = "  ```md\n`a b`\n  ```\nRun `make all` first."
    guarded = guard(markdown)
    assert "\n`a b`\n" in guarded
    assert "make all" not in guarded
    assert restore(guarded) == markdown


def test_a_code_block_indented_inside_a_bullet_ends_with_the_bullet_text() -> None:
    markdown = "- Steps\n   ```yaml\n  action: `a b`\n  ```\n- Run `make all` first."
    guarded = guard(markdown)
    assert "action: `a b`" in guarded
    assert "make all" not in guarded


def test_a_code_block_opened_under_a_bullet_text_is_read_from_that_text() -> None:
    markdown = (
        "- Stubs: config\n  \n    ```yaml\n    id: `a b`\n  \n    action: `c d`\n    ```\n- Run `make all`."
    )
    guarded = guard(markdown)
    assert "id: `a b`" in guarded
    assert "action: `c d`" in guarded
    assert "make all" not in guarded
    assert restore(guarded) == markdown


def test_an_indented_code_block_under_a_bullet_text_is_code() -> None:
    markdown = "- Stubs: config\n  \n      id: `a b`\n  \n      action: `c d`\n  Run `make all`."
    guarded = guard(markdown)
    assert "id: `a b`" in guarded
    assert "action: `c d`" in guarded
    assert "make all" not in guarded
    assert restore(guarded) == markdown


def test_a_line_indented_further_without_a_blank_line_before_continues_its_paragraph() -> None:
    guarded = guard("- Stubs: config\n      id: `a b`")
    assert "a b" not in guarded
