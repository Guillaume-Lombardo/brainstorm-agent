"""Render the benchmark snapshot held by a stage document."""

from __future__ import annotations

from typing import TYPE_CHECKING

from brainstorm_agent.core.document_sections import DocumentItem, ItemKind, SectionKind
from brainstorm_agent.core.enums import Language
from brainstorm_agent.core.research import escape_markdown
from brainstorm_agent.core.vocabulary import BENCHMARK_LABELS_FR, COLON, RECOMMENDATIONS
from brainstorm_agent.services.document_sections import bullet, section

if TYPE_CHECKING:
    from brainstorm_agent.core.document_sections import DocumentSection
    from brainstorm_agent.core.research import BenchmarkSnapshot


def benchmark_section(snapshot: BenchmarkSnapshot, language: Language) -> DocumentSection:
    """Render the evidence, proposals and choices captured with a document version.

    Args:
        snapshot (BenchmarkSnapshot): Benchmark data and selection saved with the document.
        language (Language): Requested language.

    Returns:
        DocumentSection: Benchmark heading and sections.
    """
    colon = COLON[language]
    labels = BENCHMARK_LABELS_FR if language is Language.FR else {}
    facts = []
    for product in snapshot.synthesis.products:
        lines = [
            f"[{escape_markdown(product.name)}](<{product.url}>){colon} {escape_markdown(product.summary)}",
        ]
        evidence = labels.get("Evidence", "Evidence")
        lines.extend(f"- {evidence}{colon} {url}" for url in product.evidence_urls)
        lines.extend(f"- {escape_markdown(feature)}" for feature in product.key_features)
        if product.pricing:
            pricing = labels.get("Pricing (as reported)", "Pricing (as reported)")
            lines.append(f"- {pricing}{colon} {escape_markdown(product.pricing)}")
        facts.append(bullet("\n".join(lines)))

    assumptions = [bullet(escape_markdown(text)) for text in snapshot.synthesis.assumptions] + [
        bullet(
            f"{escape_markdown(item.feature)}{colon} {RECOMMENDATIONS[language][item.recommendation]} "
            f"— {escape_markdown(item.justification)}",
        )
        for item in snapshot.synthesis.features
    ]
    decisions = [
        bullet(escape_markdown(item.feature))
        for item in snapshot.synthesis.features
        if item.id in snapshot.selected_ids
    ]
    questions = [bullet(escape_markdown(text)) for text in snapshot.synthesis.open_questions]
    version_label = labels.get("Version", "Version")
    result = section(
        SectionKind.BENCHMARK,
        "Benchmark",
        language,
        [DocumentItem(kind=ItemKind.TEXT, markdown=f"{version_label}{colon} {snapshot.version}")],
        level=2,
        anchor="Benchmark",
    )
    result.children = [
        section(kind, heading, language, items)
        for kind, heading, items in (
            (SectionKind.FACTS, "Facts (sourced snippets)", facts),
            (SectionKind.ASSUMPTIONS, "Assumptions (to confirm)", assumptions),
            (SectionKind.DECISIONS, "Decisions (owner selected)", decisions),
            (SectionKind.OPEN_QUESTIONS, "Open questions", questions),
        )
        if items
    ]
    return result
