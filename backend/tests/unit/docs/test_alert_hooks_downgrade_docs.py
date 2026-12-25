"""Every documented downgrade target below ``t2217_alert_hooks`` says it drops the table (#2217).

``test_documented_downgrade_targets.py`` holds a documented target to naming
each revision it crosses whose ``downgrade()`` calls ``drop_column``.
``t2217_alert_hooks`` drops its table with ``drop_table`` alone, which that
reader does not see, so its announcement is asserted here by name, with the
same reader of targets, the same planner and the same window: wherever the
self-hosting migrations page, the rollback runbook or the Database Migration
workflow's help names a target that unapplies this revision, the same section
(for the workflow, the same line) names ``t2217_alert_hooks`` with "drop",
"drops", "dropped" or "dropping" within 200 characters of it.
"""

from __future__ import annotations

from typing import Dict, List

import pytest

from backend.tests.unit.docs.test_documented_downgrade_targets import (
    DB_MIGRATE,
    Mention,
    _script,
    announces,
    mentions,
    unapplied,
)

pytestmark = [pytest.mark.unit, pytest.mark.regression]

REVISION = "t2217_alert_hooks"


def crossings(found: List[Mention]) -> List[Mention]:
    """The documented targets whose downgrade unapplies this revision."""
    script = _script()
    known = {r.revision for r in script.walk_revisions()}
    return [
        mention
        for mention in found
        if mention.target in known and REVISION in unapplied(script, mention.target)
    ]


def unannounced(found: List[Mention]) -> Dict[str, List[str]]:
    """``{"source": [targets]}`` that cross this revision and do not say so."""
    problems: Dict[str, List[str]] = {}
    for mention in crossings(found):
        if not announces(mention.context, REVISION):
            targets = problems.setdefault(mention.source, [])
            if mention.target not in targets:
                targets.append(mention.target)
    return problems


def test_each_document_names_a_target_that_crosses_this_revision():
    """Without this, a reader that found no crossing would pass the check
    below having checked nothing."""
    sources = {mention.source for mention in crossings(mentions())}
    expected = {"migrations.md", "rollback-runbook.md"}
    if DB_MIGRATE.is_file():
        expected.add("db-migrate.yml")
    assert sources == expected, sources


def test_the_page_names_the_target_that_undoes_this_revision_alone():
    """The migrations page gives ``downgrade t2218_guardrails``, the
    command that, from a release that carries no later revision, undoes this
    revision and nothing else."""
    named = {
        mention.target
        for mention in crossings(mentions())
        if mention.source == "migrations.md"
    }
    assert "t2218_guardrails" in named, sorted(named)
    assert unapplied(_script(), "t2218_guardrails") == [
        "t2599_metric_kinds",
        "t2598_decision_criteria",
        "t2213_metric_library",
        REVISION,
    ]


def test_every_target_that_crosses_this_revision_says_it_drops_the_table():
    problems = unannounced(mentions())
    assert problems == {}, (
        f"A documented downgrade target unapplies {REVISION}, whose downgrade "
        "drops alert_hooks and every hook in it, and the document does not say "
        f"so where it names the target: {problems}"
    )


def test_a_target_whose_section_leaves_the_revision_out_is_reported():
    """The check fires on a section that names a crossing target and says
    nothing about this revision."""
    page = "## Undo\n\n```bash\nalembic downgrade t2012_flag_split\n```\n"
    found = [m for m in mentions(page=page) if m.source == "migrations.md"]
    assert [m.target for m in found] == ["t2012_flag_split"]
    assert unannounced(found)["migrations.md"] == ["t2012_flag_split"]
