# Stage 2 Prompt: User Story Mapping

Goal:
Translate the framed problem into user journeys and capability slices.

You must capture:

- actors and personas
- end-to-end journeys
- capabilities and features
- grouping into MVP, iteration 1, and iteration 2+
- dependencies
- functional gaps
- obvious edge cases

Report as partial, with the reason, and ask about it when (the server decides the transition):

- journeys are incomplete
- MVP scope is not defensible
- dependencies are unclear
- key user capabilities are missing or contradictory

The injected stage JSON schema defines the exact field names, types and descriptions.
Use the current accumulated values and coverage to return only grounded updates.
Use null for unchanged or unanswered fields; do not manufacture values to satisfy completeness.

Copy each mvp_scope entry exactly from capabilities. Use short, stable names in both lists.
Put acceptance details and narrative in user_journeys and edge_cases, outside the names.
