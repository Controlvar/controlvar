"""What the documents say about undoing ``t1932_experiment_coverage`` (#1932).

``test_documented_downgrade_targets.py`` already holds every documented target
that unapplies this revision to saying that its downgrade drops something (it
calls ``drop_column``). This file holds the rest of what an operator reads:
what the release still serving answers once the downgrade has committed, in
each of the three documents (for the workflow, inside its clause about this
revision), that nothing restores the values, the bound, and that the sections
about the revisions below it say this one is undone before them
(``t2598_decision_criteria``, #2598, is undone first now). The answers are the
ones
``test_experiment_coverage_migration.py::test_this_release_answers_500_where_it_reads_an_experiment_on_the_downgraded_schema``
measures. The undo command is given inline on the page, not in a block of its
own.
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
)

pytestmark = [pytest.mark.unit, pytest.mark.regression]

REVISION = "t1932_experiment_coverage"

#: What answers ``500``: every request that reads an experiment.
FAILING = (
    "every request that reads an experiment, until the API is rolled back: "
    "assignment, event tracking that names an experiment, the experiment list, "
    "reading, creating, changing, pausing or cloning an experiment, and computing "
    "its results"
)
#: And what is still answered.
STILL = "Flag evaluation and the ruleset are still answered"
#: Unless the run goes on below ``t2014_flag_prerequisites``: this release
#: reads that revision's table at every flag evaluation and for the ruleset
#: (#2014). Measured by
#: ``test_after_one_run_to_0_49_0s_heads_flag_evaluation_and_the_ruleset_answer_500_too``.
UNLESS = (
    STILL + ". After a downgrade that also undoes `t2014_flag_prerequisites`, one "
    "to 0.49.0's heads among them, they answer `500` too."
)
#: The sections about the revision below it, where this one runs first.
TOO = "assignment and event tracking answer `500` too"

RUNBOOK_SECTION = "Rolling back past traffic coverage"
PAGE_SECTION = "`t1932_experiment_coverage` adds traffic coverage to each experiment"
COMMAND = (
    "`docker compose exec api python -m alembic -c backend/app/db/alembic.ini "
    "downgrade t2014_flag_prerequisites`"
)


def _section(path, heading: str) -> str:
    """The section of *path* under *heading*, on one line."""
    (found,) = [
        section
        for section in _markdown_sections(path.read_text(encoding="utf-8"))
        if section.startswith(f"### {heading}\n")
    ]
    return " ".join(found.split())


def _paragraph(path, anchor: str) -> str:
    """The text of *path*, on one line, from where Step 2's Target bullet
    names *anchor* to the end of that line."""
    flat = " ".join(path.read_text(encoding="utf-8").split())
    start = flat.index(anchor)
    return flat[start : flat.index(" 3. Click", start)]


@pytest.mark.parametrize(
    "said",
    [
        "drops `experiments.coverage_percentage`, every experiment's traffic coverage",
        "It does not refuse, and nothing restores the values",
        "an upgrade afterwards adds the column at 100 on every experiment",
        "the release still serving answers `500` to " + FAILING,
        STILL,
        "waits at most 1 s for `experiments`",
    ],
)
def test_the_runbooks_section_says_what_an_operator_must_know(said):
    assert said in _section(ROLLBACK_RUNBOOK, RUNBOOK_SECTION)


@pytest.mark.parametrize(
    "said",
    [
        "drops `experiments.coverage_percentage`, and the check with it",
        "It does not refuse, and nothing restores the values",
        "an upgrade afterwards adds the column at 100 on every experiment",
        "this release answers `500` to " + FAILING,
        STILL,
        "waits at most 1 s for `experiments`",
        "This revision's own `down_revision` is `t2014_flag_prerequisites`",
        "From 0.49.0 that run is `t2013_flag_approvals`, `t2014_flag_prerequisites` "
        "and this revision, in that order, and it waits at most 2 seconds in all",
        "a write to `users` can wait up to 2 seconds at most, through all three "
        "waits, and a flag change up to 1.5 seconds, through the last two",
        "That wait is the run's last, so such a request waits about 1 second at the "
        "longest",
        "Every experiment reads 100 after the upgrade",
        "an experiment it creates, and a clone it makes, store 100",
    ],
)
def test_the_migrations_pages_section_says_it_too(said):
    assert said in _section(MIGRATIONS_PAGE, PAGE_SECTION)


#: What a run that also undoes earlier revisions does to a request that
#: reads an experiment, in both documents, word for word. The order is
#: ``test_experiment_coverage_migration.py``'s; the sum is the declared
#: bounds': 1 + (0.5 + 0.5) + (0.5 + 0.5 + 0.5).
ONE_RUN = (
    "A downgrade that also undoes an earlier revision is one run. It takes "
    "`experiments` first and holds it until it commits, so assignment, event "
    "tracking that names an experiment and the dashboard's experiment pages wait "
    "through every later wait of the run. To 0.49.0's heads that is about "
    "3.5 seconds at the longest: 1 second for `experiments`, then 0.5 seconds for "
    "each of `feature_flags` and `flag_prerequisites`, then 0.5 seconds for each of "
    "`flag_approval_requests`, `users` and `flag_environment_policies`. An SDK whose "
    "timeout is shorter serves its default experience meanwhile."
)


@pytest.mark.parametrize(
    "path, heading",
    [(ROLLBACK_RUNBOOK, RUNBOOK_SECTION), (MIGRATIONS_PAGE, PAGE_SECTION)],
    ids=["runbook", "page"],
)
def test_both_documents_say_a_longer_run_holds_experiments_until_it_commits(
    path, heading
):
    assert ONE_RUN in _section(path, heading)
    assert 1 + (0.5 + 0.5) + (0.5 + 0.5 + 0.5) == 3.5


@pytest.mark.parametrize(
    "path, heading",
    [(ROLLBACK_RUNBOOK, RUNBOOK_SECTION), (MIGRATIONS_PAGE, PAGE_SECTION)],
    ids=["runbook", "page"],
)
def test_both_documents_say_a_run_below_t2014_ends_flag_evaluation_too(path, heading):
    assert UNLESS in _section(path, heading)


def test_the_workflows_help_says_a_run_below_t2014_ends_flag_evaluation_too():
    workflow = yaml.safe_load(DB_MIGRATE.read_text(encoding="utf-8"))
    # PyYAML reads the key ``on`` as the boolean True.
    description = workflow[True]["workflow_dispatch"]["inputs"]["target"]["description"]
    assert (
        "flag evaluation and the ruleset are still answered, unless the run also "
        "undoes t2014_flag_prerequisites), and t2014_flag_prerequisites undoes it "
        "alone"
    ) in description


def test_the_page_gives_the_undo_command_inline_and_says_what_it_drops():
    section = _section(MIGRATIONS_PAGE, PAGE_SECTION)
    assert f"and drops every experiment's coverage: {COMMAND}." in section
    (raw,) = [
        s
        for s in _markdown_sections(MIGRATIONS_PAGE.read_text(encoding="utf-8"))
        if s.startswith(f"### {PAGE_SECTION}\n")
    ]
    # The page's general commands follow ``t2598_decision_criteria``' section
    # now (#2598), four sections after this one.
    assert "Roll back to a specific revision:" not in raw
    assert "```" not in raw


EDGE_CLIENT = MIGRATIONS_PAGE.parents[2] / "sdk" / "edge" / "src" / "client.ts"


def test_the_sdk_lines_the_page_cites_say_what_it_says():
    """The 0.50.0 paragraph cites the edge SDK's default timeout and what its
    ``getAssignment`` answers when the request fails, by file and line; a
    line that moved fails here, not silently on the page."""
    section = _section(MIGRATIONS_PAGE, PAGE_SECTION)
    assert "the edge SDK waits 500 ms by default (`sdk/edge/src/client.ts:44`)" in (
        section
    )
    assert (
        "its `getAssignment` then resolves to `null` (`sdk/edge/src/client.ts:329`)"
        in (section)
    )
    lines = EDGE_CLIENT.read_text(encoding="utf-8").splitlines()
    assert lines[43].startswith("const DEFAULT_TIMEOUT_MS = 500;"), lines[43]
    assert (lines[327].strip(), lines[328].strip()) == ("} catch {", "return null;")
    opened = max(n for n in range(328) if "async getAssignment(" in lines[n])
    # The catch is getAssignment's own: no other method starts in between.
    method = re.compile(r"^  (?:async )?[A-Za-z_]{1,40}\(")
    assert not [line for line in lines[opened + 1 : 327] if method.match(line)]


def test_the_runbooks_target_bullet_says_it_for_this_revision():
    clause = _paragraph(
        ROLLBACK_RUNBOOK, f"From a release that carries `{REVISION}`, whose"
    )
    for said in (
        "drops `experiments.coverage_percentage`, every experiment's traffic coverage",
        "does not refuse",
        "within 1 s on `experiments`",
        "undoes `t1932_experiment_coverage` before all of these, "
        "`t2014_flag_prerequisites` included",
        "a downgrade to `t2014_flag_prerequisites` undoes it alone",
        "the release still serving answers `500` to every request that reads an "
        "experiment, assignment and event tracking among them",
    ):
        assert said in clause, said


@pytest.mark.parametrize(
    "path, heading",
    [
        (ROLLBACK_RUNBOOK, "Rolling back past metric windows"),
        (
            MIGRATIONS_PAGE,
            "`t1934_metric_window` adds a conversion window to each metric",
        ),
        (ROLLBACK_RUNBOOK, "Rolling back past flag splits"),
        (
            MIGRATIONS_PAGE,
            "`t2012_flag_split` adds a split to each flag and each flag environment setting",
        ),
    ],
    ids=["runbook-t1934", "page-t1934", "runbook-t2012", "page-t2012"],
)
def test_the_sections_below_it_say_what_this_revision_adds_to_the_outage(path, heading):
    section = _section(path, heading)
    assert f"From a release that carries `{REVISION}`" in section
    assert TOO in section


#: The sentence each section about an earlier revision carries. This
#: revision's downgrade is not the first of the run any more:
#: ``t2598_decision_criteria``' (#2598) is.
FROM_THIS_RELEASE = (
    f"From a release that carries `{REVISION}`, it also runs that revision's "
    "downgrade, which drops `experiments.coverage_percentage`, every "
    "experiment's traffic coverage"
)
FROM_T2014 = "From a release that carries `t2014_flag_prerequisites`, it also runs that"


def test_every_section_about_an_earlier_revision_says_this_one_is_undone_too():
    """The eleven sections that name ``t2014_flag_prerequisites``' downgrade,
    ``t2013_flag_approvals``' own section among them, and
    ``t2014_flag_prerequisites``' own: twelve in all. Deleting the sentence
    from any one of them fails here."""
    sections = [
        " ".join(s.split())
        for s in _markdown_sections(MIGRATIONS_PAGE.read_text(encoding="utf-8"))
    ]
    naming = [s for s in sections if FROM_T2014 in s]
    assert len(naming) == 11, len(naming)
    for section in naming:
        assert FROM_THIS_RELEASE in section, section[:120]
        assert section.index(FROM_T2014) < section.index(FROM_THIS_RELEASE)
    flat = " ".join(MIGRATIONS_PAGE.read_text(encoding="utf-8").split())
    assert flat.count(FROM_THIS_RELEASE) == 12
    assert f"From a release that carries `{REVISION}`, it first runs" not in flat
    assert FROM_THIS_RELEASE in _section(
        MIGRATIONS_PAGE, "`t2014_flag_prerequisites` adds the flags each flag requires"
    )
    assert (
        f"Past `{REVISION}` it also runs that revision's downgrade, which drops "
        "`experiments.coverage_percentage`"
    ) in flat
    assert f"Past `{REVISION}` it first runs" not in flat


def test_the_runbooks_flag_prerequisites_section_says_this_one_runs_first():
    section = _section(ROLLBACK_RUNBOOK, "Rolling back past flag prerequisites")
    assert (
        f"From a release that carries `{REVISION}`, its downgrade runs before this "
        "one, in the same run. When this one refuses, nothing of either revision "
        "is changed, and every experiment keeps its coverage"
    ) in section


def test_the_runbooks_current_schema_section_names_this_revision():
    section = _section(
        ROLLBACK_RUNBOOK, "The rolled-back API runs against the current schema"
    )
    assert (
        f"From a release that carries `{REVISION}` (its own `down_revision` is "
        f"`t2014_flag_prerequisites`), it also includes `{REVISION}`'s, which drops "
        "`experiments.coverage_percentage`, every experiment's traffic coverage"
    ) in section


def test_the_workflows_help_says_what_the_release_still_serving_answers():
    """In the target's description, inside the clause about this revision."""
    workflow = yaml.safe_load(DB_MIGRATE.read_text(encoding="utf-8"))
    # PyYAML reads the key ``on`` as the boolean True.
    description = workflow[True]["workflow_dispatch"]["inputs"]["target"]["description"]
    _, _, rest = description.partition(f"from a release that carries {REVISION} ")
    clause, undone, _ = rest.partition("t2014_flag_prerequisites undoes it alone")
    assert undone, "the clause about this revision is gone"
    assert "it also undoes that" in clause, clause
    assert "drops experiments.coverage_percentage" in clause, clause
    assert "does not refuse" in clause, clause
    assert "at most 1 s for experiments" in clause, clause
    said = (
        "once it has committed, the release still serving answers 500 to every "
        "request that reads an experiment, assignment and event tracking among "
        "them, until the API is rolled back; flag evaluation and the ruleset are "
        "still answered"
    )
    assert said in clause, clause
