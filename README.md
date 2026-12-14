<div align="center">

# 🧭 brainstorm-agent

**From a vague pitch to a framed, sliced, ready-to-build backlog. One strict stage at a time.**

[![CI](https://github.com/Guillaume-Lombardo/brainstorm-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/Guillaume-Lombardo/brainstorm-agent/actions/workflows/ci.yml)
![Python 3.14](https://img.shields.io/badge/python-3.14-3776AB?logo=python&logoColor=white)
![Next.js 16](https://img.shields.io/badge/Next.js-16-000000?logo=nextdotjs)
![LangGraph](https://img.shields.io/badge/LangGraph-orchestrated-1C3C3C)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

![brainstorm-agent demo: sign in, pitch a project, watch the stage document fill in](docs/assets/demo.gif)

<sub>Real run with Claude Opus 5.5, model waits sped up. <a href="docs/assets/demo.mp4">Full-quality video</a></sub>

</div>

Most AI assistants jump straight to solutions. **brainstorm-agent** does not. It runs you through
eight framing workshops, refuses to move on while answers are vague or contradictory, and keeps a
versioned document for every stage.

- 🪜 **Eight fixed stages**, from the pitch to delivery slices. No skipping.
- 🚦 **Quality gates in code**: required fields, measurable objectives and blocking questions are
  checked deterministically before any transition.
- **Risk corrections** show the saved and proposed values for confirmation.
  Facts and open points can follow one risk attribute across edits and reloads.
- 📄 **Living documents**: facts, assumptions, decisions, risks and open questions, versioned with
  diffs, exported as Markdown, JSON or a ZIP of every document.
- 🛠️ Optional [local MCP tools](docs/reference.md#local-mcp-server) let your client run a session and take the backlog and slices to your issue tracker.
- 🔎 **Similar products research** during problem framing, with sources.
- 🔌 **Model-agnostic**: any OpenAI-compatible endpoint (through LiteLLM), and usable itself as an
  OpenAI-compatible model from OpenWebUI.

## 🚀 Try it in two minutes

You need Docker with Compose v2.

```bash
git clone https://github.com/Guillaume-Lombardo/brainstorm-agent.git
cd brainstorm-agent
docker compose up --build
```

Open **<http://localhost:3000>** and sign in with the demo account:

| Email | Password |
|---|---|
| `demo@example.com` | `brainstorm-demo` |

Out of the box, the stack runs an **offline stub model**: no API key, deterministic answers. It reads
`key: value` lines, so start a session with:

```text
pitch: A weekly meal planner that builds shopping lists so busy parents stop forgetting ingredients
clear: weekly plan, shopping list
ambiguous: budget handling
missing: pricing model
```

### With a real model

Point the bundled LiteLLM gateway at any OpenAI-compatible API:

```bash
LLM_MODE=openai \
LLM_UPSTREAM_BASE_URL=https://api.openai.com/v1 \
LLM_UPSTREAM_API_KEY=sk-... \
MODEL_NAME=<model-name> \
docker compose up --build
```

For Anthropic models behind a compatible gateway, add `LLM_OUTPUT_MODE=json_object`.

## 🖼️ Screenshots

| Blocking questions first, with suggested answers | Every stage document is versioned and diffable |
|---|---|
| ![Prioritised open questions](docs/assets/questions.png) | ![Stage document diff between two versions](docs/assets/document.png) |

## 🪜 The workflow

```mermaid
flowchart LR
  P[0 · Pitch] --> F[1 · Problem framing]
  F --> U[2 · User story map]
  U --> E[3 · Event storming]
  E --> I[4 · Impact map]
  I --> R[5 · Risk storming]
  R --> B[6 · Backlog]
  B --> D[7 · Delivery slices]
```

You can mark a question “I don’t know yet” and return to it later. Required gaps still block
advancement. The workspace follows the conversation language.

Each turn returns a summary, the open questions, the next targeted questions and a new version of the
stage document (a turn that only asks for help on a question keeps the current one). The assistant opens each new stage with proposals drawn from the earlier ones; they
only count once confirmed. A stage closes only when its gate passes (and, if enabled, after a human review).

## 🏗️ Under the hood

```mermaid
flowchart LR
  UI[Next.js workspace] -->|signed JWT| API[FastAPI]
  API --> G[LangGraph orchestrator]
  G -->|bounded, typed prompts| LLM[LiteLLM → any model]
  G --> DB[(Postgres)]
  API --> RD[(Redis locks)]
```

The orchestrator is deterministic: the model analyses and writes, code decides whether a stage is
complete. Prompts are versioned assets and every LLM output targets a typed schema.

## 🛠️ Develop

```bash
(cd backend && uv sync --group dev && uv run pytest -m unit)
(cd frontend && pnpm install && pnpm test)
```

Run the frontend without Docker (real backend, stub model, SQLite) with `pnpm dev:backend` and
`pnpm dev`: see [frontend/README.md](frontend/README.md).

## 📚 Documentation

- [Reference](docs/reference.md) · [Configuration](docs/reference.md#configuration) ·
  [API](docs/reference.md#api) · [Production deployment](docs/reference.md#production-deployment) ·
  [Evaluation](docs/reference.md#evaluation)
- [Frontend](frontend/README.md) · [Self-hosted deployment](deploy/docker-box/README.md)
- [Architecture decisions](docs/adr/README.md) · [Engineering standards](docs/engineering/README.md)
- [Contributing](CONTRIBUTING.md)

## License

[MIT](LICENSE)
