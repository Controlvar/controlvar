"""What the documents say about ``t2599_metric_kinds`` (#2599).

``test_documented_downgrade_targets.py`` reads ``drop_column`` calls only, so it
holds every documented target that crosses this revision to saying that its
downgrade drops something, but not to naming what. This file holds that by
name, in each of the three documents, and the rest of what an operator reads:
what the upgrade adds and its checks, the waits (1.25 s for a read of
``experiments``, inside ``t2598_decision_criteria``'s hold), what the downgrade
drops and that it does not refuse, its bounds, that the run keeps
``experiments`` through every later wait, what the release still serving
answers once the downgrade has committed, and that every section about an
earlier revision that names ``t2598_decision_criteria`` also says this one is
undone first.

What fails there is ``t2598_decision_criteria``'s list and the metric
library's routes, and what is still answered is that revision's list: the
migration test's ``FAILING``, ``FAILING_TOO`` and ``ANSWERED``
(``test_metric_kinds_migration.py``), which equal the parent's.
"""

from __future__ import annotations

import re

import pytest
import yaml

from backend.tests.unit.db.test_upgrade_lock_budget import READ_OF_EXPERIMENTS_WAIT
from backend.tests.unit.docs.test_documented_downgrade_targets import (
    DB_MIGRATE,
    MIGRATIONS_PAGE,
    ROLLBACK_RUNBOOK,
    _markdown_sections,
    _script,
    announces,
    mentions,
    unapplied,
)

pytestmark = [pytest.mark.unit, pytest.mark.regression]

REVISION = "t2599_metric_kinds"
#: The revision this one extends: the documented way to undo this one alone.
#: One constant, so a re-point changes this line.
PARENT = "t2598_decision_criteria"
ACTIVATION = "experiments.activation_event_name"
#: What the downgrade drops besides the activation event, as every document
#: names it.
METRIC_COLUMNS = (
    "the `kind`, `definition`, `delay_hours` and `lookback_hours` of `metrics` "
    "and `library_metrics`"
)
#: What the downgrade loses, in every document.
LOST = (
    "every experiment's activation event and every metric's and library "
    "metric's kind, definition, delay and lookback"
)
#: The guidance each paragraph gives about what answers ``500`` once this
#: revision's downgrade has committed. Every text below is compared without
#: backticks.
PLAN_FOR = (
    "plan for every request that reads an experiment, a metric or a library "
    "metric to answer 500 until the API is rolled back"
)
#: What this revision's own sections name as failing: the migration test's
#: ``FAILING`` (split URL assignment in ``FAILING_IN_FULL``), the parent's.
FAILING = (
    "answers 500 to the experiment list, to reading, creating, changing, "
    "pausing or cloning an experiment, to computing its results through "
    "GET /api/v1/results/{experiment_id} or "
    "GET /api/v1/experiments/{experiment_id}/results (do not count on a cached "
    "answer), to a user's assignments (GET /api/v1/tracking/assignments/{user_id}), "
    "to an error report that names an experiment (POST /api/v1/tracking/errors "
    "with an experiment_key) and, in a full-profile image, to split URL "
    "assignment (POST /api/v1/tracking/split-url/assign). The metric library's "
    "routes answer 500 too."
)
#: What every document names as still answered: exactly the migration test's
#: ``ANSWERED``.
ANSWERED = (
    "POST /api/v1/tracking/assign, POST /api/v1/tracking/assign/batch, "
    "POST /api/v1/tracking/track, POST /api/v1/tracking/batch, "
    "GET /api/v1/feature-flags/evaluate/{key} and GET /api/v1/sdk/ruleset are "
    "still answered"
)
#: What a downgrade run that crosses this revision does to readers of
#: ``experiments``.
HOLDS = (
    "this revision's downgrade is its first step: it takes `experiments` and "
    "holds it until the run commits, so assignment, event tracking that names an "
    "experiment and the dashboard's experiment pages wait through every later "
    "wait of the run."
)
#: The sentence that says what a downgrade from a release that carries this
#: revision waits for, where the parent's says it takes ``experiments`` first.
TAKES_FIRST = (
    f"From a release that carries `{REVISION}`, that revision takes "
    "`experiments` first instead, waiting at most 0.5 s for it, then waits at "
    "most 0.5 s for `metrics` and at most 0.25 s for `library_metrics`, and holds "
    "`experiments` through all of them"
)
#: The number the page gives for a read of ``experiments`` during 0.53.0's
#: upgrade, written as the page writes it.
WAIT = f"{READ_OF_EXPERIMENTS_WAIT:g} s"

RUNBOOK_SECTION = "Rolling back past metric kinds"
PAGE_SECTION = "`t2599_metric_kinds` adds metric kinds, windows and an activation event"
PARENT_PAGE_SECTION = "`t2598_decision_criteria` adds the decision criteria columns"
PARENT_RUNBOOK_SECTION = "Rolling back past the decision criteria"


def _flat(text: str) -> str:
    return " ".join(text.split())


def _plain(text: str) -> str:
    """*text* on one line, without backticks."""
    return _flat(text).replace("`", "")


def _sections(path) -> list:
    return _markdown_sections(path.read_text(encoding="utf-8"))


def _section(path, heading: str) -> str:
    """The section of *path* under *heading*, on one line."""
    (found,) = [s for s in _sections(path) if s.startswith(f"### {heading}\n")]
    return _flat(found)


def test_the_documented_wait_is_the_lock_maps_one_and_a_quarter_seconds():
    """The page's number is the lock map's, which is the sum of the two
    revisions' constants (``test_upgrade_lock_budget.py``)."""
    assert WAIT == "1.25 s"


@pytest.mark.parametrize(
    "said",
    [
        "This revision adds four columns to `metrics` and to `library_metrics`: "
        "`kind` (`varchar(20)`), what kind of metric it is, `definition` (`jsonb`), "
        "the events a metric of more than one event reads, and `delay_hours` and "
        "`lookback_hours` (`integer`), two windows in hours.",
        "It adds `activation_event_name` (`varchar(100)`) to `experiments`.",
        "None has a default or an index.",
        "Each of the two metric tables gets three checks: a delay is empty or a "
        "whole number of hours from 1 to 8760, a lookback likewise, and a lookback "
        "is never stored with a conversion window",
        "No existing check changes, and `metric_type` gains no value.",
        "The upgrade writes none of the new columns: after it every one is "
        "empty on every row, and every experiment and metric is answered as "
        "before.",
        "From 0.54.0 the API writes the metric columns (a metric's delay, "
        "lookback and retention, and a ratio's or a funnel's definition), and "
        "an experiment's `activation_event_name`.",
        "The previous release, 0.52.0, runs against this schema unchanged",
        "This upgrade waits for three locks, each with its own bound: at most 0.5 s "
        "for `experiments`, then at most 0.5 s for `metrics`, then at most 0.25 s "
        "for `library_metrics`",
        f"Its waits run inside `{PARENT}`'s hold",
        "Assignment and every other read of `experiments` may wait up to "
        f"{WAIT} in all: 0.5 s while `{PARENT}` waits for its lock, then 0.5 s while "
        "this revision waits for `metrics` and 0.25 s while it waits for "
        "`library_metrics`.",
        f"From a database already at `{PARENT}`, the most is the same {WAIT}.",
        "stops the upgrade, every revision of it, "
        f"`{PARENT}` among them, with nothing applied: run it again.",
        "The downgrade drops every column it added.",
        f"`{REVISION}`'s downgrade drops `{ACTIVATION}`, every experiment's "
        "activation event, then `lookback_hours`, `delay_hours`, `definition` and "
        "`kind` from `metrics` and from `library_metrics`, with the three checks "
        "on each",
        "Every experiment, metric and library metric stays. It does not refuse, "
        "and nothing restores them: an upgrade afterwards adds every column empty.",
        "It waits at most 0.5 s for `experiments`, then at most 0.5 s for "
        "`metrics`, then at most 0.25 s for `library_metrics`",
        f"This revision's own `down_revision` is `{PARENT}`",
        HOLDS,
        "Once the downgrade has committed, " + PLAN_FOR + ": this release " + FAILING,
        ANSWERED + ".",
        "Start the previous release straight after the downgrade.",
    ],
)
def test_the_migrations_pages_section_says_it(said):
    assert _plain(said) in _plain(_section(MIGRATIONS_PAGE, PAGE_SECTION))


@pytest.mark.parametrize(
    "said",
    [
        "An API rolled back with the database left as it is keeps every new "
        "column and what it holds: the release you roll back to names none of "
        "them.",
        f"Downgrading below `{REVISION}` drops `{ACTIVATION}`, every experiment's "
        "activation event, and " + METRIC_COLUMNS + ", with their checks",
        "Every experiment, metric and library metric stays. It does not refuse, "
        "and nothing restores them: an upgrade afterwards adds every column empty.",
        "Once the downgrade has committed, "
        + PLAN_FOR
        + ": the release still serving "
        + FAILING,
        ANSWERED + ".",
        "The downgrade waits at most 0.5 s for `experiments`, then at most 0.5 s "
        "for `metrics`, then at most 0.25 s for `library_metrics`",
        "it stops with nothing changed, and is simply run again",
        HOLDS,
    ],
)
def test_the_runbooks_section_says_what_an_operator_must_know(said):
    assert _plain(said) in _plain(_section(ROLLBACK_RUNBOOK, RUNBOOK_SECTION))


@pytest.mark.parametrize(
    "path, heading",
    [(ROLLBACK_RUNBOOK, RUNBOOK_SECTION), (MIGRATIONS_PAGE, PAGE_SECTION)],
)
def test_this_revisions_sections_name_no_more_as_still_answered(path, heading):
    section = _plain(_section(path, heading))
    assert section.count("still answered") == 1, section
    assert "assignment, event tracking, flag evaluation" not in section.lower()


def test_the_parents_section_gives_the_new_number_and_not_the_old_one():
    """``t2598_decision_criteria``'s section said a read of ``experiments``
    may wait up to 0.5 s; with this revision in the same upgrade it is
    1.25 s, and the old sentence is gone."""
    parent = _plain(_section(MIGRATIONS_PAGE, PARENT_PAGE_SECTION))
    assert (
        f"may wait up to {WAIT} in all, 0.5 s while this revision waits for its "
        f"lock and 0.75 s while {REVISION} waits for its two"
    ) in parent
    flat = _plain(MIGRATIONS_PAGE.read_text(encoding="utf-8"))
    assert (
        "Assignment and every other read of experiments may wait up to 0.5 s "
        "while it waits for that lock"
    ) not in flat


def test_the_migrations_pages_command_is_inline_and_undoes_this_revision_alone():
    (section,) = [
        s for s in _sections(MIGRATIONS_PAGE) if s.startswith(f"### {PAGE_SECTION}\n")
    ]
    own, generic, _ = section.partition("Roll back to a specific revision:")
    assert generic, "the generic commands moved"
    assert "```" not in own and "~~~" not in own
    commands = re.findall(
        r"`docker compose exec api python -m alembic -c backend/app/db/alembic\.ini "
        r"downgrade (\S{1,64})`",
        _flat(own),
    )
    assert commands == [PARENT]
    assert unapplied(_script(), PARENT) == [REVISION]


def test_the_runbooks_target_bullet_says_it_for_this_revision():
    flat = _flat(ROLLBACK_RUNBOOK.read_text(encoding="utf-8"))
    start = flat.index(f"From a release that carries `{REVISION}`, whose")
    clause = flat[start : flat.index(" Until the API is rolled back, a release", start)]
    for said in (
        f"whose `down_revision` is `{PARENT}`",
        f"undoes `{REVISION}` before all of these, `{PARENT}` included",
        f"drops `{ACTIVATION}` and {METRIC_COLUMNS}, {LOST}, and keeps every "
        "experiment, metric and library metric",
        "does not refuse",
        "within 0.5 s on `experiments` or `metrics`, or within 0.25 s on "
        "`library_metrics`",
        f"a downgrade to `{PARENT}` undoes it alone",
        "Once it has committed, " + PLAN_FOR.replace(" 500 ", " `500` "),
        f"those of `{PARENT}` above, and the metric library's routes answer `500` "
        "too ([Rolling back past metric kinds]",
    ):
        assert said in clause, said


#: The sentence each earlier section carries, after the one about
#: ``t2598_decision_criteria`` (whose downgrade is no longer the first).
FROM_THIS_RELEASE = (
    f"From a release that carries `{REVISION}`, it first runs that revision's "
    f"downgrade, which drops `{ACTIVATION}` and {METRIC_COLUMNS}, {LOST}"
)
FROM_THE_PARENT = f"From a release that carries `{PARENT}`, it also runs that"


def test_every_section_that_names_t2598_says_this_revision_is_undone_first():
    sections = [_flat(section) for section in _sections(MIGRATIONS_PAGE)]
    naming = [s for s in sections if FROM_THE_PARENT in s]
    # The fifteen that name t2213_metric_library, and its own.
    assert len(naming) == 16, len(naming)
    for section in naming:
        assert FROM_THIS_RELEASE in section, section[:120]
        assert section.index(FROM_THE_PARENT) < section.index(FROM_THIS_RELEASE)
    flat = _flat(MIGRATIONS_PAGE.read_text(encoding="utf-8"))
    # Those sixteen, and the parent's own.
    assert flat.count(FROM_THIS_RELEASE) == 17
    assert f"From a release that carries `{PARENT}`, it first runs" not in flat
    assert f"Past `{PARENT}` it first runs" not in flat
    assert (
        f"Past `{REVISION}` it first runs that revision's downgrade, which drops "
        f"`{ACTIVATION}` and {METRIC_COLUMNS}: {LOST}"
    ) in flat
    parent = _section(MIGRATIONS_PAGE, PARENT_PAGE_SECTION)
    assert FROM_THIS_RELEASE in parent
    assert (
        "This revision's own `down_revision` is `t2213_metric_library`, and, from "
        "a release that carries no later revision, `docker compose exec api "
        "python -m alembic -c backend/app/db/alembic.ini downgrade "
        "t2213_metric_library` undoes this revision alone."
    ) in parent
    assert TAKES_FIRST in parent


def test_the_sections_below_it_say_it_runs_first():
    """The parent's runbook section says this one's downgrade runs before it;
    traffic coverage's sections say this one takes ``experiments`` first and
    holds it through every later wait."""
    parent = _section(ROLLBACK_RUNBOOK, PARENT_RUNBOOK_SECTION)
    assert (
        f"From a release that carries `{REVISION}`, its downgrade runs before this "
        "one, in the same run ([Rolling back past metric kinds]"
    ) in parent
    for path, heading in (
        (ROLLBACK_RUNBOOK, "Rolling back past traffic coverage"),
        (
            MIGRATIONS_PAGE,
            "`t1932_experiment_coverage` adds traffic coverage to each experiment",
        ),
    ):
        assert TAKES_FIRST in _section(path, heading), heading


def test_the_runbooks_current_schema_section_names_this_revision():
    section = _section(
        ROLLBACK_RUNBOOK, "The rolled-back API runs against the current schema"
    )
    assert (
        f"From a release that carries `{REVISION}` (its own `down_revision` is "
        f"`{PARENT}`), it also includes `{REVISION}`'s, which drops `{ACTIVATION}` "
        f"and {METRIC_COLUMNS}, {LOST}"
    ) in section


def test_the_workflows_help_says_what_the_downgrade_drops():
    """In the target's description, inside the clause about this revision; and
    in the refusal's text."""
    workflow = yaml.safe_load(DB_MIGRATE.read_text(encoding="utf-8"))
    # PyYAML reads the key ``on`` as the boolean True.
    description = workflow[True]["workflow_dispatch"]["inputs"]["target"]["description"]
    _, found, rest = description.partition(
        f"from a release that carries {REVISION} it first undoes that too"
    )
    assert found, "the clause about this revision is gone, or is not the first"
    clause, undone, _ = rest.partition(f"{PARENT} undoes it alone")
    assert undone, "the clause about this revision is gone"
    plain_metrics = METRIC_COLUMNS.replace("`", "")
    assert (
        f"drops {ACTIVATION} and {plain_metrics}, {LOST}, keeps every experiment, "
        "metric and library metric"
    ) in clause, clause
    assert "does not refuse" in clause, clause
    assert (
        "at most 0.5 s for experiments, then at most 0.5 s for metrics and at most "
        "0.25 s for library_metrics"
    ) in clause, clause
    assert (
        "once it has committed, " + PLAN_FOR + ": the routes that answer 500 and "
        f"the ones still answered are those of {PARENT}, and the metric library's "
        "routes answer 500 too)"
    ) in clause, clause
    assert f"from a release that carries {PARENT} it also undoes that" in description
    text = DB_MIGRATE.read_text(encoding="utf-8")
    assert (
        f"from a release that carries {REVISION} first undoes that, dropping "
        f"{ACTIVATION} and {plain_metrics}, {LOST}"
    ) in text


#: How far after this revision's id each column's name must come, in
#: characters.
COLUMN_WINDOW = 300


def test_every_documented_target_that_crosses_this_revision_names_what_it_drops():
    """Each part of each document that names a downgrade target undoing this
    revision names the activation event and the metric columns beside this
    revision's id, not only a drop word (which is all the drop_column reader
    asks)."""
    script = _script()
    known = {r.revision for r in script.walk_revisions()}
    crossing = [
        m
        for m in mentions()
        if m.target in known and REVISION in unapplied(script, m.target)
    ]
    assert {m.source for m in crossing} == {
        "migrations.md",
        "rollback-runbook.md",
        "db-migrate.yml",
    }
    window = f".{{0,{COLUMN_WINDOW}}}"
    for mention in crossing:
        flat = _flat(mention.context).replace("`", "")
        where = f"{mention.source}: {mention.target}"
        assert announces(flat, REVISION), where
        for column in (ACTIVATION, "lookback_hours", "library_metrics"):
            assert re.search(rf"\b{REVISION}\b{window}\b{re.escape(column)}\b", flat), (
                where,
                column,
            )
