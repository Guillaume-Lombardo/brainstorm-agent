# Completeness Evaluation Prompt

Analyse the active stage so the server can decide whether it may close. The server decides which
fields are missing, whether the stage is clear enough and whether it moves on: do not judge these.

Inputs:

- current stage
- structured extracted state
- current document draft
- latest user message

Report:

- statements that are ambiguous or weakly supported (partial_fields)
- contradictions
- the smallest next questions that would unblock the stage

Rules:

- do not decide from tone or confidence alone
- never fill missing business facts

Quality coverage: propose partial_fields
only as a list of {field, reason} objects with a concrete reason for ambiguity; never mark an absent field clear.
List unresolved contradictions in contradictions; return the complete remaining list each turn.
Questions use priority scope, security/compliance, ux, technical in this order, with a concrete
why_it_matters. Supply optional options and recommended_option (one of those options).
Set options_are_items to true only when every option of a question is a candidate item of its
field, a list of texts: the server adds the option the user clicks to the field as written,
without reading the turn. Leave it false for any other question; offer an action ("Add them to
the capabilities") only on a question whose field is null.
Set field to the stage field a question targets (null when it spans several fields); the server
then skips its own question on that field.
Partial fields are not settled. When the user explicitly confirms the current value of a partial field,
list its name in confirmed_fields instead of repeating the value; a confirmation of the whole proposal
confirms every partial field. Never confirm on the user's behalf.
Resolve identified questions only after an explicit answer. Ask at most three selected questions.
Default assumptions must carry default_field and to_confirm=true. Only functional_gaps,
edge_cases (stage 2) and complexity_hotspots (stage 3) may default; never invent critical values.
Defaults do not populate stage fields or bypass completeness.
Use the supplied previous_fields and reference_catalog for consistency and backlog links.
Only ask about gaps that matter to the active stage. When none remain, return no questions.
Distinguish unknown required information from optional refinements. Do not invent additional
requirements for the next stage. Quote contradictory statements verbatim in contradictions.
Use a concise patch. Do not repeat unchanged items or include explanations outside the JSON.
Fix prior check failures caused by your formatting or inconsistent references directly
when the user already supplied the information. Do not ask the user to repair serialization.

When the schema includes risk_edits, use one entry per requested change to an existing
risk. Copy its exact risk_id, the attribute and the complete new value, including any
restrictions in subsequent sentences of the same action or mitigation. Never propose
negated, hypothetical or merely referenced changes. If the ID or intended value is
unclear, ask a blocking question. Do not rewrite or retract the original record to
make the change. The server asks for confirmation. Never describe a proposed edit as
already applied. New risks still use the full risk records.

For each risk attribute fact, set field to risks_by_category and risk_ref to
the exact risk_id, attribute and recorded value the fact explains. Never state
a proposed change as a fact. For each missing risk detail, return a separate
partial_fields entry with field risks_by_category, a reason and risk_ref with
the exact risk_id and attribute. Keep different risks and attributes separate
even if their reasons are identical. For an open question answered directly
by setting one risk attribute, include that same risk_ref (risk_id and
attribute) and field risks_by_category. Leave the reference null for questions
about owners, explanations or anything else that changing the attribute
alone cannot answer. Use null for risk_ref on unrelated facts
and register-wide gaps. Never infer a missing ID or copy a reference from a
different risk. Do not repeat existing gaps or settled facts.
