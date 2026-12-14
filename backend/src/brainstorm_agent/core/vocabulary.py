"""Words of the stage documents for people, in each session language.

The backend is their only source: the exports use them, and the interface reads the copy
`frontend/scripts/generate-api.mjs` generates from them.
"""

from __future__ import annotations

import re

from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.partial_coverage import PROPOSAL_REASON_TEXT
from brainstorm_agent.core.quality_rules import BACKLOG_TRACEABILITY_MESSAGE, DUPLICATE_RISK_NOTE
from brainstorm_agent.core.questions import HELP_KINDS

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

# Checks of the stage rules, in French; a check with details after a colon keeps them.
CHECK_TEXTS_FR: dict[str, str] = {
    "Blocking questions remain open.": "Des questions bloquantes restent ouvertes.",
    "Unresolved contradictions": "Contradictions non résolues",
    "No blocking question remains open.": "Aucune question bloquante ne reste ouverte.",
    "Check passed.": "Contrôle validé.",
    "No unresolved contradictions.": "Aucune contradiction non résolue.",
    "All coded stage requirements are satisfied and no blocking questions remain.": (
        "Toutes les exigences de l'étape sont remplies et aucune question bloquante ne reste."
    ),
    "Pitch must describe the idea in at least five words.": "Le pitch doit décrire l'idée en au moins cinq mots.",
    "Every objective needs an explicit numeric target or metric value.": (
        "Chaque objectif doit avoir une cible chiffrée."
    ),
    "MVP scope items must exist in capabilities.": "Le périmètre du MVP doit reprendre des fonctionnalités listées.",
    "Event storming irrelevance must be justified explicitly.": (
        "Justifiez pourquoi l'event storming n'est pas pertinent."
    ),
    "Relevant event storming requires aggregates for delivery slices.": (
        "Un event storming pertinent exige des agrégats pour les lots de livraison."
    ),
    "Each risk needs a unique identifier for backlog links.": (
        "Chaque risque doit avoir un identifiant unique pour les liens du backlog."
    ),
    "Use a different identifier for every MVP story, risk spike and cross-cutting item.": (
        "Donnez un identifiant distinct à chaque story du MVP, exploration de risque et travail transverse."
    ),
    "Relevant event storming requires domain events.": "Un event storming pertinent demande des événements métier.",
    "Impact actors must exist in stage 1 users/actors.": "Les acteurs d'impact doivent figurer parmi ceux de l'étape 1.",
    "Risk storming needs at least three concrete risk items across two categories with concrete mitigations and actions.": (
        "Il faut au moins trois risques concrets dans deux catégories, avec parades et actions."
    ),
    BACKLOG_TRACEABILITY_MESSAGE: (
        "Chaque élément du backlog doit avoir un objectif, une définition de fini, un lien vers un objectif, "
        "un risque ou une hypothèse, et des critères EARS valides s'il en a."
    ),
    "Every MVP backlog capability must exist in stage 2 MVP scope.": (
        "Chaque fonctionnalité du backlog MVP doit figurer dans le périmètre de l'étape 2."
    ),
    "Include exactly one slice-0 walking skeleton with shared contracts.": (
        "Prévoyez un seul lot slice-0, squelette complet avec les contrats partagés."
    ),
    "Assign every MVP backlog item to exactly one slice.": "Affectez chaque élément du backlog MVP à un seul lot.",
    DUPLICATE_RISK_NOTE: "Corrigez les identifiants de risque en double à l'étape 5",
    "Fix duplicate backlog IDs in stage 6": "Corrigez les identifiants en double du backlog à l'étape 6",
    "Slice backlog references must exist in stage 6.": "Les éléments cités par les lots doivent exister à l'étape 6.",
    "Dependencies must reference existing slices and form an acyclic graph.": (
        "Les dépendances doivent viser des lots existants, sans cycle."
    ),
    "Every contract needs one owner; every consumed contract must exist.": (
        "Chaque contrat a un seul porteur et tout contrat consommé doit exister."
    ),
    "Every slice needs at least one complete GWT or EARS integration scenario.": (
        "Chaque lot a au moins un scénario d'intégration complet (GWT ou EARS)."
    ),
    "Assign all cross-cutting backlog work exactly once to slice-0.": (
        "Affectez tous les travaux transverses une seule fois, à slice-0."
    ),
    "Own distinct stage 3 aggregates, or stage 2 capabilities only when stage 3 is not relevant.": (
        "Chaque lot porte des agrégats distincts de l'étape 3, ou des fonctionnalités de l'étape 2 "
        "si elle n'est pas pertinente."
    ),
    # What a passed check says.
    "The pitch describes the idea in at least five words.": "Le pitch décrit l'idée en au moins cinq mots.",
    "Every objective has an explicit numeric target or metric value.": "Chaque objectif a une cible chiffrée.",
    "MVP scope items exist in capabilities.": "Le périmètre du MVP reprend des fonctionnalités listées.",
    "Event storming irrelevance is justified explicitly.": "L'absence de pertinence de l'event storming est justifiée.",
    "Event storming is not declared irrelevant, so no justification is needed.": (
        "L'event storming n'est pas déclaré non pertinent, aucune justification n'est demandée."
    ),
    "Relevant event storming lists aggregates for delivery slices.": (
        "L'event storming précise les agrégats des lots de livraison."
    ),
    "Event storming is not relevant, so no aggregates are needed.": (
        "L'event storming n'est pas pertinent, aucun agrégat n'est demandé."
    ),
    "Each risk has a unique identifier.": "Chaque risque a un identifiant unique.",
    "All backlog items have distinct identifiers.": "Les identifiants des éléments du backlog sont tous distincts.",
    "Relevant event storming lists domain events.": "L'event storming pertinent liste des événements métier.",
    "Event storming is not declared relevant, so no domain events are needed.": (
        "L'event storming n'est pas déclaré pertinent, aucun événement métier n'est demandé."
    ),
    "Impact actors exist in stage 1 users/actors.": "Les acteurs d'impact figurent parmi ceux de l'étape 1.",
    "Risk storming has at least three concrete risk items across two categories with concrete mitigations and actions.": (
        "Il y a au moins trois risques concrets dans deux catégories, avec parades et actions."
    ),
    "Every backlog item has objective, definition of done, an existing goal/risk/hypothesis link and valid optional EARS criteria.": (
        "Chaque élément du backlog a un objectif, une définition de fini, un lien vers un objectif, "
        "un risque ou une hypothèse, et des critères EARS valides s'il en a."
    ),
    "Every MVP backlog capability exists in stage 2 MVP scope.": (
        "Chaque fonctionnalité du backlog MVP figure dans le périmètre de l'étape 2."
    ),
    "Exactly one slice-0 walking skeleton is planned.": "Un seul lot slice-0, squelette complet, est prévu.",
    "Every MVP backlog item is assigned to exactly one slice.": "Chaque élément du backlog MVP est affecté à un seul lot.",
    "Slice backlog references exist in stage 6.": "Les éléments cités par les lots existent à l'étape 6.",
    "Dependencies reference existing slices and form an acyclic graph.": (
        "Les dépendances visent des lots existants, sans cycle."
    ),
    "Every contract has one owner; every consumed contract exists.": (
        "Chaque contrat a un seul porteur et tout contrat consommé existe."
    ),
    "Every slice has at least one complete GWT or EARS integration scenario.": (
        "Chaque lot a au moins un scénario d'intégration complet (GWT ou EARS)."
    ),
    "All cross-cutting backlog work is assigned exactly once to slice-0.": (
        "Tous les travaux transverses sont affectés une seule fois, à slice-0."
    ),
    "Slices own distinct stage 3 aggregates, or stage 2 capabilities only when stage 3 is not relevant.": (
        "Chaque lot porte des agrégats distincts de l'étape 3, ou des fonctionnalités de l'étape 2 "
        "si elle n'est pas pertinente."
    ),
}
CHECK_TEXTS_FR[f"{BACKLOG_TRACEABILITY_MESSAGE} {DUPLICATE_RISK_NOTE}"] = (
    f"{CHECK_TEXTS_FR[BACKLOG_TRACEABILITY_MESSAGE]} {CHECK_TEXTS_FR[DUPLICATE_RISK_NOTE]}"
)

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


def covered_summary(  # noqa: PLR0913 - Each part the summary states is its own input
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
_FIELD_CHECK = re.compile(r"^Required field (\w+): (clear|partial|missing)([\s\S]*)$")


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


def check_text(message: str, language: Language) -> str:
    """Localize the server's readiness message, preserving any attached detail.

    Args:
        message (str): Deterministic check message.
        language (Language): Requested language.

    Returns:
        str: The localized check with its original detail.
    """
    if (field := _FIELD_CHECK.match(message)) is not None:
        name, status, detail = field.groups()
        return f"{field_label(name, language)} ({COVERAGE_WORDS[language][status]}){detail}"
    if language is Language.FR:
        label, colon, detail = message.partition(": ")
        if colon and label in CHECK_TEXTS_FR:
            return f"{CHECK_TEXTS_FR[label]}{COLON[language]} {detail}"
        return CHECK_TEXTS_FR.get(message, message)
    return message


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
        "checks_fr": CHECK_TEXTS_FR,
        "proposal_reason": PROPOSAL_REASON_TEXT,
        "coverage": {language.value: words for language, words in COVERAGE_WORDS.items()},
        "recommendations": {language.value: words for language, words in RECOMMENDATIONS.items()},
    }
