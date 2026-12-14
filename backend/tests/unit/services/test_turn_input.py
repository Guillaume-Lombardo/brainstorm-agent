from brainstorm_agent.core.answers import chosen_answer
from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.gate_wording import PROPOSAL_QUESTION
from brainstorm_agent.core.models import StageState
from brainstorm_agent.core.partial_coverage import PartialCoverage, PartialStatus
from brainstorm_agent.core.questions import SIMPLER_OPTION, OpenQuestionItem, QuestionHelp
from brainstorm_agent.services.turn_input import proposal_turn_input


def test_help_on_a_reworded_legacy_proposal_wins_over_typed_confirmation():
    original = PROPOSAL_QUESTION.question[Language.FR]
    question = OpenQuestionItem(id="gate:1", question="On valide les propositions ?")
    previous = StageState(
        stage=Stage.STAGE_1_PROBLEM_FRAMING,
        open_questions=[question],
        question_help=[
            QuestionHelp(asked=original, question=question.question, options=[], question_id=question.id),
        ],
        partial_fields={"users_actors": PartialCoverage(status=PartialStatus.PROPOSED)},
    )
    help_choice = chosen_answer(question, SIMPLER_OPTION[Language.FR], asked=original)

    turn = proposal_turn_input(PROPOSAL_QUESTION.options[Language.FR][0], previous, [help_choice])

    assert turn["answers"] == [help_choice.model_dump(mode="json")]
    assert turn["typed_confirmation"] is None
