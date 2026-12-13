"""Declarative business predicates independent of transport and providers."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from brainstorm_agent.core.delivery import delivery_checks
from brainstorm_agent.core.enums import Stage

if TYPE_CHECKING:
    from collections.abc import Callable

MINIMUM_RISKS = 3
MINIMUM_CATEGORIES = 2
MINIMUM_PITCH_WORDS = 5


PLACEHOLDERS = frozenset({"tbd", "todo", "unknown", "n/a", "?", "something", "à définir", "to confirm"})


def concrete(value: object) -> bool:
    """Recognize material values rather than empty values or explicit placeholders.

    Args:
        value (object): Candidate field value.

    Returns:
        bool: Whether the value contains usable information.
    """
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip()) and value.strip().casefold() not in PLACEHOLDERS
    if isinstance(value, (list, tuple)):
        return bool(value) and all(concrete(item) for item in value)
    return True


@dataclass(frozen=True)
class Rule:
    """Identified condition, its rejection message and what a passed check says."""

    id: str
    condition: Callable[[dict[str, Any], dict[str, Any]], bool]
    message: str
    holds: str
    required_fields: tuple[str, ...] = ()
    applies: Callable[[dict[str, Any]], bool] = lambda _: True
    # What the check says when it does not apply to the fields; `holds` when empty.
    not_applicable: str = ""

    def passed_message(self, fields: dict[str, Any]) -> str:
        """Say what a passed check found, without the wording of its failure.

        Args:
            fields (dict[str, Any]): Extracted fields of the stage.

        Returns:
            str: What holds, or why nothing had to.
        """
        return self.holds if self.applies(fields) or not self.not_applicable else self.not_applicable


def _risks(fields: dict[str, Any], _: dict[str, Any]) -> bool:
    risks = fields.get("risks_by_category") or []
    return (
        len(risks) >= MINIMUM_RISKS
        and len({r["category"].strip().casefold() for r in risks}) >= MINIMUM_CATEGORIES
        and all(
            concrete(r.get(key)) for r in risks for key in ("category", "description", "mitigation", "action")
        )
    )


def reference_catalog(previous: dict[str, Any]) -> dict[str, str]:
    """Expose deterministic goal/hypothesis ids and stable risk ids.

    Args:
        previous (dict[str, Any]): Stage-keyed serialized fields.

    Returns:
        dict[str, str]: Reference id to human-readable content.
    """
    catalog = {}
    for stage, fields in previous.items():
        for name in ("measurable_objectives", "hypotheses", "value_hypotheses"):
            for index, text in enumerate(fields.get(name) or []):
                catalog[f"{stage}:{name}:{index}"] = text
        for risk in fields.get("risks_by_category") or []:
            catalog[risk["id"]] = risk["description"]
    return catalog


def _backlog(fields: dict[str, Any], previous: dict[str, Any]) -> bool:
    catalog = reference_catalog(previous)
    return all(
        concrete(item.get("objective"))
        and concrete(item.get("definition_of_done"))
        and item.get("link") in catalog
        and all(re.fullmatch(r"WHEN .+ THE SYSTEM SHALL .+", c) for c in item.get("ears_criteria", []))
        for name in ("mvp_user_stories", "risk_spikes", "cross_cutting_work")
        for item in fields.get(name) or []
    )


def _backlog_scope(fields: dict[str, Any], previous: dict[str, Any]) -> bool:
    scope = previous.get(Stage.STAGE_2_USER_STORY_MAPPING.value, {}).get("mvp_scope") or []
    return all(item.get("capability") in scope for item in fields.get("mvp_user_stories") or [])


def _actors(fields: dict[str, Any], previous: dict[str, Any]) -> bool:
    actors = previous.get(Stage.STAGE_1_PROBLEM_FRAMING.value, {}).get("users_actors") or []
    return all(actor in actors for actor in fields.get("influential_actors") or [])


STAGE_RULES: dict[Stage, tuple[Rule, ...]] = {
    Stage.STAGE_0_PITCH: (
        Rule(
            "specific_pitch",
            lambda f, _: len((f.get("pitch_summary") or "").split()) >= MINIMUM_PITCH_WORDS,
            "Pitch must describe the idea in at least five words.",
            "The pitch describes the idea in at least five words.",
        ),
    ),
    Stage.STAGE_1_PROBLEM_FRAMING: (
        Rule(
            "measurable_objectives",
            lambda f, _: all(re.search(r"\d", x) for x in f.get("measurable_objectives") or []),
            "Every objective needs an explicit numeric target or metric value.",
            "Every objective has an explicit numeric target or metric value.",
        ),
    ),
    Stage.STAGE_2_USER_STORY_MAPPING: (
        Rule(
            "mvp_capabilities",
            lambda f, _: all(x in (f.get("capabilities") or []) for x in f.get("mvp_scope") or []),
            "MVP scope items must exist in capabilities.",
            "MVP scope items exist in capabilities.",
        ),
    ),
    Stage.STAGE_3_EVENT_STORMING: (
        Rule(
            "irrelevance_justified",
            lambda f, _: (
                f.get("event_storming_relevant") is not False or concrete(f.get("not_relevant_reason"))
            ),
            "Event storming irrelevance must be justified explicitly.",
            "Event storming irrelevance is justified explicitly.",
            ("not_relevant_reason",),
            lambda f: f.get("event_storming_relevant") is False,
            "Event storming is not declared irrelevant, so no justification is needed.",
        ),
        Rule(
            "relevant_events",
            lambda f, _: f.get("event_storming_relevant") is not True or concrete(f.get("domain_events")),
            "Relevant event storming requires domain events.",
            "Relevant event storming lists domain events.",
            ("domain_events",),
            lambda f: f.get("event_storming_relevant") is True,
            "Event storming is not declared relevant, so no domain events are needed.",
        ),
    ),
    Stage.STAGE_4_IMPACT_MAPPING: (
        Rule(
            "consistent_actors",
            _actors,
            "Impact actors must exist in stage 1 users/actors.",
            "Impact actors exist in stage 1 users/actors.",
        ),
    ),
    Stage.STAGE_5_RISK_STORMING: (
        Rule(
            "concrete_risks",
            _risks,
            "Risk storming needs at least three concrete risk items across two categories with concrete mitigations and actions.",
            "Risk storming has at least three concrete risk items across two categories with concrete mitigations and actions.",
        ),
    ),
    Stage.STAGE_6_BACKLOG_SYNTHESIS: (
        Rule(
            "backlog_traceability",
            _backlog,
            "Every backlog item needs objective, definition of done, an existing goal/risk/hypothesis link and valid optional EARS criteria.",
            "Every backlog item has objective, definition of done, an existing goal/risk/hypothesis link and valid optional EARS criteria.",
        ),
        Rule(
            "backlog_scope",
            _backlog_scope,
            "Every MVP backlog capability must exist in stage 2 MVP scope.",
            "Every MVP backlog capability exists in stage 2 MVP scope.",
        ),
    ),
}

# Each predicate uses the same typed domain evaluator as exports.
DELIVERY_RULE_MESSAGES = {
    "walking_skeleton": "Include exactly one slice-0 walking skeleton with shared contracts.",
    "mvp_assignment": "Assign every MVP backlog item to exactly one slice.",
    "backlog_references": "Slice backlog references must exist in stage 6.",
    "acyclic_dependencies": "Dependencies must reference existing slices and form an acyclic graph.",
    "contract_ownership": "Every contract needs one owner; every consumed contract must exist.",
    "integration_scenarios": "Every slice needs at least one complete GWT or EARS integration scenario.",
    "cross_cutting_foundation": "Assign all cross-cutting backlog work exactly once to slice-0.",
    "domain_ownership": "Own distinct stage 3 aggregates, or stage 2 capabilities only when stage 3 is not relevant.",
}

# What each passed delivery check says.
DELIVERY_RULE_HOLDS = {
    "walking_skeleton": "Exactly one slice-0 walking skeleton is planned.",
    "mvp_assignment": "Every MVP backlog item is assigned to exactly one slice.",
    "backlog_references": "Slice backlog references exist in stage 6.",
    "acyclic_dependencies": "Dependencies reference existing slices and form an acyclic graph.",
    "contract_ownership": "Every contract has one owner; every consumed contract exists.",
    "integration_scenarios": "Every slice has at least one complete GWT or EARS integration scenario.",
    "cross_cutting_foundation": "All cross-cutting backlog work is assigned exactly once to slice-0.",
    "domain_ownership": "Slices own distinct stage 3 aggregates, or stage 2 capabilities only when stage 3 is not relevant.",
}


def _delivery_rule(rule_id: str) -> Rule:
    def condition(fields: dict[str, Any], previous: dict[str, Any]) -> bool:
        return delivery_checks(fields, previous)[rule_id]

    return Rule(rule_id, condition, DELIVERY_RULE_MESSAGES[rule_id], DELIVERY_RULE_HOLDS[rule_id])


STAGE_RULES[Stage.STAGE_7_DELIVERY_SLICING] = tuple(_delivery_rule(key) for key in DELIVERY_RULE_MESSAGES)

# What a passed check whose rule may not apply says, when a stored document cannot tell which.
CHECK_PASSED = "Check passed."


def legacy_passed_checks() -> dict[str, str]:
    """Tell what a passed check says, by the failure wording older documents wrote it with.

    Documents stored before passed checks said what holds wrote them with their failure message.

    Returns:
        dict[str, str]: Failure message, then what the passed check says.
    """
    passed = {
        rule.message: CHECK_PASSED if rule.not_applicable else rule.holds
        for rules in STAGE_RULES.values()
        for rule in rules
    }
    passed["Blocking questions remain open."] = "No blocking question remains open."
    # A passed contradictions check listed nothing after its label.
    passed["Unresolved contradictions:"] = "No unresolved contradictions."
    return passed
