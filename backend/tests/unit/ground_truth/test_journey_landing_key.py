"""The landing page split test's answer key
(``tests/ground_truth/journeys/landing-page-split-test.toml``), with no
database and no network.

* The key reads the split URL test the guide creates, ``shoplab_landing_page``,
  found by a fragment of its name that no seeded experiment has, at one frozen
  moment, in the full profile only (the core profile has no split URL testing,
  and the key says so): Newsletter signup, the sample ratio check for all
  users and the results for the newsletter list, each with a numeric
  tolerance; nothing of the Bayesian analysis.
* Against a fake server that computes its answers from the seed-1 plan with
  its own reading of it, scipy and statsmodels (not the library), the checker
  passes the key; each server defect (the list holding every assigned user,
  the check for all users against 70/30, a cached answer, conversions matched
  by ``event_type == "conversion"``, a held-out user counted) fails a row,
  and every row fails under one of them.
* At seed 1 the check for all users passes and the list's fails, with the
  plan's counts.
"""

from __future__ import annotations

import io
import json
import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from scipy import stats
from statsmodels.stats.proportion import confint_proportions_2indep

from backend.tests.unit.ground_truth import test_journey_check as checker_tests
from backend.tests.unit.ground_truth.library import LIBRARY_ROOT, journey
from backend.tests.unit.scripts import shoplab_journey as shop

pytestmark = pytest.mark.unit

KEY_PATH = LIBRARY_ROOT / "journeys" / "landing-page-split-test.toml"
SEEDS = LIBRARY_ROOT.parents[1] / "backend" / "scripts"
LANDING = shop.traffic._scenarios.SCENARIOS["landing-newsletter"]
EXPERIMENT_KEY = "shoplab_landing_page"
ARMS = ("control", "redesign")
LIST_NAME = "Newsletter subscribers"
ROWS = ("frozen.signup", "frozen.split", "frozen.subscribers")
EXPERIMENT_ID = str(uuid.uuid5(uuid.NAMESPACE_URL, "landing-key:experiment"))
SEGMENT_ID = str(uuid.uuid5(uuid.NAMESPACE_URL, "landing-key:segment"))
VARIANT_IDS = {
    arm: str(uuid.uuid5(uuid.NAMESPACE_URL, f"landing-key:{arm}")) for arm in ARMS
}
#: Defects in what the server computes; each fails a row of the key.
DEFECTS = (
    "the list holding every assigned user",
    "the check for all users against 70/30",
    "a cached answer",
    'conversions matched by event_type == "conversion"',
    "a held-out user counted",
)


@pytest.fixture(scope="module")
def key() -> journey.Key:
    return journey.load(KEY_PATH)


@pytest.fixture(scope="module")
def plan() -> str:
    return shop.plan_text(LANDING)


@dataclass(frozen=True)
class Visitors:
    """The plan read here on its own: each assigned visitor's arm, and the
    visitors with a ``newsletter_signup`` (the list)."""

    arms: dict[str, str]
    signed: set[str]


def _visitors(text: str) -> Visitors:
    records = [json.loads(line) for line in text.splitlines() if line.strip()]
    arms = {
        r["user"]: r["variant"]
        for r in records
        if r["kind"] == "assign" and r["exp"] == EXPERIMENT_KEY
    }
    signed = {
        r["user"]
        for r in records
        if r["kind"] == "event" and r["name"] == LANDING.metric
    }
    return Visitors(arms, signed)


@pytest.fixture(scope="module")
def visitors(plan) -> Visitors:
    return _visitors(plan)


# ---------------------------------------------------------------------------
# What the key reads
# ---------------------------------------------------------------------------
def test_the_key_reads_the_landing_page_test_at_one_frozen_moment(key):
    assert key.journey == "landing-page-split-test" and key.app == "shoplab"
    assert key.flag is None and key.experiment is not None
    assert key.experiment.key == EXPERIMENT_KEY == LANDING.experiment
    assert (key.experiment.confidence_level, key.experiment.correction_method) == (
        0.95,
        "benjamini_hochberg",
    )
    assert key.applies_to == ("full",)
    assert "split URL testing is part of the full profile" in key.not_applicable["core"]
    assert key.planted == journey.Planted(
        scenario=LANDING.name, seed=1, days=LANDING.history_days
    )
    assert [(m.name, m.source, m.daily) for m in key.moments] == [
        ("frozen", "api", False)
    ]
    rows = key.moment("frozen").rows
    assert [r.id for r in rows] == list(ROWS)
    assert [r.kind for r in rows] == ["results", "srm", "segment"]
    assert [r.tolerance for r in rows] == [1e-9, 1e-12, 1e-12]
    for row in rows:
        assert (row.fields["control"], row.fields["treatment"]) == ARMS
    signup, split, subscribers = rows
    assert (signup.fields["metric"], signup.fields["event"]) == (
        "Newsletter signup",
        LANDING.metric,
    )
    assert signup.fields["metric_type"] == "conversion"
    shares = [share for _, share in LANDING.allocations]
    assert split.fields["allocation"] == shares == [50, 50]
    assert subscribers.fields["allocation"] == shares
    assert subscribers.fields["segment"] == LIST_NAME
    assert subscribers.fields["members_event"] == LANDING.metric
    assert subscribers.fields["recommendation"] == "INCONCLUSIVE"
    assert set(key.features) == {
        "split URL testing (beta)",
        "sample ratio check",
        "results for a saved segment (beta)",
    }


def test_the_key_holds_nothing_of_the_bayesian_analysis(key):
    text = KEY_PATH.read_text(encoding="utf-8")
    body = "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )
    assert "bayes" not in body.lower() and "prob" not in body.lower()
    assert {r.kind for m in key.moments for r in m.rows} <= {
        "results",
        "srm",
        "segment",
    }


def test_the_search_is_a_fragment_no_seeded_experiment_has(key):
    """The experiments list searches names and descriptions: the guide
    creates the experiment, and the fragment is in none of the three seeds
    the demo stack runs."""
    fragment = key.experiment.search.lower()
    for name in ("seed_shoplab.py", "seed_demo_data.py", "seed_streampulse.py"):
        assert fragment not in (SEEDS / name).read_text(encoding="utf-8").lower()


def test_on_core_the_key_is_not_applicable_for_its_stated_reason(key):
    report = journey.judge(key, key.moment("frozen"), {}, profile="core")
    assert report.exit_code == 0 and report.not_applicable
    assert report.lines[-1] == "0 of 0 assertions; not applicable, counted apart"


# ---------------------------------------------------------------------------
# The key at seed 1
# ---------------------------------------------------------------------------
def test_at_seed_1_the_test_passes_its_check_and_the_list_fails_its(
    key, plan, visitors
):
    found = journey.expected(key, key.moment("frozen"), plan.splitlines())
    signup = found["frozen.signup"]
    assert (signup["control_users"], signup["control_conversions"]) == (2129, 147)
    assert (signup["treatment_users"], signup["treatment_conversions"]) == (
        2157,
        266,
    )
    assert signup["is_significant"] is True and signup["p_value"] < 0.001
    low, high = signup["absolute_difference_ci"]
    assert 0 < low < signup["absolute_difference"] < high
    split = found["frozen.split"]
    assert (split["control_observed"], split["treatment_observed"]) == (2129, 2157)
    assert split["p_value"] >= 0.001 and split["warning"] is False
    listed = found["frozen.subscribers"]
    assert (listed["control_observed"], listed["treatment_observed"]) == (147, 266)
    assert listed["p_value"] < 0.001 and listed["warning"] is True
    assert (listed["member_count"], listed["experiment_users"]) == (413, 4286)
    assert listed["experiment_srm_warning"] is False
    assert listed["recommendation"] == "INCONCLUSIVE"
    # The list is the plan's signups, every one of them assigned.
    assert visitors.signed <= set(visitors.arms)
    assert len(visitors.signed) == 413


# ---------------------------------------------------------------------------
# The key against a fake server
# ---------------------------------------------------------------------------
def _check(counts: dict[str, int], shares: dict[str, float]) -> dict[str, Any]:
    total = sum(counts.values())
    expected = {a: total * s / sum(shares.values()) for a, s in shares.items()}
    statistic = sum((counts[a] - e) ** 2 / e for a, e in expected.items())
    p = float(stats.chi2.sf(statistic, len(shares) - 1))
    return {
        "chi2": statistic,
        "p_value": p,
        "warning": p < 0.001,
        "expected": {VARIANT_IDS[a]: e for a, e in expected.items()},
        "observed": {VARIANT_IDS[a]: c for a, c in counts.items()},
    }


def _per_arm(arms: dict[str, str]) -> dict[str, int]:
    return {a: sum(v == a for v in arms.values()) for a in ARMS}


@dataclass
class LandingServer:
    """The experiments list, ``/results``, the segments list and the
    newsletter list's results for the landing page test, from the plan."""

    clock: checker_tests.Clock
    visitors: Visitors
    defect: str | None = None
    sent: list[tuple[float, httpx.Request]] = field(default_factory=list)

    def _arms(self, *, cached: bool) -> dict[str, str]:
        arms = dict(self.visitors.arms)
        if cached or self.defect == "a cached answer":
            # Computed before the last visitors' rows were in.
            arms = {u: arms[u] for u in sorted(arms)[:-25]}
        if self.defect == "a held-out user counted":
            arms["held-out-1"] = "control"
        return arms

    def _whole(self, arms: dict[str, str]) -> dict[str, Any]:
        shares = (
            {"control": 70, "redesign": 30}
            if self.defect == "the check for all users against 70/30"
            else {"control": 50, "redesign": 50}
        )
        return _check(_per_arm(arms), shares)

    def _metric(self, arms: dict[str, str]) -> dict[str, Any]:
        signed = set()
        if self.defect != 'conversions matched by event_type == "conversion"':
            # The loader stores the event's own name, so that match finds none.
            signed = self.visitors.signed
        n = _per_arm(arms)
        k = {a: sum(arms.get(u) == a for u in signed) for a in ARMS}
        low, high = confint_proportions_2indep(
            k["redesign"],
            n["redesign"],
            k["control"],
            n["control"],
            method="newcomb",
            compare="diff",
            alpha=0.05,
        )
        table = [
            [k["redesign"], n["redesign"] - k["redesign"]],
            [k["control"], n["control"] - k["control"]],
        ]
        p = float(stats.fisher_exact(table)[1])
        control = {"variant_name": "control", "sample_size": n["control"]}
        redesign = {
            "variant_name": "redesign",
            "sample_size": n["redesign"],
            "absolute_difference": k["redesign"] / n["redesign"]
            - k["control"] / n["control"],
            "absolute_difference_ci": [float(low), float(high)],
            "p_value": p,
            # One treatment: Benjamini-Hochberg leaves its p-value as it is.
            "adjusted_p_value": p,
            "is_significant": p < 0.05,
        }
        control["conversions"], redesign["conversions"] = k["control"], k["redesign"]
        for row in (control, redesign):
            row["variant_id"] = VARIANT_IDS[row["variant_name"]]
        return {"metric_name": "Newsletter signup", "variants": [control, redesign]}

    def results(self, *, cached: bool) -> dict[str, Any]:
        arms = self._arms(cached=cached)
        return {
            "experiment_id": EXPERIMENT_ID,
            "status": "paused",
            "confidence_level": 0.95,
            "correction_method": "benjamini_hochberg",
            "metrics": [self._metric(arms)],
            "srm": self._whole(arms),
        }

    def segment(self) -> dict[str, Any]:
        arms = self._arms(cached=False)
        whole = self._whole(arms)
        listed = set(self.visitors.signed)
        if self.defect == "the list holding every assigned user":
            listed = set(arms)
        inside = {u: a for u, a in arms.items() if u in listed}
        check = _check(_per_arm(inside), {"control": 50, "redesign": 50})
        warned = check["warning"] or whole["warning"]
        return {
            "experiment_id": EXPERIMENT_ID,
            "status": "paused",
            "metrics": [self._metric(inside)],
            "summary": {"recommendation": "INCONCLUSIVE" if warned else "SHIP_VARIANT"},
            "srm": check,
            "segment": {
                "id": SEGMENT_ID,
                "name": LIST_NAME,
                "kind": "id_list",
                "status": "active",
                "membership": "current",
                "member_count": len(listed),
                "experiment_users": len(arms),
                "experiment_srm_warning": whole["warning"],
            },
            "is_exploratory": True,
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.sent.append((self.clock.now, request))
        if request.headers.get("Authorization") != f"Bearer {checker_tests.TOKEN}":
            return httpx.Response(401, json={"detail": "Not authenticated"})
        path, params = request.url.path, request.url.params
        check = checker_tests.journey_check
        if path == check.EXPERIMENTS:
            listed = [
                {
                    "id": EXPERIMENT_ID,
                    "key": EXPERIMENT_KEY,
                    "name": "ShopLab: Landing page redesign",
                }
            ]
            return httpx.Response(200, json={"items": listed, "total": 1})
        if path == check.RESULTS.format(id=EXPERIMENT_ID):
            cached = params.get("use_cache") != "false"
            return httpx.Response(200, json=self.results(cached=cached))
        if path == check.SEGMENTS:
            listed = [{"id": SEGMENT_ID, "name": LIST_NAME, "kind": "id_list"}]
            return httpx.Response(200, json=listed)
        if path == check.SEGMENT_RESULTS.format(
            id=EXPERIMENT_ID, segment_id=SEGMENT_ID
        ):
            return httpx.Response(200, json=self.segment())
        return httpx.Response(404, json={"detail": "Not found"})


@pytest.fixture
def plan_path(tmp_path, plan) -> str:
    path = tmp_path / "plan.jsonl"
    path.write_text(plan, encoding="utf-8")
    return str(path)


def _run(server: LandingServer, plan_path: str) -> tuple[int, str]:
    out, err = io.StringIO(), io.StringIO()
    code = checker_tests.journey_check.main(
        [
            str(KEY_PATH),
            "--moment",
            "frozen",
            "--api-url",
            checker_tests.DEAD_URL,
            "--profile",
            "full",
            "--plan",
            plan_path,
        ],
        environ={checker_tests.journey_check.TOKEN_VARIABLE: checker_tests.TOKEN},
        transport=httpx.MockTransport(server),
        clock=server.clock.time,
        sleep=server.clock.sleep,
        out=out,
        err=err,
    )
    return code, out.getvalue() + err.getvalue()


def test_the_key_passes_an_honest_server_on_the_seed_1_plan(visitors, plan_path):
    server = LandingServer(checker_tests.Clock(), visitors)
    code, shown = _run(server, plan_path)
    assert code == 0, shown
    assert shown.splitlines()[-2:] == ["3 of 3 assertions passed", "PASS"]
    assert {request.method for _, request in server.sent} == {"GET"}
    assert all("X-API-Key" not in request.headers for _, request in server.sent)


@pytest.mark.parametrize("defect", DEFECTS)
def test_each_server_defect_fails_the_key(visitors, plan_path, defect):
    server = LandingServer(checker_tests.Clock(), visitors, defect=defect)
    code, shown = _run(server, plan_path)
    assert code == 1, shown
    assert shown.splitlines()[-1] == "FAIL"


def test_every_row_fails_under_at_least_one_defect(key, visitors, plan):
    moment = key.moment("frozen")
    want = journey.expected(key, moment, plan.splitlines())
    failed = {}
    for defect in (None, *DEFECTS):
        clock = checker_tests.Clock()
        server = LandingServer(clock, visitors, defect=defect)
        with httpx.Client(
            base_url=checker_tests.DEAD_URL, transport=httpx.MockTransport(server)
        ) as client:
            reader = checker_tests.journey_check.Reader(
                client,
                None,
                token=checker_tests.TOKEN,
                api_key="",
                experiment=key.experiment,
                clock=clock.time,
                sleep=clock.sleep,
            )
            observations = reader.observe(moment)
        report = journey.judge(
            key, moment, observations, profile="full", expected_values=want
        )
        failed[defect] = {v.row_id for v in report.verdicts if not v.passed}
    assert failed.pop(None) == set()
    assert all(failed.values()), failed
    assert set().union(*failed.values()) == set(ROWS), failed
    assert failed["the list holding every assigned user"] == {"frozen.subscribers"}
    assert failed["the check for all users against 70/30"] == {
        "frozen.split",
        "frozen.subscribers",
    }
    assert failed['conversions matched by event_type == "conversion"'] == {
        "frozen.signup"
    }
