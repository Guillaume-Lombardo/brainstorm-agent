"""Enforce line limits on tracked handwritten source files."""

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIMITS = {"backend": 600, "frontend": 600}
SOURCE_SUFFIXES = {
    ".py",
    ".ts",
    ".tsx",
    ".mts",
    ".cts",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".css",
}
EXCLUDED_DIRECTORIES = (
    Path("backend/tests"),  # Pytest testpaths.
    Path("frontend/e2e"),  # Playwright testDir.
    # generate-api.mjs writes these files, including the oversized API bindings.
    Path("frontend/src/lib/backend/generated"),
)


def is_source(path: Path) -> bool:
    """Identify handwritten source files subject to the size guard.

    Args:
        path (Path): File path relative to the repository root.

    Returns:
        bool: Whether to enforce the line limit for this file.
    """
    if path.suffix not in SOURCE_SUFFIXES or any(
        path.is_relative_to(directory) for directory in EXCLUDED_DIRECTORIES
    ):
        return False
    # Keep in sync with src/**/*.test.{ts,tsx} in frontend/vitest.config.mts.
    return not (
        path.is_relative_to("frontend/src")
        and path.name.endswith((".test.ts", ".test.tsx"))
    )


def main() -> int:
    """Report source files over the limit.

    Returns:
        int: Zero when all source files fit, or one if any exceed their limit.
    """
    sources = subprocess.check_output(
        ["git", "ls-files", "-z", "--", *LIMITS],
        cwd=ROOT,
    ).split(b"\0")
    failed = False
    for filename in filter(None, sources):
        path = Path(filename.decode())
        if not is_source(path):
            continue
        limit = LIMITS[path.parts[0]]
        with (ROOT / path).open("rb") as source:
            size = sum(1 for _ in source)
        if size > limit:
            print(f"{path}: {size} lines (limit {limit})")
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
