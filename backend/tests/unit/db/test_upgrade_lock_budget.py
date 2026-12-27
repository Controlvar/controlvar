"""The lock budget of each release's upgrade, as a literal map (#449).

Every revision a release's upgrade runs declares, in seconds, how long it can
make the upgrade wait for a lock: the sum of the ``lock_timeout`` bounds it
sets, one around each block of statements that can wait (PostgreSQL applies a
bound to each lock it waits for, so a revision with two blocks can wait for
both), or 0 when nothing it does can wait. The upgrade runs all of its
revisions in one transaction (``env.py`` sets no
``transaction_per_migration``), so the waits add up, and their sum is at most
``CAP_SECONDS``. A lock timeout in any revision rolls back every revision of
that run.

**One map per release, each with its start heads.** A release's upgrade starts
at the previous release's heads, which are already applied and are in neither
the walk nor the map. Its walk is the ancestors of where it ends (the next
release's start heads, or the current heads for the newest release) minus the
ancestors of its start heads that exist in this profile: a core tree has no
modules branch, so ``modules_0005_redshift`` is simply absent there. Never walk
from one start head: from ``t1812_user_totp`` alone the walk takes in every
modules revision. A later release adds its own entry to ``RELEASES`` beside the
earlier ones and changes none of them.

Every revision in a walk must be in its release's map, and each release's sum
is at most ``CAP_SECONDS``. No database and no ``.git``: it runs the same in
``scripts/core_build.sh``'s tree.
"""

from __future__ import annotations

import ast
import importlib.util
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

pytestmark = [pytest.mark.unit, pytest.mark.regression]

REPO_ROOT = Path(__file__).resolve().parents[4]
ALEMBIC_INI = REPO_ROOT / "backend" / "app" / "db" / "alembic.ini"

#: The most an upgrade of one release may wait for locks, all its revisions
#: together, in seconds.
CAP_SECONDS = 4.0


@dataclass(frozen=True)
class Release:
    """One release's upgrade: where it starts, and what each revision declares."""

    #: The release this upgrade installs.
    name: str
    #: The previous release's heads. Already applied: in neither the walk nor
    #: the map.
    start_heads: Tuple[str, ...]
    #: Each revision the upgrade runs, and its declared lock bound in seconds.
    declared: Dict[str, float]


#: Oldest first; a release's walk ends where the next one's starts. A revision
#: declares the sum of its blocks' bounds, leaving out a block on a table that
#: an earlier revision of the same run creates: no other session can hold a
#: lock on it, so that block waits for nothing. 0.48.0's upgrade starts at
#: 0.47.0's heads and runs ``t449_identity_aliases``, whose ``SET LOCAL
#: lock_timeout = '250ms'`` bounds its one wait (behind a concurrent creation of
#: the same table). 0.49.0's starts at 0.48.0's released heads and runs
#: ``t2011_flag_environments``, which has two blocks: ``'500ms'`` for the lock
#: its new table's foreign key takes on ``feature_flags``, then ``'1500ms'``
#: for ``api_keys``, 2 s in all; then ``t2012_flag_split``, which has two blocks
#: of ``'1s'``, one for ``feature_flags`` and one for the table
#: ``t2011_flag_environments`` created, 1 s in all; then
#: ``t1934_metric_window``, which has one block of ``'500ms'``, for
#: ``metrics``, 0.5 s; and, where the modules branch exists,
#: ``modules_0006_saml_requests``, whose one block of ``'250ms'`` bounds the
#: same wait as ``t449_identity_aliases``'s, 0.25 s. 0.49.0's sum is 3.75 s
#: (+0.25 s for ``modules_0006_saml_requests``, from 3.5 s). From a database
#: already at
#: ``t2011_flag_environments`` (an install from ``main``, which no release
#: left) both of ``t2012_flag_split``'s blocks can wait, 2 s in all. 0.50.0's
#: starts at 0.49.0's heads and runs ``t2013_flag_approvals``, which has two
#: blocks of ``'500ms'``: one for the lock its policies table's foreign key
#: takes on ``users``, one for the lock its requests table's takes on
#: ``feature_flags``, 1 s in all; then ``t2014_flag_prerequisites``, which has
#: one block of ``'500ms'``, for the lock its table's foreign keys take on
#: ``feature_flags``, 0.5 s; then ``t1932_experiment_coverage``, which has
#: one block of ``'1s'``, for ``experiments``, 1 s. 0.50.0's sum is 2.5 s. In
#: that run ``t2013_flag_approvals`` already holds the lock on
#: ``feature_flags``, so ``t2014_flag_prerequisites``' block waits for
#: nothing; from a database already at ``t2013_flag_approvals`` (an install
#: from ``main``) it can wait the whole 0.5 s. 0.51.0's starts at 0.50.0's
#: heads and runs ``t2218_guardrails``, which has two blocks of ``'500ms'``:
#: one for the lock its new table's foreign key takes on ``metrics``, then
#: one for the lock the foreign key it adds takes on ``rollout_schedules``,
#: 1 s in all; then ``t2217_alert_hooks``, which has one block of
#: ``'250ms'``, for the creation of its own table, 0.25 s; then
#: ``t2213_metric_library``, which has two blocks: ``'250ms'`` for creating
#: its table (a wait behind a concurrent creation of the same table), then
#: ``'500ms'`` for ``metrics``, 0.75 s in all; and, where the modules branch
#: exists, ``modules_0007_sso_client_secret``, whose one block of ``'500ms'``
#: bounds the lock it takes on ``sso_configs``, 0.5 s. 0.51.0's sum is 2.5 s
#: (2.0 s in a core tree). 0.52.0 adds no revision, so it has no entry: its
#: heads are 0.51.0's, and 0.51.0's walk ends there. 0.53.0's starts at those
#: heads (``t2213_metric_library`` and, where the modules branch exists,
#: ``modules_0007_sso_client_secret``) and, where the modules branch exists,
#: runs ``modules_0008_databricks`` first, whose one block of ``'500ms'``
#: bounds the lock it takes on ``warehouse_connections``, 0.5 s; then
#: ``t2598_decision_criteria``, which has one block of ``'500ms'``, for
#: ``experiments``, 0.5 s; then
#: ``t2599_metric_kinds``, which has three blocks: ``'500ms'`` for
#: ``experiments``, ``'500ms'`` for ``metrics`` and ``'250ms'`` for
#: ``library_metrics``, 1.25 s in all. 0.53.0's sum is 2.25 s (1.75 s in a
#: core tree). In that run
#: ``t2598_decision_criteria`` already holds the lock on ``experiments``, so
#: ``t2599_metric_kinds``' first block waits for nothing, and a read of
#: ``experiments`` can wait 0.5 s + 0.5 s + 0.25 s = 1.25 s
#: (``READ_OF_EXPERIMENTS_WAIT``); from a database already at
#: ``t2598_decision_criteria`` the same 1.25 s. ``modules_0008_databricks``
#: holds ``warehouse_connections`` through the core chain, so a read of that
#: table can wait its 0.5 s and the core chain's 1.25 s, 1.75 s
#: (``READ_OF_WAREHOUSE_CONNECTIONS_WAIT``); no SDK route reads it. A tuple of
#: records, not a dict
#: keyed by release:
#: ``test_engine_versions_frozen.py`` reads a dict keyed ``N.N.N`` as a table of
#: stats-engine pins, and these are product releases.
RELEASES: Tuple[Release, ...] = (
    Release(
        name="0.48.0",
        start_heads=("t1812_user_totp", "modules_0005_redshift"),
        declared={"t449_identity_aliases": 0.25},
    ),
    # t2011: 500 ms on feature_flags, then 1500 ms on api_keys. t2012: 1 s on
    # feature_flags. t1934: 500 ms on metrics. modules_0006: 250 ms on the
    # creation of its own table.
    Release(
        name="0.49.0",
        start_heads=("t449_identity_aliases", "modules_0005_redshift"),
        declared={
            "t2011_flag_environments": 2,
            "t2012_flag_split": 1,
            "t1934_metric_window": 0.5,
            "modules_0006_saml_requests": 0.25,
        },
    ),
    # t2013: 500 ms on users, then 500 ms on feature_flags. t2014: 500 ms on
    # feature_flags. t1932: 1 s on experiments, for the column and its check
    # under one lock.
    Release(
        name="0.50.0",
        start_heads=("t1934_metric_window", "modules_0006_saml_requests"),
        declared={
            "t2013_flag_approvals": 1,
            "t2014_flag_prerequisites": 0.5,
            "t1932_experiment_coverage": 1,
        },
    ),
    # t2218: 500 ms on metrics (creating its table, whose foreign key
    # references it), then 500 ms on rollout_schedules (adding the foreign key
    # that references it). t2217: 250 ms on the creation of its own table.
    # t2213: 250 ms on the creation of library_metrics, then 500 ms on metrics.
    # modules_0007: 500 ms on sso_configs.
    Release(
        name="0.51.0",
        start_heads=("t1932_experiment_coverage", "modules_0006_saml_requests"),
        declared={
            "t2218_guardrails": 1,
            "t2217_alert_hooks": 0.25,
            "t2213_metric_library": 0.75,
            "modules_0007_sso_client_secret": 0.5,
        },
    ),
    # 0.52.0 runs no revision: 0.53.0 starts at 0.51.0's heads, which 0.52.0
    # leaves as they are. t2598: 500 ms on experiments, for both of its
    # columns under one lock. It is the first revision of 0.53.0's run, and
    # the run is one transaction: t2598 takes ACCESS EXCLUSIVE on experiments
    # and holds it until the run commits, so a later 0.53.0 revision in the
    # same upgrade runs inside that hold, and every read of experiments (each
    # assignment's first) queues through that revision's waits too. A later
    # 0.53.0 revision is to say so where it declares its bound. t2599: 500 ms
    # on experiments (its activation column; inside t2598's hold it waits for
    # nothing), then 500 ms on metrics and 250 ms on library_metrics (their
    # columns and checks, one ALTER each), all three inside t2598's hold.
    # modules_0008: 500 ms on warehouse_connections (its type constraint
    # dropped and created again); alembic applies it before t2598, and it
    # holds that table until the run commits.
    Release(
        name="0.53.0",
        start_heads=("t2213_metric_library", "modules_0007_sso_client_secret"),
        declared={
            "t2598_decision_criteria": 0.5,
            "t2599_metric_kinds": 1.25,
            "modules_0008_databricks": 0.5,
        },
    ),
)

#: The most a read of ``experiments`` (each assignment's first) can wait
#: through 0.53.0's upgrade, in seconds, as the migrations page and both
#: revisions' docstrings give it: ``t2598_decision_criteria``'s bound on
#: ``experiments``, then ``t2599_metric_kinds``' bounds on ``metrics`` and on
#: ``library_metrics``, which it waits for while ``experiments`` is held.
READ_OF_EXPERIMENTS_WAIT = 1.25
#: The most a read of ``warehouse_connections`` can wait through 0.53.0's
#: upgrade in a full tree, as the migrations page and the revision's
#: docstring give it: ``modules_0008_databricks``'s own bound, then the core
#: chain's waits, which it holds that table through.
READ_OF_WAREHOUSE_CONNECTIONS_WAIT = 1.75


def release(name: str) -> Release:
    """The entry of ``RELEASES`` for *name*."""
    (found,) = [entry for entry in RELEASES if entry.name == name]
    return found


def end_heads(name: str) -> Optional[Tuple[str, ...]]:
    """Where *name*'s walk ends: the next release's start heads, or ``None``
    (the current heads) for the newest release."""
    names = [entry.name for entry in RELEASES]
    index = names.index(name)
    return RELEASES[index + 1].start_heads if index + 1 < len(RELEASES) else None


def _script() -> ScriptDirectory:
    return ScriptDirectory.from_config(Config(str(ALEMBIC_INI)))


def _known(script: ScriptDirectory) -> Set[str]:
    return {revision.revision for revision in script.walk_revisions()}


def _parents(script: ScriptDirectory, revision: str) -> Tuple[str, ...]:
    found = script.get_revision(revision)
    down = found.down_revision
    if down is None:
        parents: Tuple[str, ...] = ()
    elif isinstance(down, str):
        parents = (down,)
    else:
        parents = tuple(down)
    depends = found.dependencies
    if isinstance(depends, str):
        parents += (depends,)
    elif depends:
        parents += tuple(depends)
    return parents


def ancestors(script: ScriptDirectory, heads: Iterable[str]) -> Set[str]:
    """*heads* and every revision below them."""
    seen: Set[str] = set()
    stack = list(heads)
    while stack:
        revision = stack.pop()
        if revision in seen:
            continue
        seen.add(revision)
        stack.extend(_parents(script, revision))
    return seen


def walk(
    script: ScriptDirectory,
    release: Release,
    end_heads: Optional[Iterable[str]] = None,
) -> List[str]:
    """The revisions *release*'s upgrade runs in this profile, sorted.

    Ancestors of *end_heads* (the current heads when ``None``) minus the
    ancestors of the start heads this profile has.
    """
    known = _known(script)
    start = [head for head in release.start_heads if head in known]
    assert start, (
        f"none of the start heads {release.start_heads} exists in this tree: a "
        "walk from nowhere would take in every revision"
    )
    end = (
        script.get_heads()
        if end_heads is None
        else [head for head in end_heads if head in known]
    )
    return sorted(ancestors(script, end) - ancestors(script, start))


def problems(
    script: ScriptDirectory, releases: Tuple[Release, ...]
) -> Dict[str, List[str]]:
    """What each release's walk refuses, as ``{release: [problem, ...]}``."""
    found: Dict[str, List[str]] = {}
    for index, entry in enumerate(releases):
        following = releases[index + 1] if index + 1 < len(releases) else None
        end = None if following is None else following.start_heads
        revisions = walk(script, entry, end)
        missing = [revision for revision in revisions if revision not in entry.declared]
        if missing:
            found.setdefault(entry.name, []).append(
                f"revisions with no declared lock bound: {missing}"
            )
        total = sum(entry.declared.get(revision, 0.0) for revision in revisions)
        if total > CAP_SECONDS:
            found.setdefault(entry.name, []).append(
                f"declared lock sum {total:g} s exceeds {CAP_SECONDS:g} s"
            )
    return found


def test_every_revision_each_release_runs_is_declared_and_the_sum_fits():
    script = _script()
    for entry in RELEASES:
        print(f"{entry.name}: walk {walk(script, entry, end_heads(entry.name))}")
    assert problems(script, RELEASES) == {}


def test_the_releases_are_named_once_each():
    names = [entry.name for entry in RELEASES]
    assert names and len(names) == len(set(names)), names


def test_0_48_0_runs_t449_alone_from_0_47_0_and_declares_a_quarter_second():
    """The walk excludes 0.47.0's heads in both profiles: from
    ``t1812_user_totp`` (with ``modules_0005_redshift`` where it exists) the
    upgrade runs ``t449_identity_aliases`` and nothing else."""
    entry = release("0.48.0")
    assert walk(_script(), entry, release("0.49.0").start_heads) == [
        "t449_identity_aliases"
    ]
    assert entry.declared == {"t449_identity_aliases": 0.25}


def test_0_49_0_starts_at_0_48_0s_released_heads_and_declares_three_and_three_quarter_seconds():
    """0.48.0's walk now ends at 0.48.0's released heads, which shipped in
    v0.48.0 (``t449_identity_aliases`` and, where the modules branch exists,
    ``modules_0005_redshift``), and 0.49.0's starts there. In both profiles
    0.49.0's upgrade runs ``t2011_flag_environments``, which declares 2 s,
    ``t2012_flag_split``, which declares 1 s, and ``t1934_metric_window``, which
    declares 0.5 s; where the modules branch exists it also runs
    ``modules_0006_saml_requests``, which declares 0.25 s: 3.75 s, 0.25 s more
    than the 3.5 s before it, under the 4 s cap. alembic runs that revision
    first, before ``t2011_flag_environments`` takes the ``api_keys`` lock, so
    no SDK request queues through its wait (the migrations page says so)."""
    entry = release("0.49.0")
    assert entry.start_heads == ("t449_identity_aliases", "modules_0005_redshift")
    assert end_heads("0.48.0") == entry.start_heads
    core = ["t1934_metric_window", "t2011_flag_environments", "t2012_flag_split"]
    full = (REPO_ROOT / "modules").is_dir()
    expected = sorted(core + ["modules_0006_saml_requests"]) if full else core
    assert walk(_script(), entry, end_heads("0.49.0")) == expected
    assert entry.declared == {
        "t2011_flag_environments": 2,
        "t2012_flag_split": 1,
        "t1934_metric_window": 0.5,
        "modules_0006_saml_requests": 0.25,
    }
    assert sum(entry.declared.values()) == 3.75
    assert CAP_SECONDS == 4.0
    if full:
        order = [
            step.revision.revision
            for step in _script()._upgrade_revs("heads", entry.start_heads)
        ]
        assert order[0] == "modules_0006_saml_requests", order


def test_0_50_0_starts_at_0_49_0s_heads_and_declares_two_and_a_half_seconds():
    """0.49.0's walk now ends at 0.49.0's heads (``t1934_metric_window`` and,
    where the modules branch exists, ``modules_0006_saml_requests``), and 0.50.0's
    starts there. In both profiles 0.50.0's upgrade runs
    ``t2013_flag_approvals``, which declares 1 s,
    ``t2014_flag_prerequisites``, which declares 0.5 s, and
    ``t1932_experiment_coverage``, which declares 1 s for its one block on
    ``experiments``: 2.5 s, 1 s more than the 1.5 s before it, and 1.5 s of
    the cap are left."""
    entry = release("0.50.0")
    assert entry.start_heads == ("t1934_metric_window", "modules_0006_saml_requests")
    assert end_heads("0.49.0") == entry.start_heads
    assert end_heads("0.50.0") == release("0.51.0").start_heads
    # The walk is sorted by id; the run applies them in the chain's order,
    # the experiments block last.
    assert walk(_script(), entry, end_heads("0.50.0")) == [
        "t1932_experiment_coverage",
        "t2013_flag_approvals",
        "t2014_flag_prerequisites",
    ]
    known = _known(_script())
    start = tuple(head for head in entry.start_heads if head in known)
    # To 0.50.0's core head, not ``heads``: a later release's revisions are
    # not part of this run.
    order = [
        step.revision.revision
        for step in _script()._upgrade_revs("t1932_experiment_coverage", start)
    ]
    assert order == [
        "t2013_flag_approvals",
        "t2014_flag_prerequisites",
        "t1932_experiment_coverage",
    ], order
    assert entry.declared == {
        "t2013_flag_approvals": 1,
        "t2014_flag_prerequisites": 0.5,
        "t1932_experiment_coverage": 1,
    }
    assert sum(entry.declared.values()) == 2.5
    assert CAP_SECONDS - sum(entry.declared.values()) == 1.5


def test_0_51_0_runs_t2218_t2217_then_t2213_and_in_a_full_tree_modules_0007_first_and_declares_two_and_a_half_seconds():
    """0.50.0's walk now ends at 0.50.0's heads (``t1932_experiment_coverage``
    and, where the modules branch exists, ``modules_0006_saml_requests``), and
    0.51.0's starts there. In both profiles 0.51.0's upgrade runs
    ``t2218_guardrails``, which declares 1 s: its two blocks of 500 ms, on
    ``metrics`` and then on ``rollout_schedules``; then
    ``t2217_alert_hooks``, which declares 0.25 s for its one block of 250 ms,
    on the creation of its own table; and then ``t2213_metric_library``,
    which declares 0.75 s: 250 ms on the creation of its own table, then
    500 ms on ``metrics``. Where the modules branch exists it also runs
    ``modules_0007_sso_client_secret``, which declares 0.5 s: its one block
    of 500 ms, on ``sso_configs``. That is 2.5 s, and 1.5 s of the cap are
    left; a core tree runs the three core revisions and no other, 2.0 s.
    alembic applies the modules branch's revision before the core chain's
    (the revision's docstring says so)."""
    entry = release("0.51.0")
    assert entry.start_heads == (
        "t1932_experiment_coverage",
        "modules_0006_saml_requests",
    )
    assert end_heads("0.50.0") == entry.start_heads
    assert end_heads("0.51.0") == release("0.53.0").start_heads
    full = (REPO_ROOT / "modules").is_dir()
    # The walk is sorted by id, and is the declared revisions this profile
    # has; the run applies them in another order.
    walked = walk(_script(), entry, end_heads("0.51.0"))
    assert walked == sorted(
        revision
        for revision in entry.declared
        if full or not revision.startswith("modules_")
    )
    core_walk = [
        "t2213_metric_library",
        "t2217_alert_hooks",
        "t2218_guardrails",
    ]
    assert walked == (
        ["modules_0007_sso_client_secret", *core_walk] if full else core_walk
    )
    known = _known(_script())
    start = tuple(head for head in entry.start_heads if head in known)
    # To 0.51.0's heads, not ``heads``: a later release's revisions are not
    # part of this run.
    end = tuple(head for head in end_heads("0.51.0") if head in known)
    # The order alembic applies them in, written out: not the walk's.
    order = [step.revision.revision for step in _script()._upgrade_revs(end, start)]
    applied = [
        "t2218_guardrails",
        "t2217_alert_hooks",
        "t2213_metric_library",
    ]
    if full:
        applied = ["modules_0007_sso_client_secret", *applied]
    assert order == applied, order
    assert entry.declared == {
        "t2218_guardrails": 1,
        "t2217_alert_hooks": 0.25,
        "t2213_metric_library": 0.75,
        "modules_0007_sso_client_secret": 0.5,
    }
    assert sum(entry.declared.values()) == 2.5
    assert CAP_SECONDS - sum(entry.declared.values()) == 1.5
    if full:
        replay = [
            step.revision.revision
            for step in _script()._upgrade_revs("heads", release("0.49.0").start_heads)
        ]
        assert replay[:2] == [
            "modules_0006_saml_requests",
            "modules_0007_sso_client_secret",
        ], replay


def test_0_53_0_starts_at_0_51_0s_heads_runs_modules_0008_then_t2598_then_t2599_and_declares_two_and_a_quarter_seconds():
    """0.52.0 runs no revision and has no entry, so 0.51.0's walk ends where
    0.53.0's starts: 0.51.0's heads (``t2213_metric_library`` and, where the
    modules branch exists, ``modules_0007_sso_client_secret``), which 0.52.0
    leaves as they are. In both profiles 0.53.0's upgrade runs
    ``t2598_decision_criteria``, which declares 0.5 s for its one block of
    500 ms, on ``experiments``, and then ``t2599_metric_kinds``, which declares
    1.25 s for its three blocks: 500 ms on ``experiments``, 500 ms on
    ``metrics`` and 250 ms on ``library_metrics``. Where the modules branch
    exists it runs ``modules_0008_databricks`` before both, which declares
    0.5 s for its one block of 500 ms, on ``warehouse_connections``. That is
    2.25 s in a full tree, and 1.75 s of the cap are left; a core tree runs
    the two core revisions and no other, 1.75 s. The order is written out
    exactly, as alembic applies it from the start heads to ``heads``:
    ``modules_0008_databricks`` first, whatever order the revisions merged
    in, then ``t2598_decision_criteria``, so ``t2599_metric_kinds`` runs
    inside its hold on ``experiments``. Each later 0.53.0 revision rewrites
    these lists to the exact run."""
    names = [entry.name for entry in RELEASES]
    assert names[-2:] == ["0.51.0", "0.53.0"], names
    entry = release("0.53.0")
    assert entry.start_heads == (
        "t2213_metric_library",
        "modules_0007_sso_client_secret",
    )
    assert end_heads("0.51.0") == entry.start_heads
    assert end_heads("0.53.0") is None
    full = (REPO_ROOT / "modules").is_dir()
    core_walk = ["t2598_decision_criteria", "t2599_metric_kinds"]
    assert walk(_script(), entry, end_heads("0.53.0")) == (
        ["modules_0008_databricks", *core_walk] if full else core_walk
    )
    known = _known(_script())
    start = tuple(head for head in entry.start_heads if head in known)
    order = [step.revision.revision for step in _script()._upgrade_revs("heads", start)]
    if full:
        assert order == [
            "modules_0008_databricks",
            "t2598_decision_criteria",
            "t2599_metric_kinds",
        ], order
    else:
        assert order == ["t2598_decision_criteria", "t2599_metric_kinds"], order
    assert entry.declared == {
        "t2598_decision_criteria": 0.5,
        "t2599_metric_kinds": 1.25,
        "modules_0008_databricks": 0.5,
    }
    assert sum(entry.declared.values()) == 2.25
    assert CAP_SECONDS - sum(entry.declared.values()) == 1.75


@pytest.mark.modules
def test_0_53_0_modules_0008_databricks_declares_its_bound_and_a_read_of_warehouse_connections_waits_at_most_one_and_three_quarter_seconds():
    """``modules_0008_databricks`` declares its one block's bound, read from
    the revision's own constant, and holds ``warehouse_connections`` from that
    block until the run commits, through the core chain's waits: a read of
    that table can wait 0.5 s and then ``READ_OF_EXPERIMENTS_WAIT``, as the
    migrations page and the revision's docstring give it."""
    bound = _bound("modules_0008_databricks", "_LOCK_TIMEOUT")
    assert release("0.53.0").declared["modules_0008_databricks"] == bound == 0.5
    assert bound + READ_OF_EXPERIMENTS_WAIT == READ_OF_WAREHOUSE_CONNECTIONS_WAIT
    assert READ_OF_WAREHOUSE_CONNECTIONS_WAIT == 1.75 < CAP_SECONDS


def _bound(revision: str, constant: str) -> float:
    """*revision*'s module constant *constant*, a ``lock_timeout`` such as
    ``'500ms'``, in seconds."""
    spec = importlib.util.spec_from_file_location(
        f"_bound_{revision}", _script().get_revision(revision).path
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    value = getattr(module, constant)
    found = re.fullmatch(r"([1-9][0-9]*)ms", value)
    assert found, f"{revision}.{constant} = {value!r}: not a whole number of ms"
    return int(found.group(1)) / 1000


def test_0_53_0_a_read_of_experiments_waits_at_most_one_and_a_quarter_seconds():
    """The number the migrations page and both revisions give, from the
    revisions' own constants: ``t2598_decision_criteria`` holds
    ``experiments`` from its block on, and ``t2599_metric_kinds`` then waits
    for ``metrics`` and for ``library_metrics`` inside that hold, so a read of
    ``experiments`` can wait for all three. ``t2599_metric_kinds``' own block
    on ``experiments`` waits for nothing in that run. Its declared 1.25 s is
    its three blocks' sum. A longer bound on any of the three moves the number
    the page gives, and comes back here first."""
    t2598 = _bound("t2598_decision_criteria", "_LOCK_TIMEOUT")
    metrics = _bound("t2599_metric_kinds", "_METRICS_LOCK_TIMEOUT")
    library_metrics = _bound("t2599_metric_kinds", "_LIBRARY_METRICS_LOCK_TIMEOUT")
    assert t2598 + metrics + library_metrics == READ_OF_EXPERIMENTS_WAIT == 1.25, (
        t2598,
        metrics,
        library_metrics,
    )
    experiments = _bound("t2599_metric_kinds", "_EXPERIMENTS_LOCK_TIMEOUT")
    assert release("0.53.0").declared["t2599_metric_kinds"] == (
        experiments + metrics + library_metrics
    )


def test_no_0_53_0_revision_commits_part_of_the_run():
    """0.53.0's run is one transaction, which is what puts every later wait
    inside ``t2598_decision_criteria``'s hold and makes a refusal roll back
    the whole run: no revision of it opens an ``autocommit_block`` or writes a
    ``COMMIT``, either of which would end that transaction part-way."""
    script = _script()
    known = _known(script)
    revisions = [name for name in release("0.53.0").declared if name in known]
    assert "t2598_decision_criteria" in revisions, revisions
    for name in revisions:
        source = Path(script.get_revision(name).path).read_text(encoding="utf-8")
        assert "autocommit_block" not in source, name
        assert "COMMIT" not in source, name


def test_a_declared_bound_is_a_positive_number_or_zero():
    for entry in RELEASES:
        for revision, seconds in entry.declared.items():
            assert isinstance(seconds, (int, float)), (entry.name, revision)
            assert 0 <= seconds <= CAP_SECONDS, (entry.name, revision, seconds)


# ---------------------------------------------------------------------------
# 0.47.0's revisions, which an upgrade from 0.46.0 or earlier also runs
# ---------------------------------------------------------------------------
#: The revisions v0.47.0 added. None bounds its locks; the self-hosting
#: migrations page says so for an upgrade that skips 0.47.0.
V0_47_0_REVISIONS = ("4955571d232c", "t1812_user_totp", "modules_0005_redshift")
#: The ``op`` calls that alter an existing table, and the position of the
#: table among each call's arguments.
_ALTERING_OPS = {
    "add_column": 0,
    "alter_column": 0,
    "drop_column": 0,
    "drop_constraint": 1,
    "create_check_constraint": 1,
    "create_unique_constraint": 1,
    "create_foreign_key": 1,
}


def _revision_paths(script: ScriptDirectory) -> Dict[str, Path]:
    """The files of 0.47.0's revisions this tree has.

    A core tree (``scripts/core_build.sh`` deletes ``modules/``) has no modules
    branch, and must not have ``modules_0005_redshift`` either.
    """
    known = _known(script)
    full = (REPO_ROOT / "modules").is_dir()
    expected = {
        revision
        for revision in V0_47_0_REVISIONS
        if full or not revision.startswith("modules_")
    }
    present = {revision for revision in V0_47_0_REVISIONS if revision in known}
    assert present == expected, (sorted(present), sorted(expected))
    return {revision: Path(script.get_revision(revision).path) for revision in present}


def _altered_tables(path: Path) -> Set[str]:
    """The tables ``upgrade()`` alters with an ``op`` call, constants resolved."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: Dict[str, str] = {}
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            names[node.targets[0].id] = node.value.value
    tables: Set[str] = set()
    for node in tree.body:
        if not (isinstance(node, ast.FunctionDef) and node.name == "upgrade"):
            continue
        for call in ast.walk(node):
            if not (
                isinstance(call, ast.Call)
                and isinstance(call.func, ast.Attribute)
                and isinstance(call.func.value, ast.Name)
                and call.func.value.id == "op"
                and call.func.attr in _ALTERING_OPS
                and len(call.args) > _ALTERING_OPS[call.func.attr]
            ):
                continue
            table = call.args[_ALTERING_OPS[call.func.attr]]
            if isinstance(table, ast.Constant) and isinstance(table.value, str):
                tables.add(table.value)
            elif isinstance(table, ast.Name) and table.id in names:
                tables.add(names[table.id])
    return tables


def test_0_47_0_revisions_set_no_lock_timeout_and_4955571d232c_alters_experiments_and_variants():
    """The page's last sentence about an upgrade from 0.46.0 or earlier: none of
    0.47.0's revisions sets a lock timeout, so the waits behind them are
    unbounded, and 4955571d232c alters ``experiments`` and ``variants``, which
    SDK requests read."""
    paths = _revision_paths(_script())
    for revision, path in sorted(paths.items()):
        source = path.read_text(encoding="utf-8")
        assert "lock_timeout" not in source.lower(), f"{revision} sets lock_timeout"
    altered = _altered_tables(paths["4955571d232c"])
    assert {"experiments", "variants"} <= altered, sorted(altered)
