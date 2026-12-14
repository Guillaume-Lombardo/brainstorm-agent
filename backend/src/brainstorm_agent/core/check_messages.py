"""Readiness wording keyed by stable rule outcomes, shared with the interface."""

from __future__ import annotations

import re

from brainstorm_agent.core.enums import Language
from brainstorm_agent.core.quality_rules import STAGE_RULES

_RULES = {rule.id: rule for rules in STAGE_RULES.values() for rule in rules}
CHECK_TEXTS_EN = {
    "blocking_questions.failed": "Blocking questions remain open.",
    "blocking_questions.passed": "No blocking question remains open.",
    "contradictions.failed": "Unresolved contradictions",
    "contradictions.passed": "No unresolved contradictions.",
    "check.passed": "Check passed.",
    "stage.passed": "All coded stage requirements are satisfied and no blocking questions remain.",
    "backlog_references.duplicate_ids": "Fix duplicate backlog IDs in stage 6",
    **{f"{r.id}.failed": r.message for r in _RULES.values()},
    **{f"{r.id}.passed": r.holds for r in _RULES.values()},
    **{f"{r.id}.not_applicable": r.not_applicable for r in _RULES.values() if r.not_applicable},
}

CHECK_TEXTS_FR: dict[str, str] = {
    "blocking_questions.failed": "Des questions bloquantes restent ouvertes.",
    "contradictions.failed": "Contradictions non résolues",
    "blocking_questions.passed": "Aucune question bloquante ne reste ouverte.",
    "check.passed": "Contrôle validé.",
    "contradictions.passed": "Aucune contradiction non résolue.",
    "stage.passed": ("Toutes les exigences de l'étape sont remplies et aucune question bloquante ne reste."),
    "specific_pitch.failed": "Le pitch doit décrire l'idée en au moins cinq mots.",
    "measurable_objectives.failed": ("Chaque objectif doit avoir une cible chiffrée."),
    "mvp_capabilities.failed": "Le périmètre du MVP doit reprendre des fonctionnalités listées.",
    "irrelevance_justified.failed": ("Justifiez pourquoi l'event storming n'est pas pertinent."),
    "relevant_aggregates.failed": (
        "Un event storming pertinent exige des agrégats pour les lots de livraison."
    ),
    "unique_risk_ids.failed": ("Chaque risque doit avoir un identifiant unique pour les liens du backlog."),
    "unique_backlog_ids.failed": (
        "Donnez un identifiant distinct à chaque story du MVP, exploration de risque et travail transverse."
    ),
    "relevant_events.failed": "Un event storming pertinent demande des événements métier.",
    "consistent_actors.failed": "Les acteurs d'impact doivent figurer parmi ceux de l'étape 1.",
    "concrete_risks.failed": (
        "Il faut au moins trois risques dans deux catégories, chacun avec impact, probabilité, parade et action."
    ),
    "backlog_traceability.failed": (
        "Chaque élément du backlog doit avoir un énoncé, un objectif, une définition de fini, un lien vers un objectif, "
        "un risque ou une hypothèse, et des critères EARS valides s'il en a."
    ),
    "backlog_scope.failed": (
        "Chaque fonctionnalité du backlog MVP doit figurer dans le périmètre de l'étape 2."
    ),
    "walking_skeleton.failed": (
        "Prévoyez un seul lot slice-0, squelette complet avec les contrats partagés."
    ),
    "mvp_assignment.failed": "Affectez chaque élément du backlog MVP à un seul lot.",
    "backlog_references.duplicate_ids": "Corrigez les identifiants en double du backlog à l'étape 6",
    "backlog_references.failed": "Les éléments cités par les lots doivent exister à l'étape 6.",
    "acyclic_dependencies.failed": ("Les dépendances doivent viser des lots existants, sans cycle."),
    "contract_ownership.failed": ("Chaque contrat a un seul porteur et tout contrat consommé doit exister."),
    "integration_scenarios.failed": (
        "Chaque lot a au moins un scénario d'intégration complet (GWT ou EARS)."
    ),
    "cross_cutting_foundation.failed": ("Affectez tous les travaux transverses une seule fois, à slice-0."),
    "domain_ownership.failed": (
        "Chaque lot porte des agrégats distincts de l'étape 3, ou des fonctionnalités de l'étape 2 "
        "si elle n'est pas pertinente."
    ),
    # What a passed check says.
    "specific_pitch.passed": "Le pitch décrit l'idée en au moins cinq mots.",
    "measurable_objectives.passed": "Chaque objectif a une cible chiffrée.",
    "mvp_capabilities.passed": "Le périmètre du MVP reprend des fonctionnalités listées.",
    "irrelevance_justified.passed": "L'absence de pertinence de l'event storming est justifiée.",
    "irrelevance_justified.not_applicable": (
        "L'event storming n'est pas déclaré non pertinent, aucune justification n'est demandée."
    ),
    "relevant_aggregates.passed": ("L'event storming précise les agrégats des lots de livraison."),
    "relevant_aggregates.not_applicable": (
        "L'event storming n'est pas pertinent, aucun agrégat n'est demandé."
    ),
    "unique_risk_ids.passed": "Chaque risque a un identifiant unique.",
    "unique_backlog_ids.passed": "Les identifiants des éléments du backlog sont tous distincts.",
    "relevant_events.passed": "L'event storming pertinent liste des événements métier.",
    "relevant_events.not_applicable": (
        "L'event storming n'est pas déclaré pertinent, aucun événement métier n'est demandé."
    ),
    "consistent_actors.passed": "Les acteurs d'impact figurent parmi ceux de l'étape 1.",
    "concrete_risks.passed": (
        "Au moins trois risques dans deux catégories précisent chacun leur impact, probabilité, parade et action."
    ),
    "backlog_traceability.passed": (
        "Chaque élément du backlog a un énoncé, un objectif, une définition de fini, un lien vers un objectif, "
        "un risque ou une hypothèse, et des critères EARS valides s'il en a."
    ),
    "backlog_scope.passed": ("Chaque fonctionnalité du backlog MVP figure dans le périmètre de l'étape 2."),
    "walking_skeleton.passed": "Un seul lot slice-0, squelette complet, est prévu.",
    "mvp_assignment.passed": "Chaque élément du backlog MVP est affecté à un seul lot.",
    "backlog_references.passed": "Les éléments cités par les lots existent à l'étape 6.",
    "acyclic_dependencies.passed": ("Les dépendances visent des lots existants, sans cycle."),
    "contract_ownership.passed": ("Chaque contrat a un seul porteur et tout contrat consommé existe."),
    "integration_scenarios.passed": (
        "Chaque lot a au moins un scénario d'intégration complet (GWT ou EARS)."
    ),
    "cross_cutting_foundation.passed": (
        "Tous les travaux transverses sont affectés une seule fois, à slice-0."
    ),
    "domain_ownership.passed": (
        "Chaque lot porte des agrégats distincts de l'étape 3, ou des fonctionnalités de l'étape 2 "
        "si elle n'est pas pertinente."
    ),
}

CHECK_TEXTS_EN["backlog_traceability.duplicate_ids"] = (
    f"{CHECK_TEXTS_EN['backlog_traceability.failed']} Fix duplicate risk IDs in stage 5"
)
CHECK_TEXTS_FR["backlog_traceability.duplicate_ids"] = (
    f"{CHECK_TEXTS_FR['backlog_traceability.failed']} Corrigez les identifiants de risque en double à l'étape 5"
)
CHECK_TEXTS = {Language.EN: CHECK_TEXTS_EN, Language.FR: CHECK_TEXTS_FR}


def legacy_check(identifier: str, message: str, *, passed: bool) -> tuple[str | None, str | None]:
    """Recover the outcome and details once when loading an older document or session.

    Args:
        identifier (str): Historical rule or field ID.
        message (str): Stored English message.
        passed (bool): Stored outcome, even when old checks used failure wording for a pass.

    Returns:
        tuple[str | None, str | None]: Translation code and optional free text.
    """
    if identifier.startswith("field:"):
        match = re.fullmatch(r"Required field \w+: (clear|partial|missing)(?: \(([\s\S]*)\))?", message)
        return (f"field.{match[1]}", match[2]) if match else (None, None)
    if not passed:
        _, separator, detail = message.partition(": ")
        if separator and identifier in {"contradictions", "backlog_references", "backlog_traceability"}:
            outcome = "failed" if identifier == "contradictions" else "duplicate_ids"
            return f"{identifier}.{outcome}", detail
    elif identifier in {"concrete_risks", "backlog_traceability", "measurable_objectives"}:
        # A historical pass did not establish the stricter requirements introduced later.
        return "check.passed", None
    elif (rule := _RULES.get(identifier)) and rule.not_applicable:
        if message == rule.not_applicable:
            return f"{identifier}.not_applicable", None
        if message != rule.holds:
            return "check.passed", None
    code = f"{identifier}.{'passed' if passed else 'failed'}"
    return (code if code in CHECK_TEXTS_EN else None), None
