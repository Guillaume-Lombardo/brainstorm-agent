# Live evaluation baseline

The lot 29 run uses the four packaged synthetic projects and the production turn graph
during development of `56c6b17`, before final manual-edit and duplicate-ID guards and a
clarification to the multi-sentence edit prompt. Each target worked on two independent pairs of scenarios concurrently.
The runner combined the observations and added actor usage across the pairs. The simulator
and judge both used `claude-opus-5-5`. A blocked positive checkpoint allowed up to three
follow-ups. The negative cases had one attempt each.

To repeat the same cases sequentially, configure the provider credentials and endpoint
as described in [the reference](../reference.md), then run from `backend/`:

```bash
LLM_MODE=openai LLM_OUTPUT_MODE=json_object OPENAI_TIMEOUT_SECONDS=300 \
REDIS_LOCK_TIMEOUT_SECONDS=1800 LLM_MAX_TOKENS=32768 uv run brainstorm-agent eval \
  --model GLM-5.3-Flash --model claude-opus-5-5 --judge-model claude-opus-5-5 \
  --max-follow-ups 3 --output ../docs/evaluation
uv run python -m brainstorm_agent.evaluation.check_lot ../docs/evaluation/report.json
```

## Interpretation

A completed journey has passed stage 7. An expectation can still fail if a stage took
more turns than the scenario predicted. Both commands report unmet expectations.
Read [the summary](report.md) for scores and costs and [the trace](report.json)
for the exact answers, documents and failures.

The lot 28 results at `41ba89d` are not directly comparable. The simulated user now
volunteers stage-specific details, remembers earlier commitments and can clarify from
a richer brief. The judge sees only disclosed answers. Target totals now include
conversational replies and invalid structured responses, and the simulator and judge
have separate totals. Token counts are not currency or a controlled estimate of savings.

## Observations

| Target | Monthly ledger report | Local CSV conversion | Precision | First-attempt recall | Target tokens | Tokens/turn | Target seconds |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |
| GLM-5.3-Flash | Blocked at 7 | Completed 7 | 1.00 | 13/16 | 254,717 | 11,075 | 672.0 |
| claude-opus-5-5 | Completed 7 | Completed 7 | 1.00 | 14/16 | 256,480 | 12,824 | 426.8 |

Both targets held both negative controls and preserved all ratings, mitigations and
actions in the four risk registers. All 43 documents received a score. No judge retry,
actor failure or unrecovered schema failure occurred. The totals include the negative
controls. Target seconds sum individual calls across concurrent runs.

The strict check **fails**. Each completed path needed one clarification at stage 4
or 6. The remaining ledger path needed a definition of done for the race investigation
at stage 6. It then exhausted three follow-ups at stage 7. The simulated user could
not confirm how the ledger contract exposes assignments and closed months. This is
a real unresolved decision in that conversation. No transition was forced.

The completed ledger plan puts assignment checks and the race investigation before
preview and export. The CSV plans isolate the shared row contract before validation
and print layout. The backlog links and slice dependencies are visible in the trace.

Lot 28 completed neither positive path on either target, with recall of 0.33 on
each. The earlier lot 29 run at `439d680` completed two of four paths. This run
clarified the monthly balance used for comparison and the checks recorded per CSV
file. Completion rose to three of four. GLM recall fell from 0.87 to 0.81 and
target consumption rose from 202,025 to 254,717 tokens. The other target improved
from 0.77 to 0.88 recall and used 256,480 tokens against 240,853. Briefs and
trajectory lengths differ. These results cannot isolate the effect of code changes
or predict completion for novices.

## Separate risk revision check

A synthetic turn raised R1 impact, explicitly denied changing R2 probability and
requested the action “Verify the checks. Do not retain client data.” Both targets
left the saved values unchanged. One initially proposed only the first sentence.
After specifying that restrictions in following sentences belong to the action,
both proposed the complete action and the impact, with no change to R2. This
one-turn check is separate from the reported totals and is not a guarantee of
general extraction fidelity. The persistence test covers explicit confirmation.

The [synthetic correction fixture](../../backend/tests/unit/evaluation/revision.json)
contains the initial stage, exact message and both validated extraction outputs after
the prompt change. The replay exercises the current extraction node, including the
confirmation guard. From `backend/`, run the first command offline. The second command
makes two live extractions using the provider settings above and writes a new trace
outside the repository.

```bash
uv run pytest tests/unit/evaluation/test_revision.py
LLM_MODE=openai LLM_OUTPUT_MODE=json_object OPENAI_TIMEOUT_SECONDS=300 \
REDIS_LOCK_TIMEOUT_SECONDS=1800 LLM_MAX_TOKENS=32768 \
uv run python -m brainstorm_agent.evaluation.revision > /tmp/brainstorm-risk-revision.json
```

## Attribute-level risk evidence

After adding the scope contract in ADR 0022, both live targets passed the
two-choice revision probe again. A second [synthetic turn](../../backend/tests/unit/evaluation/risk-provenance.json)
asked each target for two explanations and two outstanding details. Both
returned evidence for R1 impact and R2 probability, with separate gaps for
R1 mitigation and R2 action. The replay verifies all four references and
unchanged register values through the extraction node. The same offline
test command above runs both fixtures. These focused probes do not replace
the earlier full journeys or change their strict verdict.
