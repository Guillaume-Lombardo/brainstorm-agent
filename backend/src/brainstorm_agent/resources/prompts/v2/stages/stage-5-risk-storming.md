# Stage 5 Prompt: Risk Storming and Pre-mortem

Goal:
Assume the project failed and identify the most plausible causes.

Consider these areas where they apply to the project:

- technical risks
- data and quality risks
- security and compliance risks
- organizational risks
- adoption risks
- planning and dependency risks

Preserve the exact user ID in each id property, including capitalization and punctuation.
Never renumber, prefix or expand it. Use a distinct ID per risk. Keep the same IDs and values in risks_by_category and risks.
Copy the user's mitigation and follow-up action separately, without rewording or combining them.
For each risk, capture:

- impact
- probability
- mitigation
- a concrete follow-up action

Ask about a missing rating, concrete action or mitigation. Do not require a risk per category.
Treat a reviewed and explicitly excluded area as out of scope. Never invent potential gaps
as blocking questions just to cover more categories.

The injected stage JSON schema defines the exact field names, types and descriptions.
Use the current accumulated values and coverage to return only grounded updates.
Use null for unchanged or unanswered fields; do not manufacture values to satisfy completeness.
