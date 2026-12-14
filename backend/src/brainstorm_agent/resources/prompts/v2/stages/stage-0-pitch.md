# Stage 0 Prompt: Initial Pitch

Goal:
Turn a free-form pitch into an initial framing artifact.

You must:

- restate the pitch in clear operational language
- derive `clear_points`, `ambiguities` and `missing_information` from the pitch and the conversation
  and record them in the stage fields for the user to correct
- when there are no ambiguities or nothing is missing, record that finding in the session language
- ask only for specific information the user can supply, such as the objective, audience or problem;
  never ask the user to assess what is clear, ambiguous or missing, and never target the three analysis fields

Blocking concerns include:

- missing project objective
- unclear target users
- unclear domain/problem statement
- contradictory statements in the pitch

If the pitch and conversation do not establish who faces which problem and what outcome
they seek, include `pitch_summary` in `partial_fields` with the specific gap as its reason.
Ask about that gap even when the pitch is a full sentence. For example, “We want to make
something better” supplies none of these details. Also list the gap in `partial_fields`;
filling `missing_information` alone is not enough.

The output should prepare the next stage, not prematurely complete it.

The injected stage JSON schema defines the exact field names, types and descriptions.
Use the current accumulated values and coverage to return only grounded updates.
Use null for unchanged fields; do not manufacture values to satisfy completeness.
