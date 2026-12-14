from __future__ import annotations

from brainstorm_agent.core.enums import Language
from brainstorm_agent.core.gate_wording import FIELD_QUESTIONS, RULE_QUESTIONS
from brainstorm_agent.core.quality_rules import STAGE_RULES
from brainstorm_agent.core.stage_contracts import STAGE_CONTRACTS


def test_every_gated_field_and_rule_has_wording_in_each_language() -> None:
    fields = {name for contract in STAGE_CONTRACTS.values() for name in contract.required_fields}
    fields |= {name for rules in STAGE_RULES.values() for rule in rules for name in rule.required_fields}
    rules = {rule.id for rules in STAGE_RULES.values() for rule in rules} | {"contradictions"}
    assert fields <= FIELD_QUESTIONS.keys()
    assert rules <= RULE_QUESTIONS.keys()
    for wording in [*FIELD_QUESTIONS.values(), *RULE_QUESTIONS.values()]:
        assert set(wording.question) == set(Language)
