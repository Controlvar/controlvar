"""The unfiltered results, byte for byte, as main answered them (#1933).

#1933 adds a route that computes an experiment's results for the members of
one saved segment. It must not move a single byte of any answer that existed
before it. This pins seven of them, on one fixed experiment, as sha256 digests
of their canonical JSON (floats at 10 significant digits, as
``test_engine_fingerprint._canonical`` rounds them, keys sorted):

* ``GET /api/v1/results/{id}?use_cache=false``, computed;
* the same request answered from the results cache;
* the alias ``GET /api/v1/experiments/{id}/results``, computed;
* ``GET /api/v1/results/{id}?breakdown=tier&use_cache=false``;
* the three ``analysis_snapshots`` payloads the computed request writes
  (frequentist, Bayesian and sequential).

The digests were captured from main's code, in the commit that added this
file, before any of #1933's code existed: a pin captured from the new code
would pin nothing. ``golden/unfiltered_results.json`` holds the canonical JSON
each digest was taken over, so a failure names the first key that moved.

The fixture has Bayesian analysis and sequential testing on, fixed ids and
fixed timestamps, and the clock frozen at 2026-11-16T12:00:00Z (the Bayesian
seed and the sequential look schedule read the day). It holds the event shapes
the results read differently: a value beyond ``VALUE_BOUND`` and one with no
value, a count metric's event with no value, an exposure carrying a metric's
event name, a conversion tagged with a variant the user is not assigned to,
and an event from a user with no assignment.

The same experiment with decision criteria (#2598) answers one document,
its decision included, computed, from the cache and through the alias
(``test_an_experiment_with_criteria_answers_one_decision_on_every_route``).

Each sequential analysis names the control and the treatment it compared
(#2583 (sequential arms)); every chain test below takes those four labels out
first, and ``test_the_arm_fields_are_all_that_moved`` holds that nothing else
moved with them.

This pin is permanent. It may be edited only in a pull request that bumps
``ENGINE_VERSION`` (add the new version's digests beside the old) or that adds a
``docs/api/stability.md`` "Stable operations changed" row for ``/results``.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import math
import uuid
from datetime import datetime, timedelta
from decimal import Decimal, localcontext
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

import pytest
from freezegun import freeze_time

from backend.app.api.v1.endpoints import results as results_module
from backend.app.core.stats_engine import ENGINE_VERSION
from backend.app.models.analysis_snapshot import AnalysisSnapshot
from backend.app.models.assignment import Assignment
from backend.app.models.event import Event
from backend.app.models.experiment import (
    Experiment,
    ExperimentStatus,
    ExperimentType,
    Metric,
    MetricType,
    Variant,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

GOLDEN = Path(__file__).parent / "golden" / "unfiltered_results.json"
FROZEN_AT = "2026-11-16T12:00:00Z"

#: The digests of main's answers, by the engine version that computed them.
PINNED: Dict[str, Dict[str, str]] = {
    "1.12.0": {
        "computed": "56ccde8265418a0a48956781a7111d674a3151625ce3654bfc394969b4178f76",
        "cache_hit": "56ccde8265418a0a48956781a7111d674a3151625ce3654bfc394969b4178f76",
        "alias": "56ccde8265418a0a48956781a7111d674a3151625ce3654bfc394969b4178f76",
        "breakdown_tier": "bd1eed327f1bacd4949df3eb625fb5f61df82cdbc73007b59b179548700bae16",
        "snapshot_frequentist": (
            "56ccde8265418a0a48956781a7111d674a3151625ce3654bfc394969b4178f76"
        ),
        "snapshot_bayesian": (
            "394e798838ef9745f7faefa4029f0bd8e4902cadfae9329b7bc4aaae98f05a3d"
        ),
        "snapshot_sequential": (
            "d9d705ebd77321676e62a674b2885b6e0e2eb5a9c4bfe88d511a8b7ddf5eec3f"
        ),
    },
    # #2041: each mean metric's p-value comes from a permutation test of
    # Welch's t (permutation_t_test): Load time 0.2344 -> 0.266, Revenue
    # 0.2202 -> 0.168; Sessions only renames its test; engine_version 1.13.0.
    # The sequential snapshot carries no mean p-value and no engine version.
    "1.13.0": {
        "computed": "bddb9b3a23f316a334397d0ed9ef764443f962382f0c7df2162158b20cc124f2",
        "cache_hit": "bddb9b3a23f316a334397d0ed9ef764443f962382f0c7df2162158b20cc124f2",
        "alias": "bddb9b3a23f316a334397d0ed9ef764443f962382f0c7df2162158b20cc124f2",
        "breakdown_tier": "6a2d0fb48b0d51135a620a50f43b4b90c0026cdf2a663b11cb24927401e1be32",
        "snapshot_frequentist": (
            "bddb9b3a23f316a334397d0ed9ef764443f962382f0c7df2162158b20cc124f2"
        ),
        "snapshot_bayesian": (
            "4b0f2aebc8d8d6ed31d183c730ab1f9e24ade50a182fad88f4c2a01421f53c9d"
        ),
        "snapshot_sequential": (
            "d9d705ebd77321676e62a674b2885b6e0e2eb5a9c4bfe88d511a8b7ddf5eec3f"
        ),
    },
    # #1934: each metric carries conversion_window_hours and each of its
    # variants open_window_users, both null here (no metric has a window), and
    # engine_version is 1.14.0. Without exactly those, every document is
    # 1.13.0's: test_the_window_keys_are_all_that_moved_from_1_13_0.
    "1.14.0": {
        "computed": "426a6504804dd12b52d3479e376aef2d18620551bb05d779c006247ce2b0a57d",
        "cache_hit": "426a6504804dd12b52d3479e376aef2d18620551bb05d779c006247ce2b0a57d",
        "alias": "426a6504804dd12b52d3479e376aef2d18620551bb05d779c006247ce2b0a57d",
        "breakdown_tier": "5c60a6580ed524bf84a39d68073b99ff31bd1e6665bfda9530bd2d1ff749f3da",
        "snapshot_frequentist": (
            "426a6504804dd12b52d3479e376aef2d18620551bb05d779c006247ce2b0a57d"
        ),
        "snapshot_bayesian": (
            "fdcec1ddfc9bc1e13a6ab9ea7f189abb8a9846bd5958a3c26235433ef599969d"
        ),
        "snapshot_sequential": (
            "d9d705ebd77321676e62a674b2885b6e0e2eb5a9c4bfe88d511a8b7ddf5eec3f"
        ),
    },
    # #2214: the sequential block carries metric_id (the Purchase metric) and
    # analysis ("proportion": the primary is a conversion), and engine_version
    # is 1.15.0. Without exactly those, every document is 1.14.0's:
    # test_the_sequential_keys_are_all_that_moved_from_1_14_0.
    "1.15.0": {
        "computed": "40676d3067f18201dd5bae4ab57df7ff4948909ae92657d1652000192dc2873f",
        "cache_hit": "40676d3067f18201dd5bae4ab57df7ff4948909ae92657d1652000192dc2873f",
        "alias": "40676d3067f18201dd5bae4ab57df7ff4948909ae92657d1652000192dc2873f",
        "breakdown_tier": "8797eb03188b22bd20ba55b768d43f99acad9e60344dd7a496e06b05580b7ecc",
        "snapshot_frequentist": (
            "40676d3067f18201dd5bae4ab57df7ff4948909ae92657d1652000192dc2873f"
        ),
        "snapshot_bayesian": (
            "4343b4bbd672a998b2f2f87335ca00f3a07c308dba9660035e56b21b9d1d2ac9"
        ),
        "snapshot_sequential": (
            "21ad39134fb66e495c29d4cc6efd2b25ad41899b017023d98b9a1c05b0eba5fd"
        ),
    },
    # #2214: the Bayesian block carries metric_id (the Purchase metric),
    # analysis ("proportion": the primary is a conversion) and a null
    # decision_reason, each posterior its family ("beta"), and engine_version
    # is 1.16.0. Without exactly those, every document is 1.15.0's:
    # test_the_bayesian_keys_are_all_that_moved_from_1_15_0.
    "1.16.0": {
        "computed": "cf8ffdd2746c1408f9f4b92489a0e8cc20db1720407760cb24d77e05d7c474f4",
        "cache_hit": "cf8ffdd2746c1408f9f4b92489a0e8cc20db1720407760cb24d77e05d7c474f4",
        "alias": "cf8ffdd2746c1408f9f4b92489a0e8cc20db1720407760cb24d77e05d7c474f4",
        "breakdown_tier": "1ec8ca9991a2b07abaf4d64e345e1bd5ce629b7e8b5d6fd6b792177cafb8db11",
        "snapshot_frequentist": (
            "cf8ffdd2746c1408f9f4b92489a0e8cc20db1720407760cb24d77e05d7c474f4"
        ),
        "snapshot_bayesian": (
            "0ccc8888465a499c22ecec33595bf49c7fa66a1fed8a04cd3a63704bb95d87c8"
        ),
        "snapshot_sequential": (
            "21ad39134fb66e495c29d4cc6efd2b25ad41899b017023d98b9a1c05b0eba5fd"
        ),
    },
    # #2383: an experiment with no primary metric, or several, is analysed on
    # the metric /results lists first. This one has one primary, so only
    # engine_version moves (1.17.0): with it set back every document is
    # 1.16.0's (test_one_primary_moves_only_the_engine_version). The
    # sequential snapshot carries no engine version and keeps its digest.
    "1.17.0": {
        "computed": "c359666d9658e7ef948aba2f26a31358c7088bed9313d8ad04e73831c80b85ce",
        "cache_hit": "c359666d9658e7ef948aba2f26a31358c7088bed9313d8ad04e73831c80b85ce",
        "alias": "c359666d9658e7ef948aba2f26a31358c7088bed9313d8ad04e73831c80b85ce",
        "breakdown_tier": "cdae1a4acea9d59ff0eb49fc924a4f9679e9d75d5ba466ed2e8146a267e7ad7b",
        "snapshot_frequentist": (
            "c359666d9658e7ef948aba2f26a31358c7088bed9313d8ad04e73831c80b85ce"
        ),
        "snapshot_bayesian": (
            "d5809591eb2ed13bfb0195461d90fbd2155c32f09212441c4a13b92cc88a7b57"
        ),
        "snapshot_sequential": (
            "21ad39134fb66e495c29d4cc6efd2b25ad41899b017023d98b9a1c05b0eba5fd"
        ),
    },
    # #2214: a mean metric's sample-size plan and daily series, which no
    # document here holds, read its values; engine_version is 1.18.0. With it
    # set back, every document is 1.17.0's:
    # test_only_the_engine_version_moved_from_1_17_0.
    "1.18.0": {
        "computed": "1139215b16ce6db3933650b0fec0c406789e3407399df07e6556708390b272e8",
        "cache_hit": "1139215b16ce6db3933650b0fec0c406789e3407399df07e6556708390b272e8",
        "alias": "1139215b16ce6db3933650b0fec0c406789e3407399df07e6556708390b272e8",
        "breakdown_tier": "8ef382b482ba023560468bb429bffdc961c43923a916279c33f86e7afe69d3bd",
        "snapshot_frequentist": (
            "1139215b16ce6db3933650b0fec0c406789e3407399df07e6556708390b272e8"
        ),
        "snapshot_bayesian": (
            "01cf2081b8bb698661a9a7bb50df4d2251d0b80a34bd8f87b3ba389e77c7c79a"
        ),
        "snapshot_sequential": (
            "21ad39134fb66e495c29d4cc6efd2b25ad41899b017023d98b9a1c05b0eba5fd"
        ),
    },
    # #2214: a mean metric's live stream and breakdown read its values; the
    # breakdown of this conversion metric gains the two names
    # BREAKDOWN_KEYS, and engine_version is 1.19.0. Without the two and with
    # the version set back, every document is 1.18.0's:
    # test_the_breakdown_names_are_all_that_moved_from_1_18_0.
    "1.19.0": {
        "computed": "fba560d0e27007cca4c743d3ca3b23377da0789fa3db181614de15448ee06c71",
        "cache_hit": "fba560d0e27007cca4c743d3ca3b23377da0789fa3db181614de15448ee06c71",
        "alias": "fba560d0e27007cca4c743d3ca3b23377da0789fa3db181614de15448ee06c71",
        "breakdown_tier": "0e11442d2cf3a890a362a28d605c6f5f898373954001daf9ced365bae92f870d",
        "snapshot_frequentist": (
            "fba560d0e27007cca4c743d3ca3b23377da0789fa3db181614de15448ee06c71"
        ),
        "snapshot_bayesian": (
            "5eb69ded4f7d9638ea40abef7e9ece5c134750de27ad253460712b30638fdcbb"
        ),
        "snapshot_sequential": (
            "21ad39134fb66e495c29d4cc6efd2b25ad41899b017023d98b9a1c05b0eba5fd"
        ),
    },
    # #2214: an experiment that stores winsorization has each user's total of
    # a mean metric capped; this one stores no method, so each metric, the
    # Bayesian and sequential blocks and the breakdown gain only
    # ``winsorization``, null, and engine_version is 1.20.0. Without the field
    # and with the version set back, every document is 1.19.0's:
    # test_the_winsorization_fields_are_all_that_moved_from_1_19_0.
    "1.20.0": {
        "computed": "bd8022406ebb1092bbeed2238e5fa1cb7432fa1017a26dd4af026b83be46bd6b",
        "cache_hit": "bd8022406ebb1092bbeed2238e5fa1cb7432fa1017a26dd4af026b83be46bd6b",
        "alias": "bd8022406ebb1092bbeed2238e5fa1cb7432fa1017a26dd4af026b83be46bd6b",
        "breakdown_tier": "1b8c304719c192ddeb6427e86b89811729e18dc6e6dbf3aed79deff400e1ac07",
        "snapshot_frequentist": (
            "bd8022406ebb1092bbeed2238e5fa1cb7432fa1017a26dd4af026b83be46bd6b"
        ),
        "snapshot_bayesian": (
            "7f9984cb21c8ffe45c41836a260c1f8ab83d711f53569d06b6fe42c409346ad4"
        ),
        "snapshot_sequential": (
            "da9dfa9371cec44a0b5c6459b322cf2b3fe06519f3513c70013670e708bd7320"
        ),
    },
    # #2214: CUPED compares a mean metric (/cuped, which this pin does not
    # request); only engine_version moved, to 1.21.0. With it set back, every
    # document is 1.20.0's: test_only_the_engine_version_moved_from_1_20_0.
    "1.21.0": {
        "computed": "eb94bf3f14ad8c2ade829c9283d2eab1e14282d604fb8d64dc4e0136f8947b36",
        "cache_hit": "eb94bf3f14ad8c2ade829c9283d2eab1e14282d604fb8d64dc4e0136f8947b36",
        "alias": "eb94bf3f14ad8c2ade829c9283d2eab1e14282d604fb8d64dc4e0136f8947b36",
        "breakdown_tier": "ca6da570f0a726a76d480d4004a6cab91ca96c1e0d5ac2e1cd235c59eff66861",
        "snapshot_frequentist": (
            "eb94bf3f14ad8c2ade829c9283d2eab1e14282d604fb8d64dc4e0136f8947b36"
        ),
        "snapshot_bayesian": (
            "6ab1dfa29cb09e6b77e8567d5b02c60e6ba0296902c75e494d3690aaec79bee2"
        ),
        "snapshot_sequential": (
            "da9dfa9371cec44a0b5c6459b322cf2b3fe06519f3513c70013670e708bd7320"
        ),
    },
    # 1.22.0: a completed or archived experiment is INCONCLUSIVE where it was
    # CONTINUE_TESTING. This one is active, so only engine_version moves (1.22.0);
    # the sequential snapshot carries none and keeps its digest:
    # test_only_the_engine_version_moved_from_1_21_0.
    "1.22.0": {
        "computed": "14c9a2ca7b51125971ace0df4c90241cbb5fb685328374926f75f65318775a11",
        "cache_hit": "14c9a2ca7b51125971ace0df4c90241cbb5fb685328374926f75f65318775a11",
        "alias": "14c9a2ca7b51125971ace0df4c90241cbb5fb685328374926f75f65318775a11",
        "breakdown_tier": "ff4c8e60f07e5a7670c9f78fa47d28b486c7e9d14690dcc441c58730905b5e3e",
        "snapshot_frequentist": (
            "14c9a2ca7b51125971ace0df4c90241cbb5fb685328374926f75f65318775a11"
        ),
        "snapshot_bayesian": (
            "ce4f4ef5f6a540d79fc6b0c1f2d5af06c17f55ea541effbd4433a78cefef4bff"
        ),
        "snapshot_sequential": (
            "da9dfa9371cec44a0b5c6459b322cf2b3fe06519f3513c70013670e708bd7320"
        ),
    },
    # 1.23.0 (#2513): a conversion metric's sequential analysis takes the
    # larger of the Agresti-Caffo and the pooled variance. At this fixture's
    # 2 of 6 against 5 of 6 the pooled one is the larger, so lambda_ratio and
    # always_valid_p_value move, in msprt_result and the trajectory's point;
    # the interval stays [-1, 1] and the answer continue. With those four
    # numbers and the engine version set back, every document is 1.22.0's:
    # test_only_the_sequential_numbers_moved_from_1_22_0.
    "1.23.0": {
        "computed": "87a7dc799491bb41de2d6c60697997e137dcd31316aabb6475609cda9c015550",
        "cache_hit": "87a7dc799491bb41de2d6c60697997e137dcd31316aabb6475609cda9c015550",
        "alias": "87a7dc799491bb41de2d6c60697997e137dcd31316aabb6475609cda9c015550",
        "breakdown_tier": "e2d34ba46e6a452aa744d1c1daf0b4d2193d1492d2a1587e4f7968efed1ce2ad",
        "snapshot_frequentist": (
            "87a7dc799491bb41de2d6c60697997e137dcd31316aabb6475609cda9c015550"
        ),
        "snapshot_bayesian": (
            "58750e2b675f9b1e543313352117b3b6569e1286aed4cb431f08a1368d953c4a"
        ),
        "snapshot_sequential": (
            "8ff83434c5861080d53df8860e6218ada372b3cfd0983d603197c04e3b89da32"
        ),
    },
    # 1.24.0 (#2514): the sequential analysis applies at most 0.01 of a
    # conversion metric's stored tau^2 and 0.001 of a mean's. This fixture
    # stores none, so only engine_version moves (1.24.0); the sequential
    # snapshot carries none and keeps its digest:
    # test_only_the_engine_version_moved_from_1_23_0.
    "1.24.0": {
        "computed": "35da3bf5b7a2ea14f61335a22bb07d330c8b319b1eea3fa151028f6bc627ea03",
        "cache_hit": "35da3bf5b7a2ea14f61335a22bb07d330c8b319b1eea3fa151028f6bc627ea03",
        "alias": "35da3bf5b7a2ea14f61335a22bb07d330c8b319b1eea3fa151028f6bc627ea03",
        "breakdown_tier": "b692aea255bb8c45da62f32771d24a147c1334c84340816867c7fcd1999554c9",
        "snapshot_frequentist": (
            "35da3bf5b7a2ea14f61335a22bb07d330c8b319b1eea3fa151028f6bc627ea03"
        ),
        "snapshot_bayesian": (
            "b96b60eb29dfefb65f0bb5475ec92591d845f1ebfc95e4ae1499040629e5e023"
        ),
        "snapshot_sequential": (
            "8ff83434c5861080d53df8860e6218ada372b3cfd0983d603197c04e3b89da32"
        ),
    },
    # 1.25.0 (#2598): an experiment with decision criteria is decided from
    # them, and every summary carries ``decision``. This fixture has no
    # criteria, so its summary's ``decision`` is null and engine_version
    # moves (1.25.0); the sequential snapshot carries neither and keeps its
    # digest: test_the_decision_is_all_that_moved_from_1_24_0.
    "1.25.0": {
        "computed": "db4fb25c9700d2a37c4cd9802d333d50feb8067a0a0386a2bd3d0c3b44d52ea1",
        "cache_hit": "db4fb25c9700d2a37c4cd9802d333d50feb8067a0a0386a2bd3d0c3b44d52ea1",
        "alias": "db4fb25c9700d2a37c4cd9802d333d50feb8067a0a0386a2bd3d0c3b44d52ea1",
        "breakdown_tier": "92dc90580d6e8e78c252da5dfe447ca37518d4ed3e63058ba25d708c4413fcd4",
        "snapshot_frequentist": (
            "db4fb25c9700d2a37c4cd9802d333d50feb8067a0a0386a2bd3d0c3b44d52ea1"
        ),
        "snapshot_bayesian": (
            "139cc22f8f7b07303ae728602503da81006ed61f19c8fde15ada369c3423f521"
        ),
        "snapshot_sequential": (
            "8ff83434c5861080d53df8860e6218ada372b3cfd0983d603197c04e3b89da32"
        ),
    },
    # 1.26.0 (#2627): the sequential analysis and the live stream count an
    # experiment's days to its end date once it has passed. This fixture is
    # active with no end date, so only engine_version moves (1.26.0):
    # test_only_the_engine_version_moved_from_1_25_0.
    # Edited in place, before any release served 1.26.0 (#2583 (sequential
    # arms)): each sequential analysis names the control and the treatment it
    # compared, so every document but the Bayesian snapshot moved, by those
    # four labels only: test_the_arm_fields_are_all_that_moved. The digests
    # before that edit are BEFORE_THE_ARM_FIELDS.
    "1.26.0": {
        "computed": "ed8e1e49dec421553e2017480798cb6aa6136395e660e0b615a1e30f82e5c245",
        "cache_hit": "ed8e1e49dec421553e2017480798cb6aa6136395e660e0b615a1e30f82e5c245",
        "alias": "ed8e1e49dec421553e2017480798cb6aa6136395e660e0b615a1e30f82e5c245",
        "breakdown_tier": "9958cc62f3bd2fbc45192fb5285a556f28afcb3992ee5963013c86102faae727",
        "snapshot_frequentist": (
            "ed8e1e49dec421553e2017480798cb6aa6136395e660e0b615a1e30f82e5c245"
        ),
        "snapshot_bayesian": (
            "8b52019561445bcbb02569ded3565969606b428bb5b4f334a4e2196cb9b938c6"
        ),
        "snapshot_sequential": (
            "551514c0d625b97aa73a777463df279187da786b6ca0c623441f62adeeae64a1"
        ),
    },
    # 1.27.0 (#2599): a metric's delay and lookback, and retention metrics.
    # Every metric result gains delay_hours, lookback_hours and
    # unavailable_reason, null here, and nothing else moves:
    # test_only_the_window_settings_moved_from_1_26_0.
    "1.27.0": {
        "computed": "1b05957dea4cbacfd0fcbaef560c0b2160cf7cec043a22577987e1ecda16674a",
        "cache_hit": "1b05957dea4cbacfd0fcbaef560c0b2160cf7cec043a22577987e1ecda16674a",
        "alias": "1b05957dea4cbacfd0fcbaef560c0b2160cf7cec043a22577987e1ecda16674a",
        "breakdown_tier": "7d60dcb8ff096caaf89bfdf4c2da727282e713b36cd2a4ff98cb6bcfa313f8e3",
        "snapshot_frequentist": (
            "1b05957dea4cbacfd0fcbaef560c0b2160cf7cec043a22577987e1ecda16674a"
        ),
        "snapshot_bayesian": (
            "26199d308150886168dfdbe64be3e7acd35f3d84054c9f89655e1eecb93d9076"
        ),
        "snapshot_sequential": (
            "551514c0d625b97aa73a777463df279187da786b6ca0c623441f62adeeae64a1"
        ),
    },
    # 1.28.0 (#2599): ratio metrics. Each variant of every metric result
    # gains numerator_total and denominator_total, null here, and nothing
    # else moves: test_only_the_ratio_totals_moved_from_1_27_0.
    "1.28.0": {
        "computed": "c8ca21862f10a199bd1ac1e72e9472ac25a11ce2b851c4992830b5de5f7e47e2",
        "cache_hit": "c8ca21862f10a199bd1ac1e72e9472ac25a11ce2b851c4992830b5de5f7e47e2",
        "alias": "c8ca21862f10a199bd1ac1e72e9472ac25a11ce2b851c4992830b5de5f7e47e2",
        "breakdown_tier": "3c150fb76d4a2cc75d4d3a59c8ce2c7b989244c596f0768f254a3b542f83ceab",
        "snapshot_frequentist": (
            "c8ca21862f10a199bd1ac1e72e9472ac25a11ce2b851c4992830b5de5f7e47e2"
        ),
        "snapshot_bayesian": (
            "71b94623a647ac180758b01d9ce78f1420a0326f55afc45dbf78d3465727dedd"
        ),
        "snapshot_sequential": (
            "551514c0d625b97aa73a777463df279187da786b6ca0c623441f62adeeae64a1"
        ),
    },
    # 1.29.0 (#2719): a conversion metric's Bayesian decision waits for 10 of
    # each outcome in every variant. This fixture's variants hold 2 of 6 and 5
    # of 6 converting users, so each Bayesian block's decision_reason is
    # too_little_data where it was null (its decision was CONTINUE already),
    # and nothing else moves:
    # test_only_the_bayesian_decision_reason_moved_from_1_28_0.
    "1.29.0": {
        "computed": "45a355234f64069292562bb97a53f6a07523a9a352c8ce6b74d1f3862988cd8d",
        "cache_hit": "45a355234f64069292562bb97a53f6a07523a9a352c8ce6b74d1f3862988cd8d",
        "alias": "45a355234f64069292562bb97a53f6a07523a9a352c8ce6b74d1f3862988cd8d",
        "breakdown_tier": "b609763e90d646cc6e0c17d6569db1c9fd1374933b468f05352d4ba0cbc43d41",
        "snapshot_frequentist": (
            "45a355234f64069292562bb97a53f6a07523a9a352c8ce6b74d1f3862988cd8d"
        ),
        "snapshot_bayesian": (
            "08b4a8b41668dc4a2f1c177b650b7f1cd0723e3d43474b85e8d9c4fe0b64160e"
        ),
        "snapshot_sequential": (
            "551514c0d625b97aa73a777463df279187da786b6ca0c623441f62adeeae64a1"
        ),
    },
    # 1.30.0 (#2599): funnel metrics. Every metric result gains
    # funnel_steps, null here, and nothing else moves:
    # test_only_the_funnel_steps_moved_from_1_29_0.
    "1.30.0": {
        "computed": "85a8164117a54938c174719fc225d8ce9d612c5a3da3f0e45d6df21458a891cb",
        "cache_hit": "85a8164117a54938c174719fc225d8ce9d612c5a3da3f0e45d6df21458a891cb",
        "alias": "85a8164117a54938c174719fc225d8ce9d612c5a3da3f0e45d6df21458a891cb",
        "breakdown_tier": "feca36f0dfd85a83f023c6db496a3d3762cbd392d81bc0f7df89d44ee3430ece",
        "snapshot_frequentist": (
            "85a8164117a54938c174719fc225d8ce9d612c5a3da3f0e45d6df21458a891cb"
        ),
        "snapshot_bayesian": (
            "4c61c4efd1069b2bb189c03b72b1f4373bc2c7cf41e43256fffbbf3ef0aa6cc5"
        ),
        "snapshot_sequential": (
            "551514c0d625b97aa73a777463df279187da786b6ca0c623441f62adeeae64a1"
        ),
    },
    # 1.31.0 (#2599): the activation event. The results gain activation
    # and their sample-ratio check population, null here, and nothing
    # else moves: test_only_the_activation_moved_from_1_30_0.
    "1.31.0": {
        "computed": "e8f630a29595ddd7dbe8dd56319eb294630bb73370c978adfe5de8aa2f6b19a0",
        "cache_hit": "e8f630a29595ddd7dbe8dd56319eb294630bb73370c978adfe5de8aa2f6b19a0",
        "alias": "e8f630a29595ddd7dbe8dd56319eb294630bb73370c978adfe5de8aa2f6b19a0",
        "breakdown_tier": "6d21f658ba5e8a06e6ace5d8fd6bb502e4af3072ab1b9a7fe2249ad50020ef75",
        "snapshot_frequentist": "e8f630a29595ddd7dbe8dd56319eb294630bb73370c978adfe5de8aa2f6b19a0",
        "snapshot_bayesian": "6e0f4ac95ee16b4f7e35f9878148ac364c5b366f4054996f03e7166343594bd1",
        "snapshot_sequential": "551514c0d625b97aa73a777463df279187da786b6ca0c623441f62adeeae64a1",
    },
}

#: 1.26.0's digests before the sequential analysis named its arms (#2583
#: (sequential arms)), as #2627 pinned them: the same documents without the
#: four ``ARM_KEYS``.
BEFORE_THE_ARM_FIELDS: Dict[str, str] = {
    "computed": "3a6214c8bbc9ba7dcafe93b099625e5bbd4e4c537a35e3367d38c853f81ac6f9",
    "cache_hit": "3a6214c8bbc9ba7dcafe93b099625e5bbd4e4c537a35e3367d38c853f81ac6f9",
    "alias": "3a6214c8bbc9ba7dcafe93b099625e5bbd4e4c537a35e3367d38c853f81ac6f9",
    "breakdown_tier": "7db6465fa0ef77aa7410c83767d52e60620ead1931aeb8ea121b5442f31645d0",
    "snapshot_frequentist": (
        "3a6214c8bbc9ba7dcafe93b099625e5bbd4e4c537a35e3367d38c853f81ac6f9"
    ),
    "snapshot_bayesian": (
        "8b52019561445bcbb02569ded3565969606b428bb5b4f334a4e2196cb9b938c6"
    ),
    "snapshot_sequential": (
        "8ff83434c5861080d53df8860e6218ada372b3cfd0983d603197c04e3b89da32"
    ),
}

#: The keys each sequential analysis gained (#2583 (sequential arms)): the
#: control and the treatment it compared, by id and name.
ARM_KEYS = (
    "control_variant_id",
    "control_variant_name",
    "treatment_variant_id",
    "treatment_variant_name",
)

#: The key 1.25.0 added (#2598) to a results summary: null without criteria.
DECISION_KEY = "decision"

#: The four sequential numbers 1.23.0 moved (#2513) on this fixture's counts,
#: 2 of 6 converting in the control and 5 of 6 in the treatment, at the
#: default tau^2 0.001: (lambda_ratio, always_valid_p_value) at 1.22.0, on the
#: Agresti-Caffo variance alone, and at 1.23.0, on the pooled variance, the
#: larger here, as the canonical JSON rounds them.
SEQUENTIAL_COUNTS = (2, 6, 5, 6)
SEQUENTIAL_NUMBERS_1_22_0 = (1.035329811, 0.965875791)
SEQUENTIAL_NUMBERS_1_23_0 = (1.016902891, 0.9833780677)

#: The keys 1.19.0 added to a breakdown (#2214): the metric it reads and how
#: it compared the variants.
BREAKDOWN_KEYS = ("metric_id", "analysis")

#: The keys 1.14.0 added (#1934): on each metric, and on each of its variants.
WINDOW_KEYS = ("conversion_window_hours", "open_window_users")

#: The keys 1.15.0 added (#2214) to the sequential analysis.
SEQUENTIAL_KEYS = ("metric_id", "analysis")

#: The keys 1.16.0 added (#2214) to the Bayesian analysis, and the key it
#: added to each posterior.
BAYESIAN_KEYS = ("metric_id", "analysis", "decision_reason")
POSTERIOR_KEY = "family"

# --- the fixed experiment ------------------------------------------------------

EXPERIMENT_ID = uuid.UUID("19330000-0000-4000-8000-000000000001")
CONTROL_ID = uuid.UUID("19330000-0000-4000-8000-000000000011")
TREATMENT_ID = uuid.UUID("19330000-0000-4000-8000-000000000012")
PURCHASE_ID = uuid.UUID("19330000-0000-4000-8000-000000000021")
REVENUE_ID = uuid.UUID("19330000-0000-4000-8000-000000000022")
SESSIONS_ID = uuid.UUID("19330000-0000-4000-8000-000000000023")
LOAD_TIME_ID = uuid.UUID("19330000-0000-4000-8000-000000000024")

BASE = datetime(2026, 11, 2, 9, 0, 0)

#: user -> variant, as Fixture M assigns them.
ASSIGNED = {
    "u01": CONTROL_ID,
    "u02": CONTROL_ID,
    "u03": CONTROL_ID,
    "u07": CONTROL_ID,
    "u08": CONTROL_ID,
    "u12": CONTROL_ID,
    "u04": TREATMENT_ID,
    "u05": TREATMENT_ID,
    "u06": TREATMENT_ID,
    "u09": TREATMENT_ID,
    "u10": TREATMENT_ID,
    "u11": TREATMENT_ID,
}

#: (user, event_type, event_name, value, day offset, variant or None for the
#: user's own, "untagged" for no variant). Every event is tagged with the
#: experiment.
EVENTS: List[tuple] = [
    # purchases (the primary conversion metric)
    ("u01", "purchase", "purchase", 1.0, 1, None),
    ("u01", "purchase", "purchase", 1.0, 3, None),
    ("u04", "purchase", "purchase", 1.0, 1, None),
    ("u05", "purchase", "purchase", 1.0, 2, None),
    ("u07", "purchase", "purchase", 1.0, 2, None),
    ("u09", "purchase", "purchase", 1.0, 4, None),
    ("u10", "purchase", "purchase", 1.0, 5, None),
    ("u11", "purchase", "purchase", 1.0, 6, None),
    # revenue (a mean metric): beyond VALUE_BOUND and NULL add nothing
    ("u01", "revenue", "revenue", 5.0, 1, None),
    ("u04", "revenue", "revenue", 10.0, 1, None),
    ("u05", "revenue", "revenue", 30.0, 2, None),
    ("u09", "revenue", "revenue", 100.0, 4, None),
    ("u02", "revenue", "revenue", 2e12, 3, None),
    ("u06", "revenue", "revenue", None, 3, None),
    # sessions (a count metric): an event with no value still counts 1
    ("u01", "session", "session", 1.0, 1, None),
    ("u01", "session", "session", None, 2, None),
    ("u01", "session", "session", 1.0, 3, None),
    ("u04", "session", "session", 1.0, 1, None),
    ("u10", "session", "session", 1.0, 5, None),
    ("u10", "session", "session", 1.0, 6, None),
    # load time (a duration metric, lower is better)
    ("u01", "load_time", "load_time", 1.5, 1, None),
    ("u02", "load_time", "load_time", 2.0, 2, None),
    ("u03", "load_time", "load_time", 2.5, 2, None),
    ("u04", "load_time", "load_time", 0.5, 1, None),
    ("u05", "load_time", "load_time", 0.7, 2, None),
    ("u06", "load_time", "load_time", 0.9, 3, None),
    # an exposure that carries a metric's event name is never a conversion
    ("u03", "exposure", "purchase", None, 2, None),
    # a conversion tagged with a variant the user is not assigned to
    ("u02", "purchase", "purchase", 1.0, 4, TREATMENT_ID),
    # an event tagged with the experiment from a user with no assignment
    ("x14", "purchase", "purchase", 1.0, 3, "untagged"),
]


def _tier(user_id: str) -> str:
    return "gold" if int(user_id[1:]) % 2 else "silver"


def _build(db_session, owner_id) -> None:
    experiment = Experiment(
        id=EXPERIMENT_ID,
        name="Unfiltered results pin",
        key="unfiltered-results-pin-1933",
        description="The unfiltered answer, pinned (#1933)",
        hypothesis="Nothing moves",
        status=ExperimentStatus.ACTIVE,
        experiment_type=ExperimentType.A_B,
        owner_id=owner_id,
        start_date=datetime(2026, 11, 1, 0, 0, 0),
        sequential_testing_enabled=True,
        sequential_testing_config={"method": "msprt"},
        bayesian_enabled=True,
        bayesian_config={"prior_family": "beta", "alpha": 1.0, "beta": 1.0},
        created_at=datetime(2026, 11, 1, 0, 0, 0),
        updated_at=datetime(2026, 11, 1, 0, 0, 0),
    )
    db_session.add(experiment)
    db_session.flush()
    for variant_id, name, is_control, second in (
        (CONTROL_ID, "control", True, 1),
        (TREATMENT_ID, "treatment", False, 2),
    ):
        db_session.add(
            Variant(
                id=variant_id,
                experiment_id=EXPERIMENT_ID,
                name=name,
                is_control=is_control,
                traffic_allocation=50,
                created_at=datetime(2026, 11, 1, 0, 0, second),
                updated_at=datetime(2026, 11, 1, 0, 0, second),
            )
        )
    for metric_id, name, event_name, metric_type, primary, lower in (
        (PURCHASE_ID, "Purchase", "purchase", MetricType.CONVERSION, True, False),
        (REVENUE_ID, "Revenue", "revenue", MetricType.REVENUE, False, False),
        (SESSIONS_ID, "Sessions", "session", MetricType.COUNT, False, False),
        (LOAD_TIME_ID, "Load time", "load_time", MetricType.DURATION, False, True),
    ):
        db_session.add(
            Metric(
                id=metric_id,
                experiment_id=EXPERIMENT_ID,
                name=name,
                event_name=event_name,
                metric_type=metric_type,
                is_primary=primary,
                lower_is_better=lower,
                created_at=datetime(2026, 11, 1, 0, 0, 0),
                updated_at=datetime(2026, 11, 1, 0, 0, 0),
            )
        )
    db_session.flush()
    for index, (user_id, variant_id) in enumerate(sorted(ASSIGNED.items())):
        at = BASE + timedelta(minutes=index)
        db_session.add(
            Assignment(
                id=uuid.UUID(f"19330000-0000-4000-8001-{index:012d}"),
                experiment_id=EXPERIMENT_ID,
                variant_id=variant_id,
                user_id=user_id,
                created_at=at,
                updated_at=at,
            )
        )
        # The assignment event, carrying the user's tier for the breakdown.
        db_session.add(
            Event(
                id=uuid.UUID(f"19330000-0000-4000-8002-{index:012d}"),
                event_type="exposure",
                event_name="variant_exposure",
                user_id=user_id,
                experiment_id=EXPERIMENT_ID,
                variant_id=variant_id,
                event_metadata={"tier": _tier(user_id)},
                created_at=at.isoformat() + "Z",
                updated_at=at,
            )
        )
    for index, (user_id, event_type, event_name, value, day, tag) in enumerate(EVENTS):
        at = BASE + timedelta(days=day, minutes=index)
        if tag == "untagged":
            variant_id = None
        elif tag is not None:
            variant_id = tag
        else:
            variant_id = ASSIGNED[user_id]
        db_session.add(
            Event(
                id=uuid.UUID(f"19330000-0000-4000-8003-{index:012d}"),
                event_type=event_type,
                event_name=event_name,
                user_id=user_id,
                experiment_id=EXPERIMENT_ID,
                variant_id=variant_id,
                value=value,
                created_at=at.isoformat() + "Z",
                updated_at=at,
            )
        )
    db_session.commit()


def _remove(db_session) -> None:
    db_session.rollback()
    for model in (AnalysisSnapshot, Event, Assignment, Metric, Variant):
        db_session.query(model).filter(model.experiment_id == EXPERIMENT_ID).delete(
            synchronize_session=False
        )
    db_session.query(Experiment).filter(Experiment.id == EXPERIMENT_ID).delete(
        synchronize_session=False
    )
    db_session.commit()


class _DictCache:
    """The results cache, kept in a dict: the same strings Redis would hold,
    in every environment (locally Redis is unreachable)."""

    def __init__(self) -> None:
        self.store: Dict[str, str] = {}

    def get(self, key: str) -> Optional[str]:
        return self.store.get(key)

    def set(self, key: str, value: str, expire: int = 0) -> None:
        self.store[key] = value


@pytest.fixture
def pinned_experiment(db_session, admin_user) -> Iterator[None]:
    _remove(db_session)
    _build(db_session, admin_user.id)
    try:
        yield
    finally:
        _remove(db_session)


# --- canonical JSON ----------------------------------------------------------------


def canonical(value: Any) -> Any:
    """JSON with floats at 10 significant digits, as the engine fingerprint
    rounds them: last-bit differences between BLAS/libm builds disappear,
    nothing an operator would read does."""
    if isinstance(value, dict):
        return {str(k): canonical(v) for k, v in value.items()}
    if isinstance(value, list):
        return [canonical(v) for v in value]
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return repr(value)
        return float(f"{value:.10g}")
    raise TypeError(f"not JSON: {type(value).__name__}")


def digest(value: Any) -> str:
    payload = json.dumps(canonical(value), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def first_difference(old: Any, new: Any, path: str = "") -> Optional[str]:
    """The first key path where two canonical documents differ, or None."""
    if type(old) is not type(new):
        return f"{path or '.'}: {old!r} != {new!r}"
    if isinstance(old, dict):
        for key in sorted(set(old) | set(new)):
            if key not in old:
                return f"{path}.{key}: added"
            if key not in new:
                return f"{path}.{key}: removed"
            found = first_difference(old[key], new[key], f"{path}.{key}")
            if found:
                return found
        return None
    if isinstance(old, list):
        if len(old) != len(new):
            return f"{path}: {len(old)} items != {len(new)} items"
        for index, (a, b) in enumerate(zip(old, new)):
            found = first_difference(a, b, f"{path}[{index}]")
            if found:
                return found
        return None
    if old != new:
        return f"{path or '.'}: {old!r} != {new!r}"
    return None


# --- the seven answers ---------------------------------------------------------------


def _ok(response) -> Dict[str, Any]:
    assert response.status_code == 200, response.text
    return response.json()


def _snapshot_payloads(db_session) -> Dict[str, Any]:
    db_session.expire_all()
    rows = (
        db_session.query(AnalysisSnapshot)
        .filter(AnalysisSnapshot.experiment_id == EXPERIMENT_ID)
        .all()
    )
    by_kind = {str(getattr(row.kind, "value", row.kind)): row.payload for row in rows}
    assert sorted(by_kind) == ["bayesian", "frequentist", "sequential"], sorted(by_kind)
    return by_kind


def answers(client, db_session, monkeypatch) -> Dict[str, Any]:
    """The seven documents, in the order they are pinned."""
    cache = _DictCache()
    monkeypatch.setattr(results_module, "_get_cache_service", lambda: cache)
    # Imported by the engine on first use. Importing pandas (which statsmodels
    # imports) under a frozen clock does not finish, so it is done first.
    importlib.import_module("statsmodels.stats.power")
    results = f"/api/v1/results/{EXPERIMENT_ID}"
    out: Dict[str, Any] = {}
    # real_asyncio: the test client's event loop keeps the real monotonic
    # clock, or it would wait for ever on a timer that never comes due.
    with freeze_time(FROZEN_AT, real_asyncio=True):
        out["computed"] = _ok(client.get(results, params={"use_cache": "false"}))
        snapshots = _snapshot_payloads(db_session)
        assert len(cache.store) == 1, sorted(cache.store)
        out["cache_hit"] = _ok(client.get(results))
        cache.store.clear()
        out["alias"] = _ok(client.get(f"/api/v1/experiments/{EXPERIMENT_ID}/results"))
        out["breakdown_tier"] = _ok(
            client.get(results, params={"breakdown": "tier", "use_cache": "false"})
        )
    out["snapshot_frequentist"] = snapshots["frequentist"]
    out["snapshot_bayesian"] = snapshots["bayesian"]
    out["snapshot_sequential"] = snapshots["sequential"]
    return out


def _golden() -> Dict[str, Any]:
    return json.loads(GOLDEN.read_text(encoding="utf-8"))


def without_the_arm_fields(document: Any) -> Tuple[Any, int]:
    """*document* without exactly the four ``ARM_KEYS`` of each sequential
    analysis, after checking they name the fixture's control and treatment;
    and how many sequential analyses that touched.  A sequential analysis is
    the ``sequential_testing`` block of a results document, or the sequential
    snapshot itself (the one document with ``evidence_trajectory`` at its
    top).  Each test below that compares with an earlier pin takes them out
    first: no engine version moved with them."""
    touched = 0

    def strip(block: Dict[str, Any]) -> Dict[str, Any]:
        nonlocal touched
        block = dict(block)
        named = tuple(block.pop(key) for key in ARM_KEYS)
        assert named == (str(CONTROL_ID), "control", str(TREATMENT_ID), "treatment")
        touched += 1
        return block

    def walk(value: Any) -> Any:
        if isinstance(value, list):
            return [walk(v) for v in value]
        if not isinstance(value, dict):
            return value
        return {
            key: (
                strip(item)
                if key == "sequential_testing" and isinstance(item, dict)
                else walk(item)
            )
            for key, item in value.items()
        }

    if isinstance(document, dict) and "evidence_trajectory" in document:
        return strip(document), touched
    return walk(document), touched


def without_the_decision(document: Any) -> Tuple[Any, int]:
    """*document* with exactly the key 1.25.0 added to each results summary,
    ``decision``, removed after checking it is null (the fixture has no
    decision criteria); and how many summaries that touched. A summary is
    the ``summary`` block of a results document. Each test below that
    compares with an earlier engine's pin takes it out first."""
    touched = 0

    def walk(value: Any) -> Any:
        nonlocal touched
        if isinstance(value, list):
            return [walk(v) for v in value]
        if not isinstance(value, dict):
            return value
        out = {}
        for key, item in value.items():
            if key == "summary" and isinstance(item, dict) and DECISION_KEY in item:
                item = dict(item)
                assert item.pop(DECISION_KEY) is None, item
                touched += 1
            out[key] = walk(item)
        return out

    return walk(document), touched


def _golden_without_the_decision() -> Dict[str, Any]:
    """This engine's golden documents without 1.27.0's keys and without
    ``summary.decision``."""
    return {
        name: without_the_decision(document)[0]
        for name, document in _golden_without_the_window_settings().items()
    }


#: The keys 1.27.0 added (#2599) to each metric result: the metric's delay
#: and lookback, and why it is not analysed; each null for a metric with
#: none of them, as every metric of this fixture is.
WINDOW_SETTING_KEYS = ("delay_hours", "lookback_hours", "unavailable_reason")


def without_the_window_settings(document: Any) -> Tuple[Any, int]:
    """*document* with exactly ``WINDOW_SETTING_KEYS`` removed from each
    metric result of a results document (its top-level ``metrics``), after
    checking each is null; and how many metric results that touched. Each
    chain test to an earlier engine takes them out first."""
    if not isinstance(document, dict) or not isinstance(document.get("metrics"), list):
        return document, 0
    stripped = dict(document)
    metrics = []
    for metric in document["metrics"]:
        metric = dict(metric)
        for key in WINDOW_SETTING_KEYS:
            assert metric.pop(key) is None, (key, metric)
        metrics.append(metric)
    stripped["metrics"] = metrics
    return stripped, len(metrics)


def _golden_without_the_window_settings() -> Dict[str, Any]:
    """This engine's golden documents as 1.26.0 answered them but for the
    engine version: without ``ACTIVATION_KEYS`` (1.31.0) and
    ``FUNNEL_STEPS_KEY`` (1.30.0), the Bayesian ``decision_reason`` set back
    (1.29.0), without ``RATIO_TOTAL_KEYS`` (1.28.0) and without
    ``WINDOW_SETTING_KEYS``."""
    return {
        name: without_the_window_settings(document)[0]
        for name, document in _golden_without_the_ratio_totals().items()
    }


#: The keys 1.28.0 added (#2599) to each variant of each metric result: a
#: ratio's numerator and denominator totals, null for a metric that is not a
#: ratio, as every metric of this fixture is.
RATIO_TOTAL_KEYS = ("numerator_total", "denominator_total")


def without_the_ratio_totals(document: Any) -> Tuple[Any, int]:
    """*document* with exactly ``RATIO_TOTAL_KEYS`` removed from each variant
    of each metric result of a results document (its top-level
    ``metrics``), after checking each is null; and how many variants that
    touched. Each chain test to an earlier engine takes them out first."""
    if not isinstance(document, dict) or not isinstance(document.get("metrics"), list):
        return document, 0
    stripped = dict(document)
    metrics = []
    touched = 0
    for metric in document["metrics"]:
        metric = dict(metric)
        variants = []
        for variant in metric["variants"]:
            variant = dict(variant)
            for key in RATIO_TOTAL_KEYS:
                assert variant.pop(key) is None, (key, variant)
            variants.append(variant)
            touched += 1
        metric["variants"] = variants
        metrics.append(metric)
    stripped["metrics"] = metrics
    return stripped, touched


def _golden_without_the_ratio_totals() -> Dict[str, Any]:
    """This engine's golden documents as 1.27.0 answered them but for the
    engine version: without ``ACTIVATION_KEYS`` (1.31.0) and
    ``FUNNEL_STEPS_KEY`` (1.30.0), the Bayesian ``decision_reason`` set back
    (1.29.0) and without ``RATIO_TOTAL_KEYS``."""
    return {
        name: without_the_ratio_totals(document)[0]
        for name, document in _golden_with_the_minimum_set_back().items()
    }


#: The ``decision_reason`` 1.29.0 gives (#2719) a Bayesian block whose
#: variants are under the minimum of 10 of each outcome, as this fixture's are.
TOO_LITTLE_DATA = "too_little_data"


def with_the_minimum_set_back(document: Any) -> Tuple[Any, int]:
    """*document* with each Bayesian block's ``decision_reason`` (a block is a
    dict holding both it and ``variant_results``), after checking it is
    ``TOO_LITTLE_DATA`` and the decision ``CONTINUE``, set back to null, as
    1.28.0 answered it; and how many blocks that touched. Each chain test to
    an earlier engine sets it back first."""
    touched = 0

    def walk(value: Any) -> Any:
        nonlocal touched
        if isinstance(value, list):
            return [walk(v) for v in value]
        if not isinstance(value, dict):
            return value
        out = {key: walk(item) for key, item in value.items()}
        if "decision_reason" in value and "variant_results" in value:
            assert value["decision_reason"] == TOO_LITTLE_DATA, value["decision_reason"]
            assert value["decision"] == "CONTINUE", value["decision"]
            out["decision_reason"] = None
            touched += 1
        return out

    return walk(document), touched


def _golden_with_the_minimum_set_back() -> Dict[str, Any]:
    """This engine's golden documents without ``ACTIVATION_KEYS`` (1.31.0)
    and ``FUNNEL_STEPS_KEY`` (1.30.0) and with each Bayesian
    ``decision_reason`` set back to 1.28.0's null; the engine versions are
    left for each chain test to set back."""
    return {
        name: with_the_minimum_set_back(document)[0]
        for name, document in _golden_without_the_funnel_steps().items()
    }


#: The key 1.30.0 added (#2599) to each metric result: a funnel's steps, null
#: for a metric that is not a funnel, as every metric of this fixture is.
FUNNEL_STEPS_KEY = "funnel_steps"


def without_the_funnel_steps(document: Any) -> Tuple[Any, int]:
    """*document* with exactly ``FUNNEL_STEPS_KEY`` removed from each metric
    result of a results document (its top-level ``metrics``), after checking
    it is null; and how many metric results that touched. Each chain test to
    an earlier engine takes it out first."""
    if not isinstance(document, dict) or not isinstance(document.get("metrics"), list):
        return document, 0
    metrics = [dict(metric) for metric in document["metrics"]]
    for metric in metrics:
        assert metric.pop(FUNNEL_STEPS_KEY) is None, metric
    return {**document, "metrics": metrics}, len(metrics)


def _golden_without_the_funnel_steps() -> Dict[str, Any]:
    """This engine's golden documents as 1.29.0 answered them but for the
    engine version: without ``ACTIVATION_KEYS`` and ``FUNNEL_STEPS_KEY``."""
    return {
        name: without_the_funnel_steps(document)[0]
        for name, document in _golden_without_the_activation().items()
    }


#: The keys 1.31.0 added (#2599) to a results document: whom an experiment
#: with an activation event counts, and which of its two populations the
#: sample-ratio check shows. Null without one, as in this fixture.
ACTIVATION_KEYS = ("activation", "srm.population")


def without_the_activation(document: Any) -> Tuple[Any, int]:
    """*document* with exactly ``ACTIVATION_KEYS`` removed from a results
    document, after checking they are null; and how many keys that took out.
    Each chain test to an earlier engine takes them out first."""
    if not isinstance(document, dict) or "activation" not in document:
        return document, 0
    without = {**document, "srm": dict(document["srm"])}
    assert without.pop("activation") is None
    assert without["srm"].pop("population") is None
    return without, len(ACTIVATION_KEYS)


def _golden_without_the_activation() -> Dict[str, Any]:
    """This engine's golden documents as 1.30.0 answered them but for the
    engine version: without ``ACTIVATION_KEYS``."""
    return {
        name: without_the_activation(document)[0]
        for name, document in _golden()["documents"].items()
    }


# --- tests ------------------------------------------------------------------------------


def test_the_pin_is_for_this_engine_version():
    assert ENGINE_VERSION in PINNED, (
        f"no unfiltered results pin for ENGINE_VERSION {ENGINE_VERSION}: an "
        "engine bump adds its own digests, captured from the bumping PR's "
        "merge base and the bump together, beside the old ones"
    )
    assert sorted(PINNED[ENGINE_VERSION]) == sorted(_golden()["documents"])


def test_the_golden_file_is_what_the_digests_were_taken_over():
    """The stored canonical JSON cannot drift from the pinned digests."""
    golden = _golden()
    assert golden["engine_version"] == ENGINE_VERSION
    for name, document in golden["documents"].items():
        assert digest(document) == PINNED[ENGINE_VERSION][name], name


def test_the_unfiltered_answers_are_byte_identical(
    pinned_experiment, admin_client, db_session, monkeypatch
):
    found = answers(admin_client, db_session, monkeypatch)
    golden = _golden()["documents"]
    moved = []
    for name, document in found.items():
        new = digest(document)
        if new != PINNED[ENGINE_VERSION][name]:
            where = first_difference(golden[name], canonical(document))
            moved.append(
                f"unfiltered {name} digest {new} != pinned "
                f"{PINNED[ENGINE_VERSION][name]}; first difference {where}"
            )
    assert moved == [], "\n".join(moved)


def without_the_window_keys(document: Any) -> Tuple[Any, Tuple[int, int, int]]:
    """*document* with exactly the two keys 1.14.0 added removed, after
    checking each is null, and each ``engine_version`` 1.14.0 set back to
    1.13.0; and how many metrics, variants and versions that touched."""
    metric_key, variant_key = WINDOW_KEYS
    touched = {"metrics": 0, "variants": 0, "versions": 0}

    def walk(value: Any) -> Any:
        if isinstance(value, list):
            return [walk(v) for v in value]
        if not isinstance(value, dict):
            return value
        out = {}
        for key, item in value.items():
            if key == "metrics" and isinstance(item, list):
                out[key] = []
                for metric in item:
                    metric = dict(metric)
                    assert metric.pop(metric_key) is None
                    touched["metrics"] += 1
                    metric["variants"] = [dict(v) for v in metric["variants"]]
                    for variant in metric["variants"]:
                        assert variant.pop(variant_key) is None
                        touched["variants"] += 1
                    out[key].append(walk(metric))
            elif key == "engine_version":
                assert item == "1.14.0", item
                out[key] = "1.13.0"
                touched["versions"] += 1
            else:
                out[key] = walk(item)
        return out

    stripped = walk(document)
    return stripped, (touched["metrics"], touched["variants"], touched["versions"])


def without_the_sequential_keys(document: Any) -> Tuple[Any, Tuple[int, int]]:
    """*document* with exactly the two keys 1.15.0 added to each sequential
    analysis removed, after checking each is the Purchase metric's and
    "proportion", and each ``engine_version`` 1.15.0 set back to 1.14.0; and
    how many sequential analyses and versions that touched.  A sequential
    analysis is the ``sequential_testing`` block of a results document, or the
    sequential snapshot itself (the one document with ``evidence_trajectory``
    at its top)."""
    metric_key, analysis_key = SEQUENTIAL_KEYS
    touched = {"sequential": 0, "versions": 0}

    def strip(block: Dict[str, Any]) -> Dict[str, Any]:
        block = dict(block)
        assert block.pop(metric_key) == str(PURCHASE_ID)
        assert block.pop(analysis_key) == "proportion"
        touched["sequential"] += 1
        return block

    def walk(value: Any) -> Any:
        if isinstance(value, list):
            return [walk(v) for v in value]
        if not isinstance(value, dict):
            return value
        out = {}
        for key, item in value.items():
            if key == "sequential_testing" and isinstance(item, dict):
                out[key] = walk(strip(item))
            elif key == "engine_version":
                assert item == "1.15.0", item
                out[key] = "1.14.0"
                touched["versions"] += 1
            else:
                out[key] = walk(item)
        return out

    if isinstance(document, dict) and "evidence_trajectory" in document:
        document = strip(document)
    stripped = walk(document)
    return stripped, (touched["sequential"], touched["versions"])


def without_the_bayesian_keys(document: Any) -> Tuple[Any, Tuple[int, int, int]]:
    """*document* with exactly the keys 1.16.0 added to each Bayesian analysis
    removed, after checking each is the Purchase metric's, "proportion" and
    null, and each posterior's ``family`` removed after checking it is
    "beta", and each ``engine_version`` 1.16.0 set back to 1.15.0; and how
    many Bayesian analyses, posteriors and versions that touched.  A Bayesian
    analysis is the ``bayesian_results`` block of a results document, or the
    Bayesian snapshot itself (the one document with ``variant_results`` and
    ``is_enabled`` at its top)."""
    metric_key, analysis_key, reason_key = BAYESIAN_KEYS
    touched = {"bayesian": 0, "posteriors": 0, "versions": 0}

    def strip(block: Dict[str, Any]) -> Dict[str, Any]:
        block = dict(block)
        assert block.pop(metric_key) == str(PURCHASE_ID)
        assert block.pop(analysis_key) == "proportion"
        assert block.pop(reason_key) is None
        rows = []
        for row in block["variant_results"]:
            posterior = dict(row["posterior"])
            assert posterior.pop(POSTERIOR_KEY) == "beta"
            touched["posteriors"] += 1
            rows.append({**row, "posterior": posterior})
        block["variant_results"] = rows
        touched["bayesian"] += 1
        return block

    def walk(value: Any) -> Any:
        if isinstance(value, list):
            return [walk(v) for v in value]
        if not isinstance(value, dict):
            return value
        out = {}
        for key, item in value.items():
            if key == "bayesian_results" and isinstance(item, dict):
                out[key] = walk(strip(item))
            elif key == "engine_version":
                assert item == "1.16.0", item
                out[key] = "1.15.0"
                touched["versions"] += 1
            else:
                out[key] = walk(item)
        return out

    if (
        isinstance(document, dict)
        and "variant_results" in document
        and "is_enabled" in document
    ):
        document = strip(document)
    stripped = walk(document)
    return stripped, (touched["bayesian"], touched["posteriors"], touched["versions"])


def without_the_winsorization_fields(document: Any) -> Tuple[Any, int]:
    """*document* without exactly its ``winsorization`` fields, after
    checking each is null (the fixture stores no method); and how many fields
    that touched.  Each test below that compares with an earlier engine's pin
    takes them out first."""
    touched = 0

    def walk(value: Any) -> Any:
        nonlocal touched
        if isinstance(value, list):
            return [walk(v) for v in value]
        if not isinstance(value, dict):
            return value
        out = {}
        for key, item in value.items():
            if key == "winsorization":
                assert item is None, item
                touched += 1
            else:
                out[key] = walk(item)
        return out

    return walk(document), touched


def as_1_19_0(document: Any) -> Tuple[Any, Tuple[int, int]]:
    """*document* without exactly its ``winsorization`` fields and with each
    ``engine_version`` 1.20.0 set back to 1.19.0; and how many fields and
    versions that touched."""
    without, fields = without_the_winsorization_fields(document)
    stripped, versions = with_the_engine_version_set_back(without, "1.19.0")
    return stripped, (fields, versions)


def without_the_breakdown_keys(document: Any) -> Tuple[Any, int]:
    """*document* without exactly the ``BREAKDOWN_KEYS`` of its breakdown,
    after checking they name the primary metric compared as a proportion; and
    how many breakdowns that touched.  Each test below that compares with an
    earlier engine's pin takes them out first."""
    touched = 0

    def walk(value: Any) -> Any:
        nonlocal touched
        if isinstance(value, list):
            return [walk(v) for v in value]
        if not isinstance(value, dict):
            return value
        out = {}
        for key, item in value.items():
            if key == "breakdown" and isinstance(item, dict):
                assert item["analysis"] == "proportion", item["analysis"]
                assert item["metric_id"] == str(PURCHASE_ID), item["metric_id"]
                out[key] = walk(
                    {k: v for k, v in item.items() if k not in BREAKDOWN_KEYS}
                )
                touched += 1
            else:
                out[key] = walk(item)
        return out

    return walk(document), touched


def as_1_18_0(document: Any) -> Tuple[Any, Tuple[int, int]]:
    """*document* without exactly the ``BREAKDOWN_KEYS`` of its breakdown and
    with each ``engine_version`` 1.19.0 set back to 1.18.0; and how many
    breakdowns and versions that touched."""
    without, breakdowns = without_the_breakdown_keys(document)
    stripped, versions = with_the_engine_version_set_back(without, "1.18.0")
    return stripped, (breakdowns, versions)


def with_the_sequential_numbers_set_back(document: Any) -> Tuple[Any, int]:
    """*document* with the four numbers 1.23.0 moved in each sequential
    analysis (``lambda_ratio`` and ``always_valid_p_value``, of
    ``msprt_result`` and of the trajectory's one point), after checking each
    is 1.23.0's, set back to 1.22.0's; and how many sequential analyses that
    touched.  A sequential analysis is the ``sequential_testing`` block of a
    results document, or the sequential snapshot itself (the one document
    with ``evidence_trajectory`` at its top).  Each test below that compares
    with an earlier engine's pin sets them back first."""
    touched = 0

    def set_back(block: Dict[str, Any]) -> Dict[str, Any]:
        nonlocal touched
        block = dict(block)
        assert len(block["evidence_trajectory"]) == 1, block["evidence_trajectory"]
        msprt = dict(block["msprt_result"])
        point = dict(block["evidence_trajectory"][0])
        for numbers in (msprt, point):
            moved = (numbers["lambda_ratio"], numbers["always_valid_p_value"])
            assert moved == SEQUENTIAL_NUMBERS_1_23_0, moved
            numbers["lambda_ratio"], numbers["always_valid_p_value"] = (
                SEQUENTIAL_NUMBERS_1_22_0
            )
        block["msprt_result"] = msprt
        block["evidence_trajectory"] = [point]
        touched += 1
        return block

    def walk(value: Any) -> Any:
        if isinstance(value, list):
            return [walk(v) for v in value]
        if not isinstance(value, dict):
            return value
        return {
            key: (
                set_back(item)
                if key == "sequential_testing" and isinstance(item, dict)
                else walk(item)
            )
            for key, item in value.items()
        }

    if isinstance(document, dict) and "evidence_trajectory" in document:
        result = set_back(document)
    else:
        result = walk(document)
    return result, touched


def _lambda_and_p(variance: Fraction) -> Tuple[float, float]:
    """lambda_ratio and always_valid_p_value at ``SEQUENTIAL_COUNTS`` and tau^2
    0.001 for a given variance V of the difference, written out here (exact V,
    50-digit decimals) and not taken from the service, as the canonical JSON
    rounds them."""
    xc, nc, xt, nt = SEQUENTIAL_COUNTS
    with localcontext() as ctx:
        ctx.prec = 50
        v = Decimal(variance.numerator) / Decimal(variance.denominator)
        tau2 = Decimal("0.001")
        delta = Decimal(xt) / Decimal(nt) - Decimal(xc) / Decimal(nc)
        lam = (v / (v + tau2)).sqrt() * (tau2 * delta**2 / v / (2 * (v + tau2))).exp()
        p_value = min(Decimal(1), 1 / lam)
    return canonical(float(lam)), canonical(float(p_value))


def test_the_arm_fields_are_all_that_moved():
    """Byte for byte (#2583 (sequential arms)): every pinned document of this
    engine, without exactly the four ``ARM_KEYS`` (the fixture's control and
    treatment, by id and name), has the digest it had before each sequential
    analysis named its arms. They are labels: no number, decision or engine
    version moved, so the pin of 1.26.0, which no release had served, was
    edited in place. (Taken from this engine's documents as 1.26.0 answered
    them: without 1.31.0's and 1.30.0's keys, 1.29.0's decision_reason set
    back, without 1.28.0's and 1.27.0's keys, and with the version set
    back.)"""
    assert ENGINE_VERSION == "1.31.0"
    counts = {}
    for name, document in _golden_without_the_window_settings().items():
        document, _ = with_the_engine_version_set_back(document, "1.26.0")
        stripped, counts[name] = without_the_arm_fields(document)
        assert digest(stripped) == BEFORE_THE_ARM_FIELDS[name], name
    # One sequential analysis in every document but the Bayesian snapshot.
    assert counts == {
        "computed": 1,
        "cache_hit": 1,
        "alias": 1,
        "breakdown_tier": 1,
        "snapshot_frequentist": 1,
        "snapshot_bayesian": 0,
        "snapshot_sequential": 1,
    }


@pytest.mark.regression
def test_only_the_activation_moved_from_1_30_0():
    """Byte for byte (#2599, the moved-from test of 1.31.0): every pinned
    document of this engine, without exactly the two keys 1.31.0 added (null:
    this experiment has no activation event) and with its engine version set
    back, has 1.30.0's digest. An experiment without the event is answered as
    before, every number included."""
    assert ENGINE_VERSION == "1.31.0"
    counts = {}
    for name, document in _golden()["documents"].items():
        without, keys = without_the_activation(document)
        stripped, versions = with_the_engine_version_set_back(without, "1.30.0")
        counts[name] = (keys, versions)
        assert digest(stripped) == PINNED["1.30.0"][name], name
    # Both keys in each results document and the frequentist snapshot, and the
    # Bayesian block's engine version in every document but the sequential
    # snapshot.
    assert counts == {
        "computed": (2, 1),
        "cache_hit": (2, 1),
        "alias": (2, 1),
        "breakdown_tier": (2, 1),
        "snapshot_frequentist": (2, 1),
        "snapshot_bayesian": (0, 1),
        "snapshot_sequential": (0, 0),
    }


@pytest.mark.regression
def test_only_the_funnel_steps_moved_from_1_29_0():
    """Byte for byte (#2599, the moved-from test of 1.30.0): every pinned
    document of this engine, without exactly the key 1.30.0 added to each
    metric result (null: no metric here is a funnel) and with its engine
    version set back, has 1.29.0's digest. A metric that is not a funnel is
    answered as before, every number included."""
    assert ENGINE_VERSION == "1.31.0"
    counts = {}
    for name, document in _golden_without_the_activation().items():
        without, metrics = without_the_funnel_steps(document)
        stripped, versions = with_the_engine_version_set_back(without, "1.29.0")
        counts[name] = (metrics, versions)
        assert digest(stripped) == PINNED["1.29.0"][name], name
    # The four metric results of each results document and the frequentist
    # snapshot, and the Bayesian block's engine version in every document but
    # the sequential snapshot.
    assert counts == {
        "computed": (4, 1),
        "cache_hit": (4, 1),
        "alias": (4, 1),
        "breakdown_tier": (4, 1),
        "snapshot_frequentist": (4, 1),
        "snapshot_bayesian": (0, 1),
        "snapshot_sequential": (0, 0),
    }


@pytest.mark.regression
def test_only_the_bayesian_decision_reason_moved_from_1_28_0():
    """Byte for byte (#2719, the moved-from test): every pinned document of
    this engine, without 1.31.0's and 1.30.0's keys, with each Bayesian block's
    decision_reason (too_little_data: the variants hold 2 of 6 and 5 of 6
    converting users, under the minimum of 10) set back to null and its engine
    version set back, has 1.28.0's digest. The decision was CONTINUE already;
    no number moved."""
    assert ENGINE_VERSION == "1.31.0"
    counts = {}
    for name, document in _golden_without_the_funnel_steps().items():
        without, reasons = with_the_minimum_set_back(document)
        stripped, versions = with_the_engine_version_set_back(without, "1.28.0")
        counts[name] = (reasons, versions)
        assert digest(stripped) == PINNED["1.28.0"][name], name
    # The Bayesian block of every document but the sequential snapshot.
    assert counts == {
        "computed": (1, 1),
        "cache_hit": (1, 1),
        "alias": (1, 1),
        "breakdown_tier": (1, 1),
        "snapshot_frequentist": (1, 1),
        "snapshot_bayesian": (1, 1),
        "snapshot_sequential": (0, 0),
    }


@pytest.mark.regression
def test_only_the_window_settings_moved_from_1_26_0():
    """Byte for byte (#2599, the moved-from test): every pinned document of
    this engine, without exactly the three keys 1.27.0 added to each metric
    result (each null: no metric here has a delay, a lookback or a reason
    not to be analysed) and with its engine version set back, has 1.26.0's
    digest. A metric with none of the new settings is answered as before,
    every number included. (Taken from this engine's documents as 1.27.0
    answered them: without the activation and the funnel steps, the Bayesian
    decision_reason set back and without the ratio totals.)"""
    assert ENGINE_VERSION == "1.31.0"
    counts = {}
    for name, document in _golden_without_the_ratio_totals().items():
        without, metrics = without_the_window_settings(document)
        stripped, versions = with_the_engine_version_set_back(without, "1.26.0")
        counts[name] = (metrics, versions)
        assert digest(stripped) == PINNED["1.26.0"][name], name
    # The four metric results of each results document and the frequentist
    # snapshot, and the Bayesian block's engine version in every document but
    # the sequential snapshot.
    assert counts == {
        "computed": (4, 1),
        "cache_hit": (4, 1),
        "alias": (4, 1),
        "breakdown_tier": (4, 1),
        "snapshot_frequentist": (4, 1),
        "snapshot_bayesian": (0, 1),
        "snapshot_sequential": (0, 0),
    }


@pytest.mark.regression
def test_only_the_ratio_totals_moved_from_1_27_0():
    """Byte for byte (#2599, the moved-from test of 1.28.0): every pinned
    document of this engine, without exactly the two keys 1.28.0 added to
    each variant of each metric result (each null: no metric here is a
    ratio) and with its engine version set back, has 1.27.0's digest. A
    metric that is not a ratio is answered as before, every number
    included. (Taken from this engine's documents without the activation
    and the funnel steps and with the Bayesian decision_reason set back, as
    1.28.0 answered them.)"""
    assert ENGINE_VERSION == "1.31.0"
    counts = {}
    for name, document in _golden_with_the_minimum_set_back().items():
        without, variants = without_the_ratio_totals(document)
        stripped, versions = with_the_engine_version_set_back(without, "1.27.0")
        counts[name] = (variants, versions)
        assert digest(stripped) == PINNED["1.27.0"][name], name
    # The two variants of each of the four metric results of each results
    # document and the frequentist snapshot, and the Bayesian block's engine
    # version in every document but the sequential snapshot.
    assert counts == {
        "computed": (8, 1),
        "cache_hit": (8, 1),
        "alias": (8, 1),
        "breakdown_tier": (8, 1),
        "snapshot_frequentist": (8, 1),
        "snapshot_bayesian": (0, 1),
        "snapshot_sequential": (0, 0),
    }


def test_only_the_engine_version_moved_from_1_25_0():
    """Byte for byte (#2627): every pinned document of this engine, without
    the four ``ARM_KEYS`` and with its engine version set back, has 1.25.0's
    digest. 1.26.0 counts an experiment's sequential and live days to its end
    date once that has passed; this fixture is active with no end date, so
    its days are to now, as before."""
    assert ENGINE_VERSION == "1.31.0"
    golden = _golden_without_the_window_settings()
    counts = {}
    for name, document in golden.items():
        document, _ = without_the_arm_fields(document)
        stripped, counts[name] = with_the_engine_version_set_back(document, "1.25.0")
        assert digest(stripped) == PINNED["1.25.0"][name], name
    # The Bayesian block's engine version in every document but the
    # sequential snapshot.
    assert counts == {
        "computed": 1,
        "cache_hit": 1,
        "alias": 1,
        "breakdown_tier": 1,
        "snapshot_frequentist": 1,
        "snapshot_bayesian": 1,
        "snapshot_sequential": 0,
    }


def test_the_decision_is_all_that_moved_from_1_24_0():
    """Byte for byte (#2598): every pinned document of this engine, without
    exactly the summary's ``decision`` (null: the fixture has no decision
    criteria) and with its engine version set back, has 1.24.0's digest. An
    experiment without criteria keeps its answer: the recommendation, its
    reason and every number are 1.24.0's."""
    assert ENGINE_VERSION == "1.31.0"
    golden = _golden_without_the_window_settings()
    counts = {}
    for name, document in golden.items():
        document, _ = without_the_arm_fields(document)
        without, summaries = without_the_decision(document)
        stripped, versions = with_the_engine_version_set_back(without, "1.24.0")
        counts[name] = (summaries, versions)
        assert digest(stripped) == PINNED["1.24.0"][name], name
    # One summary in each results document and the frequentist snapshot, and
    # the Bayesian block's engine version in every document but the
    # sequential snapshot.
    assert counts == {
        "computed": (1, 1),
        "cache_hit": (1, 1),
        "alias": (1, 1),
        "breakdown_tier": (1, 1),
        "snapshot_frequentist": (1, 1),
        "snapshot_bayesian": (0, 1),
        "snapshot_sequential": (0, 0),
    }


def test_only_the_engine_version_moved_from_1_23_0():
    """Byte for byte (#2514): every pinned document of this engine, with its
    engine version set back, has 1.23.0's digest.  1.24.0 analyses a stored
    ``tau_squared`` above its limit at the limit; this fixture stores none, so
    its sequential analysis is at 0.001, as before."""
    assert ENGINE_VERSION == "1.31.0"
    golden = _golden_without_the_decision()
    counts = {}
    for name, document in golden.items():
        document, _ = without_the_arm_fields(document)
        stripped, counts[name] = with_the_engine_version_set_back(document, "1.23.0")
        assert digest(stripped) == PINNED["1.23.0"][name], name
    # The Bayesian block's engine version in every document but the
    # sequential snapshot.
    assert counts == {
        "computed": 1,
        "cache_hit": 1,
        "alias": 1,
        "breakdown_tier": 1,
        "snapshot_frequentist": 1,
        "snapshot_bayesian": 1,
        "snapshot_sequential": 0,
    }


def test_only_the_sequential_numbers_moved_from_1_22_0():
    """Byte for byte (#2513): every pinned document of this engine, with the
    four sequential numbers 1.23.0 moved and its engine version set back, has
    1.22.0's digest.  The numbers are this fixture's: its Purchase metric
    converts 2 of 6 control users and 5 of 6 treatment users, where the pooled
    variance, 13/180, is larger than Agresti-Caffo's, 27/512; 1.22.0's
    numbers are those of Agresti-Caffo's alone, 1.23.0's those of the pooled
    one.  The interval ([-1, 1]), ``can_stop`` (false), ``evidence_strength``
    (inconclusive) and the action (continue) did not move."""
    assert ENGINE_VERSION == "1.31.0"
    golden = _golden_without_the_decision()
    purchase = golden["computed"]["metrics"][0]
    assert purchase["metric_name"] == "Purchase"
    control, treatment = purchase["variants"]
    assert (
        control["conversions"],
        control["sample_size"],
        treatment["conversions"],
        treatment["sample_size"],
    ) == SEQUENTIAL_COUNTS
    assert _lambda_and_p(Fraction(27, 512)) == SEQUENTIAL_NUMBERS_1_22_0
    assert _lambda_and_p(Fraction(13, 180)) == SEQUENTIAL_NUMBERS_1_23_0
    counts = {}
    for name, document in golden.items():
        document, _ = without_the_arm_fields(document)
        set_back, numbers = with_the_sequential_numbers_set_back(document)
        stripped, versions = with_the_engine_version_set_back(set_back, "1.22.0")
        counts[name] = (numbers, versions)
        assert digest(stripped) == PINNED["1.22.0"][name], name
    # One sequential analysis in every document but the Bayesian snapshot,
    # and the Bayesian block's engine version in every document but the
    # sequential snapshot.
    assert counts == {
        "computed": (1, 1),
        "cache_hit": (1, 1),
        "alias": (1, 1),
        "breakdown_tier": (1, 1),
        "snapshot_frequentist": (1, 1),
        "snapshot_bayesian": (0, 1),
        "snapshot_sequential": (1, 0),
    }


def test_only_the_engine_version_moved_from_1_21_0():
    """Byte for byte: every pinned document of this engine, with its engine
    version set back, has 1.21.0's digest. 1.22.0 changes the recommendation
    of a completed or archived experiment, and this one is active."""
    assert ENGINE_VERSION == "1.31.0"
    golden = _golden_without_the_decision()
    counts = {}
    for name, document in golden.items():
        document, _ = without_the_arm_fields(document)
        document, _ = with_the_sequential_numbers_set_back(document)
        stripped, counts[name] = with_the_engine_version_set_back(document, "1.21.0")
        assert digest(stripped) == PINNED["1.21.0"][name], name
    # The Bayesian block's engine version in every document but the
    # sequential snapshot.
    assert counts == {
        "computed": 1,
        "cache_hit": 1,
        "alias": 1,
        "breakdown_tier": 1,
        "snapshot_frequentist": 1,
        "snapshot_bayesian": 1,
        "snapshot_sequential": 0,
    }


def test_only_the_engine_version_moved_from_1_20_0():
    """Byte for byte (#2214): every pinned document of this engine, with its
    engine version set back, has 1.20.0's digest. 1.21.0 changes CUPED's
    comparison of a mean metric, which ``/results`` does not carry."""
    assert ENGINE_VERSION == "1.31.0"
    golden = _golden_without_the_decision()
    counts = {}
    for name, document in golden.items():
        document, _ = without_the_arm_fields(document)
        document, _ = with_the_sequential_numbers_set_back(document)
        stripped, counts[name] = with_the_engine_version_set_back(document, "1.20.0")
        assert digest(stripped) == PINNED["1.20.0"][name], name
    # The Bayesian block's engine version in every document but the
    # sequential snapshot.
    assert counts == {
        "computed": 1,
        "cache_hit": 1,
        "alias": 1,
        "breakdown_tier": 1,
        "snapshot_frequentist": 1,
        "snapshot_bayesian": 1,
        "snapshot_sequential": 0,
    }


def test_the_winsorization_fields_are_all_that_moved_from_1_19_0():
    """Byte for byte (#2214): every pinned document of this engine, without
    exactly its ``winsorization`` fields, each null, and with its engine
    version set back, has 1.19.0's digest. 1.20.0 caps a mean metric's
    values when the experiment stores winsorization, which this one does
    not, so no number moved: each metric, the Bayesian and sequential blocks
    and the breakdown only gained the field."""
    assert ENGINE_VERSION == "1.31.0"
    golden = _golden_without_the_decision()
    counts = {}
    for name, document in golden.items():
        document, _ = without_the_arm_fields(document)
        document, _ = with_the_sequential_numbers_set_back(document)
        stripped, counts[name] = as_1_19_0(document)
        assert digest(stripped) == PINNED["1.19.0"][name], name
    # Four metrics, the Bayesian and the sequential blocks, and the breakdown
    # (null in every document but its own).
    assert counts == {
        "computed": (6, 1),
        "cache_hit": (6, 1),
        "alias": (6, 1),
        "breakdown_tier": (7, 1),
        "snapshot_frequentist": (6, 1),
        "snapshot_bayesian": (1, 1),
        "snapshot_sequential": (1, 0),
    }


def test_the_breakdown_names_are_all_that_moved_from_1_18_0():
    """Byte for byte (#2214): every pinned document of this engine, without
    exactly the two names 1.19.0 added to the breakdown and with its engine
    version set back, has 1.18.0's digest. 1.19.0 changes a mean metric's
    live stream and breakdown; this breakdown is of the primary metric, a
    conversion, so none of its numbers moved."""
    assert ENGINE_VERSION == "1.31.0"
    golden = _golden_without_the_decision()
    counts = {}
    for name, document in golden.items():
        document, _ = without_the_arm_fields(document)
        document, _ = with_the_sequential_numbers_set_back(document)
        document, _ = without_the_winsorization_fields(document)
        stripped, counts[name] = as_1_18_0(document)
        assert digest(stripped) == PINNED["1.18.0"][name], name
    # The breakdown in its own document; the Bayesian block's engine version
    # in every document but the sequential snapshot.
    assert counts == {
        "computed": (0, 1),
        "cache_hit": (0, 1),
        "alias": (0, 1),
        "breakdown_tier": (1, 1),
        "snapshot_frequentist": (0, 1),
        "snapshot_bayesian": (0, 1),
        "snapshot_sequential": (0, 0),
    }


def test_only_the_engine_version_moved_from_1_17_0():
    """Byte for byte (#2214): every pinned document of this engine, without
    the breakdown's ``BREAKDOWN_KEYS`` and with its engine version set back,
    has 1.17.0's digest. 1.18.0 changes a mean metric's sample-size plan and
    daily series, which no document here holds."""
    assert ENGINE_VERSION == "1.31.0"
    golden = _golden_without_the_decision()
    counts = {}
    for name, document in golden.items():
        document, _ = without_the_arm_fields(document)
        document, _ = with_the_sequential_numbers_set_back(document)
        document, _ = without_the_winsorization_fields(document)
        without, _ = without_the_breakdown_keys(document)
        stripped, counts[name] = with_the_engine_version_set_back(without, "1.17.0")
        assert digest(stripped) == PINNED["1.17.0"][name], name
    # The Bayesian block's engine version, in every document but the
    # sequential snapshot.
    assert counts == {
        "computed": 1,
        "cache_hit": 1,
        "alias": 1,
        "breakdown_tier": 1,
        "snapshot_frequentist": 1,
        "snapshot_bayesian": 1,
        "snapshot_sequential": 0,
    }


def test_the_bayesian_keys_are_all_that_moved_from_1_15_0():
    """Byte for byte (#2214): every pinned document of this engine, without
    exactly the Bayesian keys and the posteriors' family, and with its engine
    version set back, has 1.15.0's digest. The fixture's primary is a
    conversion, so no number of its Bayesian analysis moved."""
    assert ENGINE_VERSION == "1.31.0"
    golden = _golden_without_the_decision()
    counts = {}
    for name, document in golden.items():
        document, _ = without_the_arm_fields(document)
        document, _ = with_the_sequential_numbers_set_back(document)
        document, _ = without_the_winsorization_fields(document)
        without, _ = without_the_breakdown_keys(document)
        as_1_16_0, _ = with_the_engine_version_set_back(without, "1.16.0")
        stripped, counts[name] = without_the_bayesian_keys(as_1_16_0)
        assert digest(stripped) == PINNED["1.15.0"][name], name
    # One Bayesian analysis of two variants, and its engine version, in every
    # document but the sequential snapshot.
    assert counts == {
        "computed": (1, 2, 1),
        "cache_hit": (1, 2, 1),
        "alias": (1, 2, 1),
        "breakdown_tier": (1, 2, 1),
        "snapshot_frequentist": (1, 2, 1),
        "snapshot_bayesian": (1, 2, 1),
        "snapshot_sequential": (0, 0, 0),
    }


def test_the_sequential_keys_are_all_that_moved_from_1_14_0():
    """Byte for byte (#2214): every pinned document of this engine, without
    the Bayesian keys 1.16.0 added and exactly the two sequential keys, and
    with its engine version set back, has 1.14.0's digest. The fixture's
    primary is a conversion, so no number of its sequential analysis moved."""
    assert ENGINE_VERSION == "1.31.0"
    golden = _golden_without_the_decision()
    counts = {}
    for name, document in golden.items():
        document, _ = without_the_arm_fields(document)
        document, _ = with_the_sequential_numbers_set_back(document)
        document, _ = without_the_winsorization_fields(document)
        without, _ = without_the_breakdown_keys(document)
        as_1_16_0, _ = with_the_engine_version_set_back(without, "1.16.0")
        as_1_15_0, _ = without_the_bayesian_keys(as_1_16_0)
        stripped, counts[name] = without_the_sequential_keys(as_1_15_0)
        assert digest(stripped) == PINNED["1.14.0"][name], name
    # One sequential analysis in every document but the Bayesian snapshot,
    # and the Bayesian block's engine version in every document but the
    # sequential snapshot.
    assert counts == {
        "computed": (1, 1),
        "cache_hit": (1, 1),
        "alias": (1, 1),
        "breakdown_tier": (1, 1),
        "snapshot_frequentist": (1, 1),
        "snapshot_bayesian": (0, 1),
        "snapshot_sequential": (1, 0),
    }


def test_the_window_keys_are_all_that_moved_from_1_13_0():
    """Byte for byte (#1934): every pinned document of this engine, without
    the Bayesian keys 1.16.0 added, the two sequential keys 1.15.0 added and
    exactly the two window keys, and with its engine version set back, has
    1.13.0's digest, so the pins above are main's answers with nothing else
    moved."""
    assert ENGINE_VERSION == "1.31.0"
    golden = _golden_without_the_decision()
    counts = {}
    for name, document in golden.items():
        document, _ = without_the_arm_fields(document)
        document, _ = with_the_sequential_numbers_set_back(document)
        document, _ = without_the_winsorization_fields(document)
        without, _ = without_the_breakdown_keys(document)
        as_1_16_0, _ = with_the_engine_version_set_back(without, "1.16.0")
        as_1_15_0, _ = without_the_bayesian_keys(as_1_16_0)
        as_1_14_0, _ = without_the_sequential_keys(as_1_15_0)
        stripped, counts[name] = without_the_window_keys(as_1_14_0)
        assert digest(stripped) == PINNED["1.13.0"][name], name
    # Four metrics of two variants each, and one engine version (the
    # Bayesian block's); the breakdown's answer has the same; the Bayesian
    # snapshot only its engine version, the sequential one neither.
    assert counts == {
        "computed": (4, 8, 1),
        "cache_hit": (4, 8, 1),
        "alias": (4, 8, 1),
        "breakdown_tier": (4, 8, 1),
        "snapshot_frequentist": (4, 8, 1),
        "snapshot_bayesian": (0, 0, 1),
        "snapshot_sequential": (0, 0, 0),
    }


def with_the_engine_version_set_back(document: Any, version: str) -> Tuple[Any, int]:
    """*document* with each ``engine_version``, after checking it is this
    engine's, set back to *version*; and how many that touched."""
    touched = 0

    def walk(value: Any) -> Any:
        nonlocal touched
        if isinstance(value, list):
            return [walk(v) for v in value]
        if not isinstance(value, dict):
            return value
        out = {}
        for key, item in value.items():
            if key == "engine_version":
                assert item == ENGINE_VERSION, item
                out[key] = version
                touched += 1
            else:
                out[key] = walk(item)
        return out

    return walk(document), touched


def test_one_primary_moves_only_the_engine_version():
    """#2383 changes which metric an experiment with no primary metric, or
    several, is analysed on. This one has exactly one primary, so every
    pinned document of this engine, with its engine version set back to
    1.16.0, has 1.16.0's digest: nothing else moved."""
    assert ENGINE_VERSION == "1.31.0"
    golden = _golden_without_the_decision()
    counts = {}
    for name, document in golden.items():
        document, _ = without_the_arm_fields(document)
        document, _ = with_the_sequential_numbers_set_back(document)
        document, _ = without_the_winsorization_fields(document)
        without, _ = without_the_breakdown_keys(document)
        set_back, counts[name] = with_the_engine_version_set_back(without, "1.16.0")
        assert digest(set_back) == PINNED["1.16.0"][name], name
    # The Bayesian block's engine version; the sequential snapshot has none.
    assert counts == {
        "computed": 1,
        "cache_hit": 1,
        "alias": 1,
        "breakdown_tier": 1,
        "snapshot_frequentist": 1,
        "snapshot_bayesian": 1,
        "snapshot_sequential": 0,
    }


def test_the_documents_carry_what_the_pin_is_meant_to_cover(
    pinned_experiment, admin_client, db_session, monkeypatch
):
    """A guard on the fixture, so the pin cannot go vacuous: the Bayesian and
    sequential blocks are present, the breakdown is the tier one, and the
    metrics are the four kinds the results read differently."""
    found = answers(admin_client, db_session, monkeypatch)
    computed = found["computed"]
    assert computed["bayesian_results"] is not None
    assert computed["sequential_testing"] is not None
    assert computed["srm"] is not None
    assert computed["breakdown"] is None
    assert [m["metric_name"] for m in computed["metrics"]] == [
        "Purchase",
        "Load time",
        "Revenue",
        "Sessions",
    ]
    assert computed["summary"]["total_users"] == 12
    # 12 assignment events and 29 others, x14's included.
    assert computed["summary"]["total_events"] == 12 + len(EVENTS)
    assert found["breakdown_tier"]["breakdown"]["dimension"] == "tier"
    assert computed == found["cache_hit"] == found["alias"]


#: Decision criteria for the fixed experiment: no target, a 7-day minimum.
CRITERIA = {"target_effect": None, "min_runtime_days": 7}


@pytest.mark.regression
def test_an_experiment_with_criteria_answers_one_decision_on_every_route(
    pinned_experiment, admin_client, db_session, monkeypatch
):
    """#2598: the same fixed experiment with decision criteria. The computed
    answer, the cached one and the alias's are one document, decision
    included, and the frequentist snapshot records it too. Read 15 days
    after its start, its runtime is met and its 6 users a variant are below
    the minimum sample size of 100, so the decision is to continue, decided by
    the users. Sequential testing is on: the first treatment's effect is read
    from the embedded block's confidence sequence."""
    db_session.query(Experiment).filter(Experiment.id == EXPERIMENT_ID).update(
        {Experiment.decision_criteria: CRITERIA}, synchronize_session=False
    )
    db_session.commit()

    found = answers(admin_client, db_session, monkeypatch)

    computed = found["computed"]
    assert computed == found["cache_hit"] == found["alias"]
    assert computed == found["snapshot_frequentist"]
    summary = computed["summary"]
    decision = summary["decision"]
    assert decision["criteria"] == CRITERIA
    assert decision["verdict"] == summary["recommendation"] == "CONTINUE_TESTING"
    deciding = decision["reasons"][decision["deciding_reason"]]
    assert deciding["code"] == "sample_size"
    assert summary["recommendation_reason"] == deciding["sentence"]
    assert [r["code"] for r in decision["reasons"]] == [
        "sample_ratio",
        "runtime",
        "sample_size",
        "effect",
    ]
    (effect,) = [r for r in decision["reasons"] if r["code"] == "effect"]
    sequence = computed["sequential_testing"]["confidence_sequence"]
    assert effect["interval"] == [sequence["lower"], sequence["upper"]]
    assert effect["interval_source"] == "always_valid"
    assert effect["variant_id"] == str(TREATMENT_ID)
    # The winner fields are the engine's, as without criteria.
    golden = _golden()["documents"]["computed"]["summary"]
    assert (summary["has_winner"], summary["winning_variant_id"]) == (
        golden["has_winner"],
        golden["winning_variant_id"],
    )
