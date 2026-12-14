# Prompts

Versioned prompt assets of the brainstorming backend. `PROMPT_VERSION` picks the directory (`v2`,
the only version today). Prompts stay outside the code so they can be reviewed and tested; the
rules they describe also live in the domain code and the schemas.

## Layout

- `system.md`: global system prompt
- `stages/`: one prompt per workflow stage, plus `opening.md`, the turn where the assistant starts
  a stage
- `evaluation/`: stage analysis (`completeness.md`), contradiction challenge, and help on one open
  question (suggested answers or a simpler wording)
- `research/`: benchmark search queries and synthesis
- `rendering/`: the template the deterministic Markdown renderer fills

## Rules

- English only; one responsibility per file.
- Field lists come from the Pydantic stage contracts at runtime (typed field descriptions and
  strict patch schemas), never copied into a prompt. An optional item field reaches the provider
  through that schema, without a new prompt version.
- The server owns missing fields, completeness and transitions: a prompt asks the model for
  analysis, not for these decisions.
- A wording change may update the current version when no contract changes; a change of output
  shape or behaviour contract needs a new version directory.
