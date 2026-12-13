"""Exactly these files name ``tests/sdk-contract/ruleset-vectors-2.json``, and
every package that declares the ruleset's schema 2 tests itself against it.

The schema 2 vectors are read by the server's generator and tests, by the
contract checks of the published SDKs, which must refuse the format, and by
the flag relay, which reads it. An SDK, or anything else, that starts reading
them is a decision about schema 2 (the published SDKs evaluate schema 1 only),
so it has to be added here on purpose.

What each package under sdk/ and relay/ declares is read from its non-test
sources: a number assigned to a name like ``RULESET_SCHEMA`` (any case, with
or without the underscore), ``schema=N`` in a ruleset URL or parameter, and,
for schema 2, its ``split_bucketing`` or ``md5-mod100-split-v1``. The map is
pinned, and a package that declares schema 2 must have a test of its own that
names the schema 2 vectors.

The scans walk the files on disk, with no ``git``: they run the same in a
checkout, in CI and in ``scripts/core_build.sh``'s copy. They skip dependency
and build directories, which no file of the repository lives in.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Dict, List, Set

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
    "relay/tests/conftest.py",
    "tests/sdk-contract/README.md",
    "tests/sdk-contract/published_sdks.py",
    "tests/sdk-contract/test_published_ruleset_schema_2.py",
}

#: The ruleset formats each package declares; a package that declares none
#: is not listed.
DECLARED = {"relay": {2}, "sdk/js": {1}, "sdk/python": {1}}

#: The files that are a package's sources.
SOURCE_SUFFIXES = {
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".go",
    ".rb",
    ".java",
    ".kt",
    ".kts",
    ".swift",
    ".cs",
    ".php",
    ".ex",
    ".exs",
    ".dart",
    ".rs",
}
#: Directories and file names that hold a package's tests.
TEST_DIRECTORIES = {"tests", "test", "__tests__", "testdata", "spec", "Tests"}
TEST_FILE = re.compile(
    r"(^test_.*\.py$|^conftest\.py$|_test\.(go|exs?)$|\.(test|spec)\.[cm]?[jt]sx?$"
    r"|_spec\.rb$|Tests?\.(java|kt|swift|cs)$)"
)

#: A number assigned to a name like RULESET_SCHEMA, as a statement or as an
#: object's property; ``==`` and the like are not assignments.
ASSIGNED = re.compile(
    r"(?i)^\s*(?:export\s+)?(?:(?:const|let|var|val|final|static|public|private"
    r"|internal|readonly)\s+)*\w*ruleset_?schema\w*\b[^=\n]*?(?<![=!<>:])=(?![=>])(.*)$"
)
PROPERTY = re.compile(r"(?i)^\s*[\"']?\w*ruleset_?schema\w*[\"']?\s*:(?!=)(.*)$")
#: ``schema=N`` in a URL or a call, and ``"schema": N`` in a parameter map.
SCHEMA_PARAMETER = re.compile(
    r"(?i)\bschema\s*=\s*[\"']?(\d+)|[\"']schema[\"']\s*(?::|=>)\s*[\"']?(\d+)"
)
SCHEMA_2_NAMES = ("split_bucketing", "md5-mod100-split-v1")


def _skipped(path: Path) -> bool:
    return any(part in SKIPPED for part in path.parts)


def is_test(path: Path, package: Path) -> bool:
    relative = path.relative_to(package)
    return bool(TEST_DIRECTORIES & set(relative.parts[:-1])) or bool(
        TEST_FILE.search(path.name)
    )


def packages(root: Path) -> Dict[str, Path]:
    """relay/ and each directory under sdk/, by their paths from *root*."""
    found = {}
    if (root / "relay").is_dir():
        found["relay"] = root / "relay"
    if (root / "sdk").is_dir():
        for path in sorted((root / "sdk").iterdir()):
            if path.is_dir():
                found[f"sdk/{path.name}"] = path
    return found


def package_files(package: Path) -> List[Path]:
    files = []
    for directory, subdirectories, names in os.walk(package):
        subdirectories[:] = [d for d in subdirectories if d not in SKIPPED]
        files.extend(Path(directory) / name for name in names)
    return [path for path in files if not _skipped(path.relative_to(package))]


def schemas_declared(text: str) -> Set[int]:
    found: Set[int] = set()
    for line in text.splitlines():
        match = ASSIGNED.match(line) or PROPERTY.match(line)
        if match:
            found.update(
                int(number) for number in re.findall(r"\b\d+\b", match.group(1))
            )
    for first, second in SCHEMA_PARAMETER.findall(text):
        found.add(int(first or second))
    if any(name in text for name in SCHEMA_2_NAMES):
        found.add(2)
    return found


def declarations(root: Path) -> Dict[str, Set[int]]:
    """The ruleset formats each package's non-test sources declare."""
    declared: Dict[str, Set[int]] = {}
    for name, package in packages(root).items():
        schemas: Set[int] = set()
        for path in package_files(package):
            if path.suffix not in SOURCE_SUFFIXES or is_test(path, package):
                continue
            try:
                if path.stat().st_size > MAX_BYTES:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            schemas |= schemas_declared(text)
        if schemas:
            declared[name] = schemas
    return declared


def schema_2_without_its_vectors(root: Path) -> List[str]:
    """Each package that declares schema 2 with no test naming the vectors."""
    problems = []
    for name, schemas in sorted(declarations(root).items()):
        if 2 not in schemas:
            continue
        package = packages(root)[name]
        if not any(
            is_test(path, package) and NAME in path.read_bytes()
            for path in package_files(package)
        ):
            problems.append(f"{name} declares schema 2, reads no vectors-2")
    return problems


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


def test_each_package_declares_exactly_these_ruleset_formats():
    assert declarations(REPO_ROOT) == DECLARED


def test_a_package_that_declares_schema_2_tests_itself_against_its_vectors():
    assert schema_2_without_its_vectors(REPO_ROOT) == []


def _write(root: Path, path: str, text: str) -> None:
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(text, encoding="utf-8")


@pytest.mark.parametrize(
    "path, text, schemas",
    [
        ("sdk/js/src/evaluator.ts", "export const RULESET_SCHEMA = 2;\n", {2}),
        ("sdk/js/src/local.ts", "export const RULESET_SCHEMA: number = 1;\n", {1}),
        ("sdk/python/controlvar/evaluator.py", "RULESET_SCHEMAS = (1, 2)\n", {1, 2}),
        ("sdk/go/flags.go", "const RulesetSchema = 2\n", {2}),
        ("sdk/go/flags.go", "var rulesetSchema int = 2\n", {2}),
        (
            "sdk/js/src/local.ts",
            "const RULESET_PATH = '/api/v1/sdk/ruleset?schema=2';\n",
            {2},
        ),
        ("sdk/ruby/lib/flags.rb", "params = { 'schema' => 2 }\n", {2}),
        ("sdk/python/controlvar/local.py", 'params = {"schema": "2"}\n', {2}),
        ("sdk/go/split.go", "// md5-mod100-split-v1\n", {2}),
        ("sdk/php/src/Rules.php", "$doc['split_bucketing'];\n", {2}),
        ("sdk/js/src/evaluator.ts", "  rulesetSchema: 2,\n", {2}),
        (
            "sdk/js/src/evaluator.ts",
            "if (body.schema === RULESET_SCHEMA) return 1;\n",
            None,
        ),
        ("sdk/js/tests/evaluator.test.ts", "const RULESET_SCHEMA = 2;\n", None),
        ("sdk/python/tests/test_local.py", "RULESET_SCHEMA = 2\n", None),
    ],
    ids=[
        "an assignment",
        "an assignment with a type",
        "a tuple",
        "a Go constant",
        "a Go variable",
        "a URL",
        "a Ruby parameter map",
        "a Python parameter map",
        "the split bucketing's name",
        "the split bucketing field",
        "a property",
        "a comparison is no declaration",
        "a test is not a source",
        "a Python test is not a source",
    ],
)
def test_the_declaration_scan_finds_each_planted_form(tmp_path, path, text, schemas):
    """The positive control, in a tree of its own and with no ``git``."""
    _write(tmp_path, path, text)
    package = "/".join(path.split("/")[:2])
    expected = {} if schemas is None else {package: schemas}
    assert declarations(tmp_path) == expected
    problems = schema_2_without_its_vectors(tmp_path)
    if schemas is not None and 2 in schemas:
        assert problems == [f"{package} declares schema 2, reads no vectors-2"]
        _write(
            tmp_path,
            f"{package}/tests/test_vectors_2.py",
            "VECTORS = 'tests/sdk-contract/ruleset-vectors-2.json'\n",
        )
        assert schema_2_without_its_vectors(tmp_path) == []
    else:
        assert problems == []
