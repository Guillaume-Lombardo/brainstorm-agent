"""Enforce line limits on tracked handwritten source files."""

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIMITS = {"backend": 900, "frontend": 800}
SOURCE_SUFFIXES = {".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".css"}
TEST_MARKERS = {".test", ".spec"}


def main() -> int:
    """Report source files over the limit.

    Returns:
        int: Zero when all source files fit, or one if any exceed their limit.
    """
    sources = subprocess.check_output(
        ["git", "ls-files", "-z", "--", "backend/src", "frontend/src"],
        cwd=ROOT,
    ).split(b"\0")
    failed = False
    for filename in filter(None, sources):
        path = Path(filename.decode())
        if (
            path.suffix not in SOURCE_SUFFIXES
            or "generated" in path.parts[2:-1]
            or "__tests__" in path.parts[2:-1]
            or any(marker in path.suffixes[:-1] for marker in TEST_MARKERS)
            or path.name.startswith("test_")
            or path.stem.endswith("_test")
        ):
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
