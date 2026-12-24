"""``EventService.build_event`` is the only place the server constructs an event.

Rules that hold for every stored event (the reserved event name prefix among
them) sit in ``build_event``. They hold for every route only while nothing else
constructs the ``Event`` model or inserts into the events table in bulk. This
test parses every Python file under ``backend/app``, ``modules/backend/app``
and ``backend/lambda`` that is present (it walks the filesystem, so it runs in
``scripts/core_build.sh``'s copy, which has no ``.git`` and no ``modules/``)
and finds:

* every call of the ``Event`` model, by any name it was imported under and
  from any module it was imported from (``from backend.app.models.event import
  Event as X``, the package re-export ``backend.app.models.Event``, a module
  that imported it in turn such as ``backend.app.db.base`` or a service, a
  relative import, or a module alias such as ``models.event.Event``): exactly
  one, in ``EventService.build_event``. Any name under ``backend.app`` or
  ``modules`` that ends in ``.Event`` counts as the model, which is exact while
  the model is the only class of that name there (a test below keeps it so);
* bulk writes: ``Event.__table__``, an ``*insert*`` call given the model
  (``insert(Event)``, ``pg_insert(Event)``, ``bulk_insert_mappings(Event, ...)``),
  a lightweight ``table("events", ...)``/``Table("events", ...)`` handle,
  ``copy_from``/``copy_expert``, and a string (an f-string read with its
  values left out) holding ``INSERT INTO ... events``: none.

What it cannot see: a model bound by ``import *``, or reached by ``getattr``
or another runtime lookup, ``type(event)(...)``, ``copy.copy`` of an event,
or ``Session.merge`` of a
detached copy; a change to events already stored, such as a rename through
``update(Event)``, which is not a construction; SQL whose table name is
assembled at run time from separate
strings; writers outside these three roots (the seed and demo scripts under
``backend/scripts`` construct ``Event`` directly) or in another language; and
anything the database does itself, such as a trigger. Docstrings are not read
as SQL.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.regression]

REPO_ROOT = Path(__file__).resolve().parents[4]
ROOTS = ("backend/app", "modules/backend/app", "backend/lambda")

#: Where the model is defined: the only ``class Event`` under ``backend/app`` and
#: ``modules/backend/app`` (``test_the_model_is_the_only_class_named_event``).
EVENT_MODEL_FILE = "backend/app/models/event.py"
#: Module names the model can be imported from, itself or re-exported.
EVENT_MODEL_PACKAGES = ("backend.app.", "modules.")
EVENTS_TABLE = "events"
#: ``INSERT INTO`` naming the events table, schema-qualified, quoted or not.
INSERT_INTO_EVENTS = re.compile(
    r"\binsert\s{1,20}into\s{1,20}[^\s(]{0,120}?\bevents\b", re.IGNORECASE
)
COPY_CALLS = {"copy_from", "copy_expert"}

#: The one construction: (file, enclosing class and function).
THE_BUILDER = [("backend/app/services/event_service.py", "EventService.build_event")]


def _module_parts(path: Path) -> Tuple[List[str], bool]:
    parts = list(path.relative_to(REPO_ROOT).with_suffix("").parts)
    if parts[-1] == "__init__":
        return parts[:-1], True
    return parts, False


def _imported_names(tree: ast.AST, path: Path) -> Dict[str, str]:
    """Each local name an import binds, with the dotted name it stands for."""
    parts, is_package = _module_parts(path)
    names: Dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    names[alias.asname] = alias.name
                else:
                    top = alias.name.split(".")[0]
                    names[top] = top
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                package = parts if is_package else parts[:-1]
                base = package[: len(package) - (node.level - 1)]
                module = ".".join(base + ([node.module] if node.module else []))
            else:
                module = node.module or ""
            for alias in node.names:
                names[alias.asname or alias.name] = f"{module}.{alias.name}"
    return names


def _dotted(node: ast.AST) -> Optional[str]:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        inner = _dotted(node.value)
        return f"{inner}.{node.attr}" if inner else None
    return None


def _resolved(node: ast.AST, names: Dict[str, str]) -> Optional[str]:
    dotted = _dotted(node)
    if dotted is None:
        return None
    head, _, rest = dotted.partition(".")
    if head in names:
        return names[head] + (f".{rest}" if rest else "")
    return dotted


def _is_event_model(dotted: Optional[str]) -> bool:
    """Whether a resolved name is the model: ``Event`` from any module under
    ``backend.app`` or ``modules``, its own or one that re-exports it."""
    return (
        dotted is not None
        and dotted.endswith(".Event")
        and dotted.startswith(EVENT_MODEL_PACKAGES)
    )


def _docstrings(tree: ast.AST) -> set:
    found = set()
    for node in ast.walk(tree):
        if isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            body = getattr(node, "body", [])
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
            ):
                found.add(id(body[0].value))
    return found


def _text(node: ast.AST) -> Optional[str]:
    """A string constant, or an f-string with each value left out."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(
            v.value if isinstance(v, ast.Constant) else "{}" for v in node.values
        )
    return None


def _enclosing(tree: ast.AST) -> Dict[int, str]:
    """Each node's id, with the ``Class.function`` it is written in."""
    owners: Dict[int, str] = {}

    def visit(node: ast.AST, owner: str) -> None:
        for child in ast.iter_child_nodes(node):
            name = owner
            if isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                name = f"{owner}.{child.name}" if owner else child.name
            owners[id(child)] = name
            visit(child, name)

    visit(tree, "")
    return owners


def scan(roots=ROOTS):
    """``(constructions, bulk writes)`` found under *roots*, each a sorted list
    of ``(file, where)``."""
    constructions = []
    bulk = []
    for root in roots:
        base = REPO_ROOT / root
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            rel = path.relative_to(REPO_ROOT).as_posix()
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
            names = _imported_names(tree, path)
            if rel == EVENT_MODEL_FILE:
                names["Event"] = "backend.app.models.event.Event"
            owners = _enclosing(tree)
            docstrings = _docstrings(tree)
            for node in ast.walk(tree):
                where = owners.get(id(node), "") or "<module>"
                if isinstance(node, ast.Call):
                    callee = _resolved(node.func, names)
                    if _is_event_model(callee):
                        constructions.append((rel, where))
                        continue
                    last = (_dotted(node.func) or "").rsplit(".", 1)[-1]
                    args = list(node.args) + [k.value for k in node.keywords]
                    if "insert" in last.lower() and any(
                        _is_event_model(_resolved(a, names)) for a in args
                    ):
                        bulk.append((rel, f"{where}: {last}(Event)"))
                    elif last in ("table", "Table") and node.args:
                        if _text(node.args[0]) == EVENTS_TABLE:
                            bulk.append((rel, f"{where}: {last}('events')"))
                    elif last in COPY_CALLS:
                        bulk.append((rel, f"{where}: {last}"))
                elif isinstance(node, ast.Attribute) and node.attr == "__table__":
                    if _is_event_model(_resolved(node.value, names)):
                        bulk.append((rel, f"{where}: Event.__table__"))
                elif id(node) not in docstrings:
                    text = _text(node)
                    if text and INSERT_INTO_EVENTS.search(text):
                        bulk.append((rel, f"{where}: INSERT INTO events"))
    return sorted(constructions), sorted(bulk)


def test_build_event_is_the_only_construction_of_an_event():
    assert (REPO_ROOT / "backend/app/services/event_service.py").is_file()
    constructions, _ = scan()
    assert constructions == THE_BUILDER


def test_nothing_inserts_into_the_events_table_in_bulk():
    _, bulk = scan()
    assert bulk == []


def test_the_model_is_the_only_class_named_event():
    """The scan takes any ``backend.app`` or ``modules`` name that ends in
    ``.Event`` for the model, whichever module it came through. That is exact
    only while no other class there is called ``Event``."""
    found = []
    for root in ("backend/app", "modules/backend/app"):
        base = REPO_ROOT / root
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            rel = path.relative_to(REPO_ROOT).as_posix()
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
            found += [
                rel
                for node in ast.walk(tree)
                if isinstance(node, ast.ClassDef) and node.name == "Event"
            ]
    assert found == [EVENT_MODEL_FILE]


# --- the scan finds what it looks for ------------------------------------------

MODEL = "from backend.app.models.event import Event\n"

PLANTED = [
    pytest.param(MODEL + "Event(user_id='u')\n", "construct", id="by-name"),
    pytest.param(
        "from backend.app.models.event import Event as E\nE(user_id='u')\n",
        "construct",
        id="renamed",
    ),
    pytest.param(
        "from backend.app.models import Event\nEvent(user_id='u')\n",
        "construct",
        id="package-re-export",
    ),
    pytest.param(
        "from backend.app.models import event as m\nm.Event(user_id='u')\n",
        "construct",
        id="module-alias-from",
    ),
    pytest.param(
        "import backend.app.models.event as m\nm.Event(user_id='u')\n",
        "construct",
        id="module-alias-import",
    ),
    pytest.param(
        "from ..models.event import Event\nEvent(user_id='u')\n",
        "construct",
        id="relative-import",
    ),
    pytest.param(
        "from backend.app.db.base import Event\nEvent(user_id='u')\n",
        "construct",
        id="re-exported-by-db-base",
    ),
    pytest.param(
        "from backend.app.services.event_service import Event\nEvent(user_id='u')\n",
        "construct",
        id="re-exported-by-a-service",
    ),
    pytest.param(
        "from ..db.base import Event\nEvent(user_id='u')\n",
        "construct",
        id="re-exported-relative",
    ),
    pytest.param(
        "from sqlalchemy import insert\n" + MODEL + "insert(Event)\n",
        "bulk",
        id="insert-of-the-model",
    ),
    pytest.param(
        MODEL + "s.bulk_insert_mappings(Event, [])\n", "bulk", id="bulk-mappings"
    ),
    pytest.param(MODEL + "Event.__table__.insert()\n", "bulk", id="table-object"),
    pytest.param(
        "from backend.app.db.base import Event\nEvent.__table__.insert()\n",
        "bulk",
        id="table-object-re-exported",
    ),
    pytest.param(
        "import sqlalchemy as sa\nsa.table('events')\n", "bulk", id="table-handle"
    ),
    pytest.param(
        "s.execute(text('INSERT INTO experimentation.events (id) VALUES (1)'))\n",
        "bulk",
        id="sql-text",
    ),
    pytest.param(
        "s.execute(text(f'insert into {schema}.events (id) values (1)'))\n",
        "bulk",
        id="sql-f-string",
    ),
    pytest.param("cur.copy_expert('COPY x FROM STDIN', f)\n", "bulk", id="copy"),
]

NOT_PLANTED = [
    pytest.param("import threading\nthreading.Event()\n", id="other-class-by-module"),
    pytest.param("from threading import Event\nEvent()\n", id="other-class-by-name"),
    pytest.param(
        "from backend.app.models.event import EventType\nEventType('custom')\n",
        id="another-name-from-the-module",
    ),
    pytest.param(MODEL + "s.query(Event).filter()\n", id="query"),
    pytest.param(MODEL + "select(Event)\n", id="select"),
    pytest.param(
        "def f():\n    '''INSERT INTO events is described here.'''\n", id="docstring"
    ),
    pytest.param(
        "s.execute(text('INSERT INTO event_dedup_keys (id) VALUES (1)'))\n",
        id="another-table",
    ),
]


@pytest.mark.parametrize("source,kind", PLANTED)
def test_the_scan_finds_each_planted_form(tmp_path, monkeypatch, source, kind):
    planted = _plant(tmp_path, monkeypatch, source)
    constructions, bulk = scan(roots=(planted,))
    found = constructions if kind == "construct" else bulk
    other = bulk if kind == "construct" else constructions
    assert len(found) == 1, (constructions, bulk)
    assert other == []


@pytest.mark.parametrize("source", NOT_PLANTED)
def test_the_scan_ignores_what_is_not_an_event_write(tmp_path, monkeypatch, source):
    planted = _plant(tmp_path, monkeypatch, source)
    assert scan(roots=(planted,)) == ([], [])


def _plant(tmp_path: Path, monkeypatch, source: str) -> str:
    """Write *source* as ``backend/app/services/planted.py`` under a fake root,
    so a relative import resolves as it would in ``backend/app/services``."""
    target = tmp_path / "backend" / "app" / "services"
    target.mkdir(parents=True)
    (target / "planted.py").write_text(source, encoding="utf-8")
    monkeypatch.setitem(globals(), "REPO_ROOT", tmp_path)
    return "backend/app/services"
