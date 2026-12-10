"""What the flag relay may import, read from its source without importing it.

relay/controlvar_relay runs in an environment of its own: the pins in
relay/requirements.txt and the Python SDK built from sdk/python. So it may
import the standard library, the three packages that file pins, and the SDK's
evaluator (``controlvar.evaluator``), and nothing from ``backend`` or
``modules``, which that environment does not have. A scan of the source also
sees a module that no test imports. A call to ``__import__`` or
``importlib.import_module`` is refused outright, because the scan cannot tell
what it loads, and so is importing either by name or with ``import *`` from
``importlib`` or ``builtins``.

From the evaluator the relay uses only the names in its ``__all__``, read from
sdk/python/controlvar/evaluator.py: a name imported from it, and an attribute
of the module however it was imported. A name it keeps to itself may change
in any release of the SDK. ``import *`` from it and ``getattr`` on it are
refused, because the scan cannot tell which names they reach.

Reads files only, with the standard library and pytest: the relay leg of
sdk-unit-tests.yml runs it with nothing else installed.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path
from typing import FrozenSet, List, Set

import pytest

pytestmark = [pytest.mark.unit]

RELAY = Path(__file__).resolve().parents[1]
PACKAGE = RELAY / "controlvar_relay"
REQUIREMENTS = RELAY / "requirements.txt"
EVALUATOR_SOURCE = RELAY.parent / "sdk" / "python" / "controlvar" / "evaluator.py"

#: The packages relay/requirements.txt pins: the only third-party imports.
THIRD_PARTY = {"starlette", "uvicorn", "httpx"}
#: The one module of the Python SDK the relay may import.
EVALUATOR = "controlvar.evaluator"
#: Calls that import a module named at run time.
DYNAMIC = {"__import__", "import_module"}
#: Modules whose ``import *`` would bring one of those in under its own name.
STAR_HIDES = {"importlib", "builtins"}

_PIN = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*)==([0-9][A-Za-z0-9.+!-]*)")


def evaluator_names() -> FrozenSet[str]:
    """The evaluator's ``__all__``, as its source writes it."""
    tree = ast.parse(EVALUATOR_SOURCE.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "__all__"
            for target in node.targets
        ):
            return frozenset(ast.literal_eval(node.value))
    raise AssertionError(f"no __all__ in {EVALUATOR_SOURCE}")


PUBLIC = evaluator_names()


def _not_public(source: str, filename: str) -> List[str]:
    """Every use in *source* of an evaluator name outside its ``__all__``."""
    tree = ast.parse(source, filename)
    modules: Set[str] = set()
    packages: Set[str] = set()
    problems: List[str] = []
    for node in ast.walk(tree):
        where = f"{filename}:{getattr(node, 'lineno', 0)}"
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == EVALUATOR:
                    if alias.asname:
                        modules.add(alias.asname)
                    else:
                        packages.add("controlvar")
        elif isinstance(node, ast.ImportFrom) and node.module == "controlvar":
            for alias in node.names:
                if alias.name == "evaluator":
                    modules.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module == EVALUATOR:
            for alias in node.names:
                if alias.name not in PUBLIC:
                    problems.append(f"{where}: from {EVALUATOR} import {alias.name}")
    for node in ast.walk(tree):
        where = f"{filename}:{getattr(node, 'lineno', 0)}"
        if isinstance(node, ast.Attribute):
            base = node.value
            on_module = isinstance(base, ast.Name) and base.id in modules
            on_package = (
                isinstance(base, ast.Attribute)
                and base.attr == "evaluator"
                and isinstance(base.value, ast.Name)
                and base.value.id in packages
            )
            if (on_module or on_package) and node.attr not in PUBLIC:
                problems.append(f"{where}: {EVALUATOR}.{node.attr}")
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "getattr"
            and node.args
            and isinstance(node.args[0], ast.Name)
            and node.args[0].id in modules
        ):
            problems.append(f"{where}: getattr on {EVALUATOR}")
    return problems


def _allowed(module: str) -> bool:
    top = module.split(".", 1)[0]
    if top == "controlvar":
        return module == EVALUATOR
    return (
        top == "controlvar_relay"
        or top in THIRD_PARTY
        or top in sys.stdlib_module_names
    )


def outside_the_boundary(source: str, filename: str = "<planted>") -> List[str]:
    """Every import in *source* the relay may not make, as ``file:line: what``."""
    problems: List[str] = []
    for node in ast.walk(ast.parse(source, filename)):
        where = f"{filename}:{getattr(node, 'lineno', 0)}"
        if isinstance(node, ast.Import):
            for alias in node.names:
                if not _allowed(alias.name):
                    problems.append(f"{where}: import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                continue  # relative, so inside controlvar_relay
            module = node.module or ""
            for alias in node.names:
                if alias.name in DYNAMIC or (
                    alias.name == "*" and module in STAR_HIDES
                ):
                    problems.append(
                        f"{where}: from {module} import {alias.name}"
                        " imports what the scan cannot see"
                    )
            if module == "controlvar":
                for alias in node.names:
                    if alias.name != "evaluator":
                        problems.append(f"{where}: from controlvar import {alias.name}")
            elif not _allowed(module):
                problems.append(f"{where}: from {module} import ...")
        elif isinstance(node, ast.Call):
            func = node.func
            name = (
                func.id
                if isinstance(func, ast.Name)
                else func.attr
                if isinstance(func, ast.Attribute)
                else ""
            )
            if name in DYNAMIC:
                problems.append(
                    f"{where}: {name}(...) imports what the scan cannot see"
                )
    return problems + _not_public(source, filename)


def relay_sources() -> List[Path]:
    return sorted(PACKAGE.rglob("*.py"))


def test_the_scan_reads_the_relay_package():
    names = [path.relative_to(RELAY).as_posix() for path in relay_sources()]
    assert "controlvar_relay/__init__.py" in names, names


def test_the_relay_imports_only_what_its_environment_has():
    problems: List[str] = []
    for path in relay_sources():
        problems += outside_the_boundary(
            path.read_text(encoding="utf-8"), path.relative_to(RELAY).as_posix()
        )
    assert not problems, problems


@pytest.mark.parametrize(
    "source",
    [
        "import backend.app.main",
        "from backend.app.core import config",
        "import modules",
        "from modules.backend.app import register",
        "import controlvar",
        "import controlvar.local",
        "from controlvar import local",
        "from controlvar import evaluator, client",
        "from controlvar import *",
        "from controlvar.client import Client",
        "import fastapi",
        "from sqlalchemy import select",
        "import importlib\nimportlib.import_module('backend.app')",
        "from importlib import import_module\nimport_module('modules')",
        "from importlib import import_module as load\nload('backend.app.main')",
        "from importlib import __import__ as load\nload('modules')",
        "from builtins import __import__ as load",
        "from importlib import *",
        "from builtins import *",
        "__import__('backend')",
        "from controlvar.evaluator import _valid_flag",
        "from controlvar.evaluator import DEFER, _valid_group as group",
        "from controlvar.evaluator import *",
        "import controlvar.evaluator as e\ne._valid_flag({})",
        "from controlvar import evaluator\nevaluator._valid_group({}, 0)",
        "from controlvar import evaluator as ev\nev._MAX_DEPTH",
        "import controlvar.evaluator\ncontrolvar.evaluator._WHITESPACE",
        "import controlvar.evaluator as e\ngetattr(e, 'index_ruleset')",
    ],
)
def test_a_planted_import_outside_the_boundary_is_refused(source):
    assert outside_the_boundary(source), source


@pytest.mark.parametrize(
    "source",
    [
        "from __future__ import annotations",
        "import json, hashlib, os.path",
        "import httpx",
        "import uvicorn",
        "from starlette.applications import Starlette",
        "import controlvar.evaluator",
        "from controlvar import evaluator",
        "from controlvar.evaluator import DEFER",
        "from controlvar.evaluator import index_ruleset as index_schema_1",
        "import controlvar.evaluator as e\ne.evaluate_group",
        "import controlvar.evaluator\ncontrolvar.evaluator.in_rollout",
        "from . import settings",
        "from controlvar_relay import settings",
    ],
)
def test_the_boundary_allows_these(source):
    assert outside_the_boundary(source) == []


def test_the_evaluators_public_names_are_read_from_its_source():
    assert {"DEFER", "index_ruleset", "evaluate_group", "in_rollout"} <= PUBLIC
    assert not any(name.startswith("_") for name in PUBLIC)
    source = EVALUATOR_SOURCE.read_text(encoding="utf-8")
    assert "def _valid_flag(" in source and "_valid_flag" not in PUBLIC


def test_the_requirements_pin_exactly_the_packages_the_relay_may_import():
    pins = {}
    for raw in REQUIREMENTS.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        match = _PIN.fullmatch(line)
        assert match, f"not a plain name==version pin: {raw!r}"
        pins[match.group(1).lower()] = match.group(2)
    assert set(pins) == THIRD_PARTY, sorted(pins)
