from __future__ import annotations

import re
from pathlib import Path
from typing import cast

import pytest

from brainstorm_agent.core import delivery
from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.stage_contracts import STAGE_MODELS
from brainstorm_agent.core.vocabulary import (
    FIELD_LABELS,
    STAGE_NAMES,
    WAVE_ISSUES_FR,
    covered_summary,
    field_label,
    vocabulary_export,
)


@pytest.mark.parametrize("language", list(Language))
def test_every_field_of_every_stage_has_a_label_in_every_language(language: Language) -> None:
    names = {name for model in STAGE_MODELS.values() for name in model.model_fields}
    assert names <= set(FIELD_LABELS[language])
    assert set(STAGE_NAMES[language]) == set(Stage)


def test_a_field_without_a_label_keeps_its_name() -> None:
    assert field_label("users_actors", Language.FR) == "Utilisateurs et acteurs"
    assert field_label("unknown_field", Language.FR) == "unknown_field"


def test_the_interface_copy_is_keyed_by_language_tag() -> None:
    exported = cast("dict[str, dict[str, dict[str, str]]]", vocabulary_export())
    assert exported["fields"]["fr"]["users_actors"] == "Utilisateurs et acteurs"
    assert exported["stages"]["en"]["stage_1_problem_framing"] == "Problem framing"


def test_every_reason_the_delivery_waves_fail_has_a_french_wording() -> None:
    source = Path(delivery.__file__).read_text(encoding="utf-8")
    reasons = set(re.findall(r'raise ValueError\("([^"]+)"\)', source))
    assert reasons
    assert reasons == set(WAVE_ISSUES_FR)


@pytest.mark.parametrize(
    ("covered", "missing", "expected"),
    [
        (
            ["problem_statement"],
            ["users_actors"],
            "Cadrage du problème couvre pour l'instant\u00a0: Problème. Reste à préciser\u00a0: Utilisateurs et acteurs.",
        ),
        (
            ["problem_statement"],
            [],
            "Cadrage du problème couvre pour l'instant\u00a0: Problème. Tous les champs requis sont clairs.",
        ),
        (
            [],
            ["problem_statement"],
            "Cadrage du problème demande encore des précisions. Reste à préciser\u00a0: Problème.",
        ),
    ],
)
def test_the_server_summary_names_what_the_stage_covers_and_what_stays_open(
    covered: list[str],
    missing: list[str],
    expected: str,
) -> None:
    assert covered_summary(Stage.STAGE_1_PROBLEM_FRAMING, covered, missing, [], Language.FR) == expected


def test_the_server_summary_never_calls_clear_a_stage_a_check_refuses() -> None:
    summary = covered_summary(
        Stage.STAGE_0_PITCH,
        ["pitch_summary"],
        [],
        ["Le pitch doit décrire l'idée en au moins cinq mots."],
        Language.FR,
    )
    assert summary == (
        "Pitch couvre pour l'instant\u00a0: Résumé du pitch. "
        "À corriger\u00a0: Le pitch doit décrire l'idée en au moins cinq mots."
    )
