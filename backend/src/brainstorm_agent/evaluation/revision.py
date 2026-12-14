"""Capture typed extractions for a synthetic correction without using production data."""

import asyncio
import json

from brainstorm_agent.core.enums import LLMMode, Stage
from brainstorm_agent.core.models import BrainstormSessionState, RiskItem, StageState
from brainstorm_agent.core.stage_contracts import RiskField, RiskFields
from brainstorm_agent.services.llm_client import build_llm
from brainstorm_agent.services.prompt_loader import PromptLoader
from brainstorm_agent.settings import Settings


async def capture() -> None:
    """Write the inputs and validated provider outputs as a replayable JSON fixture.

    Raises:
        SystemExit: Live mode is disabled.
    """
    settings = Settings()
    if settings.llm_mode != LLMMode.OPENAI:
        message = "Set LLM_MODE=openai to run this live check."
        raise SystemExit(message)
    stage = Stage.STAGE_5_RISK_STORMING
    risks = [
        RiskItem(
            id=key,
            category="technical",
            description=description,
            impact="low",
            probability="low",
            action="Audit",
            mitigation="Encrypt",
        )
        for key, description in [("R1", "PDF disclosure"), ("R2", "CSV disclosure")]
    ]
    current = StageState(
        stage=stage,
        risks=risks,
        extracted_fields=RiskFields(
            risks_by_category=[RiskField.model_validate(item.model_dump()) for item in risks],
        ),
    )
    state = BrainstormSessionState(session_id="test", current_stage=stage, stage_states={stage: current})
    text = (
        "Raise R1 impact to high. Do not change R2 probability to high. "
        "R1 action: Verify the checks. Do not retain client data."
    )
    results = {}
    for model in ("GLM-5.3-Flash", "claude-opus-5-5"):
        llm = build_llm(
            settings=settings.model_copy(update={"model_name": model}),
            prompt_loader=PromptLoader(),
        )
        patch = await llm.analyze(
            stage=stage,
            user_message=text,
            session_state=state,
            current_stage_state=current,
        )
        results[model] = patch.model_dump(mode="json")
    print(
        json.dumps(
            {"input": text, "previous": current.model_dump(mode="json"), "outputs": results},
            indent=2,
            sort_keys=True,
        ),
    )


if __name__ == "__main__":
    asyncio.run(capture())
