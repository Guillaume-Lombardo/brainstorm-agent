from __future__ import annotations

from brainstorm_agent.async_runner import run_async
from brainstorm_agent.core.enums import Stage
from brainstorm_agent.core.models import AssistantAnalysis, BrainstormSessionState, OpenQuestionItem
from brainstorm_agent.services.fake_llm import FakeBrainstormLLM
from brainstorm_agent.services.prompt_loader import PromptLoader


def test_fake_llm_asks_for_missing_required_fields() -> None:
    llm = FakeBrainstormLLM(
        prompt_loader=PromptLoader(),
    )

    analysis = run_async(
        llm.analyze(
            stage=Stage.STAGE_1_PROBLEM_FRAMING,
            user_message="problem: Lead qualification is too slow.",
            session_state=BrainstormSessionState(session_id="session-1"),
            current_stage_state=None,
        ),
    )

    assert analysis.stage_is_clear_enough is False
    fields = {item.field for item in analysis.open_questions}
    assert {"users_actors", "constraints"} <= fields
    assert not any("Please clarify" in item.question for item in analysis.open_questions)
    # Questions with nothing to pick offer help, which is never recommended.
    assert all(item.help_options and item.recommended_option is None for item in analysis.open_questions)


def test_fake_llm_prepares_pitch_analysis_from_the_pitch_alone() -> None:
    llm = FakeBrainstormLLM(prompt_loader=PromptLoader())
    pitch = "A weekly meal planner for families."
    analysis = run_async(
        llm.analyze(
            stage=Stage.STAGE_0_PITCH,
            user_message=f"pitch: {pitch}",
            session_state=BrainstormSessionState(session_id="session-1"),
            current_stage_state=None,
        ),
    )
    fields = analysis.extracted_fields.model_dump()
    assert fields["clear_points"] == [pitch]
    assert fields["ambiguities"] == ["No ambiguity identified."]
    assert fields["missing_information"] == ["No missing information identified."]
    assert analysis.open_questions == []


def test_fake_llm_asks_missing_fields_in_the_user_language() -> None:
    llm = FakeBrainstormLLM(prompt_loader=PromptLoader())
    analysis = run_async(
        llm.analyze(
            stage=Stage.STAGE_1_PROBLEM_FRAMING,
            user_message="problem: La qualification des prospects est trop lente pour nos équipes.",
            session_state=BrainstormSessionState(session_id="session-1"),
            current_stage_state=None,
        ),
    )
    users = next(item for item in analysis.open_questions if item.field == "users_actors")
    assert users.question.startswith("Qui ")


def test_fake_reply_lists_selected_questions_without_their_options() -> None:
    analysis = AssistantAnalysis(
        stage=Stage.STAGE_0_PITCH,
        summary="",
        assistant_message="Encore quelques points.",
        open_questions=[
            OpenQuestionItem(
                question="Pour qui ?",
                options=["Familles", "Écoles"],
                recommended_option="Familles",
            ),
        ],
    )
    reply = run_async(
        FakeBrainstormLLM.reply(
            stage=Stage.STAGE_0_PITCH,
            analysis=analysis,
            user_message="Je veux un outil.",
        ),
    )
    assert reply == "Encore quelques points.\n\n- **Pour qui ?**"
