"""LLM adapters for stage analysis."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol, cast, runtime_checkable

from openai import AsyncOpenAI, pydantic_function_tool
from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

from brainstorm_agent.core.answers import AnswerKind, usable_help
from brainstorm_agent.core.enums import ChallengePass, Language, LLMMode, Stage, StructuredOutputMode
from brainstorm_agent.core.gate_questions import field_question
from brainstorm_agent.core.language import session_language
from brainstorm_agent.core.models import (
    INVALIDATED,
    AssistantAnalysis,
    AssumptionItem,
    BrainstormSessionState,
    DecisionItem,
    FactItem,
    RiskItem,
    StageState,
)
from brainstorm_agent.core.partial_coverage import PartialCoverage, PartialField
from brainstorm_agent.core.quality_rules import reference_catalog
from brainstorm_agent.core.stage_contracts import STAGE_CONTRACTS, STAGE_FIELD_ALIASES, STAGE_MODELS
from brainstorm_agent.core.validation import validate_stage
from brainstorm_agent.core.vocabulary import STAGE_NAMES, field_label
from brainstorm_agent.exceptions import LLMResponseError
from brainstorm_agent.logging import get_logger
from brainstorm_agent.services.markdown import format_field_value

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

    from openai.types.chat import ChatCompletionMessageParam

    from brainstorm_agent.core.answers import ChosenAnswer
    from brainstorm_agent.services.prompt_loader import PromptLoader
    from brainstorm_agent.settings import Settings


# Analysis fields the server fills or overwrites on every turn: asking the provider for them
# only adds output tokens, hence latency.
SERVER_OWNED_FIELDS = frozenset({
    "stage",
    "prompt_tokens",
    "completion_tokens",
    "clarifications",
    "assistant_message",
    "stage_is_clear_enough",
    "transition_decision_reason",
})
# Parts of the accumulated stage state that repeat the conversation or what the context already
# carries. The structured fields and items are the synthetic document: they stay.
STATE_FIELDS_OUT_OF_CONTEXT = frozenset({
    "assistant_message",
    "clarifications",
    "coverage",
    "latest_markdown",
    "question_help",
    "readiness",
    "stage_is_clear_enough",
    "stale",
    "transition_decision_reason",
    "updated_at",
})
RISK_PART_COUNT = 5
# Deterministic help of the fake adapter.
FAKE_SUGGESTION = {Language.EN: "Proposed answer {n}", Language.FR: "Réponse proposée {n}"}
FAKE_SIMPLER = {Language.EN: "Simply put: {question}", Language.FR: "En bref : {question}"}
LANGUAGE_NAMES = {Language.EN: "English", Language.FR: "French"}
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
FAKE_CLEAR_REPLY = {
    Language.EN: "{stage} is clear enough. We can move to the next stage.",
    Language.FR: "{stage} est assez clair. Nous pouvons passer à l'étape suivante.",
}


def _split_items(raw: str) -> list[str]:
    """Split a semi-structured list field.

    Args:
        raw: Raw delimited string.

    Returns:
        list[str]: Parsed item list.
    """
    items = [part.strip() for chunk in raw.split(";") for part in chunk.split(",")]
    return [item for item in items if item]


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


# Question fields the server derives: a provider never writes them.
SERVER_QUESTION_FIELDS = frozenset({"help_options"})
SERVER_DEFINITIONS = frozenset({"HelpOption", "HelpKind"})


def _strip_gate_metadata(value: object) -> None:
    """Remove application-only metadata and server-derived fields from the provider schema.

    Args:
        value (object): Schema tree modified in place.
    """
    if isinstance(value, dict):
        node = cast("dict[str, object]", value)
        node.pop("gate_required", None)
        properties = node.get("properties")
        if isinstance(properties, dict) and SERVER_QUESTION_FIELDS & properties.keys():
            fields = cast("dict[str, object]", properties)
            for name in SERVER_QUESTION_FIELDS:
                fields.pop(name, None)
            if isinstance(required := node.get("required"), list):
                node["required"] = [name for name in required if name not in SERVER_QUESTION_FIELDS]
        if isinstance(definitions := node.get("$defs"), dict):
            for name in SERVER_DEFINITIONS:
                cast("dict[str, object]", definitions).pop(name, None)
        for child in value.values():
            _strip_gate_metadata(child)
    elif isinstance(value, list):
        for child in value:
            _strip_gate_metadata(child)


def _drop_server_fields(schema: dict[str, Any], model: type[BaseModel]) -> dict[str, Any]:
    """Leave the server-owned analysis fields out of a provider-facing schema.

    Args:
        schema (dict[str, Any]): JSON schema of the model.
        model (type[BaseModel]): Output contract.

    Returns:
        dict[str, Any]: Schema limited to what the provider must answer.
    """
    if not issubclass(model, AssistantAnalysis):
        return schema
    definitions = {
        name: value for name, value in schema["$defs"].items() if name not in {"Clarification", "Stage"}
    }
    return {
        **schema,
        "$defs": definitions,
        "properties": {
            name: value for name, value in schema["properties"].items() if name not in SERVER_OWNED_FIELDS
        },
        "required": [name for name in schema["required"] if name not in SERVER_OWNED_FIELDS],
    }


def _held_transcript(
    transcript: list[dict[str, str]],
    stage: Stage,
    earlier: dict[str, StageState],
) -> list[dict[str, str]]:
    """Keep the exchanges of the stage being worked on and of the earlier stages that still hold.

    An exchange of a stale or a later stage would bring back answers the session no longer holds,
    and so would one a reopening or a benchmark invalidated. An exchange saved before exchanges carried their stage is left out: nothing tells that its stage
    still holds, and the structured state already carries what it established.

    Args:
        transcript (list[dict[str, str]]): Bounded conversation transcript.
        stage (Stage): Stage being worked on.
        earlier (dict[str, StageState]): Earlier stages that still hold, by stage key.

    Returns:
        list[dict[str, str]]: Exchanges that may ground the analysis, in order.
    """
    held = {stage.value, *earlier}
    return [item for item in transcript if item.get("stage") in held and INVALIDATED not in item]


def _provider_schema(schema: dict[str, Any], model: type[BaseModel]) -> dict[str, Any]:
    """Give a provider the schema of what it must write, and nothing the server owns.

    Args:
        schema (dict[str, Any]): JSON schema of the model.
        model (type[BaseModel]): Output contract.

    Returns:
        dict[str, Any]: Schema the prompt and the structured output options both use.
    """
    limited = _drop_server_fields(schema, model)
    _strip_gate_metadata(limited)
    return limited


def _language_rule(language: Language | None) -> list[str]:
    """State the session language: context in another language must not change it.

    Args:
        language (Language | None): Session language.

    Returns:
        list[str]: Prompt instruction, empty when the language is unknown.
    """
    if language is None:
        return []
    return [
        (
            f"Session language: {LANGUAGE_NAMES[language]}. Write every text, including questions, reasons "
            "and options, in this language, whatever the language of the context, unless the user "
            "writes in another one."
        ),
    ]


def _unfenced(content: str) -> str:
    """Drop the Markdown code fence some providers put around their JSON.

    Args:
        content (str): Raw provider text.

    Returns:
        str: Fenced content, or the text unchanged without a fence.
    """
    text = content.strip()
    if not (text.startswith("```") and text.endswith("```")):
        return content
    return text.removeprefix("```").removeprefix("json").removesuffix("```")


def _analysis_context(analysis: AssistantAnalysis, *, exclude: set[str] | None = None) -> str:
    """Serialize analysis for prompts that use textual partial reasons.

    Args:
        analysis (AssistantAnalysis): Typed graph analysis.
        exclude (set[str] | None): Fields omitted from this prompt.

    Returns:
        str: JSON in the provider's analysis format.
    """
    data = analysis.model_dump(mode="json", exclude=exclude)
    data["partial_fields"] = [
        {"field": item.field, "reason": item.reason} for item in analysis.partial_fields
    ]
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


class ProviderPartialField(BaseModel):
    """Textual gap returned by the extraction prompt."""

    model_config = ConfigDict(extra="forbid")
    field: str
    reason: str = Field(min_length=1)


def decode_provider_partial_fields(items: list[object]) -> list[PartialField]:
    """Decode textual provider gaps alongside typed entries from replay fixtures.

    Args:
        items (list[object]): Legacy provider entries or typed coverage.

    Returns:
        list[PartialField]: Typed coverage with echoed proposal markers removed.
    """
    fields = []
    for item in items:
        if isinstance(item, dict) and item.keys() == {"field", "reason"}:
            legacy = ProviderPartialField.model_validate(item)
            # The provider may echo the server's proposal marker from the current state.
            detail = PartialCoverage.model_validate(legacy.reason).detail
            if detail is not None:
                fields.append(PartialField(field=legacy.field, detail=detail))
        else:
            fields.append(PartialField.model_validate(item))
    return fields


@runtime_checkable
class StreamingReply(Protocol):
    """Optional incremental conversational provider capability."""

    def stream_reply(
        self,
        *,
        stage: Stage,
        analysis: AssistantAnalysis,
        user_message: str,
        language: Language | None = None,
    ) -> AsyncIterator[str]:
        """Return provider deltas as they arrive.

        Args:
            stage (Stage): Processed stage.
            analysis (AssistantAnalysis): Validated state.
            user_message (str): Latest user input.
            language (Language | None): Session language.

        Returns:
            AsyncIterator[str]: Incremental conversational text.
        """
        ...


class BrainstormLLM(Protocol):
    """Async provider boundary."""

    async def analyze(
        self,
        *,
        stage: Stage,
        user_message: str,
        session_state: BrainstormSessionState,
        current_stage_state: StageState | None,
        language: Language | None = None,
    ) -> AssistantAnalysis:
        """Extract a typed patch."""

    async def challenge(self, *, stage: Stage, analysis: AssistantAnalysis) -> AssistantAnalysis:
        """Return findings without rewriting business values."""

    async def reply(
        self,
        *,
        stage: Stage,
        analysis: AssistantAnalysis,
        user_message: str,
        language: Language | None = None,
    ) -> str:
        """Generate a conversational reply."""

    async def help_questions(
        self,
        *,
        stage: Stage,
        requests: list[ChosenAnswer],
        analysis: AssistantAnalysis,
        language: Language,
        previous_stages: dict[str, Any] | None = None,
    ) -> list[HelpItem]:
        """Suggest candidate answers or a simpler wording for the requested questions."""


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
            stage: Active stage.
            user_message: Latest user message.
            session_state: Current session state.
            current_stage_state: Current stage state snapshot.
            language: Session language, detected from the message when absent.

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
        aliases = STAGE_FIELD_ALIASES[stage]
        extracted_fields: dict[str, Any] = {}
        normalized_lines = [line.strip() for line in user_message.splitlines() if line.strip()]

        for field_name, field_aliases in aliases.items():
            extracted = self._extract_by_alias(normalized_lines, field_aliases)
            if extracted is None:
                continue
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
                extracted_fields[field_name] = _split_items(extracted)

        extracted_fields = {**previous, **extracted_fields}
        extracted_fields = self._backlog_fields(stage, extracted_fields)
        facts = [
            FactItem(statement=f"{field_name}: {format_field_value(value)}", field=field_name)
            for field_name, value in extracted_fields.items()
            if field_name not in {"hypotheses", "risks_by_category"}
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
        language = language or session_language(user_message, session_state.transcript)
        open_questions = [field_question(name, language=language) for name in missing_fields]
        uncertainties = []
        if "ambiguities" in extracted_fields:
            uncertainties.extend(self._as_list(extracted_fields["ambiguities"]))
        if "missing_information" in extracted_fields:
            uncertainties.extend(self._as_list(extracted_fields["missing_information"]))
        uncertainties.extend(
            [f"Required field `{field_name}` is still missing." for field_name in missing_fields],
        )
        reason = (
            "The fake analysis still needs mandatory clarifications."
            if open_questions
            else "The fake analysis found no missing blocking field."
        )
        assistant_message = (
            FAKE_BLOCKED_REPLY[language]
            if open_questions
            else FAKE_CLEAR_REPLY[language].format(stage=STAGE_NAMES[language][stage])
        )
        return AssistantAnalysis(
            resolved_question_ids=[item.id for item in current_stage_state.open_questions]
            if current_stage_state
            else [],
            stage=stage,
            summary=self._build_summary(stage, extracted_fields, language),
            assistant_message=assistant_message,
            facts=facts,
            assumptions=assumptions,
            decisions=decisions,
            uncertainties=uncertainties,
            open_questions=open_questions,
            risks=risks,
            extracted_fields=STAGE_MODELS[stage].model_validate(extracted_fields),
            stage_is_clear_enough=not open_questions,
            transition_decision_reason=reason,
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
    def _extract_by_alias(lines: list[str], aliases: tuple[str, ...]) -> str | None:
        for line in lines:
            if ":" not in line:
                continue
            key, value = line.split(":", maxsplit=1)
            if key.strip().lower() in aliases:
                return value.strip()
        return None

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
        """Return the scripted reply and the selected questions as a Markdown list.

        The answer options are left out: the interface shows them as buttons under the reply.

        Args:
            stage (Stage): Processed stage.
            analysis (AssistantAnalysis): Validated state with the selected questions.
            user_message (str): Latest user text, unused by the scripted reply.
            language (Language | None): Session language, unused by the scripted reply.

        Returns:
            str: Deterministic Markdown reply.
        """
        del stage, user_message, language
        questions = [f"- **{item.question}**" for item in analysis.open_questions]
        return "\n\n".join([analysis.assistant_message, *(["\n".join(questions)] if questions else [])])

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


@dataclass
class OpenAICompatibleBrainstormLLM:
    """Async structured extraction, optional findings and streamable reply."""

    client: AsyncOpenAI
    settings: Settings
    prompt_loader: PromptLoader

    @staticmethod
    def _invalid_response(message: str) -> None:
        raise ValueError(message)

    @staticmethod
    def _stage_error() -> str:
        return "The analysis stage must match the active stage"

    @staticmethod
    def _truncated_error() -> str:
        return "Response truncated or refused"

    @classmethod
    def _parse_structured_response(
        cls,
        model: type[BaseModel],
        content: str,
        stage: Stage,
        finish_reason: str,
    ) -> BaseModel:
        """Validate provider content and server-selected stage.

        Args:
            model (type[BaseModel]): Output contract.
            content (str): Provider JSON.
            stage (Stage): Expected stage.
            finish_reason (str): Provider completion status.

        Returns:
            BaseModel: Validated structured output.
        """
        if finish_reason not in {"stop", "tool_calls"}:
            cls._invalid_response(cls._truncated_error())
        parsed = model.model_validate_json(_unfenced(content))
        if isinstance(parsed, AssistantAnalysis) and parsed.stage is not stage:
            cls._invalid_response(cls._stage_error())
        return parsed

    async def _structured(
        self,
        *,
        stage: Stage,
        model: type[BaseModel],
        prompt: str,
        usage: AssistantAnalysis | None = None,
        check: Callable[[BaseModel], None] | None = None,
    ) -> BaseModel:
        """Request structured output with one bounded validation repair.

        Args:
            stage (Stage): Active stage.
            model (type[BaseModel]): Output contract.
            prompt (str): Task and context.
            usage (AssistantAnalysis | None): Mutable usage accumulator.
            check (Callable[[BaseModel], None] | None): Rule beyond the schema, raising
                `ValueError` with a message for the repair; it must not quote user content.

        Returns:
            BaseModel: Validated provider output.

        Raises:
            LLMResponseError: If output is still invalid after repair.
            AssertionError: If the bounded retry loop terminates unexpectedly.
        """
        messages: list[ChatCompletionMessageParam] = [
            {"role": "system", "content": self.prompt_loader.system_prompt()},
            {"role": "user", "content": prompt},
        ]
        schema = _provider_schema(
            cast("dict[str, Any]", pydantic_function_tool(model)["function"]["parameters"]),
            model,
        )
        options: Any
        if self.settings.llm_output_mode is StructuredOutputMode.TOOL:
            options = {
                "tools": [
                    {
                        "type": "function",
                        "function": {"name": "submit_analysis", "strict": True, "parameters": schema},
                    },
                ],
                "tool_choice": {"type": "function", "function": {"name": "submit_analysis"}},
            }
        elif self.settings.llm_output_mode is StructuredOutputMode.JSON_OBJECT:
            options = {"response_format": {"type": "json_object"}}
        else:
            options = {
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {"name": model.__name__, "strict": True, "schema": schema},
                },
            }
        for attempt in range(2):
            async with asyncio.timeout(self.settings.openai_timeout_seconds):
                completion = await self.client.chat.completions.create(
                    model=self.settings.model_name,
                    messages=messages,
                    max_tokens=self.settings.llm_max_tokens,
                    **cast("Any", options),
                )
            if usage is not None and completion.usage:
                usage.prompt_tokens += completion.usage.prompt_tokens
                usage.completion_tokens += completion.usage.completion_tokens
            message = completion.choices[0].message
            content = message.content or ""
            if self.settings.llm_output_mode is StructuredOutputMode.TOOL and message.tool_calls:
                content = cast("Any", message.tool_calls[0]).function.arguments
            try:
                parsed = self._parse_structured_response(
                    model,
                    content,
                    stage,
                    completion.choices[0].finish_reason,
                )
                if check is not None:
                    check(parsed)
            except (ValueError, ValidationError) as exc:
                # Error types only: the messages quote model output, hence user content.
                get_logger(__name__).warning(
                    "llm_output_rejected",
                    stage=stage.value,
                    attempt=attempt + 1,
                    finish_reason=completion.choices[0].finish_reason,
                    errors=sorted({item["type"] for item in exc.errors()})
                    if isinstance(exc, ValidationError)
                    else [str(exc)],
                )
                if attempt:
                    raise LLMResponseError(
                        stage=stage.value,
                        message="Invalid structured output after one retry. Check LLM_OUTPUT_MODE and model schema support; retry the turn.",
                        raw_output_excerpt="",
                    ) from exc
                messages.append({
                    "role": "user",
                    "content": f"Validation error: {exc}. Return a corrected JSON object using this schema: {json.dumps(schema)}",
                })
            else:
                return parsed
        raise AssertionError

    async def analyze(
        self,
        *,
        stage: Stage,
        user_message: str,
        session_state: BrainstormSessionState,
        current_stage_state: StageState | None,
        language: Language | None = None,
    ) -> AssistantAnalysis:
        """Extract a bounded typed patch from conversation context.

        Args:
            stage (Stage): Active stage.
            user_message (str): Latest user message.
            session_state (BrainstormSessionState): Session snapshot.
            current_stage_state (StageState | None): Accumulated active state.
            language (Language | None): Session language.

        Returns:
            AssistantAnalysis: Validated patch and actual usage.
        """
        model = create_model(
            f"{STAGE_MODELS[stage].__name__}Analysis",
            __base__=AssistantAnalysis,
            stage=(Stage, stage),
            assistant_message=(str, ""),
            extracted_fields=(STAGE_MODELS[stage], ...),
            partial_fields=(list[ProviderPartialField], Field(default_factory=list)),
        )
        current = (
            current_stage_state.model_dump(mode="json", exclude=set(STATE_FIELDS_OUT_OF_CONTEXT))
            if current_stage_state
            else {}
        )
        if current_stage_state:
            current["partial_fields"] = {
                name: entry.reason for name, entry in current_stage_state.partial_fields.items()
            }
        earlier = session_state.earlier_stage_states(stage)
        context = {
            "current": current,
            "coverage": validate_stage(
                stage=stage,
                extracted_fields=current.get("extracted_fields", {}),
                open_questions=[],
                partial_fields=current_stage_state.partial_fields if current_stage_state else None,
            ).model_dump(mode="json")["coverage"],
            # Only earlier stages that still hold ground the analysis (`earlier_stage_states`).
            "reference_catalog": reference_catalog({
                key: value.extracted_fields.model_dump(exclude_none=True) for key, value in earlier.items()
            }),
            "previous_fields": {
                key: value.extracted_fields.model_dump(exclude_none=True) for key, value in earlier.items()
            },
            "transcript": _held_transcript(session_state.transcript, stage, earlier)[
                -self.settings.llm_context_turns :
            ]
            if self.settings.llm_context_turns
            else [],
            "previous_stages": {key: value.summary for key, value in earlier.items()},
        }
        prompt = "\n\n".join([
            self.prompt_loader.stage_prompt(stage),
            self.prompt_loader.completeness_prompt(),
            json.dumps(_provider_schema(model.model_json_schema(), model)),
            json.dumps(context),
            *_language_rule(language),
            user_message,
        ])
        usage = AssistantAnalysis(stage=stage, summary="", assistant_message="")
        # The selected stage is supplied by the server, never inferred from model text.
        result = await self._structured(stage=stage, model=model, prompt=prompt, usage=usage)
        data = result.model_dump()
        # A fact whose field the provider left out is bound later by its text; an explicit null
        # is not: keep the key out of the dump when the provider did.
        for item, dumped in zip(getattr(result, "facts", []), data.get("facts", []), strict=True):
            if "field" not in item.model_fields_set:
                dumped.pop("field", None)
        data["partial_fields"] = decode_provider_partial_fields(data["partial_fields"])
        analysis = AssistantAnalysis.model_validate({**data, "stage": stage})
        analysis.prompt_tokens = usage.prompt_tokens
        analysis.completion_tokens = usage.completion_tokens
        return analysis

    async def challenge(self, *, stage: Stage, analysis: AssistantAnalysis) -> AssistantAnalysis:
        """Append optional findings; preserve the extracted business state.

        Args:
            stage (Stage): Active stage.
            analysis (AssistantAnalysis): Accumulated analysis.

        Returns:
            AssistantAnalysis: Analysis with findings only.
        """
        if self.settings.llm_challenge_pass is ChallengePass.FINDINGS:
            result = await self._structured(
                stage=stage,
                model=Findings,
                prompt=self.prompt_loader.contradiction_prompt() + _analysis_context(analysis),
                usage=analysis,
            )
            analysis.contradictions.extend(Findings.model_validate(result).findings)
        return analysis

    async def help_questions(
        self,
        *,
        stage: Stage,
        requests: list[ChosenAnswer],
        analysis: AssistantAnalysis,
        language: Language,
        previous_stages: dict[str, Any] | None = None,
    ) -> list[HelpItem]:
        """Ask one bounded structured task for the help of every requested question.

        Args:
            stage (Stage): Processed stage.
            requests (list[ChosenAnswer]): Help requests.
            analysis (AssistantAnalysis): Current analysis, as grounding and usage accumulator.
            language (Language): Session language.
            previous_stages (dict[str, Any] | None): Summary and fields of earlier stages, the
                pitch included, by stage.

        Returns:
            list[HelpItem]: Usable help for every request, matched by question id afterwards; help
                still missing or unusable after one repair fails the turn, to be retried.
        """
        context = {
            "stage": stage.label,
            "requests": [
                {"question_id": item.question_id, "question": item.question, "help": item.kind.value}
                for item in requests
            ],
            "state": analysis.model_dump(
                mode="json",
                include={"summary", "extracted_fields", "facts", "assumptions", "decisions"},
            ),
            "previous_stages": previous_stages or {},
        }

        def usable(result: BaseModel) -> None:
            items = {item.question_id: item for item in cast("QuestionHelpBatch", result).items}
            for request in requests:
                item = items.get(request.question_id)
                if item is None or not usable_help(
                    request.kind,
                    item.question,
                    item.options,
                    former=(request.question, request.asked),
                ):
                    self._invalid_response(_unusable_help_error(request.question_id))

        result = await self._structured(
            check=usable,
            stage=stage,
            model=QuestionHelpBatch,
            prompt="\n\n".join([
                self.prompt_loader.question_help_prompt(),
                json.dumps(context),
                *_language_rule(language),
            ]),
            usage=analysis,
        )
        return QuestionHelpBatch.model_validate(result).items

    async def stream_reply(
        self,
        *,
        stage: Stage,
        analysis: AssistantAnalysis,
        user_message: str,
        language: Language | None = None,
    ) -> AsyncIterator[str]:
        """Stream reply deltas and account for provider usage.

        Args:
            stage (Stage): Active stage.
            analysis (AssistantAnalysis): Validated accumulated analysis.
            user_message (str): Language and conversational context.
            language (Language | None): Session language.

        Yields:
            str: Provider text delta.
        """
        del stage
        async with asyncio.timeout(self.settings.openai_timeout_seconds):
            stream = await self.client.chat.completions.create(
                model=self.settings.model_name,
                max_tokens=self.settings.llm_max_tokens,
                stream=True,
                stream_options={"include_usage": True},
                messages=[
                    {
                        "role": "system",
                        "content": self.prompt_loader.system_prompt()
                        + " Respond conversationally in the user's language. Ask only the supplied selected questions (at most three) and preserve their priority and reasons. Do not list their answer options: the interface shows them as buttons under your reply. When the user asked for candidate answers or a simpler wording, the questions already carry them: say so briefly, without choosing for the user. Do not invent answers or claim an unapproved transition."
                        + " This is a conversational reply, not a structured task: write prose only, never output JSON, code blocks or the internal analysis itself."
                        + "".join(f" {rule}" for rule in _language_rule(language)),
                    },
                    {
                        "role": "user",
                        "content": f"User message:\n{user_message}\n\n"
                        f"Internal analysis (context only, never quote it):\n{_analysis_context(analysis, exclude={'clarifications'})}",
                    },
                ],
            )
            async for chunk in stream:
                if chunk.usage:
                    analysis.prompt_tokens += chunk.usage.prompt_tokens
                    analysis.completion_tokens += chunk.usage.completion_tokens
                if chunk.choices and chunk.choices[0].delta.content:
                    yield chunk.choices[0].delta.content

    async def reply(
        self,
        *,
        stage: Stage,
        analysis: AssistantAnalysis,
        user_message: str,
        language: Language | None = None,
    ) -> str:
        """Collect the stream for transports without incremental events.

        Args:
            stage (Stage): Active stage.
            analysis (AssistantAnalysis): Validated analysis.
            user_message (str): Latest user text.
            language (Language | None): Session language.

        Returns:
            str: Conversational response.
        """
        return "".join([
            part
            async for part in self.stream_reply(
                stage=stage,
                analysis=analysis,
                user_message=user_message,
                language=language,
            )
        ])


def _unusable_help_error(question_id: str) -> str:
    return (
        f"Help for question {question_id} is missing or unusable: give 2 to 4 distinct candidate "
        "answers for a suggestion, or a non-empty wording for a simpler question."
    )


class HelpItem(BaseModel):
    """Help prepared for one requested question."""

    model_config = ConfigDict(extra="forbid")
    question_id: str
    # Rewritten wording for a simpler request, empty for a suggestion.
    question: str
    # Candidate answers for a suggestion, empty for a simpler request.
    options: list[str]


class QuestionHelpBatch(BaseModel):
    """Help for every requested question of a turn."""

    model_config = ConfigDict(extra="forbid")
    items: list[HelpItem]


class Findings(BaseModel):
    """Challenge output cannot replace extracted fields."""

    model_config = ConfigDict(extra="forbid")
    findings: list[str]


def build_llm(*, settings: Settings, prompt_loader: PromptLoader) -> BrainstormLLM:
    """Build an async adapter.

    Args:
        settings (Settings): Runtime settings.
        prompt_loader (PromptLoader): Versioned prompt loader.

    Returns:
        BrainstormLLM: Configured adapter.
    """
    if settings.llm_mode is LLMMode.FAKE:
        return FakeBrainstormLLM(prompt_loader=prompt_loader)
    settings.validate_provider_configuration()
    return OpenAICompatibleBrainstormLLM(
        client=AsyncOpenAI(
            api_key=settings.openai_api_key,
            base_url=settings.openai_base_url,
            timeout=settings.openai_timeout_seconds,
            max_retries=0,
        ),
        settings=settings,
        prompt_loader=prompt_loader,
    )
