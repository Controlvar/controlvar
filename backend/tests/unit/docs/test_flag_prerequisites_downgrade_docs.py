"""What the documents say about undoing ``t2014_flag_prerequisites`` (#2014).

``test_documented_downgrade_targets.py`` reads ``drop_column`` calls only, and
this revision's downgrade drops a table, so nothing there holds a target that
crosses it. This file holds what an operator reads instead: what the
downgrade drops, that it refuses while any flag requires another and what to
do then, in each of the three documents (for the workflow, inside its clause
about this revision); its bound; what the release still serving answers once
the downgrade has committed (every flag evaluation reads the table, and so do
a flag delete and the prerequisites routes, #2014: the last two in the
runbook's and the page's sections only); what a release before the table's
readers does with it, and so the upgrade order;
and that every section about an earlier revision that names
``t2013_flag_approvals`` also says this one is undone before it
(``t1932_experiment_coverage``, #1932, is undone first now). The behaviour is
the one ``test_flag_prerequisites_migration.py`` measures.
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

REVISION = "t2014_flag_prerequisites"
PREVIOUS = "t2013_flag_approvals"

RUNBOOK_SECTION = "Rolling back past flag prerequisites"
PAGE_SECTION = "`t2014_flag_prerequisites` adds the flags each flag requires"

#: What the release still serving answers 500 to once the downgrade has
#: committed: the reads that evaluate a flag or list flags. The workflow's
#: clause says this much.
ANSWERED = (
    "every flag evaluation (one flag or a user's flags), flag list and ruleset request"
)
SERVING = (
    f"the release still serving answers `500` to {ANSWERED}, until the API is "
    "rolled back"
)
#: The rest of what reads the table, said in the runbook's and the page's
#: sections about this revision only (the workflow's clause is not changed).
ALSO_SERVING = "A flag delete and both prerequisites routes answer `500` then too."
#: What a release before the table's readers does with it (a rolling upgrade,
#: an image rolled back), and so the order of an upgrade.
OLDER_RELEASE = (
    "a release before 0.50.0 serves a flag without checking its prerequisites, "
    "and answers `500` to deleting a flag another flag requires, deleting nothing"
)
UPGRADE_ORDER = "add prerequisites only once every API task runs 0.50.0."


def _flat(text: str) -> str:
    return " ".join(text.split())


def _sections(path) -> list[str]:
    return _markdown_sections(path.read_text(encoding="utf-8"))


def _section(path, heading: str) -> str:
    """The section of *path* under *heading*, on one line."""
    (found,) = [s for s in _sections(path) if s.startswith(f"### {heading}\n")]
    return _flat(found)


@pytest.mark.parametrize(
    "said",
    [
        f"Downgrading below `{REVISION}` drops the table `flag_prerequisites`",
        "would serve every flag that requires another without its prerequisites",
        "So it refuses while any flag requires another flag: it names up to ten "
        "of those flags and how many more there are, and changes nothing.",
        "Clear each one's prerequisites first, while the release that stored them "
        "is still serving",
        "An empty table is dropped.",
        "waits at most 0.5 s for each lock it needs, on `feature_flags` and then "
        "on `flag_prerequisites`",
        "so flag reads wait until then",
        f"Once the downgrade has committed, {SERVING}. {ALSO_SERVING}",
        OLDER_RELEASE,
        UPGRADE_ORDER,
    ],
)
def test_the_runbooks_section_says_what_an_operator_must_know(said):
    assert said in _section(ROLLBACK_RUNBOOK, RUNBOOK_SECTION)


@pytest.mark.parametrize(
    "said",
    [
        "This revision adds the table `flag_prerequisites`",
        "It is empty after the upgrade: no flag requires another, and every flag "
        "answers as before.",
        "The previous release, 0.49.0, runs against this schema unchanged",
        "the database refuses to delete a flag that another flag requires",
        "This upgrade waits at most 0.5 s for `feature_flags`",
        "flag changes wait; flag reads do not",
        f"**The downgrade refuses while any flag requires another flag.** "
        f"`{REVISION}`'s downgrade drops `flag_prerequisites`",
        "it names up to ten of those flags and how many more there are, and "
        "changes nothing",
        "An empty table is dropped.",
        "waits at most 0.5 s for each lock it needs, on `feature_flags` and then "
        "on `flag_prerequisites`",
        f"This revision's own `down_revision` is `{PREVIOUS}`; from a release that "
        "carries no later revision, this undoes this revision alone:",
        f"Once the downgrade has committed, {SERVING}. {ALSO_SERVING}",
        OLDER_RELEASE[0].upper() + OLDER_RELEASE[1:],
        UPGRADE_ORDER,
    ],
)
def test_the_migrations_pages_section_says_it_too(said):
    assert said in _section(MIGRATIONS_PAGE, PAGE_SECTION)


def test_the_migrations_pages_command_undoes_this_revision_alone():
    """The section's command names this revision's ``down_revision``. The
    page's generic commands follow ``t1932_experiment_coverage``'s section now
    (#1932), which comes after this one."""
    (found,) = [
        s for s in _sections(MIGRATIONS_PAGE) if s.startswith(f"### {PAGE_SECTION}\n")
    ]
    assert "Roll back to a specific revision:" not in found
    commands = re.findall(r"(?m)^docker compose exec api .* downgrade (\S+)$", found)
    assert commands == [PREVIOUS]


def test_the_migrations_pages_history_names_this_revision_below_the_head():
    """``t1932_experiment_coverage`` (#1932) is the head the page shows now."""
    page = MIGRATIONS_PAGE.read_text(encoding="utf-8")
    assert (
        f"{PREVIOUS} -> {REVISION}, Flag prerequisites: the flags each flag requires\n"
    ) in page
    assert f"{REVISION} (head)" not in page
    assert f"\n{PREVIOUS} (head)\n" not in page


def test_the_migrations_pages_past_list_says_it_stops_too():
    flat = _flat(MIGRATIONS_PAGE.read_text(encoding="utf-8"))
    assert (
        f"Past `{REVISION}` it also runs that revision's downgrade, which drops "
        "the table `flag_prerequisites`. **So it also stops while any flag "
        "requires another flag**"
    ) in flat
    assert f"Past `{REVISION}` it first runs" not in flat
    assert f"Past `{PREVIOUS}` it also runs that revision's downgrade" in flat
    assert f"Past `{PREVIOUS}` it first runs" not in flat


def test_the_runbooks_target_bullet_says_it_for_this_revision():
    flat = _flat(ROLLBACK_RUNBOOK.read_text(encoding="utf-8"))
    start = flat.index(f"From a release that carries `{REVISION}`, whose")
    clause = flat[
        start : flat.index(
            " From a release that carries `t1932_experiment_coverage`, whose", start
        )
    ]
    for said in (
        f"undoes `{REVISION}` before all of these, `{PREVIOUS}` included",
        "drops the table `flag_prerequisites`, every flag's prerequisites",
        "so it refuses while any flag requires another flag: it names up to ten "
        "of those flags and changes nothing",
        "Clear their prerequisites first while the release that stored them is "
        "still serving",
        "within 0.5 s on `feature_flags` or `flag_prerequisites`",
        f"once it has committed, {SERVING}",
        f"a downgrade to `{PREVIOUS}` undoes it alone",
    ):
        assert said in clause, said


def test_every_place_that_says_what_is_answered_says_all_of_it():
    """The runbook says it twice: in its section, and in its clause about this
    revision where it lists the targets for the workflow; the page once.
    Cutting it from one place fails here."""
    said = {
        path.name: _flat(path.read_text(encoding="utf-8"))
        for path in (ROLLBACK_RUNBOOK, MIGRATIONS_PAGE)
    }
    assert {name: text.count(SERVING) for name, text in said.items()} == {
        "rollback-runbook.md": 2,
        "migrations.md": 1,
    }


#: The sentence each earlier section carries, after the one about
#: ``t2013_flag_approvals``. Neither downgrade is the first any more:
#: ``t1932_experiment_coverage``'s (#1932) is.
FROM_THIS_RELEASE = (
    f"From a release that carries `{REVISION}`, it also runs that revision's "
    "downgrade, which drops `flag_prerequisites`, every flag's prerequisites, "
    "and refuses while any flag requires another flag"
)
FROM_PREVIOUS = f"From a release that carries `{PREVIOUS}`, it also runs that"


def test_every_section_that_names_t2013_says_this_revision_is_undone_before_it():
    """Deleting the sentence from any one of these sections fails here."""
    sections = [_flat(s) for s in _sections(MIGRATIONS_PAGE)]
    naming = [s for s in sections if FROM_PREVIOUS in s]
    assert len(naming) == 10, len(naming)
    for section in naming:
        assert FROM_THIS_RELEASE in section, section[:120]
        assert section.index(FROM_PREVIOUS) < section.index(FROM_THIS_RELEASE)
    flat = _flat(MIGRATIONS_PAGE.read_text(encoding="utf-8"))
    assert f"From a release that carries `{PREVIOUS}`, it first runs" not in flat
    assert f"From a release that carries `{REVISION}`, it first runs" not in flat
    assert flat.count(FROM_THIS_RELEASE) == 11
    # The section about t2013_flag_approvals itself carries it too.
    t2013 = _section(
        MIGRATIONS_PAGE,
        "`t2013_flag_approvals` adds each environment's approval setting and the "
        "approval requests",
    )
    assert FROM_THIS_RELEASE in t2013


def test_the_runbooks_current_schema_section_names_this_revision():
    section = _section(
        ROLLBACK_RUNBOOK, "The rolled-back API runs against the current schema"
    )
    assert (
        f"From a release that carries `{REVISION}` (its own `down_revision` is "
        f"`{PREVIOUS}`), it also includes `{REVISION}`'s, which drops "
        "`flag_prerequisites`, every flag's prerequisites, and refuses while any "
        "flag requires another flag"
    ) in section


def test_the_runbooks_flag_approvals_section_says_this_one_runs_first():
    section = _section(ROLLBACK_RUNBOOK, "Rolling back past flag approvals")
    assert (
        f"From a release that carries `{REVISION}`, its downgrade runs before this "
        "one, in the same run. When it refuses, nothing of either revision is "
        "changed"
    ) in section


@pytest.mark.skipif(
    not DB_MIGRATE.is_file(), reason="this tree has no .github/workflows"
)
def test_the_workflows_help_says_what_the_downgrade_drops_and_refuses():
    """In the target's description, inside the clause about this revision,
    and in the text a refused target prints."""
    source = DB_MIGRATE.read_text(encoding="utf-8")
    workflow = yaml.safe_load(source)
    # PyYAML reads the key ``on`` as the boolean True.
    description = workflow[True]["workflow_dispatch"]["inputs"]["target"]["description"]
    _, _, rest = description.partition(f"from a release that carries {REVISION} ")
    clause, undone, _ = rest.partition(f"{PREVIOUS} undoes it alone")
    assert undone, "the clause about this revision is gone"
    assert "it also undoes that" in clause, clause
    assert "drops flag_prerequisites, every flag's prerequisites" in clause, clause
    assert "refuses while any flag requires another flag" in clause, clause
    assert "it names up to ten of those flags and changes nothing" in clause, clause
    assert "at most 0.5 s for each lock it needs" in clause, clause
    assert f"once it has committed, {SERVING}".replace("`", "") in clause, clause
    assert f"from a release that carries {PREVIOUS} it also undoes that" in description
    assert (
        f"from a release that carries {REVISION} also undoes that, dropping "
        "flag_prerequisites, every flag's prerequisites, refusing while any flag "
        "requires another flag"
    ) in source
