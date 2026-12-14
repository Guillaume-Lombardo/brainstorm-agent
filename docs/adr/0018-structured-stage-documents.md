# 0018 - Structured stage documents

## Context

The backend stored an English Markdown document for each version. The backend and workspace
parsed that Markdown separately to localize it and recover its sections.

## Decision

Each new version keeps the typed rendering inputs with its existing summary, facts, assumptions,
decisions, risks and questions. The snapshot captures the stage fields, checks, clarifications and
the benchmark content shown and the owner's selection at that version. The existing document JSON
column for risks accepts an object containing the risks and the snapshot. Older rows still
contain a list.

The backend builds localized sections from the version and uses those sections to write Markdown.
The workspace reads the sections directly. Comment anchors retain the original English section
keys. Older versions return their stored Markdown and their comments appear in the review notes. When
the latest version is older than the snapshot format, the owner can add a note for the whole stage.

A completed turn streams the version it wrote. A turn that only asks for help sends the existing
stage Markdown in its reply and leaves the document history unread.

## Consequences

The database schema needs no migration. Deployments must use the new reader once they write the
new JSON format. New documents can be rendered in either session language. A diff involving an
older version uses English for both sides.

This supersedes the document parsing and localization decisions in ADR 0016.
