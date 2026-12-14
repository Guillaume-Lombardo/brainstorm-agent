"""Render stage snapshots into localized sections and their Markdown."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, cast

from brainstorm_agent.core.document_sections import DocumentItem, ItemKind, SectionKind
from brainstorm_agent.core.elicitation import selected_questions
from brainstorm_agent.core.enums import Language
from brainstorm_agent.core.facts import statement_key
from brainstorm_agent.core.gate_questions import MISSING_WHY
from brainstorm_agent.core.language import BENCHMARK_RATIONALE
from brainstorm_agent.core.models import (
    BenchmarkSnapshot,
    CoverageStatus,
    DocumentSnapshot,
    StageValidationResult,
    StoredDocument,
)
from brainstorm_agent.core.quality_rules import legacy_passed_checks
from brainstorm_agent.core.research import BENCHMARK_DECISION_PREFIX, escape_markdown
from brainstorm_agent.core.stage_contracts import DeliveryFields
from brainstorm_agent.core.vocabulary import (
    COLON,
    COVERAGE_WORDS,
    ITEM_FIELD_LABELS,
    check_text,
    document_word,
    field_label,
    stage_heading,
)
from brainstorm_agent.services.delivery import FENCE_LINE, delivery_sections
from brainstorm_agent.services.document_sections import bullet, section, sections_markdown
from brainstorm_agent.services.research_document import benchmark_section

if TYPE_CHECKING:
    from brainstorm_agent.core.document_sections import DocumentSection
    from brainstorm_agent.core.enums import Stage
    from brainstorm_agent.core.models import (
        AssistantAnalysis,
        Clarification,
        FactItem,
        OpenQuestionItem,
        StageState,
        StepDocument,
    )
    from brainstorm_agent.core.research import Benchmark

# Uncertainty the analysis writes for a required field nobody gave yet.
MISSING_FIELD = re.compile(r"^Required field `(\w+)` is still missing\.$")
_PASSED_CHECKS = legacy_passed_checks()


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


def _field_value(value: object, language: Language, *, nested: bool = False) -> str:
    if isinstance(value, bool):
        return document_word("yes" if value else "no", language)
    if isinstance(value, list):
        texts = (_field_value(item, language, nested=True) for item in cast("list[object]", value))
        return "; ".join(text for text in texts if text.strip())
    if isinstance(value, dict):
        parts = [
            (ITEM_FIELD_LABELS[language].get(key, key), _field_value(item, language, nested=True))
            for key, item in cast("dict[str, object]", value).items()
        ]
        return ", ".join(_labelled(key, text, language) for key, text in parts if text.strip())
    text = str(value)
    # Put fences on their own lines before joining a structured item's parts.
    return f"\n{text.strip(chr(10))}\n" if nested and FENCE_LINE.search(text) else text


def _labelled(label: str, text: str, language: Language) -> str:
    gap = "" if text.startswith("\n") else " "
    return f"{label}{COLON[language]}{gap}{text}"


def _clarifications(
    clarifications: list[Clarification],
    facts: list[FactItem],
    fields: dict[str, object],
) -> list[tuple[str, str]]:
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
        list[tuple[str, str]]: Questions and answer per distinct answer no fact states, in the order answers were first
            given.
    """
    questions: dict[str, dict[str, None]] = {}
    for item in clarifications:
        if item.field is not None and _stated_by(item.answer, item.field, facts, fields.get(item.field)):
            continue
        questions.setdefault(item.answer, {})[item.question] = None
    return [(" / ".join(asked), answer) for answer, asked in questions.items()]


def _facts(facts: list[FactItem], values: dict[str, object]) -> list[str]:
    """List the facts, without one that only repeats a stage field line or item word for word.

    Args:
        facts (list[FactItem]): Saved facts.
        values (dict[str, object]): Extracted stage fields.

    Returns:
        list[str]: Retained fact statements.
    """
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
    for item in facts:
        # A fact naming no field may still start with one: `Pitch_summary : ...`.
        field = item.field or next(
            (name for name in values if _without_field(item.statement, name) != item.statement),
            None,
        )
        stated = statement_key(_without_field(item.statement, field))
        if stated == texts.get(field or "") or (field, stated) in items:
            continue
        # A fact naming no field that is word for word a field value or a list item repeats it.
        if field is None and (stated in texts.values() or stated in {key for _, key in items}):
            continue
        lines.append(item.statement)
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


def _question(item: OpenQuestionItem, language: Language) -> DocumentItem:
    mark = f" ({document_word('blocking', language)})" if item.blocking else ""
    colon = COLON[language]
    why = item.why_it_matters
    reason = f"{colon} {why}" if why and why not in MISSING_WHY.values() else ""
    help_options = {help_option.option for help_option in item.help_options}
    options = [option for option in item.options if option not in help_options]
    suffix = f" | Options{colon} {'; '.join(options)}" if options else ""
    if item.recommended_option:
        suffix += f" | {document_word('Recommended', language)}{colon} {item.recommended_option}"
    # A separate suffix lets the workspace hide options already shown in the conversation.
    return DocumentItem(
        kind=ItemKind.QUESTION,
        markdown="* " + f"{item.question}{mark}{reason}".replace("\n", "\n  "),
        question=item.question,
        answer_options=suffix.replace("\n", "\n  ") or None,
    )


def _gaps(content: AssistantAnalysis | StepDocument, language: Language) -> list[DocumentItem]:
    questions = selected_questions(content.open_questions)
    asked = {question.field for question in questions if question.field}
    gaps = []
    for item in content.uncertainties:
        if not item.strip():
            continue
        missing = MISSING_FIELD.match(item)
        if missing is None:
            gaps.append(bullet(item))
        elif (name := missing.group(1)) not in asked:
            status = COVERAGE_WORDS[language][CoverageStatus.MISSING]
            gaps.append(bullet(f"{field_label(name, language)} ({status})"))
    return [*gaps, *(_question(item, language) for item in questions)]


def _checks(validation: StageValidationResult, language: Language) -> list[DocumentItem]:
    checks = validation.readiness
    total = f"{sum(item.passed for item in checks)}/{len(checks)} {document_word('checks passed', language)}"
    required = {item.id.removeprefix("field:") for item in checks if item.id.startswith("field:")}
    return [
        bullet(total),
        *[
            bullet(
                f"[{'x' if item.passed else ' '}] "
                + check_text(
                    _PASSED_CHECKS.get(item.message, item.message) if item.passed else item.message,
                    language,
                ),
                ItemKind.CHECK,
            )
            for item in checks
        ],
        *[
            bullet(f"{field_label(name, language)} ({COVERAGE_WORDS[language][status]})")
            for name, status in validation.coverage.items()
            if status is CoverageStatus.PARTIAL and name not in required
        ],
    ]


def _transition(validation: StageValidationResult, language: Language) -> list[DocumentItem]:
    clear = document_word("yes" if validation.stage_is_clear_enough else "no", language)
    failed = [item.message for item in validation.readiness if not item.passed]
    reason = validation.transition_decision_reason
    # The default verdict joins failed checks. Each check already holds its own details.
    localized = (
        "; ".join(check_text(message, language) for message in failed)
        if failed and reason == "; ".join(failed)
        else check_text(reason, language)
    )
    return [
        bullet(_labelled(document_word("Stage clear enough", language), clear, language)),
        bullet(_labelled(document_word("Reason", language), localized, language), ItemKind.TRANSITION_REASON),
    ]


def _record_sections(
    content: AssistantAnalysis | StepDocument,
    snapshot: DocumentSnapshot,
    language: Language,
) -> list[DocumentSection]:
    values = snapshot.extracted_fields.model_dump(exclude_none=True)
    benchmark = snapshot.benchmark
    selected = (
        {
            f"{BENCHMARK_DECISION_PREFIX}{feature.id}": feature.feature
            for feature in benchmark.synthesis.features
            if feature.id in benchmark.selected_ids
        }
        if benchmark is not None
        else {}
    )
    return [
        section(
            SectionKind.FACTS,
            "Facts",
            language,
            [bullet(text) for text in _facts(content.facts, values)],
        ),
        section(
            SectionKind.ASSUMPTIONS,
            "Assumptions",
            language,
            [
                bullet(
                    item.statement
                    + (f" ({document_word('to confirm', language)})" if item.to_confirm else ""),
                )
                for item in content.assumptions
            ],
        ),
        section(
            SectionKind.DECISIONS,
            "Decisions",
            language,
            [
                bullet(
                    f"{escape_markdown(item.statement)} ({BENCHMARK_RATIONALE[language]})"
                    if selected.get(item.id) == item.statement
                    else item.statement + (f" ({item.rationale})" if item.rationale else ""),
                )
                for item in content.decisions
            ],
        ),
        section(
            SectionKind.RISKS,
            "Risks",
            language,
            [
                bullet(
                    " | ".join([
                        f"[{item.category}] {item.description}",
                        *[
                            _labelled(ITEM_FIELD_LABELS[language][key].lower(), getattr(item, key), language)
                            for key in ("impact", "probability", "mitigation", "action")
                        ],
                    ]),
                )
                for item in content.risks
            ],
        ),
        section(
            SectionKind.FIELDS,
            "Stage Fields",
            language,
            [
                bullet(_labelled(field_label(name, language), text, language))
                for name, value in values.items()
                if (text := _field_value(value, language)).strip()
            ],
        ),
        section(SectionKind.CHECKS, "Readiness", language, _checks(snapshot.validation, language)),
        section(
            SectionKind.CLARIFICATIONS,
            "Clarifications",
            language,
            [
                bullet(
                    f"Q{COLON[language]} {asked} / {document_word('A', language)}{COLON[language]} {answer}",
                )
                for asked, answer in _clarifications(snapshot.clarifications, content.facts, values)
            ],
        ),
        section(
            SectionKind.TRANSITION,
            "Transition Decision",
            language,
            _transition(snapshot.validation, language),
        ),
    ]


def _sections(
    content: AssistantAnalysis | StepDocument,
    snapshot: DocumentSnapshot,
    language: Language,
) -> list[DocumentSection]:
    stage = snapshot.validation.stage
    title = stage_heading(stage, language)
    summary = section(SectionKind.SUMMARY, "Structured Summary", language, level=1)
    if content.summary.strip():
        summary.children.append(
            section(
                SectionKind.STAGE,
                title,
                language,
                [DocumentItem(kind=ItemKind.TEXT, markdown=content.summary)],
                level=2,
            ),
        )
    if gaps := _gaps(content, language):
        heading = "Open Questions and Uncertainties"
        summary.children.append(
            section(SectionKind.OPEN_QUESTIONS, heading, language, gaps, level=2, anchor=heading),
        )
    deliverable = section(SectionKind.DELIVERABLE, "Stage Deliverable", language, level=1)
    main = section(SectionKind.STAGE, title, language, level=2, anchor=stage.label)
    main.children = [item for item in _record_sections(content, snapshot, language) if item.items]
    deliverable.children.append(main)
    if isinstance(snapshot.extracted_fields, DeliveryFields):
        for item in delivery_sections(snapshot.extracted_fields, language):
            (deliverable if item.kind is SectionKind.SLICE else main).children.append(item)
    if snapshot.benchmark is not None:
        deliverable.children.append(benchmark_section(snapshot.benchmark, language))
    return [summary, deliverable] if summary.children else [deliverable]


# Bump when a change to the Markdown renderer makes stored presentations outdated.
MARKDOWN_RENDER_VERSION = 1


class MarkdownRenderer:
    """Render new and stored stage documents through the same sections."""

    @staticmethod
    def render_key(language: Language) -> str:
        """Identify the renderer and language used for cached Markdown.

        Args:
            language (Language): Requested document language.

        Returns:
            str: Key of the current render.
        """
        return f"{MARKDOWN_RENDER_VERSION}:{language.value}"

    @staticmethod
    def render(
        *,
        stage: Stage,
        analysis: AssistantAnalysis,
        validation: StageValidationResult,
        language: Language = Language.EN,
    ) -> str:
        """Write the turn graph's Markdown output.

        Args:
            stage (Stage): Processed stage.
            analysis (AssistantAnalysis): Structured assistant analysis.
            validation (StageValidationResult): Rule-based assessment.
            language (Language): Session language.

        Returns:
            str: Localized Markdown.
        """
        snapshot = DocumentSnapshot(
            extracted_fields=analysis.extracted_fields,
            clarifications=analysis.clarifications,
            validation=validation.model_copy(update={"stage": stage}),
        )
        return sections_markdown(_sections(analysis, snapshot, language))

    @staticmethod
    def present(document: StoredDocument, language: Language) -> StoredDocument:
        """Render a version from its snapshot, or return the Markdown of a legacy version.

        Args:
            document (StoredDocument): Stored document version.
            language (Language): Requested language.

        Returns:
            StoredDocument: Public Markdown and typed sections when a snapshot is present.
        """
        if document.snapshot is None:
            return document
        sections = _sections(document, document.snapshot, language)
        return document.model_copy(update={"sections": sections, "markdown": sections_markdown(sections)})

    @staticmethod
    def new_version(
        session_id: str,
        state: StageState,
        benchmark: Benchmark | None = None,
    ) -> StoredDocument:
        """Capture the version's rendering inputs independently of future stage changes.

        Args:
            session_id (str): Session owning the document.
            state (StageState): Stage state after the change.
            benchmark (Benchmark | None): Benchmark as of this version.

        Returns:
            StoredDocument: New document ready to number and persist.
        """
        return StoredDocument(
            session_id=session_id,
            stage=state.stage,
            version=0,
            markdown=state.latest_markdown,
            summary=state.summary,
            facts=state.facts,
            assumptions=state.assumptions,
            decisions=state.decisions,
            uncertainties=state.uncertainties,
            open_questions=state.open_questions,
            risks=state.risks,
            snapshot=DocumentSnapshot(
                extracted_fields=state.extracted_fields,
                clarifications=state.clarifications,
                validation=StageValidationResult(
                    stage=state.stage,
                    coverage=state.coverage,
                    readiness=state.readiness,
                    stage_is_clear_enough=state.stage_is_clear_enough,
                    transition_decision_reason=state.transition_decision_reason,
                ),
                benchmark=BenchmarkSnapshot.capture(benchmark) if benchmark is not None else None,
            ),
        )
