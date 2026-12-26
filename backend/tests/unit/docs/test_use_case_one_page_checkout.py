"""The one-page checkout use case, its journey and its answer key agree.

``docs/use-cases/one-page-checkout.md`` is walked by one journey
(``tests/acceptance/docs/journeys/one-page-checkout.yaml``), whose check block
runs ``tests/ground_truth/journey_check.py`` against the answer key
(``tests/ground_truth/journeys/one-page-checkout.toml``) with the history plan
the page writes. ``doc_claims`` only checks that a cited target exists, so a
number changed on the page alone would pass it; this file holds the page to the
key, to the plan and to the journey:

* the title is the use case's own;
* every number the page gives is what the key computes from the seed-1 plan
  (counts, rates, differences, intervals, p-values, CUPED's), what the plan
  holds (its counts, the devices, the largest order) or what the scenario
  plants;
* "about 10% narrower" is one minus the ratio of the CUPED interval's width to
  the plain one's, the plain one being Newcombe's on the plan's counts, never
  read from the variance reduction;
* the page's Order value p-value is the reference permutation test's, within
  the spread between reseeds the page states;
* no sentence about the Bayesian analysis, a chance or a probability gives a
  number;
* every journey step that reads the experiment comes after the pause, which
  expects ``paused``;
* the sentence on how often the case appears, word for word;
* the first block of the page and the journey's first step are
  ``./demo/quiet-local.sh``, before the plan is written and loaded;
* each check block is the same two lines, names every api moment of the key
  once with the plan the page writes, and its section says, and its journey
  step expects, "N of N assertions passed";
* every shell block of the page is run by exactly one journey step, and what
  the page quotes after "You will see" is something a step of that section
  checks;
* the journey's answers from the API and its screens hold the plan's numbers;
* no block traces its commands or prints its environment, and the quiet step's
  script keeps the app key it reseeds with;
* the prose says "traffic generator", never "simulat...", and none of the words
  and numbers the page may not use.

Reads files only; no stack, no network.
"""

from __future__ import annotations

import json
import math
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

import pytest
import yaml

from backend.tests.unit.ground_truth.library import LIBRARY_ROOT, journey, reference
from backend.tests.unit.scripts import shoplab_journey as shop

pytestmark = [pytest.mark.unit]

REPO_ROOT = Path(__file__).resolve().parents[4]
RUNNER_ROOT = REPO_ROOT / "tests" / "acceptance" / "docs"
if str(RUNNER_ROOT) not in sys.path:
    sys.path.insert(0, str(RUNNER_ROOT))

from docs_runner import commands, guide, loader

PAGE = "use-cases/one-page-checkout.md"
PAGE_PATH = REPO_ROOT / "docs" / PAGE
JOURNEY = RUNNER_ROOT / "journeys" / "one-page-checkout.yaml"
KEY_PATH = LIBRARY_ROOT / "journeys" / "one-page-checkout.toml"
QUIET_SCRIPT = REPO_ROOT / "demo" / "quiet-local.sh"
TITLE = "One-page checkout: CUPED narrows the interval on a small sample"
SCENARIO = shop.traffic._scenarios.SCENARIOS["checkout-returning"]
CHECKOUT = shop.traffic.CHECKOUT_KEY
CONTROL, TREATMENT = "standard", "one_page"
RESET_ANCHOR = "before-you-start"
QUIET = "./demo/quiet-local.sh"
#: Where the page writes the plan: outside the checkout.
PLAN_PATH = "/tmp/shoplab-checkout-plan.jsonl"
PLAN_BLOCK = (
    "python demo/shoplab/simulator/traffic.py --scenario {scenario} --seed {seed}"
    " --backfill-days {days} --plan-out " + PLAN_PATH
)
LOAD_BLOCK = "python backend/scripts/load_demo_history.py --plan " + PLAN_PATH
#: A check block, line by line; ``{moment}`` is the only part that differs.
CHECK_LINES = (
    'export CONTROLVAR_JOURNEY_TOKEN="$(curl -s -X POST localhost:8000/api/v1/auth/login'
    " -H 'content-type: application/json'"
    ' -d \'{"email":"admin@demo.com","password":"Demo1234!"}\''
    ' | jq -r .access_token)"',
    "python tests/ground_truth/journey_check.py"
    " tests/ground_truth/journeys/one-page-checkout.toml --moment {moment}"
    " --api-url http://localhost:8000 --profile full --plan " + PLAN_PATH,
)
MOMENT = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
#: The sentences on how often the case appears, word for word.
RARE = (
    "At seed 1, CUPED's interval on Purchase excludes 0 and the plain one crosses"
    " it. Both hold together in 16 of seeds 1-200; the values were chosen so seed"
    " 1 shows the case."
)
#: quiet-local.sh's key guards: an empty key stops it before the reset, a
#: changed one after the seed.
QUIET_GUARDS = (
    'SHOPLAB_API_KEY="$(cat demo/shoplab/.api_key)"',
    "export SHOPLAB_API_KEY",
    'test -n "$SHOPLAB_API_KEY" || exit 1',
    'test "$(cat demo/shoplab/.api_key)" = "$SHOPLAB_API_KEY" || exit 1',
)

#: A command word or option that traces a block or prints its environment.
TRACING = re.compile(
    r"(?<![\w./-])(?:echo|env|printenv|tee|set|xtrace)(?![\w.-])"
    r"|(?<![\w-])(?:--verbose|-[A-Za-z0-9]*v[A-Za-z0-9]*)(?![\w-])"
)
#: What the prose says instead of "traffic generator" (paths aside).
WORDING = re.compile(r"simulat", re.IGNORECASE)
#: Words the page may not use about this result, nor any probability of
#: being best.
VERDICT_WORDS = re.compile(
    r"\b(?:win|wins|winner|winning|won|ship|ships|shipped|shipping|affordable)\b"
    r"|P\(best|probability (?:to|of) be(?:ing)? best",
    re.IGNORECASE,
)
FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
#: How far Order value's permutation p-value moves between reseeds of ShopLab
#: (new metric and variant ids, so new draws), as the page says: its 1st to
#: 99th percentile over 2,000 reseeds at seed 1 is 0.016 to 0.040.
PERMUTATION_SPREAD = 0.01
#: A sentence about the Bayesian analysis, or about how likely an arm is to be
#: better: it gives no number.
BAYESIAN_WORDS = re.compile(r"bayesian|chance of|probability", re.IGNORECASE)
#: The steps that read the experiment, each after the pause.
READS_AFTER_PAUSE = ("check", "results", "overview", "cuped-tab", "devices", "note")


# ---------------------------------------------------------------------------
# Reading the page, the journey, the key and the plan
# ---------------------------------------------------------------------------
def _page_text() -> str:
    return PAGE_PATH.read_text(encoding="utf-8")


def _page() -> guide.Guide:
    return guide.parse(PAGE, _page_text())


def _flat() -> str:
    """The page's text on one line, its code spans' backticks dropped."""
    return guide.normalise_space(_page_text()).replace("`", "")


def _journey() -> Dict[str, Any]:
    return yaml.safe_load(JOURNEY.read_text(encoding="utf-8"))


def _step(step_id: str) -> Dict[str, Any]:
    (step,) = [s for s in _journey()["steps"] if s["id"] == step_id]
    return step


def _key() -> journey.Key:
    return journey.load(KEY_PATH)


@pytest.fixture(scope="module")
def plan_lines() -> List[str]:
    return shop.plan_text(SCENARIO).splitlines()


@pytest.fixture(scope="module")
def expected(plan_lines) -> Dict[str, Dict[str, Any]]:
    key = _key()
    return journey.expected(key, key.moment("frozen"), plan_lines)


@pytest.fixture(scope="module")
def records(plan_lines) -> List[Dict[str, Any]]:
    return [json.loads(line) for line in plan_lines if line.strip()]


def _check_moment(block: str) -> Optional[str]:
    """The moment a check block names, or None for any other block."""
    if "journey_check.py" not in block:
        return None
    found = re.search(r"--moment (\S+)", block)
    return found.group(1) if found else ""


def _step_sections(page: guide.Guide) -> List[str]:
    """The anchors of the reset section, of every numbered step and of the
    decision."""
    return (
        [RESET_ANCHOR] + [h.anchor for h in page.headings if h.level == 3] + ["decide"]
    )


def _without_fences(text: str) -> str:
    kept, inside = [], None
    for line in text.splitlines():
        fence = FENCE.match(line)
        if inside is None and fence:
            inside = fence.group(1)[0]
            continue
        if inside is not None:
            if fence and fence.group(1)[0] == inside:
                inside = None
            continue
        kept.append(line)
    return "\n".join(kept)


def _paragraphs(text: str) -> Iterator[str]:
    for paragraph in re.split(r"\n\s*\n", _without_fences(text)):
        joined = " ".join(line.strip() for line in paragraph.splitlines()).strip()
        if joined:
            yield joined


def _seen_quotes(section: str) -> List[str]:
    """The code spans of each sentence that begins "You will see"."""
    quotes: List[str] = []
    for paragraph in _paragraphs(section):
        spans: List[str] = []

        def hold(match: "re.Match[str]") -> str:
            # A span that ends with its own full stop ends the sentence too.
            spans.append(match.group(1))
            end = "." if match.group(1)[-1:] in (".", "!", "?") else ""
            return f"\x00{len(spans) - 1}\x00{end}"

        plain = re.sub(r"`([^`]*)`", hold, paragraph)
        for sentence in re.split(r"(?<=[.!?:])\s+", plain):
            if sentence.startswith("You will see"):
                quotes += [
                    spans[int(i)] for i in re.findall(r"\x00(\d+)\x00", sentence)
                ]
    return quotes


def _table(text: str, header: str) -> List[List[str]]:
    """The body rows of the table whose header row reads *header*, each cell
    stripped of its backticks."""
    lines = [line.strip() for line in _without_fences(text).splitlines()]

    def cells(line: str) -> List[str]:
        return [cell.strip().replace("`", "") for cell in line.strip("|").split("|")]

    for index, line in enumerate(lines):
        if line.startswith("|") and " | ".join(cells(line)) == header:
            rows = []
            for body in lines[index + 2 :]:
                if not body.startswith("|"):
                    break
                rows.append(cells(body))
            return rows
    raise AssertionError(f"the page has no table headed {header!r}")


def _prose(text: str) -> str:
    text = _without_fences(text)
    text = re.sub(r"`[^`]*`", " ", text)
    return re.sub(r"\]\([^)]*\)", "]", text)


# ---------------------------------------------------------------------------
# How the page writes a number
# ---------------------------------------------------------------------------
def _signed(value: float) -> str:
    """To 2 places with its sign, and a real minus sign, as the page writes a
    difference or an interval's end."""
    text = f"{abs(value):.2f}"
    return ("−" if value < 0 else "+") + text


def _points(share: float) -> str:
    return _signed(share * 100)


def _rate(share: float) -> str:
    return f"{share * 100:.2f}%"


def _share(share: float) -> str:
    """A planted share in percent, as the page writes it: 59.5%, 66%."""
    return f"{share * 100:.1f}".rstrip("0").rstrip(".") + "%"


def _counts(records: List[Dict[str, Any]]) -> Dict[str, Dict[str, Tuple[int, int]]]:
    """Device -> arm -> (users, buyers) of the checkout, from the plan."""
    assigned = {
        r["user"]: (r["variant"], r["context"]["device"])
        for r in records
        if r["kind"] == "assign" and r["exp"] == CHECKOUT
    }
    bought = {
        r["user"]
        for r in records
        if r["kind"] == "event" and r["exp"] == CHECKOUT and r["name"] == "purchase"
    }
    found: Dict[str, Dict[str, List[int]]] = {}
    for user, (arm, device) in assigned.items():
        cell = found.setdefault(device, {}).setdefault(arm, [0, 0])
        cell[0] += 1
        cell[1] += user in bought
    return {d: {a: tuple(c) for a, c in arms.items()} for d, arms in found.items()}


def _largest_order(records: List[Dict[str, Any]]) -> float:
    return max(
        r["value"] or 0.0
        for r in records
        if r["kind"] == "event" and r["exp"] == CHECKOUT and r["name"] == "purchase"
    )


# ---------------------------------------------------------------------------
# The title, the journey and the page's blocks
# ---------------------------------------------------------------------------
def test_the_title_is_the_use_case_s():
    assert _page_text().splitlines()[0] == f"# {TITLE}"


def test_the_journey_loads_and_runs_every_block_of_the_page_once():
    walked = loader.load(JOURNEY, loader.context_for(REPO_ROOT))
    assert walked.stack == "demo-local" and walked.profile == "full"
    assert walked.video is False
    blocks = commands.shell_blocks(_page_text())
    run = [step.do.run.command.strip("\n") for step in walked.steps if step.do.run]
    assert sorted(run) == sorted(blocks)
    assert len(set(run)) == len(run)


def test_the_traffic_is_stopped_first_then_the_plan_written_and_loaded():
    key = _key()
    plan = PLAN_BLOCK.format(
        scenario=key.planted.scenario, seed=key.planted.seed, days=key.planted.days
    )
    blocks = commands.shell_blocks(_page_text())
    assert blocks[:3] == [QUIET, plan, LOAD_BLOCK]
    assert commands.shell_blocks(_page().section(RESET_ANCHOR)) == [QUIET]
    steps = _journey()["steps"]
    run = [s["do"]["run"]["command"].strip("\n") for s in steps if "run" in s["do"]]
    assert run[:3] == [QUIET, plan, LOAD_BLOCK]
    assert steps[0]["do"]["run"]["command"].strip("\n") == QUIET
    assert not PLAN_PATH.startswith(str(REPO_ROOT)) and PLAN_PATH.startswith("/tmp/")


def test_each_check_block_is_the_two_line_form():
    blocks = [b for b in commands.shell_blocks(_page_text()) if _check_moment(b)]
    assert blocks
    for block in blocks:
        moment = _check_moment(block)
        assert MOMENT.fullmatch(moment), block
        expected = [line.replace("{moment}", moment) for line in CHECK_LINES]
        assert block.splitlines() == expected


def test_the_check_blocks_name_every_api_moment_of_the_key_once_in_order():
    named = [
        _check_moment(b)
        for b in commands.shell_blocks(_page_text())
        if _check_moment(b) is not None
    ]
    assert named == [m.name for m in _key().moments if m.source == "api"]


def test_each_check_says_and_expects_its_moment_s_rows():
    key, page = _key(), _page()
    expected = {
        step["do"]["run"]["command"].strip("\n"): step["expect"]
        for step in _journey()["steps"]
        if "run" in step["do"]
    }
    checked = 0
    for anchor in _step_sections(page):
        section = page.section(anchor)
        for block in commands.shell_blocks(section):
            moment = _check_moment(block)
            if moment is None:
                continue
            rows = len(key.moment(moment).rows)
            line = f"{rows} of {rows} assertions passed"
            assert line in guide.normalise_space(section), (anchor, line)
            assert expected[block] == {"exit": 0, "output": [line]}, anchor
            checked += 1
    assert checked == len([m for m in key.moments if m.source == "api"])


def test_what_the_page_says_you_will_see_is_checked_by_its_steps():
    page = _page()
    steps = _journey()["steps"]
    quoted = 0
    for anchor in _step_sections(page):
        checks: List[str] = []
        for step in (s for s in steps if s["doc"] == anchor):
            expect = step.get("expect") or {}
            checks += list(expect.get("output") or [])
            checks += [str(value) for value in (expect.get("json") or {}).values()]
            if expect.get("aria"):
                checks.append(expect["aria"])
        for quote in _seen_quotes(page.section(anchor)):
            assert any(quote in check for check in checks), (anchor, quote)
            quoted += 1
    assert quoted >= 8


# ---------------------------------------------------------------------------
# The page's numbers
# ---------------------------------------------------------------------------
def test_the_plan_and_load_lines_are_the_plan_s_counts(records):
    counts = Counter(r["kind"] for r in records)
    key = _key()
    text = _flat()
    assert (
        f"{counts['assign']} assignments and {counts['event']} events, scenario"
        f" {key.planted.scenario}, seed {key.planted.seed}, {key.planted.days} days"
        " from 2026-01-05"
    ) in text
    checkout = [r for r in records if r.get("exp") == CHECKOUT]
    assigned = sum(r["kind"] == "assign" for r in checkout)
    tagged = sum(r["kind"] == "event" for r in checkout)
    untagged = sum(r["kind"] == "event" and r["exp"] is None for r in records)
    # The loader writes an exposure for each assignment.
    assert (
        f"{assigned} assignments, {assigned + tagged} events (exposures included)"
    ) in text
    assert f"untagged history: {untagged} events" in text
    assert f"on {assigned} shoppers" in text


def test_the_design_table_is_the_key_s_and_the_scenario_s():
    key = _key()
    rows = {row[0]: row[1] for row in _table(_page_text(), "Setting | Value | Why")}
    arms = SCENARIO.allocations[CHECKOUT]
    assert [name for name, _ in arms] == [CONTROL, TREATMENT]
    split = "/".join(str(share) for _, share in arms)
    assert rows["Variants"] == (
        f"{CONTROL} (3 steps, the control) and {TREATMENT}, {split}"
    )
    level = round(key.experiment.confidence_level * 100)
    assert rows["Analysis"].startswith(f"{level}% confidence; ")
    (cuped_row,) = [r for r in key.moment("frozen").rows if r.kind == "cuped"]
    assert f"in the {cuped_row.fields['lookback_days']} days before" in rows["CUPED"]
    assert cuped_row.fields["metric"] == "Purchase"


def test_the_overview_table_is_the_key_s(expected):
    purchase, order = expected["frozen.purchase"], expected["frozen.order-value"]
    n_c, n_t = purchase["control_users"], purchase["treatment_users"]
    k_c, k_t = purchase["control_conversions"], purchase["treatment_conversions"]
    low, high = purchase["absolute_difference_ci"]
    relative = (k_t / n_t) / (k_c / n_c) - 1
    o_low, o_high = order["absolute_difference_ci"]
    plan = journey.plan_experiment(
        shop.plan_text(SCENARIO).splitlines(), CHECKOUT, expect={}
    )
    mean_c = math.fsum(plan.per_user(CONTROL, "purchase", "revenue")) / n_c
    mean_t = math.fsum(plan.per_user(TREATMENT, "purchase", "revenue")) / n_t
    header = "Metric | Variant | Users | Value | Change from the control, 95% interval"
    assert _table(_page_text(), header) == [
        ["Purchase", CONTROL, str(n_c), f"{_rate(k_c / n_c)}, {k_c} bought", ""],
        [
            "Purchase",
            TREATMENT,
            str(n_t),
            f"{_rate(k_t / n_t)}, {k_t} bought",
            f"{_points(purchase['absolute_difference'])} points"
            f" ({relative * 100:+.1f}%), {_points(low)} to {_points(high)} points",
        ],
        ["Order value", CONTROL, str(order["control_users"]), f"{mean_c:.2f}", ""],
        [
            "Order value",
            TREATMENT,
            str(order["treatment_users"]),
            f"{mean_t:.2f}",
            f"{_signed(order['absolute_difference'])}, {_signed(o_low)} to"
            f" {_signed(o_high)}",
        ],
    ]
    assert abs(mean_t - mean_c - order["absolute_difference"]) < 1e-9
    text = _flat()
    assert f"Purchase is not significant (p = {purchase['p_value']:.3f})" in text
    assert purchase["is_significant"] is False
    assert (
        f"+{purchase['absolute_difference'] * 100:.1f} points ({relative * 100:+.1f}%)"
        in text
    )
    assert f"from {_points(low)} to {_points(high)} points: it crosses 0" in text
    assert f"and p = {purchase['p_value']:.3f}." in text


def test_the_cuped_numbers_are_the_key_s(expected):
    row = expected["frozen.cuped"]
    assert row["is_significant"] is True and row["unavailable_reason"] is None
    text = _flat()
    assert (
        f"{TREATMENT} at {_rate(row['adjusted_treatment_mean'])} against {CONTROL} at"
        f" {_rate(row['adjusted_control_mean'])}, a change of"
        f" {_points(row['adjusted_effect'])} points with a 95% interval of"
        f" {_points(row['adjusted_ci_lower'])} to {_points(row['adjusted_ci_upper'])}"
        f" points, {row['variance_reduction_pct']:.1f}% variance reduction,"
        f" {row['covariate_coverage_pct']:.1f}% of users with history, and significant"
        f" (p = {row['corrected_p_value']:.3f})"
    ) in text
    assert (
        f"moves the change to {_points(row['adjusted_effect'])} points and the interval"
        f" to {_points(row['adjusted_ci_lower'])} to {_points(row['adjusted_ci_upper'])}:"
        f" it excludes 0, and p = {row['corrected_p_value']:.3f}."
    ) in text
    assert f"a third of the shoppers ({row['covariate_coverage_pct']:.1f}%)" in text


def test_about_10_percent_narrower_is_the_ratio_of_the_two_intervals_widths(
    expected,
):
    purchase, row = expected["frozen.purchase"], expected["frozen.cuped"]
    # The plain interval is Newcombe's on the plan's counts.
    plain = reference.newcombe_interval(
        purchase["control_users"],
        purchase["control_conversions"],
        purchase["treatment_users"],
        purchase["treatment_conversions"],
        0.95,
    )
    assert list(plain) == purchase["absolute_difference_ci"]
    plain_width = plain[1] - plain[0]
    cuped_width = row["adjusted_ci_upper"] - row["adjusted_ci_lower"]
    narrower = round(100 * (1 - cuped_width / plain_width))
    assert narrower == 10
    text = _flat()
    assert (
        f"The CUPED interval is about {narrower}% narrower:"
        f" {cuped_width * 100:.2f} points wide against {plain_width * 100:.2f}."
    ) in text
    # The page's own intervals give the same ratio.
    ends = re.findall(r"([−+]\d+\.\d\d) to ([−+]\d+\.\d\d)", text)

    def width(pair: Tuple[str, str]) -> float:
        low, high = (float(v.replace("−", "-")) for v in pair)
        return high - low

    plain_on_page = width((_points(plain[0]), _points(plain[1])))
    cuped_on_page = width(
        (_points(row["adjusted_ci_lower"]), _points(row["adjusted_ci_upper"]))
    )
    assert (_points(plain[0]), _points(plain[1])) in ends
    assert (
        _points(row["adjusted_ci_lower"]),
        _points(row["adjusted_ci_upper"]),
    ) in ends
    assert round(100 * (1 - cuped_on_page / plain_on_page)) == narrower
    # Not the variance reduction's square root, which gives another number.
    from_variance = round(
        100 * (1 - math.sqrt(1 - row["variance_reduction_pct"] / 100))
    )
    assert from_variance != narrower


def test_the_order_value_p_value_is_the_reference_permutation_test_s(expected):
    plan = journey.plan_experiment(
        shop.plan_text(SCENARIO).splitlines(), CHECKOUT, expect={}
    )
    control = plan.per_user(CONTROL, "purchase", "revenue")
    treatment = plan.per_user(TREATMENT, "purchase", "revenue")
    rng = reference.permutation_rng(1, SCENARIO.name, "Order value")
    p = reference.permutation_p(control, treatment, rng)
    text = _flat()
    quoted = re.findall(r"with a p-value of about (0\.\d{2,3})\b", text)
    assert len(quoted) == 2 and len(set(quoted)) == 1
    page_p = float(quoted[0])
    # The page says how far a reseed moves it; the reference test's value is
    # within that of the page's.
    (spread,) = re.findall(
        r"the p-value moves by up to about (0\.\d+) each time ShopLab is seeded again",
        text,
    )
    assert float(spread) == PERMUTATION_SPREAD
    assert abs(page_p - p) <= PERMUTATION_SPREAD
    assert p < 0.05 and page_p < 0.05
    interval = expected["frozen.order-value"]["absolute_difference_ci"]
    assert interval[0] < 0 < interval[1]


def test_the_largest_order_and_its_share_of_the_average(records, expected):
    largest = _largest_order(records)
    users = expected["frozen.order-value"]["treatment_users"]
    assert largest == SCENARIO.order_value_median * SCENARIO.whale_multiple
    text = _flat()
    assert f"One order of {largest:,.2f} is in {TREATMENT}" in text
    assert f"it alone adds {largest / users:.2f} to that arm's average" in text
    difference = expected["frozen.order-value"]["absolute_difference"]
    assert f"{TREATMENT} is {_signed(difference)} per shopper" in text
    assert largest / users > difference / 2  # "most of its difference"


def test_the_sample_ratio_and_the_breakdown_threshold(expected, records):
    purchase = expected["frozen.purchase"]
    srm = reference.srm_p(
        [purchase["control_users"], purchase["treatment_users"]],
        [share for _, share in SCENARIO.allocations[CHECKOUT]],
    )
    text = _flat()
    shown = f"{float(f'{srm:.2g}')}"
    assert (
        f"The check finds no mismatch at the p < 0.001 threshold (p = {shown})" in text
    )
    assert f"(p = {shown})." in _step("overview")["expect"]["aria"]
    segments = len(_counts(records))
    assert segments == 3
    assert (
        f"threshold of {0.05 / segments:.4f}, which is 0.05 divided by the three"
        in (text)
    )


def test_the_device_table_is_the_plan_s(records):
    counts = _counts(records)
    order = sorted(counts, key=lambda d: (-sum(u for u, _ in counts[d].values()), d))
    rows = _table(_page_text(), f"Device | {CONTROL} bought | {TREATMENT} bought")
    assert rows == [
        [
            device,
            f"{counts[device][CONTROL][1]} of {counts[device][CONTROL][0]}",
            f"{counts[device][TREATMENT][1]} of {counts[device][TREATMENT][0]}",
        ]
        for device in order
    ]
    # The journey's read of the breakdown holds the same counts.
    wanted = _step("devices")["expect"]["json"]
    for index, device in enumerate(order):
        prefix = f"breakdown.segments.{index}"
        assert wanted[f"{prefix}.segment_value"] == device
        for arm_index, arm in enumerate((CONTROL, TREATMENT)):
            users, buyers = counts[device][arm]
            assert wanted[f"{prefix}.variants.{arm_index}.sample_size"] == users
            assert wanted[f"{prefix}.variants.{arm_index}.conversions"] == buyers


def test_the_recommendation_and_its_floor():
    from backend.scripts import seed_shoplab

    (spec,) = [s for s in seed_shoplab.EXPERIMENTS if s["key"] == CHECKOUT]
    (purchase,) = [m for m in spec["metrics"] if m["is_primary"]]
    assert purchase["name"] == "Purchase"
    floor = purchase["minimum_sample_size"]
    text = _flat()
    assert (
        f"Purchase needs {floor:,} users in each arm, and each arm has under 300"
        in (text)
    )
    assert f"each arm is far below the {floor:,} users Purchase needs" in text
    users = 516
    reason = (
        f"No statistically significant difference on Purchase yet ({users} users"
        " assigned)."
    )
    assert reason in text
    results = _step("results")["expect"]["json"]
    assert results["summary.recommendation_reason"] == reason
    assert results["summary.total_users"] == users
    assert results["summary.recommendation"] == "CONTINUE_TESTING"
    assert "Continue Testing" in text
    note = _step("note")["do"]["api"]["body"]["notes"]
    assert f"{floor:,} users Purchase needs" in note


def test_the_planted_table_is_the_scenario_s():
    rates = SCENARIO.arm_rates[CHECKOUT]
    history = SCENARIO.returning_history
    low, high = SCENARIO.history_window
    weights = [round(w * 100) for w in SCENARIO.history_orders]
    rows = {
        row[0]: row[1]
        for row in _table(_page_text(), "What the scenario plants | Value")
    }
    assert rows == {
        "Shoppers who begin checkout and buy": (
            f"{CONTROL} {_share(rates[CONTROL])}, {TREATMENT} {_share(rates[TREATMENT])}"
        ),
        f"Returning shoppers with purchases {low:g} to {high:g} days before they"
        " begin checkout": (
            f"{_share(history[CONTROL][0])} of those who buy now and"
            f" {_share(history[CONTROL][1])} of those who do not ({CONTROL});"
            f" {_share(history[TREATMENT][0])} and {_share(history[TREATMENT][1])}"
            f" ({TREATMENT})"
        ),
        "Those purchases": (
            f"1, 2 or 3 of them, weighted {weights[0]}%, {weights[1]}% and"
            f" {weights[2]}%"
        ),
        "Orders": (
            f"{SCENARIO.order_value_median:g} at the median; one order in"
            f" {round(1 / SCENARIO.whale_share)} is worth"
            f" {SCENARIO.whale_multiple:g} times that"
        ),
    }
    assert len(weights) == 3
    text = _flat()
    assert (
        f"brings {SCENARIO.history_visitors:,} visitors over {SCENARIO.history_days}"
        " days" in text
    )
    assert f"global holdout, {SCENARIO.holdout_percentage:g}% of users" in text


def test_how_often_the_case_appears_is_said_word_for_word():
    assert RARE in _flat()


# ---------------------------------------------------------------------------
# The journey's screens hold the plan's numbers
# ---------------------------------------------------------------------------
def test_the_screens_hold_the_key_s_numbers(expected):
    purchase, row = expected["frozen.purchase"], expected["frozen.cuped"]
    overview = _step("overview")["expect"]["aria"]
    for share in (
        purchase["control_conversions"] / purchase["control_users"],
        purchase["treatment_conversions"] / purchase["treatment_users"],
    ):
        assert _rate(share).replace(".", r"\.") in overview
    cuped = _step("cuped-tab")["expect"]["aria"]
    for value in (
        _rate(row["adjusted_treatment_mean"]),
        _rate(row["adjusted_control_mean"]),
        f"{_points(row['adjusted_effect'])} percentage points",
        f"{_points(row['adjusted_ci_lower'])} to {_points(row['adjusted_ci_upper'])}",
        f"{_points(row['unadjusted_effect'])} percentage points",
        f"{row['variance_reduction_pct']:.1f}%",
        f"{row['covariate_coverage_pct']:.1f}%",
    ):
        assert re.escape(value).replace("\\ ", " ") in cuped, value
    assert f"{row['treatment_sample_size']} \\/ {row['control_sample_size']}" in cuped
    # The badge is a status, never part of the row's name: the row's cell.
    lines = [line.strip() for line in cuped.splitlines()]
    (at,) = [
        i
        for i, line in enumerate(lines)
        if line.startswith("- row /") and "percentage points" in line
    ]
    badge = "Significant" if row["is_significant"] else "Not Significant"
    assert lines[at + 1 : at + 3] == [
        "- cell:",
        f"- status: {badge} (corrected p={row['corrected_p_value']:.3f})",
    ]


#: The page's Order value with CUPED: adjusted as a mean per user.
ORDER_VALUE_CUPED = re.compile(
    r"Order value is adjusted too, as a mean per user: a change of (?P<change>[+−]\d+\.\d\d)"
    r" per user with a 95% interval of (?P<lower>[+−]\d+\.\d\d) to (?P<upper>[+−]\d+\.\d\d),"
    r" (?P<reduction>\d+\.\d)% variance reduction, and not significant \(p = (?P<p>0\.\d{3})\)\."
)


def test_the_cuped_tab_s_order_value_row_is_the_page_s():
    """Order value with CUPED, as the page gives it, is the CUPED tab's Order
    value row, which the walk reads on screen: a change and interval per
    user and the variance reduction in the row's name, and "not significant"
    at the corrected p in its badge (a status, so never part of the name)."""
    found = ORDER_VALUE_CUPED.search(_flat())
    assert found, "the page does not give Order value with CUPED"
    lines = [line.strip() for line in _step("cuped-tab")["expect"]["aria"].splitlines()]
    (at,) = [
        i
        for i, line in enumerate(lines)
        if line.startswith("- row /") and "per user" in line
    ]
    row = lines[at]
    for value in (
        f"{found['change']} per user",
        f"{found['lower']} to {found['upper']}",
        f" {found['reduction']}% ",
    ):
        assert re.escape(value).replace("\\ ", " ") in row, value
    assert lines[at + 1 : at + 3] == [
        "- cell:",
        f"- status: Not Significant (corrected p={found['p']})",
    ]


# ---------------------------------------------------------------------------
# What the blocks run and print
# ---------------------------------------------------------------------------
def test_no_block_traces_its_commands_or_prints_its_environment():
    for sample in ("set -x", "echo $X", "env", "printenv", "a | tee b", "curl -sv x"):
        assert TRACING.search(sample), sample
    for sample in ("--plan", ".env.local", "venv/bin", "-qF", "--plan-out"):
        assert not TRACING.search(sample), sample
    for block in commands.shell_blocks(_page_text()):
        assert not TRACING.search(block), block


def test_the_quiet_step_keeps_the_app_key_it_reseeds_with():
    lines = [
        line.strip() for line in QUIET_SCRIPT.read_text(encoding="utf-8").splitlines()
    ]
    for line in QUIET_GUARDS:
        assert lines.count(line) == 1, line
    positions = [lines.index(line) for line in QUIET_GUARDS]
    reset = next(
        i for i, line in enumerate(lines) if line.endswith("seed_shoplab.py --reset")
    )
    reseed = next(
        i
        for i, line in enumerate(lines)
        if line.endswith("seed_shoplab.py --no-history")
    )
    assert positions[0] < positions[1] < positions[2] < reset < reseed < positions[3]


# ---------------------------------------------------------------------------
# Wording
# ---------------------------------------------------------------------------
def test_the_prose_says_traffic_generator_and_never_simulat():
    # The control's word is put together here, so no line of this file has it.
    assert WORDING.search(_prose("The " + "simul" + "ated shoppers"))
    assert not WORDING.search(_prose("`demo/shoplab/simulator/traffic.py`"))
    page = _page_text()
    assert not WORDING.search(_prose(page))
    assert "traffic generator" in _prose(page)


def test_the_page_uses_none_of_the_words_or_numbers_it_may_not():
    for sample in ("a clear win", "Ship it", "affordable", "P(best) 0.961"):
        assert VERDICT_WORDS.search(sample), sample
    for sample in ("window", "relationship", "winsorization", "shopper"):
        assert not VERDICT_WORDS.search(sample), sample
    page = _page_text()
    assert not VERDICT_WORDS.search(page), VERDICT_WORDS.search(page)
    for number in ("21%", "11%", "20.8% narrower"):
        assert number not in page, number
    # "small" says how many shoppers there are, never how large the lift is.
    assert page.lower().count("small") == page.lower().count("small sample") + 1
    assert "so it is small," in guide.normalise_space(page)


def _numbered_bayesian_sentences(text: str) -> List[str]:
    """The prose sentences that name the Bayesian analysis, a chance or a
    probability and hold a digit."""
    found = []
    for paragraph in _paragraphs(_prose(text)):
        for sentence in re.split(r"(?<=[.!?])\s+", paragraph):
            if BAYESIAN_WORDS.search(sentence) and re.search(r"\d", sentence):
                found.append(sentence)
    return found


def test_no_sentence_about_the_bayesian_analysis_gives_a_number():
    control = (
        "The Bayesian analysis reads the same data. It gives one_page a 96% chance"
        " of being better."
    )
    assert _numbered_bayesian_sentences(control) == [
        "It gives one_page a 96% chance of being better."
    ]
    assert _numbered_bayesian_sentences(_page_text()) == []
    assert "Bayesian" in _page_text()


# ---------------------------------------------------------------------------
# Every read comes after the pause
# ---------------------------------------------------------------------------
def test_every_read_of_the_experiment_comes_after_the_pause():
    """The answer key holds no status: the journey's order is what makes each
    read one of the paused, frozen state."""
    ids = [step["id"] for step in _journey()["steps"]]
    pause = ids.index("pause")
    assert ids.index("find") < pause
    for step_id in READS_AFTER_PAUSE:
        assert ids.index(step_id) > pause, step_id
    step = _step("pause")
    assert step["do"]["api"]["method"] == "POST"
    assert step["do"]["api"]["path"] == "/api/v1/experiments/{{checkout-id}}/pause"
    assert step["expect"]["status"] == 200
    assert step["expect"]["json"]["status"] == "paused"
