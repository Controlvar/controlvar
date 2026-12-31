"""
No results view's answer on a mean metric moves without an engine bump.

Six views read a metric beside ``/results`` itself: sequential, Bayesian,
sample size, daily, live and the breakdown.  Each read the share of users
who sent a mean metric's event, and each now reads the metric's values per
user instead, moved one change at a time (1.15.0 to 1.19.0).  Each such
change moved that view's numbers, so it bumped ``ENGINE_VERSION``.

This test runs each view on ``mean_metrics_harness.SHARE_IS_NOT_THE_MEAN`` (a
revenue primary whose two arms have the same share of buyers and different
means), hashes its answer, and requires the hash to be:

* ``MEAN_VIEW_PINS[ENGINE_VERSION][view]``, the answer pinned for the running
  engine version, when the running version has an entry;
* otherwise ``PRE_MEAN_DIGESTS[view]``, the view's answer before any view read
  a mean metric's values, recorded by running this module on main's code
  before ``mean_arms.py`` existed.

So a change that moves a view's answer fails here until it bumps the engine
and pins the new answer under the new version.  ``MEAN_VIEW_PINS`` is
registered in ``test_engine_versions_frozen.PIN_TABLES``, which refuses an
edit to a frozen version's entry.  Every version's entry pins all six views:
a view that has not moved yet is pinned at its ``PRE_MEAN_DIGESTS`` answer,
and a view that moved keeps its pin in every later version's entry.  So from
the first entry on, the answers before the mean views are frozen with each
version's digest, and an edit to ``PRE_MEAN_DIGESTS`` cannot let a view's
answer move: the running version's pin is the only answer accepted.

The hash is of the answer's canonical JSON with floats at 10 significant
digits (``test_engine_fingerprint._canonical``), without the fields that are
text rather than a computed answer (``run_view``).

``/cuped`` is pinned the same way, in its own table: ``CUPED_MEAN_PINS`` by
version and method (``harness.run_cuped``), else ``PRE_CUPED_MEAN_DIGESTS``,
its answer before it compared a mean metric.  It is a table of its own
because every ``MEAN_VIEW_PINS`` entry pins exactly the six views, and the
entries up to 1.20.0 are frozen.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, Tuple

import pytest

from backend.app.core.stats_engine import ENGINE_VERSION
from backend.tests.unit.services import mean_metrics_harness as harness
from backend.tests.unit.services import test_sufficient_stats_fingerprint as sufficient
from backend.tests.unit.services.test_engine_fingerprint import _canonical

pytestmark = [pytest.mark.unit]

#: Each view's answer before any view read a mean metric's values (every one
#: reads the share of users: "no difference"), recorded on main's code before
#: ``mean_arms.py`` existed.  Never edited.
PRE_MEAN_DIGESTS: Dict[str, str] = {
    "sequential": "46a820726d70c436957872e734df2e1723e79100ba25d944f85b0e5f61329da7",
    "bayesian": "2fdf7e6d03cc2e665e5fe030a1395f1ab57d26fbd6e3aea898bc52c3396ff8ab",
    "sample_size": "b8a9abd1209ceb876e4d2c08d426c599b0f4d7506aa45b4318604d299836e745",
    "daily": "970e795476740dbeb266dc48896ccdeda31447325af3949b55fcda79dd15d71d",
    "live": "478190aac00a035a6a96f733eef37074ebdc0bdf76f4d11bc81904b25b7dbadd",
    "breakdown": "24c44e68cc1ca8d45120ae0ca4ca61217e2e6e007485f8564c6543438e9f8d13",
}

#: ``{engine version: {view: digest}}``: every view's answer under each
#: version, the ones that have not moved at their ``PRE_MEAN_DIGESTS`` answer.
MEAN_VIEW_PINS: Dict[str, Dict[str, str]] = {
    # 1.15.0 (#2214): the sequential analysis compares the means, 5.0 and 6.5:
    # the difference 1.5 with its confidence sequence (-0.556, 3.556), Lambda
    # 4.19 against the boundary 20, so "continue".  The other five views
    # still read the share of users.
    "1.15.0": {
        "sequential": "7786cb95e26feb5998d62b1be3d2ca65e77c0595627c8d5003c0066fc1510d84",
        "bayesian": "2fdf7e6d03cc2e665e5fe030a1395f1ab57d26fbd6e3aea898bc52c3396ff8ab",
        "sample_size": "b8a9abd1209ceb876e4d2c08d426c599b0f4d7506aa45b4318604d299836e745",
        "daily": "970e795476740dbeb266dc48896ccdeda31447325af3949b55fcda79dd15d71d",
        "live": "478190aac00a035a6a96f733eef37074ebdc0bdf76f4d11bc81904b25b7dbadd",
        "breakdown": "24c44e68cc1ca8d45120ae0ca4ca61217e2e6e007485f8564c6543438e9f8d13",
    },
    # 1.16.0 (#2214): the Bayesian analysis compares the means too:
    # Student-t posteriors at 5.0 and 6.5 with 3,998 degrees of freedom, the
    # treatment best in 99.6% of the draws (F(1.5 / se) = 0.99616), so
    # "STOP_WINNER".  The sequential view keeps 1.15.0's answer; the other
    # four still read the share of users.
    "1.16.0": {
        "sequential": "7786cb95e26feb5998d62b1be3d2ca65e77c0595627c8d5003c0066fc1510d84",
        "bayesian": "49c566d972845a671a04e89b1e119a20351c2814e4c537ee41ff646d91e8aaee",
        "sample_size": "b8a9abd1209ceb876e4d2c08d426c599b0f4d7506aa45b4318604d299836e745",
        "daily": "970e795476740dbeb266dc48896ccdeda31447325af3949b55fcda79dd15d71d",
        "live": "478190aac00a035a6a96f733eef37074ebdc0bdf76f4d11bc81904b25b7dbadd",
        "breakdown": "24c44e68cc1ca8d45120ae0ca4ca61217e2e6e007485f8564c6543438e9f8d13",
    },
    # 1.17.0 (#2383) changes only which metric an experiment with no
    # primary metric, or several, is analysed on: 1.16.0's entries.
    "1.17.0": {
        "sequential": "7786cb95e26feb5998d62b1be3d2ca65e77c0595627c8d5003c0066fc1510d84",
        "bayesian": "49c566d972845a671a04e89b1e119a20351c2814e4c537ee41ff646d91e8aaee",
        "sample_size": "b8a9abd1209ceb876e4d2c08d426c599b0f4d7506aa45b4318604d299836e745",
        "daily": "970e795476740dbeb266dc48896ccdeda31447325af3949b55fcda79dd15d71d",
        "live": "478190aac00a035a6a96f733eef37074ebdc0bdf76f4d11bc81904b25b7dbadd",
        "breakdown": "24c44e68cc1ca8d45120ae0ca4ca61217e2e6e007485f8564c6543438e9f8d13",
    },
    # 1.18.0 (#2214): the sample-size plan is for the mean, from the
    # control's 5.0 per user with standard deviation 15.33 over its 2,000
    # users: 59,054 per variant for 5.0 -> 5.25.  The daily series is the
    # mean per user by day, its last cumulative points 5.0 and 6.5.  The
    # sequential and Bayesian views keep 1.17.0's answers; live and the
    # breakdown still read the share of users.
    "1.18.0": {
        "sequential": "7786cb95e26feb5998d62b1be3d2ca65e77c0595627c8d5003c0066fc1510d84",
        "bayesian": "49c566d972845a671a04e89b1e119a20351c2814e4c537ee41ff646d91e8aaee",
        "sample_size": "bff91c58cd130aab4be72b0d1857f38c5aa0311174d77498768b8973ba6776c8",
        "daily": "e8c00dc762d3cc24f1d65925c84bb4f70c106a09d965e2f5eb4cb40f40ec4858",
        "live": "478190aac00a035a6a96f733eef37074ebdc0bdf76f4d11bc81904b25b7dbadd",
        "breakdown": "24c44e68cc1ca8d45120ae0ca4ca61217e2e6e007485f8564c6543438e9f8d13",
    },
    # 1.19.0 (#2214): the live stream compares the means, 5.0 and 6.5: a
    # relative lift of 0.3 and Welch's p 0.00768.  The breakdown's rows are
    # each platform's mean per user (ios 6.0 and 7.8, web 4.0 and 5.2, which
    # weighted by their users are the headline's 5.0 and 6.5), each tested by
    # Welch's t-test, with Cochran's Q for the heterogeneity flag.  The other
    # four views keep 1.18.0's answers.
    "1.19.0": {
        "sequential": "7786cb95e26feb5998d62b1be3d2ca65e77c0595627c8d5003c0066fc1510d84",
        "bayesian": "49c566d972845a671a04e89b1e119a20351c2814e4c537ee41ff646d91e8aaee",
        "sample_size": "bff91c58cd130aab4be72b0d1857f38c5aa0311174d77498768b8973ba6776c8",
        "daily": "e8c00dc762d3cc24f1d65925c84bb4f70c106a09d965e2f5eb4cb40f40ec4858",
        "live": "50f3f2a9b303fac28e216b13191b21b2dcc07c4d0c819f709a988c8a2ba51582",
        "breakdown": "2277d458cf28f843b0c1a46e2c74a96e92a99c8cc4bae0fca82f36fb07080429",
    },
    # 1.20.0 (#2214): an experiment that stores winsorization has each
    # user's total capped in every view.  The dataset stores no method, so
    # every view moves only by its new ``winsorization`` key, null:
    # test_winsorization_of_a_mean.py hashes each answer without the key to
    # 1.19.0's digest.
    "1.20.0": {
        "sequential": "28f667798fe0bff7e50aa27feb67e97d10240d53fc2472bdd0590655afdc8eb0",
        "bayesian": "06c67efbcb87418639f331e4eab151f56c7d3a601ca59406b93aec895dc7a953",
        "sample_size": "56ae584bc8fcbb284d6736da7e1f152440362ce759b0d1fadbc5cb76930129ce",
        "daily": "bb3b0c59589f7814c9135d253a22c8095d2becf7390aba59208bc40d18e2f422",
        "live": "aac3b2883880b1122888229f80c2a9133e33a1773afebca51348401086fc1315",
        "breakdown": "e333bc53f468422bb8b1531206963626a726d500dae82f1e5309b2d77b1d7ad7",
    },
    # 1.21.0 (#2214): CUPED compares a mean metric (CUPED_MEAN_PINS); the six
    # views keep 1.20.0's answers.
    "1.21.0": {
        "sequential": "28f667798fe0bff7e50aa27feb67e97d10240d53fc2472bdd0590655afdc8eb0",
        "bayesian": "06c67efbcb87418639f331e4eab151f56c7d3a601ca59406b93aec895dc7a953",
        "sample_size": "56ae584bc8fcbb284d6736da7e1f152440362ce759b0d1fadbc5cb76930129ce",
        "daily": "bb3b0c59589f7814c9135d253a22c8095d2becf7390aba59208bc40d18e2f422",
        "live": "aac3b2883880b1122888229f80c2a9133e33a1773afebca51348401086fc1315",
        "breakdown": "e333bc53f468422bb8b1531206963626a726d500dae82f1e5309b2d77b1d7ad7",
    },
    # 1.22.0: a completed or archived experiment is INCONCLUSIVE where it was
    # CONTINUE_TESTING; no fixture here is one, so 1.21.0's entries.
    "1.22.0": {
        "sequential": "28f667798fe0bff7e50aa27feb67e97d10240d53fc2472bdd0590655afdc8eb0",
        "bayesian": "06c67efbcb87418639f331e4eab151f56c7d3a601ca59406b93aec895dc7a953",
        "sample_size": "56ae584bc8fcbb284d6736da7e1f152440362ce759b0d1fadbc5cb76930129ce",
        "daily": "bb3b0c59589f7814c9135d253a22c8095d2becf7390aba59208bc40d18e2f422",
        "live": "aac3b2883880b1122888229f80c2a9133e33a1773afebca51348401086fc1315",
        "breakdown": "e333bc53f468422bb8b1531206963626a726d500dae82f1e5309b2d77b1d7ad7",
    },
    # 1.23.0: a conversion metric's sequential analysis takes the larger of
    # the Agresti-Caffo and the pooled variance (#2513); no fixture here
    # runs it, so 1.22.0's entries.
    "1.23.0": {
        "sequential": "28f667798fe0bff7e50aa27feb67e97d10240d53fc2472bdd0590655afdc8eb0",
        "bayesian": "06c67efbcb87418639f331e4eab151f56c7d3a601ca59406b93aec895dc7a953",
        "sample_size": "56ae584bc8fcbb284d6736da7e1f152440362ce759b0d1fadbc5cb76930129ce",
        "daily": "bb3b0c59589f7814c9135d253a22c8095d2becf7390aba59208bc40d18e2f422",
        "live": "aac3b2883880b1122888229f80c2a9133e33a1773afebca51348401086fc1315",
        "breakdown": "e333bc53f468422bb8b1531206963626a726d500dae82f1e5309b2d77b1d7ad7",
    },
    # 1.24.0: the sequential analysis applies at most 0.01 of a conversion
    # metric's stored tau^2 and 0.001 of a mean's (#2514); the dataset stores
    # none, so its sequential view is at 0.001 and every entry is 1.23.0's.
    "1.24.0": {
        "sequential": "28f667798fe0bff7e50aa27feb67e97d10240d53fc2472bdd0590655afdc8eb0",
        "bayesian": "06c67efbcb87418639f331e4eab151f56c7d3a601ca59406b93aec895dc7a953",
        "sample_size": "56ae584bc8fcbb284d6736da7e1f152440362ce759b0d1fadbc5cb76930129ce",
        "daily": "bb3b0c59589f7814c9135d253a22c8095d2becf7390aba59208bc40d18e2f422",
        "live": "aac3b2883880b1122888229f80c2a9133e33a1773afebca51348401086fc1315",
        "breakdown": "e333bc53f468422bb8b1531206963626a726d500dae82f1e5309b2d77b1d7ad7",
    },
    # 1.25.0: an experiment with decision criteria is decided from them
    # (#2598); no fixture here has criteria, so 1.24.0's entries.
    "1.25.0": {
        "sequential": "28f667798fe0bff7e50aa27feb67e97d10240d53fc2472bdd0590655afdc8eb0",
        "bayesian": "06c67efbcb87418639f331e4eab151f56c7d3a601ca59406b93aec895dc7a953",
        "sample_size": "56ae584bc8fcbb284d6736da7e1f152440362ce759b0d1fadbc5cb76930129ce",
        "daily": "bb3b0c59589f7814c9135d253a22c8095d2becf7390aba59208bc40d18e2f422",
        "live": "aac3b2883880b1122888229f80c2a9133e33a1773afebca51348401086fc1315",
        "breakdown": "e333bc53f468422bb8b1531206963626a726d500dae82f1e5309b2d77b1d7ad7",
    },
    # 1.26.0: the sequential analysis and the live stream count an
    # experiment's days to its end date once it has passed (#2627); their
    # experiment here has no dates, so 1.25.0's entries.
    "1.26.0": {
        "sequential": "28f667798fe0bff7e50aa27feb67e97d10240d53fc2472bdd0590655afdc8eb0",
        "bayesian": "06c67efbcb87418639f331e4eab151f56c7d3a601ca59406b93aec895dc7a953",
        "sample_size": "56ae584bc8fcbb284d6736da7e1f152440362ce759b0d1fadbc5cb76930129ce",
        "daily": "bb3b0c59589f7814c9135d253a22c8095d2becf7390aba59208bc40d18e2f422",
        "live": "aac3b2883880b1122888229f80c2a9133e33a1773afebca51348401086fc1315",
        "breakdown": "e333bc53f468422bb8b1531206963626a726d500dae82f1e5309b2d77b1d7ad7",
    },
    # 1.27.0 (#2599): a metric's delay and lookback, and retention metrics;
    # a metric with none of them is analysed as before, and no entry here
    # moves, so 1.26.0's entries.
    "1.27.0": {
        "sequential": "28f667798fe0bff7e50aa27feb67e97d10240d53fc2472bdd0590655afdc8eb0",
        "bayesian": "06c67efbcb87418639f331e4eab151f56c7d3a601ca59406b93aec895dc7a953",
        "sample_size": "56ae584bc8fcbb284d6736da7e1f152440362ce759b0d1fadbc5cb76930129ce",
        "daily": "bb3b0c59589f7814c9135d253a22c8095d2becf7390aba59208bc40d18e2f422",
        "live": "aac3b2883880b1122888229f80c2a9133e33a1773afebca51348401086fc1315",
        "breakdown": "e333bc53f468422bb8b1531206963626a726d500dae82f1e5309b2d77b1d7ad7",
    },
    # 1.28.0 (#2599): ratio metrics; a metric that is not a ratio is analysed
    # as before, and no entry here moves, so 1.27.0's entries.
    "1.28.0": {
        "sequential": "28f667798fe0bff7e50aa27feb67e97d10240d53fc2472bdd0590655afdc8eb0",
        "bayesian": "06c67efbcb87418639f331e4eab151f56c7d3a601ca59406b93aec895dc7a953",
        "sample_size": "56ae584bc8fcbb284d6736da7e1f152440362ce759b0d1fadbc5cb76930129ce",
        "daily": "bb3b0c59589f7814c9135d253a22c8095d2becf7390aba59208bc40d18e2f422",
        "live": "aac3b2883880b1122888229f80c2a9133e33a1773afebca51348401086fc1315",
        "breakdown": "e333bc53f468422bb8b1531206963626a726d500dae82f1e5309b2d77b1d7ad7",
    },
    # 1.29.0 (#2719): a conversion metric's Bayesian decision waits for 10
    # of each outcome in every variant; nothing pinned here moves, so
    # 1.28.0's entries.
    "1.29.0": {
        "sequential": "28f667798fe0bff7e50aa27feb67e97d10240d53fc2472bdd0590655afdc8eb0",
        "bayesian": "06c67efbcb87418639f331e4eab151f56c7d3a601ca59406b93aec895dc7a953",
        "sample_size": "56ae584bc8fcbb284d6736da7e1f152440362ce759b0d1fadbc5cb76930129ce",
        "daily": "bb3b0c59589f7814c9135d253a22c8095d2becf7390aba59208bc40d18e2f422",
        "live": "aac3b2883880b1122888229f80c2a9133e33a1773afebca51348401086fc1315",
        "breakdown": "e333bc53f468422bb8b1531206963626a726d500dae82f1e5309b2d77b1d7ad7",
    },
    # 1.30.0 (#2599): funnel metrics; a metric that is not a funnel is analysed
    # as before, and no entry here moves, so 1.29.0's entries.
    "1.30.0": {
        "sequential": "28f667798fe0bff7e50aa27feb67e97d10240d53fc2472bdd0590655afdc8eb0",
        "bayesian": "06c67efbcb87418639f331e4eab151f56c7d3a601ca59406b93aec895dc7a953",
        "sample_size": "56ae584bc8fcbb284d6736da7e1f152440362ce759b0d1fadbc5cb76930129ce",
        "daily": "bb3b0c59589f7814c9135d253a22c8095d2becf7390aba59208bc40d18e2f422",
        "live": "aac3b2883880b1122888229f80c2a9133e33a1773afebca51348401086fc1315",
        "breakdown": "e333bc53f468422bb8b1531206963626a726d500dae82f1e5309b2d77b1d7ad7",
    },
    # 1.31.0 (#2599): the activation event; an experiment without one is
    # analysed as before, and no entry here moves, so 1.30.0's entries.
    "1.31.0": {
        "sequential": "28f667798fe0bff7e50aa27feb67e97d10240d53fc2472bdd0590655afdc8eb0",
        "bayesian": "06c67efbcb87418639f331e4eab151f56c7d3a601ca59406b93aec895dc7a953",
        "sample_size": "56ae584bc8fcbb284d6736da7e1f152440362ce759b0d1fadbc5cb76930129ce",
        "daily": "bb3b0c59589f7814c9135d253a22c8095d2becf7390aba59208bc40d18e2f422",
        "live": "aac3b2883880b1122888229f80c2a9133e33a1773afebca51348401086fc1315",
        "breakdown": "e333bc53f468422bb8b1531206963626a726d500dae82f1e5309b2d77b1d7ad7",
    },
}

#: ``/cuped``'s answer on the dataset under each method it is pinned under
#: (``harness.CUPED_METHODS``, the dataset storing that method), before it
#: compared a mean metric: every row listed with ``not_a_proportion_metric``.
#: Recorded by running ``harness.run_cuped`` on the code before CUPED read a
#: mean metric.  Never edited.
PRE_CUPED_MEAN_DIGESTS: Dict[str, str] = {
    "none": "2ead77822e05a5c88a4a78b4ceec58afdf40bcfb8efa6c648dd667019d76c99b",
    "cuped": "873aec1a24e69a037e2730ff12eb14ec913e9ea8a421e47053ae91e089be146a",
    "winsorization": "1d5090553c62067b3477304e53a31c6674183e1b0ca0dfb7ab277e189b0548d0",
}

#: ``{engine version: {method: digest}}``: ``/cuped``'s answer on the dataset
#: under each version from the first that compared a mean metric.  Its own
#: table, beside ``MEAN_VIEW_PINS``, whose entries pin the six views and are
#: frozen; registered in ``test_engine_versions_frozen.PIN_TABLES`` too.
CUPED_MEAN_PINS: Dict[str, Dict[str, str]] = {
    # 1.21.0 (#2214): the means per user, 5.0 and 6.5.  none: the difference
    # 1.5, theta 0.  cuped: history (``harness.history_of``) the same in both
    # arms, so the adjusted difference stays 1.5, theta 1.534 and the
    # variance 60.0% lower.  winsorization at p95: each total capped at 52.4,
    # 100 users in each arm, the means 4.62 and 5.22, theta 0.
    "1.21.0": {
        "none": "7e61d2e5a9789b07a27beb250ec659282e301572328af48ae6cd1212e5ce2171",
        "cuped": "1fb593479afc0ccf9059d4fdc6405f4f415e55cb966dff755418bef523db74c5",
        "winsorization": "1f5f5e0af3bf475d750d06c6c1bc64e4fb8436f5bd77bc35904507d69a5323a1",
    },
    # 1.22.0: a completed or archived experiment is INCONCLUSIVE where it was
    # CONTINUE_TESTING; no fixture here is one, so 1.21.0's entries.
    "1.22.0": {
        "none": "7e61d2e5a9789b07a27beb250ec659282e301572328af48ae6cd1212e5ce2171",
        "cuped": "1fb593479afc0ccf9059d4fdc6405f4f415e55cb966dff755418bef523db74c5",
        "winsorization": "1f5f5e0af3bf475d750d06c6c1bc64e4fb8436f5bd77bc35904507d69a5323a1",
    },
    # 1.23.0: a conversion metric's sequential analysis takes the larger of
    # the Agresti-Caffo and the pooled variance (#2513); no fixture here
    # runs it, so 1.22.0's entries.
    "1.23.0": {
        "none": "7e61d2e5a9789b07a27beb250ec659282e301572328af48ae6cd1212e5ce2171",
        "cuped": "1fb593479afc0ccf9059d4fdc6405f4f415e55cb966dff755418bef523db74c5",
        "winsorization": "1f5f5e0af3bf475d750d06c6c1bc64e4fb8436f5bd77bc35904507d69a5323a1",
    },
    # 1.24.0: the sequential analysis applies at most 0.01 of a conversion
    # metric's stored tau^2 and 0.001 of a mean's (#2514); /cuped does not run
    # it, so 1.23.0's entries.
    "1.24.0": {
        "none": "7e61d2e5a9789b07a27beb250ec659282e301572328af48ae6cd1212e5ce2171",
        "cuped": "1fb593479afc0ccf9059d4fdc6405f4f415e55cb966dff755418bef523db74c5",
        "winsorization": "1f5f5e0af3bf475d750d06c6c1bc64e4fb8436f5bd77bc35904507d69a5323a1",
    },
    # 1.25.0: an experiment with decision criteria is decided from them
    # (#2598); no fixture here has criteria, so 1.24.0's entries.
    "1.25.0": {
        "none": "7e61d2e5a9789b07a27beb250ec659282e301572328af48ae6cd1212e5ce2171",
        "cuped": "1fb593479afc0ccf9059d4fdc6405f4f415e55cb966dff755418bef523db74c5",
        "winsorization": "1f5f5e0af3bf475d750d06c6c1bc64e4fb8436f5bd77bc35904507d69a5323a1",
    },
    # 1.26.0: the sequential analysis and the live stream count an
    # experiment's days to its end date once it has passed (#2627); CUPED
    # reads no days, so 1.25.0's entries.
    "1.26.0": {
        "none": "7e61d2e5a9789b07a27beb250ec659282e301572328af48ae6cd1212e5ce2171",
        "cuped": "1fb593479afc0ccf9059d4fdc6405f4f415e55cb966dff755418bef523db74c5",
        "winsorization": "1f5f5e0af3bf475d750d06c6c1bc64e4fb8436f5bd77bc35904507d69a5323a1",
    },
    # 1.27.0 (#2599): a metric's delay and lookback, and retention metrics;
    # a metric with none of them is analysed as before, and no entry here
    # moves, so 1.26.0's entries.
    "1.27.0": {
        "none": "7e61d2e5a9789b07a27beb250ec659282e301572328af48ae6cd1212e5ce2171",
        "cuped": "1fb593479afc0ccf9059d4fdc6405f4f415e55cb966dff755418bef523db74c5",
        "winsorization": "1f5f5e0af3bf475d750d06c6c1bc64e4fb8436f5bd77bc35904507d69a5323a1",
    },
    # 1.28.0 (#2599): ratio metrics; a metric that is not a ratio is analysed
    # as before, and no entry here moves, so 1.27.0's entries.
    "1.28.0": {
        "none": "7e61d2e5a9789b07a27beb250ec659282e301572328af48ae6cd1212e5ce2171",
        "cuped": "1fb593479afc0ccf9059d4fdc6405f4f415e55cb966dff755418bef523db74c5",
        "winsorization": "1f5f5e0af3bf475d750d06c6c1bc64e4fb8436f5bd77bc35904507d69a5323a1",
    },
    # 1.29.0 (#2719): a conversion metric's Bayesian decision waits for 10
    # of each outcome in every variant; nothing pinned here moves, so
    # 1.28.0's entries.
    "1.29.0": {
        "none": "7e61d2e5a9789b07a27beb250ec659282e301572328af48ae6cd1212e5ce2171",
        "cuped": "1fb593479afc0ccf9059d4fdc6405f4f415e55cb966dff755418bef523db74c5",
        "winsorization": "1f5f5e0af3bf475d750d06c6c1bc64e4fb8436f5bd77bc35904507d69a5323a1",
    },
    # 1.30.0 (#2599): funnel metrics; a metric that is not a funnel is analysed
    # as before, and no entry here moves, so 1.29.0's entries.
    "1.30.0": {
        "none": "7e61d2e5a9789b07a27beb250ec659282e301572328af48ae6cd1212e5ce2171",
        "cuped": "1fb593479afc0ccf9059d4fdc6405f4f415e55cb966dff755418bef523db74c5",
        "winsorization": "1f5f5e0af3bf475d750d06c6c1bc64e4fb8436f5bd77bc35904507d69a5323a1",
    },
    # 1.31.0 (#2599): the activation event; an experiment without one is
    # analysed as before, and no entry here moves, so 1.30.0's entries.
    "1.31.0": {
        "none": "7e61d2e5a9789b07a27beb250ec659282e301572328af48ae6cd1212e5ce2171",
        "cuped": "1fb593479afc0ccf9059d4fdc6405f4f415e55cb966dff755418bef523db74c5",
        "winsorization": "1f5f5e0af3bf475d750d06c6c1bc64e4fb8436f5bd77bc35904507d69a5323a1",
    },
}


def digest_of(output: Any) -> Tuple[str, str]:
    """sha256 of a view's canonical answer, and the payload hashed."""
    payload = json.dumps(_canonical(output), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest(), payload


def view_digest(view: str, monkeypatch: pytest.MonkeyPatch) -> Tuple[str, str]:
    """sha256 of ``view``'s canonical answer, and the payload hashed."""
    return digest_of(harness.run_view(view, monkeypatch))


@pytest.mark.parametrize("view", harness.VIEWS)
def test_a_views_answer_moves_only_with_an_engine_bump(view, monkeypatch):
    digest, payload = view_digest(view, monkeypatch)
    if ENGINE_VERSION in MEAN_VIEW_PINS:
        expected = MEAN_VIEW_PINS[ENGINE_VERSION][view]
        what = f"the answer pinned under {ENGINE_VERSION}"
    else:
        expected = PRE_MEAN_DIGESTS[view]
        what = f"the answer before the mean views ({ENGINE_VERSION} pins none)"
    assert digest == expected, (
        f"{view}: digest {digest} is not {what}. A change that moves a view's "
        "answer bumps ENGINE_VERSION and pins it in MEAN_VIEW_PINS under the "
        f"new version (see this module's docstring).\n{payload}"
    )


def test_every_view_has_its_answer_before_the_mean_views():
    assert set(PRE_MEAN_DIGESTS) == set(harness.VIEWS)


def test_every_pinned_version_pins_every_view():
    """A version's entry that left a view out would send that view back to
    ``PRE_MEAN_DIGESTS``, which nothing freezes on its own."""
    for version, pins in MEAN_VIEW_PINS.items():
        assert set(pins) == set(harness.VIEWS), (version, sorted(pins))


def test_every_pin_is_under_a_frozen_version_after_1_14_0():
    """Every view read the share of users up to 1.14.0, so a pin under it or
    an earlier version would claim an answer it never gave; a pin under a
    version that is not frozen is never read."""
    for version, pins in MEAN_VIEW_PINS.items():
        assert version in sufficient.RELEASED_ENGINE_VERSIONS, version
        assert sufficient.RELEASED_ENGINE_VERSIONS.index(
            version
        ) > sufficient.RELEASED_ENGINE_VERSIONS.index("1.14.0"), version
        assert set(pins) <= set(harness.VIEWS), (version, sorted(pins))


@pytest.mark.parametrize("method", harness.CUPED_METHODS)
def test_cupeds_answer_on_a_mean_moves_only_with_an_engine_bump(method, monkeypatch):
    digest, payload = digest_of(harness.run_cuped(method, monkeypatch))
    if ENGINE_VERSION in CUPED_MEAN_PINS:
        expected = CUPED_MEAN_PINS[ENGINE_VERSION][method]
        what = f"the answer pinned under {ENGINE_VERSION}"
    else:
        expected = PRE_CUPED_MEAN_DIGESTS[method]
        what = f"the answer before CUPED read a mean ({ENGINE_VERSION} pins none)"
    assert digest == expected, (
        f"/cuped under {method}: digest {digest} is not {what}. A change that "
        "moves its answer bumps ENGINE_VERSION and pins it in CUPED_MEAN_PINS "
        f"under the new version.\n{payload}"
    )


def test_every_cuped_pin_pins_every_method_under_a_frozen_version_after_1_20_0():
    """Up to 1.20.0 CUPED listed a mean metric without numbers
    (``PRE_CUPED_MEAN_DIGESTS``), so a pin under one of those versions would
    claim an answer it never gave; a version's entry that left a method out
    would send it back to ``PRE_CUPED_MEAN_DIGESTS``."""
    assert set(PRE_CUPED_MEAN_DIGESTS) == set(harness.CUPED_METHODS)
    for version, pins in CUPED_MEAN_PINS.items():
        assert set(pins) == set(harness.CUPED_METHODS), (version, sorted(pins))
        assert version in sufficient.RELEASED_ENGINE_VERSIONS, version
        assert sufficient.RELEASED_ENGINE_VERSIONS.index(
            version
        ) > sufficient.RELEASED_ENGINE_VERSIONS.index("1.20.0"), version
