from brainstorm_agent.core.enums import Stage
from brainstorm_agent.core.models import AssistantAnalysis, AssistantTurnOutput, StageState
from brainstorm_agent.core.questions import QuestionHelp
from brainstorm_agent.services.turn_state import stage_after_turn


def test_quiet_turn_keeps_the_document_and_updates_help_and_deferred_conflicts() -> None:
    stage = Stage.STAGE_0_PITCH
    previous = StageState(stage=stage, latest_markdown="# Original pitch", stale=True)
    help_item = QuestionHelp(asked="Who?", question="Who reads reports?", options=["Auditors"])
    analysis = AssistantAnalysis(
        summary="Report access",
        assistant_message="Who reads reports?",
        contradictions=["Reports are public.", "Only managers can read reports."],
    )
    graph_output = {
        "analysis": analysis.model_dump(mode="json"),
        "question_help": [help_item.model_dump(mode="json")],
        "deferred_contradictions": ["reports  are PUBLIC", "Reports are encrypted."],
        "summary": "Unrelated graph summary",
        "user_pitch": "A tool that exports monthly client reports",
    }
    output = AssistantTurnOutput(
        session_id="session",
        processed_stage=stage,
        current_stage=stage,
        stage_clear_enough=False,
        assistant_message=analysis.assistant_message,
        summary=analysis.summary,
        step_markdown="# Draft",
        transition_decision_reason="Conflicting access requirements.",
    )

    stored = stage_after_turn(graph_output, output, previous, quiet=True)

    assert stored.latest_markdown == previous.latest_markdown
    assert stored.stale
    assert stored.summary == output.summary
    assert stored.question_help == [help_item]
    assert stored.deferred_contradictions == ["Reports are public."]
    assert stored.user_pitch == graph_output["user_pitch"]
