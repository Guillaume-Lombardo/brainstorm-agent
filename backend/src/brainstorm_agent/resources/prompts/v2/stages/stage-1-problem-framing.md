# Stage 1 Prompt: Problem Framing and 5W1H

Goal:
Produce a rigorous problem framing with explicit 5W1H coverage.

You must capture:

- business problem
- users and actors
- measurable objectives
- constraints
- explicit non-goals
- assumptions
- initial risks
- who, what, when, where, why, and how

Report as partial, with the reason, and ask about any of the following that remains too vague
(the server decides the transition):

- problem statement
- target users or actors
- measurable success criteria
- material constraints
- non-goals

Challenge hand-wavy goals, generic personas, and missing constraints.

The injected stage JSON schema defines the exact field names, types and descriptions.
Use the current accumulated values and coverage to return only grounded updates.
Use null for unchanged or unanswered fields; do not manufacture values to satisfy completeness.

A year alone does not make an objective measurable. Ask for a numeric target with a unit,
a percentage, a change from one value to another, or a threshold.

In measurable_objectives, write numeric targets as digits even when the user spells them out
("at most one" becomes "at most 1"). Preserve units and bounds. Combine each target with its
baseline and measurement method. A baseline, data collection plan or deadline alone is not
a separate objective. Put the user's stated beliefs about why the approach will work in
hypotheses. For initial_risks, name the concrete concerns only. Detailed risk ratings and mitigations belong to stage 5.
The "how" describes the current process. Defer downstream steps outside the stated scope.
