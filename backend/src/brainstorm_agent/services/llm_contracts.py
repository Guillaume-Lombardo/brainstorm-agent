"""Provider-facing schemas and conversions between prompt context and domain state."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, cast

from pydantic import BaseModel, ConfigDict, Field

from brainstorm_agent.core.enums import Language
from brainstorm_agent.core.models import INVALIDATED, AssistantAnalysis
from brainstorm_agent.core.partial_coverage import PartialCoverage, PartialField
from brainstorm_agent.core.questions import RiskGap, RiskRef
from brainstorm_agent.services.llm_help import HelpItem  # ruff: ignore[typing-only-first-party-import] - Evaluated by Pydantic

if TYPE_CHECKING:
    from brainstorm_agent.core.enums import Stage
    from brainstorm_agent.core.models import StageState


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
    "user_pitch",
})
LANGUAGE_NAMES = {Language.EN: "English", Language.FR: "French"}

# Question fields the server derives: a provider never writes them.
SERVER_QUESTION_FIELDS = frozenset({"help_options", "conflict", "unknown", "risk_choice"})
SERVER_DEFINITIONS = frozenset({"HelpOption", "HelpKind", "ConflictQuestion", "RiskChoice"})


def _strip_title(node: dict[str, object]) -> None:
    # A property called title has a schema object as its value, not an annotation.
    if isinstance(node.get("title"), str):
        node.pop("title")


def _strip_gate_metadata(value: object) -> None:
    """Remove application-only metadata and server-derived fields from the provider schema.

    Args:
        value (object): Schema tree modified in place.
    """
    if isinstance(value, dict):
        node = cast("dict[str, object]", value)
        node.pop("gate_required", None)
        _strip_title(node)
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


def held_transcript(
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
    return [
        {key: value for key, value in item.items() if key != "typed" or value != item.get("content")}
        for item in transcript
        if item.get("stage") in held and INVALIDATED not in item
    ]


def provider_schema(schema: dict[str, Any], model: type[BaseModel]) -> dict[str, Any]:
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


def language_rule(language: Language | None) -> list[str]:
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
            "and options, in this language, whatever the language of the context."
        ),
    ]


def unfenced(content: str) -> str:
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


def analysis_context(analysis: AssistantAnalysis) -> str:
    """Serialize analysis for prompts that use textual partial reasons.

    Args:
        analysis (AssistantAnalysis): Typed graph analysis.

    Returns:
        str: JSON in the provider's analysis format.
    """
    data = analysis.model_dump(mode="json")
    data["partial_fields"] = [
        {"field": item.field, "reason": item.reason} for item in analysis.partial_fields
    ]
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


class ProviderPartialField(BaseModel):
    """Textual gap returned by the extraction prompt."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    field: str
    reason: str = Field(min_length=1)
    risk_ref: RiskRef | None = None


def decode_provider_partial_fields(items: list[object]) -> list[PartialField]:
    """Decode textual provider gaps alongside typed entries from replay fixtures.

    Args:
        items (list[object]): Legacy provider entries or typed coverage.

    Returns:
        list[PartialField]: Typed coverage with echoed proposal markers removed.
    """
    fields = []
    for item in items:
        if isinstance(item, dict) and "reason" in item:
            legacy = ProviderPartialField.model_validate(item)
            # The provider may echo the server's proposal marker from the current state.
            detail = PartialCoverage.model_validate(legacy.reason).detail
            if detail is not None and legacy.risk_ref and legacy.field == "risks_by_category":
                gap = RiskGap(**legacy.risk_ref.model_dump(), reason=detail)
                fields.append(PartialField(field=legacy.field, risk_gaps=[gap]))
            elif detail is not None:
                fields.append(PartialField(field=legacy.field, detail=detail))
        else:
            fields.append(PartialField.model_validate(item))
    return fields


class QuestionHelpBatch(BaseModel):
    """Help for every requested question of a turn."""

    model_config = ConfigDict(extra="forbid")
    items: list[HelpItem]


class Findings(BaseModel):
    """Challenge output cannot replace extracted fields."""

    model_config = ConfigDict(extra="forbid")
    findings: list[str]
