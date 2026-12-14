from __future__ import annotations

import json

import pytest

from brainstorm_agent.core.enums import Language, Stage
from brainstorm_agent.core.models import AssistantAnalysis
from brainstorm_agent.core.stage_contracts import DeliveryFields
from brainstorm_agent.core.validation import validate_stage
from brainstorm_agent.services.delivery import delivery_sections, export_backlog_json, export_slice_specs
from brainstorm_agent.services.document_sections import sections_markdown
from brainstorm_agent.services.markdown import MarkdownRenderer


def test_exports_and_stage_renderer(delivery_plan):
    fields, previous = delivery_plan
    typed = DeliveryFields.model_validate(fields)
    markdown = sections_markdown(delivery_sections(typed, Language.EN))
    for text in (
        "Delivery slices",
        "Wave 0: slice-0",
        "Wave 1: reports",
        "Contract matrix",
        "GET /reports",
        "Slice reports",
        "Stub report store",
    ):
        assert text in markdown
    specs = export_slice_specs(typed, previous)
    assert set(specs) == {"slice-0.md", "reports.md"}
    assert "Effective dependencies\n\nslice-0" in specs["reports.md"]
    assert "WHEN export requested" in specs["reports.md"]
    exported = json.loads(export_backlog_json(typed, previous))
    assert exported["waves"] == [["slice-0"], ["reports"]]
    assert exported["slices"][1]["dependencies"] == ["slice-0"]
    assert exported["slices"][1]["wave"] == 1
    analysis = AssistantAnalysis(
        stage=Stage.STAGE_7_DELIVERY_SLICING,
        summary="Plan",
        assistant_message="Ready",
        extracted_fields=typed,
    )
    rendered = MarkdownRenderer().render(
        stage=analysis.stage,
        analysis=analysis,
        validation=validate_stage(
            stage=analysis.stage,
            extracted_fields=fields,
            previous_fields=previous,
            open_questions=[],
        ),
    )
    assert markdown in rendered
    # A part with nothing to say is left out, instead of saying so.
    assert "### Facts" not in rendered
    assert "None explicitly" not in rendered


def test_incomplete_plan_renders_but_cannot_export(delivery_plan):
    fields, previous = delivery_plan
    fields["slices"][0]["dependencies"] = ["reports"]
    typed = DeliveryFields.model_validate(fields)
    assert "Unavailable" in sections_markdown(delivery_sections(typed, Language.EN))
    for export in (export_slice_specs, export_backlog_json):
        with pytest.raises(ValueError, match="not ready"):
            export(typed, previous)
    # A plan with no slice yet writes no empty heading nor header-only table.
    assert not delivery_sections(DeliveryFields(), Language.EN)


def test_a_slice_with_only_a_goal_writes_no_empty_part():
    fields = DeliveryFields.model_validate({"slices": [{"id": "slice-0", "goal": "Foundation"}]})
    markdown = sections_markdown(delivery_sections(fields, Language.EN))
    assert "### Goal\n\nFoundation" in markdown
    for heading in ("### Provided contracts", "### Integration scenarios", "### Required stubs"):
        assert heading not in markdown


def test_a_fenced_specification_and_stub_are_code_blocks_under_their_bullets(delivery_plan):
    fields, previous = delivery_plan
    fields["slices"][0]["provided_contracts"][0]["specification"] = "```yaml\npath: /reports\n```"
    fields["slices"][0]["stubs"] = ["```yaml\nid: quote\n```"]
    typed = DeliveryFields.model_validate(fields)
    sheet = export_slice_specs(typed, previous)[f"{fields['slices'][0]['id']}.md"]
    for markdown in (sections_markdown(delivery_sections(typed, Language.EN)), sheet):
        assert "- api:\n  ```yaml\n  path: /reports\n  ```" in markdown
        assert "- ```yaml\n  id: quote\n  ```" in markdown
