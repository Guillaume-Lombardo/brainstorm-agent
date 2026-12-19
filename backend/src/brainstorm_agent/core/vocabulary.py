"""Words of the stage documents for people, in each session language.

The backend is their only source: the exports use them, and the interface reads the copy
`frontend/scripts/generate-api.mjs` generates from them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from brainstorm_agent.core.check_messages import CHECK_TEXTS
from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.partial_coverage import PROPOSAL_REASON_TEXT
from brainstorm_agent.core.questions import HELP_KINDS

if TYPE_CHECKING:
    from brainstorm_agent.core.models import ReadinessItem

# Field labels written for people rather than generated from the contract names.
FIELD_LABELS: dict[Language, dict[str, str]] = {
    Language.EN: {
        "pitch_summary": "Pitch summary",
        "clear_points": "What is clear",
        "ambiguities": "Ambiguities",
        "missing_information": "Missing information",
        "problem_statement": "Problem",
        "users_actors": "Users and stakeholders",
        "measurable_objectives": "Measurable objectives",
        "constraints": "Constraints",
        "non_goals": "Out of scope",
        "hypotheses": "Hypotheses",
        "initial_risks": "Initial risks",
        "five_w_one_h": "Who, what, where, when, why, how",
        "actors_personas": "Actors and personas",
        "user_journeys": "User journeys",
        "capabilities": "Capabilities",
        "mvp_scope": "MVP scope",
        "dependencies": "Dependencies",
        "functional_gaps": "Functional gaps",
        "edge_cases": "Edge cases",
        "event_storming_relevant": "Is event storming useful here?",
        "domain_events": "Domain events",
        "commands": "Commands",
        "actors": "Actors",
        "business_rules": "Business rules",
        "complexity_hotspots": "Complexity hotspots",
        "aggregates": "Aggregates",
        "not_relevant_reason": "Why it is not useful",
        "business_goal": "Business goal",
        "influential_actors": "Influential actors",
        "expected_behaviors": "Expected behaviors",
        "deliverables": "Deliverables",
        "value_hypotheses": "Value hypotheses",
        "risks_by_category": "Risks by category",
        "mvp_user_stories": "MVP user stories",
        "risk_spikes": "Risk spikes",
        "cross_cutting_work": "Cross-cutting work",
        "slices": "Slices",
    },
    Language.FR: {
        "pitch_summary": "Résumé du pitch",
        "clear_points": "Points clairs",
        "ambiguities": "Ambiguïtés",
        "missing_information": "Informations manquantes",
        "problem_statement": "Problème",
        "users_actors": "Utilisateurs et acteurs",
        "measurable_objectives": "Objectifs mesurables",
        "constraints": "Contraintes",
        "non_goals": "Hors périmètre",
        "hypotheses": "Hypothèses",
        "initial_risks": "Risques initiaux",
        "five_w_one_h": "Qui, quoi, où, quand, pourquoi, comment",
        "actors_personas": "Acteurs et personas",
        "user_journeys": "Parcours utilisateurs",
        "capabilities": "Fonctionnalités",
        "mvp_scope": "Périmètre du MVP",
        "dependencies": "Dépendances",
        "functional_gaps": "Manques fonctionnels",
        "edge_cases": "Cas limites",
        "event_storming_relevant": "L'event storming est-il utile ici\u00a0?",
        "domain_events": "Événements métier",
        "commands": "Commandes",
        "actors": "Acteurs",
        "business_rules": "Règles métier",
        "complexity_hotspots": "Points de complexité",
        "aggregates": "Agrégats",
        "not_relevant_reason": "Pourquoi il n'est pas utile",
        "business_goal": "Objectif métier",
        "influential_actors": "Acteurs influents",
        "expected_behaviors": "Comportements attendus",
        "deliverables": "Livrables",
        "value_hypotheses": "Hypothèses de valeur",
        "risks_by_category": "Risques par catégorie",
        "mvp_user_stories": "User stories du MVP",
        "risk_spikes": "Spikes de risque",
        "cross_cutting_work": "Travaux transverses",
        "slices": "Lots",
    },
}

# Short stage names, as the interface shows them.
STAGE_NAMES: dict[Language, dict[Stage, str]] = {
    Language.EN: {
        Stage.STAGE_0_PITCH: "Pitch",
        Stage.STAGE_1_PROBLEM_FRAMING: "Problem framing",
        Stage.STAGE_2_USER_STORY_MAPPING: "User story mapping",
        Stage.STAGE_3_EVENT_STORMING: "Event storming",
        Stage.STAGE_4_IMPACT_MAPPING: "Impact mapping",
        Stage.STAGE_5_RISK_STORMING: "Risk storming",
        Stage.STAGE_6_BACKLOG_SYNTHESIS: "Backlog synthesis",
        Stage.STAGE_7_DELIVERY_SLICING: "Delivery slicing",
    },
    Language.FR: {
        Stage.STAGE_0_PITCH: "Pitch",
        Stage.STAGE_1_PROBLEM_FRAMING: "Cadrage du problème",
        Stage.STAGE_2_USER_STORY_MAPPING: "User story mapping",
        Stage.STAGE_3_EVENT_STORMING: "Event storming",
        Stage.STAGE_4_IMPACT_MAPPING: "Impact mapping",
        Stage.STAGE_5_RISK_STORMING: "Risk storming",
        Stage.STAGE_6_BACKLOG_SYNTHESIS: "Synthèse du backlog",
        Stage.STAGE_7_DELIVERY_SLICING: "Découpage en lots",
    },
}

# Headings and fixed lines the renderer writes in English, in French.
DOCUMENT_LINES_FR: dict[str, str] = {
    "Structured Summary": "Synthèse",
    "Open Questions and Uncertainties": "Questions ouvertes et incertitudes",
    "Stage Deliverable": "Livrable de l'étape",
    "Facts": "Faits",
    "Assumptions": "Hypothèses",
    "Decisions": "Décisions",
    "Risks": "Risques",
    "Clarifications": "Précisions",
    "Stage Fields": "Champs",
    "Readiness": "Contrôles",
    "Transition Decision": "Décision de passage",
    "Delivery slices": "Lots de livraison",
    "Delivery waves": "Vagues de livraison",
    "Contract matrix": "Matrice des contrats",
    "Goal": "Objectif",
    "Backlog items": "Éléments du backlog",
    "Owned domain": "Domaine porté",
    "Provided contracts": "Contrats fournis",
    "Consumed contracts": "Contrats consommés",
    "Declared dependencies": "Dépendances déclarées",
    "Integration scenarios": "Scénarios d'intégration",
    "Required stubs": "Bouchons requis",
    "Effective dependencies": "Dépendances effectives",
    "Wave": "Vague",
    "Facts (sourced snippets)": "Faits (extraits sourcés)",
    "Assumptions (to confirm)": "Hypothèses (à confirmer)",
    "Decisions (owner selected)": "Décisions (choisies par vous)",
    "Open questions": "Questions ouvertes",
    "checks passed": "contrôles validés",
    "blocking": "bloquante",
    "Recommended": "Recommandé",
    "to confirm": "à confirmer",
    "Stage clear enough": "Étape assez claire",
    "Reason": "Raison",
    "yes": "oui",
    "no": "non",
    "A": "R",
    "Slice": "Lot",
    "Unavailable": "Indisponible",
    "None": "Aucun",
    "No dependencies": "Aucune",
    "Cross-cutting foundation": "Socle transverse",
    "Given": "Étant donné",
    "When": "Quand",
    "Then": "Alors",
    "Slice | Goal | Backlog |": "Lot | Objectif | Backlog |",
    "Contract | Owner | Consumers | Specification |": "Contrat | Porteur | Consommateurs | Spécification |",
}

# How complete a required field is, in each language.
COVERAGE_WORDS: dict[Language, dict[str, str]] = {
    Language.EN: {"clear": "clear", "partial": "partial", "missing": "missing"},
    Language.FR: {"clear": "clair", "partial": "partiel", "missing": "manquant"},
}

# Labels of the lines of the benchmark section, in French; what follows them was sourced.
BENCHMARK_LABELS_FR: dict[str, str] = {
    "Version": "Version",
    "Evidence": "Source",
    "Pricing (as reported)": "Prix (annoncé)",
}

# What the benchmark recommends for a feature, in each language (`core.research.Recommendation`).
RECOMMENDATIONS: dict[Language, dict[str, str]] = {
    Language.EN: {"adopt": "adopt", "adapt": "adapt", "skip": "skip"},
    Language.FR: {"adopt": "à reprendre", "adapt": "à adapter", "skip": "déconseillé"},
}


# Labels of the parts of a structured item (a risk, a story, a slice), in each language.
ITEM_FIELD_LABELS: dict[Language, dict[str, str]] = {
    Language.EN: {
        "id": "ID",
        "category": "Category",
        "description": "Description",
        "impact": "Impact",
        "probability": "Probability",
        "mitigation": "Mitigation",
        "action": "Action",
        "statement": "Statement",
        "objective": "Objective",
        "definition_of_done": "Definition of done",
        "link": "Link",
        "capability": "Capability",
        "ears_criteria": "EARS criteria",
        "goal": "Goal",
        "backlog_item_ids": "Backlog items",
        "owned_domain": "Owned domain",
        "provided_contracts": "Provided contracts",
        "consumed_contracts": "Consumed contracts",
        "dependencies": "Dependencies",
        "integration_scenarios": "Integration scenarios",
        "stubs": "Stubs",
        "specification": "Specification",
        "given": "Given",
        "when": "When",
        "then": "Then",
        "ears": "EARS",
    },
    Language.FR: {
        "id": "Identifiant",
        "category": "Catégorie",
        "description": "Description",
        "impact": "Impact",
        "probability": "Probabilité",
        "mitigation": "Parade",
        "action": "Action",
        "statement": "Énoncé",
        "objective": "Objectif",
        "definition_of_done": "Définition de terminé",
        "link": "Lien",
        "capability": "Capacité",
        "ears_criteria": "Critères EARS",
        "goal": "But",
        "backlog_item_ids": "Éléments du backlog",
        "owned_domain": "Domaine possédé",
        "provided_contracts": "Contrats fournis",
        "consumed_contracts": "Contrats consommés",
        "dependencies": "Dépendances",
        "integration_scenarios": "Scénarios d'intégration",
        "stubs": "Bouchons",
        "specification": "Spécification",
        "given": "Étant donné",
        "when": "Quand",
        "then": "Alors",
        "ears": "EARS",
    },
}


# Label of the help a question offers, named after the document in a chat client's reply.
HELP_LABEL: dict[Language, str] = {Language.EN: "Help", Language.FR: "Aide"}


# Short labels of help actions in the workspace.
QUESTION_HELP_LABELS = {
    Language.EN: {"suggest": "Suggest answers", "simpler": "Simpler question", "separator": ": "},
    Language.FR: {
        "suggest": "Proposer des réponses",
        "simpler": "Question plus simple",
        "separator": "\u00a0: ",
    },
}


# Why the delivery waves cannot be computed, worded as `core.delivery` raises it, in French.
WAVE_ISSUES_FR: dict[str, str] = {
    "Each contract must have exactly one owner.": "Chaque contrat doit avoir un seul propriétaire.",
    "Slice ids must be unique.": "Les identifiants des lots doivent être uniques.",
    "Consumed contract has no owner.": "Un contrat consommé n'a pas de propriétaire.",
    "Unknown slice dependency.": "Un lot dépend d'un lot inconnu.",
    "Slice dependencies must be acyclic.": "Les dépendances entre lots ne doivent pas former de cycle.",
}


def field_label(name: str, language: Language) -> str:
    """Give the label of a stage field for people.

    Args:
        name (str): Field name in the stage contract.
        language (Language): Language of the label.

    Returns:
        str: Its label, or the name itself for a field with none.
    """
    return FIELD_LABELS[language].get(name, name)


# Summary the server writes after clicks it applied, with no model to word it.
COVERED_SUMMARY: dict[Language, str] = {
    Language.EN: "{stage} covers so far: {fields}.",
    Language.FR: "{stage} couvre pour l'instant\u00a0: {fields}.",
}
NOTHING_COVERED_SUMMARY: dict[Language, str] = {
    Language.EN: "{stage} still needs clarification.",
    Language.FR: "{stage} demande encore des précisions.",
}
STILL_OPEN_SUMMARY: dict[Language, str] = {
    Language.EN: "Still to clarify: {fields}.",
    Language.FR: "Reste à préciser\u00a0: {fields}.",
}
TO_FIX_SUMMARY: dict[Language, str] = {
    Language.EN: "To fix: {checks}",
    Language.FR: "À corriger\u00a0: {checks}",
}
BLOCKED_SUMMARY: dict[Language, str] = {
    Language.EN: "A blocking question stays open.",
    Language.FR: "Une question bloquante reste ouverte.",
}
ALL_COVERED_SUMMARY: dict[Language, str] = {
    Language.EN: "Every required field is clear.",
    Language.FR: "Tous les champs requis sont clairs.",
}


def covered_summary(  # ruff: ignore[too-many-parameters] - Each part the summary states is its own input
    stage: Stage,
    covered: list[str],
    missing: list[str],
    failed: list[str],
    language: Language,
    *,
    blocked: bool = False,
) -> str:
    """Write the summary of a stage from what it covers and what stays to clarify or to fix.

    Args:
        stage (Stage): Stage summarized.
        covered (list[str]): Fields that are clear.
        missing (list[str]): Required fields that are not clear yet.
        failed (list[str]): Other checks that fail, already in the session language.
        language (Language): Session language.
        blocked (bool): Whether a blocking question stays open.

    Returns:
        str: The summary, in the session language, with labels for people; it says every field is
            clear only when no check fails and no blocking question stays open.
    """
    name = STAGE_NAMES[language][stage]
    labels = ", ".join(field_label(item, language) for item in covered)
    parts = [
        COVERED_SUMMARY[language].format(stage=name, fields=labels)
        if covered
        else NOTHING_COVERED_SUMMARY[language].format(stage=name),
    ]
    if missing:
        fields = ", ".join(field_label(item, language) for item in missing)
        parts.append(STILL_OPEN_SUMMARY[language].format(fields=fields))
    if failed:
        parts.append(TO_FIX_SUMMARY[language].format(checks=" ".join(failed)))
    if blocked:
        parts.append(BLOCKED_SUMMARY[language])
    if not missing and not failed and not blocked:
        parts.append(ALL_COVERED_SUMMARY[language])
    return " ".join(parts)


COLON = {Language.EN: ":", Language.FR: "\u00a0:"}
STAGE_WORD = {Language.EN: "Stage", Language.FR: "Étape"}


def document_word(text: str, language: Language) -> str:
    """Name a fixed part of the document in the requested language.

    Args:
        text (str): English template label.
        language (Language): Requested language.

    Returns:
        str: Localized label.
    """
    return DOCUMENT_LINES_FR.get(text, text) if language is Language.FR else text


def stage_heading(stage: Stage, language: Language) -> str:
    """Name a numbered stage in the requested language.

    Args:
        stage (Stage): Stage named.
        language (Language): Requested language.

    Returns:
        str: Numbered stage heading.
    """
    return f"{STAGE_WORD[language]} {Stage.ordered().index(stage)} - {STAGE_NAMES[language][stage]}"


def check_text(item: ReadinessItem, language: Language) -> str:
    """Localize a check by outcome, preserving details and unknown checks.

    Args:
        item (ReadinessItem): Deterministic check with a fallback message.
        language (Language): Requested language.

    Returns:
        str: The localized check with its original detail.
    """
    code = item.code or ""
    if code.startswith("field.") and (status := COVERAGE_WORDS[language].get(code.removeprefix("field."))):
        name = item.id.removeprefix("field:")
        suffix = f" ({item.detail})" if item.detail else ""
        return f"{field_label(name, language)} ({status}){suffix}"
    if label := CHECK_TEXTS[language].get(code):
        return f"{label}{COLON[language]} {item.detail}" if item.detail else label
    return item.message


def vocabulary_export() -> dict[str, object]:
    """Give the words the interface generates its copy from.

    Returns:
        dict[str, object]: Field labels, stage names, coverage, checks, benchmark recommendations,
            and question help labels and options.
    """
    return {
        "fields": {language.value: labels for language, labels in FIELD_LABELS.items()},
        "question_help": QUESTION_HELP_LABELS,
        "help_options": HELP_KINDS,
        "stages": {
            language.value: {stage.value: name for stage, name in names.items()}
            for language, names in STAGE_NAMES.items()
        },
        "checks": CHECK_TEXTS,
        "proposal_reason": PROPOSAL_REASON_TEXT,
        "coverage": {language.value: words for language, words in COVERAGE_WORDS.items()},
        "recommendations": {language.value: words for language, words in RECOMMENDATIONS.items()},
    }
