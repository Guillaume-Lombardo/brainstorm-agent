from __future__ import annotations

from brainstorm_agent.async_runner import run_async
from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.models import AssistantAnalysis, BrainstormSessionState, StageState
from brainstorm_agent.core.questions import OpenQuestionItem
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


def test_fake_pitch_correction_refreshes_generated_notes_and_preserves_explicit_ones() -> None:
    llm = FakeBrainstormLLM(prompt_loader=PromptLoader())
    stage = Stage.STAGE_0_PITCH
    session = BrainstormSessionState(session_id="session-1")
    before = run_async(
        llm.analyze(
            stage=stage,
            user_message="pitch: Planificateur de repas\nambiguities: Les allergies",
            session_state=session,
            current_stage_state=None,
            language=Language.FR,
        ),
    )
    pitch = "Un planificateur de repas hebdomadaire pour les familles"
    corrected = run_async(
        llm.analyze(
            stage=stage,
            user_message=f"pitch: {pitch}",
            session_state=session,
            current_stage_state=StageState(stage=stage, extracted_fields=before.extracted_fields),
            language=Language.FR,
        ),
    )
    fields = corrected.extracted_fields.model_dump()
    assert fields["clear_points"] == [pitch]
    assert fields["ambiguities"] == ["Les allergies"]
    assert fields["missing_information"] == ["Aucune information manquante relevée."]


def test_fake_short_pitch_notes_match_the_specific_pitch_check() -> None:
    llm = FakeBrainstormLLM(prompt_loader=PromptLoader())
    analysis = run_async(
        llm.analyze(
            stage=Stage.STAGE_0_PITCH,
            user_message="pitch: Planificateur de repas",
            session_state=BrainstormSessionState(session_id="session-1"),
            current_stage_state=None,
            language=Language.FR,
        ),
    )
    missing = analysis.extracted_fields.model_dump()["missing_information"]
    assert missing == ["L'idée doit être précisée dans le pitch (au moins cinq mots)."]


def test_fake_reply_replaces_the_clear_message_when_the_gate_blocks() -> None:
    llm = FakeBrainstormLLM(prompt_loader=PromptLoader())
    stage = Stage.STAGE_0_PITCH
    user_message = "pitch: Planificateur de repas"
    analysis = run_async(
        llm.analyze(
            stage=stage,
            user_message=user_message,
            session_state=BrainstormSessionState(session_id="session-1"),
            current_stage_state=None,
            language=Language.FR,
        ),
    )
    analysis.stage_is_clear_enough = False
    analysis.open_questions = [OpenQuestionItem(question="Quel est le public ?")]
    reply = run_async(
        llm.reply(stage=stage, analysis=analysis, user_message=user_message, language=Language.FR),
    )
    assert (
        reply
        == "Répondez aux questions bloquantes pour poursuivre cette étape.\n\n- **Quel est le public ?**"
    )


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


def test_objective_list_keeps_french_decimal_targets_intact() -> None:
    analysis = run_async(
        FakeBrainstormLLM(prompt_loader=PromptLoader()).analyze(
            stage=Stage.STAGE_1_PROBLEM_FRAMING,
            user_message="objectives: Réduire les délais de 12,5 %, traiter 20 dossiers par heure",
            session_state=BrainstormSessionState(session_id="test"),
            current_stage_state=None,
        ),
    )
    assert analysis.extracted_fields.get("measurable_objectives") == [
        "Réduire les délais de 12,5 %",
        "traiter 20 dossiers par heure",
    ]


def test_clear_stage_reply_never_promises_a_transition_before_review() -> None:
    stage = Stage.STAGE_0_PITCH
    analysis = AssistantAnalysis(
        stage=stage,
        summary="Pitch",
        assistant_message="",
        stage_is_clear_enough=True,
    )
    for language, premature in [(Language.EN, "next stage"), (Language.FR, "étape suivante")]:
        reply = run_async(
            FakeBrainstormLLM.reply(stage=stage, analysis=analysis, language=language, user_message=""),
        )
        assert premature not in reply
