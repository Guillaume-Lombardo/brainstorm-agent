"""Deterministic, localized wording for the questions raised by the coded stage gate.

The gate decision stays in `core/validation.py`; this module only phrases each failed
requirement as a question a user can answer, in the session language (decision D3).
"""

from __future__ import annotations

import hashlib
import itertools
import json
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, cast
from uuid import uuid4

from brainstorm_agent.core.enums import Language, OpenQuestionStatus
from brainstorm_agent.core.facts import statement_key
from brainstorm_agent.core.models import SIMPLER_OPTION, SUGGEST_OPTION, CoverageStatus, OpenQuestionItem

if TYPE_CHECKING:
    from brainstorm_agent.core.answers import ChosenAnswer
    from brainstorm_agent.core.models import QuestionHelp, StageValidationResult

type Localized = dict[Language, str]
type LocalizedOptions = dict[Language, tuple[str, ...]]

GATE_ID_PREFIX = "gate:"
# `gate:` + 31 characters fits the 36-character `open_questions.id` column: 16 hex characters name
# the check that raised the question, so it is found again under the next turn's id, then `-`
# (older ids were 31 random hex characters) and 14 random ones, which keep ids unique. The check
# key is 4 characters for the rule and 12 for what the rule was checked on: two different failures
# of one rule practically never share a key.
GATE_CHECK_LENGTH = 16
GATE_RULE_LENGTH = 4
GATE_CHECK_END = "-"
GATE_RANDOM_LENGTH = 14


def _text(en: str, fr: str) -> Localized:
    return {Language.EN: en, Language.FR: fr}


def _options(en: tuple[str, ...], fr: tuple[str, ...]) -> LocalizedOptions:
    return {Language.EN: en, Language.FR: fr}


# A question with no answer to pick offers help only, never recommended (see `OpenQuestionItem`).
# There is no "not decided yet": a default never satisfies a gate (decision D5).
DEFAULT_OPTIONS = _options(
    (SUGGEST_OPTION[Language.EN], SIMPLER_OPTION[Language.EN]),
    (SUGGEST_OPTION[Language.FR], SIMPLER_OPTION[Language.FR]),
)
MISSING_WHY = _text(
    "Needed before this stage can be validated.",
    "Nécessaire pour valider cette étape.",
)
PARTIAL_WHY = _text(
    "Only partly answered so far: {reason}",
    "Réponse encore partielle : {reason}",
)


# Reason put on the values the assistant prepares when it opens a stage.
PROPOSED_REASON = _text(
    "proposed from the earlier stages, to confirm",
    "proposé à partir des étapes précédentes, à confirmer",
)


@dataclass(frozen=True)
class Wording:
    """Localized question for one stage field or gate rule."""

    question: Localized
    why: Localized = field(default_factory=lambda: MISSING_WHY)
    options: LocalizedOptions = field(default_factory=lambda: DEFAULT_OPTIONS)
    target: str | None = None


FIELD_QUESTIONS: dict[str, Wording] = {
    "pitch_summary": Wording(
        _text(
            "In a few sentences, what is the idea and who is it for?",
            "En quelques phrases, quelle est l'idée et à qui s'adresse-t-elle ?",
        ),
    ),
    "clear_points": Wording(
        _text(
            "Which points of the idea are already settled?",
            "Quels points de l'idée sont déjà clairs et arrêtés ?",
        ),
    ),
    "ambiguities": Wording(
        _text(
            "Which points of the idea are still vague or open to interpretation?",
            "Quels points de l'idée restent flous ou sujets à interprétation ?",
        ),
    ),
    "missing_information": Wording(
        _text(
            "What information is still missing to describe the idea?",
            "Quelles informations manquent encore pour décrire l'idée ?",
        ),
    ),
    "problem_statement": Wording(
        _text(
            "What problem does the project solve, and for whom?",
            "Quel problème le projet résout-il, et pour qui ?",
        ),
    ),
    "users_actors": Wording(
        _text(
            "Who are the users, and which other people or systems are involved?",
            "Qui sont les utilisateurs, et quelles autres personnes ou quels systèmes sont concernés ?",
        ),
    ),
    "measurable_objectives": Wording(
        _text(
            "Which measurable objectives, each with a target figure, define success?",
            "Quels objectifs mesurables, chacun avec un chiffre cible, définissent le succès ?",
        ),
    ),
    "constraints": Wording(
        _text(
            "Which constraints apply (budget, deadline, regulation, technology)?",
            "Quelles contraintes s'appliquent (budget, délai, réglementation, technique) ?",
        ),
    ),
    "non_goals": Wording(
        _text(
            "What is explicitly out of scope?",
            "Qu'est-ce qui est explicitement hors du périmètre ?",
        ),
    ),
    "hypotheses": Wording(
        _text(
            "Which assumptions does the project rely on that still need checking?",
            "Sur quelles hypothèses, encore à vérifier, le projet repose-t-il ?",
        ),
    ),
    "initial_risks": Wording(
        _text(
            "Which risks do you already see?",
            "Quels risques voyez-vous déjà ?",
        ),
    ),
    "five_w_one_h": Wording(
        _text(
            "Can you sum the project up as who, what, where, when, why and how?",
            "Pouvez-vous résumer le projet en qui, quoi, où, quand, pourquoi et comment ?",
        ),
    ),
    "actors_personas": Wording(
        _text(
            "Which personas or actors use the product?",
            "Quels personas ou acteurs utilisent le produit ?",
        ),
    ),
    "user_journeys": Wording(
        _text(
            "Which main journeys do these users follow, step by step?",
            "Quels parcours principaux ces utilisateurs suivent-ils, étape par étape ?",
        ),
    ),
    "capabilities": Wording(
        _text(
            "Which capabilities must the product offer?",
            "Quelles capacités le produit doit-il offrir ?",
        ),
    ),
    "mvp_scope": Wording(
        _text(
            "Which capabilities belong to the first version (MVP)?",
            "Quelles capacités font partie de la première version (MVP) ?",
        ),
    ),
    "dependencies": Wording(
        _text(
            "What does the project depend on (other teams, systems, data, vendors)?",
            "De quoi le projet dépend-il (autres équipes, systèmes, données, fournisseurs) ?",
        ),
    ),
    "functional_gaps": Wording(
        _text(
            "Which functional gaps remain in these journeys?",
            "Quels manques fonctionnels subsistent dans ces parcours ?",
        ),
    ),
    "edge_cases": Wording(
        _text(
            "Which edge cases or exceptions must be handled?",
            "Quels cas limites ou exceptions faut-il gérer ?",
        ),
    ),
    "event_storming_relevant": Wording(
        _text(
            "Is the business process rich enough to model its domain events?",
            "Le processus métier est-il assez riche pour modéliser ses événements métier ?",
        ),
        options=_options(
            ("Yes, the process has many business events", "No, the process is simple"),
            ("Oui, le processus comporte de nombreux événements métier", "Non, le processus est simple"),
        ),
    ),
    "domain_events": Wording(
        _text(
            'Which business events happen in the process (for example "Order placed")?',
            "Quels événements métier se produisent dans le processus (par exemple « Commande passée ») ?",
        ),
    ),
    "not_relevant_reason": Wording(
        _text(
            "Why is modelling the domain events not useful here?",
            "Pourquoi la modélisation des événements métier n'est-elle pas utile ici ?",
        ),
    ),
    "business_goal": Wording(
        _text(
            "Which business goal should the project move?",
            "Quel objectif métier le projet doit-il faire progresser ?",
        ),
    ),
    "influential_actors": Wording(
        _text(
            "Who can help or hinder reaching this goal?",
            "Qui peut aider ou freiner l'atteinte de cet objectif ?",
        ),
    ),
    "expected_behaviors": Wording(
        _text(
            "Which change in these actors' behaviour do you expect?",
            "Quel changement de comportement attendez-vous de ces acteurs ?",
        ),
    ),
    "deliverables": Wording(
        _text(
            "Which deliverables or features will trigger these behaviours?",
            "Quels livrables ou fonctionnalités provoqueront ces comportements ?",
        ),
    ),
    "value_hypotheses": Wording(
        _text(
            "Which value assumptions link these deliverables to the goal?",
            "Quelles hypothèses de valeur relient ces livrables à l'objectif ?",
        ),
    ),
    "risks_by_category": Wording(
        _text(
            "Which risks threaten the project, and how will you reduce each one?",
            "Quels risques menacent le projet, et comment réduire chacun d'eux ?",
        ),
    ),
    "mvp_user_stories": Wording(
        _text(
            "Which user stories make up the MVP?",
            "Quelles user stories composent le MVP ?",
        ),
    ),
    "risk_spikes": Wording(
        _text(
            "Which spikes are needed to reduce the main risks?",
            "Quels spikes (explorations) faut-il pour réduire les principaux risques ?",
        ),
    ),
    "cross_cutting_work": Wording(
        _text(
            "Which cross-cutting work is needed (security, monitoring, deployment)?",
            "Quels travaux transverses faut-il prévoir (sécurité, supervision, déploiement) ?",
        ),
    ),
    "slices": Wording(
        _text(
            "How should the backlog be split into vertical delivery slices?",
            "Comment découper le backlog en tranches de livraison verticales ?",
        ),
    ),
}

RULE_QUESTIONS: dict[str, Wording] = {
    "specific_pitch": Wording(
        _text(
            "Can you describe the idea in at least one full sentence: what, for whom and why?",
            "Pouvez-vous décrire l'idée en au moins une phrase complète : quoi, pour qui et pourquoi ?",
        ),
        _text(
            "A pitch of a few words is too vague to frame the project.",
            "Un pitch de quelques mots est trop vague pour cadrer le projet.",
        ),
        target="pitch_summary",
    ),
    "measurable_objectives": Wording(
        _text(
            "Which figure or target value makes each objective measurable?",
            "Quel chiffre ou quelle valeur cible rend chaque objectif mesurable ?",
        ),
        _text(
            "Each objective needs a number so you can check later whether it was reached.",
            "Chaque objectif a besoin d'un chiffre pour vérifier ensuite s'il est atteint.",
        ),
        target="measurable_objectives",
    ),
    "mvp_capabilities": Wording(
        _text(
            "Some MVP items are not in the capability list: should they become capabilities or leave the MVP?",
            "Certains éléments du MVP ne figurent pas dans les capacités : faut-il les ajouter aux capacités ou les retirer du MVP ?",
        ),
        _text(
            "The MVP can only contain capabilities that are listed.",
            "Le MVP ne peut contenir que des capacités déjà listées.",
        ),
        _options(
            ("Add them to the capabilities", "Remove them from the MVP"),
            ("Les ajouter aux capacités", "Les retirer du MVP"),
        ),
        target="mvp_scope",
    ),
    "irrelevance_justified": Wording(
        _text(
            "Why is event storming not relevant for this project?",
            "Pourquoi l'event storming n'est-il pas pertinent pour ce projet ?",
        ),
        _text(
            "Skipping event storming must be justified explicitly.",
            "Écarter l'event storming doit être justifié explicitement.",
        ),
        target="not_relevant_reason",
    ),
    "relevant_events": Wording(
        _text(
            "Which domain events should be modelled?",
            "Quels événements métier faut-il modéliser ?",
        ),
        _text(
            "Event storming was judged relevant, so it needs domain events.",
            "L'event storming a été jugé pertinent : il faut donc des événements métier.",
        ),
        target="domain_events",
    ),
    "consistent_actors": Wording(
        _text(
            "Some impact actors are not among the stage 1 users: should they be added there or replaced?",
            "Certains acteurs d'impact ne figurent pas parmi les utilisateurs de l'étape 1 : faut-il les y ajouter ou les remplacer ?",
        ),
        _text(
            "Impact actors must match the users identified during problem framing.",
            "Les acteurs d'impact doivent correspondre aux utilisateurs identifiés au cadrage du problème.",
        ),
        _options(
            ("Replace them with existing stage 1 users", "Add them to the stage 1 users"),
            ("Les remplacer par des utilisateurs de l'étape 1", "Les ajouter aux utilisateurs de l'étape 1"),
        ),
        target="influential_actors",
    ),
    "concrete_risks": Wording(
        _text(
            "Which other risks should be listed, in at least two categories, each with a mitigation and an action?",
            "Quels autres risques faut-il lister, dans au moins deux catégories, chacun avec une mitigation et une action ?",
        ),
        _text(
            "At least three concrete risks across two categories are needed to plan their mitigation.",
            "Il faut au moins trois risques concrets dans deux catégories pour en planifier la réduction.",
        ),
        target="risks_by_category",
    ),
    "backlog_traceability": Wording(
        _text(
            "For each backlog item, what are its objective, its definition of done and the goal, risk or assumption it serves (any EARS criteria written as WHEN ... THE SYSTEM SHALL ...)?",
            "Pour chaque élément du backlog, quels sont son objectif, sa définition de terminé et l'objectif, le risque ou l'hypothèse qu'il sert (critères EARS éventuels au format WHEN ... THE SYSTEM SHALL ...) ?",
        ),
        _text(
            "Every backlog item must trace back to an earlier goal, risk or assumption.",
            "Chaque élément du backlog doit se rattacher à un objectif, un risque ou une hypothèse des étapes précédentes.",
        ),
        target="mvp_user_stories",
    ),
    "backlog_scope": Wording(
        _text(
            "Some MVP stories target a capability outside the stage 2 MVP scope: should the stories or the scope change?",
            "Certaines stories du MVP visent une capacité hors du périmètre MVP de l'étape 2 : faut-il modifier les stories ou le périmètre ?",
        ),
        _text(
            "MVP stories must stay within the MVP scope agreed in stage 2.",
            "Les stories du MVP doivent rester dans le périmètre MVP validé à l'étape 2.",
        ),
        _options(
            ("Change the stories", "Extend the stage 2 MVP scope"),
            ("Modifier les stories", "Élargir le périmètre MVP de l'étape 2"),
        ),
        target="mvp_user_stories",
    ),
    "walking_skeleton": Wording(
        _text(
            "Which minimal end-to-end slice (slice 0) sets up the shared contracts?",
            "Quelle tranche minimale de bout en bout (tranche 0) met en place les contrats partagés ?",
        ),
        _text(
            "Exactly one walking skeleton must come first so later slices can build on it.",
            "Une seule tranche squelette doit venir en premier pour que les suivantes s'appuient dessus.",
        ),
        target="slices",
    ),
    "mvp_assignment": Wording(
        _text(
            "Which slice delivers each MVP backlog item?",
            "Quelle tranche livre chaque élément MVP du backlog ?",
        ),
        _text(
            "Every MVP item must be delivered by exactly one slice.",
            "Chaque élément MVP doit être livré par une seule tranche.",
        ),
        target="slices",
    ),
    "backlog_references": Wording(
        _text(
            "Some slices reference backlog items that do not exist: which items did you mean?",
            "Certaines tranches citent des éléments de backlog inexistants : lesquels vouliez-vous dire ?",
        ),
        _text(
            "Slices can only reference stage 6 backlog items.",
            "Les tranches ne peuvent citer que des éléments du backlog de l'étape 6.",
        ),
        target="slices",
    ),
    "acyclic_dependencies": Wording(
        _text(
            "In which order do the slices depend on each other, without loops?",
            "Dans quel ordre les tranches dépendent-elles les unes des autres, sans boucle ?",
        ),
        _text(
            "Dependencies must point to existing slices and never form a cycle.",
            "Les dépendances doivent viser des tranches existantes et ne jamais former de cycle.",
        ),
        target="slices",
    ),
    "contract_ownership": Wording(
        _text(
            "Which slice owns each shared contract?",
            "Quelle tranche possède chaque contrat partagé ?",
        ),
        _text(
            "Every contract needs one owner, and every consumed contract must exist.",
            "Chaque contrat a besoin d'un seul propriétaire, et tout contrat consommé doit exister.",
        ),
        target="slices",
    ),
    "integration_scenarios": Wording(
        _text(
            "Which end-to-end scenario (Given/When/Then) proves that each slice works?",
            "Quel scénario de bout en bout (Étant donné/Quand/Alors) prouve que chaque tranche fonctionne ?",
        ),
        _text(
            "Every slice needs at least one complete integration scenario.",
            "Chaque tranche a besoin d'au moins un scénario d'intégration complet.",
        ),
        target="slices",
    ),
    "cross_cutting_foundation": Wording(
        _text(
            "Can all cross-cutting work be placed once in slice 0?",
            "Peut-on placer tous les travaux transverses, une seule fois, dans la tranche 0 ?",
        ),
        _text(
            "Cross-cutting work belongs to the foundation slice, exactly once.",
            "Les travaux transverses appartiennent à la tranche socle, une seule fois.",
        ),
        target="slices",
    ),
    "domain_ownership": Wording(
        _text(
            "Which aggregate or capability does each slice own?",
            "Quel agrégat ou quelle capacité chaque tranche possède-t-elle ?",
        ),
        _text(
            "Each slice must own a distinct part of the domain.",
            "Chaque tranche doit posséder une partie distincte du domaine.",
        ),
        target="slices",
    ),
    "contradictions": Wording(
        _text(
            "These statements conflict: {items}. Which one is correct?",
            "Ces informations se contredisent : {items}. Laquelle est la bonne ?",
        ),
        _text(
            "The stage cannot be validated while the facts disagree.",
            "L'étape ne peut pas être validée tant que les faits se contredisent.",
        ),
        _options(
            (
                "The most recent statement",
                "The earlier statement",
                "Both, depending on the context: I will explain",
            ),
            ("La plus récente", "La plus ancienne", "Les deux, selon le contexte : je précise"),
        ),
    ),
}


PROPOSAL_QUESTION = Wording(
    _text(
        "Do you confirm the proposals prepared for this stage?",
        "Confirmez-vous les propositions préparées pour cette étape ?",
    ),
    _text(
        "They come from the earlier stages and only count once you confirm them.",
        "Elles viennent des étapes précédentes et ne comptent qu'une fois confirmées.",
    ),
    _options(
        ("Yes, I confirm all of them", "I want to change some: I will say which"),
        ("Oui, je les confirme toutes", "Je veux en modifier : je précise lesquelles"),
    ),
)


def _question(
    wording: Wording,
    *,
    language: Language,
    why: str,
    target: str | None,
    **values: str,
) -> OpenQuestionItem:
    options = list(wording.options[language])
    return OpenQuestionItem(
        question=wording.question[language].format(**values),
        why_it_matters=why,
        options=options,
        recommended_option=options[0],
        field=target,
    )


def proposed_fields(partial_fields: dict[str, str]) -> set[str]:
    """Return the fields still waiting for the user to confirm an opening proposal.

    Args:
        partial_fields (dict[str, str]): Partial coverage reasons by field.

    Returns:
        set[str]: Proposed field names.
    """
    return {name for name, reason in partial_fields.items() if is_proposed(reason)}


def is_proposed(reason: str | None) -> bool:
    """Tell whether a partial-coverage reason marks a proposal, alone or with what is still open.

    Args:
        reason (str | None): Partial coverage reason.

    Returns:
        bool: True for a proposal still to confirm.
    """
    return reason is not None and any(
        reason == text or reason.startswith(f"{text}: ") for text in PROPOSED_REASON.values()
    )


def proposal_detail(reason: str | None) -> str | None:
    """Read what is still open on a proposal, once the proposal itself is confirmed.

    Args:
        reason (str | None): Partial coverage reason of a proposal.

    Returns:
        str | None: What the analysis left open on it, or None.
    """
    for text in PROPOSED_REASON.values():
        if reason and reason.startswith(f"{text}: "):
            return reason.removeprefix(f"{text}: ").strip() or None
    return None


def is_proposal_question(question_id: str, question: str) -> bool:
    """Tell whether a question is the one confirming every proposal, not one worded the same way.

    Args:
        question_id (str): Question id.
        question (str): Question wording.

    Returns:
        bool: True for the proposal question, or an older gate question with its wording.
    """
    if gate_rule(question_id) == gate_rule(gate_id("proposal")):
        return True
    older = question_id.startswith(GATE_ID_PREFIX) and gate_check(question_id) is None
    return older and question in PROPOSAL_QUESTION.question.values()


def proposal_wordings(help_items: list[QuestionHelp]) -> set[str]:
    """Give each wording the proposal question was shown in: as written, or reworded on request.

    Args:
        help_items (list[QuestionHelp]): Help kept for the stage.

    Returns:
        set[str]: Wordings of the proposal question.
    """
    wordings = set(PROPOSAL_QUESTION.question.values())
    return wordings | {item.question.strip() for item in help_items if item.asked.strip() in wordings}


def only_proposal_words(typed: str) -> bool:
    """Tell whether typed text only copies the proposal question or its confirmation, as written.

    On a stage with no proposal open, such a text says nothing: there is nothing to confirm.

    Args:
        typed (str): Text the user typed.

    Returns:
        bool: True when each line is the proposal question or its confirming option.
    """
    words = {
        *PROPOSAL_QUESTION.question.values(),
        *(options[0] for options in PROPOSAL_QUESTION.options.values()),
    }
    lines = [line.strip() for line in typed.splitlines() if line.strip()]
    return bool(lines) and all(line in words for line in lines)


def is_proposal_copy(question: OpenQuestionItem, help_items: list[QuestionHelp]) -> bool:
    """Tell whether a question only copies the proposal question, as the analysis once asked it.

    Args:
        question (OpenQuestionItem): Open question.
        help_items (list[QuestionHelp]): Help kept for the stage, with the wording first asked.

    Returns:
        bool: True for a question worded as the proposal question, even reworded on request, that
            is not the proposal question.
    """
    asked = next((item.asked for item in help_items if item.question_id == question.id), question.question)
    wordings = proposal_wordings(help_items)
    return bool({question.question.strip(), asked.strip()} & wordings) and not is_proposal_question(
        question.id,
        asked,
    )


def confirms_proposals(typed: str, answers: list[ChosenAnswer]) -> bool:
    """Tell whether the user picked, or typed alone, the answer confirming every proposal.

    Clients without structured answers send the question followed by the option, as text.

    Args:
        typed (str): What the user typed.
        answers (list[ChosenAnswer]): Options chosen in the interface.

    Returns:
        bool: True when the confirming option was chosen for its open question, is the whole
            text, or directly follows its question in the text, and no other option was chosen
            for the question (known by its id, see `is_proposal_question`).
    """
    # Blank lines say nothing, as `_only_confirms` reads them.
    lines = [line.strip() for line in typed.strip().splitlines() if line.strip()]
    typed_confirmation = any(
        lines == [options[0]]
        or (PROPOSAL_QUESTION.question[language], options[0]) in itertools.pairwise(lines)
        for language, options in PROPOSAL_QUESTION.options.items()
    )
    confirming = {options[0] for options in PROPOSAL_QUESTION.options.values()}
    # Only the proposal question itself counts, not another question worded the same way.
    proposal = [answer for answer in answers if is_proposal_question(answer.question_id, answer.asked)]
    # Another option chosen on the proposal question, such as changing some, says otherwise.
    if any(answer.option not in confirming for answer in proposal):
        return False
    return typed_confirmation or any(answer.option in confirming for answer in proposal)


def _digest(text: str, length: int) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:length]


def _check_key(check: str, checked_on: str = "") -> str:
    rule = _digest(check, GATE_RULE_LENGTH)
    return rule + _digest(checked_on, GATE_CHECK_LENGTH - GATE_RULE_LENGTH)


def gate_id(check: str, checked_on: str = "") -> str:
    """Give a question raised by a gate check a new id that names the check.

    Args:
        check (str): Readiness check id, such as `field:slices` or `acyclic_dependencies`.
        checked_on (str): What the check failed on, for a rule question: its help leaves once
            that changes.

    Returns:
        str: Question id.
    """
    key = _check_key(check, checked_on)
    return f"{GATE_ID_PREFIX}{key}{GATE_CHECK_END}{uuid4().hex[:GATE_RANDOM_LENGTH]}"


def gate_check(question_id: str | None) -> str | None:
    """Read the key of the gate check that raised a question, from its id.

    Args:
        question_id (str | None): Question id.

    Returns:
        str | None: Check key, or None for a question the model asked or a gate question saved
            by an older version, whose id names no check.
    """
    if not question_id or not question_id.startswith(GATE_ID_PREFIX):
        return None
    key, end, rest = question_id[len(GATE_ID_PREFIX) :].partition(GATE_CHECK_END)
    if not end or len(key) != GATE_CHECK_LENGTH or len(rest) != GATE_RANDOM_LENGTH:
        return None
    return key


def gate_rule(question_id: str | None) -> str | None:
    """Read the key of the rule that raised a question, whatever it was checked on.

    Args:
        question_id (str | None): Question id.

    Returns:
        str | None: Rule key, or None for a question whose id names no check.
    """
    check = gate_check(question_id)
    return check[:GATE_RULE_LENGTH] if check else None


def rule_check(question_id: str | None, field: str | None) -> str | None:
    """Read the gate rule a question belongs to, unless that rule only asks for its field.

    A question asking for a field may be asked again by the model or the gate in other words;
    a rule question, such as a dependency cycle, is about that rule alone.

    Args:
        question_id (str | None): Question id.
        field (str | None): Stage field of the question.

    Returns:
        str | None: Rule check key, or None for a question about its field.
    """
    check = gate_check(question_id)
    if check is None or (field is not None and check == _check_key(f"field:{field}")):
        return None
    return check


def field_question(name: str, *, language: Language, partial_reason: str | None = None) -> OpenQuestionItem:
    """Phrase the question asking for one stage field.

    Args:
        name (str): Stage field name.
        language (Language): Session language.
        partial_reason (str | None): Why the current value is only partial.

    Returns:
        OpenQuestionItem: Blocking question targeting the field.
    """
    wording = FIELD_QUESTIONS[name]
    why = (
        PARTIAL_WHY[language].format(reason=partial_reason.strip())
        if partial_reason and partial_reason.strip()
        else wording.why[language]
    )
    return _question(wording, language=language, why=why, target=name)


def _proposed_values(proposed: set[str], checked_on: Mapping[str, object] | None) -> str:
    """Name what a proposal question proposes: each proposed field with its value.

    Args:
        proposed (set[str]): Proposed fields.
        checked_on (Mapping[str, object] | None): Fields the gate was checked on.

    Returns:
        str: Stable text of the proposed values.
    """
    fields = (checked_on or {}).get("fields")
    values = cast("Mapping[str, object]", fields) if isinstance(fields, Mapping) else {}
    return json.dumps({name: values.get(name) for name in sorted(proposed)}, sort_keys=True, default=str)


def gate_questions(  # noqa: PLR0913 - the gate inputs, as for validate_stage
    validation: StageValidationResult,
    *,
    language: Language,
    partial_fields: dict[str, str],
    contradictions: list[str],
    model_questions: list[OpenQuestionItem],
    checked_on: Mapping[str, object] | None = None,
) -> list[OpenQuestionItem]:
    """Phrase each failed readiness check as one answerable question.

    A check is skipped when an open model question already targets its field, and a rule is
    skipped when its own field is already asked for.

    Args:
        validation (StageValidationResult): Authoritative gate result.
        language (Language): Session language.
        partial_fields (dict[str, str]): Partial coverage reasons by field.
        contradictions (list[str]): Unresolved contradictions.
        model_questions (list[OpenQuestionItem]): Questions already asked by the model.
        checked_on (Mapping[str, object] | None): Fields of the stage and of the earlier stages
            the rules were checked on.

    Returns:
        list[OpenQuestionItem]: Gate questions with `gate:` identifiers.
    """
    asked = {q.field for q in model_questions if q.field and q.status is OpenQuestionStatus.OPEN}
    failed = [item for item in validation.readiness if not item.passed and item.id != "blocking_questions"]
    failed_fields = {item.id.removeprefix("field:") for item in failed if item.id.startswith("field:")}
    proposed = {
        name
        for name in failed_fields & proposed_fields(partial_fields)
        if validation.coverage.get(name) is CoverageStatus.PARTIAL
    }
    failed = [item for item in failed if item.id.removeprefix("field:") not in proposed]
    # Whole, before any wording cuts it: two different failures never share a key.
    checked = json.dumps(
        {**(checked_on or {}), "contradictions": contradictions},
        sort_keys=True,
        default=str,
    )
    questions = []
    if proposed:
        # One question for the whole proposal instead of one per field.
        questions.append(
            _question(
                PROPOSAL_QUESTION,
                language=language,
                why=PROPOSAL_QUESTION.why[language],
                target=None,
                # Named by what it proposes: a confirmation shown before another proposal came finds
                # this question no more and confirms nothing it never showed.
            ).model_copy(update={"id": gate_id("proposal", _proposed_values(proposed, checked_on))}),
        )
    for item in failed:
        if item.id.startswith("field:"):
            name = item.id.removeprefix("field:")
            partial = validation.coverage.get(name) is CoverageStatus.PARTIAL
            question = field_question(
                name,
                language=language,
                partial_reason=partial_fields.get(name) if partial else None,
            )
        else:
            wording = RULE_QUESTIONS[item.id]
            if wording.target in failed_fields:
                continue
            question = _question(
                wording,
                language=language,
                why=wording.why[language],
                target=wording.target,
                items="; ".join(contradictions),
            )
        if question.field in asked:
            continue
        # A rule question is about what makes its rule fail, such as the objectives without a
        # figure or the conflicting statements: its help must not follow it once those change.
        on = "" if item.id.startswith("field:") else checked
        questions.append(question.model_copy(update={"id": gate_id(item.id, on)}))
    return questions


def settles_conflict(answer: ChosenAnswer) -> bool:
    """Tell whether a chosen option picks one of the conflicting statements the gate asked about.

    Any option of the conflict question but the one putting the choice off names a statement, as
    a suggested answer to it does (`on_conflict_question`).

    Args:
        answer (ChosenAnswer): Option chosen.

    Returns:
        bool: True when the option answers the conflict question without deferring it.
    """
    return on_conflict_question(answer) and not defers_contradictions(answer)


def on_conflict_question(answer: ChosenAnswer) -> bool:
    """Tell whether an answer, an option or a help request, is about the conflict question.

    A question saved by an older version, whose `gate:` id names no check, is recognized by the
    wording it was asked in.

    Args:
        answer (ChosenAnswer): Option chosen or help asked.

    Returns:
        bool: True when the answer is about the gate question on conflicting statements.
    """
    rule = gate_rule(answer.question_id)
    if rule is None:
        heads = [text.partition("{items}")[0] for text in RULE_QUESTIONS["contradictions"].question.values()]
        return answer.question_id.startswith(GATE_ID_PREFIX) and any(
            answer.asked.startswith(head) for head in heads
        )
    return rule == gate_rule(gate_id("contradictions"))


def conflict_statements(question: str) -> str | None:
    """Give the conflicting statements a conflict question listed, as it listed them.

    Args:
        question (str): Conflict question as it was stored, in either language.

    Returns:
        str | None: The statements, separated by `; `; None when the question does not tell them
            all, such as a question cut at its length limit.
    """
    for text in RULE_QUESTIONS["contradictions"].question.values():
        head, _, tail = text.partition("{items}")
        if question.startswith(head) and question.endswith(tail) and len(question) >= len(head) + len(tail):
            return question[len(head) : len(question) - len(tail)]
    return None


def listed_statements(listed: str, statements: Collection[str]) -> list[str] | None:
    """Read a list of conflicting statements back into the statements it was written from.

    A statement may hold `; ` itself: the list is read only when one reading alone fits it.

    Args:
        listed (str): Statements separated by `; `, as a conflict question listed them.
        statements (Collection[str]): Statements it may list.

    Returns:
        list[str] | None: The statements listed; None when the list does not read as them, or
            reads as more than one choice of them.
    """
    candidates = {item for item in statements if item}
    # readings[i]: ways to read `listed[i:]`, at most two (two are enough to call it ambiguous).
    readings: dict[int, list[list[str]]] = {}
    for start in range(len(listed) - 1, -1, -1):
        found: list[list[str]] = []
        for item in candidates:
            end = start + len(item)
            if not listed.startswith(item, start):
                continue
            if end == len(listed):
                found.append([item])
            elif listed.startswith("; ", end):
                found.extend([item, *reading] for reading in readings.get(end + 2, []))
        readings[start] = found[:2]
    choices = readings.get(0, [])
    return choices[0] if len(choices) == 1 else None


def defers_contradictions(answer: ChosenAnswer) -> bool:
    """Tell whether a chosen option puts the conflicting statements off for now.

    "Both, depending on the context: I will explain" names neither statement: the conflict stays
    until the explanation comes.

    Args:
        answer (ChosenAnswer): Option chosen.

    Returns:
        bool: True for the option of the conflict question, or of a gate question saved by an
            older version, that defers the choice.
    """
    wording = RULE_QUESTIONS["contradictions"]
    older = answer.question_id.startswith(GATE_ID_PREFIX) and gate_check(answer.question_id) is None
    if not older and gate_rule(answer.question_id) != gate_rule(gate_id("contradictions")):
        return False
    key = statement_key(answer.option)
    return any(key == statement_key(option) for options in wording.options.values() for option in options[2:])
