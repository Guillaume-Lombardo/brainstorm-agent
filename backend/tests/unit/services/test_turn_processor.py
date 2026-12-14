from brainstorm_agent.core.enums import Stage
from brainstorm_agent.core.models import BrainstormSessionState, SectionComment, StageState
from brainstorm_agent.services import turn_processor


def test_turn_reads_only_pending_comments_on_current_and_valid_earlier_stages() -> None:
    pitch, framing, mapping, events = Stage.ordered()[:4]
    state = BrainstormSessionState(
        session_id="session",
        current_stage=mapping,
        stage_states={
            pitch.value: StageState(stage=pitch),
            framing.value: StageState(stage=framing, stale=True),
        },
        comments=[
            SectionComment(stage=pitch, section="facts", body="Keep the export goal."),
            SectionComment(stage=framing, section="facts", body="Old scope."),
            SectionComment(stage=mapping, section="facts", body="Already applied.", consumed=True),
            SectionComment(stage=mapping, section="facts", body="Include the reviewer."),
            SectionComment(stage=events, section="facts", body="For later."),
        ],
    )

    assert [comment.body for comment in turn_processor._held_comments(state)] == [
        "Keep the export goal.",
        "Include the reviewer.",
    ]
