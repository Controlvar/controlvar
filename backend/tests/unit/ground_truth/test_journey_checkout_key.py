"""The one-page checkout's answer key
(``tests/ground_truth/journeys/one-page-checkout.toml``), with no database and
no network.

* The key reads ShopLab's checkout experiment, found by a fragment of the
  seed's name that no other ShopLab experiment has, at one frozen moment, with
  the rows the checker can judge: Purchase, Order value and CUPED on Purchase,
  each with a numeric tolerance; it holds nothing of the Bayesian analysis.
* Against ``test_journey_check``'s fake server, which computes its answers
  from the seed-1 plan with scipy and statsmodels, the checker passes the key;
  each of the server's defects (conversions matched by ``event_type ==
  "conversion"``, history ignored, a cached answer, a held-out user counted)
  fails a row, and every row fails under one of them.
* At seed 1 the plain interval on Purchase (Newcombe's) crosses 0 and CUPED's
  excludes 0, and the two hold together in exactly ``PAIR_SEEDS`` of seeds
  1-200, seed 1 among them.
* The traffic generator's checkout outcome does not depend on the shopper's
  device.
"""

from __future__ import annotations

import io
import random
from datetime import datetime, timedelta

import httpx
import pytest

from backend.tests.unit.ground_truth import test_journey_check as checker_tests
from backend.tests.unit.ground_truth.library import (
    LIBRARY_ROOT,
    cuped,
    hashing,
    journey,
    reference,
)
from backend.tests.unit.scripts import shoplab_journey as shop

pytestmark = pytest.mark.unit

KEY_PATH = LIBRARY_ROOT / "journeys" / "one-page-checkout.toml"
SEEDS = LIBRARY_ROOT.parents[1] / "backend" / "scripts"
SCENARIO = shop.traffic._scenarios.SCENARIOS["checkout-returning"]
CHECKOUT = shop.traffic.CHECKOUT_KEY
ROWS = ("frozen.purchase", "frozen.order-value", "frozen.cuped")
#: Seeds 1-200 at which the plain interval on Purchase crosses 0 and CUPED's
#: excludes it.
PAIR_SEEDS = (1, 7, 31, 37, 46, 55, 69, 88, 111, 118, 132, 166, 179, 182, 185, 188)


@pytest.fixture(scope="module")
def key() -> journey.Key:
    return journey.load(KEY_PATH)


@pytest.fixture(scope="module")
def plan() -> str:
    return shop.plan_text(SCENARIO)


@pytest.fixture(scope="module")
def shoppers(plan) -> dict:
    return checker_tests._shoppers(plan)


@pytest.fixture(scope="module")
def expected(key, plan) -> dict:
    return journey.expected(key, key.moment("frozen"), plan.splitlines())


# ---------------------------------------------------------------------------
# What the key reads
# ---------------------------------------------------------------------------
def test_the_key_reads_the_checkout_at_one_frozen_moment(key):
    assert key.journey == "one-page-checkout" and key.app == "shoplab"
    assert key.flag is None and key.experiment is not None
    assert key.experiment.key == CHECKOUT
    assert (key.experiment.confidence_level, key.experiment.correction_method) == (
        0.95,
        "benjamini_hochberg",
    )
    assert key.applies_to == ("core", "full")
    assert key.planted == journey.Planted(
        scenario=SCENARIO.name, seed=1, days=SCENARIO.history_days
    )
    assert [(m.name, m.source, m.daily) for m in key.moments] == [
        ("frozen", "api", False)
    ]
    rows = key.moment("frozen").rows
    assert [r.id for r in rows] == list(ROWS)
    assert [r.kind for r in rows] == ["results", "results", "cuped"]
    assert all(r.tolerance == 1e-9 for r in rows)
    assert [r.fields["metric"] for r in rows] == ["Purchase", "Order value", "Purchase"]
    assert [r.fields.get("metric_type") for r in rows] == [
        "conversion",
        "revenue",
        None,
    ]
    for row in rows:
        assert (row.fields["control"], row.fields["treatment"]) == (
            "standard",
            "one_page",
        )
    assert rows[2].fields["lookback_days"] == 7
    assert rows[2].fields["covariate_event"] == "purchase"


def test_the_key_holds_nothing_of_the_bayesian_analysis(key):
    text = KEY_PATH.read_text(encoding="utf-8")
    body = "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )
    assert "bayes" not in body.lower() and "prob" not in body.lower()
    assert {r.kind for m in key.moments for r in m.rows} <= {"results", "cuped"}


def test_the_search_is_a_fragment_of_the_checkout_s_seeded_name_alone(key):
    """The experiments list searches names and descriptions: the fragment is
    in the checkout's seeded name, once, and in no other text of the three
    seeds the demo stack runs, so the list finds that experiment alone."""
    fragment = key.experiment.search.lower()
    texts = {
        name: (SEEDS / name).read_text(encoding="utf-8").lower()
        for name in ("seed_shoplab.py", "seed_demo_data.py", "seed_streampulse.py")
    }
    assert {name: text.count(fragment) for name, text in texts.items()} == {
        "seed_shoplab.py": 1,
        "seed_demo_data.py": 0,
        "seed_streampulse.py": 0,
    }
    (line,) = [
        line for line in texts["seed_shoplab.py"].splitlines() if fragment in line
    ]
    assert line.strip().startswith('"name": "shoplab: checkout flow')


# ---------------------------------------------------------------------------
# The key against a fake server
# ---------------------------------------------------------------------------
def _run(server: checker_tests.ExperimentServer, plan_path: str) -> tuple[int, str]:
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


@pytest.fixture
def plan_path(tmp_path, plan) -> str:
    path = tmp_path / "plan.jsonl"
    path.write_text(plan, encoding="utf-8")
    return str(path)


def test_the_key_passes_an_honest_server_on_the_seed_1_plan(shoppers, plan_path):
    server = checker_tests.ExperimentServer(checker_tests.Clock(), shoppers)
    code, shown = _run(server, plan_path)
    assert code == 0, shown
    assert shown.splitlines()[-2:] == ["3 of 3 assertions passed", "PASS"]
    assert {request.method for _, request in server.sent} == {"GET"}
    assert all("X-API-Key" not in request.headers for _, request in server.sent)


@pytest.mark.parametrize("defect", checker_tests.PRODUCT_DEFECTS)
def test_each_server_defect_fails_the_key(shoppers, plan_path, defect):
    server = checker_tests.ExperimentServer(
        checker_tests.Clock(), shoppers, defect=defect
    )
    code, shown = _run(server, plan_path)
    assert code == 1, shown
    assert shown.splitlines()[-1] == "FAIL"


def test_every_row_fails_under_at_least_one_defect(key, shoppers, plan):
    moment = key.moment("frozen")
    want = journey.expected(key, moment, plan.splitlines())
    failed = {}
    for defect in (None, *checker_tests.PRODUCT_DEFECTS):
        clock = checker_tests.Clock()
        server = checker_tests.ExperimentServer(clock, shoppers, defect=defect)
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
    assert failed["history ignored"] == {"frozen.cuped"}


# ---------------------------------------------------------------------------
# The pair, at seed 1 and over seeds 1-200
# ---------------------------------------------------------------------------
def test_at_seed_1_the_plain_interval_crosses_0_and_cuped_s_excludes_it(expected):
    purchase, cuped_row = expected["frozen.purchase"], expected["frozen.cuped"]
    assert (purchase["control_users"], purchase["control_conversions"]) == (251, 143)
    assert (purchase["treatment_users"], purchase["treatment_conversions"]) == (
        265,
        171,
    )
    low, high = purchase["absolute_difference_ci"]
    assert low < 0 < high
    assert purchase["is_significant"] is False
    assert 0 < cuped_row["adjusted_ci_lower"] < cuped_row["adjusted_ci_upper"]
    assert cuped_row["is_significant"] is True
    order_value = expected["frozen.order-value"]
    assert (
        order_value["absolute_difference_ci"][0]
        < 0
        < (order_value["absolute_difference_ci"][1])
    )


def _pair_holds(seed: int) -> bool:
    """Whether, at *seed*, Newcombe's interval on Purchase crosses 0 and
    CUPED's excludes it, read from the plan's records as the loader writes
    them."""
    assigned, bought, purchases = {}, set(), {}
    for record in shop.traffic.plan_records(
        SCENARIO, seed, SCENARIO.history_days, datetime(2026, 1, 1)
    ):
        if record["kind"] == "assign" and record["exp"] == CHECKOUT:
            assigned[record["user"]] = (record["variant"], record["at"])
        elif record["kind"] == "event" and record["name"] == "purchase":
            purchases.setdefault(record["user"], []).append(
                datetime.fromisoformat(record["at"])
            )
            if record["exp"] == CHECKOUT:
                bought.add(record["user"])
    rows = []
    for user, (variant, at) in sorted(assigned.items()):
        start = datetime.fromisoformat(at)
        history = any(
            start - timedelta(days=7) <= when < start
            for when in purchases.get(user, ())
        )
        rows.append((variant, int(history), int(user in bought)))
    users = {v: [r for r in rows if r[0] == v] for v in ("standard", "one_page")}
    low, high = reference.newcombe_interval(
        len(users["standard"]),
        sum(r[2] for r in users["standard"]),
        len(users["one_page"]),
        sum(r[2] for r in users["one_page"]),
        0.95,
    )
    adjusted = cuped.compare(rows, "standard", "one_page", 0.95)
    excludes = adjusted.adjusted_ci_lower > 0 or adjusted.adjusted_ci_upper < 0
    return low < 0 < high and excludes


def test_the_pair_holds_in_exactly_the_pinned_seeds_of_1_to_200():
    found = tuple(seed for seed in range(1, 201) if _pair_holds(seed))
    assert found == PAIR_SEEDS
    assert len(PAIR_SEEDS) == 16 and PAIR_SEEDS[0] == 1


# ---------------------------------------------------------------------------
# The generator
# ---------------------------------------------------------------------------
def _walk(user: str, device: str) -> list[tuple[str, float | None, str | None]]:
    """One shopper's walk, as a history plan walks them, with *device* in
    place of the one drawn: each event's name, value and experiment."""
    funnel = shop.traffic.Funnel.from_scenario(SCENARIO)
    rng = random.Random(f"1:{user}")
    persona = shop.traffic.pick_persona(rng, funnel.personas)
    attributes = {**shop.traffic.make_attributes(rng, persona), "device": device}

    def assign(experiment: str) -> str:
        return hashing.variant_for(user, experiment, SCENARIO.allocations[experiment])

    plan = shop.traffic.simulate_visitor(
        rng, user, persona, attributes, assign, {}, funnel=funnel
    )
    return [
        (e["event_name"], e.get("value"), e.get("experiment_key")) for e in plan.events
    ]


def test_the_checkout_outcome_does_not_depend_on_the_device():
    """The same shopper, with the same random stream, walks the same funnel
    on every device: the generator plants no device effect."""
    walked = 0
    for n in range(1, 401):
        user = f"device-check-{n:04d}"
        walks = {
            device: _walk(user, device) for device in ("desktop", "mobile", "tablet")
        }
        assert walks["desktop"] == walks["mobile"] == walks["tablet"], user
        walked += any(name == "purchase" for name, _, _ in walks["desktop"])
    assert walked > 20
