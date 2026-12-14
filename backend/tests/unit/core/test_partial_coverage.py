"""Compatibility of persisted partial coverage."""

from brainstorm_agent.core.models import BrainstormSessionState


def test_a_legacy_session_decodes_proposals_and_gaps():
    session = BrainstormSessionState.model_validate({
        "session_id": "older-session",
        "stage_states": {
            "stage_0_pitch": {
                "stage": "stage_0_pitch",
                "partial_fields": {
                    "pitch_summary": "proposé à partir des étapes précédentes, à confirmer: Quelle cible ?",
                    "clear_points": "Who approves?",
                    "context": "proposed from the earlier stages, to confirm",
                },
            },
        },
    })
    coverage = session.stage_states["stage_0_pitch"].partial_fields
    assert (coverage["pitch_summary"].status, coverage["pitch_summary"].detail) == (
        "proposed",
        "Quelle cible ?",
    )
    assert (coverage["clear_points"].status, coverage["clear_points"].detail) == (
        "partial",
        "Who approves?",
    )
    assert (coverage["context"].status, coverage["context"].detail) == ("proposed", None)
    assert BrainstormSessionState.model_validate_json(session.model_dump_json()) == session
