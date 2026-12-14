"""Deterministic adapter used in fake mode and evaluation."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

from brainstorm_agent.core.answers import AnswerKind
from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.gate_questions import field_question
from brainstorm_agent.core.language import session_language
from brainstorm_agent.core.models import (
    AssistantAnalysis,
    AssumptionItem,
    BrainstormSessionState,
    DecisionItem,
    FactItem,
    RiskItem,
    StageState,
)
from brainstorm_agent.core.partial_coverage import PartialField
from brainstorm_agent.core.quality_rules import MINIMUM_PITCH_WORDS
from brainstorm_agent.core.stage_contracts import (
    STAGE_CONTRACTS,
    STAGE_FIELD_ALIASES,
    STAGE_MODELS,
    pitch_lines,
)
from brainstorm_agent.core.vocabulary import STAGE_NAMES, field_label
from brainstorm_agent.services.llm_help import HelpItem
from brainstorm_agent.services.markdown import format_field_value

if TYPE_CHECKING:
    from collections.abc import Callable

    from brainstorm_agent.core.answers import ChosenAnswer
    from brainstorm_agent.services.prompt_loader import PromptLoader


RISK_PART_COUNT = 5
# Deterministic help of the fake adapter.
FAKE_SUGGESTION = {Language.EN: "Proposed answer {n}", Language.FR: "Réponse proposée {n}"}
FAKE_SIMPLER = {Language.EN: "Simply put: {question}", Language.FR: "En bref : {question}"}
# Deterministic summary and reply of the fake analysis.
FAKE_SUMMARY = {
    Language.EN: "{stage} covers so far: {fields}.",
    Language.FR: "{stage} couvre pour l'instant : {fields}.",
}
FAKE_EMPTY_SUMMARY = {
    Language.EN: "{stage} still needs clarification.",
    Language.FR: "{stage} demande encore des précisions.",
}
FAKE_BLOCKED_REPLY = {
    Language.EN: "Please answer the blocking questions so we can continue this stage.",
    Language.FR: "Répondez aux questions bloquantes pour poursuivre cette étape.",
}
FAKE_PITCH_NOTES = {
    Language.EN: {
        "ambiguities": "No ambiguity identified.",
        "missing_information": "No missing information identified.",
    },
    Language.FR: {
        "ambiguities": "Aucune ambiguïté relevée.",
        "missing_information": "Aucune information manquante relevée.",
    },
}
# The offline adapter simulates a gap for generic statements of intent. Match the
# whole pitch so a concrete explanation following such an introduction still counts.
_VAGUE_INTENT = re.compile(
    r"(?:(?:we want|i want|an app) to (?:make (?:something|things) better|improve (?:something|things))"
    r"|(?:nous voulons|je veux|on veut|une application pour) améliorer (?:quelque chose|les choses))[.!]?",
    re.IGNORECASE,
)
FAKE_PITCH_GAP = {
    Language.EN: "Who has which problem, and what should change for them?",
    Language.FR: "Qui rencontre quel problème et quel résultat vise-t-on pour ces personnes ?",
}
FAKE_SHORT_PITCH = {
    Language.EN: "The idea needs more detail in the pitch (at least five words).",
    Language.FR: "L'idée doit être précisée dans le pitch (au moins cinq mots).",
}
FAKE_CLEAR_REPLY = {
    Language.EN: "{stage} is clear enough. We can move to the next stage.",
    Language.FR: "{stage} est assez clair. Nous pouvons passer à l'étape suivante.",
}


def _pitch_notes_for(pitch: str, language: Language) -> dict[str, str]:
    """Derive pitch notes for short pitches and generic statements of intent.

    Args:
        pitch (str): Pitch summary.
        language (Language): Session language.

    Returns:
        dict[str, str]: Default values of the analysis fields.
    """
    notes = {"clear_points": pitch, **FAKE_PITCH_NOTES[language]}
    if len(pitch.split()) < MINIMUM_PITCH_WORDS:
        notes["missing_information"] = FAKE_SHORT_PITCH[language]
    elif _VAGUE_INTENT.fullmatch(pitch):
        notes["missing_information"] = FAKE_PITCH_GAP[language]
    return notes


def _pitch_notes(
    fields: dict[str, Any],
    previous: dict[str, Any],
    language: Language,
) -> dict[str, str]:
    """Refresh generated pitch notes and retain explicit analysis fields.

    Args:
        fields (dict[str, Any]): Fields given on this turn, updated in place.
        previous (dict[str, Any]): Fields from the stored stage.
        language (Language): Session language.

    Returns:
        dict[str, str]: Generated notes to omit from the facts and uncertainties.
    """
    before = previous.get("pitch_summary") or ""
    if not (pitch := fields.get("pitch_summary", before)):
        return {}
    notes = _pitch_notes_for(pitch, language)
    old_notes = [_pitch_notes_for(before, lang) for lang in Language]
    # Before short pitches had their own note, fake mode used the same default at any length.
    old_notes.extend(FAKE_PITCH_NOTES.values())
    generated = {}
    for name, note in notes.items():
        stored = previous.get(name)
        if name not in fields and (stored is None or any(stored == [old.get(name)] for old in old_notes)):
            fields[name] = [note]
            if name != "clear_points":
                generated[name] = note
    return generated


def _split_items(raw: str, field_name: str) -> list[str]:
    """Split a semi-structured list field.

    Args:
        raw (str): Raw delimited string.
        field_name (str): Field whose entries are being read.

    Returns:
        list[str]: Parsed item list.
    """
    # A comma between digits in a target such as 12,5 % belongs to the number.
    separator = r";|(?<!\d),|,(?!\d)" if field_name == "measurable_objectives" else r"[;,]"
    return [item.strip() for item in re.split(separator, raw) if item.strip()]


def _risk_item_from_mapping(item: dict[str, object]) -> RiskItem:
    """Build a risk item from a mapping payload.

    Args:
        item: Mapping payload for one risk.

    Returns:
        RiskItem: Parsed risk item.
    """
    mitigation = str(item.get("mitigation", "TBD"))
    return RiskItem(
        category=str(item.get("category", "general")),
        description=str(item.get("description", "")),
        impact=str(item.get("impact", "medium")),
        probability=str(item.get("probability", "medium")),
        mitigation=mitigation,
        action=str(item.get("action", mitigation)),
    )


@dataclass
class FakeBrainstormLLM:
    """Deterministic fallback implementation for tests and local runs."""

    prompt_loader: PromptLoader
    scripted_responses: list[AssistantAnalysis] = field(default_factory=list)
    scripted_response_loader: Callable[[], AssistantAnalysis] | None = None

    def _next_scripted_response(self) -> AssistantAnalysis | None:
        """Consume the next configured response, loading it on demand.

        Returns:
            AssistantAnalysis | None: Scripted analysis, if one is configured.
        """
        if load_response := self.scripted_response_loader:
            self.scripted_response_loader = None
            return load_response()
        return self.scripted_responses.pop(0) if self.scripted_responses else None

    async def analyze(
        self,
        *,
        stage: Stage,
        user_message: str,
        session_state: BrainstormSessionState,
        current_stage_state: StageState | None,
        language: Language | None = None,
    ) -> AssistantAnalysis:
        """Produce a deterministic structured analysis.

        Args:
            stage (Stage): Active stage.
            user_message (str): Latest user message.
            session_state (BrainstormSessionState): Current session state.
            current_stage_state (StageState | None): Current stage state snapshot.
            language (Language | None): Session language, detected from the message when absent.

        Returns:
            AssistantAnalysis: Deterministic analysis payload.
        """
        if response := self._next_scripted_response():
            return response
        previous = (
            current_stage_state.extracted_fields.model_dump(exclude_none=True) if current_stage_state else {}
        )
        self.prompt_loader.system_prompt()
        self.prompt_loader.stage_prompt(stage)
        extracted_fields: dict[str, Any] = {}
        for field_name, extracted in self._labelled_fields(stage, user_message).items():
            if field_name == "slices":
                extracted_fields[field_name] = json.loads(extracted)
            elif field_name == "event_storming_relevant":
                extracted_fields[field_name] = extracted.lower() in {"true", "yes", "1", "relevant"}
            elif field_name == "risks_by_category":
                extracted_fields[field_name] = self._parse_risk_lines(extracted)
            elif field_name in {
                "pitch_summary",
                "problem_statement",
                "business_goal",
                "not_relevant_reason",
                "five_w_one_h",
            }:
                extracted_fields[field_name] = extracted
            else:
                extracted_fields[field_name] = _split_items(extracted, field_name)

        language = language or session_language(user_message, session_state.transcript)
        analysis_notes = (
            _pitch_notes(extracted_fields, previous, language) if stage is Stage.STAGE_0_PITCH else {}
        )
        extracted_fields = self._backlog_fields(stage, {**previous, **extracted_fields})
        facts = [
            FactItem(statement=f"{field_name}: {format_field_value(value)}", field=field_name)
            for field_name, value in extracted_fields.items()
            if field_name not in {"hypotheses", "risks_by_category"}
            and value != [analysis_notes.get(field_name)]
        ]
        assumptions = [
            AssumptionItem(statement=item) for item in self._as_list(extracted_fields.get("hypotheses"))
        ]
        decisions = [
            DecisionItem(statement=item) for item in self._as_list(extracted_fields.get("deliverables"))
        ]
        risks = self._build_risks(extracted_fields)
        missing_fields = [
            field_name
            for field_name in STAGE_CONTRACTS[stage].required_fields
            if field_name not in extracted_fields
        ]
        open_questions = [field_question(name, language=language) for name in missing_fields]
        gaps = []
        if stage is Stage.STAGE_0_PITCH and _VAGUE_INTENT.fullmatch(
            extracted_fields.get("pitch_summary") or "",
        ):
            gaps.append(PartialField(field="pitch_summary", detail=FAKE_PITCH_GAP[language]))
        uncertainties = []
        for name in ("ambiguities", "missing_information"):
            uncertainties.extend(
                item for item in self._as_list(extracted_fields.get(name)) if item != analysis_notes.get(name)
            )
        uncertainties.extend(
            [f"Required field `{field_name}` is still missing." for field_name in missing_fields],
        )
        return AssistantAnalysis(
            resolved_question_ids=[item.id for item in current_stage_state.open_questions]
            if current_stage_state
            else [],
            stage=stage,
            summary=self._build_summary(stage, extracted_fields, language),
            assistant_message="",
            facts=facts,
            assumptions=assumptions,
            decisions=decisions,
            uncertainties=uncertainties,
            open_questions=open_questions,
            risks=risks,
            extracted_fields=STAGE_MODELS[stage].model_validate(extracted_fields),
            partial_fields=gaps,
            stage_is_clear_enough=not open_questions and not gaps,
            transition_decision_reason=(
                "The fake analysis still needs mandatory clarifications."
                if open_questions or gaps
                else "The fake analysis found no missing blocking field."
            ),
        )

    async def challenge(
        self,
        *,
        stage: Stage,
        analysis: AssistantAnalysis,
    ) -> AssistantAnalysis:
        """Refine fake analysis with contradiction signals.

        Args:
            stage: Active stage.
            analysis: Current analysis payload.

        Returns:
            AssistantAnalysis: Refined analysis payload.
        """
        del stage
        self.prompt_loader.contradiction_prompt()
        if not analysis.uncertainties and analysis.open_questions:
            analysis.uncertainties.append("Blocking questions remain unresolved.")
        return analysis

    @staticmethod
    def _labelled_fields(stage: Stage, text: str) -> dict[str, str]:
        """Read labelled values, including a pitch supplied on the following line.

        Args:
            stage (Stage): Stage defining the labels.
            text (str): Turn supplied to the offline adapter.

        Returns:
            dict[str, str]: Values by canonical field name.
        """
        if stage is Stage.STAGE_0_PITCH:
            return {name: value for name, value in pitch_lines(text) if name}
        aliases = {alias: name for name, names in STAGE_FIELD_ALIASES[stage].items() for alias in names}
        fields = {}
        for line in text.splitlines():
            label, colon, value = line.partition(":")
            if colon and (name := aliases.get(label.strip().casefold())):
                fields.setdefault(name, value.strip())
        return fields

    @staticmethod
    def _as_list(value: object) -> list[str]:
        if value is None:
            return []
        if isinstance(value, list):
            return [str(item) for item in value if str(item).strip()]
        return [str(value)]

    @staticmethod
    def _parse_risk_lines(extracted: str) -> list[dict[str, str]]:
        risks = []
        for chunk in [part.strip() for part in extracted.split(";") if part.strip()]:
            parts = [item.strip() for item in chunk.split("|")]
            if len(parts) != RISK_PART_COUNT:
                continue
            risks.append(
                {
                    "category": parts[0],
                    "description": parts[1],
                    "impact": parts[2],
                    "probability": parts[3],
                    "mitigation": parts[4],
                    "action": parts[4],
                },
            )
        return risks

    @staticmethod
    def _build_risks(extracted_fields: dict[str, object]) -> list[RiskItem]:
        risks_payload = extracted_fields.get("risks_by_category", [])
        if not isinstance(risks_payload, list):
            return []
        return [
            _risk_item_from_mapping(cast("dict[str, object]", item))
            for item in risks_payload
            if isinstance(item, dict)
        ]

    @staticmethod
    def _build_summary(stage: Stage, extracted_fields: dict[str, object], language: Language) -> str:
        """Sum the stage up in the session language, naming the fields given by their labels.

        Args:
            stage (Stage): Processed stage.
            extracted_fields (dict[str, object]): Fields the scripted analysis read.
            language (Language): Session language.

        Returns:
            str: One-sentence summary.
        """
        name = STAGE_NAMES[language][stage]
        if extracted_fields:
            labels = ", ".join(field_label(field, language) for field in extracted_fields)
            return FAKE_SUMMARY[language].format(stage=name, fields=labels)
        return FAKE_EMPTY_SUMMARY[language].format(stage=name)

    @staticmethod
    def _backlog_fields(stage: Stage, fields: dict[str, Any]) -> dict[str, Any]:
        """Convert explicit fake backlog strings into identified entries.

        Args:
            stage (Stage): Active stage.
            fields (dict[str, Any]): Parsed fixture fields.

        Returns:
            dict[str, Any]: Fields matching the backlog contract.
        """
        if stage is Stage.STAGE_6_BACKLOG_SYNTHESIS:
            return {
                key: [{"statement": value} if isinstance(value, str) else value for value in values]
                for key, values in fields.items()
            }
        return fields

    @staticmethod
    async def reply(
        *,
        stage: Stage,
        analysis: AssistantAnalysis,
        user_message: str,
        language: Language | None = None,
    ) -> str:
        """Return a fake or scripted reply and the selected questions as a Markdown list.

        The deterministic reply reads the validated gate, and the interface shows the options.

        Args:
            stage (Stage): Processed stage.
            analysis (AssistantAnalysis): Validated state with the selected questions.
            user_message (str): Latest user text, unused by the scripted reply.
            language (Language | None): Session language, detected from the user text when absent.

        Returns:
            str: Deterministic Markdown reply.
        """
        language = language or session_language(user_message, [])
        message = analysis.assistant_message or (
            FAKE_CLEAR_REPLY[language].format(stage=STAGE_NAMES[language][stage])
            if analysis.stage_is_clear_enough
            else FAKE_BLOCKED_REPLY[language]
        )
        questions = [f"- **{item.question}**" for item in analysis.open_questions]
        return "\n\n".join([message, *(["\n".join(questions)] if questions else [])])

    async def help_questions(
        self,
        *,
        stage: Stage,
        requests: list[ChosenAnswer],
        analysis: AssistantAnalysis,
        language: Language,
        previous_stages: dict[str, Any] | None = None,
    ) -> list[HelpItem]:
        """Return numbered candidate answers or a prefixed wording, deterministically.

        Args:
            stage (Stage): Processed stage, unused.
            requests (list[ChosenAnswer]): Help requests.
            analysis (AssistantAnalysis): Current analysis, unused.
            language (Language): Session language.
            previous_stages (dict[str, Any] | None): Summary and fields of earlier stages, unused.

        Returns:
            list[HelpItem]: One item per request.
        """
        del stage, analysis, previous_stages
        self.prompt_loader.question_help_prompt()
        return [
            HelpItem(
                question_id=item.question_id,
                question="",
                options=[FAKE_SUGGESTION[language].format(n=n) for n in (1, 2, 3)],
            )
            if item.kind is AnswerKind.SUGGEST
            else HelpItem(
                question_id=item.question_id,
                question=FAKE_SIMPLER[language].format(question=item.question),
                options=[],
            )
            for item in requests
        ]
