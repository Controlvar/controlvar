"""The Database Migration workflow's target rule, checked against the real graph (#726).

``test_deploy_workflows.py`` runs the workflow's refusal step over fixed
lists. This file asks the revision graph whether those lists are the right
ones, with alembic's own planner and no database:

* every revision id on disk passes the workflow's allowlist, so the rule
  refuses no real migration;
* each downgrade the help text gives as an example unapplies exactly the
  revisions listed for it, on one branch, with no ambiguity warning -- a bare
  ``-1`` fails this, because alembic warns that it is ambiguous from two heads;
* the warning in the help text holds: a downgrade to the branch point
  ``a7b8c9d0e1f2`` also unapplies the whole modules branch.

The graph has two heads only in a full checkout, so the tests that need the
modules branch carry ``@pytest.mark.modules`` and are skipped in a core build
(``backend/tests/conftest.py``); in the full checkout CI runs, the zero-skip
check over this directory (``scripts/check_junit_skips.py``) holds them to
running.
"""

from __future__ import annotations

import re
import warnings
from pathlib import Path

import pytest
import yaml
from alembic.config import Config
from alembic.script import ScriptDirectory

REPO_ROOT = Path(__file__).resolve().parents[4]
ALEMBIC_INI = REPO_ROOT / "backend" / "app" / "db" / "alembic.ini"
DB_MIGRATE = REPO_ROOT / ".github" / "workflows" / "db-migrate.yml"
STEP = "Refuse a target alembic cannot take"

pytestmark = pytest.mark.skipif(
    not DB_MIGRATE.is_file(), reason="this tree has no .github/workflows"
)

#: The examples the help text and the runbook give, and the revisions each
#: unapplies from both heads, newest first.  The help text's core example is
#: still ``7b6b4b4fe246``, the down revision of ``c448_balance_within`` (#448),
#: and from a release that carries ``4955571d232c`` (#1545),
#: ``t1812_user_totp`` (#1812), ``t449_identity_aliases`` (#449),
#: ``t2011_flag_environments`` (#2011), ``t2012_flag_split`` (#2012),
#: ``t1934_metric_window`` (#1934), ``t2013_flag_approvals`` (#2013),
#: ``t2014_flag_prerequisites`` (#2014), ``t1932_experiment_coverage``
#: (#1932), ``t2218_guardrails`` (#2218), ``t2217_alert_hooks`` (#2217),
#: ``t2213_metric_library`` (#2213), ``t2598_decision_criteria`` (#2598) or
#: ``t2599_metric_kinds`` (#2599) it undoes those too, as the documents now
#: say; ``t2598_decision_criteria`` (#2599, the self-hosting page's command
#: for undoing ``t2599_metric_kinds`` alone), ``t2213_metric_library``
#: (#2598, the same for ``t2598_decision_criteria``), ``t2217_alert_hooks``
#: (#2213, the same for ``t2213_metric_library``), ``t2218_guardrails`` (#2217, the
#: same for ``t2217_alert_hooks``),
#: ``t1932_experiment_coverage`` (#2218, the same for ``t2218_guardrails``),
#: ``t2014_flag_prerequisites`` (#1932, the same for
#: ``t1932_experiment_coverage``),
#: ``t2013_flag_approvals`` (#2014, the same for
#: ``t2014_flag_prerequisites``),
#: ``t1934_metric_window`` (#2013, the same for
#: ``t2013_flag_approvals``), ``t2012_flag_split`` (#1934, the same
#: for ``t1934_metric_window``), ``t2011_flag_environments`` (#2012, the
#: same for ``t2012_flag_split``),
#: ``t449_identity_aliases`` (#2011, the same for ``t2011_flag_environments``),
#: ``t1812_user_totp`` (#449, the same for ``t449_identity_aliases``),
#: ``4955571d232c`` (#1812, the same for ``t1812_user_totp``),
#: ``c448_balance_within`` (#1545, the same for ``4955571d232c``),
#: ``85dd4796bb8b`` (#1528), ``607c51a59bf5`` (#1543), ``4c2c09a2b3e8``
#: (#1497), ``37dcb2969766`` (#1206), ``d29a479daafe`` (#440),
#: ``806901fb7735`` and ``1ab99332f0ba`` are the others.  A revision added
#: later joins every list on its branch and adds its own down revision as an
#: entry (``test_every_revision_above_the_oldest_target_has_an_entry``), and
#: the documents that name a target must say what the downgrades it runs drop
#: (``test_documented_downgrade_targets.py``).
NAMED_DOWNGRADES = {
    "t2598_decision_criteria": ["t2599_metric_kinds"],
    "t2213_metric_library": ["t2599_metric_kinds", "t2598_decision_criteria"],
    "t2217_alert_hooks": [
        "t2599_metric_kinds",
        "t2598_decision_criteria",
        "t2213_metric_library",
    ],
    "t2218_guardrails": [
        "t2599_metric_kinds",
        "t2598_decision_criteria",
        "t2213_metric_library",
        "t2217_alert_hooks",
    ],
    "t1932_experiment_coverage": [
        "t2599_metric_kinds",
        "t2598_decision_criteria",
        "t2213_metric_library",
        "t2217_alert_hooks",
        "t2218_guardrails",
    ],
    "t2014_flag_prerequisites": [
        "t2599_metric_kinds",
        "t2598_decision_criteria",
        "t2213_metric_library",
        "t2217_alert_hooks",
        "t2218_guardrails",
        "t1932_experiment_coverage",
    ],
    "t2013_flag_approvals": [
        "t2599_metric_kinds",
        "t2598_decision_criteria",
        "t2213_metric_library",
        "t2217_alert_hooks",
        "t2218_guardrails",
        "t1932_experiment_coverage",
        "t2014_flag_prerequisites",
    ],
    "t1934_metric_window": [
        "t2599_metric_kinds",
        "t2598_decision_criteria",
        "t2213_metric_library",
        "t2217_alert_hooks",
        "t2218_guardrails",
        "t1932_experiment_coverage",
        "t2014_flag_prerequisites",
        "t2013_flag_approvals",
    ],
    "t2012_flag_split": [
        "t2599_metric_kinds",
        "t2598_decision_criteria",
        "t2213_metric_library",
        "t2217_alert_hooks",
        "t2218_guardrails",
        "t1932_experiment_coverage",
        "t2014_flag_prerequisites",
        "t2013_flag_approvals",
        "t1934_metric_window",
    ],
    "t2011_flag_environments": [
        "t2599_metric_kinds",
        "t2598_decision_criteria",
        "t2213_metric_library",
        "t2217_alert_hooks",
        "t2218_guardrails",
        "t1932_experiment_coverage",
        "t2014_flag_prerequisites",
        "t2013_flag_approvals",
        "t1934_metric_window",
        "t2012_flag_split",
    ],
    "t449_identity_aliases": [
        "t2599_metric_kinds",
        "t2598_decision_criteria",
        "t2213_metric_library",
        "t2217_alert_hooks",
        "t2218_guardrails",
        "t1932_experiment_coverage",
        "t2014_flag_prerequisites",
        "t2013_flag_approvals",
        "t1934_metric_window",
        "t2012_flag_split",
        "t2011_flag_environments",
    ],
    "t1812_user_totp": [
        "t2599_metric_kinds",
        "t2598_decision_criteria",
        "t2213_metric_library",
        "t2217_alert_hooks",
        "t2218_guardrails",
        "t1932_experiment_coverage",
        "t2014_flag_prerequisites",
        "t2013_flag_approvals",
        "t1934_metric_window",
        "t2012_flag_split",
        "t2011_flag_environments",
        "t449_identity_aliases",
    ],
    "4955571d232c": [
        "t2599_metric_kinds",
        "t2598_decision_criteria",
        "t2213_metric_library",
        "t2217_alert_hooks",
        "t2218_guardrails",
        "t1932_experiment_coverage",
        "t2014_flag_prerequisites",
        "t2013_flag_approvals",
        "t1934_metric_window",
        "t2012_flag_split",
        "t2011_flag_environments",
        "t449_identity_aliases",
        "t1812_user_totp",
    ],
    "c448_balance_within": [
        "t2599_metric_kinds",
        "t2598_decision_criteria",
        "t2213_metric_library",
        "t2217_alert_hooks",
        "t2218_guardrails",
        "t1932_experiment_coverage",
        "t2014_flag_prerequisites",
        "t2013_flag_approvals",
        "t1934_metric_window",
        "t2012_flag_split",
        "t2011_flag_environments",
        "t449_identity_aliases",
        "t1812_user_totp",
        "4955571d232c",
    ],
    "7b6b4b4fe246": [
        "t2599_metric_kinds",
        "t2598_decision_criteria",
        "t2213_metric_library",
        "t2217_alert_hooks",
        "t2218_guardrails",
        "t1932_experiment_coverage",
        "t2014_flag_prerequisites",
        "t2013_flag_approvals",
        "t1934_metric_window",
        "t2012_flag_split",
        "t2011_flag_environments",
        "t449_identity_aliases",
        "t1812_user_totp",
        "4955571d232c",
        "c448_balance_within",
    ],
    # docs/deployment/rollback-runbook.md, Step 2: "A downgrade to", "Going
    # on", "Going one further", "Going further", "Going further still",
    # "Further again" and "Further still".
    "85dd4796bb8b": [
        "t2599_metric_kinds",
        "t2598_decision_criteria",
        "t2213_metric_library",
        "t2217_alert_hooks",
        "t2218_guardrails",
        "t1932_experiment_coverage",
        "t2014_flag_prerequisites",
        "t2013_flag_approvals",
        "t1934_metric_window",
        "t2012_flag_split",
        "t2011_flag_environments",
        "t449_identity_aliases",
        "t1812_user_totp",
        "4955571d232c",
        "c448_balance_within",
        "7b6b4b4fe246",
    ],
    "607c51a59bf5": [
        "t2599_metric_kinds",
        "t2598_decision_criteria",
        "t2213_metric_library",
        "t2217_alert_hooks",
        "t2218_guardrails",
        "t1932_experiment_coverage",
        "t2014_flag_prerequisites",
        "t2013_flag_approvals",
        "t1934_metric_window",
        "t2012_flag_split",
        "t2011_flag_environments",
        "t449_identity_aliases",
        "t1812_user_totp",
        "4955571d232c",
        "c448_balance_within",
        "7b6b4b4fe246",
        "85dd4796bb8b",
    ],
    "4c2c09a2b3e8": [
        "t2599_metric_kinds",
        "t2598_decision_criteria",
        "t2213_metric_library",
        "t2217_alert_hooks",
        "t2218_guardrails",
        "t1932_experiment_coverage",
        "t2014_flag_prerequisites",
        "t2013_flag_approvals",
        "t1934_metric_window",
        "t2012_flag_split",
        "t2011_flag_environments",
        "t449_identity_aliases",
        "t1812_user_totp",
        "4955571d232c",
        "c448_balance_within",
        "7b6b4b4fe246",
        "85dd4796bb8b",
        "607c51a59bf5",
    ],
    "37dcb2969766": [
        "t2599_metric_kinds",
        "t2598_decision_criteria",
        "t2213_metric_library",
        "t2217_alert_hooks",
        "t2218_guardrails",
        "t1932_experiment_coverage",
        "t2014_flag_prerequisites",
        "t2013_flag_approvals",
        "t1934_metric_window",
        "t2012_flag_split",
        "t2011_flag_environments",
        "t449_identity_aliases",
        "t1812_user_totp",
        "4955571d232c",
        "c448_balance_within",
        "7b6b4b4fe246",
        "85dd4796bb8b",
        "607c51a59bf5",
        "4c2c09a2b3e8",
    ],
    "d29a479daafe": [
        "t2599_metric_kinds",
        "t2598_decision_criteria",
        "t2213_metric_library",
        "t2217_alert_hooks",
        "t2218_guardrails",
        "t1932_experiment_coverage",
        "t2014_flag_prerequisites",
        "t2013_flag_approvals",
        "t1934_metric_window",
        "t2012_flag_split",
        "t2011_flag_environments",
        "t449_identity_aliases",
        "t1812_user_totp",
        "4955571d232c",
        "c448_balance_within",
        "7b6b4b4fe246",
        "85dd4796bb8b",
        "607c51a59bf5",
        "4c2c09a2b3e8",
        "37dcb2969766",
    ],
    "806901fb7735": [
        "t2599_metric_kinds",
        "t2598_decision_criteria",
        "t2213_metric_library",
        "t2217_alert_hooks",
        "t2218_guardrails",
        "t1932_experiment_coverage",
        "t2014_flag_prerequisites",
        "t2013_flag_approvals",
        "t1934_metric_window",
        "t2012_flag_split",
        "t2011_flag_environments",
        "t449_identity_aliases",
        "t1812_user_totp",
        "4955571d232c",
        "c448_balance_within",
        "7b6b4b4fe246",
        "85dd4796bb8b",
        "607c51a59bf5",
        "4c2c09a2b3e8",
        "37dcb2969766",
        "d29a479daafe",
    ],
    "1ab99332f0ba": [
        "t2599_metric_kinds",
        "t2598_decision_criteria",
        "t2213_metric_library",
        "t2217_alert_hooks",
        "t2218_guardrails",
        "t1932_experiment_coverage",
        "t2014_flag_prerequisites",
        "t2013_flag_approvals",
        "t1934_metric_window",
        "t2012_flag_split",
        "t2011_flag_environments",
        "t449_identity_aliases",
        "t1812_user_totp",
        "4955571d232c",
        "c448_balance_within",
        "7b6b4b4fe246",
        "85dd4796bb8b",
        "607c51a59bf5",
        "4c2c09a2b3e8",
        "37dcb2969766",
        "d29a479daafe",
        "806901fb7735",
    ],
    # docs/deployment/rollback-runbook.md, Step 2, and the operator page's
    # Rolling Back: the modules branch, back to a named revision (#1386, #891,
    # #826, #123, the OIDC client secret column, and the Databricks connection
    # type, #1605).  The help text's modules_0001_rbac "also undoes every later
    # modules revision": the last entry.
    "modules_0007_sso_client_secret": ["modules_0008_databricks"],
    "modules_0006_saml_requests": [
        "modules_0008_databricks",
        "modules_0007_sso_client_secret",
    ],
    "modules_0005_redshift": [
        "modules_0008_databricks",
        "modules_0007_sso_client_secret",
        "modules_0006_saml_requests",
    ],
    "modules_0004_rbac_activation": [
        "modules_0008_databricks",
        "modules_0007_sso_client_secret",
        "modules_0006_saml_requests",
        "modules_0005_redshift",
    ],
    "modules_0003_lower_is_better": [
        "modules_0008_databricks",
        "modules_0007_sso_client_secret",
        "modules_0006_saml_requests",
        "modules_0005_redshift",
        "modules_0004_rbac_activation",
    ],
    "modules_0002_warehouse_analysis": [
        "modules_0008_databricks",
        "modules_0007_sso_client_secret",
        "modules_0006_saml_requests",
        "modules_0005_redshift",
        "modules_0004_rbac_activation",
        "modules_0003_lower_is_better",
    ],
    "modules_0001_rbac": [
        "modules_0008_databricks",
        "modules_0007_sso_client_secret",
        "modules_0006_saml_requests",
        "modules_0005_redshift",
        "modules_0004_rbac_activation",
        "modules_0003_lower_is_better",
        "modules_0002_warehouse_analysis",
    ],
}
BRANCH_POINT = "a7b8c9d0e1f2"
MODULES_PREFIX = "modules_"
#: The oldest target named on each branch. Core: the runbook's last step,
#: "Further still, to `1ab99332f0ba`"; below it, undoing ``1ab99332f0ba`` is
#: the migrations page's re-run recipe, not a rollback step. Modules:
#: ``modules_0001_rbac``, whose own down revision is the branch point, which
#: unapplies both branches.
OLDEST_TARGET = {"core": "1ab99332f0ba", "modules": "modules_0001_rbac"}


def _script() -> ScriptDirectory:
    return ScriptDirectory.from_config(Config(str(ALEMBIC_INI)))


def _downgrade_plan(script: ScriptDirectory, target: str) -> list[str]:
    heads = tuple(script.revision_map.heads)
    with warnings.catch_warnings():
        # "downgrade -1 from multiple heads is ambiguous" is only a warning in
        # alembic, and the command exits 0; here it is a failure.
        warnings.simplefilter("error")
        return [s.revision.revision for s in script._downgrade_revs(target, heads)]


def _allowlist() -> re.Pattern[str]:
    """The id pattern the workflow's step tests a target against, read from it."""
    document = yaml.safe_load(DB_MIGRATE.read_text(encoding="utf-8"))
    (job,) = [j for j in document["jobs"].values() if "environment" in j]
    (step,) = [s for s in job["steps"] if s.get("name") == STEP]
    patterns = re.findall(r'\[\[ "\$TARGET" =~ (\S+) \]\]', step["run"])
    # The last test is the id allowlist; the first only decides whether the
    # target is safe to print in the refusal.
    assert len(patterns) == 2, patterns
    return re.compile(patterns[-1])


@pytest.mark.regression
def test_every_revision_id_passes_the_workflow_allowlist():
    allowlist = _allowlist()
    ids = [r.revision for r in _script().walk_revisions()]
    assert len(ids) >= 30, f"found only {len(ids)} revisions: the scan is not reading"
    assert [i for i in ids if not allowlist.fullmatch(i)] == []
    assert {"head", "base", "heads"}.isdisjoint(ids)


def _version_num_width() -> int:
    """The width of ``alembic_version.version_num``, as alembic creates it.

    Read from alembic's own PostgreSQL implementation, not typed here: the
    column is ``String(32)`` in alembic 1.20.0.
    """
    from alembic.ddl.impl import DefaultImpl
    from sqlalchemy.dialects import postgresql

    dialect = postgresql.dialect()
    impl = DefaultImpl.get_by_dialect(dialect)(dialect, None, True, None, None, {})
    table = impl.version_table_impl(
        version_table="alembic_version",
        version_table_schema=None,
        version_table_pk=True,
    )
    return table.c.version_num.type.length


@pytest.mark.regression
def test_every_revision_id_fits_the_version_table():
    """A revision id longer than ``version_num`` passes every check without a
    database -- the allowlist above takes 64 characters -- and then fails the
    stamp of every fresh install and the migration task's ``upgrade heads``
    with ``value too long for type character varying(32)`` (#1386: a 45-character
    id was planned and caught only by a database run)."""
    width = _version_num_width()
    assert width, "alembic's version table declares no width"
    ids = [r.revision for r in _script().walk_revisions()]
    assert len(ids) >= 30, f"found only {len(ids)} revisions: the scan is not reading"
    too_long = [(i, len(i)) for i in ids if len(i) > width]
    assert too_long == [], f"width {width} too long: {too_long}"


@pytest.mark.regression
@pytest.mark.modules
@pytest.mark.parametrize("target", sorted(NAMED_DOWNGRADES))
def test_each_named_downgrade_unapplies_its_listed_revisions_on_one_branch(target):
    script = _script()
    assert len(script.revision_map.heads) == 2
    plan = _downgrade_plan(script, target)
    assert plan == NAMED_DOWNGRADES[target]
    branches = {rev.startswith(MODULES_PREFIX) for rev in plan}
    assert len(branches) == 1


def _branch(revision: str) -> str:
    return "modules" if revision.startswith(MODULES_PREFIX) else "core"


@pytest.mark.regression
def test_every_revision_above_the_oldest_target_has_an_entry():
    """Each revision from a head down to its branch's oldest named target is
    undone alone by a downgrade to its down revision, which the runbook or the
    workflow's help names, so each of those down revisions has an entry, and
    nothing older does.

    The test above checks only the entries that exist: without this one, a
    deleted entry, or a new revision whose own down revision was not added,
    left the file green. In a core tree only the core branch is checked."""
    script = _script()
    checked = set()
    for head in script.get_heads():
        branch = _branch(head)
        oldest = OLDEST_TARGET[branch]
        expected = []
        revision = script.get_revision(head)
        while True:
            down = revision.down_revision
            assert isinstance(down, str), f"{revision.revision} has down {down!r}"
            expected.append(down)
            if down == oldest:
                break
            revision = script.get_revision(down)
        listed = [t for t in NAMED_DOWNGRADES if _branch(t) == branch]
        missing = [t for t in expected if t not in NAMED_DOWNGRADES]
        extra = sorted(set(listed) - set(expected))
        assert (missing, extra) == ([], []), f"{branch}: missing, extra"
        checked.add(branch)
    assert "core" in checked


@pytest.mark.regression
@pytest.mark.modules
def test_the_branch_point_also_unapplies_the_modules_branch():
    """Backs the help text: "a core id at or below a7b8c9d0e1f2 also unapplies
    the modules branch"."""
    plan = _downgrade_plan(_script(), BRANCH_POINT)
    # The twenty-eight core revisions above it (through
    # t2599_metric_kinds, #2599) and the modules branch's eight (through
    # modules_0008_databricks).
    assert len(plan) == 36, plan
    assert [r for r in plan if r.startswith(MODULES_PREFIX)] == [
        "modules_0008_databricks",
        "modules_0007_sso_client_secret",
        "modules_0006_saml_requests",
        "modules_0005_redshift",
        "modules_0004_rbac_activation",
        "modules_0003_lower_is_better",
        "modules_0002_warehouse_analysis",
        "modules_0001_rbac",
    ]
