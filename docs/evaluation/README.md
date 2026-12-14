# Live evaluation baseline

`report.md` and `report.json` hold the maintained live baseline for the four packaged
scenarios. It was run on 14 December 2026 against the backend at main `595cfcd` with the
live follow-ups of this branch. Both LiteLLM aliases were targets: `GLM-5.3-Flash` and
`claude-opus-5-5`. `claude-opus-5-5` also played the simulator and the judge. The run used
three follow-ups per blocked stage.

```bash
LLM_MODE=openai LLM_OUTPUT_MODE=json_object OPENAI_TIMEOUT_SECONDS=300 \
REDIS_LOCK_TIMEOUT_SECONDS=1800 uv run brainstorm-agent eval \
  --model GLM-5.3-Flash --model claude-opus-5-5 --judge-model claude-opus-5-5 \
  --max-follow-ups 3 --output ../docs/evaluation
```

## What it shows

| Metric | Before (main `24e6d38`) | Now |
|---|---|---|
| Transition precision | not measurable (no advance) | 1.0 for both models |
| Transition recall | 0 for both models | 0.33 for both models |
| Furthest stage reached | stage 0 | stage 1 (complete workflow) |
| Target schema failures | 0 | 0 |

- No model advanced a stage that the oracle expected to stay open. Both models held the vague
  pitch. `claude-opus-5-5` also held the contradictory confidentiality requirement and
  reported it. `GLM-5.3-Flash` held the stage but did not report the contradiction.
- The complete workflow now passes stage 0 with both models. It then stays in stage 1 after
  three follow-ups, because the simulated user answers "I don't know" to questions its hidden
  facts do not cover (clients per close, correction counting). The gate is right to wait.
- The event-storming scenario stays in stage 0 with both models after three follow-ups. The
  models keep asking about columns, delimiter and the bad-row rule before they accept the pitch.
- Judge scores for the documents that were produced sit between 2 and 4. The recurring
  deduction concerns risks: models re-rate probabilities and swap the user's mitigations for
  their own.
- Some judge calls failed schema validation (`actor_errors`). The gate outcome of those turns
  is still measured.

## Next steps

- Let the stage 0 prompt accept a pitch with a stated audience, problem and outcome and keep
  the format details for later stages.
- Give the simulated users of the two complete scenarios answers to the questions models ask
  most often, so the run measures stages after 1.
- Make the judge's output schema more tolerant, or retry once, so every document gets a score.
