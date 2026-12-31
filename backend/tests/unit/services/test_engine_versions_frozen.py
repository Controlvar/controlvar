"""
The engine versions frozen on main, and the proof that a frozen version's pins
cannot change.

The rule: an engine-changing PR bumps ``ENGINE_VERSION`` to the next minor and
appends it to ``RELEASED_ENGINE_VERSIONS`` ("frozen on main") in the same
change.  A frozen version's entries are never edited, and no key is ever added
under one.  A PR is engine-changing when, for the same database rows and
request, it adds, removes or changes any number, decision (winner,
recommendation, Bayesian decision, ``can_stop``) or allocation weight that a
path stamping ``engine_version`` returns, caches or persists: results and its
snapshots, Bayesian, CUPED, sequential, and the bandit's state, history and
status.  A revert of an engine-changing PR bumps again.

Every table that pins an output per engine version is registered in
``PIN_TABLES``.  ``FROZEN_DIGESTS`` holds one digest per frozen version: the
sha256 of the canonical JSON (sorted keys, no whitespace) of that version's
entry in each registered table.  A table with no entry for a version
contributes nothing to that version's digest, so a new table whose first entry
is a new version changes no existing digest.  The dict only ever grows by
appending a line; so does ``FROZEN_VERSIONS``, the literal of the frozen
versions in order.  The engine-changing PR appends to all three: the tuple
``RELEASED_ENGINE_VERSIONS``, ``FROZEN_DIGESTS`` and ``FROZEN_VERSIONS``.
Replacing a hash or adding a key under a frozen version
changes that version's digest and fails here; the failing line names the
version.

A source scan reads every module under ``backend/tests/unit`` (files only, not
git: core-build has no ``.git``) and fails on a version-keyed table that is not
registered, so a new table cannot escape the freeze.

To freeze a new version: append it to ``RELEASED_ENGINE_VERSIONS`` in
``test_sufficient_stats_fingerprint.py``, bump ``ENGINE_VERSION``, add the
version's entries to every pin table, append its digest to ``FROZEN_DIGESTS``
(run this module; the failure prints the value) and its version to
``FROZEN_VERSIONS``.
"""

import ast
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from backend.app.core.stats_engine import ENGINE_VERSION
from backend.tests.unit.services import (
    test_binomial_metric_result_characterisation as characterisation,
)
from backend.tests.unit.services import test_ended_experiment_recommendation as ended
from backend.tests.unit.services import test_engine_fingerprint as engine_fingerprint
from backend.tests.unit.services import (
    test_lower_is_better_fingerprint as lower_is_better,
)
from backend.tests.unit.services import test_mean_views_engine_bump as mean_views
from backend.tests.unit.services import test_results_correction_pins as correction_pins
from backend.tests.unit.services import test_revenue_per_user_routing as revenue
from backend.tests.unit.services import test_sufficient_stats_fingerprint as sufficient
from backend.tests.unit.services import test_value_metrics_per_user as value_metrics

pytestmark = [pytest.mark.unit, pytest.mark.regression]

_VERSION = re.compile(r"^\d+\.\d+\.\d+$")
_UNIT_DIR = Path(__file__).resolve().parents[1]
_THIS = "services/test_engine_versions_frozen.py"

RELEASED_ENGINE_VERSIONS = sufficient.RELEASED_ENGINE_VERSIONS

#: Every table that pins an output per engine version: (path under
#: ``backend/tests/unit``, name) -> the table.
PIN_TABLES: Dict[Tuple[str, str], Dict[str, Any]] = {
    (
        "services/test_sufficient_stats_fingerprint.py",
        "SUFFICIENT_STATS_FINGERPRINTS",
    ): sufficient.SUFFICIENT_STATS_FINGERPRINTS,
    (
        "services/test_revenue_per_user_routing.py",
        "REVENUE_RESULTS_FINGERPRINTS",
    ): revenue.REVENUE_RESULTS_FINGERPRINTS,
    (
        "services/test_engine_fingerprint.py",
        "ENGINE_FINGERPRINTS",
    ): engine_fingerprint.ENGINE_FINGERPRINTS,
    (
        "services/test_lower_is_better_fingerprint.py",
        "LOWER_IS_BETTER_FINGERPRINTS",
    ): lower_is_better.LOWER_IS_BETTER_FINGERPRINTS,
    (
        "services/test_results_correction_pins.py",
        "ONE_TREATMENT_PINS",
    ): correction_pins.ONE_TREATMENT_PINS,
    (
        "services/test_binomial_metric_result_characterisation.py",
        "CHARACTERISATIONS",
    ): characterisation.CHARACTERISATIONS,
    (
        "services/test_value_metrics_per_user.py",
        "VALUE_RESULTS_FINGERPRINTS",
    ): value_metrics.VALUE_RESULTS_FINGERPRINTS,
    (
        "services/test_sufficient_stats_fingerprint.py",
        "PER_USER_MEAN_CASE_DIGESTS",
    ): sufficient.PER_USER_MEAN_CASE_DIGESTS,
    (
        "services/test_mean_views_engine_bump.py",
        "MEAN_VIEW_PINS",
    ): mean_views.MEAN_VIEW_PINS,
    (
        "services/test_mean_views_engine_bump.py",
        "CUPED_MEAN_PINS",
    ): mean_views.CUPED_MEAN_PINS,
    (
        "services/test_ended_experiment_recommendation.py",
        "ENDED_EXPERIMENT_PINS",
    ): ended.ENDED_EXPERIMENT_PINS,
}

#: One digest per frozen version.  Append a line; never edit one.
FROZEN_DIGESTS: Dict[str, str] = {
    "1.1.0": "5a4a6ab77102d4c5fbb2a859460c841fb1db7189dafd8469cba5fcd327d72a10",
    "1.2.0": "5deca8a606e4774105fb6fe87aef0f04534c08f3707386933e2ba6ce33992477",
    "1.3.0": "85047995d86198ceec4a21eddd772c6df22b17b911017310ffc1dcf3f5b70eac",
    "1.4.0": "863715ed587943b3b45b8940c8037461e316c9154400d70d3ff817943ae69537",
    "1.5.0": "428844d519af491070788ffdead8493147ae1731cc0bc11d0ef07ba92d6da64f",
    # 1.6.0 (#1385) changes a lower-is-better bandit, which no pin table
    # runs: its entries are 1.5.0's, so its digest is too.
    "1.6.0": "428844d519af491070788ffdead8493147ae1731cc0bc11d0ef07ba92d6da64f",
    # 1.7.0 (#439): 1.6.0's entries, plus the count, duration and custom
    # results in VALUE_RESULTS_FINGERPRINTS, a table whose first entry it is.
    "1.7.0": "1aab98b378814d91fe0c8644b0b240162fbf1d053e64f0da80a21c36cc2a148b",
    # 1.8.0 (#1496): every treatment carries its difference from the control,
    # the intervals and the impact.
    "1.8.0": "91f5a1aa619dfced9f782544d9ddfefd5553c8323ccee13b43b374cf45b126fd",
    # 1.9.0 (#1776): 1.8.0's entries, except ENGINE_FINGERPRINTS, whose
    # dataset runs the segment breakdown (Fisher's exact test per segment).
    "1.9.0": "c358e3eb90dce1f4f767c4a9ce600ded5ccacb9fb33c1dc84ed17b626c65198b",
    # 1.10.0 (#448): 1.9.0's entries, except ENGINE_FINGERPRINTS, whose
    # dataset adds the balanced-groups estimate.
    "1.10.0": "ec55320811f62c109954076e2d76e053cab9ef00c0563a46f7f2683c8bfa1195",
    # 1.11.0: 1.10.0's entries, except where a pinned fixture has a
    # significant treatment against a control with no conversions, which is
    # now the winner: the characterisation's edges-* cases and the binomial
    # fingerprint.
    "1.11.0": "71c2e2348fd22c1b804a09939c9a2c90636d7caf14b5f7c75e650f979902eaa2",
    # 1.12.0 (#1969): 1.11.0's entries, except ENGINE_FINGERPRINTS, whose
    # dataset runs the breakdown's heterogeneity flag and adds the walk data.
    "1.12.0": "a2f02f83762ab8c2dbb84320cf95a8c2c3e2a2701bcfabf514b0fae476ffbdf9",
    # 1.13.0 (#2041): a mean metric's p-value from a permutation test of
    # Welch's t; per_user_mean_metric_result and its cases are pinned for the
    # first time, and the revenue and value-metric results move.
    "1.13.0": "f70d95a6a5b050620e60eab6b30e9238f07be49b754679ae60cf73f6bb14b47d",
    # 1.14.0 (#1934) changes only a metric with a conversion window, which no
    # pin table runs: its entries are 1.13.0's, so its digest is too.
    "1.14.0": "f70d95a6a5b050620e60eab6b30e9238f07be49b754679ae60cf73f6bb14b47d",
    # 1.15.0 (#2214): a mean metric's sequential analysis compares means.  The
    # eight tables before it carry 1.14.0's entries; MEAN_VIEW_PINS, whose
    # first entry it is, pins the sequential view's new answer and the other
    # five views' answers from before the mean views.
    "1.15.0": "1902eebb2b3d5d3e10a3c3517bf4a50683bef405e33cebfe5287fe0418abf814",
    # 1.16.0 (#2214): a mean metric's Bayesian analysis compares means.  The
    # eight tables before MEAN_VIEW_PINS carry 1.15.0's entries; its entry
    # pins the Bayesian view's new answer, and the other five views' 1.15.0
    # answers.
    "1.16.0": "34f5903b1141dd4e0744a71fc660a748aacc4e94a5de73d48b992ad7b4d5994d",
    # 1.17.0 (#2383) changes only which metric an experiment with no primary
    # metric, or several, is analysed on: its entries are 1.16.0's, so its
    # digest is too.
    "1.17.0": "34f5903b1141dd4e0744a71fc660a748aacc4e94a5de73d48b992ad7b4d5994d",
    # 1.18.0 (#2214): a mean metric's sample-size plan and daily series read
    # its values.  The eight tables before MEAN_VIEW_PINS carry 1.17.0's
    # entries; its entry pins those two views' new answers, and the other
    # four views' 1.17.0 answers.
    "1.18.0": "e6d26db759ebf22ded22785b4716bc2893eeaefee6af17e0a604fcfef31bbd9e",
    # 1.19.0 (#2214): a mean metric's live stream and breakdown read its
    # values.  The eight tables before MEAN_VIEW_PINS carry 1.18.0's
    # entries; its entry pins those two views' new answers, and the other
    # four views' 1.18.0 answers.
    "1.19.0": "7313944cb7f46dd1add158ca6daa3f2283d91cef62d80c0cc464b205a63c4cb4",
    # 1.20.0 (#2214): an experiment that stores winsorization has each
    # user's total of a mean metric capped.  No fixture stores it: the eight
    # tables before MEAN_VIEW_PINS carry 1.19.0's entries, and its entry pins
    # every view's answer moved only by the new ``winsorization`` field,
    # null.
    "1.20.0": "126e85dd2d956727ddfbcbf0bdfae033e9b4f52476a10efe525744202df84aec",
    # 1.21.0 (#2214): CUPED compares a revenue, count, duration or custom
    # metric.  The nine tables before it carry 1.20.0's entries; its own
    # table, CUPED_MEAN_PINS, whose first entry it is, pins /cuped's answer
    # under none, cuped and winsorization.
    "1.21.0": "8876b018d346a4383c955e898e6c4c90774b0a8a5f59f94ce3ffbae5cb2db1cb",
    # 1.22.0: 1.21.0's entries, plus ENDED_EXPERIMENT_PINS, a table whose
    # first entry it is (a completed or archived experiment is INCONCLUSIVE
    # where it was CONTINUE_TESTING).
    "1.22.0": "b8ee1f942984876abfec7851db7d8c44a8c441cdf67e39fc9d9b16b939bd9094",
    # 1.23.0 (#2513): a conversion metric's sequential analysis takes the
    # larger of the Agresti-Caffo and the pooled variance.  ENGINE_FINGERPRINTS
    # moves (its dataset gains an uneven-split case); the other tables carry
    # 1.22.0's entries.
    "1.23.0": "26e40be2e3d2de2b69e8d9fb0d4fcc4f954c1afae6404fdb417ac088b0a20165",
    # 1.24.0 (#2514): the sequential analysis applies at most 0.01 of a
    # conversion metric's stored tau^2 and 0.001 of a mean's.
    # ENGINE_FINGERPRINTS moves (its dataset gains a stored tau^2 of 1 through
    # each entry point); the other tables carry 1.23.0's entries.
    "1.24.0": "618b8ea608a18a53d0c83e7e15e4c7c28a8f9ebb0669033f8f4aa144470d960b",
    # 1.25.0 (#2598): an experiment with decision criteria is decided from
    # them.  ENGINE_FINGERPRINTS moves (its dataset gains the verdict on fixed
    # inputs, and each confidence sequence the observed difference); the
    # other tables carry 1.24.0's entries.
    "1.25.0": "c14d9e4a817a248cac4e0217bab336a09ddaf4960aeb17a992ddbcdd704a3555",
    # 1.26.0 (#2627) changes only the days the sequential analysis and the
    # live stream count for an experiment whose end date has passed, which no
    # pin table runs: its entries are 1.25.0's, so its digest is too.
    "1.26.0": "c14d9e4a817a248cac4e0217bab336a09ddaf4960aeb17a992ddbcdd704a3555",
    # 1.27.0 (#2599): a metric's delay and lookback, and retention metrics;
    # a metric with none of them is analysed as before, and no entry here
    # moves, so 1.26.0's entries.
    "1.27.0": "c14d9e4a817a248cac4e0217bab336a09ddaf4960aeb17a992ddbcdd704a3555",
    # 1.28.0 (#2599): ratio metrics; a metric that is not a ratio is analysed
    # as before, and no entry here moves, so 1.27.0's entries.
    "1.28.0": "c14d9e4a817a248cac4e0217bab336a09ddaf4960aeb17a992ddbcdd704a3555",
    # 1.29.0 (#2719): a conversion metric's Bayesian decision waits for 10 of
    # each outcome in every variant.  ENGINE_FINGERPRINTS moves (``analyze``
    # returns ``decision_reason``, and the dataset gains the cases under the
    # minimum); the other tables carry 1.28.0's entries.
    "1.29.0": "b74cb1cf1ffa090513c5f649979d1802e3b63a5cd13e5ee9e54d2550b64247d8",
    # 1.30.0 (#2599): funnel metrics; a metric that is not a funnel is analysed
    # as before, and no entry here moves, so 1.29.0's entries.
    "1.30.0": "b74cb1cf1ffa090513c5f649979d1802e3b63a5cd13e5ee9e54d2550b64247d8",
    # 1.31.0 (#2599): the activation event; an experiment without one is
    # analysed as before, and no entry here moves, so 1.30.0's entries.
    "1.31.0": "b74cb1cf1ffa090513c5f649979d1802e3b63a5cd13e5ee9e54d2550b64247d8",
}


#: The frozen versions, oldest first, as a literal that only ever grows by
#: appending.  The engine-changing PR appends its version to all three of
#: ``RELEASED_ENGINE_VERSIONS``, ``FROZEN_DIGESTS`` and this tuple.  It is what
#: stops a frozen middle version being dropped from the first two together.
FROZEN_VERSIONS: Tuple[str, ...] = (
    "1.1.0",
    "1.2.0",
    "1.3.0",
    "1.4.0",
    "1.5.0",
    "1.6.0",
    "1.7.0",
    "1.8.0",
    "1.9.0",
    "1.10.0",
    "1.11.0",
    "1.12.0",
    "1.13.0",
    "1.14.0",
    "1.15.0",
    "1.16.0",
    "1.17.0",
    "1.18.0",
    "1.19.0",
    "1.20.0",
    "1.21.0",
    "1.22.0",
    "1.23.0",
    "1.24.0",
    "1.25.0",
    "1.26.0",
    "1.27.0",
    "1.28.0",
    "1.29.0",
    "1.30.0",
    "1.31.0",
)


def _key(version: str) -> Tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def version_digest(version: str, tables=None) -> str:
    """sha256 of the canonical JSON of ``version``'s entry in each table."""
    tables = PIN_TABLES if tables is None else tables
    entries = {
        f"{path}::{name}": table[version]
        for (path, name), table in tables.items()
        if version in table
    }
    payload = json.dumps(entries, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def test_engine_versions_that_shipped_are_recorded():
    """1.5.0 shipped in v0.38.0 and v0.39.0 (#1383, #1400) while the tuple
    still ended at 1.4.0, so its hashes could be replaced with no test failing.
    Every frozen version has a digest, and every digest has a frozen version."""
    assert set(FROZEN_DIGESTS) == set(RELEASED_ENGINE_VERSIONS)


def test_a_frozen_version_is_never_dropped():
    """``FROZEN_VERSIONS`` is an append-only literal.  The tuple must start with
    it, and it must be the digest keys in order, so dropping a frozen version
    (the first as much as a middle one) from the tuple and its digest line
    together fails here."""
    assert RELEASED_ENGINE_VERSIONS[: len(FROZEN_VERSIONS)] == FROZEN_VERSIONS, (
        f"RELEASED_ENGINE_VERSIONS {RELEASED_ENGINE_VERSIONS} no longer starts "
        f"with the frozen versions {FROZEN_VERSIONS}: a frozen version is "
        "never removed or reordered"
    )
    assert tuple(FROZEN_DIGESTS) == FROZEN_VERSIONS


def test_the_running_engine_is_the_last_frozen_version():
    """A bump without the append, or an append without the bump, fails here."""
    assert ENGINE_VERSION == RELEASED_ENGINE_VERSIONS[-1], (
        f"ENGINE_VERSION is {ENGINE_VERSION} but the last version frozen on "
        f"main is {RELEASED_ENGINE_VERSIONS[-1]}: an engine-changing PR bumps "
        "ENGINE_VERSION and appends it to RELEASED_ENGINE_VERSIONS together"
    )


def test_frozen_versions_strictly_increase():
    keys = [_key(v) for v in RELEASED_ENGINE_VERSIONS]
    assert keys == sorted(set(keys)), RELEASED_ENGINE_VERSIONS


@pytest.mark.parametrize("version", sorted(FROZEN_DIGESTS, key=_key))
def test_a_frozen_versions_pins_are_unchanged(version):
    actual = version_digest(version)
    assert actual == FROZEN_DIGESTS[version], (
        f"the pinned output of frozen engine version {version} changed "
        f"(digest {actual}); bump ENGINE_VERSION instead"
    )


def _version_keyed_tables() -> List[Tuple[str, str]]:
    """Top-level dict assignments under backend/tests/unit with a version key."""
    found = []
    for path in sorted(_UNIT_DIR.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in tree.body:
            if isinstance(node, ast.Assign):
                names = [t.id for t in node.targets if isinstance(t, ast.Name)]
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                names = [node.target.id]
            else:
                continue
            value = node.value
            if not isinstance(value, ast.Dict):
                continue
            if any(
                isinstance(k, ast.Constant)
                and isinstance(k.value, str)
                and _VERSION.match(k.value)
                for k in value.keys
            ):
                rel = path.relative_to(_UNIT_DIR).as_posix()
                found.extend((rel, name) for name in names)
    return found


def test_every_version_keyed_table_is_registered():
    """A table keyed by engine version that is not in ``PIN_TABLES`` would sit
    outside the freeze.  This module's own ``FROZEN_DIGESTS`` is the one other
    version-keyed table.

    This is a heuristic.  It sees only top-level assignments, under
    ``backend/tests/unit``, of a dict literal with a string-literal key shaped
    ``N.N.N``.  It misses a non-literal key (``{V: ...}``), a nested dict, a
    ``dict([...])`` call, a later ``X["1.5.0"] = ...``, a class attribute, a
    key such as ``"v1.5.0"`` or ``"1.5"``, and any file outside
    ``backend/tests/unit``.  It also does not check that a ``PIN_TABLES`` entry
    is the object its (path, name) names."""
    found = set(_version_keyed_tables())
    registered = set(PIN_TABLES) | {(_THIS, "FROZEN_DIGESTS")}
    assert found == registered, (
        f"version-keyed tables not registered in PIN_TABLES: "
        f"{sorted(found - registered)}; registered but not found: "
        f"{sorted(registered - found)}"
    )
