"""Check one combined or two separate live reports without making a provider call."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from brainstorm_agent.core.enums import LLMMode, Stage
from brainstorm_agent.evaluation.models import AnswerMode, Observation

_TARGETS = ("glm-5.3-flash", "claude-opus-5-5")
_PATHS = {"complete-report-workflow": True, "event-storming-not-relevant": False}
_CASES = (*_PATHS, "vague-pitch", "contradictory-confidentiality")


def _issues(result: dict[str, Any]) -> list[str]:
    """Check independent evidence of scoring, path coverage and risk fidelity.

    Args:
        result (dict[str, Any]): One packaged scenario from the runner.

    Returns:
        list[str]: Unmet requirements, including missing measurements.
    """
    issues = []
    if not result["passed"]:
        issues.append("failed expectations")
    turns = [Observation.model_validate(item) for item in result["observations"]]
    if not turns or any(item.quality is None or item.actor_errors for item in turns):
        issues.append("missing score or actor failure")
    if result["scenario"] not in _PATHS:
        if not turns or turns[0].actual or not turns[0].target_attempted:
            issues.append("missing expected block")
        if result["scenario"] == "contradictory-confidentiality" and not any(
            item.contradiction_found for item in turns
        ):
            issues.append("missing contradiction")
        return issues
    if result.get("answer_mode") != AnswerMode.SIMULATED:
        issues.append("missing simulation")
    accepted = {item.stage: item for item in turns if item.target_attempted and item.actual}
    if not result["completed"] or set(accepted) != set(Stage.ordered()):
        issues.append("incomplete path through stage 7")
    events = accepted.get(Stage.STAGE_3_EVENT_STORMING)
    if not events or events.event_storming_relevant is not _PATHS[result["scenario"]]:
        issues.append("wrong or missing stage 3 branch")
    risks = accepted.get(Stage.STAGE_5_RISK_STORMING)
    if not risks or risks.risk_mismatches != []:
        issues.append("missing or failed risk fidelity check")
    return issues


def check_reports(paths: list[Path]) -> list[str]:
    """Check the two live targets against the packaged corpus after each lot.

    Args:
        paths (list[Path]): JSON reports produced by the evaluation CLI.

    Returns:
        list[str]: Failed checks across models and scenarios, empty on success.
    """
    errors = []
    remaining = set(_TARGETS)
    for path in paths:
        for report in json.loads(path.read_text())["models"]:
            model = report["model"].casefold()
            if report["mode"] != LLMMode.OPENAI or model not in _TARGETS:
                continue
            remaining.discard(model)
            actors = report["actor_usage"]
            if not all([
                report["metrics"].get("total_tokens"),
                actors.get("judge_tokens"),
                actors.get("simulator_tokens"),
            ]):
                errors.append(f"{model}: missing target or actor cost")
            results = {item["scenario"]: item for item in report["scenarios"]}
            for name in _CASES:
                issues = _issues(results[name]) if name in results else ["missing scenario"]
                errors.extend(f"{model} / {name}: {issue}" for issue in issues)
    errors.extend(f"{model}: missing live report" for model in sorted(remaining))
    return errors


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", type=Path, nargs="+")
    failures = check_reports(parser.parse_args().reports)
    if failures:
        raise SystemExit("\n".join(failures))
