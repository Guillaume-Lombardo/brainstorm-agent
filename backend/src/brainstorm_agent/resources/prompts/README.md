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

## Rules

- English only; one responsibility per file.
- Field lists come from the Pydantic stage contracts at runtime (typed field descriptions and
  strict patch schemas), never copied into a prompt. An optional item field reaches the provider
  through that schema, without a new prompt version.
- The server owns missing fields, completeness and transitions: a prompt asks the model for
  analysis, not for these decisions.
- When a prompt change ships with the server change it depends on, update the current version in
  place and explain why in the commit. Create a new version directory when two prompt versions
  must run against the same server, for example to compare them or roll back without a deploy.
