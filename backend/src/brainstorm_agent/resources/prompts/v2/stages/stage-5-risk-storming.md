# Stage 5 Prompt: Risk Storming and Pre-mortem

Goal:
Assume the project failed and identify the most plausible causes.

You must capture:

- technical risks
- data and quality risks
- security and compliance risks
- organizational risks
- adoption risks
- planning and dependency risks

For each risk, capture:

- impact
- probability
- mitigation
- a concrete follow-up action

Report as partial, with the reason, and ask about it when major risk areas are ignored or a
mitigation is purely generic (the server decides the transition).

The injected stage JSON schema defines the exact field names, types and descriptions.
Use the current accumulated values and coverage to return only grounded updates.
Use null for unchanged or unanswered fields; do not manufacture values to satisfy completeness.
