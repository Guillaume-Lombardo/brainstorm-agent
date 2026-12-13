"""Stage documents as their reader gets them: in the session language, with labels for people.

A stage document is stored as the renderer writes it, in English with contract field names: the
interface finds its parts by those words. An export gives the reader the same document in the
session language, field names replaced by their labels; what the user or the model wrote stays as
it is.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.quality_rules import legacy_passed_checks
from brainstorm_agent.core.stage_contracts import STAGE_MODELS
from brainstorm_agent.core.vocabulary import (
    BENCHMARK_LABELS_FR,
    CHECK_TEXTS_FR,
    COVERAGE_WORDS,
    DOCUMENT_LINES_FR,
    FIELD_LABELS,
    ITEM_FIELD_LABELS,
    RECOMMENDATIONS,
    STAGE_NAMES,
    WAVE_ISSUES_FR,
    field_label,
    item_keys,
)
from brainstorm_agent.services.inline_code import NO_FENCE, fenced, guard, restore

if TYPE_CHECKING:
    from collections.abc import Callable

# The colon of a label, as each language writes it.
COLON = {Language.EN: ":", Language.FR: "\u00a0:"}
STAGE_WORD = {Language.EN: "Stage", Language.FR: "Étape"}
STILL_MISSING = {Language.EN: "Still missing", Language.FR: "Encore manquant"}
CHECKS_PASSED = {Language.EN: "checks passed", Language.FR: "contrôles validés"}

_FIELD_CHECK = re.compile(r"^Required field (\w+): (clear|partial|missing)(.*)$")
_MISSING = re.compile(r"^Required field `(\w+)` is still missing\.$")
# A field name is followed by its value, or ends its line when its value starts below.
_FIELD_LINE = re.compile(r"^(\w+):( |$)")
_CHECK_LINE = re.compile(r"^(\[[ x]\]) [\w:.-]+: (.+)$")
# What a passed check says, by the failure wording older documents wrote it with.
LEGACY_PASSED_CHECKS = legacy_passed_checks()
_COVERAGE_LINE = re.compile(r"^(\w+): (clear|partial|missing)$")
_TOTAL_LINE = re.compile(r"^(\d+/\d+) passed/total$")
_LINE = re.compile(r"^(#{1,6}\s+|- |\* |\| |)(.+?)(\s*)$")
_STAGES = {stage.label: stage for stage in Stage}

# French wording of the template words inside the lines of a part, by part.
_RULES_FR: dict[str, list[tuple[str, str | Callable[[re.Match[str]], str]]]] = {
    "question": [
        (r" \(blocking\): ", " (bloquante)\u00a0: "),
        (r" \(blocking\)(?= \| Options: |$)", " (bloquante)"),
        (r"^([^?`]*\?): ", "\\1\u00a0: "),
        (r" \| Options: none \| Recommended: none$", ""),
        (r" \| Options: ", " | Options\u00a0: "),
        (r" \| Recommended: none$", ""),
        (r" \| Recommended: ", " | Recommandé\u00a0: "),
    ],
    "Assumptions": [(r" \(to confirm\)$", " (à confirmer)")],
    "Risks": [
        (r" \| impact: ", " | impact\u00a0: "),
        (r" \| probability: ", " | probabilité\u00a0: "),
        (r" \| mitigation: ", " | parade\u00a0: "),
        (r" \| action: ", " | action\u00a0: "),
    ],
    "Clarifications": [(r"^Q: ", "Q\u00a0: "), (r" / A: ", " / R\u00a0: ")],
    "Transition Decision": [
        (r"^Stage clear enough: yes$", "Étape assez claire\u00a0: oui"),
        (r"^Stage clear enough: no$", "Étape assez claire\u00a0: non"),
    ],
    "Delivery waves": [
        (r"^Wave (\d+): ", "Vague \\1\u00a0: "),
        (
            r"^Unavailable: (.*)$",
            lambda found: f"Indisponible\u00a0: {WAVE_ISSUES_FR.get(found.group(1), found.group(1))}",
        ),
    ],
    "Backlog items": [(r"^None$", "Aucun")],
    "Owned domain": [(r"^Cross-cutting foundation$", "Socle transverse")],
    "Consumed contracts": [(r"^None$", "Aucun")],
    "Declared dependencies": [(r"^None$", "Aucune")],
    "Effective dependencies": [(r"^None$", "Aucune")],
    "Integration scenarios": [(r"^Given ", "Étant donné "), (r"^When ", "Quand "), (r"^Then ", "Alors ")],
    "Benchmark": [(r"^Version: ", f"{BENCHMARK_LABELS_FR['Version']}\u00a0: ")],
    "Facts (sourced snippets)": [
        (rf"^(\s*- ){re.escape(label)}: ", f"\\1{word}\u00a0: ")
        for label, word in BENCHMARK_LABELS_FR.items()
        if label != "Version"
    ],
    # A feature the benchmark found is followed by its recommendation, then its justification:
    # only the first recommendation is the template's.
    "Assumptions (to confirm)": [
        (
            r"^(.*?): (adopt|adapt|skip) — ",
            lambda found: f"{found.group(1)}\u00a0: {RECOMMENDATIONS[Language.FR][found.group(2)]} — ",
        ),
    ],
}
_YES_NO_FR = {"yes": "oui", "no": "non"}
# Fields the renderer writes `yes` or `no`: a text field saying "yes" is what was said.
_BOOLEAN_FIELDS = frozenset(
    name
    for model in STAGE_MODELS.values()
    for name, info in model.model_fields.items()
    if info.annotation == (bool | None)
)
_QUESTION_PARTS = {"Open Questions and Uncertainties", "Open Questions"}
# Fields listing structured items, with the parts their items may have: the renderer writes each
# `name: value`. A part opens the value or a line of it, or follows a separator the renderer
# writes: `, ` between parts, `; ` between items, `: ` before the first part of a nested item.
# A part's label is followed by its text, or ends its line when its code block starts below.
_ITEM_PARTS = {
    name: re.compile(rf"(?:^|(?<=, )|(?<=; )|(?<=: ))({'|'.join(keys)}):( |$)")
    for name, keys in item_keys().items()
}


def _item_parts(value: str, language: Language, field: str) -> str:
    """Name the parts of the structured items a field value lists by their labels.

    Only the parts the field's items may have are labels: another `word:` is what the user wrote.

    Args:
        value (str): Field value as the renderer wrote it, or one of its next lines.
        language (Language): Session language.
        field (str): Field listing structured items.

    Returns:
        str: The value, each part named by its label.
    """
    text = value.lstrip(" ")
    return value[: len(value) - len(text)] + _ITEM_PARTS[field].sub(
        lambda part: f"{ITEM_FIELD_LABELS[language][part.group(1)]}{COLON[language]}{part.group(2)}",
        text,
    )


def stage_heading(stage: Stage, language: Language) -> str:
    """Name a stage for a heading of an export.

    Args:
        stage (Stage): Stage named.
        language (Language): Session language.

    Returns:
        str: Its number and short name, such as `Étape 1 - Cadrage du problème`.
    """
    return f"{STAGE_WORD[language]} {Stage.ordered().index(stage)} - {STAGE_NAMES[language][stage]}"


def check_text(message: str, language: Language) -> str:
    """Write a check of the stage rules, or a reason made of them, for people.

    Args:
        message (str): Check message, or checks joined by `; ` as a transition reason.
        language (Language): Session language.

    Returns:
        str: The check with field labels, in the session language when it has a wording.
    """
    if (field := _FIELD_CHECK.match(message)) is not None:
        name, status, rest = field.groups()
        return f"{field_label(name, language)} ({COVERAGE_WORDS[language][status]}){rest}"
    if language is Language.FR:
        if message in CHECK_TEXTS_FR:
            return CHECK_TEXTS_FR[message]
        label, colon, rest = message.partition(": ")
        if colon and label in CHECK_TEXTS_FR:
            return f"{CHECK_TEXTS_FR[label]}{COLON[language]} {rest}"
        # A passed check that lists nothing ends with its colon.
        if message.endswith(":") and message[:-1] in CHECK_TEXTS_FR:
            return f"{CHECK_TEXTS_FR[message[:-1]]}{COLON[language]}"
    return message


def _reason(text: str, language: Language) -> str:
    """Write a transition reason, made of failed checks, for people.

    Args:
        text (str): Reason as the rules wrote it.
        language (Language): Session language.

    Returns:
        str: Each check of the reason written for people.
    """
    # A contradiction check lists its statements after the colon, joined by `; ` too.
    parts: list[str] = []
    for part in text.split("; "):
        if parts and not (
            _FIELD_CHECK.match(part) or part in CHECK_TEXTS_FR or part.partition(": ")[0] in CHECK_TEXTS_FR
        ):
            parts[-1] = f"{parts[-1]}; {part}"
        else:
            parts.append(part)
    return "; ".join(check_text(part, language) for part in parts)


def _heading(text: str, language: Language) -> str:
    """Write a heading of a stage document in the session language.

    Args:
        text (str): Heading text, without its `#` marks.
        language (Language): Session language.

    Returns:
        str: The heading for people.
    """
    if text in _STAGES:
        return stage_heading(_STAGES[text], language)
    if language is Language.FR:
        if text in DOCUMENT_LINES_FR:
            return DOCUMENT_LINES_FR[text]
        return re.sub(r"^Slice (?=\S+$)", "Lot ", text)
    return text


def _labelled(text: str, language: Language, *, known_only: bool = False) -> str:
    """Replace the field name opening a line with its label.

    Args:
        text (str): Line text.
        language (Language): Session language.
        known_only (bool): Whether only a name of a stage field is replaced, as a fact may open
            with any word followed by a colon.

    Returns:
        str: The line with the label of its field.
    """

    def label(match: re.Match[str]) -> str:
        name = match.group(1)
        if known_only and name not in FIELD_LABELS[language]:
            return match.group(0)
        return f"{field_label(name, language)}{COLON[language]}{match.group(2)}"

    labelled = _FIELD_LINE.sub(label, text, count=1)
    field = _FIELD_LINE.match(text)
    if known_only or language is Language.EN or field is None or field.group(1) not in _BOOLEAN_FIELDS:
        return labelled
    head, _, value = labelled.rpartition(" ")
    return (
        f"{head} {_YES_NO_FR[value]}" if value in _YES_NO_FR and head.endswith(COLON[language]) else labelled
    )


def _readiness_line(text: str, language: Language) -> str:
    """Write a line of the readiness part for people: a check, a field coverage or the total.

    Args:
        text (str): Line text, without its list marker.
        language (Language): Session language.

    Returns:
        str: The line for people.
    """
    if (check := _CHECK_LINE.match(text)) is not None:
        message = check.group(2)
        if check.group(1) == "[x]":
            # An older document wrote a passed check with its failure message.
            message = LEGACY_PASSED_CHECKS.get(message, message)
        return f"{check.group(1)} {check_text(message, language)}"
    if (coverage := _COVERAGE_LINE.match(text)) is not None:
        name, status = coverage.groups()
        return f"{field_label(name, language)} ({COVERAGE_WORDS[language][status]})"
    if (total := _TOTAL_LINE.match(text)) is not None:
        return f"{total.group(1)} {CHECKS_PASSED[language]}"
    return text


def _assessed(section: str, text: str, language: Language) -> str:
    """Write a line of the parts telling how the stage was assessed for people.

    Args:
        section (str): Heading of the part the line is in.
        text (str): Line text, without its list marker.
        language (Language): Session language.

    Returns:
        str: The line with field labels and checks for people.
    """
    written = text
    if section in {"Stage Fields", "Facts"}:
        written = _labelled(text, language, known_only=section == "Facts")
        field = _FIELD_LINE.match(text)
        if section == "Stage Fields" and field is not None and field.group(1) in _ITEM_PARTS:
            value = text[field.end() :]
            written = written.removesuffix(value) + _item_parts(value, language, field.group(1))
    elif section in _QUESTION_PARTS and (missing := _MISSING.match(text)) is not None:
        written = f"{STILL_MISSING[language]}{COLON[language]} {field_label(missing.group(1), language)}"
    elif section == "Readiness":
        written = _readiness_line(text, language)
    elif section == "Transition Decision" and text.startswith("Reason: "):
        word = "Raison" if language is Language.FR else "Reason"
        written = f"{word}{COLON[language]} {_reason(text.removeprefix('Reason: '), language)}"
    return written


def _translated(section: str, marker: str, text: str) -> str:
    """Write the template words of a line in French.

    Args:
        section (str): Heading of the part the line is in.
        marker (str): List marker of the line, empty for a plain line.
        text (str): Line text, without its list marker.

    Returns:
        str: The line with its template words in French.
    """
    # Only a question line ends with options: an uncertainty may quote ` | Options: ` itself.
    question = section in _QUESTION_PARTS and (
        marker == "* " or (marker == "- " and section == "Open Questions")
    )
    rules = (
        _RULES_FR["question"]
        if question
        else []
        if section in _QUESTION_PARTS
        else _RULES_FR.get(section, [])
    )
    for source, word in rules:
        text = re.sub(source, word, text)
    return text


def localize_document(markdown: str, language: Language) -> str:
    """Write a stored stage document in the session language, with labels for people.

    Args:
        markdown (str): Stage document as stored.
        language (Language): Session language.

    Returns:
        str: The document for its reader; text the user or the model wrote stays as it is.
    """
    fence = NO_FENCE
    section = ""
    # The field listing structured items whose lines are read, if any.
    items: str | None = None
    lines: list[str] = []
    # Code quoted in the document stays as written, whatever the rules rewrite around it.
    for line in guard(markdown).split("\n"):
        fence, code = fenced(line, fence)
        if code:
            # Inside a fenced block nothing is a heading or a list item.
            lines.append(line)
            continue
        match = _LINE.match(line)
        if match is None:
            lines.append(line)
            continue
        prefix, text, end = match.groups()
        if prefix:
            field = _FIELD_LINE.match(text)
            listed = section == "Stage Fields" and field is not None and field.group(1) in _ITEM_PARTS
            items = field.group(1) if listed and field is not None else None
        elif items is not None and text.startswith("  "):
            # The next lines of an item's text, indented under its bullet, may hold its parts.
            text = _item_parts(text, language, items)
        if prefix.startswith("#"):
            section = text
            lines.append(prefix + _heading(text, language) + end)
            continue
        if prefix and language is Language.FR and text in DOCUMENT_LINES_FR:
            lines.append(prefix + DOCUMENT_LINES_FR[text] + end)
            continue
        # The generator writes its labels on list items: a value's own lines stay as written.
        if prefix == "- ":
            text = _assessed(section, text, language)
        if language is Language.FR:
            text = _translated(section, prefix, text)
        lines.append(prefix + text + end)
    return restore("\n".join(lines))
