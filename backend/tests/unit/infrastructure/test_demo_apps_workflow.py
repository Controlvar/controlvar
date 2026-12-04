"""The Demo Apps workflow runs when a file the demo suites load changes.

``.github/workflows/demo-apps.yml`` runs the ShopLab and StreamPulse jest
suites and the traffic generators' pytest suites only when a path in its
filter changes. ``demo/shoplab/simulator/test_traffic.py`` imports
``backend.scripts.seed_shoplab`` inside a function, and that module loads
more of ``backend/scripts/``; none of it was in the filter, so a pull request
that changed only the ShopLab seed ran none of those suites.

The closure is computed in a fresh interpreter, from the repository root, in
which ``import modules`` fails as it does in a core tree, so it is the same in
the full checkout and in ``core_build.sh``'s copy. It executes the root
``conftest.py``, imports the plugins its ``pytest_plugins`` names (read from
the file's syntax tree), and runs every import statement of ``demo/**/*.py``
whose top package is a directory of the repository outside ``demo/``. The
statements are found with ``ast.walk``, so an import inside a function counts.
The interpreter prints every repository file it loaded; each one outside
``backend/app/`` must match a glob of both the ``pull_request`` and the
``push`` filter. No git call: core-build's copy has no ``.git``.

``backend/app/`` is left out on purpose. The required unit job already imports
both seeds (``backend/tests/unit/scripts/test_demo_apps_catalogues.py``,
``test_seed_planned_effects.py``), so a change under ``backend/app/`` that
breaks them fails a required check, while ``backend/app/**`` in this filter
would start the three demo jobs on nearly every backend pull request.
"""

from __future__ import annotations

import ast
import functools
import json
import os
import re
import subprocess
import sys

import pytest

from backend.tests.unit.infrastructure import _workflow_graph as wg

pytestmark = pytest.mark.unit

REPO_ROOT = wg.REPO_ROOT
WORKFLOW = wg.WORKFLOWS / "demo-apps.yml"
CONFTEST = REPO_ROOT / "conftest.py"
DEMO = REPO_ROOT / "demo"
#: Covered by the required unit job instead (see the module docstring).
EXCLUDED = "backend/app/"
#: Each seed is a literal entry of both filters: ShopLab's because the
#: generator's test imports it, StreamPulse's because that generator's
#: catalogue mirrors it (demo/streampulse/simulator/traffic.py).
SEEDS = ("backend/scripts/seed_shoplab.py", "backend/scripts/seed_streampulse.py")

#: Run in a fresh interpreter from the repository root: refuse ``modules`` as
#: a core tree does, execute the root conftest.py as pytest does, run each
#: ``[module, names]`` pair as the import statement it came from
#: (``from module import names``, or ``import module`` when names is empty),
#: then print every file of the repository that was loaded.
CLOSURE = r"""
import importlib.abc, importlib.util, json, os, sys

class CoreProfile(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name == "modules" or name.startswith("modules."):
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
        return None

sys.meta_path.insert(0, CoreProfile())
root = os.path.realpath(sys.argv[1])

spec = importlib.util.spec_from_file_location("conftest", os.path.join(root, "conftest.py"))
conftest = importlib.util.module_from_spec(spec)
sys.modules["conftest"] = conftest
spec.loader.exec_module(conftest)

for module, names in json.loads(sys.argv[2]):
    __import__(module, fromlist=names)

files = set()
for loaded in list(sys.modules.values()):
    origin = getattr(loaded, "__file__", None)
    if not origin:
        continue
    path = os.path.realpath(origin)
    if path.startswith(root + os.sep):
        files.add(os.path.relpath(path, root).replace(os.sep, "/"))
print("DEMO-CLOSURE " + json.dumps(sorted(files)))
"""


def conftest_plugins() -> list[str]:
    """The root conftest.py's ``pytest_plugins``, read from its syntax tree."""
    tree = ast.parse(CONFTEST.read_text(encoding="utf-8"))
    found = [
        node.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        and [getattr(target, "id", None) for target in node.targets]
        == ["pytest_plugins"]
    ]
    assert len(found) == 1, "conftest.py assigns pytest_plugins once, at top level"
    plugins = ast.literal_eval(found[0])
    assert plugins and all(isinstance(name, str) for name in plugins), plugins
    return list(plugins)


def demo_imports() -> list[tuple[str, list[str]]]:
    """Every import statement in ``demo/**/*.py`` whose top package is a
    directory of the repository outside ``demo/``, as ``(module, names)``."""
    packages = {
        entry.name
        for entry in REPO_ROOT.iterdir()
        if entry.is_dir() and entry.name != "demo" and entry.name.isidentifier()
    }
    found: set[tuple[str, tuple[str, ...]]] = set()
    for path in sorted(DEMO.rglob("*.py")):
        if "node_modules" in path.relative_to(DEMO).parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] in packages:
                        found.add((alias.name, ()))
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                module = node.module or ""
                if module.split(".")[0] in packages:
                    found.add((module, tuple(alias.name for alias in node.names)))
    return [(module, list(names)) for module, names in sorted(found)]


@functools.lru_cache(maxsize=1)
def closure() -> tuple[str, ...]:
    """The repository files the demo suites' pytest session loads, core profile."""
    imports = [(name, []) for name in conftest_plugins()] + demo_imports()
    env = {
        **os.environ,
        "PYTHONPATH": str(REPO_ROOT),
        "APP_ENV": "test",
        "ENVIRONMENT": "test",
        "TESTING": "true",
    }
    result = subprocess.run(
        [sys.executable, "-B", "-c", CLOSURE, str(REPO_ROOT), json.dumps(imports)],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-4000:]
    lines = [
        line for line in result.stdout.splitlines() if line.startswith("DEMO-CLOSURE ")
    ]
    assert len(lines) == 1, result.stdout[-4000:] + result.stderr[-4000:]
    return tuple(json.loads(lines[0][len("DEMO-CLOSURE ") :]))


def glob_regex(pattern: str) -> re.Pattern[str]:
    """A filter glob as a regular expression: ``**`` any characters, ``*`` and
    ``?`` within one path segment. Syntax this does not model is refused."""
    if any(char in pattern for char in "{}[]!"):
        raise ValueError(f"the filter glob {pattern!r} uses syntax this does not model")
    parts = []
    index = 0
    while index < len(pattern):
        if pattern.startswith("**", index):
            parts.append(".*")
            index += 2
        elif pattern[index] == "*":
            parts.append("[^/]*")
            index += 1
        elif pattern[index] == "?":
            parts.append("[^/]")
            index += 1
        else:
            parts.append(re.escape(pattern[index]))
            index += 1
    return re.compile("".join(parts) + r"\Z")


def filters() -> dict[str, list[str]]:
    """The ``paths`` of the ``pull_request`` and ``push`` triggers, as written."""
    triggers = wg.triggers(wg.load(WORKFLOW))
    found = {event: triggers[event]["paths"] for event in ("pull_request", "push")}
    for event, globs in found.items():
        assert globs and all(isinstance(glob, str) for glob in globs), (event, globs)
    return found


def uncovered(files: tuple[str, ...], globs: list[str]) -> list[str]:
    patterns = [glob_regex(glob) for glob in globs]
    return [path for path in files if not any(p.match(path) for p in patterns)]


@pytest.mark.regression
def test_every_file_the_demo_suites_load_is_in_both_filters():
    files = tuple(path for path in closure() if not path.startswith(EXCLUDED))
    problems = []
    for event, globs in filters().items():
        missing = uncovered(files, globs)
        if missing:
            problems.append(
                f"{len(missing)} files the demo suites load match no glob of the"
                f" {event} filter, so a change to them would not run Demo Apps:"
                f" {missing[:10]}"
            )
    assert not problems, "\n".join(problems)


def test_the_pull_request_and_push_filters_are_the_same():
    found = filters()
    assert found["pull_request"] == found["push"]


def test_the_closure_holds_the_shoplab_seed_and_the_core_api_only():
    """Not vacuous: the import inside a function of the ShopLab generator's
    test is found, the seed brings ``backend/app/`` with it, and no module
    file is loaded."""
    files = closure()
    assert "backend/scripts/seed_shoplab.py" in files, (
        "the ShopLab generator's test imports the seed inside a function, and"
        f" the closure does not hold it: {files}"
    )
    assert "conftest.py" in files, files
    assert [path for path in files if path.startswith(EXCLUDED)], files
    assert not [path for path in files if path.startswith("modules/")]


def test_both_seeds_are_literal_entries_of_both_filters():
    for event, globs in filters().items():
        assert [seed for seed in SEEDS if seed not in globs] == [], event


@pytest.mark.parametrize(
    "glob,path,matches",
    [
        ("demo/**", "demo/shoplab/simulator/traffic.py", True),
        ("demo/**", "demonstration/x.py", False),
        ("backend/scripts/seed_shoplab.py", "backend/scripts/seed_shoplab.py", True),
        ("backend/scripts/seed_shoplab.py", "backend/scripts/seed_shoplab.pyc", False),
        ("backend/tests/*.py", "backend/tests/shard.py", True),
        ("backend/tests/*.py", "backend/tests/unit/shard.py", False),
    ],
)
def test_the_glob_matcher(glob, path, matches):
    assert bool(glob_regex(glob).match(path)) is matches


def test_the_glob_matcher_refuses_what_it_does_not_model():
    with pytest.raises(ValueError):
        glob_regex("backend/scripts/seed_{shoplab,streampulse}.py")
