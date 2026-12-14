"""Stage input labels and their values."""

from brainstorm_agent.core.stage_contracts import pitch_lines


def test_pitch_block_joins_lines_until_the_next_label() -> None:
    assert pitch_lines("Pitch:\n\nExport payroll reports\nfor independent accountants\nClear: Audience") == [
        ("pitch_summary", "Export payroll reports for independent accountants"),
        ("clear_points", "Audience"),
    ]


def test_missing_list_stays_out_of_free_text_until_a_blank_line() -> None:
    assert pitch_lines("Missing:\n- Audience\n- Desired outcome\n\nFor independent accountants") == [
        ("missing_information", "- Audience - Desired outcome"),
        (None, "For independent accountants"),
    ]
