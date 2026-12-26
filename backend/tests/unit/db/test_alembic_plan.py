"""The migration plan, written out: which heads exist and in what order they run.

``test_alembic_branch_order.py`` states the *properties* the two chains must
have (the branch descends from the revision it undoes, the label does not leak,
the branch point has one core child).  This file states the *answers*: the exact
head set and the exact sequence of revision ids ``alembic upgrade heads`` would
apply, for a full checkout and for a core one.

Both are worth having, because the properties are the ones somebody thought to
check and the plan is everything else.  Ordering here is action at a distance --
it is decided by ``down_revision``, ``branch_labels``, ``depends_on`` and
``alembic.ini``'s ``version_locations``, four things in three files, none of
which mentions the other -- and the last two review rounds each turned one of
them and moved the plan without meaning to:

* round 1 gave ``modules_0001_rbac`` ``down_revision = None`` plus a
  ``depends_on``, which collapsed the two heads into one recorded row, so a core
  image could not resolve ``alembic_version`` at all;
* round 2 removed the ``depends_on``, which made the branch an independent
  alembic *base* -- free to be scheduled anywhere, and scheduled early: it
  restored the two ``workspace_id`` foreign keys and ``a7b8c9d0e1f2`` then
  dropped them, on every deployment that had not taken the previous release.

Neither showed up as a failing assertion; both showed up as a paragraph in a
review. A diff of two lists would have said it in one line, which is what this
file is. When a revision is added, update the list -- and read the diff.

No database: this is the plan alembic builds from the files on disk.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from backend.app.db.bootstrap import MODULES_REVISION_PREFIX
from backend.tests.integration.database import tree_profiles

REPO_ROOT = Path(__file__).resolve().parents[4]
ALEMBIC_INI = REPO_ROOT / "backend" / "app" / "db" / "alembic.ini"
CORE_VERSIONS = REPO_ROOT / "backend" / "app" / "db" / "migrations" / "versions"

pytestmark = pytest.mark.unit

#: The core chain's head: each metric's kind, definition, delay and lookback,
#: and each experiment's activation event (#2599).
CORE_HEAD = "t2599_metric_kinds"
#: Each experiment's decision criteria and recorded decision (#2598), the
#: revision before it.
DECISION_CRITERIA = "t2598_decision_criteria"
#: The metric library's table, and each metric's link to one (#2213), the
#: revision before that.
METRIC_LIBRARY = "t2213_metric_library"
#: The alert hooks table (#2217), the revision before that.
ALERT_HOOKS = "t2217_alert_hooks"
#: The guardrails table (#2218), the revision before that.
GUARDRAILS = "t2218_guardrails"
#: Each experiment's traffic coverage (#1932), the revision before that.
EXPERIMENT_COVERAGE = "t1932_experiment_coverage"
#: The flags each flag requires (#2014), the revision before that.
FLAG_PREREQUISITES = "t2014_flag_prerequisites"
#: Each environment's approval setting and the approval requests (#2013), the
#: revision before that.
FLAG_APPROVALS = "t2013_flag_approvals"
#: A nullable conversion window on each metric (#1934), the revision before
#: that.
METRIC_WINDOW = "t1934_metric_window"
#: A nullable split on each flag and each flag environment setting (#2012),
#: the revision before that.
FLAG_SPLIT = "t2012_flag_split"
#: Each flag's staging and development settings, and each API key's
#: environment (#2011), the revision before that.
FLAG_ENVIRONMENTS = "t2011_flag_environments"
#: The table that links an anonymous id to a known id (#449), the revision
#: before that.
IDENTITY_ALIASES = "t449_identity_aliases"
#: Each local account's two-step sign-in secret and recovery codes (#1812), the
#: revision before that.
TOTP = "t1812_user_totp"
#: A visual experiment's page changes, pages and goals, and the editor's
#: tokens (#1545), the revision before that.
VISUAL = "4955571d232c"
#: An experiment balances its split within groups (#448), the revision before
#: that.
BALANCE_WITHIN = "c448_balance_within"
#: Each rollout stage records when it started (#1528), the revision before that.
STAGE_STARTS = "7b6b4b4fe246"
#: The table that stores an event sent again with its event_id once (#1543),
#: the revision before that.
EVENT_DEDUP = "85dd4796bb8b"
#: A feature flag's value type and its two values, held by one check (#1497),
#: the revision before that.
FLAG_VALUES = "607c51a59bf5"
#: A rollback record's safety configuration is optional, and its foreign key ON
#: DELETE SET NULL (#1206), the revision before that.
ROLLBACK_RECORDS = "4c2c09a2b3e8"
#: A segment's kind and the members of an id list (#440), the revision before that.
SEGMENT_MEMBERS = "37dcb2969766"
#: Holdout population and one active holdout (#445), the revision before that.
HOLDOUT = "d29a479daafe"
#: Each experiment's stored correction method and confidence level (#580), the
#: revision before it.
CORRECTION = "806901fb7735"
#: ``events.created_at`` rewritten to UTC (#579), the revision before it.
EVENTS_UTC = "1ab99332f0ba"
#: ``feature_flags.default_value`` (#94), the revision before that.
DEFAULT_VALUE = "a89544fb1075"
#: ``users.email`` unique regardless of case (#343), the one before that.
EMAIL_LOWER = "d12cbd384bbe"
#: ``experiments.resume_at`` and its check (#436), the one before that.
RESUME_AT = "271f03a31742"
#: The SDK evaluation counters (#226), the first core revision after the marker.
SDK_COUNTERS = "8fd44fb483a2"
#: The marker revision: the second child of the branch point, so that the core
#: chain has a line of its own after it (see its docstring).
CORE_MARKER = "b8c9d0e1f2a3"
#: The modules branch's FIRST revision: the child of the branch point, and the
#: one that puts back the two ``workspace_id`` foreign keys.  Every assertion
#: about the branch's *ordering against the core chain* is about this one.
MODULES_FIRST = "modules_0001_rbac"
#: The warehouse-analysis tables (#312): the branch's second revision, and its
#: head until :data:`MODULES_LOWER_IS_BETTER` was added.
MODULES_WAREHOUSE = "modules_0002_warehouse_analysis"
#: A warehouse metric source's lower-is-better column (#1386): the branch's
#: third revision, and its head until :data:`MODULES_RBAC_ACTIVATION` was added.
MODULES_LOWER_IS_BETTER = "modules_0003_lower_is_better"
#: The activation-time column of custom role assignments and direct grants
#: (#891): the branch's fourth revision, and its head until
#: :data:`MODULES_REDSHIFT` was added.
MODULES_RBAC_ACTIVATION = "modules_0004_rbac_activation"
#: The Amazon Redshift connection type's widened constraints (#826): the
#: branch's fifth revision, and its head until :data:`MODULES_SAML_REQUESTS`
#: was added.
MODULES_REDSHIFT = "modules_0005_redshift"
#: The table of SAML sign-ins in progress (#123): the branch's sixth
#: revision, and its head until :data:`MODULES_SSO_CLIENT_SECRET` was added.
MODULES_SAML_REQUESTS = "modules_0006_saml_requests"
#: The column that holds OIDC client secrets encrypted (#2491): the branch's
#: seventh revision, and its head until :data:`PLANNED_MODULES_HEAD` was added.
MODULES_SSO_CLIENT_SECRET = "modules_0007_sso_client_secret"
#: The modules branch's HEAD: what ``heads`` names and ``modules@-1`` unapplies.
#: Not the same revision as :data:`MODULES_FIRST` since the branch grew a second
#: one (#312); an assertion that means "first" and says "head" silently changes
#: meaning the day the branch grows, which is why the two are separate names.
#: The type constraint that admits Databricks connections (#1605).
#: Named for this file's own answer, not ``MODULES_HEAD``: every other test
#: reads the head from ``tree_profiles.MODULES_HEAD``, and
#: ``test_head_pins.py`` refuses a ``MODULES_HEAD`` typed as a literal.
PLANNED_MODULES_HEAD = "modules_0008_databricks"
#: The modules branch, in apply order.
MODULES_BRANCH_PLAN = [
    MODULES_FIRST,
    MODULES_WAREHOUSE,
    MODULES_LOWER_IS_BETTER,
    MODULES_RBAC_ACTIVATION,
    MODULES_REDSHIFT,
    MODULES_SAML_REQUESTS,
    MODULES_SSO_CLIENT_SECRET,
    PLANNED_MODULES_HEAD,
]
#: The core revision the branch must run *after*: it drops the two
#: ``workspace_id`` foreign keys that ``modules_0001_rbac`` puts back.
BRANCH_POINT = "a7b8c9d0e1f2"

#: Exactly what ``alembic upgrade heads`` applies, from base, on a **core**
#: checkout (no ``modules/``: alembic skips the version location it names and
#: sees one head).
CORE_PLAN = [
    "84a772608a6e",
    "ba93ceb4d658",
    "e45a2f9c8d21",
    "9734af8b92e1",
    "fce74a1b62d3",
    "1fd7a3fc10a0",
    "64e15548d39c",
    "a1b2c3d4e5f6",
    "e181583b4b24",
    "ep035_bayesian_cols",
    "ep036_split_url",
    "ep046_llm_experiments",
    "ep037_sso_config",
    "ep057_workspaces",
    "f1a2b3c4d5e6",
    "ep034_integration_configs",
    "6ea93af570f2",
    "a0ce135350af",
    "b1c2d3e4f5a6",
    "c2a9d3f1b7e4",
    "d4e5f6a7b8c9",
    "e5f6a7b8c9d0",
    "f6a7b8c9d0e1",
    "a7b8c9d0e1f2",
    CORE_MARKER,
    SDK_COUNTERS,
    RESUME_AT,
    EMAIL_LOWER,
    DEFAULT_VALUE,
    EVENTS_UTC,
    CORRECTION,
    HOLDOUT,
    SEGMENT_MEMBERS,
    ROLLBACK_RECORDS,
    FLAG_VALUES,
    EVENT_DEDUP,
    STAGE_STARTS,
    BALANCE_WITHIN,
    VISUAL,
    TOTP,
    IDENTITY_ALIASES,
    FLAG_ENVIRONMENTS,
    FLAG_SPLIT,
    METRIC_WINDOW,
    FLAG_APPROVALS,
    FLAG_PREREQUISITES,
    EXPERIMENT_COVERAGE,
    GUARDRAILS,
    ALERT_HOOKS,
    METRIC_LIBRARY,
    DECISION_CRITERIA,
    CORE_HEAD,
]

#: And on a **full** checkout: the same core chain with the modules branch
#: spliced in after the branch point -- after ``a7b8c9d0e1f2``, which is the
#: whole reason the edge exists, and before the core marker and everything the
#: core chain adds after it.
FULL_PLAN = [
    *CORE_PLAN[:-28],
    *MODULES_BRANCH_PLAN,
    CORE_MARKER,
    SDK_COUNTERS,
    RESUME_AT,
    EMAIL_LOWER,
    DEFAULT_VALUE,
    EVENTS_UTC,
    CORRECTION,
    HOLDOUT,
    SEGMENT_MEMBERS,
    ROLLBACK_RECORDS,
    FLAG_VALUES,
    EVENT_DEDUP,
    STAGE_STARTS,
    BALANCE_WITHIN,
    VISUAL,
    TOTP,
    IDENTITY_ALIASES,
    FLAG_ENVIRONMENTS,
    FLAG_SPLIT,
    METRIC_WINDOW,
    FLAG_APPROVALS,
    FLAG_PREREQUISITES,
    EXPERIMENT_COVERAGE,
    GUARDRAILS,
    ALERT_HOOKS,
    METRIC_LIBRARY,
    DECISION_CRITERIA,
    CORE_HEAD,
]


def _script(version_locations=None) -> ScriptDirectory:
    config = Config(str(ALEMBIC_INI))
    if version_locations is not None:
        config.set_main_option("version_locations", version_locations)
    return ScriptDirectory.from_config(config)


def _plan(script: ScriptDirectory) -> list[str]:
    """The revision ids ``upgrade heads`` applies, in order, from an empty database."""
    return [step.revision.revision for step in script._upgrade_revs("heads", "base")]


# ---------------------------------------------------------------------------
# Core checkout
# ---------------------------------------------------------------------------
@pytest.mark.regression
def test_a_core_checkout_has_one_head_and_this_plan():
    script = _script(version_locations=str(CORE_VERSIONS))

    assert sorted(script.revision_map.heads) == [CORE_HEAD]
    assert _plan(script) == CORE_PLAN


# ---------------------------------------------------------------------------
# Full checkout
# ---------------------------------------------------------------------------
@pytest.mark.regression
@pytest.mark.modules
def test_a_full_checkout_has_two_heads_and_this_plan():
    script = _script()

    assert sorted(script.revision_map.heads) == sorted(
        [CORE_HEAD, PLANNED_MODULES_HEAD]
    )
    # `heads` resolves to _real_heads; a depends_on edge would drop one of them
    # and `stamp heads` would write a single row (review round 1).
    assert sorted(script.revision_map._real_heads) == sorted(
        [CORE_HEAD, PLANNED_MODULES_HEAD]
    )
    assert _plan(script) == FULL_PLAN


@pytest.mark.regression
@pytest.mark.modules
def test_the_branch_runs_after_the_revision_it_undoes():
    """Said again as an index comparison, so the failure names the ordering.

    ``test_a_full_checkout_has_two_heads_and_this_plan`` fails on this too, with
    a 26-line diff; this one fails with "restored before it was dropped".
    """
    plan = _plan(_script())

    # FIRST, not HEAD: the revision that restores the keys is the branch's
    # first one, and the head only follows it by ancestry.
    assert plan.index(MODULES_FIRST) > plan.index(BRANCH_POINT), (
        f"{MODULES_FIRST} restores the two workspace foreign keys and "
        f"{BRANCH_POINT} drops them; scheduled this way round, one "
        "`alembic upgrade heads` leaves them gone with nothing left to "
        "re-apply"
    )
    assert plan.index(PLANNED_MODULES_HEAD) > plan.index(MODULES_FIRST)


@pytest.mark.modules
def test_the_core_plan_is_the_full_plan_without_the_branch():
    """A core checkout applies the same core revisions, in the same order.

    The modules branch may add to the plan and may not reorder it: a core
    database and a full one have to reach the same core schema by the same
    steps, or the two profiles have drifted apart.
    """
    full = _plan(_script())
    core = _plan(_script(version_locations=str(CORE_VERSIONS)))

    # Every modules revision, by the prefix the bootstrap tells the profiles
    # apart by -- not by one revision id, which stopped being the whole branch
    # when the branch grew a second revision.
    branch = [rev for rev in full if rev.startswith(MODULES_REVISION_PREFIX)]
    assert branch == MODULES_BRANCH_PLAN
    assert [rev for rev in full if not rev.startswith(MODULES_REVISION_PREFIX)] == core


# ---------------------------------------------------------------------------
# The heads the other tests read
# ---------------------------------------------------------------------------
@pytest.mark.regression
def test_tree_profiles_holds_this_plans_core_head_and_modules_branch():
    """The tests that are not answers read the heads from ``tree_profiles``.

    Those two constants are this file's answers again: the core head that
    :func:`test_a_core_checkout_has_one_head_and_this_plan` pins to the files,
    and the branch that
    :func:`test_the_core_plan_is_the_full_plan_without_the_branch` pins to
    them. In a core tree that second test is skipped, and this one compares
    the two lists only.
    """
    assert tree_profiles.CORE_HEAD == CORE_HEAD, (
        f"tree_profiles.CORE_HEAD is {tree_profiles.CORE_HEAD!r}, and this plan's "
        f"core head is {CORE_HEAD!r}: set it to the core head"
    )
    assert tree_profiles.MODULES_CHAIN == tuple(MODULES_BRANCH_PLAN), (
        f"tree_profiles.MODULES_CHAIN is {tree_profiles.MODULES_CHAIN!r}, and "
        f"this plan's modules branch is {MODULES_BRANCH_PLAN!r}: "
        "append the new id to tree_profiles.MODULES_CHAIN, oldest first"
    )


# ---------------------------------------------------------------------------
# Rolling the branch back
# ---------------------------------------------------------------------------
#: What the documentation tells an operator to type to unapply the branch's
#: newest revision, and the whole branch (its length back).
UNAPPLY_MODULES_BRANCH = "modules@-1"
UNAPPLY_WHOLE_MODULES_BRANCH = "modules@-8"

#: Every file that spells a rollback command for this branch.
ROLLBACK_DOCS = (
    REPO_ROOT / "docs" / "self-hosting" / "migrations.md",
    REPO_ROOT / "docs" / "development" / "database" / "migrations.md",
    REPO_ROOT / "modules" / "backend" / "app" / "db" / "migrations" / "README",
)


def _downgrade_plan(script: ScriptDirectory, target: str) -> list[str]:
    heads = tuple(script.revision_map.heads)
    return [step.revision.revision for step in script._downgrade_revs(target, heads)]


@pytest.mark.regression
@pytest.mark.modules
def test_unapplying_the_branch_is_one_revision_and_modules_at_base_is_all_of_them():
    """``modules@base`` stopped naming this branch when it stopped being a base.

    ``modules_0001_rbac`` is a child of ``a7b8c9d0e1f2`` now, and with a single
    tree root alembic cannot filter a downgrade by branch label: ``modules@base``
    resolves to the whole core chain to base.  Three documents still told
    operators to type it (review round 4, finding 4).
    """
    script = _script()

    assert _downgrade_plan(script, UNAPPLY_MODULES_BRANCH) == [PLANNED_MODULES_HEAD]
    # The whole branch is its length back, newest first.
    assert _downgrade_plan(script, UNAPPLY_WHOLE_MODULES_BRANCH) == list(
        reversed(MODULES_BRANCH_PLAN)
    )
    # 60: the 52 core revisions (through t2599_metric_kinds, #2599) and the
    # branch's 8.
    assert len(_downgrade_plan(script, "modules@base")) == len(FULL_PLAN) == 60


#: A command line, not a mention of one: the three documents all warn about
#: ``modules@base`` in prose now, and must not hand it to anybody to run. The
#: operator page runs alembic in the API container (``docker compose exec api
#: python -m alembic ...``, #1075), so that prefix is a command line too.
_MODULES_AT_BASE_COMMAND = re.compile(
    r"(?m)^\s*(?:\$ ?)?(?:docker compose exec (?:-\S+ ){0,4}api )?"
    r"(?:python -m )?alembic\b.*downgrade modules@base"
)


@pytest.mark.regression
@pytest.mark.modules
def test_no_document_tells_an_operator_to_downgrade_to_modules_at_base():
    offenders = [
        str(path.relative_to(REPO_ROOT))
        for path in ROLLBACK_DOCS
        if _MODULES_AT_BASE_COMMAND.search(path.read_text(encoding="utf-8"))
    ]

    assert offenders == [], (
        "`alembic downgrade modules@base` drops every table in the schema; "
        f"use `downgrade {UNAPPLY_MODULES_BRANCH}`"
    )


#: A ``downgrade modules@-N`` command line, as :data:`_MODULES_AT_BASE_COMMAND`
#: reads one, with N captured.
_MODULES_RELATIVE_DOWNGRADE_COMMAND = re.compile(
    r"(?m)^\s*(?:\$ ?)?(?:docker compose exec (?:-\S+ ){0,4}api )?"
    r"(?:python -m )?alembic\b.*downgrade modules@-(\d+)\b"
)


@pytest.mark.regression
@pytest.mark.modules
def test_a_documented_relative_modules_downgrade_is_one_revision_or_the_whole_branch():
    """``modules@-N`` names a different revision each time the branch grows.

    ``modules@-1`` is always the newest revision and ``modules@-<length>`` the
    whole branch, but a count in between names whatever revision sits there in
    the image that runs it: ``modules@-2`` was the whole branch until
    ``modules_0003_lower_is_better`` (#1386), and from then on keeps the RBAC
    tables; ``modules@-3`` was the whole branch until
    ``modules_0004_rbac_activation`` (#891), ``modules@-4`` until
    ``modules_0005_redshift`` (#826), ``modules@-5`` until
    ``modules_0006_saml_requests`` (#123), ``modules@-6`` until
    ``modules_0007_sso_client_secret``, and ``modules@-7`` until
    ``modules_0008_databricks``.  So the documents name a partial
    rollback's target by its id, and
    every relative command line they still give is one of those two counts --
    the branch's length read from the revision files, not typed here.
    """
    script = _script()
    length = len(
        [
            revision.revision
            for revision in script.walk_revisions()
            if revision.revision.startswith(MODULES_REVISION_PREFIX)
        ]
    )
    allowed = {1, length}
    found = 0
    offenders = {}
    for path in ROLLBACK_DOCS:
        counts = [
            int(count)
            for count in _MODULES_RELATIVE_DOWNGRADE_COMMAND.findall(
                path.read_text(encoding="utf-8")
            )
        ]
        found += len(counts)
        wrong = sorted(count for count in counts if count not in allowed)
        if wrong:
            offenders[str(path.relative_to(REPO_ROOT))] = wrong

    # The pattern reads: the developer page gives `downgrade modules@-1`.
    assert found, "no `downgrade modules@-N` command line found in ROLLBACK_DOCS"
    assert offenders == {}, (
        f"the modules branch has {length} revisions: a relative downgrade is "
        f"modules@-1 or modules@-{length}; name any other target by its id: "
        f"{offenders}"
    )
