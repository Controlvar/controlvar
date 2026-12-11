"""What the documents say about undoing ``t2013_flag_approvals`` (#2013).

``test_documented_downgrade_targets.py`` reads ``drop_column`` calls only, and
this revision's downgrade drops two tables, so nothing there holds a target
that crosses it. This file holds what an operator reads instead: what the
downgrade drops and that it does not refuse, in each of the three documents
(for the workflow, inside its clause about this revision); its bound; and that
every section about an earlier revision that names ``t1934_metric_window``
also says this one is undone before it (``t2014_flag_prerequisites``, #2014,
is undone first now). The behaviour is the one
``test_flag_approvals_migration.py`` measures.

And what the release still serving answers once the downgrade has committed
(every route that reads the approval tables answers 500 until the API is
rolled back), in each of the three documents, the runbook twice: the
behaviour ``test_flag_approval_refusals.py`` and
``test_flag_approval_requests.py`` measure with the tables gone. A run that
undoes this revision has undone ``t2014_flag_prerequisites`` first, so the
documents say flag evaluation, flag lists and the ruleset answer 500 as well:
``test_flag_prerequisites_migration.py`` measures that run.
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

REVISION = "t2013_flag_approvals"
TABLES = "`flag_environment_policies` and `flag_approval_requests`"
#: The downgrade's own sentence, in every document.
LOST = (
    "every environment becomes unprotected and pending approval requests are "
    "lost; their audit entries stay"
)

RUNBOOK_SECTION = "Rolling back past flag approvals"
PAGE_SECTION = (
    "`t2013_flag_approvals` adds each environment's approval setting and the "
    "approval requests"
)


def _flat(text: str) -> str:
    return " ".join(text.split())


def _section(path, heading: str) -> str:
    """The section of *path* under *heading*, on one line."""
    (found,) = [
        section
        for section in _markdown_sections(path.read_text(encoding="utf-8"))
        if section.startswith(f"### {heading}\n")
    ]
    return _flat(found)


@pytest.mark.parametrize(
    "said",
    [
        f"Downgrading below `{REVISION}` drops the tables {TABLES}: {LOST}.",
        "It does not refuse, and nothing restores them",
        "an upgrade afterwards creates both tables empty, and no environment requires "
        "approval",
        "waits at most 0.5 s for each lock it needs",
        "flag reads and every read of `users` wait until then",
    ],
)
def test_the_runbooks_section_says_what_an_operator_must_know(said):
    assert said in _section(ROLLBACK_RUNBOOK, RUNBOOK_SECTION)


@pytest.mark.parametrize(
    "said",
    [
        f"`{REVISION}`'s downgrade drops `flag_approval_requests` and "
        f"`flag_environment_policies`: {LOST}.",
        "It does not refuse, and nothing restores them",
        "waits at most 0.5 s for each lock it needs",
        "This revision's own `down_revision` is `t1934_metric_window`; from a "
        "release that carries no later revision, this undoes this revision alone:",
        "Both are empty after the upgrade: no environment requires approval",
        "This upgrade waits at most 0.5 s for each of `users` and `feature_flags`, "
        "1 s in all",
    ],
)
def test_the_migrations_pages_section_says_it_too(said):
    assert said in _section(MIGRATIONS_PAGE, PAGE_SECTION)


def test_the_migrations_pages_command_undoes_this_revision_alone():
    """The section's command names this revision's ``down_revision``. The
    page's generic commands follow ``t2014_flag_prerequisites``' section now
    (#2014), which comes after this one."""
    (found,) = [
        section
        for section in _markdown_sections(MIGRATIONS_PAGE.read_text(encoding="utf-8"))
        if section.startswith(f"### {PAGE_SECTION}\n")
    ]
    assert "Roll back to a specific revision:" not in found
    commands = re.findall(r"(?m)^docker compose exec api .* downgrade (\S+)$", found)
    assert commands == ["t1934_metric_window"]


def test_the_runbooks_target_bullet_says_it_for_this_revision():
    flat = _flat(ROLLBACK_RUNBOOK.read_text(encoding="utf-8"))
    start = flat.index(f"From a release that carries `{REVISION}`, whose")
    clause = flat[start : flat.index(" Until the API is rolled back", start)]
    for said in (
        f"undoes `{REVISION}` before all of these, `t1934_metric_window` included",
        f"drops the tables {TABLES}: {LOST}",
        "it does not refuse",
        "within 0.5 s on `flag_approval_requests`, `feature_flags`, `users` or "
        "`flag_environment_policies`",
        "a downgrade to `t1934_metric_window` undoes it alone",
    ):
        assert said in clause, said


#: The sentence each earlier section carries, after the one about
#: ``t1934_metric_window``. Neither downgrade is the first any more:
#: ``t2014_flag_prerequisites``' (#2014) is.
FROM_THIS_RELEASE = (
    f"From a release that carries `{REVISION}`, it also runs that revision's "
    f"downgrade, which drops {TABLES}, every environment's approval setting and "
    "every approval request"
)
FROM_T1934 = "From a release that carries `t1934_metric_window`, it also runs that"


def test_every_section_that_names_t1934_says_this_revision_is_undone_before_it():
    sections = [
        _flat(section)
        for section in _markdown_sections(MIGRATIONS_PAGE.read_text(encoding="utf-8"))
    ]
    naming = [s for s in sections if FROM_T1934 in s]
    assert len(naming) == 9, len(naming)
    for section in naming:
        assert FROM_THIS_RELEASE in section, section[:120]
        assert section.index(FROM_T1934) < section.index(FROM_THIS_RELEASE)
    # ``t2213_metric_library``'s downgrade (#2213), the first of the run now,
    # drops another column of ``metrics``: the conversion window's is named.
    assert (
        "it first runs that revision's downgrade, which drops `metrics.conv"
        not in _flat(MIGRATIONS_PAGE.read_text(encoding="utf-8"))
    )
    t1934 = _section(
        MIGRATIONS_PAGE, "`t1934_metric_window` adds a conversion window to each metric"
    )
    assert FROM_THIS_RELEASE in t1934


def test_the_runbooks_current_schema_section_names_this_revision():
    section = _section(
        ROLLBACK_RUNBOOK, "The rolled-back API runs against the current schema"
    )
    assert (
        f"From a release that carries `{REVISION}` (its own `down_revision` is "
        f"`t1934_metric_window`), it also includes `{REVISION}`'s, which drops "
        "`flag_environment_policies` and `flag_approval_requests`"
    ) in section


@pytest.mark.skipif(
    not DB_MIGRATE.is_file(), reason="this tree has no .github/workflows"
)
def test_the_workflows_help_says_what_the_downgrade_drops():
    """In the target's description, inside the clause about this revision."""
    workflow = yaml.safe_load(DB_MIGRATE.read_text(encoding="utf-8"))
    # PyYAML reads the key ``on`` as the boolean True.
    description = workflow[True]["workflow_dispatch"]["inputs"]["target"]["description"]
    _, _, rest = description.partition(f"from a release that carries {REVISION} ")
    clause, undone, _ = rest.partition("t1934_metric_window undoes it alone")
    assert undone, "the clause about this revision is gone"
    assert "drops flag_environment_policies and flag_approval_requests" in clause
    assert LOST in clause, clause
    assert "does not refuse" in clause, clause
    assert "at most 0.5 s for each lock it needs" in clause, clause
    assert "it also undoes that" in clause, clause
    assert "from a release that carries t1934_metric_window it also undoes that" in (
        description
    )


#: What the release still serving answers once the downgrade has committed,
#: as the sections say it.
SERVING = (
    "Once the downgrade has committed, the release still serving answers `500` to "
    "every approval request route, to the environment list and to every flag "
    "change it checks for approval, until the API is rolled back: a flag's update, "
    "delete and status changes, a create that turns the flag on, a bulk toggle, a "
    "change or promotion in an environment, and a rollout schedule's activation, "
    "manual advance and changes to it or its stages.",
    "Reading one flag, unarchiving a flag, a superuser's rollback and the other "
    "rollout schedule routes are still answered.",
    "Flag evaluation, flag lists and the ruleset are not: "
    "`t2014_flag_prerequisites` is undone before this revision, and they answer "
    "`500` once it is.",
)
#: The three it answers `500` to, however the sentence around them goes.
ANSWERED = (
    "every approval request route, to the environment list and to every flag "
    "change it checks for approval"
)
#: As the workflow's target list says it, in the runbook and in the workflow.
SHORT = (
    "the release still serving answers `500` to every approval request route, to "
    "the environment list and to every flag change it checks for approval",
    "one flag is still read, but flag evaluation, flag lists and the ruleset "
    "answer `500` too, because `t2014_flag_prerequisites` is undone first",
)


@pytest.mark.parametrize("said", SERVING)
def test_the_runbooks_section_says_what_the_release_still_serving_answers(said):
    assert said in _section(ROLLBACK_RUNBOOK, RUNBOOK_SECTION)


@pytest.mark.parametrize("said", SERVING)
def test_the_migrations_pages_section_says_what_the_release_still_serving_answers(
    said,
):
    assert said in _section(MIGRATIONS_PAGE, PAGE_SECTION)


def test_the_runbooks_target_bullet_says_what_the_release_still_serving_answers():
    flat = _flat(ROLLBACK_RUNBOOK.read_text(encoding="utf-8"))
    start = flat.index(f"From a release that carries `{REVISION}`, whose")
    clause = flat[start : flat.index("From a release that carries `t2014", start)]
    for said in SHORT:
        assert said in clause, said


def test_every_place_that_says_what_is_answered_says_it_once_each():
    """The runbook says it twice, in its section and in the workflow's target
    list; the migrations page once."""
    said = {
        path.name: _flat(path.read_text(encoding="utf-8"))
        for path in (ROLLBACK_RUNBOOK, MIGRATIONS_PAGE)
    }
    assert {name: text.count(ANSWERED) for name, text in said.items()} == {
        "rollback-runbook.md": 2,
        "migrations.md": 1,
    }


@pytest.mark.skipif(
    not DB_MIGRATE.is_file(), reason="this tree has no .github/workflows"
)
def test_the_workflows_help_says_what_the_release_still_serving_answers():
    """In the target's description, inside the clause about this revision."""
    workflow = yaml.safe_load(DB_MIGRATE.read_text(encoding="utf-8"))
    # PyYAML reads the key ``on`` as the boolean True.
    description = workflow[True]["workflow_dispatch"]["inputs"]["target"]["description"]
    _, _, rest = description.partition(f"from a release that carries {REVISION} ")
    clause, undone, _ = rest.partition("t1934_metric_window undoes it alone")
    assert undone, "the clause about this revision is gone"
    answers, still = (said.replace("`", "") for said in SHORT)
    assert f"once it has committed, {answers}, until the API is rolled back" in clause
    assert still in clause, clause
