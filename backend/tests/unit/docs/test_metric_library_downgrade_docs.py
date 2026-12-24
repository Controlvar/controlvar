"""What the documents say about undoing ``t2213_metric_library`` (#2213).

``test_documented_downgrade_targets.py`` reads ``drop_column`` calls only, so it
holds every documented target that crosses this revision to saying that its
downgrade drops something (it drops ``metrics.library_metric_id``), but not to
naming the table it also drops. This file holds that by name, in each of the
three documents, and the rest of what an operator reads: what the downgrade
drops and that it does not refuse, its bounds, the waits the upgrade puts on
readers of ``metrics``, what the release still serving answers once the
downgrade has committed, the library's routes included (for the workflow,
inside its clause about this revision), what writes the table and the column,
what the previous release does to a draft's links when it saves its metrics,
and that every section about an earlier revision that names
``t2217_alert_hooks`` also says this one is undone before it
(``t2598_decision_criteria``, #2598, is undone first now). The behaviour is
the one ``test_metric_library_migration.py`` measures.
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

REVISION = "t2213_metric_library"
#: The revision this one extends: the documented way to undo this one alone.
#: One constant, so a re-point changes this line.
PARENT = "t2217_alert_hooks"
TABLE = "library_metrics"
COLUMN = "metrics.library_metric_id"
#: What the downgrade loses, in every document.
LOST = "every metric's link to a library metric and every library metric"
#: What answers ``500`` once the downgrade has committed.
FAILING = (
    "the experiment list, to reading, creating, changing, pausing or cloning an "
    "experiment, and to computing its results"
)
#: What the two results routes, and with ``CACHE_ENABLED`` the experiment's
#: daily results, still serve.
CACHED = (
    "`GET /api/v1/results/{experiment_id}` and "
    "`GET /api/v1/experiments/{experiment_id}/results` still serve an answer "
    "they cached before the downgrade until it expires (5 minutes for a running "
    "experiment, 24 hours otherwise), and with `CACHE_ENABLED` on (it is off by "
    "default) so does the experiment's `daily-results`, for an hour."
)
STILL = "ssignment, event tracking, flag evaluation and the ruleset are still answered"
#: The library's own routes once the downgrade has committed.
LIBRARY_ROUTES = "The metric library's routes answer `500` too."
#: What the release rolled back to does to a draft's links when it saves the
#: draft's metrics (the runbook's words).
DRAFT_LINKS = (
    "A draft whose metrics that release saves loses their links: it writes each "
    "metric with every field it is sent and no link. Only a draft's metrics can "
    "be saved, and nothing stops it."
)

RUNBOOK_SECTION = "Rolling back past the metric library"
PAGE_SECTION = "`t2213_metric_library` adds the metric library"


def _flat(text: str) -> str:
    return " ".join(text.split())


def _page_section() -> str:
    """This revision's section of the migrations page, as written."""
    (found,) = [
        section
        for section in _markdown_sections(MIGRATIONS_PAGE.read_text(encoding="utf-8"))
        if section.startswith(f"### {PAGE_SECTION}\n")
    ]
    return found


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
        "An API rolled back with the database left as it is keeps the library and "
        "every link",
        f"Downgrading below `{REVISION}` drops `{COLUMN}`, every metric's link to a "
        f"library metric, and the table `{TABLE}`, every library metric.",
        "Every metric stays. It does not refuse, and nothing restores them",
        "the release still serving answers `500` to " + FAILING,
        "until the API is rolled back",
        LIBRARY_ROUTES,
        DRAFT_LINKS,
        "A" + STILL,
        CACHED,
        "waits at most 0.5 s for `metrics`",
        "then at most 0.25 s for `library_metrics`",
    ],
)
def test_the_runbooks_section_says_what_an_operator_must_know(said):
    assert said in _section(ROLLBACK_RUNBOOK, RUNBOOK_SECTION)


@pytest.mark.parametrize(
    "said",
    [
        f"`{REVISION}`'s downgrade drops `{COLUMN}`, every metric's link to a "
        f"library metric, then the table `{TABLE}`, every library metric.",
        "The downgrade drops the library and every link.",
        "Every metric stays. It does not refuse, and nothing restores them",
        "The metric library's routes (beta) write the table, and an experiment's "
        "create, a draft's `PUT` and a clone write the column, as they are sent",
        "no result reads either",
        "The previous release, 0.50.0, runs against this schema unchanged",
        "A draft whose metrics it saves, during the rolling upgrade or after the "
        "API alone is rolled back, loses their links: it writes each metric with "
        "every field it is sent and no link. Only a draft's metrics can be saved, "
        "and nothing stops it.",
        LIBRARY_ROUTES,
        "Readers of `metrics` may wait up to 0.5 s while it waits for that lock.",
        "A session that holds `metrics` for longer stops the whole 0.51.0 upgrade, "
        "every revision of it, with nothing applied: run it again.",
        "0.75 s in all",
        "It waits at most 0.5 s for `metrics`, then at most 0.25 s for "
        "`library_metrics`",
        "this release answers `500` to " + FAILING,
        "A" + STILL,
        CACHED,
        f"This revision's own `down_revision` is `{PARENT}`",
    ],
)
def test_the_migrations_pages_section_says_it_too(said):
    assert said in _section(MIGRATIONS_PAGE, PAGE_SECTION)


def test_the_migrations_pages_command_is_inline_and_undoes_this_revision_alone():
    """The section's command names this revision's ``down_revision``, in a
    sentence, from a release that carries no later revision: the section adds
    no fenced block. The page's generic commands follow
    ``t2598_decision_criteria``' section now (#2598), the next one."""
    own = _page_section()
    assert "Roll back to a specific revision:" not in own
    assert "```" not in own and "~~~" not in own
    commands = re.findall(
        r"`docker compose exec api python -m alembic -c backend/app/db/alembic\.ini "
        r"downgrade (\S{1,64})`",
        _flat(own),
    )
    assert commands == [PARENT]
    assert "from a release that carries no later revision" in _flat(own)


def test_the_runbooks_target_bullet_says_it_for_this_revision():
    flat = _flat(ROLLBACK_RUNBOOK.read_text(encoding="utf-8"))
    start = flat.index(f"From a release that carries `{REVISION}`, whose")
    clause = flat[start : flat.index(" Until the API is rolled back, a release", start)]
    for said in (
        f"whose `down_revision` is `{PARENT}`",
        f"undoes `{REVISION}` before all of these, `{PARENT}` included",
        f"drops `{COLUMN}` and the table `{TABLE}`, {LOST}, and keeps every metric",
        "does not refuse",
        "within 0.5 s on `metrics`, or within 0.25 s on `library_metrics`",
        f"a downgrade to `{PARENT}` undoes it alone",
        "the release still serving answers `500` to " + FAILING,
        "a" + STILL,
    ):
        assert said in clause, said


#: The sentence each earlier section carries, after the one about
#: ``t2217_alert_hooks``. Neither downgrade is the first any more:
#: ``t2598_decision_criteria``' (#2598) is.
FROM_THIS_RELEASE = (
    f"From a release that carries `{REVISION}`, it also runs that revision's "
    f"downgrade, which drops `{COLUMN}` and `{TABLE}`, {LOST}"
)
FROM_THE_PARENT = f"From a release that carries `{PARENT}`, it also runs that"


def test_every_section_that_names_t2217_says_this_revision_is_undone_before_it():
    sections = [
        _flat(section)
        for section in _markdown_sections(MIGRATIONS_PAGE.read_text(encoding="utf-8"))
    ]
    naming = [s for s in sections if FROM_THE_PARENT in s]
    assert len(naming) == 14, len(naming)
    for section in naming:
        assert FROM_THIS_RELEASE in section, section[:120]
        assert section.index(FROM_THE_PARENT) < section.index(FROM_THIS_RELEASE)
    flat = _flat(MIGRATIONS_PAGE.read_text(encoding="utf-8"))
    # No sentence is left that says the parent's downgrade, or this one's, is
    # the first.
    for revision in (PARENT, REVISION):
        assert f"From a release that carries `{revision}`, it first runs" not in flat
        assert f"Past `{revision}` it first runs" not in flat
    assert f"Past `{REVISION}` it also runs that revision's downgrade" in flat
    parent = _section(MIGRATIONS_PAGE, f"`{PARENT}` adds the alert hooks table")
    assert FROM_THIS_RELEASE in parent
    assert (
        "and, from a release that carries no later revision, `docker compose exec "
        "api python -m alembic -c backend/app/db/alembic.ini downgrade "
        "t2218_guardrails` undoes this revision alone."
    ) in parent


def test_the_runbooks_current_schema_section_names_this_revision():
    section = _section(
        ROLLBACK_RUNBOOK, "The rolled-back API runs against the current schema"
    )
    assert (
        f"From a release that carries `{REVISION}` (its own `down_revision` is "
        f"`{PARENT}`), it also includes `{REVISION}`'s, which drops `{COLUMN}` and "
        f"`{TABLE}`, {LOST}"
    ) in section


def test_the_workflows_help_says_what_the_downgrade_drops():
    """In the target's description, inside the clause about this revision; and
    in the refusal's text."""
    workflow = yaml.safe_load(DB_MIGRATE.read_text(encoding="utf-8"))
    # PyYAML reads the key ``on`` as the boolean True.
    description = workflow[True]["workflow_dispatch"]["inputs"]["target"]["description"]
    _, _, rest = description.partition(f"from a release that carries {REVISION} ")
    clause, undone, _ = rest.partition(f"{PARENT} undoes it alone")
    assert undone, "the clause about this revision is gone"
    assert clause.startswith("it also undoes that"), clause[:80]
    assert f"drops {COLUMN}, every metric's link to a library metric" in clause
    assert f"the table {TABLE}, every library metric, keeps every metric" in clause
    assert "does not refuse" in clause, clause
    assert "at most 0.5 s for metrics, then at most 0.25 s for library_metrics" in (
        clause
    )
    said = (
        "once it has committed, the release still serving answers 500 to "
        + FAILING
        + ", until the API is rolled back; a"
        + STILL
    )
    assert said in clause, clause
    assert f"from a release that carries {PARENT} it also undoes that" in description
    text = DB_MIGRATE.read_text(encoding="utf-8")
    assert (
        f"from a release that carries {REVISION} also undoes that, dropping "
        f"{COLUMN} and {TABLE}, {LOST}"
    ) in text


#: How far after this revision's id the table's name must come, in characters.
TABLE_WINDOW = 300


def test_every_documented_target_that_crosses_this_revision_names_the_table():
    """Each part of each document that names a downgrade target undoing this
    revision names the table it drops, and the column, beside this revision's
    id, not only a drop word (which is all the drop_column reader asks)."""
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
    window = f".{{0,{TABLE_WINDOW}}}"
    for mention in crossing:
        flat = _flat(mention.context).replace("`", "")
        where = f"{mention.source}: {mention.target}"
        assert announces(flat, REVISION), where
        assert re.search(rf"\b{REVISION}\b{window}\b{TABLE}\b", flat), where
        assert re.search(rf"\b{REVISION}\b{window}\b{re.escape(COLUMN)}\b", flat), where
