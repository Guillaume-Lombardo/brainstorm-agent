import json
import socket
import sys

import pytest

from brainstorm_agent.cli import main
from brainstorm_agent.evaluation.check_lot import check_reports
from brainstorm_agent.settings import get_settings


def test_recorded_cli_never_connects(tmp_path, monkeypatch):
    def forbidden(*_args: object, **_kwargs: object) -> None:
        message = "Network access forbidden"
        raise AssertionError(message)

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setenv("LLM_MODE", "fake")
    monkeypatch.setattr(sys, "argv", ["brainstorm-agent", "eval", "--output", str(tmp_path)])
    get_settings.cache_clear()
    try:
        assert main() == 0
    finally:
        get_settings.cache_clear()
    report = json.loads((tmp_path / "report.json").read_text())["models"][0]
    assert report["model"] == "recorded-fixtures"
    assert report["metrics"]["transition_precision"] == 1
    assert report["metrics"]["transition_recall"] == 1
    assert report["metrics"]["schema_failures"] == 0
    assert all(s["passed"] for s in report["scenarios"])
    assert sum(s["completed"] for s in report["scenarios"]) == 2
    assert "recorded-fixtures" in (tmp_path / "report.md").read_text()


def test_cli_rejects_negative_follow_up_limit(monkeypatch, capsys):
    monkeypatch.setenv("LLM_MODE", "fake")
    monkeypatch.setattr(sys, "argv", ["brainstorm-agent", "eval", "--max-follow-ups", "-1"])
    get_settings.cache_clear()
    try:
        with pytest.raises(SystemExit) as exc:
            main()
    finally:
        get_settings.cache_clear()
    assert exc.value.code == 2
    assert "--max-follow-ups must be non-negative" in capsys.readouterr().err


def test_lot_check_requires_both_live_targets_completion_costs_and_judging(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_MODE", "fake")
    monkeypatch.setattr(sys, "argv", ["brainstorm-agent", "eval", "--output", str(tmp_path)])
    get_settings.cache_clear()
    try:
        assert main() == 0
    finally:
        get_settings.cache_clear()
    path = tmp_path / "report.json"
    assert check_reports([path])
    report = json.loads(path.read_text())
    target = report["models"][0]
    target["mode"] = "openai"
    target["model"] = "GLM-5.3-Flash"
    target["metrics"]["total_tokens"] = 100
    target["actor_usage"].update(judge_tokens=150, simulator_tokens=60)
    for result in target["scenarios"]:
        result["answer_mode"] = "simulated" if result["completed"] else "scripted"
        for item in result["observations"]:
            item["quality"] = {"specificity": 3, "traceability": 4, "no_invented_facts": 4, "rationale": "OK"}
    path.write_text(json.dumps(report))
    assert check_reports([path]) == ["claude-opus-5-5: missing live report"]
    second = tmp_path / "second.json"
    target["model"] = "claude-opus-5-5"
    second.write_text(json.dumps(report))
    assert not check_reports([path, second])
    target["metrics"]["total_tokens"] = 0
    target["scenarios"][0]["completed"] = False
    target["scenarios"][0]["observations"][0]["quality"] = None
    target["scenarios"][0]["observations"][5]["risk_mismatches"] = None
    target["scenarios"][0]["observations"][3]["event_storming_relevant"] = False
    target["scenarios"].pop()
    second.write_text(json.dumps(report))
    errors = " ".join(check_reports([path, second]))
    for issue in ("cost", "stage 7", "score", "risk", "stage 3", "vague-pitch"):
        assert issue in errors
