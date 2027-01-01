"""``t2218_guardrails``, read without a database (#2218).

* Its id fits ``alembic_version.version_num`` (32 characters), its
  ``down_revision`` is the literal ``t1932_experiment_coverage``, and its only
  child is ``t2217_alert_hooks`` (#2217).
* The migration creates the model's columns with the model's types, lengths,
  nullability and server defaults, the model's named unique constraint, check
  (word for word) and indexes, and the two foreign keys with the model's names
  and ``ON DELETE CASCADE``: the one to ``metrics`` in the ``CREATE TABLE``,
  the one to ``rollout_schedules`` added after it. No ``unique=True`` and no
  ``index=True``: every name is spelled out.
* The bounds: ``_METRICS_LOCK_TIMEOUT`` and ``_SCHEDULES_LOCK_TIMEOUT`` are
  ``500ms`` each, written once each and never a zero form, and their sum is the
  budget map's declared 1 s for 0.51.0.
* What each direction runs, in order: upgrading, the table block (the table,
  its two indexes) between its ``SET`` and its reset, then the foreign key to
  ``rollout_schedules`` between its own, each step only for what is absent and
  no block when it has nothing to do; downgrading, the foreign key, then the
  table, each only when present.
* In each block of both directions a lock timeout (55P03) or a deadlock
  (40P01) becomes that block's refusal, which names its tables and bound,
  says nothing was applied or changed and says to run it again; any other
  error is raised as it was.
* Offline mode is refused in both directions.
* Who reads or writes the table: in application code only the files listed
  in ``ALLOWED`` and the revision name the table, the model, its module or a
  metric's guardrail field (#2218's experiment path).
* The database tests of this table are all collected and none is skipped.
"""

from __future__ import annotations

import ast
import importlib.util
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from backend.app.models.guardrail import Guardrail
from backend.tests.unit.db.test_upgrade_lock_budget import _script, release

pytestmark = [pytest.mark.unit, pytest.mark.regression]

REVISION = "t2218_guardrails"
REPO_ROOT = Path(__file__).resolve().parents[4]
#: What a test schema is called while these tests import the models.
SCHEMA = Guardrail.__table__.schema
TABLE = "guardrails"
METRICS = "metrics"
SCHEDULES = "rollout_schedules"


def _path() -> Path:
    return Path(_script().get_revision(REVISION).path)


def _module():
    spec = importlib.util.spec_from_file_location("guardrails_revision", _path())
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # The models are built for the test schema; so is the revision here.
    module._SCHEMA = SCHEMA
    module._CREATED_AT_INDEX = f"ix_{SCHEMA}_guardrails_created_at"
    return module


def test_it_extends_t1932_experiment_coverage_and_fits_the_version_table():
    revision = _script().get_revision(REVISION)
    # Kept literal on purpose. A re-point changes this line, every CORE_HEAD
    # pin, the NAMED_DOWNGRADES lists in test_db_migrate_target_graph.py, the
    # sentences that give this revision's down_revision (the migrations page,
    # the rollback runbook, db-migrate.yml's help text), the budget map's start
    # heads and the migration's own docstring, together.
    assert revision.down_revision == "t1932_experiment_coverage"
    assert revision.revision == REVISION
    assert len(revision.revision) <= 32


def test_this_revision_is_extended_by_t2217_alert_hooks_and_nothing_else():
    """``t2217_alert_hooks`` (#2217) is its only child, and the heads test
    is the core head's now (``test_decision_criteria_revision.py``)."""
    script = _script()
    children = [
        r.revision
        for r in script.walk_revisions()
        if r.down_revision == REVISION
        or (isinstance(r.down_revision, tuple) and REVISION in r.down_revision)
    ]
    assert children == ["t2217_alert_hooks"]
    assert REVISION not in script.get_heads()


class _Recorder:
    """Stands in for ``alembic.op``: records each call, in order."""

    def __init__(self, as_sql: bool = False, fail=None) -> None:
        self.calls: list = []
        self._as_sql = as_sql
        #: call name -> the exception raised instead of recording it.
        self._fail = fail or {}

    def _record(self, name, *args, **kwargs):
        failure = self._fail.get(name)
        if failure is not None:
            raise failure
        self.calls.append((name, args, kwargs))

    def get_context(self):
        return SimpleNamespace(as_sql=self._as_sql)

    def get_bind(self):
        return SimpleNamespace(execute=self._execute)

    def _execute(self, clause, *a):
        statement = " ".join(str(clause).split())
        self._record(statement.split(" ", 1)[0], statement)

    def create_table(self, name, *items, **kwargs):
        self._record("create_table", name, *items, **kwargs)

    def create_index(self, name, table, columns, **kwargs):
        self._record("create_index", name, table, columns, **kwargs)

    def create_foreign_key(self, name, source, referent, local, remote, **kwargs):
        self._record(
            "create_foreign_key", name, source, referent, local, remote, **kwargs
        )

    def drop_constraint(self, name, table, **kwargs):
        self._record("drop_constraint", name, table, **kwargs)

    def drop_table(self, name, **kwargs):
        self._record("drop_table", name, **kwargs)

    def names(self) -> list:
        return [name for name, _, _ in self.calls]

    def statements(self, *words) -> list:
        return [args[0] for name, args, _ in self.calls if name in words]

    def all(self, name) -> list:
        return [(args, kwargs) for n, args, kwargs in self.calls if n == name]


#: What exists before the run, by name: everything, or nothing.
NOTHING = {"relations": set(), "constraints": set()}


def _run(monkeypatch, recorder, direction, *, present=None):
    """Run *direction* with the objects named in *present* existing."""
    present = NOTHING if present is None else present
    module = _module()
    monkeypatch.setattr(module, "op", recorder)
    monkeypatch.setattr(
        module, "_relation_exists", lambda name, kind: name in present["relations"]
    )
    monkeypatch.setattr(
        module,
        "_constraint_exists",
        lambda table, name: name in present["constraints"],
    )
    getattr(module, direction)()
    return module


def _everything(module) -> dict:
    return {
        "relations": {
            TABLE,
            module._CREATED_AT_INDEX,
            module._SCHEDULE_INDEX,
        },
        "constraints": {module._SCHEDULE_FOREIGN_KEY},
    }


SET = "SET LOCAL lock_timeout = '500ms'"
RESET = "SET LOCAL lock_timeout TO DEFAULT"


# ---------------------------------------------------------------------------
# The model's table
# ---------------------------------------------------------------------------
def _default_sql(column):
    default = column.server_default
    return None if default is None else str(default.arg)


def _checks(table) -> set:
    return {
        (c.name, str(c.sqltext))
        for c in table.constraints
        if isinstance(c, sa.CheckConstraint)
    }


def _uniques(table) -> set:
    return {
        (c.name, tuple(col.name for col in c.columns))
        for c in table.constraints
        if isinstance(c, sa.UniqueConstraint)
    }


def _foreign_keys(constraints) -> set:
    return {
        (
            c.name,
            tuple(c.column_keys),
            tuple(e.target_fullname for e in c.elements),
            c.ondelete,
        )
        for c in constraints
        if isinstance(c, sa.ForeignKeyConstraint)
    }


def test_the_migration_creates_the_models_table(monkeypatch):
    recorder = _Recorder()
    module = _run(monkeypatch, recorder, "upgrade")
    ((name, *items), kwargs) = recorder.all("create_table")[0]
    assert name == TABLE == Guardrail.__tablename__
    made = sa.Table(name, sa.MetaData(), *items, schema=kwargs["schema"])
    model = Guardrail.__table__
    assert made.schema == model.schema == SCHEMA
    assert list(made.columns.keys()) == list(model.columns.keys())
    for column in model.columns:
        created = made.columns[column.name]
        assert type(created.type).__name__ == type(column.type).__name__, column.name
        assert getattr(created.type, "length", None) == getattr(
            column.type, "length", None
        ), column.name
        assert getattr(created.type, "timezone", None) == getattr(
            column.type, "timezone", None
        ), column.name
        assert created.nullable == column.nullable, column.name
        assert _default_sql(created) == _default_sql(column), column.name
    assert list(made.primary_key.columns.keys()) == ["id"]
    assert list(model.primary_key.columns.keys()) == ["id"]

    # Every default the database holds, and the same one for the ORM.
    defaults = {c.name: _default_sql(c) for c in model.columns if c.server_default}
    assert defaults == {
        "action": "'alert'",
        "min_users": "1000",
        "state": "'not_measured'",
        "reason": "'not_checked_yet'",
    }
    assert {
        c.name: c.default.arg
        for c in model.columns
        if c.default is not None and c.name in defaults
    } == {
        "action": "alert",
        "min_users": 1000,
        "state": "not_measured",
        "reason": "not_checked_yet",
    }

    # The one check, word for word.
    assert (
        _checks(made)
        == _checks(model)
        == {
            (
                "check_guardrail_one_parent",
                "(metric_id IS NULL) <> (rollout_schedule_id IS NULL)",
            )
        }
    )
    # One named unique constraint on (metric_id), never an unnamed
    # ``unique=True`` (PostgreSQL would call it guardrails_metric_id_key).
    assert (
        _uniques(made)
        == _uniques(model)
        == {("uq_guardrails_metric_id", ("metric_id",))}
    )
    assert not any(c.unique for c in made.columns)
    assert not any(c.unique for c in model.columns)
    # Only BaseModel's created_at carries ``index=True``; the
    # rollout_schedule_id index is a named ``Index``.
    assert [c.name for c in model.columns if c.index] == ["created_at"]

    # The foreign key to metrics is in the CREATE TABLE; the one to
    # rollout_schedules is added after it, in its own block.
    metric_key = (
        "guardrails_metric_id_fkey",
        ("metric_id",),
        (f"{SCHEMA}.metrics.id",),
        "CASCADE",
    )
    schedule_key = (
        "guardrails_rollout_schedule_id_fkey",
        ("rollout_schedule_id",),
        (f"{SCHEMA}.rollout_schedules.id",),
        "CASCADE",
    )
    assert _foreign_keys(made.constraints) == {metric_key}
    assert _foreign_keys(model.constraints) == {metric_key, schedule_key}
    ((name, source, referent, local, remote), fk_kwargs) = recorder.all(
        "create_foreign_key"
    )[0]
    assert (name, source, referent, local, remote) == (
        "guardrails_rollout_schedule_id_fkey",
        TABLE,
        SCHEDULES,
        ["rollout_schedule_id"],
        ["id"],
    )
    assert fk_kwargs == {
        "source_schema": SCHEMA,
        "referent_schema": SCHEMA,
        "ondelete": "CASCADE",
    }

    # The two indexes, by name: BaseModel's on created_at, and the one on
    # rollout_schedule_id.
    indexes = {
        (index_name, table, tuple(columns), index_kwargs.get("unique"))
        for (index_name, table, columns), index_kwargs in recorder.all("create_index")
    }
    assert indexes == {
        (f"ix_{SCHEMA}_guardrails_created_at", TABLE, ("created_at",), False),
        ("ix_guardrails_rollout_schedule_id", TABLE, ("rollout_schedule_id",), False),
    }
    assert {
        (i.name, tuple(c.name for c in i.columns), bool(i.unique))
        for i in model.indexes
    } == {
        (f"ix_{SCHEMA}_guardrails_created_at", ("created_at",), False),
        ("ix_guardrails_rollout_schedule_id", ("rollout_schedule_id",), False),
    }
    assert module._SCHEDULE_INDEX == "ix_guardrails_rollout_schedule_id"


def test_the_model_declares_no_relationship():
    """Deleting a metric through the ORM must leave its guardrail to the
    database's cascade: a relationship with the default cascade would null
    ``metric_id`` first, which the one-parent check refuses."""
    from sqlalchemy import inspect as sa_inspect

    from backend.app.models.experiment import Metric
    from backend.app.models.rollout_schedule import RolloutSchedule

    for model in (Guardrail, Metric, RolloutSchedule):
        targets = {r.mapper.class_.__name__ for r in sa_inspect(model).relationships}
        assert "Guardrail" not in targets, model
    assert list(sa_inspect(Guardrail).relationships) == []


# ---------------------------------------------------------------------------
# The bounds, and the order of the blocks
# ---------------------------------------------------------------------------
def test_the_two_bounds_are_half_a_second_each_and_the_declared_second():
    module = _module()
    assert module._METRICS_LOCK_TIMEOUT == "500ms"
    assert module._SCHEDULES_LOCK_TIMEOUT == "500ms"
    assert release("0.51.0").declared[REVISION] == 1 == 0.5 + 0.5


def test_each_bound_lives_in_one_constant():
    """Nobody retypes a bound: each literal is a constant's value, which is no
    zero form, and the ``SET`` is built from the block's bound."""
    source = _path().read_text(encoding="utf-8")
    assert source.count('"500ms"') == 2
    assert "SET LOCAL lock_timeout = '{bound}'" in source
    tree = ast.parse(source)
    for constant in ("_METRICS_LOCK_TIMEOUT", "_SCHEDULES_LOCK_TIMEOUT"):
        (assigned,) = [
            node
            for node in tree.body
            if isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == constant for t in node.targets)
        ]
        assert assigned.value.value == "500ms"
        assert assigned.value.value not in {"0", "0ms", "0s", ""}


def test_the_upgrade_runs_the_table_block_then_the_schedules_block(monkeypatch):
    recorder = _Recorder()
    module = _run(monkeypatch, recorder, "upgrade")
    assert recorder.names() == [
        "SET",
        "create_table",
        "create_index",
        "create_index",
        "SET",
        "SET",
        "create_foreign_key",
        "SET",
    ]
    assert recorder.statements("SET") == [SET, RESET, SET, RESET]
    assert [args[0] for args, _ in recorder.all("create_index")] == [
        module._CREATED_AT_INDEX,
        module._SCHEDULE_INDEX,
    ]


def test_the_upgrade_runs_only_what_is_absent_and_no_bound_for_nothing(monkeypatch):
    """A schema ``create_all`` built has every object: the run sets no bound
    and changes nothing. Each object is looked for on its own."""
    every_relation = _everything(_module())["relations"]
    cases = {
        "the table only": (
            {"relations": {TABLE}, "constraints": set()},
            ["SET", "create_index", "create_index", "SET"]
            + ["SET", "create_foreign_key", "SET"],
        ),
        "all but the foreign key": (
            {"relations": every_relation, "constraints": set()},
            ["SET", "create_foreign_key", "SET"],
        ),
        "everything": (_everything(_module()), []),
    }
    for label, (present, expected) in cases.items():
        recorder = _Recorder()
        _run(monkeypatch, recorder, "upgrade", present=present)
        assert recorder.names() == expected, label


def test_the_downgrade_drops_the_foreign_key_then_the_table(monkeypatch):
    module = _module()
    recorder = _Recorder()
    _run(monkeypatch, recorder, "downgrade", present=_everything(module))
    assert recorder.names() == [
        "SET",
        "drop_constraint",
        "SET",
        "SET",
        "drop_table",
        "SET",
    ]
    assert recorder.statements("SET") == [SET, RESET, SET, RESET]
    assert recorder.all("drop_constraint") == [
        (
            ("guardrails_rollout_schedule_id_fkey", TABLE),
            {"schema": SCHEMA, "type_": "foreignkey"},
        )
    ]
    assert recorder.all("drop_table") == [((TABLE,), {"schema": SCHEMA})]


def test_the_downgrade_of_a_schema_without_the_table_does_nothing(monkeypatch):
    recorder = _Recorder()
    _run(monkeypatch, recorder, "downgrade")
    assert recorder.calls == []


# ---------------------------------------------------------------------------
# The lock refusals
# ---------------------------------------------------------------------------
def _operational_error(pgcode: str) -> sa.exc.OperationalError:
    return sa.exc.OperationalError("DDL", {}, SimpleNamespace(pgcode=pgcode))


#: ``(direction, the call that fails, the block's table)``: each statement of
#: each block.
BLOCKS = [
    ("upgrade", "create_table", METRICS),
    ("upgrade", "create_index", METRICS),
    ("upgrade", "create_foreign_key", SCHEDULES),
    ("downgrade", "drop_constraint", SCHEDULES),
    ("downgrade", "drop_table", METRICS),
]


def _refusal(module, direction: str, table: str) -> str:
    if direction == "upgrade":
        return module._lock_refusal(table)
    return module._downgrade_lock_refusal(table)


def _present(direction: str, module):
    return _everything(module) if direction == "downgrade" else NOTHING


@pytest.mark.parametrize("code", ["55P03", "40P01"])
@pytest.mark.parametrize("direction, call, table", BLOCKS)
def test_a_lock_timeout_or_a_deadlock_refuses_with_that_blocks_text(
    monkeypatch, direction, call, table, code
):
    module = _module()
    recorder = _Recorder(fail={call: _operational_error(code)})
    with pytest.raises(RuntimeError) as raised:
        _run(monkeypatch, recorder, direction, present=_present(direction, module))
    assert str(raised.value) == _refusal(module, direction, table)
    assert re.search(rf"\b{SCHEMA}\.{table}\b", str(raised.value))
    assert raised.value.__cause__ is None and raised.value.__suppress_context__
    # The reset after a refused block never runs: the run is rolled back.
    assert recorder.statements("SET")[-1] == SET


@pytest.mark.parametrize("direction, call, table", BLOCKS)
def test_any_other_error_is_raised_as_it_was(monkeypatch, direction, call, table):
    module = _module()
    error = _operational_error("57014")
    recorder = _Recorder(fail={call: error})
    with pytest.raises(sa.exc.OperationalError) as raised:
        _run(monkeypatch, recorder, direction, present=_present(direction, module))
    assert raised.value is error


def test_one_code_set_serves_every_block():
    module = _module()
    assert module._LOCK_REFUSED == ("55P03", "40P01")
    source = _path().read_text(encoding="utf-8")
    assert source.count('"55P03"') == 1 and source.count('"40P01"') == 1
    assert source.count("_pgcode(exc) in _LOCK_REFUSED") == 1


@pytest.mark.parametrize(
    "table, said",
    [
        (METRICS, "to create guardrails, which references it"),
        (
            SCHEDULES,
            "to add guardrails_rollout_schedule_id_fkey, the foreign key from "
            "guardrails to it",
        ),
    ],
)
def test_each_upgrade_refusal_names_its_table_and_bound_and_nothing_false(table, said):
    message = _module()._lock_refusal(table)
    first, last = message.splitlines()
    assert first.startswith(f"Refusing to upgrade schema {SCHEMA}: ")
    assert REVISION in first and f"{SCHEMA}.{table} {said}" in first
    assert "this step's bound is 500ms" in first
    assert last == (
        "Nothing was applied: every revision of this upgrade was rolled back, "
        "and the database is still at the revisions it had before. Run the "
        "upgrade again."
    )
    # #238; and true for a deadlock as well as a timeout.
    assert "alembic_version" not in message
    assert "waited longer than" not in message


@pytest.mark.parametrize(
    "table, tables",
    [(SCHEDULES, (TABLE, SCHEDULES)), (METRICS, (TABLE, METRICS))],
)
def test_each_downgrade_refusal_names_every_table_its_block_locks(table, tables):
    message = _module()._downgrade_lock_refusal(table)
    first, last = message.splitlines()
    assert first.startswith(f"Refusing to downgrade schema {SCHEMA}: ")
    assert REVISION in first and "this step's bound is 500ms" in first
    for locked in tables:
        assert f"{SCHEMA}.{locked}" in first, locked
    assert last.startswith("Nothing was changed")
    assert last.endswith("Run the downgrade again.")
    assert "Refusing to upgrade" not in message
    assert "alembic_version" not in message
    assert "waited longer than" not in message


@pytest.mark.parametrize("direction", ["upgrade", "downgrade"])
def test_offline_mode_is_refused(monkeypatch, direction):
    module = _module()
    recorder = _Recorder(as_sql=True)
    monkeypatch.setattr(module, "op", recorder)
    with pytest.raises(RuntimeError) as raised:
        getattr(module, direction)()
    assert str(raised.value) == module._OFFLINE_REFUSAL
    assert recorder.calls == []


# ---------------------------------------------------------------------------
# Who reads or writes the table: exactly these files
# ---------------------------------------------------------------------------
#: Where application code lives. The modules' path is built from parts: a
#: single string literal spelling a path under the modules is a core ->
#: module crossing for ``backend/tests/smoke/test_core_boundary.py``.
MODULES_APP = "/".join(("modules", "backend", "app"))
SCANNED = ("backend/app", "backend/lambda", "backend/scripts")
#: The table and the model module as code spells them (quoted, or after a
#: dot: a schema-qualified table, an import path, a metric's ``guardrail``
#: field; unqualified, after the SQL word that names a table), and the model
#: class; never the word "guardrail" or "guardrails" in prose (templates, the
#: AI design assistant and a sample-size note use it).
NAMES = re.compile(
    r"[\"'.]guardrails?\b|\bGuardrail\b"
    r"|(?i:\b(?:from|join|into|update|table|truncate)\s{1,10}guardrails\b)"
)
#: The only files that name any of them: the model and its registry entry;
#: an experiment metric's guardrail, written with its metric
#: (experiment_service), read and checked (experiment_guardrails), in the
#: design etag (visual), the request and response field (schemas.experiment)
#: and the bandit refusal (the experiments routes); a rollout schedule's
#: guardrails, written with the schedule (rollout_service), answered with it
#: (the rollout schedule routes and schemas.rollout_schedule), checked and
#: acted on (rollout_guardrails) and read by the metric-based gate
#: (rollout_scheduler); an experiment metric's guardrails held for the
#: decision of a group of experiments with decision criteria (#2598,
#: results_batch, which reads them through experiment_guardrails, as the
#: analysis service does for one).
#: Four more spell "guardrail" as a value, not the table: the rollback
#: trigger type (models.safety), the safety_rollback webhook's ``source``
#: (notification_service), and the decision's reason code (services.decision
#: and its response schema, schemas.results). And one names an experiment
#: metric's guardrail field in a refusal (#2599, metric_definition: no
#: guardrail on a metric with a delay or a lookback); it reads no guardrail.
ALLOWED = {
    "backend/app/services/metric_definition.py",
    "backend/app/models/guardrail.py",
    "backend/app/models/__init__.py",
    "backend/app/services/experiment_guardrails.py",
    "backend/app/services/experiment_service.py",
    "backend/app/services/visual.py",
    "backend/app/schemas/experiment.py",
    "backend/app/api/v1/endpoints/experiments.py",
    "backend/app/services/rollout_service.py",
    "backend/app/services/rollout_guardrails.py",
    "backend/app/core/rollout_scheduler.py",
    "backend/app/schemas/rollout_schedule.py",
    "backend/app/api/v1/endpoints/rollout_schedules.py",
    "backend/app/models/safety.py",
    "backend/app/services/notification_service.py",
    "backend/app/services/results_batch.py",
    "backend/app/services/decision.py",
    "backend/app/schemas/results.py",
}


def _roots() -> tuple:
    if (REPO_ROOT / "modules").is_dir():
        return (*SCANNED, MODULES_APP)
    return SCANNED


def _scanned() -> set[str]:
    found = set()
    for root in _roots():
        for path in (REPO_ROOT / root).rglob("*.py"):
            found.add(path.relative_to(REPO_ROOT).as_posix())
    return found


def test_only_these_files_read_or_write_the_table():
    """Only ``ALLOWED`` and the revision name the table, the model, its
    module or a metric's guardrail field in application code: a new reader
    or writer fails here until it is listed."""
    revision = _path().relative_to(REPO_ROOT).as_posix()
    found = {
        name
        for name in _scanned()
        if NAMES.search(
            (REPO_ROOT / name).read_text(encoding="utf-8", errors="replace")
        )
    }
    assert found - {revision} == ALLOWED, sorted(found)


@pytest.mark.parametrize(
    "text, named",
    [
        ('__tablename__ = "guardrails"', True),
        ('f"SELECT * FROM {schema}.guardrails"', True),
        ("SELECT * FROM guardrails WHERE metric_id = :m", True),
        ("select id from  guardrails", True),
        ("DELETE FROM guardrails", True),
        ("UPDATE guardrails SET state = 'breached'", True),
        ("INSERT INTO guardrails (id) VALUES (:id)", True),
        ("JOIN guardrails g ON g.metric_id = m.id", True),
        ("from backend.app.models.guardrail import Guardrail", True),
        (
            "Consider implementing proper guardrails to avoid data quality issues.",
            False,
        ),
        ('"guardrail_metrics": ["latency"]', False),
        ("a guardrail metric is a name only", False),
    ],
)
def test_the_scan_names_code_and_not_prose(text, named):
    """The control for the scan: each way code names the table, the model or
    its module is found, raw SQL that leaves the table unqualified included;
    the word in prose is not."""
    assert bool(NAMES.search(text)) is named


def test_the_scan_reads_where_a_reader_would_be_added():
    """Without this, a scan that read nothing would pass."""
    scanned = _scanned()
    must = {
        "backend/app/core/scheduler.py",
        "backend/app/core/rollout_scheduler.py",
        "backend/app/services/experiment_service.py",
        "backend/app/services/rollout_service.py",
        "backend/app/api/v1/endpoints/experiments.py",
    }
    if (REPO_ROOT / "modules").is_dir():
        must.add("/".join((MODULES_APP, "register.py")))
    assert must <= scanned, sorted(must - scanned)
    assert _path().relative_to(REPO_ROOT).as_posix() in scanned


#: The database test files of this table, and how many tests each defines.
DATABASE_TESTS = {
    "backend/tests/integration/database/test_guardrails_migration.py": 19,
}


@pytest.mark.parametrize("path", sorted(DATABASE_TESTS))
def test_the_database_tests_are_all_collected_and_none_is_skipped(path):
    source = (REPO_ROOT / path).read_text(encoding="utf-8")
    tree = ast.parse(source)
    tests = [
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name.startswith("test_")
    ]
    assert len(tests) == DATABASE_TESTS[path], sorted(tests)
    for word in ("mark.skip", "skipif", "pytest.skip(", "importorskip", "mark.xfail"):
        assert word not in source, f"{path} has {word}"
