"""The modules branch's head is typed in one place, and every other test reads it.

The head lives in ``backend/tests/integration/database/tree_profiles.py``:
``MODULES_CHAIN`` holds the branch's revision ids, oldest first, and
``MODULES_HEAD = MODULES_CHAIN[-1]``.  A new modules revision appends one line
there.  Before, it rewrote a ``MODULES_HEAD = "..."`` line in every migration
test of the tree, and a line it missed failed only when a database run reached
it.

This file reads every module under ``backend/tests`` and, whenever
``modules/`` exists, ``modules/backend/tests`` with ``ast``, and refuses:

* **R1**: an assignment to ``MODULES_HEAD`` whose value is a string literal,
  anywhere but ``tree_profiles.py``;
* **R2**: the string ``"modules@-<n>"`` with *n* the branch's length (the
  relative downgrade that unapplies the whole branch) anywhere but
  ``test_alembic_plan.py``.  Everywhere else it is
  ``f"modules@-{len(tree_profiles.MODULES_CHAIN)}"``;
* **R3**: the head's id as a string literal anywhere but where the literal is
  the point:

  - the answer files (:data:`ANSWER_FILES`), which state the plan, the
    documented downgrade targets and the lock budget literally, so that a new
    revision turns them red and someone reads them again;
  - each modules revision's own unit test
    (``modules/backend/tests/unit/db/test_*_revision.py``);
  - the head's own transitions test, ``test_modules_<NNNN>_transitions.py``
    for the head's number, where the id means "this revision" and stays
    that revision's once another is added (computed from the head, never a
    pattern over every transitions file);
  - a release's own revision (:data:`RELEASE_REVISIONS`): the modules
    revision one release's run applies, asserted against that release's
    entry in the lock map.  Only the named constant, in the named file.

It fails closed: each scan root must exist and hold at least its floor of
``.py`` files, every file the allow-list names by path must exist, and
``tree_profiles.py`` must bind ``MODULES_HEAD`` and ``MODULES_CHAIN`` exactly
once each, in any form of binding.

What it does not see.  When the rules were designed, R1 was measured missing a
tuple unpacking (``A, MODULES_HEAD = "...", "..."``), a concatenation
(``"modules_00" + "..."``), an alias of a literal held under another name,
another name (``BRANCH_HEAD = "..."``) and an inline use
(``expected.add("...")``); R2 was measured missing ``"modules@-" + str(n)``.
None of those shapes is in the tree outside the allow-list.  R3 catches each
of them that spells the head as one literal of its own; nothing here catches
the head inside a longer literal (a range ``"<parent>:<head>"``, a file name
``"<head>.py"``, ``f"{PARENT}@<head>"``), a head split across literals or
computed, an f-string length, or an integer count such as
``len(labelled) == 7``.  A rehearsal with a dummy modules revision added is
what finds those.
"""

from __future__ import annotations

import ast
import functools
import re
from pathlib import Path

import pytest

from backend.tests.integration.database import tree_profiles

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]

#: Where the head is defined.
TREE_PROFILES = "backend/tests/integration/database/tree_profiles.py"
#: The one file that states the branch's length as a literal.
ALEMBIC_PLAN = "backend/tests/unit/db/test_alembic_plan.py"

#: Each scan root, and the fewest ``.py`` files it may hold: a misspelt,
#: moved or emptied root fails here instead of passing over nothing.
CORE_ROOT = ("backend/tests", 1000)
#: Scanned whenever ``modules/`` exists.
MODULES_ROOT = ("modules/backend/tests", 100)

#: Files that state the head literally on purpose.
ANSWER_FILES = frozenset(
    {
        ALEMBIC_PLAN,
        "backend/tests/unit/db/test_upgrade_lock_budget.py",
        "backend/tests/unit/docs/test_documented_downgrade_targets.py",
        "backend/tests/unit/infrastructure/test_db_migrate_target_graph.py",
    }
)
#: Each modules revision's own unit test.
MODULES_REVISION_TEST = re.compile(
    r"modules/backend/tests/unit/db/test_[^/]+_revision\.py"
)
#: A release's own revision: the file, and the one constant in it that may
#: hold the head's id.
RELEASE_REVISIONS = {
    "backend/tests/integration/database/test_guardrails_migration.py": (
        "SSO_SECRET_REVISION"
    ),
    "backend/tests/integration/database/test_metric_library_migration.py": (
        "SSO_SECRET_REVISION"
    ),
    "backend/tests/integration/database/test_decision_criteria_migration.py": (
        "DATABRICKS_REVISION"
    ),
    "backend/tests/integration/database/test_metric_kinds_migration.py": (
        "DATABRICKS_REVISION"
    ),
}

_READ = "read tree_profiles.MODULES_HEAD"


def _head_transitions_file() -> str:
    """The head's own transitions test, from the head's number."""
    number = re.fullmatch(r"modules_(\d{4})_\w+", tree_profiles.MODULES_HEAD)
    assert number, f"{tree_profiles.MODULES_HEAD!r} is not a modules revision id"
    return (
        "backend/tests/integration/database/"
        f"test_modules_{number.group(1)}_transitions.py"
    )


def _roots() -> list[tuple[str, int]]:
    roots = [CORE_ROOT]
    if (REPO_ROOT / "modules").is_dir():
        roots.append(MODULES_ROOT)
    return roots


@functools.lru_cache(maxsize=None)
def _modules() -> tuple[tuple[str, ast.Module], ...]:
    """Every scanned module, parsed, by its path from the repository root.

    Fails closed on each root separately: the core root alone holds more files
    than the two floors together.
    """
    parsed = []
    for root, floor in _roots():
        directory = REPO_ROOT / root
        assert directory.is_dir(), f"{root} does not exist: nothing there is scanned"
        files = sorted(directory.rglob("*.py"))
        assert len(files) >= floor, (
            f"{root} holds {len(files)} .py files, fewer than {floor}: "
            "a scan over it would pass over what is missing"
        )
        for path in files:
            parsed.append(
                (
                    path.relative_to(REPO_ROOT).as_posix(),
                    ast.parse(path.read_text(encoding="utf-8"), filename=str(path)),
                )
            )
    return tuple(parsed)


def _is_str(node) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _assignments(tree: ast.Module):
    """``(targets, value)`` of every ``=`` and annotated assignment."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            yield node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            yield [node.target], node.value


def _names(targets) -> set[str]:
    return {target.id for target in targets if isinstance(target, ast.Name)}


def _bindings(tree: ast.Module, name: str) -> list[int]:
    """The line of every binding of *name*, in any form."""
    lines = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == name:
            if isinstance(node.ctx, (ast.Store, ast.Del)):
                lines.append(node.lineno)
        elif isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ) and (node.name == name):
            lines.append(node.lineno)
        elif isinstance(node, ast.alias):
            if (node.asname or node.name.split(".")[0]) == name:
                lines.append(node.lineno)
        elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)):
            if node.name == name:
                lines.append(node.lineno)
        elif isinstance(node, ast.MatchMapping) and node.rest == name:
            lines.append(node.lineno)
    return sorted(lines)


def _tree_profiles() -> ast.Module:
    return dict(_modules())[TREE_PROFILES]


# ---------------------------------------------------------------------------
# The definition
# ---------------------------------------------------------------------------
@pytest.mark.regression
@pytest.mark.parametrize("name", ["MODULES_HEAD", "MODULES_CHAIN"])
def test_tree_profiles_binds_each_name_exactly_once(name):
    lines = _bindings(_tree_profiles(), name)
    assert len(lines) == 1, (
        f"{TREE_PROFILES} binds {name} at lines {lines}: exactly one "
        "definition, or the tests read whichever one runs last"
    )


@pytest.mark.regression
def test_the_head_is_the_chains_last_id():
    assert tree_profiles.MODULES_HEAD == tree_profiles.MODULES_CHAIN[-1]
    assert len(set(tree_profiles.MODULES_CHAIN)) == len(tree_profiles.MODULES_CHAIN)


@pytest.mark.regression
def test_every_allow_listed_file_exists():
    """An exemption for a file that is gone would admit the next file put at
    that path, unseen.  Not the head's transitions test: that path moves with
    the head, and a new revision's own transitions test is what belongs
    there."""
    expected = sorted(ANSWER_FILES | set(RELEASE_REVISIONS))
    missing = [path for path in expected if not (REPO_ROOT / path).is_file()]
    assert missing == []
    modules = dict(_modules())
    for path, name in RELEASE_REVISIONS.items():
        assert len(_bindings(modules[path], name)) == 1, (path, name)


# ---------------------------------------------------------------------------
# R1, R2, R3
# ---------------------------------------------------------------------------
@pytest.mark.regression
def test_r1_no_test_assigns_the_modules_head_a_literal():
    found = [
        f"{path}:{value.lineno}: MODULES_HEAD = {value.value!r}; {_READ}"
        for path, tree in _modules()
        if path != TREE_PROFILES
        for targets, value in _assignments(tree)
        if "MODULES_HEAD" in _names(targets) and _is_str(value)
    ]
    assert found == [], "\n".join(found)


@pytest.mark.regression
def test_r2_only_the_plan_types_the_whole_branchs_relative_downgrade():
    whole = f"modules@-{len(tree_profiles.MODULES_CHAIN)}"
    found = [
        f"{path}:{node.lineno}: {whole!r}; use "
        'f"modules@-{len(tree_profiles.MODULES_CHAIN)}"'
        for path, tree in _modules()
        if path != ALEMBIC_PLAN
        for node in ast.walk(tree)
        if _is_str(node) and node.value == whole
    ]
    assert found == [], "\n".join(found)


@pytest.mark.regression
def test_r3_the_heads_id_is_typed_only_where_it_is_the_answer():
    head = tree_profiles.MODULES_HEAD
    allowed_files = ANSWER_FILES | {TREE_PROFILES, _head_transitions_file()}
    found = []
    for path, tree in _modules():
        if path in allowed_files or MODULES_REVISION_TEST.fullmatch(path):
            continue
        allowed = set()
        if path in RELEASE_REVISIONS:
            allowed = {
                id(value)
                for targets, value in _assignments(tree)
                if _names(targets) == {RELEASE_REVISIONS[path]} and len(targets) == 1
            }
        found += [
            f"{path}:{node.lineno}: {head!r}; {_READ}"
            for node in ast.walk(tree)
            if _is_str(node) and node.value == head and id(node) not in allowed
        ]
    assert found == [], "\n".join(found)
