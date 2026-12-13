"""Markdown rendering for stage documents."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, cast

from brainstorm_agent.core.elicitation import selected_questions
from brainstorm_agent.core.enums import Language
from brainstorm_agent.core.facts import statement_key
from brainstorm_agent.core.gate_questions import MISSING_WHY
from brainstorm_agent.core.models import CoverageStatus
from brainstorm_agent.core.stage_contracts import DeliveryFields
from brainstorm_agent.core.vocabulary import ITEM_FIELD_LABELS, item_keys
from brainstorm_agent.services.delivery import FENCE_LINE, render_delivery
from brainstorm_agent.services.inline_code import NO_FENCE, fenced, guard, restore

# Uncertainty the analysis writes for a required field nobody gave yet.
MISSING_FIELD = re.compile(r"^Required field `(\w+)` is still missing\.$")
_PART_NAMES = "|".join(sorted(ITEM_FIELD_LABELS[Language.EN], key=lambda key: -len(key)))
# A part name opening a line, after its indent, or following a separator the renderer writes: the
# localizers would read it as the label of a part (`services/document_language.py`). The renderer
# escapes its colon, after doubling the backslashes the user wrote before it: Markdown shows the
# text as written, and a diff reads it back exactly.
_PART_COLON = re.compile(rf"(?:^ *|(?<=, )|(?<=; )|(?<=: ))({_PART_NAMES})(\\*):(?= |$)")
# A field whose items the renderer escapes: its bullet opens a line of the stage fields.
_ITEM_FIELD = re.compile(rf"^- ({'|'.join(item_keys())}):")
# Where the text of an item starts in the document: after the label of its field and part.
_FIELD_BULLET = "- field: part: "

if TYPE_CHECKING:
    from brainstorm_agent.core.enums import Stage
    from brainstorm_agent.core.models import AssistantAnalysis, Clarification, FactItem, StageValidationResult
    from brainstorm_agent.services.prompt_loader import PromptLoader


def format_field_value(value: object) -> str:
    """Write an extracted field value as plain text for a document line.

    Lists become `a; b`, mappings `key: value, key: value` and booleans `yes` or `no`, so a
    document never shows Python reprs such as `['a', 'b']`.

    Args:
        value (object): Field value as stored in the stage contract.

    Returns:
        str: Readable one-line text.
    """
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, list):
        # A blank item says nothing: a list of them is empty.
        texts = (format_field_value(item) for item in cast("list[object]", value))
        return "; ".join(text for text in texts if text.strip())
    if isinstance(value, dict):
        return ", ".join(
            f"{key}: {format_field_value(item)}" for key, item in cast("dict[str, object]", value).items()
        )
    return str(value)


def _escaped_parts(text: str, *, own_lines: bool) -> str:
    """Escape the colon after a part name a text inside an item holds, as `objective: x`.

    The localizers read `name: ` after a separator as the label of a part: with a backslash before
    its colon, the user's text stays as written, and Markdown still shows `name: `; backslashes the
    user wrote there are doubled first, so a diff reads them back. Code keeps its
    text: inline code, a fenced block and indented code, read where the document will hold the
    text (after its label, each next line indented under the field's bullet). Line endings are
    written as the document writes them.

    Args:
        text (str): Text of a part of an item.
        own_lines (bool): Whether the text starts on a line of its own, below its label.

    Returns:
        str: The text, no part name in its prose read as a label.
    """
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    # The text as the document holds it: after the field's bullet, or on lines below it.
    prefixes = ["  "] * len(lines)
    if not own_lines:
        prefixes[0] = _FIELD_BULLET
    document = [prefix + line for prefix, line in zip(prefixes, lines, strict=True)]
    if own_lines:
        document.insert(0, _FIELD_BULLET.rstrip())
    guarded = guard("\n".join(document)).split("\n")[len(document) - len(lines) :]
    state = fenced(document[0], NO_FENCE)[0] if own_lines else NO_FENCE
    written: list[str] = []
    for line, held, prefix in zip(document[len(document) - len(lines) :], guarded, prefixes, strict=True):
        state, code = fenced(line, state)
        own = held[len(prefix) :]
        written.append(own if code else _PART_COLON.sub(_escaped_colon, own))
    return restore("\n".join(written))


def _escaped_colon(part: re.Match[str]) -> str:
    """Escape the colon of a part name and the backslashes the user wrote before it.

    Args:
        part (re.Match[str]): A part name, the backslashes before its colon, then its colon.

    Returns:
        str: The part name, each backslash doubled, then an escaped colon.
    """
    typed = part.group(2)
    return f"{part.group(0)[: -1 - len(typed)]}{typed * 2}\\:"


def unescaped_parts(markdown: str) -> str:
    """Show the part names the renderer escaped as the user wrote them, as a diff reads the source.

    Only the prose of the stage fields whose items the renderer escapes is read: code, fenced,
    indented or inline, the other fields and the other sections keep every backslash they hold.

    Args:
        markdown (str): Stage document as stored.

    Returns:
        str: The document, the part names in the prose of items as the user wrote them.
    """
    state = NO_FENCE
    section = ""
    items = False
    lines: list[str] = []
    for line, guarded in zip(markdown.split("\n"), guard(markdown).split("\n"), strict=True):
        state, code = fenced(line, state)
        if not code and line.startswith("### "):
            section = line
        if not code and line.startswith("- "):
            items = section == "### Stage Fields" and _ITEM_FIELD.match(line) is not None
        decoded = items and not code and section == "### Stage Fields"
        lines.append(_PART_COLON.sub(_unescaped, guarded) if decoded else guarded)
    return restore("\n".join(lines))


def _unescaped(part: re.Match[str]) -> str:
    """Write a part name the renderer escaped as the user wrote it.

    Args:
        part (re.Match[str]): A part name, the backslashes before its colon, then its colon.

    Returns:
        str: The part name and its colon as the user wrote them; backslashes the renderer did not
            write (an even number) are kept.
    """
    written = part.group(2)
    if len(written) % 2 == 0:
        return part.group(0)
    return f"{part.group(0)[: -1 - len(written)]}{written[: len(written) // 2]}:"


def _document_value(value: object, *, nested: bool = False, in_item: bool = False) -> str:
    """Write a field value for the stage document, as `format_field_value` does.

    A text holding a fenced code block inside a list or an item is set on its own lines, so the
    block opens and closes on lines of its own instead of after a label or before a separator.

    Args:
        value (object): Field value, its empty parts left out.
        nested (bool): Whether the value is a part of a list or an item.
        in_item (bool): Whether the value is a part of a structured item, or of a list in one.

    Returns:
        str: Readable text.
    """
    if isinstance(value, list):
        texts = (_document_value(item, nested=True, in_item=in_item) for item in cast("list[object]", value))
        return "; ".join(text for text in texts if text.strip())
    if isinstance(value, dict):
        parts = (
            (key, _document_value(item, nested=True, in_item=True))
            for key, item in cast("dict[str, object]", value).items()
        )
        # A code block set on its own lines leaves its label at the end of the line before.
        return ", ".join(f"{key}:{'' if text.startswith(chr(10)) else ' '}{text}" for key, text in parts)
    if nested and isinstance(value, str) and FENCE_LINE.search(value):
        text = value.strip(chr(10))
        return f"\n{_escaped_parts(text, own_lines=True) if in_item else text}\n"
    if in_item and isinstance(value, str):
        return _escaped_parts(value, own_lines=False)
    return format_field_value(value)


def _shown(value: object) -> object:
    """Leave out of a field value what says nothing to people: the empty parts of its items.

    Ids stay, generated or not: a slice refers to a story by its id.

    Args:
        value (object): Field value as stored in the stage contract.

    Returns:
        object: The value to write in the document.
    """
    if isinstance(value, list):
        return [_shown(item) for item in cast("list[object]", value)]
    if isinstance(value, dict):
        return {
            key: _shown(item)
            for key, item in cast("dict[str, object]", value).items()
            if format_field_value(item).strip()
        }
    return value


def _indented(text: str) -> str:
    """Keep the next lines of a list item inside its bullet.

    Args:
        text (str): Item text, possibly on several lines.

    Returns:
        str: The text with each next line indented, so no reader takes it for another bullet or
        a heading.
    """
    return "\n  ".join(text.splitlines())


def _clarification_lines(
    clarifications: list[Clarification],
    facts: list[FactItem],
    fields: dict[str, object],
) -> list[str]:
    """List each answer once, after the questions it answered, unless a fact already states it.

    When a question was answered tells the reader nothing, and a message that answered several
    questions is read once. An answer a current fact on the question's field states, whole or as
    one item of a list field, is read in that fact: listing it again would say it twice. A
    clarification that names no field is always listed.

    Args:
        clarifications (list[Clarification]): Clarifications of the stage, oldest first.
        facts (list[FactItem]): Current facts of the stage.
        fields (dict[str, object]): Current field values, as JSON.

    Returns:
        list[str]: One line per distinct answer no fact states, in the order answers were first
            given.
    """
    questions: dict[str, dict[str, None]] = {}
    for item in clarifications:
        if item.field is not None and _stated_by(item.answer, item.field, facts, fields.get(item.field)):
            continue
        questions.setdefault(_one_line(item.answer), {})[_one_line(item.question)] = None
    return [f"- Q: {' / '.join(asked)} / A: {answer}" for answer, asked in questions.items()]


def _fact_lines(analysis: AssistantAnalysis) -> list[str]:
    """List the facts, without one that only repeats a stage field line or item word for word.

    Args:
        analysis (AssistantAnalysis): Turn analysis.

    Returns:
        list[str]: Fact lines.
    """
    values = analysis.extracted_fields.model_dump(exclude_none=True)
    fields = {statement_key(f"{name}: {format_field_value(value)}") for name, value in values.items()}
    # A fact on a list field that is one of its items, such as "Sales" for the users, repeats it.
    # A structured item, such as a risk, read as the field line writes it.
    items = {
        (name, statement_key(format_field_value(item)))
        for name, value in values.items()
        if isinstance(value, list)
        for item in value
    }
    # The `<field>: <item>` form repeats it too, as does the field value with or without its
    # prefix, whatever its case or spacing.
    texts = {name: statement_key(format_field_value(value)) for name, value in values.items()}
    lines = []
    for item in analysis.facts:
        # A fact naming no field may still start with one: `Pitch_summary : ...`.
        field = item.field or next(
            (name for name in values if _without_field(item.statement, name) != item.statement),
            None,
        )
        stated = statement_key(_without_field(item.statement, field))
        if (
            statement_key(item.statement) in fields
            or stated == texts.get(field or "")
            or (field, stated) in items
        ):
            continue
        # A fact naming no field that is word for word a field value or a list item repeats it.
        if field is None and (stated in texts.values() or stated in {key for _, key in items}):
            continue
        lines.append(f"- {_indented(item.statement)}")
    return lines


def _without_field(statement: str, field: str | None) -> str:
    """Take the `<field>: ` prefix off a statement, whatever its case or spacing.

    Args:
        statement (str): Statement of a fact.
        field (str | None): Field the fact is on.

    Returns:
        str: The statement without the prefix.
    """
    if not field:
        return statement
    return re.sub(rf"^\s*{re.escape(field)}\s*:\s*", "", statement, flags=re.IGNORECASE)


def _stated_by(answer: str, field: str, facts: list[FactItem], value: object) -> bool:
    """Tell whether a current fact on a field says an answer given to a question on it.

    A fact on a text or list field says an answer when its text, without the `<field>: ` prefix,
    is that answer. An item of a list states no answer: chosen in answer to another question on
    the list, such as who validates among its users, it is a distinct answer. Nor does a yes or no
    field.

    Args:
        answer (str): Answer of a clarification.
        field (str): Field of the question answered.
        facts (list[FactItem]): Current facts of the stage.
        value (object): Current value of the field, as JSON.

    Returns:
        bool: True when a fact on the field states the answer, whatever its case, spacing or final
            punctuation.
    """
    key = statement_key(_one_line(answer))
    if isinstance(value, list):
        # An item of a list may answer several questions on it: the field line does not say which.
        if key in {statement_key(format_field_value(item)) for item in value}:
            return False
    elif not isinstance(value, str):
        # A yes or no field reads "Yes" or "No" by chance.
        return False
    return any(
        fact.field == field and statement_key(_without_field(fact.statement, field)) == key for fact in facts
    )


def _one_line(text: str) -> str:
    """Join the lines of a text with spaces.

    Args:
        text (str): Text, possibly on several lines.

    Returns:
        str: The text on one line.
    """
    return " ".join(line.strip() for line in text.splitlines() if line.strip())


class MarkdownRenderer:
    """Render deterministic Markdown artifacts."""

    def __init__(self, prompt_loader: PromptLoader) -> None:
        """Initialize the renderer.

        Args:
            prompt_loader: Prompt loader used to assert prompt availability.
        """
        self.prompt_loader = prompt_loader

    @staticmethod
    def _risk_lines(analysis: AssistantAnalysis) -> list[str]:
        return [
            _indented(
                f"- [{item.category}] {item.description} | impact: {item.impact} | "
                f"probability: {item.probability} | mitigation: {item.mitigation} | action: {item.action}",
            )
            for item in analysis.risks
        ]

    @staticmethod
    def _gap_lines(analysis: AssistantAnalysis) -> list[str]:
        """List what the stage still lacks once: uncertainties, then the questions to answer.

        A missing field already asked by a question is not listed again, and the options asking
        for help are left out: they are actions of the interface, not answers.

        Args:
            analysis (AssistantAnalysis): Structured assistant analysis.

        Returns:
            list[str]: Bullet lines, empty when nothing is missing.
        """
        questions = selected_questions(analysis.open_questions)
        asked = {question.field for question in questions if question.field}
        uncertainties = [
            item
            for item in analysis.uncertainties
            # A blank uncertainty says nothing.
            if item.strip()
            and ((missing := MISSING_FIELD.match(item)) is None or missing.group(1) not in asked)
        ]
        # The generic reason says nothing a blocking mark does not say already.
        generic = set(MISSING_WHY.values())
        lines = [f"- {_indented(item)}" for item in uncertainties]
        for item in questions:
            help_options = {help_option.option for help_option in item.help_options}
            answers = [option for option in item.options if option not in help_options]
            why = item.why_it_matters if item.why_it_matters and item.why_it_matters not in generic else ""
            lines.append(
                # Its own bullet tells a question from an uncertainty that quotes ` | Options: `.
                # One line: the interface hides the options of a shown question on its line.
                _one_line(
                    f"* {item.question}"
                    f"{' (blocking)' if item.blocking else ''}"
                    f"{f': {why}' if why else ''}"
                    f"{f' | Options: {"; ".join(answers)}' if answers else ''}"
                    f"{f' | Recommended: {item.recommended_option}' if item.recommended_option else ''}",
                ),
            )
        return lines

    @staticmethod
    def _part(heading: str, lines: list[str]) -> list[str]:
        """Write a part of the document, or nothing when it has nothing to say.

        Args:
            heading (str): Markdown heading line.
            lines (list[str]): Content lines.

        Returns:
            list[str]: The heading, its lines and a blank line, or no line at all.
        """
        return [heading, "", *lines, ""] if lines else []

    def render(
        self,
        *,
        stage: Stage,
        analysis: AssistantAnalysis,
        validation: StageValidationResult,
    ) -> str:
        """Render a Markdown document for one assistant turn.

        Each gap is said once, under "Open Questions and Uncertainties"; the deliverable keeps
        facts, assumptions, decisions and risks apart and leaves out a part with nothing in it.

        Args:
            stage: Processed stage.
            analysis: Structured assistant analysis.
            validation: Rule-based validation outcome.

        Returns:
            str: Rendered Markdown.
        """
        template = self.prompt_loader.markdown_prompt()
        summary = [
            *self._part(f"## {stage.label}", [analysis.summary] if analysis.summary.strip() else []),
            # A `##` section, so the questions can be commented in the interface.
            *self._part("## Open Questions and Uncertainties", self._gap_lines(analysis)),
        ]
        lines = [
            *(["# Structured Summary", "", *summary] if summary else []),
            "# Stage Deliverable",
            "",
            f"## {stage.label}",
            "",
            *self._part("### Facts", _fact_lines(analysis)),
            *self._part(
                "### Assumptions",
                [
                    f"- {_indented(item.statement)}{' (to confirm)' if item.to_confirm else ''}"
                    for item in analysis.assumptions
                ],
            ),
            *self._part(
                "### Decisions",
                [
                    f"- {_indented(item.statement)}{f' ({_indented(item.rationale)})' if item.rationale else ''}"
                    for item in analysis.decisions
                ],
            ),
            *self._part("### Risks", self._risk_lines(analysis)),
            *self._part(
                "### Stage Fields",
                [
                    # A value opening with a code block starts below its field name.
                    f"- {name}:{'' if text.startswith(chr(10)) else ' '}{_indented(text)}"
                    for name, value in analysis.extracted_fields.model_dump(exclude_none=True).items()
                    # An empty value, such as a list with no item yet, says nothing.
                    if (text := _document_value(_shown(value))).strip()
                ],
            ),
            "### Readiness",
            "",
            f"- {sum(item.passed for item in validation.readiness)}/{len(validation.readiness)} passed/total",
            *[
                f"- [{'x' if item.passed else ' '}] {item.id}: {item.message}"
                for item in validation.readiness
            ],
            # A check already states the coverage of a required field; an optional field left
            # partial has no check saying so.
            *[
                f"- {name}: {status.value}"
                for name, status in validation.coverage.items()
                if status is CoverageStatus.PARTIAL
                and all(item.id != f"field:{name}" for item in validation.readiness)
            ],
            "",
            *self._part(
                "### Clarifications",
                _clarification_lines(
                    analysis.clarifications,
                    analysis.facts,
                    analysis.extracted_fields.model_dump(mode="json"),
                ),
            ),
            "### Transition Decision",
            "",
            f"- Stage clear enough: {'yes' if validation.stage_is_clear_enough else 'no'}",
            f"- Reason: {validation.transition_decision_reason}",
        ]
        if isinstance(analysis.extracted_fields, DeliveryFields) and (
            plan := render_delivery(analysis.extracted_fields)
        ):
            lines.extend(["", plan])
        rendered = "\n".join(lines)
        return template.replace("{document}", rendered) if "{document}" in template else rendered
