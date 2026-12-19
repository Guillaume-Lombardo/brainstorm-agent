"""Pure Markdown and JSON delivery exports for application API callers."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

from brainstorm_agent.core.delivery import (
    DeliveryContract,
    DeliverySlice,
    delivery_checks,
    delivery_waves,
    dependency_graph,
)
from brainstorm_agent.core.document_sections import DocumentItem, ItemKind, SectionKind
from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.vocabulary import COLON, WAVE_ISSUES_FR, document_word
from brainstorm_agent.services.document_sections import bullet, section, sections_markdown

if TYPE_CHECKING:
    from brainstorm_agent.core.document_sections import DocumentSection
    from brainstorm_agent.core.stage_contracts import DeliveryFields


# A line opening or closing a fenced code block.
FENCE_LINE = re.compile(r"^ {0,3}(?:`{3,}|~{3,})", re.MULTILINE)


def _cell(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", "<br>")


def _text(markdown: str, kind: ItemKind = ItemKind.TEXT) -> DocumentItem:
    return DocumentItem(kind=kind, markdown=markdown)


def _values(values: list[str], language: Language, empty: str = "None") -> list[DocumentItem]:
    return [_text(", ".join(values) if values else document_word(empty, language))]


def _contract_item(contract: DeliveryContract, language: Language) -> DocumentItem:
    gap = "\n" if FENCE_LINE.search(contract.specification) else " "
    return bullet(f"{contract.id}{COLON[language]}{gap}{contract.specification}")


def _slice_section(item: DeliverySlice, language: Language) -> DocumentSection:
    scenarios = [
        _text(
            scenario.ears
            or "\n".join(
                f"{document_word(label, language)} {text}"
                for label, text in (
                    ("Given", scenario.given),
                    ("When", scenario.when),
                    ("Then", scenario.then),
                )
            ),
        )
        for scenario in item.integration_scenarios
    ]
    root = section(
        SectionKind.SLICE,
        f"{document_word('Slice', language)} {item.id}",
        language,
        level=2,
        anchor=f"Slice {item.id}",
    )
    root.children = [
        section(SectionKind.DELIVERY, heading, language, items)
        for heading, items in (
            ("Goal", [_text(item.goal)]),
            ("Backlog items", _values(item.backlog_item_ids, language)),
            ("Owned domain", _values(item.owned_domain, language, "Cross-cutting foundation")),
            (
                "Provided contracts",
                [_contract_item(contract, language) for contract in item.provided_contracts],
            ),
            ("Consumed contracts", _values(item.consumed_contracts, language)),
            (
                "Declared dependencies",
                _values(
                    item.dependencies,
                    language,
                    "None" if language is Language.EN else "No dependencies",
                ),
            ),
            ("Integration scenarios", scenarios),
            ("Required stubs", [bullet(stub) for stub in item.stubs]),
        )
        if items
    ]
    return root


def _table(header: str, divider: str, rows: list[str], language: Language) -> list[DocumentItem]:
    if not rows:
        return []
    return [_text("\n".join([f"| {document_word(header, language)}", divider, *rows]), ItemKind.TABLE)]


def delivery_sections(fields: DeliveryFields, language: Language) -> list[DocumentSection]:
    """Build the document's plan, including incomplete slices.

    Args:
        fields (DeliveryFields): Accumulated delivery fields.
        language (Language): Requested language.

    Returns:
        list[DocumentSection]: Slice table, waves, contract matrix and individual specifications.
    """
    slices = fields.slices or []
    try:
        waves = delivery_waves(slices)
        wave_items = [
            bullet(f"{document_word('Wave', language)} {index}{COLON[language]} {', '.join(wave)}")
            for index, wave in enumerate(waves)
        ]
    except ValueError as exc:
        reason = WAVE_ISSUES_FR.get(str(exc), str(exc)) if language is Language.FR else str(exc)
        wave_items = [bullet(f"{document_word('Unavailable', language)}{COLON[language]} {reason}")]
    contracts = [
        f"| {_cell(c.id)} | {s.id} | {', '.join(x.id for x in slices if c.id in x.consumed_contracts)} | {_cell(c.specification)} |"
        for s in slices
        for c in s.provided_contracts
    ]
    return [
        *[
            section(SectionKind.DELIVERY, heading, language, items)
            for heading, items in (
                (
                    "Delivery slices",
                    _table(
                        "Slice | Goal | Backlog |",
                        "| --- | --- | --- |",
                        [
                            f"| {s.id} | {_cell(s.goal)} | {_cell(', '.join(s.backlog_item_ids))} |"
                            for s in slices
                        ],
                        language,
                    ),
                ),
                ("Delivery waves", wave_items),
                (
                    "Contract matrix",
                    _table(
                        "Contract | Owner | Consumers | Specification |",
                        "| --- | --- | --- | --- |",
                        contracts,
                        language,
                    ),
                ),
            )
            if items
        ],
        *[_slice_section(s, language) for s in slices],
    ]


def _validated_slices(fields: DeliveryFields, previous: dict[str, Any]) -> list[DeliverySlice]:
    failed = [key for key, passed in delivery_checks(fields.model_dump(), previous).items() if not passed]
    if failed:
        raise ValueError("Delivery plan is not ready: " + ", ".join(failed))
    return fields.slices or []


def export_slice_specs(
    fields: DeliveryFields,
    previous: dict[str, Any],
    language: Language = Language.EN,
) -> dict[str, str]:
    """Export one standalone Markdown artifact per slice of a validated plan.

    Args:
        fields (DeliveryFields): Delivery plan.
        previous (dict[str, Any]): Prior stage fields for authoritative validation.
        language (Language): Requested language.

    Returns:
        dict[str, str]: Safe filenames mapped to Markdown contents.

    Raises:
        ValueError: Plan violates a deterministic delivery rule.
    """  # ruff: ignore[extraneous-docstring-exception] - propagated domain validation
    slices = _validated_slices(fields, previous)
    graph = dependency_graph(slices)
    waves = delivery_waves(slices)
    specs = {}
    for item in slices:
        root = _slice_section(item, language)
        wave = next(index for index, members in enumerate(waves) if item.id in members)
        root.children.extend([
            section(
                SectionKind.DELIVERY,
                "Effective dependencies",
                language,
                _values(
                    sorted(graph[item.id]),
                    language,
                    "None" if language is Language.EN else "No dependencies",
                ),
            ),
            section(SectionKind.DELIVERY, "Wave", language, [_text(str(wave))]),
        ])
        specs[f"{item.id}.md"] = sections_markdown([root])
    return specs


def export_backlog_json(fields: DeliveryFields, previous: dict[str, Any]) -> str:
    """Serialize validated slice assignments, full backlog items, dependencies and waves.

    Args:
        fields (DeliveryFields): Delivery plan.
        previous (dict[str, Any]): Prior stage field snapshots.

    Returns:
        str: JSON artifact for parallel delivery tooling.

    Raises:
        ValueError: Plan violates a deterministic delivery rule.
    """  # ruff: ignore[extraneous-docstring-exception] - propagated domain validation
    slices = _validated_slices(fields, previous)
    graph = dependency_graph(slices)
    waves = delivery_waves(slices)
    return json.dumps(
        {
            "backlog": previous.get(Stage.STAGE_6_BACKLOG_SYNTHESIS, {}),
            "waves": waves,
            "slices": [
                {
                    **s.model_dump(),
                    "dependencies": sorted(graph[s.id]),
                    "wave": next(i for i, wave in enumerate(waves) if s.id in wave),
                }
                for s in slices
            ],
        },
        ensure_ascii=False,
        indent=2,
    )
