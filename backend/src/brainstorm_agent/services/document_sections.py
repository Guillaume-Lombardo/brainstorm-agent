"""Compose sections and serialize them to Markdown."""

from __future__ import annotations

from typing import TYPE_CHECKING

from brainstorm_agent.core.document_sections import DocumentItem, DocumentSection, ItemKind
from brainstorm_agent.core.vocabulary import document_word

if TYPE_CHECKING:
    from typing import Literal

    from brainstorm_agent.core.document_sections import SectionKind
    from brainstorm_agent.core.enums import Language


def section(  # ruff: ignore[too-many-parameters] - Heading, placement and comment metadata are independent.
    kind: SectionKind,
    heading: str,
    language: Language,
    items: list[DocumentItem] | None = None,
    *,
    level: Literal[1, 2, 3] = 3,
    anchor: str | None = None,
) -> DocumentSection:
    """Build a section with a localized heading.

    Args:
        kind (SectionKind): Role in the document.
        heading (str): Fixed heading or already localized stage or slice name.
        language (Language): Requested language.
        items (list[DocumentItem] | None): Initial content.
        level (Literal[1, 2, 3]): Markdown heading level.
        anchor (str | None): Stable section key for comments.

    Returns:
        DocumentSection: Heading and its typed items.
    """
    return DocumentSection(
        kind=kind,
        heading=document_word(heading, language),
        level=level,
        anchor=anchor,
        items=items or [],
    )


def bullet(text: str, kind: ItemKind = ItemKind.BULLET) -> DocumentItem:
    """Keep continuation lines inside their list item.

    Args:
        text (str): Item content as Markdown.
        kind (ItemKind): Role of the item.

    Returns:
        DocumentItem: Bulleted Markdown and its kind.
    """
    return DocumentItem(kind=kind, markdown="- " + text.replace("\n", "\n  "))


def _blocks(section: DocumentSection) -> list[str]:
    return [
        f"{'#' * section.level} {section.heading}",
        "\n".join(item.markdown + (item.answer_options or "") for item in section.items),
        *(block for child in section.children for block in _blocks(child)),
    ]


def sections_markdown(sections: list[DocumentSection]) -> str:
    """Write the full document from the same sections the API serves.

    Args:
        sections (list[DocumentSection]): Localized sections in order.

    Returns:
        str: Markdown, including a final line break for diffs and exports.
    """
    return "\n\n".join(block for section in sections for block in _blocks(section) if block) + "\n"
