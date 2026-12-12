"""Deterministic detection of the session language from user text."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from brainstorm_agent.core.enums import Language

if TYPE_CHECKING:
    from collections.abc import Iterable

# Messages kept in the session state: short answers ("B", "ok") carry no language by themselves.
LANGUAGE_MEMORY_MESSAGES = 8
_WORD = re.compile(r"[a-zà-ÿœæ']+")
_FRENCH_LETTERS = frozenset("àâçéèêëîïôûùüÿœæ")
_MARKERS = {
    Language.FR: frozenset(
        [
            "le",
            "la",
            "les",
            "un",
            "une",
            "des",
            "du",
            "de",
            "au",
            "aux",
            "et",
            "est",
            "sont",
            "pour",
            "avec",
            "dans",
            "sur",
            "par",
            "pas",
            "que",
            "qui",
            "quoi",
            "nous",
            "vous",
            "je",
            "il",
            "elle",
            "ils",
            "notre",
            "nos",
            "votre",
            "vos",
            "mon",
            "ma",
            "mes",
            "ce",
            "cette",
            "ces",
            "leur",
            "leurs",
            "être",
            "avoir",
            "faut",
            "veut",
            "veux",
            "doit",
            "peut",
            "aussi",
            "mais",
            "ou",
            "où",
            "comme",
            "plus",
            "très",
            "sans",
            "chez",
        ],
    ),
    Language.EN: frozenset(
        [
            "the",
            "an",
            "and",
            "is",
            "are",
            "for",
            "with",
            "in",
            "by",
            "not",
            "that",
            "which",
            "what",
            "who",
            "we",
            "you",
            "it",
            "they",
            "our",
            "your",
            "my",
            "this",
            "these",
            "those",
            "their",
            "be",
            "have",
            "has",
            "must",
            "should",
            "can",
            "also",
            "but",
            "or",
            "as",
            "more",
            "very",
            "without",
            "to",
            "of",
            "from",
            "will",
            "would",
        ],
    ),
}


def _scores(text: str) -> dict[Language, int]:
    words = _WORD.findall(text.casefold())
    scores = {language: sum(word in markers for word in words) for language, markers in _MARKERS.items()}
    scores[Language.FR] += sum(char in _FRENCH_LETTERS for char in text.casefold())
    return scores


def detect_language(texts: Iterable[str]) -> Language:
    """Return the language of the first text that is clearly French or English.

    Args:
        texts (Iterable[str]): User texts, most relevant first.

    Returns:
        Language: Detected language, English when undecided.
    """
    for text in texts:
        scores = _scores(text)
        if scores[Language.FR] != scores[Language.EN]:
            return max(scores, key=scores.__getitem__)
    return Language.EN


def session_language(user_message: str, transcript: Iterable[dict[str, str]]) -> Language:
    """Detect the language from the latest message, then from earlier turns, the user's first.

    Args:
        user_message (str): Latest user message (empty for direct edits).
        transcript (Iterable[dict[str, str]]): Bounded conversation transcript.

    Returns:
        Language: Session language for deterministic wording.
    """
    turns = list(transcript)[::-1]
    # A user turn keeps the text typed apart from the answers chosen, which may be in any language.
    earlier = [
        turn.get("typed", turn.get("content", "")) if role == "user" else turn.get("content", "")
        for role in ("user", "assistant")
        for turn in turns
        if turn.get("role") == role
    ]
    return detect_language([user_message, *earlier])


# First assistant message of a session; it also sets the language until the user's own is clear.
WELCOME = {
    Language.EN: (
        "Describe your project in a few sentences: what it is, who it is for and why now. "
        "Free-form notes are fine."
    ),
    Language.FR: (
        "Présentez votre projet en quelques phrases : ce que c'est, pour qui et pourquoi maintenant. "
        "Des notes en vrac conviennent."
    ),
}
# Added to the reply when the stage is ready and only a person can open the next one.
HUMAN_VALIDATION = {
    Language.EN: "Human validation is required before advancing to the next stage.",
    Language.FR: "Une validation humaine est nécessaire avant de passer à l'étape suivante.",
}
# Reason shown next to a decision the owner kept from the product benchmark.
BENCHMARK_RATIONALE = {
    Language.EN: "kept from the product benchmark",
    Language.FR: "retenu du benchmark produits",
}
