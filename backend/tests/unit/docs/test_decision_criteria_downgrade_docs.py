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
names ``t2213_metric_library`` also says this one is undone too (before it;
since #2599, ``t2599_metric_kinds`` is undone first).

Undoing it adds to what fails there. Each paragraph about what the release
still serving answers tells the operator to plan for every request that reads
an experiment to answer ``500`` (guidance: "every" cannot be pinned), names as
failing only what the migration test's ``FAILING`` holds (split URL assignment
in a full-profile image only, ``FAILING_IN_FULL``), names as still answered
exactly its ``ANSWERED``, and does not count on a cached results answer. The
``t2213_metric_library`` sections keep "still answered" and the cached answers
for a downgrade that undoes that revision alone. The behaviour is the one
``test_decision_criteria_migration.py`` measures.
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
#: The guidance each paragraph gives about what answers ``500`` once this
#: revision's downgrade has committed. Every text below is compared without
#: backticks.
PLAN_FOR = (
    "plan for every request that reads an experiment to answer 500 until the "
    "API is rolled back"
)
#: What this revision's own sections name as failing: each one is in the
#: migration test's ``FAILING``, and split URL assignment in
#: ``FAILING_IN_FULL``.
FAILING = (
    "answers 500 to the experiment list, to reading, creating, changing, "
    "pausing or cloning an experiment, to computing its results through "
    "GET /api/v1/results/{experiment_id} or "
    "GET /api/v1/experiments/{experiment_id}/results (do not count on a cached "
    "answer), to a user's assignments (GET /api/v1/tracking/assignments/{user_id}), "
    "to an error report that names an experiment (POST /api/v1/tracking/errors "
    "with an experiment_key) and, in a full-profile image, to split URL "
    "assignment (POST /api/v1/tracking/split-url/assign)."
)
#: The same, in the runbook's target bullet and the workflow's help.
FAILING_SHORT = (
    "answers 500 to the experiment list, to reading, creating, changing, "
    "pausing or cloning an experiment, to computing its results (do not count "
    "on a cached answer), to a user's assignments, to an error report that "
    "names an experiment and, in a full-profile image, to split URL assignment; "
)
#: What every document names as still answered: exactly the migration test's
#: ``ANSWERED``.
ANSWERED = (
    "POST /api/v1/tracking/assign, POST /api/v1/tracking/assign/batch, "
    "POST /api/v1/tracking/track, POST /api/v1/tracking/batch, "
    "GET /api/v1/feature-flags/evaluate/{key} and GET /api/v1/sdk/ruleset are "
    "still answered"
)
#: What each ``t2213_metric_library`` section says for a release that carries
#: this revision: at ``t2217_alert_hooks`` the results routes answer ``500``
#: (``FAILING`` at that target), and a cached answer is not counted on.
FROM_THIS_RELEASE_ANSWERS = (
    "From a release that carries " + REVISION + ", " + PLAN_FOR + ": both "
    "results routes answer 500 (do not count on a cached answer), and so do a "
    "user's assignments (GET /api/v1/tracking/assignments/{user_id}), an error "
    "report that names an experiment (POST /api/v1/tracking/errors with an "
    "experiment_key) and, in a full-profile image, split URL assignment "
    "(POST /api/v1/tracking/split-url/assign); " + ANSWERED
)
#: And what it keeps for a downgrade that undoes ``t2213_metric_library``
#: alone: "still answered", and the cached answers. Its tail, after the words
#: that name the revision.
WHEN_ALONE = (
    " alone, and then GET /api/v1/results/{experiment_id} and "
    "GET /api/v1/experiments/{experiment_id}/results still serve an answer they "
    "cached before the downgrade until it expires"
)
#: Its head.
STILL_WHEN = (
    "Assignment, event tracking, flag evaluation and the ruleset are still "
    "answered when the downgrade undoes "
)
#: What no document may say any more of this revision's downgrade: that
#: assignment and event tracking fail (they are answered), or that everything
#: but the experiment routes and the results is.
NO_LONGER = (
    "assignment and event tracking that names an experiment answer",
    "assignment and event tracking answer 500 too, because that revision",
    "every request that reads an experiment, assignment and event tracking "
    "among them; flag evaluation",
    "and to computing its results, until the API is rolled back. Assignment, "
    "event tracking, flag evaluation and the ruleset are still answered.",
    "assignment, event tracking, flag evaluation and the ruleset are still "
    "answered ([Rolling back past the decision criteria]",
    "assignment, event tracking, flag evaluation and the ruleset are still "
    "answered), and t2213_metric_library undoes it alone",
    "still answered ([Rolling back past the metric library]",
    "still answered), and t2217_alert_hooks undoes it alone",
)
#: What a downgrade run that crosses this revision does to readers of
#: ``experiments``: its first step from a release that carries no later
#: revision (``t2599_metric_kinds``, #2599, takes ``experiments`` first from
#: one that does).
HOLDS = (
    "this revision's downgrade is its first step when the release carries no "
    "later revision: it takes `experiments` and holds it until the run commits, "
    "so assignment, event tracking that names an experiment and the dashboard's "
    "experiment pages wait through every later wait of the run."
)
#: The later revision of 0.53.0 (#2599), whose downgrade runs first from a
#: release that carries it.
LATER = "t2599_metric_kinds"

RUNBOOK_SECTION = "Rolling back past the decision criteria"
PAGE_SECTION = "`t2598_decision_criteria` adds the decision criteria columns"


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


@pytest.mark.parametrize(
    "said",
    [
        "An API rolled back with the database left as it is keeps both columns and "
        "what they hold: the release you roll back to names neither.",
        f"Downgrading below `{REVISION}` drops `{CRITERIA}`, every experiment's "
        f"decision criteria, and `{RECORD}`, every recorded decision.",
        "Every experiment stays. It does not refuse, and nothing restores them: an "
        "upgrade afterwards adds both columns empty.",
        "Once the downgrade has committed, "
        + PLAN_FOR
        + ": the release still serving "
        + FAILING,
        ANSWERED + ".",
        "The downgrade waits at most 0.5 s for `experiments`",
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
    """What is still answered is named route by route, and nothing says that
    all of assignment is: a user's assignments answer ``500``."""
    section = _plain(_section(path, heading))
    assert section.count("still answered") == 1, section
    assert "assignment, event tracking, flag evaluation" not in section.lower()


@pytest.mark.parametrize(
    "said",
    [
        "This revision adds two columns to `experiments`: `decision_criteria` "
        "(`jsonb`), how the experiment is to be judged, and `decision_record` "
        "(`jsonb`), the decision last recorded on it.",
        "Neither has a default, a check or an index.",
        "After the upgrade both are empty on every experiment.",
        "A create or a draft's update that sends `decision_criteria` writes it, "
        "and a clone copies it; recording a decision (`POST "
        "/api/v1/experiments/{experiment_id}/decision`, beta) alone writes "
        "`decision_record`.",
        "The results read `decision_criteria`, and an experiment whose criteria "
        "are empty is answered as before; nothing reads `decision_record`.",
        "The previous release, 0.52.0, runs against this schema unchanged",
        "This upgrade waits at most 0.5 s for the lock it needs on `experiments`",
        # #2599: the waits of t2599_metric_kinds, which 0.53.0's upgrade runs
        # next, come inside this revision's hold.
        "It then holds that lock until the upgrade commits, and 0.53.0's upgrade "
        f"runs `{LATER}` after it, whose waits for `metrics` and `library_metrics` "
        "come inside that hold: assignment and every other read of `experiments` "
        "may wait up to 1.25 s in all, 0.5 s while this revision waits for its "
        f"lock and 0.75 s while `{LATER}` waits for its two",
        "stops the upgrade, every revision of it, with nothing applied: run it again.",
        "The downgrade drops both columns.",
        f"`{REVISION}`'s downgrade drops `{RECORD}`, every recorded decision, then "
        f"`{CRITERIA}`, every experiment's decision criteria.",
        "Every experiment stays. It does not refuse, and nothing restores them",
        "It waits at most 0.5 s for `experiments`",
        f"This revision's own `down_revision` is `{PARENT}`",
        HOLDS,
        "Once the downgrade has committed, " + PLAN_FOR + ": this release " + FAILING,
        ANSWERED + ". Start the previous release straight after the downgrade.",
    ],
)
def test_the_migrations_pages_section_says_it_too(said):
    assert _plain(said) in _plain(_section(MIGRATIONS_PAGE, PAGE_SECTION))


def test_the_migrations_pages_command_is_inline_and_undoes_this_revision_alone():
    """The section's command names this revision's ``down_revision``, in a
    sentence, from a release that carries no later revision: the section adds
    no fenced block. The page's generic commands follow
    ``t2599_metric_kinds``' section now (#2599), the next one."""
    (own,) = [
        s for s in _sections(MIGRATIONS_PAGE) if s.startswith(f"### {PAGE_SECTION}\n")
    ]
    assert "Roll back to a specific revision:" not in own
    assert "from a release that carries no later revision" in _flat(own)
    assert "```" not in own and "~~~" not in own
    commands = re.findall(
        r"`docker compose exec api python -m alembic -c backend/app/db/alembic\.ini "
        r"downgrade (\S{1,64})`",
        _flat(own),
    )
    assert commands == [PARENT]
    # From this tree, which carries t2599_metric_kinds (#2599), the command
    # undoes that revision first; from a release that carries no later
    # revision, this one alone (the section says so).
    assert unapplied(_script(), PARENT) == [LATER, REVISION]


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
    ):
        assert said in clause, said
    assert (
        "Once it has committed, "
        + PLAN_FOR
        + ": the release still serving "
        + FAILING_SHORT
        + ANSWERED
        + " ([Rolling back past the decision criteria]"
    ) in _plain(clause)
    # The parent's clause, before it, keeps "still answered" for a run that
    # does not undo this revision too: one that does adds to what fails.
    before = flat[flat.index(f"From a release that carries `{PARENT}`, whose") : start]
    assert (
        "assignment, event tracking, flag evaluation and the ruleset are still "
        f"answered, unless the run also undoes `{REVISION}` "
        "([Rolling back past the metric library]"
    ) in before
    assert before.count(REVISION) == 1


#: The sentence each earlier section carries, after the one about
#: ``t2213_metric_library`` (whose downgrade is no longer the first). Since
#: #2599 it is "also runs": ``t2599_metric_kinds``' sentence, after it, says
#: "first runs" (``test_metric_kinds_downgrade_docs.py``).
FROM_THIS_RELEASE = (
    f"From a release that carries `{REVISION}`, it also runs that revision's "
    f"downgrade, which drops `{CRITERIA}` and `{RECORD}`, {LOST}"
)
FROM_THE_PARENT = f"From a release that carries `{PARENT}`, it also runs that"


def test_every_section_that_names_t2213_says_this_revision_is_undone_too():
    sections = [_flat(section) for section in _sections(MIGRATIONS_PAGE)]
    naming = [s for s in sections if FROM_THE_PARENT in s]
    assert len(naming) == 15, len(naming)
    for section in naming:
        assert FROM_THIS_RELEASE in section, section[:120]
        assert section.index(FROM_THE_PARENT) < section.index(FROM_THIS_RELEASE)
    flat = _flat(MIGRATIONS_PAGE.read_text(encoding="utf-8"))
    assert flat.count(FROM_THIS_RELEASE) == 16
    assert f"From a release that carries `{PARENT}`, it first runs" not in flat
    assert f"From a release that carries `{REVISION}`, it first runs" not in flat
    assert f"Past `{PARENT}` it first runs" not in flat
    assert (
        f"Past `{REVISION}` it also runs that revision's downgrade, which drops "
        f"`{CRITERIA}` and `{RECORD}`: {LOST}"
    ) in flat
    parent = _section(MIGRATIONS_PAGE, f"`{PARENT}` adds the metric library")
    assert FROM_THIS_RELEASE in parent
    assert (
        "and, from a release that carries no later revision, `docker compose exec "
        "api python -m alembic -c backend/app/db/alembic.ini downgrade "
        "t2217_alert_hooks` undoes this revision alone."
    ) in parent
    # What the release still serving answers: "still answered" and the cached
    # answers only when the run undoes that revision alone; from a release that
    # carries this one, what fails is named and the rest is planned for.
    plain = _plain(parent)
    assert STILL_WHEN + "this revision" + WHEN_ALONE in plain
    assert FROM_THIS_RELEASE_ANSWERS + f" (see [{REVISION}](#{REVISION}-adds-" in plain
    assert f"From a release that carries `{REVISION}`, whose downgrade" not in parent


def test_the_runbooks_sections_below_it_say_it_runs_first():
    """The metric library's section says this one's downgrade runs before it,
    and what that adds to what fails there (it keeps "still answered" and the
    cached answers for a downgrade that undoes that revision alone); traffic
    coverage's says this one takes ``experiments`` first and holds it through
    every later wait."""
    library = _section(ROLLBACK_RUNBOOK, "Rolling back past the metric library")
    assert (
        f"From a release that carries `{REVISION}`, its downgrade runs before this "
        "one, in the same run ([Rolling back past the decision criteria]"
    ) in library
    plain = _plain(library)
    assert STILL_WHEN + PARENT + WHEN_ALONE in plain
    assert (
        FROM_THIS_RELEASE_ANSWERS + " ([Rolling back past the decision criteria]"
    ) in plain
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
        f"from a release that carries {REVISION} it also undoes that,"
    )
    assert found, "the clause about this revision is gone"
    clause, undone, _ = rest.partition(f"{PARENT} undoes it alone")
    assert undone, "the clause about this revision is gone"
    assert f"drops {CRITERIA} and {RECORD}, {LOST}, keeps every experiment" in clause
    assert "does not refuse" in clause, clause
    assert "at most 0.5 s for experiments" in clause, clause
    said = (
        "once it has committed, "
        + PLAN_FOR
        + ": the release still serving "
        + FAILING_SHORT
        + ANSWERED
        + ")"
    )
    assert said in clause, clause
    assert "assignment and event tracking among them" not in clause, clause
    assert f"from a release that carries {PARENT} it also undoes that" in description
    # The parent's clause keeps "still answered" for a run that does not undo
    # this revision too.
    parent = description[
        description.index(f"from a release that carries {PARENT} it also undoes that") :
    ]
    parent = parent[: parent.index(f"from a release that carries {REVISION}")]
    assert (
        "assignment, event tracking, flag evaluation and the ruleset are still "
        f"answered, unless the run also undoes {REVISION}), and t2217_alert_hooks "
        "undoes it alone"
    ) in parent, parent
    text = DB_MIGRATE.read_text(encoding="utf-8")
    assert (
        f"from a release that carries {REVISION} also undoes that, dropping "
        f"{CRITERIA} and {RECORD}, {LOST}"
    ) in text


@pytest.mark.parametrize("path", [MIGRATIONS_PAGE, ROLLBACK_RUNBOOK, DB_MIGRATE])
def test_no_document_says_assignment_or_tracking_fails_on_this_downgrade(path):
    """Assigning users and event tracking are answered once this revision's
    downgrade has committed (the migration test measures it), so no sentence
    that said they answer ``500`` because of it is left; and a user's
    assignments, an error report that names an experiment and split URL
    assignment answer ``500``, so no sentence that said everything but the
    experiment routes and the results is still answered is left either."""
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
