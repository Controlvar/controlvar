"""A mean metric's per-user values are read in one place (#2214).

A revenue, count, duration or custom metric is analysed on each assigned
user's value. ``mean_arms.prepare_mean_arms`` reads those values, and each
statistic on them takes only the ``PreparedMeanArms`` it returns, raising
``TypeError`` for anything else. That ``TypeError`` is the real gate; this
scan holds the known ways of reaching the values outside it.

It reads the AST of every ``*.py`` file under ``backend/app`` and
``backend/scripts`` (this file) and under ``modules/backend/app`` (the twin in
``modules/backend/tests/smoke``, which imports this scanner and holds that
tree's entries). The files are found by walking the filesystem, never by
asking git, so a copy with no ``.git`` scans the same files; each copy fails
when a root holds no file, and this one fails when ``modules/backend/app`` is
present without the twin, or the twin without it.

Each site is reported as
``per-user values built outside prepare_mean_arms: <file>:<line> (<rule>
<name>)``, one line per site (a string's line is the one it starts on), unless
an entry below admits it:

* (a) a name in ``NAMES``: the readers of per-user values, what builds or
  holds them, the test constructor and the statistics' own helpers. A site is
  a reference to it as a name or an attribute, a def or class of that name, an
  import of it, an ``as`` alias, a parameter or keyword argument of that
  name, or a string equal to it (as ``getattr`` takes it).
* (b) ``Event.value``: ``Event`` is the model imported from
  ``backend.app.models.event`` (or the package), by an absolute or a
  relative import, or reached through its module, and any name bound to it
  (an ``as`` import, ``E = Event``, ``aliased(Event)``) or to its table
  (``Event.__table__``); the table's column as ``.c.value``,
  ``.columns.value`` or ``.c["value"]``;
  ``getattr(Event, "value")``; and ``column()`` or ``literal_column()`` with a
  string naming ``value`` as a word.
* (c) a string, or an f-string read with one identifier character for each
  placeholder, matching ``SQL_AGGREGATE_OF_VALUE``. Docstrings are not SQL
  and are not read.
* (d) outside ``mean_arms.py``, ``PreparedMeanArms`` named other than in an
  annotation (a string annotation included), as ``isinstance``'s second
  argument, or in a plain import from ``mean_arms``: the arms are built only
  where the values are read. In ``backend/app`` and ``modules/backend/app``,
  also ``dataclasses.replace`` or a ``replace`` imported from ``dataclasses``:
  the arms are copied with changed fields only in ``mean_arms.py``.

What admits a site:

* ``HOMES``: each name's one definition, ``<path>::<qualname>``. That def is
  not a site; a def or class of the name anywhere else is.
* ``ALLOWED``: ``<path>::<qualname>`` of the innermost def or class holding
  the site (a class body is its class) -> the ``(rule, name)`` pairs admitted
  there. ``<path>::*`` is the whole file, for ``mean_arms.py`` alone, and it
  never admits the test constructor or the statistics' own helpers: the test
  constructor is for tests and the fixture script, and the statistics' own
  helpers are called only from their modules. Rule (d) has no entries.
* An import of a name is admitted only when it has no ``as``, comes from the
  name's home module, and its file holds an entry admitting that name. An
  ``as`` alias is always a site.

``test_no_unclassified_site`` fails on any site no entry admits;
``test_no_stale_entry`` fails on an entry, or a pair in it, that admits
nothing, or that names a function no longer there. They are separate so that
a tree which lacks some entries' functions can still run the first alone.

``CHECKED`` lists each statistic that takes the arms: before anything else
reads its parameter, it runs ``if not isinstance(<param>, PreparedMeanArms):
raise TypeError(...)``. Every function with a parameter whose annotation names
``PreparedMeanArms`` is listed there.

What the scan misses:

* attribute names built at runtime;
* raw SQL text that selects ``value`` and is summed in Python;
* an Event row's ``.value`` read in Python after the query;
* ``percentile_cont(p) WITHIN GROUP (ORDER BY value)``: rule (c) reads only
  the argument form;
* a wrong formula applied to correctly prepared arms;
* ``backend/lambda``, ``modules/lambda`` and the root ``scripts/``;
* the frontend.
"""

from __future__ import annotations

import ast
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import (
    Dict,
    FrozenSet,
    Iterator,
    List,
    Mapping,
    NamedTuple,
    Optional,
    Set,
    Tuple,
)

import pytest

pytestmark = [pytest.mark.smoke]

REPO_ROOT = Path(__file__).resolve().parents[3]
ROOTS = ("backend/app", "backend/scripts")
#: The modules' tree and its twin scan: both present or both absent.
MODULES_APP = REPO_ROOT.joinpath("modules", "backend", "app")
TWIN = REPO_ROOT.joinpath(
    "modules", "backend", "tests", "smoke", "test_mean_pipeline_one_builder_modules.py"
)

MESSAGE = "per-user values built outside prepare_mean_arms"

ARMS = "PreparedMeanArms"
ARMS_HOME = "backend/app/services/mean_arms.py"
ARMS_MODULE = "backend.app.services.mean_arms"
#: Where ``dataclasses.replace`` is a site (rule d).
APP_TREES = ("backend/app/", "modules/backend/app/")

#: Rule (c).
SQL_AGGREGATE_OF_VALUE = re.compile(
    r"(?i)\b(sum|avg|percentile_cont)\s*\(\s*[\w.]{0,40}value\b"
)
#: A ``column()`` or ``literal_column()`` string naming ``value`` (rule b).
VALUE_WORD = re.compile(r"\bvalue\b")
#: ``PreparedMeanArms`` in a string (annotation).
ARMS_WORD = re.compile(rf"\b{ARMS}\b")
#: ``Event`` as a dotted path (rule b).
EVENT_PATHS = frozenset({"backend.app.models.event.Event", "backend.app.models.Event"})
EVENT_STAR_MODULES = frozenset({"backend.app.models.event", "backend.app.models"})

A, B, C, D = "a", "b", "c", "d"
EVENT_VALUE = (B, "Event.value")

_S = "backend/app/services/"
_AS = _S + "analysis_service.py::"
_BS = _S + "bayesian_service.py::"
_EM = _S + "event_matching.py::"
_RB = _S + "results_batch.py::"
_SQ = _S + "sequential_testing_service.py::"

#: Each name's one definition (rule a).
HOMES: Dict[str, str] = {
    "per_user_mean_metric_result": _S
    + "sufficient_stats_analysis.py::per_user_mean_metric_result",
    "value_totals": _AS + "AnalysisService.value_totals",
    "event_counts": _AS + "AnalysisService.event_counts",
    "_member_values": _S + "mean_arms.py::_member_values",
    "_value_map": _S + "mean_arms.py::_value_map",
    "windowed_users": _EM + "windowed_users",
    "apply_winsorization": _S + "cuped_service.py::CupedService.apply_winsorization",
    "metric_rows": _RB + "metric_rows",
    "EventRows": _RB + "EventRows",
    "_value_total": _RB + "_value_total",
    # The test constructor: for tests and the fixture script.
    "prepared_for_tests": _S + "mean_arms.py::prepared_for_tests",
    # The statistics' own helpers, called only from their modules.
    "_mean_msprt": _SQ + "_mean_msprt",
    "_mean_posteriors": _BS + "_mean_posteriors",
    "_analyze_mean_sums": _BS + "_analyze_mean_sums",
}
NAMES = frozenset(HOMES)
#: Never admitted by a whole-file entry.
NOT_WHOLE_FILE = frozenset(
    {"prepared_for_tests", "_mean_msprt", "_mean_posteriors", "_analyze_mean_sums"}
)
#: The statistics' own helpers: an entry admits one only in its home's file.
OWN_MODULE_ONLY = frozenset({"_mean_msprt", "_mean_posteriors", "_analyze_mean_sums"})

Pairs = FrozenSet[Tuple[str, str]]


def _a(*names: str) -> Pairs:
    return frozenset((A, name) for name in names)


#: ``<path>::<qualname>`` (or ``<path>::*``) -> the pairs admitted there.
ALLOWED: Dict[str, Pairs] = {
    # The one reader of per-user values.
    _S + "mean_arms.py::*": _a(
        "event_counts", "value_totals", "windowed_users", "_member_values", "_value_map"
    )
    | {EVENT_VALUE},
    _AS + "AnalysisService._per_user_mean_result": _a("per_user_mean_metric_result"),
    _AS + "AnalysisService.event_counts": _a("windowed_users"),
    _AS + "AnalysisService.value_totals": _a("windowed_users") | {EVENT_VALUE},
    _EM + "windowed_users": frozenset({EVENT_VALUE}),
    # Each user's history for CUPED, before assignment: not the metric's
    # values, which mean_arms reads.
    _EM + "covariate_history": frozenset({EVENT_VALUE}),
    _EM + "_windowed_converters": _a("windowed_users"),
    _EM + "converter_pairs_any": _a("windowed_users"),
    # The batched export reads the same rows for a group of experiments.
    _RB + "GroupReads": _a("EventRows"),
    _RB + "_value_total": frozenset({EVENT_VALUE}),
    _RB + "metric_rows": _a("_value_total"),
    _RB + "legacy_rows": _a("_value_total"),
    _RB + "load_rows": _a("EventRows", "metric_rows"),
    _RB + "_compute_group": _a("EventRows"),
    _RB + "_BatchedAnalysisService.event_counts": _a("event_counts"),
    _RB + "_BatchedAnalysisService.value_totals": _a("value_totals"),
    _S + "segment_results.py::_metric_result": _a("per_user_mean_metric_result"),
    _SQ + "SequentialTestingService.run_mean_sequential_analysis": _a("_mean_msprt"),
    _SQ + "SequentialTestingService.compare_mean_arms": _a("_mean_msprt"),
    _SQ + "SequentialTestingService.compare_conversion_arms": _a("_mean_msprt"),
    _BS + "_analyze_mean_sums": _a("_mean_posteriors"),
    _BS + "BayesianService.analyze_means": _a("_analyze_mean_sums"),
    # A ratio metric's own per-user totals (#2599), its numerator's and its
    # denominator's, which ratio_analysis takes as PreparedRatioArms: a
    # ratio is never analysed as a mean, and no mean's values are read here.
    _S + "ratio_arms.py::user_totals": _a("windowed_users") | {EVENT_VALUE},
    # The interval fixtures are computed from values in hand.
    "backend/scripts/generate_results_interval_fixtures.py::_mean": _a(
        "per_user_mean_metric_result", "prepared_for_tests"
    ),
}

#: Each statistic that takes the arms -> (its parameter, whether None is also
#: taken).
CHECKED: Dict[str, Tuple[str, bool]] = {
    _S + "sufficient_stats_analysis.py::per_user_mean_metric_result": (
        "prepared",
        False,
    ),
    _SQ + "SequentialTestingService.run_mean_sequential_analysis": ("prepared", True),
    _SQ + "SequentialTestingService.compare_mean_arms": ("prepared", False),
    _BS + "BayesianService.analyze_means": ("prepared", False),
    _S + "mean_arms.py::control_mean_and_std_dev": ("prepared", False),
    _S + "guardrail_check.py::check_mean_arms": ("prepared", False),
    _S + "mean_arms.py::welch_arms": ("prepared", False),
    _S + "mean_arms.py::cuped_mean_metric_result": ("prepared", False),
}

#: What the scan sees at this base with no entry at all: sites per rule, and
#: ``PreparedMeanArms`` named in an admitted form outside ``mean_arms.py``
#: (``"forms"``: five imports, five annotations, five ``isinstance``).
#: Rule (b)'s eighth site is the daily series' read in ``mean_arms.py``, its
#: ninth CUPED's history (``event_matching.covariate_history``); rule (a)'s
#: last four are ``_value_map``'s definition and its three callers. #2599
#: added 2 to rule (a) and 2 to rule (b): ``ratio_arms``' import and call of
#: ``windowed_users``, and the value bound and the sum of a ratio's ``sum``
#: side in ``ratio_arms.user_totals``.
RAW_COUNTS = {A: 53, B: 11, C: 0, D: 0, "forms": 15}


class Site(NamedTuple):
    path: str
    line: int
    rule: str
    name: str
    #: The innermost def or class holding the site ("" at module level); a
    #: def or class of the name is its own scope.
    scope: str
    #: "def", "import", "ref", or "form" (``PreparedMeanArms`` in an admitted
    #: form, never a site).
    kind: str
    #: An import's module.
    module: str = ""
    #: An import with ``as``.
    alias: bool = False

    def __str__(self) -> str:
        return f"{MESSAGE}: {self.path}:{self.line} ({self.rule} {self.name})"


class Scan(NamedTuple):
    #: Files read per root.
    files: Dict[str, int]
    sites: Tuple[Site, ...]
    #: Each file's def and class qualnames.
    functions: Dict[str, FrozenSet[str]]


# ---------------------------------------------------------------------------
# Reading a file
# ---------------------------------------------------------------------------


def _scoped(tree: ast.AST) -> Iterator[Tuple[ast.AST, str]]:
    """Every node, with the qualname of the innermost def or class holding it;
    a def or class comes with its own."""
    stack: List[Tuple[ast.AST, str]] = [(tree, "")]
    while stack:
        node, scope = stack.pop()
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                own = f"{scope}.{child.name}" if scope else child.name
                yield child, own
                stack.append((child, own))
            else:
                yield child, scope
                stack.append((child, scope))


def _definitions(tree: ast.AST) -> Dict[str, ast.AST]:
    return {
        scope: node
        for node, scope in _scoped(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }


def _docstrings(tree: ast.AST) -> Set[int]:
    found = set()
    for node in ast.walk(tree):
        if isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            first = node.body[0] if node.body else None
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                found.add(id(first.value))
    return found


def _callee(call: ast.Call) -> str:
    return getattr(call.func, "attr", getattr(call.func, "id", ""))


def _str(node: ast.AST) -> Optional[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _module_of(key: str) -> str:
    return key.split("::", 1)[0].removesuffix(".py").replace("/", ".")


def _imported_module(path: str, node: ast.ImportFrom) -> Optional[str]:
    """The absolute module ``node`` imports from, read as the file at ``path``
    (a relative import is resolved against the file's package)."""
    if not node.level:
        return node.module
    package = path.removesuffix(".py").split("/")[:-1]
    if node.level - 1 > len(package):
        return None
    base = package[: len(package) - (node.level - 1)]
    return ".".join([*base, node.module] if node.module else base) or None


class _Events:
    """What one file binds to ``Event`` and to its table (rule b)."""

    def __init__(self, tree: ast.AST, path: str) -> None:
        self.names: Set[str] = set()
        self.tables: Set[str] = set()
        self.modules: Dict[str, str] = {}
        for node in ast.walk(tree):
            module = (
                _imported_module(path, node)
                if isinstance(node, ast.ImportFrom)
                else None
            )
            if module:
                for alias in node.names:
                    full = f"{module}.{alias.name}"
                    bound = alias.asname or alias.name
                    if full in EVENT_PATHS:
                        self.names.add(bound)
                    elif alias.name == "*" and module in EVENT_STAR_MODULES:
                        self.names.add("Event")
                    else:
                        self.modules[bound] = full
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.asname:
                        self.modules[alias.asname] = alias.name
                    else:
                        root = alias.name.split(".")[0]
                        self.modules[root] = root
        bindings = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
                bindings.append((targets, node.value))
            elif (
                isinstance(node, ast.AnnAssign)
                and node.value is not None
                and isinstance(node.target, ast.Name)
            ):
                bindings.append(([node.target.id], node.value))
            elif isinstance(node, ast.NamedExpr):
                bindings.append(([node.target.id], node.value))
        changed = True
        while changed:
            changed = False
            for targets, value in bindings:
                for into, test in (
                    (self.names, self.is_event),
                    (self.tables, self.is_table),
                ):
                    new = set(targets) - into
                    if new and test(value):
                        into.update(new)
                        changed = True

    def _dotted(self, node: ast.AST) -> Optional[str]:
        parts = []
        while isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        if isinstance(node, ast.Name) and node.id in self.modules:
            return ".".join([self.modules[node.id], *reversed(parts)])
        return None

    def is_event(self, node: ast.AST) -> bool:
        if isinstance(node, ast.Name):
            return node.id in self.names
        if isinstance(node, ast.Attribute):
            return self._dotted(node) in EVENT_PATHS
        if isinstance(node, ast.Call) and _callee(node) == "aliased" and node.args:
            return self.is_event(node.args[0])
        return False

    def is_table(self, node: ast.AST) -> bool:
        if isinstance(node, ast.Name):
            return node.id in self.tables
        return (
            isinstance(node, ast.Attribute)
            and node.attr == "__table__"
            and self.is_event(node.value)
        )

    def is_columns(self, node: ast.AST) -> bool:
        return (
            isinstance(node, ast.Attribute)
            and node.attr in ("c", "columns")
            and self.is_table(node.value)
        )

    def reads_value(self, node: ast.AST) -> bool:
        if isinstance(node, ast.Attribute) and node.attr == "value":
            return self.is_event(node.value) or self.is_columns(node.value)
        if isinstance(node, ast.Subscript):
            return self.is_columns(node.value) and _str(node.slice) == "value"
        if isinstance(node, ast.Call) and node.args:
            name = _callee(node)
            if name in ("column", "literal_column"):
                text = _str(node.args[0])
                return text is not None and bool(VALUE_WORD.search(text))
            if name == "getattr" and len(node.args) >= 2:
                return self.is_event(node.args[0]) and _str(node.args[1]) == "value"
        return False


def _arms_admitted(tree: ast.AST) -> Set[int]:
    """The nodes where ``PreparedMeanArms`` may be named (rule d): every node of
    an annotation, and ``isinstance``'s second argument."""
    admitted: Set[int] = set()
    for node in ast.walk(tree):
        annotations: List[Optional[ast.AST]] = []
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            for arg in (
                *args.posonlyargs,
                *args.args,
                *args.kwonlyargs,
                args.vararg,
                args.kwarg,
            ):
                if arg is not None:
                    annotations.append(arg.annotation)
            annotations.append(node.returns)
        elif isinstance(node, ast.AnnAssign):
            annotations.append(node.annotation)
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "isinstance"
            and len(node.args) == 2
        ):
            second = node.args[1]
            for n in second.elts if isinstance(second, ast.Tuple) else [second]:
                if _names_arms(n):
                    admitted.add(id(n))
        for annotation in annotations:
            if annotation is not None:
                admitted.update(id(n) for n in ast.walk(annotation))
    return admitted


def _names_arms(node: ast.AST) -> bool:
    return (isinstance(node, ast.Name) and node.id == ARMS) or (
        isinstance(node, ast.Attribute) and node.attr == ARMS
    )


def sites_in(path: str, source: str) -> List[Site]:
    """Every site of ``source``, read as the file at ``path``, with no entry
    applied."""
    tree = ast.parse(source)
    scoped = list(_scoped(tree))
    docstrings = _docstrings(tree)
    events = _Events(tree, path)
    in_fstrings = {
        id(part)
        for node in ast.walk(tree)
        if isinstance(node, ast.JoinedStr)
        for part in ast.walk(node)
        if part is not node
    }
    not_sql = in_fstrings | docstrings
    arms_rule = path != ARMS_HOME
    replace_rule = arms_rule and path.startswith(APP_TREES)
    arms_ok = _arms_admitted(tree) if arms_rule else set()
    dataclass_modules = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
        if alias.name == "dataclasses"
    }
    replace_names: Set[str] = set()
    found: List[Site] = []

    def site(line: int, rule: str, name: str, scope: str, kind: str = "ref", **kw):
        found.append(Site(path, line, rule, name, scope, kind, **kw))

    def arms(line: int, scope: str, admitted: bool) -> None:
        if arms_rule:
            site(line, D, ARMS, scope, "form" if admitted else "ref")

    for node, scope in scoped:
        # (a), and the names of rule (d).
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.name in NAMES:
                site(node.lineno, A, node.name, scope, "def")
            if node.name == ARMS:
                arms(node.lineno, scope, False)
        elif isinstance(node, ast.Name):
            if node.id in NAMES:
                site(node.lineno, A, node.id, scope)
            if node.id == ARMS:
                arms(node.lineno, scope, id(node) in arms_ok)
        elif isinstance(node, ast.Attribute):
            if node.attr in NAMES:
                site(node.lineno, A, node.attr, scope)
            if node.attr == ARMS:
                arms(node.lineno, scope, id(node) in arms_ok)
            if (
                replace_rule
                and node.attr == "replace"
                and isinstance(node.value, ast.Name)
                and node.value.id in dataclass_modules
            ):
                site(node.lineno, D, "replace", scope)
        elif isinstance(node, ast.arg):
            if node.arg in NAMES:
                site(node.lineno, A, node.arg, scope)
            if node.arg == ARMS:
                arms(node.lineno, scope, False)
        elif isinstance(node, ast.keyword) and node.arg in NAMES:
            site(node.lineno, A, node.arg, scope)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            for name in node.names:
                if name in NAMES:
                    site(node.lineno, A, name, scope)
        elif isinstance(node, ast.ImportFrom):
            module = "." * node.level + (node.module or "")
            for alias in node.names:
                for name in {alias.name, alias.asname} & NAMES:
                    site(
                        alias.lineno,
                        A,
                        name,
                        scope,
                        "import",
                        module=module,
                        alias=alias.asname is not None,
                    )
                if ARMS in (alias.name, alias.asname):
                    plain = (
                        module == ARMS_MODULE
                        and alias.name == ARMS
                        and alias.asname is None
                    )
                    arms(alias.lineno, scope, plain)
                if replace_rule and module == "dataclasses" and alias.name == "replace":
                    site(alias.lineno, D, "replace", scope)
                    replace_names.add(alias.asname or alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                named = set(alias.name.split(".")) | {alias.asname}
                for name in named & NAMES:
                    site(alias.lineno, A, name, scope, "import", alias=True)
                if ARMS in named:
                    arms(alias.lineno, scope, False)
        text = _str(node)
        if text is not None and id(node) not in in_fstrings:
            if text in NAMES:
                site(node.lineno, A, text, scope)
            if id(node) in arms_ok and ARMS_WORD.search(text):
                arms(node.lineno, scope, True)
            elif text == ARMS:
                arms(node.lineno, scope, False)
        # (b)
        if events.reads_value(node):
            site(node.lineno, *EVENT_VALUE, scope)
        # (c)
        sql = None
        if isinstance(node, ast.JoinedStr) and id(node) not in in_fstrings:
            sql = "".join(
                part.value if isinstance(part, ast.Constant) else "x"
                for part in node.values
            )
        elif text is not None and id(node) not in not_sql:
            sql = text
        if sql is not None:
            for match in SQL_AGGREGATE_OF_VALUE.finditer(sql):
                site(node.lineno, C, match.group(1).lower(), scope)
    if replace_names:
        for node, scope in scoped:
            if (
                isinstance(node, ast.Name)
                and node.id in replace_names
                and isinstance(node.ctx, ast.Load)
            ):
                site(node.lineno, D, "replace", scope)
    return sorted(found)


def python_files(root: Path) -> List[Path]:
    """Every ``*.py`` file under ``root``, by walking the filesystem."""
    found = []
    for directory, subdirectories, files in os.walk(root):
        subdirectories.sort()
        found.extend(Path(directory) / f for f in sorted(files) if f.endswith(".py"))
    return found


@lru_cache(maxsize=None)
def scan_tree(repo_root: Path, roots: Tuple[str, ...]) -> Scan:
    """Every site under ``roots`` (paths relative to ``repo_root``)."""
    files: Dict[str, int] = {}
    sites: List[Site] = []
    functions: Dict[str, FrozenSet[str]] = {}
    for root in roots:
        paths = python_files(repo_root / root)
        files[root] = len(paths)
        for path in paths:
            display = path.relative_to(repo_root).as_posix()
            source = path.read_text(encoding="utf-8")
            sites.extend(sites_in(display, source))
            functions[display] = frozenset(_definitions(ast.parse(source)))
    return Scan(files, tuple(sorted(sites)), functions)


# ---------------------------------------------------------------------------
# Applying the entries
# ---------------------------------------------------------------------------


def _entry_admits(
    key: str, pair: Tuple[str, str], allowed: Mapping[str, Pairs]
) -> bool:
    if key.endswith("::*") and pair[1] in NOT_WHOLE_FILE:
        return False
    return pair in allowed.get(key, ())


def admitted_by(
    site: Site, homes: Mapping[str, str], allowed: Mapping[str, Pairs]
) -> Optional[str]:
    """``"form"`` (``PreparedMeanArms`` in an admitted form), ``"home"``,
    ``"import"``, the ``ALLOWED`` key that admits the site, or None for a site
    no entry admits."""
    pair = (site.rule, site.name)
    if site.kind == "form":
        return "form"
    if site.rule == D:
        return None
    if site.kind == "import":
        home = homes.get(site.name)
        if site.alias or home is None or site.module != _module_of(home):
            return None
        holds = any(
            key.split("::", 1)[0] == site.path and _entry_admits(key, pair, allowed)
            for key in allowed
        )
        return "import" if holds else None
    key = f"{site.path}::{site.scope}"
    if site.kind == "def" and homes.get(site.name) == key:
        return "home"
    for candidate in (key, f"{site.path}::*"):
        if _entry_admits(candidate, pair, allowed):
            return candidate
    return None


def unclassified(
    sites, homes: Mapping[str, str], allowed: Mapping[str, Pairs]
) -> List[str]:
    return [str(s) for s in sites if admitted_by(s, homes, allowed) is None]


def stale_homes(sites, homes: Mapping[str, str]) -> List[str]:
    defined = {
        s.name for s in sites if s.kind == "def" and admitted_by(s, homes, {}) == "home"
    }
    return [
        f"HOMES[{name!r}] = {key!r} defines nothing"
        for name, key in sorted(homes.items())
        if name not in defined
    ]


def stale_allowed(
    scan: Scan, homes: Mapping[str, str], allowed: Mapping[str, Pairs]
) -> List[str]:
    used: Dict[str, Set[Tuple[str, str]]] = {}
    for s in scan.sites:
        by = admitted_by(s, homes, allowed)
        if by not in (None, "form", "home", "import"):
            used.setdefault(by, set()).add((s.rule, s.name))
    problems = []
    for key, pairs in sorted(allowed.items()):
        path, qualname = key.split("::", 1)
        if path not in scan.functions:
            problems.append(f"ALLOWED[{key!r}]: no such file is scanned")
        elif qualname != "*" and qualname not in scan.functions[path]:
            problems.append(f"ALLOWED[{key!r}]: no such function")
        else:
            for pair in sorted(pairs - used.get(key, set())):
                problems.append(f"ALLOWED[{key!r}] admits nothing for {pair}")
    return problems


def table_shape(allowed: Mapping[str, Pairs], roots: Tuple[str, ...]) -> List[str]:
    """What an ``ALLOWED`` table may hold: listed names, Event.value or rule
    (c); no rule (d); ``*`` only for ``mean_arms.py``, and never for the test
    constructor or the statistics' own helpers; a statistic's own helper only
    in its home's file; keys under ``roots``."""
    problems = []
    for key, pairs in sorted(allowed.items()):
        path, qualname = key.split("::", 1)
        if not path.startswith(tuple(f"{root}/" for root in roots)):
            problems.append(f"{key}: not under {roots}")
        if qualname == "*" and path != ARMS_HOME:
            problems.append(f"{key}: a whole file is admitted only for {ARMS_HOME}")
        for rule, name in sorted(pairs):
            ok = (
                (rule == A and name in NAMES)
                or (rule, name) == EVENT_VALUE
                or (rule == C and name in ("sum", "avg", "percentile_cont"))
            )
            if not ok:
                problems.append(f"{key}: ({rule}, {name}) is not an admissible pair")
            if qualname == "*" and name in NOT_WHOLE_FILE:
                problems.append(f"{key}: {name} is never admitted by a whole file")
            if name in OWN_MODULE_ONLY:
                home = HOMES[name].split("::", 1)[0]
                if path != home:
                    problems.append(f"{key}: {name} is admitted only in {home}")
    return problems


# ---------------------------------------------------------------------------
# The statistics that take the arms
# ---------------------------------------------------------------------------


def _not_isinstance(node: ast.AST, param: str) -> bool:
    if not (isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not)):
        return False
    call = node.operand
    return (
        isinstance(call, ast.Call)
        and isinstance(call.func, ast.Name)
        and call.func.id == "isinstance"
        and len(call.args) == 2
        and isinstance(call.args[0], ast.Name)
        and call.args[0].id == param
        and _names_arms(call.args[1])
    )


def _is_not_none(node: ast.AST, param: str) -> bool:
    return (
        isinstance(node, ast.Compare)
        and isinstance(node.left, ast.Name)
        and node.left.id == param
        and len(node.ops) == 1
        and isinstance(node.ops[0], ast.IsNot)
        and isinstance(node.comparators[0], ast.Constant)
        and node.comparators[0].value is None
    )


def _raises_type_error(statement: ast.AST) -> bool:
    if not isinstance(statement, ast.Raise):
        return False
    exc = statement.exc.func if isinstance(statement.exc, ast.Call) else statement.exc
    return isinstance(exc, ast.Name) and exc.id == "TypeError"


def refuses_other_types(function: ast.AST, param: str, none_taken: bool) -> bool:
    """Whether the first statement of ``function`` that names ``param`` is
    ``if not isinstance(param, PreparedMeanArms): raise TypeError(...)`` (or,
    when None is also taken, ``if param is not None and not isinstance(...)``).
    """
    for statement in function.body:
        if not any(
            isinstance(n, ast.Name) and n.id == param for n in ast.walk(statement)
        ):
            continue
        if not isinstance(statement, ast.If) or statement.orelse:
            return False
        if not (statement.body and _raises_type_error(statement.body[0])):
            return False
        test = statement.test
        if _not_isinstance(test, param):
            return True
        return (
            none_taken
            and isinstance(test, ast.BoolOp)
            and isinstance(test.op, ast.And)
            and len(test.values) == 2
            and _is_not_none(test.values[0], param)
            and _not_isinstance(test.values[1], param)
        )
    return False


def _annotation_names_arms(annotation: Optional[ast.AST]) -> bool:
    if annotation is None:
        return False
    for node in ast.walk(annotation):
        text = _str(node)
        if _names_arms(node) or (text is not None and ARMS_WORD.search(text)):
            return True
    return False


def arms_parameters(repo_root: Path, roots: Tuple[str, ...]) -> Set[str]:
    """``<path>::<qualname>`` of every function with a parameter whose
    annotation names ``PreparedMeanArms``."""
    found = set()
    for root in roots:
        for path in python_files(repo_root / root):
            display = path.relative_to(repo_root).as_posix()
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for qualname, node in _definitions(tree).items():
                if isinstance(node, ast.ClassDef):
                    continue
                args = node.args
                params = (
                    *args.posonlyargs,
                    *args.args,
                    *args.kwonlyargs,
                    args.vararg,
                    args.kwarg,
                )
                if any(
                    p is not None and _annotation_names_arms(p.annotation)
                    for p in params
                ):
                    found.add(f"{display}::{qualname}")
    return found


def unrefused(repo_root: Path, checked: Mapping[str, Tuple[str, bool]]) -> List[str]:
    problems = []
    for key, (param, none_taken) in sorted(checked.items()):
        path, qualname = key.split("::", 1)
        file = repo_root / path
        if not file.is_file():
            problems.append(f"{key}: no such file")
            continue
        node = _definitions(ast.parse(file.read_text(encoding="utf-8"))).get(qualname)
        if node is None or isinstance(node, ast.ClassDef):
            problems.append(f"{key}: no such function")
        elif not refuses_other_types(node, param, none_taken):
            problems.append(
                f"{key}: does not start with `if not isinstance({param}, {ARMS}): "
                "raise TypeError(...)`"
            )
    return problems


def raw_counts(sites) -> Dict[str, int]:
    """Sites per rule with no entry at all, and ``PreparedMeanArms`` named in
    an admitted form (``"forms"``)."""
    counts = {A: 0, B: 0, C: 0, D: 0, "forms": 0}
    for s in sites:
        counts["forms" if s.kind == "form" else s.rule] += 1
    return counts


# ---------------------------------------------------------------------------
# The tests
# ---------------------------------------------------------------------------


def _scan() -> Scan:
    return scan_tree(REPO_ROOT, ROOTS)


def test_each_root_is_scanned():
    scan = _scan()
    for root in ROOTS:
        assert scan.files[root] > 0, f"scanned 0 files under {root}"
    assert MODULES_APP.is_dir() == TWIN.is_file(), (
        f"modules/backend/app present: {MODULES_APP.is_dir()}; its twin scan "
        f"{TWIN.name} present: {TWIN.is_file()}. Both or neither."
    )


def test_no_unclassified_site():
    found = unclassified(_scan().sites, HOMES, ALLOWED)
    assert found == [], "\n".join(
        [
            *found,
            "Per-user values of a mean metric are read by "
            "mean_arms.prepare_mean_arms: read them there, or classify the site "
            "in HOMES or ALLOWED.",
        ]
    )


def test_no_stale_entry():
    scan = _scan()
    problems = stale_homes(scan.sites, HOMES) + stale_allowed(scan, HOMES, ALLOWED)
    assert problems == [], "\n".join(problems)


def test_the_tables_keep_their_shape():
    assert NOT_WHOLE_FILE <= NAMES
    for key in HOMES.values():
        assert key.split("::", 1)[0].startswith(tuple(f"{r}/" for r in ROOTS)), key
    assert table_shape(ALLOWED, ROOTS) == []


def test_a_statistics_own_helper_is_admitted_only_in_its_module():
    assert OWN_MODULE_ONLY <= NOT_WHOLE_FILE
    for name in sorted(OWN_MODULE_ONLY):
        home = HOMES[name].split("::", 1)[0]
        assert table_shape({f"{home}::f": _a(name)}, ROOTS) == [], name
        key = _S + "plant.py::f"
        assert table_shape({key: _a(name)}, ROOTS) == [
            f"{key}: {name} is admitted only in {home}"
        ], name


def test_each_statistic_on_the_arms_refuses_other_types():
    assert unrefused(REPO_ROOT, CHECKED) == []


def test_every_parameter_annotated_with_the_arms_is_checked():
    unchecked = sorted(arms_parameters(REPO_ROOT, ROOTS) - set(CHECKED))
    assert unchecked == [], (
        f"a parameter annotated {ARMS} in a function not in CHECKED: {unchecked}"
    )


def test_the_raw_counts_per_rule():
    assert raw_counts(_scan().sites) == RAW_COUNTS


_PLANT = "backend/app/services/plant.py"


def _forms(path: str, source: str) -> List[str]:
    return unclassified(sites_in(path, source), HOMES, {})


def test_the_scanner_sees_each_form():
    e = "from backend.app.models.event import Event\n"
    forms = {
        "a def of a reader": (
            "def value_totals(self, experiment_id, variant_id, events):\n"
            "    return []\n",
            [(1, "a value_totals")],
        ),
        "an import under another name": (
            "from backend.app.services.event_matching import windowed_users as wu\n",
            [(1, "a windowed_users")],
        ),
        "a bound reader": (
            "class S:\n    def f(self):\n        read = self.value_totals\n",
            [(3, "a value_totals")],
        ),
        "a call": (
            "def f(p):\n    return per_user_mean_metric_result(p)\n",
            [(2, "a per_user_mean_metric_result")],
        ),
        "a module's function": (
            "from backend.app.services import results_batch\n\n"
            "def f(db):\n    return results_batch.metric_rows(db, {})\n",
            [(4, "a metric_rows")],
        ),
        "Event by a relative import": (
            "from ..models.event import Event\n\ndef f():\n    return Event.value\n",
            [(4, "b Event.value")],
        ),
        "Event's module by a relative import": (
            "from ..models import event\n\ndef f():\n    return event.Event.value\n",
            [(4, "b Event.value")],
        ),
        "Event under another name": (
            "from backend.app.models.event import Event as E\n\n"
            "def f():\n    return E.value\n",
            [(4, "b Event.value")],
        ),
        "an aliased Event": (
            e + "from sqlalchemy.orm import aliased\n\n"
            "def f():\n    ev = aliased(Event)\n    return ev.value\n",
            [(6, "b Event.value")],
        ),
        "the table's column": (
            e + "def f():\n    return Event.__table__.c.value\n",
            [(3, "b Event.value")],
        ),
        "the table's column by key": (
            e
            + "T = Event.__table__\n\ndef f():\n    return T.columns.value, T.c['value']\n",
            [(5, "b Event.value"), (5, "b Event.value")],
        ),
        "Event through its module": (
            "import backend.app.models.event as m\n\ndef f():\n    return m.Event.value\n",
            [(4, "b Event.value")],
        ),
        "a literal getattr on Event": (
            e + "def f():\n    return getattr(Event, 'value')\n",
            [(3, "b Event.value")],
        ),
        "column()": (
            "from sqlalchemy import column\n\ndef f():\n    return column('value')\n",
            [(4, "b Event.value")],
        ),
        "literal_column()": (
            "from sqlalchemy import literal_column\n\n"
            "def f():\n    return literal_column('events.value')\n",
            [(4, "b Event.value")],
        ),
        "an f-string": (
            "def f(alias):\n    return f'SELECT SUM({alias}.value) FROM events'\n",
            [(2, "c sum")],
        ),
        "a string": (
            "def f():\n    return 'SELECT user_id, AVG(e.value) FROM events e'\n",
            [(2, "c avg")],
        ),
        "the test constructor in the app": (
            "from backend.app.services.mean_arms import prepared_for_tests\n\n"
            "def f(rows):\n    return prepared_for_tests(rows)\n",
            [(1, "a prepared_for_tests"), (4, "a prepared_for_tests")],
        ),
        "a literal getattr of the test constructor": (
            "from backend.app.services import mean_arms\n\n"
            "def f():\n    return getattr(mean_arms, 'prepared_for_tests')\n",
            [(4, "a prepared_for_tests")],
        ),
        "the statistics' own helpers imported": (
            "from backend.app.services.sequential_testing_service import _mean_msprt\n"
            "from backend.app.services.bayesian_service import (\n"
            "    _analyze_mean_sums,\n    _mean_posteriors,\n)\n",
            [
                (1, "a _mean_msprt"),
                (3, "a _analyze_mean_sums"),
                (4, "a _mean_posteriors"),
            ],
        ),
        "the arms built": (
            "from backend.app.services.mean_arms import PreparedMeanArms\n\n"
            "def f():\n    return PreparedMeanArms(arms=(), window_hours=None)\n",
            [(4, f"d {ARMS}")],
        ),
        "the arms type under another name": (
            "from backend.app.services.mean_arms import PreparedMeanArms\n\n"
            "P = PreparedMeanArms\n",
            [(3, f"d {ARMS}")],
        ),
        "the arms type as an argument": (
            "from backend.app.services.mean_arms import PreparedMeanArms\n\n"
            "def f():\n    return object.__new__(PreparedMeanArms)\n",
            [(4, f"d {ARMS}")],
        ),
        "the arms copied": (
            "import dataclasses\n\n"
            "def f(prepared, arms):\n"
            "    return dataclasses.replace(prepared, arms=arms)\n",
            [(4, "d replace")],
        ),
        "replace imported": (
            "from dataclasses import replace\n\n"
            "def f(prepared, arms):\n    return replace(prepared, arms=arms)\n",
            [(1, "d replace"), (4, "d replace")],
        ),
    }
    for form, (source, expected) in forms.items():
        assert _forms(_PLANT, source) == [
            f"{MESSAGE}: {_PLANT}:{line} ({hit})" for line, hit in expected
        ], form
    inside = (
        "def prepared_for_tests(variants):\n    return variants\n\n"
        "def g(rows):\n    return prepared_for_tests(rows)\n"
    )
    assert unclassified(sites_in(ARMS_HOME, inside), HOMES, ALLOWED) == [
        f"{MESSAGE}: {ARMS_HOME}:5 (a prepared_for_tests)"
    ], "the test constructor inside mean_arms.py"
    quiet = {
        "a model's own columns": (
            "class Body:\n    def check(self):\n"
            "        return self.columns.value is None\n"
        ),
        "an aggregate of another column": (
            "def f():\n    return '  SELECT AVG(y.y) AS k FROM y\\n'\n"
        ),
        "a local named rows": "def f(db):\n    rows = db.query(1).all()\n    return rows\n",
        "the arms type as an annotation and in isinstance": (
            "from typing import Optional\n\n"
            "from backend.app.services.mean_arms import PreparedMeanArms\n\n"
            "def f(prepared: PreparedMeanArms) -> 'Optional[PreparedMeanArms]':\n"
            "    if not isinstance(prepared, PreparedMeanArms):\n"
            "        raise TypeError('not the arms')\n"
            "    return prepared\n"
        ),
        "another value attribute": "def f(row):\n    return row.value\n",
        "a docstring": 'def f():\n    """SUM(value) per user."""\n',
    }
    for form, source in quiet.items():
        assert _forms(_PLANT, source) == [], form


def test_the_check_on_the_arms_sees_each_form():
    def function(body: str):
        return ast.parse(f"def f(prepared, n):\n{body}").body[0]

    refuse = (
        "    if not isinstance(prepared, PreparedMeanArms):\n"
        "        raise TypeError('x')\n"
        "    return prepared.arms\n"
    )
    assert refuses_other_types(function(refuse), "prepared", False)
    none_taken = (
        "    if prepared is not None and not isinstance(prepared, PreparedMeanArms):\n"
        "        raise TypeError('x')\n"
        "    return prepared\n"
    )
    assert refuses_other_types(function(none_taken), "prepared", True)
    assert not refuses_other_types(function(none_taken), "prepared", False)
    shapes = {
        "an attribute test": (
            "    if not hasattr(prepared, 'arms'):\n        raise TypeError('x')\n"
        ),
        "read first": (
            "    arms = prepared.arms\n"
            "    if not isinstance(prepared, PreparedMeanArms):\n"
            "        raise TypeError('x')\n"
        ),
        "another error": (
            "    if not isinstance(prepared, PreparedMeanArms):\n"
            "        raise ValueError('x')\n"
        ),
        "no check": "    return prepared.arms\n",
    }
    for shape, body in shapes.items():
        assert not refuses_other_types(function(body), "prepared", True), shape
