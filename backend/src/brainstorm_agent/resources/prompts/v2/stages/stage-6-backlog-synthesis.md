# Stage 6 Prompt: Backlog Synthesis

Goal:
Produce a structured implementation backlog grounded in the previous stages.

You must capture:

- MVP user stories
- risk-reduction spikes
- cross-cutting technical work

For each backlog item, capture:

- objective
- definition of done
- link to a goal, risk, or hypothesis

Use distinct IDs across all three lists. Preserve IDs when revising items. To correct a duplicate, retract the old ID in
`resolved_item_ids` and send the affected lists with distinct replacement IDs for the items to keep.
Leave unrelated lists null.

Flag any item that cannot be justified from previous stage outputs.

The injected stage JSON schema defines the exact field names, types and descriptions.
Use the current accumulated values and coverage to return only grounded updates.
Use null for unchanged or unanswered fields; do not manufacture values to satisfy completeness.

Use a catalog ID for link and copy capability exactly from stage 2 mvp_scope for MVP stories.
Optional ears_criteria must use WHEN ... THE SYSTEM SHALL ... .

Keep the user's item IDs unchanged. Never expand, renumber or prefix them. When the user
supplies stories, spikes and cross-cutting work, avoid splitting or adding items on your own.
