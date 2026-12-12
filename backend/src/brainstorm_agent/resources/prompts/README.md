# Prompts

## Purpose

This directory stores versioned prompt assets for the brainstorming backend.
Prompts are externalized so they remain reviewable, testable, and easy to evolve without hiding product rules in code.

## Layout

- `v1/system.md`: global system prompt
- `v1/stages/`: one prompt per workflow stage
- `v1/evaluation/`: prompts for completeness and contradiction analysis
- `v1/rendering/`: prompts for Markdown generation

## Rules

- Keep prompts in English.
- One responsibility per file.
- Version prompts by directory (`v1`, `v2`, ...).
- Do not encode the only source of truth in prompts; mirror critical rules in code and schemas.
- Prefer schema-targeted outputs over open-ended prose when prompts feed application logic.

## Migration Policy

- Minor wording changes may update the current version if contracts do not change.
- Any output-shape or behavioral contract change should create a new prompt version directory.

## v2

v2 injects typed stage field descriptions and strict patch schemas at runtime. Additive optional
item fields, such as the `field` a fact states, reach the provider through that schema and its
descriptions, without a new prompt version. Field lists
are derived from the Pydantic contracts, never duplicated in prompt assets. Previous stage
context is summarized; current state and recent transcript are bounded separately. The rendering
asset is a template consumed by the deterministic Markdown renderer. v1 remains unchanged, apart
from `stages/opening.md`, which both versions need: it drives the turn where the assistant starts a
stage. `evaluation/question-help.md` is shared the same way: it suggests answers to an open question
or rewrites it in simpler words, at the user's request.
