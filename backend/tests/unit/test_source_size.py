"""Regression tests for the tracked source size guard."""

import os
import shutil
import subprocess  # ruff: ignore[suspicious-subprocess-import] - exercise the guard in a temporary Git repository
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


def isolated_git_env() -> dict[str, str]:
    """Remove inherited Git repository settings from subprocesses.

    Returns:
        dict[str, str]: Environment for commands using the temporary repository.
    """
    local_vars = subprocess.check_output(
        ["git", "rev-parse", "--local-env-vars"],  # ruff: ignore[start-process-with-partial-path] - fixed Git command
        text=True,
    ).splitlines()
    return {name: value for name, value in os.environ.items() if name not in local_vars}


@pytest.fixture
def source_tree(tmp_path: Path) -> Path:
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copyfile(ROOT / "scripts/check_source_size.py", scripts / "check_source_size.py")
    subprocess.run(
        ["git", "init", "-q"],  # ruff: ignore[start-process-with-partial-path] - fixed Git command
        cwd=tmp_path,
        env=isolated_git_env(),
        check=True,
    )
    return tmp_path


def check_size(root: Path, paths: dict[str, int]) -> subprocess.CompletedProcess[str]:
    """Run the guard against tracked files of the given sizes.

    Args:
        root (Path): Root of the temporary Git repository.
        paths (dict[str, int]): Relative file paths and their line counts.

    Returns:
        subprocess.CompletedProcess[str]: Exit status and output from the guard.
    """
    for path, lines in paths.items():
        source = root / path
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("\n" * lines)
    env = isolated_git_env()
    subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - paths are test fixtures and follow the option separator
        ["git", "add", "--", *paths],  # ruff: ignore[start-process-with-partial-path] - fixed Git command
        cwd=root,
        env=env,
        check=True,
    )
    return subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - fixed guard invocation with the running Python interpreter
        [sys.executable, str(root / "scripts/check_source_size.py")],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_accepts_exactly_six_hundred_lines_in_both_workspaces(source_tree: Path) -> None:
    result = check_size(source_tree, {"backend/src/example.py": 600, "frontend/src/example.tsx": 600})
    assert result.returncode == 0, result.stderr
    assert not result.stdout


def test_checks_migrations_scripts_and_module_variants(source_tree: Path) -> None:
    paths = {
        "backend/migrations/versions/0001_schema.py": 601,
        "frontend/scripts/build.mjs": 601,
        "frontend/src/module.mts": 601,
        "frontend/src/module.cts": 601,
        "frontend/vitest.config.mts": 601,
    }
    result = check_size(source_tree, paths)
    assert result.returncode == 1, result.stderr
    assert [line.split(":")[0] for line in result.stdout.splitlines()] == sorted(paths)


def test_checks_production_files_with_test_like_names(source_tree: Path) -> None:
    paths = {
        "backend/src/example_test.py": 601,
        "backend/src/test_helpers.py": 601,
        "frontend/scripts/example.test.ts": 601,
        "frontend/src/__tests__/helpers.ts": 601,
        "frontend/src/example.spec.ts": 601,
        "frontend/src/example.test.helpers.ts": 601,
        "frontend/src/example.test.mts": 601,
    }
    result = check_size(source_tree, paths)
    assert result.returncode == 1, result.stderr
    assert [line.split(":")[0] for line in result.stdout.splitlines()] == sorted(paths)


def test_skips_test_suites_and_generated_code(source_tree: Path) -> None:
    result = check_size(
        source_tree,
        {
            "backend/tests/unit/test_example.py": 601,
            "frontend/e2e/example.spec.ts": 601,
            "frontend/src/example.test.ts": 601,
            "frontend/src/nested/example.test.tsx": 601,
            "frontend/src/lib/backend/generated/api.ts": 601,
        },
    )
    assert result.returncode == 0, result.stderr
    assert not result.stdout


def test_preserves_inherited_git_index(source_tree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    initial = check_size(source_tree, {"backend/src/initial.py": 1})
    assert initial.returncode == 0, initial.stderr
    outer_index = source_tree / "outer-index"
    original_bytes = (source_tree / ".git/index").read_bytes()
    outer_index.write_bytes(original_bytes)
    monkeypatch.setenv("GIT_INDEX_FILE", str(outer_index))

    result = check_size(source_tree, {"backend/src/new.py": 601})

    assert outer_index.read_bytes() == original_bytes
    assert result.returncode == 1, result.stderr
    assert "backend/src/new.py" in result.stdout
