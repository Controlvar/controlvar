"""Exactly these files name ``tests/sdk-contract/ruleset-vectors-2.json``.

The schema 2 vectors are read by the server's generator and tests, and by the
contract checks of the published SDKs, which must refuse the format. An SDK,
or anything else, that starts reading them is a decision about schema 2 (the
published SDKs evaluate schema 1 only), so it has to be added here on
purpose. The scan walks the files on disk, with no ``git``: it runs the same
in a checkout, in CI and in ``scripts/core_build.sh``'s copy. It skips
dependency and build directories, which no file of the repository lives in.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Set

import pytest

pytestmark = [pytest.mark.unit]

REPO_ROOT = Path(__file__).resolve().parents[3]
NAME = b"ruleset-vectors-2.json"

#: Directories that hold dependencies, caches or build output.
SKIPPED = {
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".next",
    "dist",
    "build",
    "site",
    "htmlcov",
    "coverage",
}
#: Larger than any source file; a file this size is generated data.
MAX_BYTES = 8_000_000

READERS = {
    "backend/app/services/sdk_ruleset.py",
    "backend/scripts/generate_ruleset_vectors.py",
    "backend/tests/integration/api/test_sdk_ruleset_api.py",
    "backend/tests/smoke/test_ruleset_vectors_readers.py",
    "backend/tests/unit/scripts/test_gitleaksignore.py",
    "backend/tests/unit/services/test_sdk_ruleset_vectors_2.py",
    "tests/sdk-contract/README.md",
    "tests/sdk-contract/published_sdks.py",
    "tests/sdk-contract/test_published_ruleset_schema_2.py",
}


def files_naming_the_vectors(root: Path) -> Set[str]:
    found = set()
    for directory, subdirectories, files in os.walk(root):
        subdirectories[:] = [d for d in subdirectories if d not in SKIPPED]
        for name in files:
            path = Path(directory) / name
            try:
                if path.stat().st_size > MAX_BYTES:
                    continue
                data = path.read_bytes()
            except OSError:
                continue
            if NAME in data:
                found.add(path.relative_to(root).as_posix())
    return found


def test_exactly_these_files_name_the_schema_2_vectors():
    found = files_naming_the_vectors(REPO_ROOT)
    assert found == READERS, (
        f"new: {sorted(found - READERS)}; gone: {sorted(READERS - found)}. A file "
        "that starts reading ruleset-vectors-2.json joins READERS on purpose: an "
        "SDK that reads schema 2 is a change to what the published SDKs accept."
    )


def test_the_scan_finds_a_planted_reader(tmp_path):
    """The positive control: a file naming the vectors anywhere is found, and
    one inside a skipped directory is not."""
    (tmp_path / "sdk" / "js" / "src").mkdir(parents=True)
    (tmp_path / "sdk" / "js" / "src" / "evaluator.ts").write_bytes(
        b"const V = '../tests/sdk-contract/" + NAME + b"';\n"
    )
    (tmp_path / "frontend" / "node_modules" / "x").mkdir(parents=True)
    (tmp_path / "frontend" / "node_modules" / "x" / "a.js").write_bytes(NAME)
    assert files_naming_the_vectors(tmp_path) == {"sdk/js/src/evaluator.ts"}
