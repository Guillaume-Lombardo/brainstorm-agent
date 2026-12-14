from __future__ import annotations

import json
from pathlib import Path

import pytest

from brainstorm_agent.core.delivery import DeliveryContract, DeliverySlice, IntegrationScenario
from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.models import (
    AssistantAnalysis,
    AssumptionItem,
    Clarification,
    CoverageStatus,
    FactItem,
    OpenQuestionItem,
    ReadinessItem,
    StageValidationResult,
)
from brainstorm_agent.core.stage_contracts import (
    BacklogFields,
    BacklogItem,
    DeliveryFields,
    PitchFields,
    ProblemFields,
    StageFields,
)
from brainstorm_agent.services.document_language import check_text, localize_document, stage_heading
from brainstorm_agent.services.markdown import MarkdownRenderer
from brainstorm_agent.services.prompt_loader import PromptLoader

# The interface tests read the same examples: both sides write a document the same way.
LOCALIZED = json.loads((Path(__file__).parents[2] / "fixtures" / "localized_documents.json").read_text())[
    "cases"
]


def _document() -> str:
    """Render a pitch document with every part the renderer writes words in.

    Returns:
        str: Stored stage document.
    """
    return MarkdownRenderer(PromptLoader()).render(
        stage=Stage.STAGE_0_PITCH,
        analysis=AssistantAnalysis(
            stage=Stage.STAGE_0_PITCH,
            summary="Un outil de devis.",
            assistant_message="",
            extracted_fields=PitchFields(pitch_summary="Un outil de devis", clear_points=["Ventes"]),
            facts=[FactItem(statement="clear_points: Ventes", field="clear_points")],
            assumptions=[AssumptionItem(statement="Les ventes signent", to_confirm=True)],
            uncertainties=["Required field `ambiguities` is still missing."],
            open_questions=[
                OpenQuestionItem(
                    question="Qui signe les devis ?",
                    blocking=True,
                    why_it_matters="Il valide.",
                    options=["Ventes", "Finance"],
                ),
            ],
            clarifications=[Clarification(question_id="q", question="Pour qui ?", answer="Les PME")],
        ),
        validation=StageValidationResult(
            stage=Stage.STAGE_0_PITCH,
            stage_is_clear_enough=False,
            transition_decision_reason=(
                "Required field ambiguities: missing; Unresolved contradictions: A vs B; C vs D"
            ),
            readiness=[
                ReadinessItem(
                    id="field:ambiguities",
                    passed=False,
                    message="Required field ambiguities: missing",
                ),
                ReadinessItem(
                    id="blocking_questions",
                    passed=False,
                    message="Blocking questions remain open.",
                ),
            ],
            coverage={"pitch_summary": CoverageStatus.CLEAR},
        ),
    )


def test_a_french_export_reads_in_french_with_labels_for_people() -> None:
    localized = localize_document(_document(), Language.FR)
    for line in [
        "# Synthèse",
        "## Étape 0 - Pitch",
        "## Questions ouvertes et incertitudes",
        "- Encore manquant\u00a0: Ambiguïtés",
        "* Qui signe les devis ? (bloquante)\u00a0: Il valide. | Options\u00a0: Ventes; Finance",
        "# Livrable de l'étape",
        "- Points clairs\u00a0: Ventes",
        "- Les ventes signent (à confirmer)",
        "### Champs",
        "- Résumé du pitch\u00a0: Un outil de devis",
        "- 0/2 contrôles validés",
        "- [ ] Ambiguïtés (manquant)",
        "- [ ] Des questions bloquantes restent ouvertes.",
        "### Précisions",
        "- Q\u00a0: Pour qui ? / R\u00a0: Les PME",
        "- Étape assez claire\u00a0: non",
        "- Raison\u00a0: Ambiguïtés (manquant); Contradictions non résolues\u00a0: A vs B; C vs D",
    ]:
        assert line in localized.splitlines(), line
    # The checks name each required field once: no coverage list repeats them below.
    assert "- Résumé du pitch (clair)" not in localized.splitlines()
    # No contract name is left for the reader; what the user said stays as it was.
    assert "pitch_summary" not in localized
    assert "Un outil de devis." in localized


def test_an_english_export_keeps_its_words_and_names_fields_by_their_labels() -> None:
    localized = localize_document(_document(), Language.EN)
    lines = localized.splitlines()
    assert "# Structured Summary" in lines
    assert "- Pitch summary: Un outil de devis" in lines
    assert "- Still missing: Ambiguities" in lines
    assert "- 0/2 checks passed" in lines
    assert "- [ ] Ambiguities (missing)" in lines
    assert "* Qui signe les devis ? (blocking): Il valide. | Options: Ventes; Finance" in lines
    assert "pitch_summary" not in localized


def test_a_fenced_block_and_a_fact_opening_with_any_word_stay_as_written() -> None:
    markdown = "### Facts\n\n- Note: keep it\n\n```\n# Facts\n- pitch_summary: raw\n```\n"
    localized = localize_document(markdown, Language.FR)
    assert localized == "### Faits\n\n- Note: keep it\n\n```\n# Facts\n- pitch_summary: raw\n```\n"


def test_code_quoted_in_a_question_stays_as_written() -> None:
    markdown = (
        "## Open Questions and Uncertainties\n\n"
        "* Which format? (blocking): It reads `source | Options: raw`. | Options: CSV; JSON\n"
    )
    localized = localize_document(markdown, Language.FR)
    assert (
        "* Which format? (bloquante)\u00a0: It reads `source | Options: raw`. | Options\u00a0: CSV; JSON"
        in localized
    )


def test_code_quoted_after_an_escaped_backtick_or_in_a_reason_stays_as_written() -> None:
    markdown = (
        "## Open Questions and Uncertainties\n\n"
        "* Which format?: A \\` sign, then `source | Options: raw`. | Options: CSV\n\n"
        "## Transition Decision\n\n- Reason: Check `a; b: c` first.\n"
    )
    localized = localize_document(markdown, Language.FR)
    assert "then `source | Options: raw`. | Options\u00a0: CSV" in localized
    assert "`a; b: c`" in localized


def test_yes_no_fields_and_an_older_passed_conflict_check_read_in_french() -> None:
    markdown = (
        "### Stage Fields\n\n- event_storming_relevant: no\n- pitch_summary: yes\n\n"
        "### Readiness\n\n- [x] contradictions: Unresolved contradictions:\n"
    )
    localized = localize_document(markdown, Language.FR)
    assert "\u00a0: non" in localized
    # A text field saying "yes" keeps what was said.
    assert "Résumé du pitch\u00a0: yes" in localized
    # An older document wrote the passed check with its failure label: it says what holds.
    assert "- [x] Aucune contradiction non résolue." in localized
    assert "Unresolved" not in localized


def test_code_after_two_backslashes_over_two_lines_and_private_characters_stay_as_written() -> None:
    markdown = (
        "## Open Questions and Uncertainties\n\n"
        "* Which format?: A \\\\`source | Options: raw` sign \ue001. | Options: CSV\n"
        "- It reads `a |\nOptions: b` today\n"
    )
    localized = localize_document(markdown, Language.FR)
    assert "\\\\`source | Options: raw` sign \ue001. | Options\u00a0: CSV" in localized
    assert "`a |\nOptions: b`" in localized


def test_stage_headings_and_checks_follow_the_session_language() -> None:
    assert stage_heading(Stage.STAGE_7_DELIVERY_SLICING, Language.FR) == "Étape 7 - Découpage en lots"
    assert check_text("Required field users_actors: partial (Who signs?)", Language.EN) == (
        "Users and stakeholders (partial) (Who signs?)"
    )
    assert check_text("Something the rules do not word", Language.FR) == "Something the rules do not word"


def test_code_running_onto_a_pipe_line_of_a_risk_stays_as_written() -> None:
    markdown = "### Risks\n\n- Data loss `sample\n  | sample | impact: kept` | impact: high\n"
    localized = localize_document(markdown, Language.FR)
    assert "  | sample | impact: kept` | impact\u00a0: high" in localized


def test_the_benchmark_labels_and_recommendations_read_in_french_and_sourced_text_stays() -> None:
    markdown = (
        "## Benchmark\n\nVersion: 2\n\n### Facts (sourced snippets)\n"
        "- [Quotr](<https://quotr.example>): Quotes: fast\n"
        "  - Evidence: https://quotr.example/a\n"
        "  - Pricing (as reported): 10 USD\n\n"
        "### Assumptions (to confirm)\n- Templates: adopt — Existing guidance: adapt — widely used\n"
    )
    localized = localize_document(markdown, Language.FR)
    assert "Version\u00a0: 2" in localized
    assert "  - Source\u00a0: https://quotr.example/a" in localized
    assert "  - Prix (annoncé)\u00a0: 10 USD" in localized
    assert "- Templates\u00a0: à reprendre — Existing guidance: adapt — widely used" in localized
    assert "Quotes: fast" in localized


def test_template_words_inside_code_over_two_lines_stay_as_written() -> None:
    markdown = (
        "### Assumptions\n\n- Logs `message (to confirm)\n  more` (to confirm)\n\n"
        "### Risks\n\n- Data loss `sample\n| a | b | impact: kept\n| --- |\nend` | impact: high\n"
    )
    localized = localize_document(markdown, Language.FR)
    assert "`message (to confirm)\n  more` (à confirmer)" in localized
    assert "| a | b | impact: kept\n| --- |\nend` | impact\u00a0: high" in localized


def test_a_numbered_line_inside_code_continues_its_paragraph() -> None:
    markdown = "### Assumptions\n\n- Steps `1. Start\n2. Wait (to confirm)\nend` (to confirm)\n"
    localized = localize_document(markdown, Language.FR)
    assert "2. Wait (to confirm)\nend` (à confirmer)" in localized


def test_the_lines_of_a_value_keep_what_looks_like_a_field_name() -> None:
    markdown = "### Stage Fields\n\n- constraints: Keep this config:\nusers_actors: support\n"
    localized = localize_document(markdown, Language.FR)
    assert "- Contraintes\u00a0: Keep this config:\nusers_actors: support" in localized


def test_a_bullet_on_the_next_line_of_a_rendered_value_stays_inside_it() -> None:
    example = "Accept this YAML:\n- clear_points: support"
    markdown = MarkdownRenderer(PromptLoader()).render(
        stage=Stage.STAGE_0_PITCH,
        analysis=AssistantAnalysis(
            stage=Stage.STAGE_0_PITCH,
            summary="",
            assistant_message="",
            extracted_fields=PitchFields(pitch_summary=example),
            facts=[FactItem(statement=f"Stated: {example}")],
            assumptions=[AssumptionItem(statement=example, to_confirm=True)],
        ),
        validation=StageValidationResult(
            stage=Stage.STAGE_0_PITCH,
            stage_is_clear_enough=False,
            transition_decision_reason="",
        ),
    )
    assert "\n- clear_points: support" not in markdown
    localized = localize_document(markdown, Language.FR)
    assert "\n  - clear_points: support" in localized
    assert "Points clairs" not in localized


def test_a_line_of_inline_code_between_three_backticks_opens_no_block() -> None:
    markdown = "### Assumptions\n\n```deploy --dry-run```\n\n- Sales sign (to confirm)\n"
    localized = localize_document(markdown, Language.FR)
    assert "```deploy --dry-run```" in localized
    assert "- Sales sign (à confirmer)" in localized


def test_a_code_block_opening_a_bullet_ends_where_it_closes() -> None:
    markdown = MarkdownRenderer(PromptLoader()).render(
        stage=Stage.STAGE_0_PITCH,
        analysis=AssistantAnalysis(
            stage=Stage.STAGE_0_PITCH,
            summary="",
            assistant_message="",
            extracted_fields=PitchFields(pitch_summary="A quote tool"),
            facts=[FactItem(statement="```yaml\nusers_actors: support\n```")],
        ),
        validation=StageValidationResult(
            stage=Stage.STAGE_0_PITCH,
            stage_is_clear_enough=False,
            transition_decision_reason="",
        ),
    )
    localized = localize_document(markdown, Language.FR)
    assert "- ```yaml\n  users_actors: support\n  ```" in localized
    assert "### Champs" in localized
    assert "- Résumé du pitch\u00a0: A quote tool" in localized
    assert "### Contrôles" in localized


def test_a_code_block_left_open_in_a_bullet_ends_with_the_bullet() -> None:
    markdown = MarkdownRenderer(PromptLoader()).render(
        stage=Stage.STAGE_0_PITCH,
        analysis=AssistantAnalysis(
            stage=Stage.STAGE_0_PITCH,
            summary="",
            assistant_message="",
            extracted_fields=PitchFields(pitch_summary="A quote tool"),
            facts=[FactItem(statement="```yaml\nusers_actors: support"), FactItem(statement="Sales sign")],
        ),
        validation=StageValidationResult(
            stage=Stage.STAGE_0_PITCH,
            stage_is_clear_enough=False,
            transition_decision_reason="",
        ),
    )
    localized = localize_document(markdown, Language.FR)
    assert "- ```yaml\n  users_actors: support\n- Sales sign" in localized
    assert "### Champs" in localized
    assert "### Contrôles" in localized


def test_the_parts_of_a_structured_item_read_by_their_labels_and_keep_its_id() -> None:
    markdown = MarkdownRenderer(PromptLoader()).render(
        stage=Stage.STAGE_6_BACKLOG_SYNTHESIS,
        analysis=AssistantAnalysis(
            stage=Stage.STAGE_6_BACKLOG_SYNTHESIS,
            summary="",
            assistant_message="",
            extracted_fields=BacklogFields(
                mvp_user_stories=[
                    BacklogItem(
                        id="3f2b8c1e-0d4a-4b6e-9a7c-5e1f2d3c4b5a",
                        statement="As a seller, I send a quote",
                        definition_of_done="Sent",
                        ears_criteria=["WHEN a quote is sent THE SYSTEM SHALL log it"],
                    ),
                ],
            ),
        ),
        validation=StageValidationResult(
            stage=Stage.STAGE_6_BACKLOG_SYNTHESIS,
            stage_is_clear_enough=False,
            transition_decision_reason="",
        ),
    )
    # A slice refers to a story by its id.
    assert "id: 3f2b8c1e-0d4a-4b6e-9a7c-5e1f2d3c4b5a" in markdown
    assert "objective" not in markdown
    english = localize_document(markdown, Language.EN)
    assert (
        "Statement: As a seller, I send a quote, Definition of done: Sent, "
        "EARS criteria: WHEN a quote is sent THE SYSTEM SHALL log it"
    ) in english
    french = localize_document(markdown, Language.FR)
    assert "Énoncé\u00a0: As a seller, I send a quote, Définition de terminé\u00a0: Sent" in french
    assert "definition_of_done" not in french


def test_an_indented_code_block_in_the_summary_stays_code_to_its_closing_fence() -> None:
    markdown = MarkdownRenderer(PromptLoader()).render(
        stage=Stage.STAGE_0_PITCH,
        analysis=AssistantAnalysis(
            stage=Stage.STAGE_0_PITCH,
            summary="See:\n  ```markdown\n### Readiness\n  ```",
            assistant_message="",
            extracted_fields=PitchFields(pitch_summary="A quote tool"),
        ),
        validation=StageValidationResult(
            stage=Stage.STAGE_0_PITCH,
            stage_is_clear_enough=False,
            transition_decision_reason="",
        ),
    )
    localized = localize_document(markdown, Language.FR)
    assert "  ```markdown\n### Readiness\n  ```" in localized
    assert "### Champs" in localized
    assert "### Contrôles" in localized


def _fields_document(stage: Stage, fields: StageFields) -> str:
    """Render a stage document holding only its fields.

    Args:
        stage (Stage): Stage of the document.
        fields (StageFields): Its fields.

    Returns:
        str: Stored stage document.
    """
    return MarkdownRenderer(PromptLoader()).render(
        stage=stage,
        analysis=AssistantAnalysis(stage=stage, summary="", assistant_message="", extracted_fields=fields),
        validation=StageValidationResult(
            stage=stage,
            stage_is_clear_enough=False,
            transition_decision_reason="",
        ),
    )


def test_the_parts_of_items_nested_in_a_slice_read_by_their_labels() -> None:
    markdown = _fields_document(
        Stage.STAGE_7_DELIVERY_SLICING,
        DeliveryFields(
            slices=[
                DeliverySlice(
                    id="slice-0",
                    goal="Walk",
                    provided_contracts=[DeliveryContract(id="quote-api", specification="POST /quotes")],
                    integration_scenarios=[IntegrationScenario(given="a quote", when="sent", then="logged")],
                ),
            ],
        ),
    )
    english = localize_document(markdown, Language.EN)
    assert "ID: slice-0, Goal: Walk" in english
    assert "Provided contracts: ID: quote-api, Specification: POST /quotes" in english
    assert "Integration scenarios: Given: a quote, When: sent, Then: logged" in english
    french = localize_document(markdown, Language.FR)
    assert "Spécification\u00a0: POST /quotes" in french
    assert "Étant donné\u00a0: a quote, Quand\u00a0: sent, Alors\u00a0: logged" in french


def test_the_parts_of_an_item_on_the_next_line_of_its_text_read_by_their_labels() -> None:
    markdown = _fields_document(
        Stage.STAGE_6_BACKLOG_SYNTHESIS,
        BacklogFields(
            mvp_user_stories=[
                BacklogItem(
                    statement="As a seller,\nI send a quote",
                    objective="Win",
                    definition_of_done="Sent",
                ),
            ],
        ),
    )
    french = localize_document(markdown, Language.FR)
    assert "\n  I send a quote, Objectif\u00a0: Win, Définition de terminé\u00a0: Sent" in french
    assert "definition_of_done" not in localize_document(markdown, Language.EN)


def test_a_part_name_the_user_wrote_in_an_item_stays_as_written() -> None:
    markdown = _fields_document(
        Stage.STAGE_6_BACKLOG_SYNTHESIS,
        BacklogFields(
            mvp_user_stories=[
                BacklogItem(
                    statement="Assign the quote, objective: is the literal CSV header,\nobjective: on its own line",
                    objective="Win",
                ),
            ],
        ),
    )
    # The renderer escapes the colon: Markdown shows `objective: ` and no localizer takes it for a label.
    assert "objective\\: is the literal CSV header" in markdown
    french = localize_document(markdown, Language.FR)
    assert "Assign the quote, objective\\: is the literal CSV header," in french
    assert "\n  objective\\: on its own line, Objectif\u00a0: Win" in french


def test_only_the_part_names_of_the_field_rendered_are_escaped() -> None:
    markdown = _fields_document(
        Stage.STAGE_6_BACKLOG_SYNTHESIS,
        BacklogFields(
            mvp_user_stories=[BacklogItem(statement="Plan it, goal: win more", objective="Win")],
        ),
    )
    # `goal` names a part of a slice, not of a story: no localizer reads it as a label here.
    assert "Plan it, goal: win more, objective: Win" in markdown
    assert "Plan it, goal: win more, Objectif\u00a0: Win" in localize_document(markdown, Language.FR)


def test_a_part_name_in_the_prose_around_a_code_block_stays_as_written_and_code_gets_no_backslash() -> None:
    markdown = _fields_document(
        Stage.STAGE_6_BACKLOG_SYNTHESIS,
        BacklogFields(
            mvp_user_stories=[
                BacklogItem(
                    statement="Import it:\n\n    objective: indented code\n\n  objective: indented prose",
                    objective="Win",
                ),
                BacklogItem(statement="```yaml\nobjective: fenced\n```\nobjective: after the block"),
            ],
        ),
    )
    french = localize_document(markdown, Language.FR)
    # Code is shown as written: no backslash, no label.
    assert "\n      objective: indented code\n" in french
    assert "\n  objective: fenced\n" in french
    # Prose indented under the item, or after its code block closes, is the user's text too.
    assert "\n    objective\\: indented prose, Objectif\u00a0: Win" in french
    assert "\n  objective\\: after the block" in french


def test_inline_code_after_spaces_and_windows_line_endings_are_read_as_the_document_holds_them() -> None:
    markdown = _fields_document(
        Stage.STAGE_6_BACKLOG_SYNTHESIS,
        BacklogFields(
            mvp_user_stories=[
                BacklogItem(statement="    `CSV, objective: raw`", objective="Win"),
                BacklogItem(statement="Import\r\nobjective:\r\nthe header"),
            ],
        ),
    )
    # After its label the text is inline: the backticks quote code, which stays as written.
    assert "`CSV, objective: raw`" in markdown
    french = localize_document(markdown, Language.FR)
    assert "`CSV, objective: raw`, Objectif\u00a0: Win" in french
    assert "\r" not in markdown
    assert "\n  objective\\:\n" in french


def test_a_code_block_indented_with_tabs_is_code_in_the_document() -> None:
    markdown = _fields_document(
        Stage.STAGE_6_BACKLOG_SYNTHESIS,
        BacklogFields(
            mvp_user_stories=[BacklogItem(statement="Import:\n\n\t\tCSV, objective: raw", objective="Win")],
        ),
    )
    # A tab moves to the next multiple of four columns: two tabs indent a code block under the item.
    assert "\tCSV, objective: raw" in markdown
    assert "\tCSV, objective: raw" in localize_document(markdown, Language.FR)


@pytest.mark.parametrize(
    ("statement", "code"),
    [
        (
            "Import:\n> ~~~yaml\n> CSV, objective: raw\n> ~~~\nThen, objective: x",
            "\n  > CSV, objective: raw\n",
        ),
        # A quote opening a list item (`- > ~~~yaml`) holds the block as well.
        (
            "Import:\n- > ~~~yaml\n  > CSV, objective: raw\n  > ~~~\nThen, objective: x",
            "\n    > CSV, objective: raw\n",
        ),
        # A nested quote marker may be indented up to three spaces.
        (
            "Import:\n>   > ~~~yaml\n>   > CSV, objective: raw\n>   > ~~~\nThen, objective: x",
            "\n  >   > CSV, objective: raw\n",
        ),
        # A tab after a quote marker moves to the next tab stop, as CommonMark counts columns.
        (
            "Import:\n>\t~~~yaml\n>\tCSV, objective: raw\n>\t~~~\nThen, objective: x",
            "\n  >\tCSV, objective: raw\n",
        ),
    ],
    ids=["quote", "quote-in-a-list-item", "nested-quote", "tab-after-a-quote-marker"],
)
def test_a_code_block_in_a_quote_is_code_in_the_document(statement: str, code: str) -> None:
    markdown = _fields_document(
        Stage.STAGE_6_BACKLOG_SYNTHESIS,
        BacklogFields(mvp_user_stories=[BacklogItem(statement=statement)]),
    )
    # The block ends with the quote: what follows is prose again.
    assert code in markdown
    assert "\n  Then, objective\\: x" in markdown
    assert code in localize_document(markdown, Language.FR)


def test_no_two_texts_before_a_part_name_are_stored_alike() -> None:
    def stored(typed: str) -> str:
        return _fields_document(
            Stage.STAGE_6_BACKLOG_SYNTHESIS,
            BacklogFields(mvp_user_stories=[BacklogItem(id="s-1", statement=typed, objective="Win")]),
        )

    # The renderer doubles the user's backslashes, then escapes the colon: Markdown shows each text
    # as written, and a diff of the stored documents shows any change between them.
    texts = ["objective: the header", "objective\\: the header", "objective\\\\: the header"]
    assert [f"statement: {text}" in stored(text) for text in texts] == [False, False, False]
    assert "statement: objective\\: the header" in stored(texts[0])
    assert len({stored(text) for text in texts}) == len(texts)


def test_a_code_block_indented_further_in_a_bullet_stays_code_and_ids_stay() -> None:
    markdown = _fields_document(
        Stage.STAGE_6_BACKLOG_SYNTHESIS,
        BacklogFields(
            mvp_user_stories=[
                BacklogItem(
                    id="3f2b8c1e-0d4a-4b6e-9a7c-5e1f2d3c4b5a",
                    statement="Send it:\n ```yaml\naction: send\n```",
                ),
            ],
        ),
    )
    french = localize_document(markdown, Language.FR)
    assert "   ```yaml\n  action: send\n  ```" in french
    assert "### Contrôles" in french
    # A slice refers to a story by its id, generated or not.
    assert "Identifiant\u00a0: 3f2b8c1e-0d4a-4b6e-9a7c-5e1f2d3c4b5a" in french


def test_why_the_delivery_waves_are_unavailable_reads_in_french() -> None:
    document = "### Delivery waves\n\n- Unavailable: Unknown slice dependency.\n"
    assert localize_document(document, Language.FR) == (
        "### Vagues de livraison\n\n- Indisponible\u00a0: Un lot dépend d'un lot inconnu.\n"
    )


def test_a_code_block_in_a_slice_stub_keeps_its_keys() -> None:
    stub = "Stub config:\n\n  ```yaml\n  id: quote\n\n  action: send\n  ```"
    markdown = _fields_document(
        Stage.STAGE_7_DELIVERY_SLICING,
        DeliveryFields(slices=[DeliverySlice(id="slice-0", goal="Base", stubs=[stub])]),
    )
    french = localize_document(markdown, Language.FR)
    assert "    ```yaml\n    id: quote\n  \n    action: send\n    ```" in french
    assert "Identifiant\u00a0: slice-0" in french


def test_an_indented_code_block_in_a_slice_stub_keeps_its_keys() -> None:
    stub = "Stub config:\n\n    id: quote\n    action: send"
    markdown = _fields_document(
        Stage.STAGE_7_DELIVERY_SLICING,
        DeliveryFields(slices=[DeliverySlice(id="slice-0", goal="Base", stubs=[stub])]),
    )
    french = localize_document(markdown, Language.FR)
    assert "      id: quote\n      action: send" in french
    assert "Identifiant\u00a0: slice-0" in french


def test_a_fenced_stub_keeps_its_keys_and_the_next_slice_reads_in_french() -> None:
    stub = "```yaml\nid: quote\naction: send\n```"
    markdown = _fields_document(
        Stage.STAGE_7_DELIVERY_SLICING,
        DeliveryFields(
            slices=[
                DeliverySlice(id="slice-0", goal="Base", stubs=[stub]),
                DeliverySlice(id="slice-1", goal="Next", dependencies=["slice-0"]),
            ],
        ),
    )
    french = localize_document(markdown, Language.FR)
    # In the stage fields and in the slice sheet, the stub is a code block of its own.
    assert "Bouchons\u00a0:\n  ```yaml\n  id: quote\n  action: send\n  ```\n  ; Identifiant" in french
    assert "- ```yaml\n  id: quote\n  action: send\n  ```\n## Lot slice-1" in french
    assert "Identifiant\u00a0: quote" not in french
    assert "Identifiant\u00a0: slice-1, But\u00a0: Next" in french
    assert "## Lot slice-1" in french
    assert "### Objectif\n\nNext" in french


def test_a_list_opening_with_a_code_block_names_its_field_and_keeps_the_block() -> None:
    markdown = _fields_document(
        Stage.STAGE_1_PROBLEM_FRAMING,
        ProblemFields(constraints=["```yaml\nid: quote\n```", "On premises"]),
    )
    french = localize_document(markdown, Language.FR)
    assert "- Contraintes\u00a0:\n  ```yaml\n  id: quote\n  ```\n  ; On premises" in french


@pytest.mark.parametrize("case", LOCALIZED, ids=[case["name"] for case in LOCALIZED])
def test_the_exports_write_the_shared_examples_as_the_interface_does(case: dict[str, str]) -> None:
    assert localize_document(case["markdown"], Language.EN) == case["en"]
    assert localize_document(case["markdown"], Language.FR) == case["fr"]
