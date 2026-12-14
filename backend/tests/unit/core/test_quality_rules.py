from __future__ import annotations

import pytest

from brainstorm_agent.core.check_messages import CHECK_TEXTS_EN, CHECK_TEXTS_FR
from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.quality_rules import STAGE_RULES, reference_catalog
from brainstorm_agent.core.validation import validate_stage
from brainstorm_agent.core.vocabulary import check_text
from tests.unit.core.test_delivery import DELIVERY_CASES

S = Stage
PREVIOUS = {
    S.STAGE_1_PROBLEM_FRAMING.value: {"users_actors": ["Admin"], "measurable_objectives": ["20 users"]},
    S.STAGE_2_USER_STORY_MAPPING.value: {"mvp_scope": ["Export"]},
    S.STAGE_5_RISK_STORMING.value: {"risks_by_category": [{"id": "r1", "description": "Loss"}]},
}
ITEM = {
    "id": "B1",
    "statement": "Export a report",
    "objective": "Reduce delay",
    "definition_of_done": "Timing verified",
    "link": "r1",
    "capability": "Export",
    "ears_criteria": ["WHEN export starts THE SYSTEM SHALL write a file"],
}
RISKS = [
    {
        "impact": "high",
        "probability": "low",
        "category": c,
        "description": "Loss",
        "mitigation": "Backup",
        "action": "Restore drill",
    }
    for c in ["technical", "business", "technical"]
]
CASES = [
    (
        S.STAGE_0_PITCH,
        "specific_pitch",
        {"pitch_summary": "A tool to export monthly reports"},
        {"pitch_summary": "app"},
    ),
    (
        S.STAGE_1_PROBLEM_FRAMING,
        "measurable_objectives",
        {"measurable_objectives": ["20 users"]},
        {"measurable_objectives": ["More users"]},
    ),
    (
        S.STAGE_2_USER_STORY_MAPPING,
        "mvp_capabilities",
        {"capabilities": ["Export"], "mvp_scope": ["Export"]},
        {"capabilities": ["Export"], "mvp_scope": ["Login"]},
    ),
    (
        S.STAGE_3_EVENT_STORMING,
        "irrelevance_justified",
        {"event_storming_relevant": False, "not_relevant_reason": "Static content only"},
        {"event_storming_relevant": False, "not_relevant_reason": "TBD"},
    ),
    (
        S.STAGE_3_EVENT_STORMING,
        "relevant_events",
        {"event_storming_relevant": True, "domain_events": ["Exported"]},
        {"event_storming_relevant": True},
    ),
    (
        S.STAGE_3_EVENT_STORMING,
        "relevant_aggregates",
        {"event_storming_relevant": True, "aggregates": ["Report"]},
        {"event_storming_relevant": True, "aggregates": []},
    ),
    (
        S.STAGE_4_IMPACT_MAPPING,
        "consistent_actors",
        {"influential_actors": ["Admin"]},
        {"influential_actors": ["Visitor"]},
    ),
    (
        S.STAGE_5_RISK_STORMING,
        "concrete_risks",
        {"risks_by_category": RISKS},
        {"risks_by_category": RISKS[:2]},
    ),
    (
        S.STAGE_5_RISK_STORMING,
        "unique_risk_ids",
        {"risks_by_category": [{"id": "a"}, {"id": "b"}]},
        {"risks_by_category": [{"id": "a"}, {"id": "a"}]},
    ),
    (
        S.STAGE_6_BACKLOG_SYNTHESIS,
        "unique_backlog_ids",
        {"risk_spikes": [{"id": "a"}], "cross_cutting_work": [{"id": "b"}]},
        {"risk_spikes": [{"id": "a"}], "cross_cutting_work": [{"id": "a"}]},
    ),
    (
        S.STAGE_6_BACKLOG_SYNTHESIS,
        "backlog_traceability",
        {"mvp_user_stories": [ITEM]},
        {"mvp_user_stories": [{**ITEM, "link": "absent"}]},
    ),
    (
        S.STAGE_6_BACKLOG_SYNTHESIS,
        "backlog_scope",
        {"mvp_user_stories": [ITEM]},
        {"mvp_user_stories": [{**ITEM, "capability": "Login"}]},
    ),
]


@pytest.mark.parametrize(("stage", "rule_id", "valid", "invalid"), CASES)
def test_each_rule_accepts_and_rejects(stage, rule_id, valid, invalid):
    rule = next(r for r in STAGE_RULES[stage] if r.id == rule_id)
    assert rule.condition(valid, PREVIOUS)
    assert not rule.condition(invalid, PREVIOUS)
    assert rule.message


@pytest.mark.parametrize(
    "rule",
    [rule for rules in STAGE_RULES.values() for rule in rules],
    ids=lambda rule: rule.id,
)
def test_each_rule_says_in_both_languages_what_failed_and_what_holds(rule):
    wordings = [rule.message, rule.holds, *([rule.not_applicable] if rule.not_applicable else [])]
    assert len(set(wordings)) == len(wordings)
    codes = [f"{rule.id}.failed", f"{rule.id}.passed"]
    if rule.not_applicable:
        codes.append(f"{rule.id}.not_applicable")
    assert [CHECK_TEXTS_EN[code] for code in codes] == wordings
    assert all(CHECK_TEXTS_FR[code] for code in codes)


def test_all_registered_rules_are_tested():
    assert {(stage, rule.id) for stage, rules in STAGE_RULES.items() for rule in rules} == {
        (stage, name) for stage, name, _, _ in CASES
    } | {(S.STAGE_7_DELIVERY_SLICING, name) for _, name in DELIVERY_CASES}


@pytest.mark.parametrize("key", ["statement", "objective", "definition_of_done", "link"])
def test_backlog_requires_every_attribute(key):
    rule = STAGE_RULES[S.STAGE_6_BACKLOG_SYNTHESIS][0]
    assert not rule.condition({"risk_spikes": [{**ITEM, key: ""}]}, PREVIOUS)


def test_ears_is_optional_but_must_match_when_present():
    rule = STAGE_RULES[S.STAGE_6_BACKLOG_SYNTHESIS][0]
    assert rule.condition({"cross_cutting_work": [{**ITEM, "ears_criteria": []}]}, PREVIOUS)
    assert not rule.condition({"cross_cutting_work": [{**ITEM, "ears_criteria": ["nice to have"]}]}, PREVIOUS)


@pytest.mark.parametrize(
    "risks",
    [
        [{**r, "category": "technical"} for r in RISKS],
        [{**r, "mitigation": "TBD"} for r in RISKS],
        [{**r, "mitigation": ""} for r in RISKS],
    ],
)
def test_risk_categories_and_generic_mitigation_rejected(risks):
    assert not STAGE_RULES[S.STAGE_5_RISK_STORMING][0].condition({"risks_by_category": risks}, {})


def test_reference_ids_are_exposed():
    catalog = reference_catalog(PREVIOUS)
    assert catalog["r1"] == "Loss"
    assert catalog[f"{S.STAGE_1_PROBLEM_FRAMING.value}:measurable_objectives:0"] == "20 users"


@pytest.mark.parametrize(
    ("objective", "expected"),
    [
        ("Improve handoffs in 2027", False),
        ("Améliorer les transmissions en 2027.", False),
        ("Improve handoffs by Q2 2027", False),
        ("Make version 2 easier to use", False),
        ("Réduire le temps de saisie de 12,5 % en 2027", True),
        ("Resolve tickets in 2 hours", True),
        ("Cut missed handoffs from 6 to 2", True),
        ("Passer de 12 à 4", True),
        ("Keep monthly complaints below 5", True),
        ("Maintenir les erreurs à moins de 3", True),
        ("Keep the error count ≤ 10", True),
        ("Improve uptime over 2027", False),
        ("Améliorer la qualité de 2026 à 2027", False),
        ("from 2026 to 2027", False),
        ("Ship v2 in Q3", False),
        ("Reduce B2B churn", False),
        ("Ship v2 in Q3 FY2027", False),
        ("Launch in 2027-03", False),
        ("Launch in 03/2027", False),
        ("Launch on 15/03/2027", False),
        ("Go live by 15 March 2027", False),
        ("Deliver by March 15, 2027", False),
        ("Deliver by Mar. 15", False),
        ("Deliver by 03/15", False),
        ("Deliver by 15/03/27", False),
        ("4 accountants need faster exports", False),
        ("The 4 accountants should be happier", False),
        ("Help the 4 accountants by 2027", False),
        ("Serve 200 customers", True),
        ("Hire 2 engineers", True),
        ("Grow revenue by 50k", True),
        ("Passer à 200k", True),
        ("Launch in 3 cities", True),
        ("Serve the 2 main markets", True),
        ("Satisfaction ≥ 4/5", True),
        ("Livraison cible 2027/12", False),
        ("Livraison ≤ 31/12", False),
        ("Cible : 4/5", True),
        ("Augmenter le revenu de 50k à 200k avant juin", True),
        ("Livraison cible 30/6", False),
        ("Target 12/31", False),
        ("Ouvert de 9 à 18", False),
        ("Simplifier le travail des équipes de 2 à 4 comptables", False),
        ("Zero clipped names across every row of the next 20 files", True),
        ("0 clipped names, checked on every row", True),
        ("Zéro erreur sur le prochain lot", True),
        ("Livraison ≤ 12/2027", False),
        ("Satisfaction at least 4/5", True),
        ("Satisfaction de 4/5", True),
        ("Atteindre 4/5 de satisfaction", True),
        ("Réduire les erreurs de 12 à 4 avant juin", True),
        ("Reduce time for reviews performed by 4 accountants", False),
        ("Donner accès à 4 comptables", False),
        ("100 active users", True),
        ("500 paying users by June", True),
        ("Reduce errors from 5 to 2", True),
        ("Reach 4.5/5 stars", True),
        ("Cut errors by 4", True),
        ("Gain 50 subscribers", True),
        ("Save 5 minutes per user", True),
        ("Gagner 50 clients", True),
        ("Help the 4 accountants close faster", False),
        ("Improve reporting for 4 accountants", False),
        ("Simplifier le travail des 4 comptables", False),
        ("Make life easier for our 10 pilot users", False),
        ("Comply with ISO 27001", False),
        ("Upgrade Python 3.12", False),
        ("Ship release 2.0", False),
        ("Make it faster by phase 2", False),
        ("Reduce errors by 20% for the 4 accountants", True),
        ("Process 40 invoices by March 15, 2027", True),
        ("Help the 4 accountants close in 10 minutes", True),
        ("Onboard 4 accountants", True),
        ("Livrer le 15 mars", False),
        ("Use OAuth2", False),
        ("Enable 2FA for admins", False),
        ("Support 5G devices", False),
        ("Improve 3D rendering", False),
        ("Integrate 3rd-party payments", False),
        ("Ship the 1st release", False),
        ("Ship on March 1st 2027", False),
        ("Launch in 2027Q3", False),
        ("Launch in Q3FY27", False),
        ("Cut B2B churn by 30 % in FY27", True),
        ("Ship version 3 in T2, H2 or S1", False),
        ("make reports better", False),
        ("by Q3 2027 reach 500 paying users", True),
        ("Atteindre 500 nouveaux clients", True),
        ("Process 500 invoices", True),
        ("Reach 1000 MAU", True),
        ("NPS of 50", True),
        ("10k users", True),
        ("200 orders/day", True),
        ("4.5 stars", True),
        ("reduce errors by 2x", True),
        ("€10k MRR", True),
        ("Cut invoice processing time from 5 days to 2", True),
        ("Réduire le délai de traitement de 30 %", True),
        ("99.9% uptime", True),
        ("under 200 ms", True),
        ("Keep latency under 200ms", True),
        ("Resolve tickets within 24h", True),
        ("Load pages in 2s", True),
        ("Process 200 claims per day", True),
        ("Traiter 20 dossiers par heure", True),
        ("Cut costs by $50", True),
    ],
)
def test_every_objective_needs_a_target(objective: str, *, expected: bool) -> None:
    result = validate_stage(
        stage=S.STAGE_1_PROBLEM_FRAMING,
        extracted_fields={"measurable_objectives": ["Reduce delays by 20 percent", objective]},
        open_questions=[],
    )
    assert next(item.passed for item in result.readiness if item.id == "measurable_objectives") is expected
    assert result.coverage["measurable_objectives"] == ("clear" if expected else "partial")


@pytest.mark.parametrize("collection", ["mvp_user_stories", "risk_spikes", "cross_cutting_work"])
def test_backlog_id_cannot_identify_two_items(collection: str) -> None:
    fields = {
        name: [{**ITEM, "id": name, "statement": name}]
        for name in ("mvp_user_stories", "risk_spikes", "cross_cutting_work")
    }
    fields[collection].append({**ITEM, "id": "mvp_user_stories", "statement": "Schedule reports"})
    result = validate_stage(
        stage=S.STAGE_6_BACKLOG_SYNTHESIS,
        extracted_fields=fields,
        open_questions=[],
        previous_fields=PREVIOUS,
    )
    assert not result.stage_is_clear_enough
    assert result.coverage[collection] == result.coverage["mvp_user_stories"] == "partial"
    assert (
        result.coverage["cross_cutting_work" if collection != "cross_cutting_work" else "risk_spikes"]
        == "clear"
    )


def test_repeated_risk_id_would_hide_a_backlog_link() -> None:
    risks = [{**risk, "id": str(i)} for i, risk in enumerate(RISKS)]
    risks[2].update(id="0", description="Corrupted export")
    result = validate_stage(
        stage=S.STAGE_5_RISK_STORMING,
        extracted_fields={"risks_by_category": risks},
        open_questions=[],
    )
    assert not result.stage_is_clear_enough
    assert result.coverage["risks_by_category"] == "partial"
    previous = {S.STAGE_5_RISK_STORMING.value: {"risks_by_category": risks}}
    assert reference_catalog(previous) == {"1": "Loss"}
    backlog = validate_stage(
        stage=S.STAGE_6_BACKLOG_SYNTHESIS,
        extracted_fields={"mvp_user_stories": [{**ITEM, "id": "export", "link": "0"}]},
        previous_fields=previous,
        open_questions=[],
    )
    rule = next(
        rule for rule in STAGE_RULES[S.STAGE_6_BACKLOG_SYNTHESIS] if rule.id == "backlog_traceability"
    )
    message = f"{rule.message} Fix duplicate risk IDs in stage 5: 0"
    assert message in backlog.blocking_reasons
    check = next(item for item in backlog.readiness if item.id == rule.id)
    assert check.code == "backlog_traceability.duplicate_ids"
    assert check.detail == "0"
    assert check_text(check, Language.FR).endswith(
        "Corrigez les identifiants de risque en double à l'étape 5\u00a0: 0",
    )


@pytest.mark.parametrize("rating", ["impact", "probability"])
@pytest.mark.parametrize(
    "value",
    ["", "  ", "TBD", "unknown", "à confirmer", "not rated", "TBC", "not assessed"],
)
def test_each_risk_requires_both_ratings(rating: str, value: str) -> None:
    risks = [{**risk, "id": str(i)} for i, risk in enumerate(RISKS)]
    risks[1][rating] = value
    result = validate_stage(
        stage=S.STAGE_5_RISK_STORMING,
        extracted_fields={"risks_by_category": risks},
        open_questions=[],
    )
    assert not result.stage_is_clear_enough
    assert result.coverage["risks_by_category"] == "partial"


@pytest.mark.parametrize("collection", ["mvp_user_stories", "risk_spikes", "cross_cutting_work"])
@pytest.mark.parametrize("statement", ["   ", "TBD", "unknown", " ... "])
def test_each_backlog_list_requires_an_actionable_statement(collection: str, statement: str) -> None:
    fields = {
        name: [{**ITEM, "id": name}] for name in ("mvp_user_stories", "risk_spikes", "cross_cutting_work")
    }
    fields[collection][0]["statement"] = statement
    result = validate_stage(
        stage=S.STAGE_6_BACKLOG_SYNTHESIS,
        extracted_fields=fields,
        previous_fields=PREVIOUS,
        open_questions=[],
    )
    assert not result.stage_is_clear_enough
    assert {name for name, status in result.coverage.items() if status == "partial"} == {collection}


@pytest.mark.parametrize("item", [{}, {**ITEM, "id": " "}])
def test_an_empty_backlog_item_or_identifier_blocks_the_list(item: dict[str, object]) -> None:
    result = validate_stage(
        stage=S.STAGE_6_BACKLOG_SYNTHESIS,
        extracted_fields={
            "mvp_user_stories": [ITEM],
            "risk_spikes": [item],
            "cross_cutting_work": [{**ITEM, "id": "C1"}],
        },
        previous_fields=PREVIOUS,
        open_questions=[],
    )
    assert not result.stage_is_clear_enough
    assert result.coverage["risk_spikes"] == "partial"
