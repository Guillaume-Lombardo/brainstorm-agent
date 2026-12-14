# Definition of Done (DoD)

A PR is mergeable if:

- All tests pass in CI.
- New behavior is covered by tests.
- Public contracts (API/CLI/schemas/config) are documented.
- No dead code or obvious duplication without justification.
- Logs/errors are actionable and safe.
- Any introduced debt is explicitly documented (issue or referenced TODO).

## Exceptions

- An exception must be justified in the PR.
- A follow-up issue must be created for accepted debt.

## Framing regression check for each lot

Run the [live evaluation](../evaluation/README.md) on both configured targets at the end of
each lot. Keep credentials outside the repository. Publish the synthetic scenario reports and
compare them with the preceding lot. Check that each target completes at least one realistic
workflow through stage 7, that negative controls stay blocked and that the stored risk register
matches the user's ratings, mitigations and actions. Inspect the resulting backlog and slices.
Record first-attempt recall separately from eventual completion, along with target latency,
tokens per turn, judge retries and any missing assessments. Report regressions explicitly.
The offline replay remains the reproducible CI check.
