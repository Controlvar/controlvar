"""What the documents say about undoing ``t2598_decision_criteria`` (#2598).

``test_documented_downgrade_targets.py`` reads ``drop_column`` calls only, so it
holds every documented target that crosses this revision to saying that its
downgrade drops something, but not to naming both columns. This file holds
that by name, in each of the three documents, and the rest of what an operator
reads: what the downgrade drops and that it does not refuse, its bound, the
wait the upgrade puts on readers of ``experiments``, that the run keeps
``experiments`` through every later wait, what the release still serving
answers once the downgrade has committed (for the workflow, inside its clause
about this revision), and that every section about an earlier revision that
names ``t2213_metric_library`` also says this one is undone first. Undoing it
adds nothing to what fails there: assignment and event tracking leave both
columns out, and are still answered, and no document says otherwise any more.
The behaviour is the one ``test_decision_criteria_migration.py`` measures.
"""

from __future__ import annotations

import re

import pytest
import yaml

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

REVISION = "t2598_decision_criteria"
#: The revision this one extends: the documented way to undo this one alone.
#: One constant, so a re-point changes this line.
PARENT = "t2213_metric_library"
CRITERIA = "experiments.decision_criteria"
RECORD = "experiments.decision_record"
#: What the downgrade loses, in every document.
LOST = "every experiment's decision criteria and every recorded decision"
#: What answers ``500`` once the downgrade has committed, and what does not:
#: assignment and event tracking leave both columns out of the experiment rows
#: they read.
FAILING = (
    "answers `500` to the experiment list, to reading, creating, changing, "
    "pausing or cloning an experiment, and to computing its results, until the "
    "API is rolled back. Assignment, event tracking, flag evaluation and the "
    "ruleset are still answered."
)
#: What no document may say any more of this revision's downgrade.
NO_LONGER = (
    "assignment and event tracking that names an experiment answer",
    "assignment and event tracking answer 500 too, because that revision",
    "every request that reads an experiment, assignment and event tracking "
    "among them; flag evaluation",
)
#: What a downgrade run that crosses this revision does to readers of
#: ``experiments``.
HOLDS = (
    "this revision's downgrade is its first step: it takes `experiments` and "
    "holds it until the run commits, so assignment, event tracking that names an "
    "experiment and the dashboard's experiment pages wait through every later "
    "wait of the run."
)

RUNBOOK_SECTION = "Rolling back past the decision criteria"
PAGE_SECTION = "`t2598_decision_criteria` adds the decision criteria columns"


def _flat(text: str) -> str:
    return " ".join(text.split())


def _sections(path) -> list:
    return _markdown_sections(path.read_text(encoding="utf-8"))


def _section(path, heading: str) -> str:
    """The section of *path* under *heading*, on one line."""
    (found,) = [s for s in _sections(path) if s.startswith(f"### {heading}\n")]
    return _flat(found)


@pytest.mark.parametrize(
    "said",
    [
        "An API rolled back with the database left as it is keeps both columns and "
        "what they hold: the release you roll back to names neither.",
        f"Downgrading below `{REVISION}` drops `{CRITERIA}`, every experiment's "
        f"decision criteria, and `{RECORD}`, every recorded decision.",
        "Every experiment stays. It does not refuse, and nothing restores them: an "
        "upgrade afterwards adds both columns empty.",
        "the release still serving " + FAILING,
        "The downgrade waits at most 0.5 s for `experiments`",
        "it stops with nothing changed, and is simply run again",
        HOLDS,
    ],
)
def test_the_runbooks_section_says_what_an_operator_must_know(said):
    assert said in _section(ROLLBACK_RUNBOOK, RUNBOOK_SECTION)


@pytest.mark.parametrize(
    "said",
    [
        "This revision adds two columns to `experiments`: `decision_criteria` "
        "(`jsonb`), how the experiment is to be judged, and `decision_record` "
        "(`jsonb`), the decision last recorded on it.",
        "Neither has a default, a check or an index.",
        "Nothing reads or writes either yet",
        "The previous release, 0.52.0, runs against this schema unchanged",
        "This upgrade waits at most 0.5 s for the lock it needs on `experiments`",
        "may wait up to 0.5 s while it waits for that lock",
        "stops the upgrade, every revision of it, with nothing applied: run it again.",
        "The downgrade drops both columns.",
        f"`{REVISION}`'s downgrade drops `{RECORD}`, every recorded decision, then "
        f"`{CRITERIA}`, every experiment's decision criteria.",
        "Every experiment stays. It does not refuse, and nothing restores them",
        "It waits at most 0.5 s for `experiments`",
        f"This revision's own `down_revision` is `{PARENT}`",
        HOLDS,
        "this release " + FAILING,
    ],
)
def test_the_migrations_pages_section_says_it_too(said):
    assert said in _section(MIGRATIONS_PAGE, PAGE_SECTION)


def test_the_migrations_pages_command_is_inline_and_undoes_this_revision_alone():
    """The section's command names this revision's ``down_revision``, in a
    sentence: the section adds no fenced block. The page's generic commands
    follow it under the same heading level; they are not its own."""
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
        f"drops `{CRITERIA}` and `{RECORD}`, {LOST}, and keeps every experiment",
        "does not refuse",
        "within 0.5 s on `experiments`",
        f"a downgrade to `{PARENT}` undoes it alone",
        "the release still serving answers `500` to the experiment list, to "
        "reading, creating, changing, pausing or cloning an experiment, and to "
        "computing its results; assignment, event tracking, flag evaluation and "
        "the ruleset are still answered",
    ):
        assert said in clause, said
    # The parent's clause, before it, adds nothing to what is still answered
    # for a release that carries this revision: the same routes are.
    before = flat[flat.index(f"From a release that carries `{PARENT}`, whose") : start]
    assert (
        "assignment, event tracking, flag evaluation and the ruleset are still "
        "answered ([Rolling back past the metric library]"
    ) in before
    assert REVISION not in before


#: The sentence each earlier section carries, after the one about
#: ``t2213_metric_library`` (whose downgrade is no longer the first).
FROM_THIS_RELEASE = (
    f"From a release that carries `{REVISION}`, it first runs that revision's "
    f"downgrade, which drops `{CRITERIA}` and `{RECORD}`, {LOST}"
)
FROM_THE_PARENT = f"From a release that carries `{PARENT}`, it also runs that"


def test_every_section_that_names_t2213_says_this_revision_is_undone_first():
    sections = [_flat(section) for section in _sections(MIGRATIONS_PAGE)]
    naming = [s for s in sections if FROM_THE_PARENT in s]
    assert len(naming) == 15, len(naming)
    for section in naming:
        assert FROM_THIS_RELEASE in section, section[:120]
        assert section.index(FROM_THE_PARENT) < section.index(FROM_THIS_RELEASE)
    flat = _flat(MIGRATIONS_PAGE.read_text(encoding="utf-8"))
    assert flat.count(FROM_THIS_RELEASE) == 16
    assert f"From a release that carries `{PARENT}`, it first runs" not in flat
    assert f"Past `{PARENT}` it first runs" not in flat
    assert (
        f"Past `{REVISION}` it first runs that revision's downgrade, which drops "
        f"`{CRITERIA}` and `{RECORD}`: {LOST}"
    ) in flat
    parent = _section(MIGRATIONS_PAGE, f"`{PARENT}` adds the metric library")
    assert FROM_THIS_RELEASE in parent
    assert (
        "and, from a release that carries no later revision, `docker compose exec "
        "api python -m alembic -c backend/app/db/alembic.ini downgrade "
        "t2217_alert_hooks` undoes this revision alone."
    ) in parent
    # It adds nothing to what the release still serving answers: assignment
    # and event tracking are still answered when this revision is undone too.
    assert (
        "Assignment, event tracking, flag evaluation and the ruleset are still "
        "answered."
    ) in parent
    assert f"From a release that carries `{REVISION}`, whose downgrade" not in parent


def test_the_runbooks_sections_below_it_say_it_runs_first():
    """The metric library's section says this one's downgrade runs before it
    (which adds nothing to what fails there: assignment and event tracking are
    still answered); traffic coverage's says this one takes ``experiments``
    first and holds it through every later wait."""
    library = _section(ROLLBACK_RUNBOOK, "Rolling back past the metric library")
    assert (
        f"From a release that carries `{REVISION}`, its downgrade runs before this "
        "one, in the same run ([Rolling back past the decision criteria]"
    ) in library
    assert (
        "Assignment, event tracking, flag evaluation and the ruleset are still "
        "answered."
    ) in library
    for path, heading in (
        (ROLLBACK_RUNBOOK, "Rolling back past traffic coverage"),
        (
            MIGRATIONS_PAGE,
            "`t1932_experiment_coverage` adds traffic coverage to each experiment",
        ),
    ):
        assert (
            f"From a release that carries `{REVISION}`, that revision takes "
            "`experiments` first, waiting at most 0.5 s for it, and holds it through "
            "all of them"
        ) in _section(path, heading), heading


def test_the_runbooks_current_schema_section_names_this_revision():
    section = _section(
        ROLLBACK_RUNBOOK, "The rolled-back API runs against the current schema"
    )
    assert (
        f"From a release that carries `{REVISION}` (its own `down_revision` is "
        f"`{PARENT}`), it also includes `{REVISION}`'s, which drops `{CRITERIA}` and "
        f"`{RECORD}`, {LOST}"
    ) in section


def test_the_workflows_help_says_what_the_downgrade_drops():
    """In the target's description, inside the clause about this revision; and
    in the refusal's text."""
    workflow = yaml.safe_load(DB_MIGRATE.read_text(encoding="utf-8"))
    # PyYAML reads the key ``on`` as the boolean True.
    description = workflow[True]["workflow_dispatch"]["inputs"]["target"]["description"]
    # The parent's clause names this revision first, in what it adds to what
    # fails; this revision's own clause is the one that undoes it.
    _, found, rest = description.partition(
        f"from a release that carries {REVISION} it first undoes that too"
    )
    assert found, "the clause about this revision is gone, or is not the first"
    clause, undone, _ = rest.partition(f"{PARENT} undoes it alone")
    assert undone, "the clause about this revision is gone"
    assert f"drops {CRITERIA} and {RECORD}, {LOST}, keeps every experiment" in clause
    assert "does not refuse" in clause, clause
    assert "at most 0.5 s for experiments" in clause, clause
    said = (
        "once it has committed, the release still serving answers 500 to the "
        "experiment list, to reading, creating, changing, pausing or cloning an "
        "experiment, and to computing its results, until the API is rolled back; "
        "assignment, event tracking, flag evaluation and the ruleset are still "
        "answered"
    )
    assert said in clause, clause
    assert "assignment and event tracking among them" not in clause, clause
    assert f"from a release that carries {PARENT} it also undoes that" in description
    # The parent's clause adds nothing for a release that carries this one.
    parent = description[
        description.index(f"from a release that carries {PARENT} it also undoes that") :
    ]
    parent = parent[: parent.index(f"from a release that carries {REVISION}")]
    assert (
        "assignment, event tracking, flag evaluation and the ruleset are still "
        "answered), and t2217_alert_hooks undoes it alone"
    ) in parent, parent
    text = DB_MIGRATE.read_text(encoding="utf-8")
    assert (
        f"from a release that carries {REVISION} first undoes that, dropping "
        f"{CRITERIA} and {RECORD}, {LOST}"
    ) in text


@pytest.mark.parametrize("path", [MIGRATIONS_PAGE, ROLLBACK_RUNBOOK, DB_MIGRATE])
def test_no_document_says_assignment_or_tracking_fails_on_this_downgrade(path):
    """Assignment and event tracking are answered once this revision's
    downgrade has committed (the migration test measures it), so no sentence
    that said they answer ``500`` because of it is left."""
    flat = _flat(path.read_text(encoding="utf-8")).replace("`", "")
    for said in NO_LONGER:
        assert said not in flat, (path.name, said)


#: How far after this revision's id each column's name must come, in
#: characters.
COLUMN_WINDOW = 300


def test_every_documented_target_that_crosses_this_revision_names_both_columns():
    """Each part of each document that names a downgrade target undoing this
    revision names both columns it drops beside this revision's id, not only a
    drop word (which is all the drop_column reader asks)."""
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
        for column in (CRITERIA, RECORD):
            assert re.search(rf"\b{REVISION}\b{window}\b{re.escape(column)}\b", flat), (
                where,
                column,
            )
