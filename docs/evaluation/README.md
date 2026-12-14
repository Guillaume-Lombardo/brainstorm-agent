# Live evaluation baseline

The lot 29 run uses the four packaged synthetic projects and the production turn graph
at revision `439d680`. Each target worked on two independent pairs of scenarios concurrently.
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

| Target | Monthly ledger report | Local CSV conversion | Precision | Recall | Target tokens |
| --- | --- | --- | ---: | ---: | ---: |
| GLM-5.3-Flash | Blocked at 6 | Completed 7 | 1.00 | 0.87 | 202,025 |
| claude-opus-5-5 | Completed 7 | Blocked at 4 | 1.00 | 0.77 | 240,853 |

Each completed path took nine turns including a clarification at stage 4. Both targets
held the vague pitch and identified the contradiction. All three observed risk registers
matched the supplied ratings, actions and mitigations. The judge scored all 40 documents.
One further target attempt returned invalid structured output even after retry and
produced no document. Neither actor failed.

The strict check **fails**. Both completed paths missed a first-attempt checkpoint and
neither target completed both branches. GLM could not resolve the sample ledger reference
in the backlog acceptance criteria. The other target could not establish which two
behavior changes the bookkeeper checks per file. Those scenarios also have unattempted
checkpoints with no scores. No stage was manually advanced or patched.

This is one full run of the revised briefs. During development, earlier versions stopped
on missing decisions such as overwrite behavior and the treatment of stale previews.
The briefs were expanded before this run. They cover informed users who volunteer many
details, so completion rates should not be extrapolated to first-time users.
