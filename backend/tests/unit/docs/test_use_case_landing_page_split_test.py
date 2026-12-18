"""The landing page split test use case, its journey and its answer key agree.

``docs/use-cases/landing-page-split-test.md`` is walked by one journey
(``tests/acceptance/docs/journeys/landing-page-split-test.yaml``), whose check
block runs ``tests/ground_truth/journey_check.py`` against the answer key
(``tests/ground_truth/journeys/landing-page-split-test.toml``) with the history
plan the page writes. ``doc_claims`` only checks that a cited target exists,
so a number changed on the page alone would pass it; this file holds the page
to the key, to the plan, to the scenario and to the journey:

* the title is the use case's own;
* the create block's body is the scenario's experiment: its key, its variants
  and their split, the metric's event, and the two pages on ShopLab's origin;
* the list block makes the key's list (its name and its event), and the pause
  block finds the experiment by the key's fragment and key;
* every number the page gives is what the key computes from the seed-1 plan,
  what the plan or the scenario holds, or what the product shows for them;
* the sentence "The whole test passes its sample ratio check.", and the one on
  how often the case appears, word for word;
* the first block of the page and the journey's first step are
  ``./demo/quiet-local.sh``, before anything is created or loaded;
* each check block is the same two lines, names every api moment of the key
  once with the plan the page writes, and its section says, and its journey
  step expects, "N of N assertions passed";
* every shell block of the page is run by exactly one journey step, and what
  the page quotes after "You will see" is something a step of that section
  checks;
* every read of the experiment comes after the pause, and no step visits the
  landing page;
* no block traces its commands or prints its environment, the token goes only
  into its header, and the quiet step's script keeps the app key it reseeds
  with;
* the prose says "traffic generator", never "simulat...", none of the words
  the page may not use about this test, no Bayesian number, and never the
  all-users warning's heading.

Reads files only; no stack, no network.
"""

from __future__ import annotations

import json
import math
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

import pytest
import yaml

from backend.tests.unit.ground_truth.library import LIBRARY_ROOT, journey
from backend.tests.unit.scripts import shoplab_journey as shop
from backend.tests.unit.scripts import test_shoplab_landing_plan as landing

pytestmark = [pytest.mark.unit]

REPO_ROOT = Path(__file__).resolve().parents[4]
RUNNER_ROOT = REPO_ROOT / "tests" / "acceptance" / "docs"
if str(RUNNER_ROOT) not in sys.path:
    sys.path.insert(0, str(RUNNER_ROOT))

from docs_runner import commands, guide, loader

PAGE = "use-cases/landing-page-split-test.md"
PAGE_PATH = REPO_ROOT / "docs" / PAGE
JOURNEY = RUNNER_ROOT / "journeys" / "landing-page-split-test.yaml"
KEY_PATH = LIBRARY_ROOT / "journeys" / "landing-page-split-test.toml"
QUIET_SCRIPT = REPO_ROOT / "demo" / "quiet-local.sh"
SAVED_SEGMENT = (
    REPO_ROOT / "frontend/src/components/results/ResultsDashboard/SavedSegment.tsx"
)
TITLE = (
    "Landing page split test: a newsletter list made after launch biases the comparison"
)
SCENARIO = shop.traffic._scenarios.SCENARIOS["landing-newsletter"]
CONTROL, TREATMENT = "control", "redesign"
SHOPLAB = "http://localhost:3200"
PAGES = {CONTROL: "/promo", TREATMENT: "/promo-b"}
RESET_ANCHOR = "before-you-start"
QUIET = "./demo/quiet-local.sh"
#: Where the page writes the plan: outside the checkout.
PLAN_PATH = "/tmp/shoplab-landing-plan.jsonl"
PLAN_BLOCK = (
    "python demo/shoplab/simulator/traffic.py --scenario {scenario} --seed {seed}"
    " --backfill-days {days} --plan-out " + PLAN_PATH
)
LOAD_BLOCK = "python backend/scripts/load_demo_history.py --plan " + PLAN_PATH
SIGN_IN = (
    "curl -s -X POST localhost:8000/api/v1/auth/login"
    " -H 'content-type: application/json'"
    ' -d \'{"email":"admin@demo.com","password":"Demo1234!"}\''
    " | jq -r .access_token"
)
#: A check block, line by line; ``{moment}`` is the only part that differs.
CHECK_LINES = (
    f'export CONTROLVAR_JOURNEY_TOKEN="$({SIGN_IN})"',
    "python tests/ground_truth/journey_check.py"
    " tests/ground_truth/journeys/landing-page-split-test.toml --moment {moment}"
    " --api-url http://localhost:8000 --profile full --plan " + PLAN_PATH,
)
#: The first line of every other block that talks to the API.
TOKEN_LINE = f'TOKEN="$({SIGN_IN})"'
MOMENT = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
WHOLE = "The whole test passes its sample ratio check."
#: How often the case appears, word for word, from the scenario's pinned count.
RARE = (
    "At seed 1, the sample ratio check passes for all users and fails inside the"
    " newsletter list. Both hold, with at least {floor:,} visitors in each arm, in"
    " {count} of seeds 1-200; seed 1 is the lowest."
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
#: Words the page may not use about this test, nor any probability of being
#: best.
NEVER = re.compile(
    r"\b(?:broken|dropped|lost)\b|P\(best|probability (?:to|of) be(?:ing)? best",
    re.IGNORECASE,
)
#: The heading the dashboard gives a mismatch for all users under a saved
#: segment; this test's all users pass, so the page never shows it.
ALL_USERS_HEADING = "For all users, the traffic split does not match the allocation."
FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
#: A sentence about the Bayesian analysis, or about how likely an arm is to be
#: better: it gives no number.
BAYESIAN_WORDS = re.compile(r"bayesian|chance of|probability", re.IGNORECASE)
#: The steps that read the experiment, each after the pause.
READS_AFTER_PAUSE = (
    "find",
    "check",
    "results",
    "sign-in-page",
    "overview",
    "picker",
    "segment",
)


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


def _row(kind: str) -> journey.Row:
    (row,) = [r for r in _key().moment("frozen").rows if r.kind == kind]
    return row


def _block(anchor: str) -> str:
    (block,) = commands.shell_blocks(_page().section(anchor))
    return block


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
# How the page and the dashboard write a number
# ---------------------------------------------------------------------------
def _signed(value: float) -> str:
    """To 2 places with its sign, and a real minus sign."""
    text = f"{abs(value):.2f}"
    return ("−" if value < 0 else "+") + text


def _points(share: float) -> str:
    return _signed(share * 100)


def _rate(share: float) -> str:
    return f"{share * 100:.2f}%"


def _srm_p(p: float) -> str:
    """As the dashboard's notice gives it: two significant figures."""
    return f"p = {float(f'{p:.2g}')}"


def _expected_count(users: int) -> int:
    """Half the members, rounded as the dashboard rounds it (half up)."""
    return math.floor(users / 2 + 0.5)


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


def test_the_traffic_is_stopped_first_then_the_test_made_and_the_plan_loaded():
    key = _key()
    plan = PLAN_BLOCK.format(
        scenario=key.planted.scenario, seed=key.planted.seed, days=key.planted.days
    )
    blocks = commands.shell_blocks(_page_text())
    assert blocks[0] == QUIET
    assert blocks[2:4] == [plan, LOAD_BLOCK]
    assert commands.shell_blocks(_page().section(RESET_ANCHOR)) == [QUIET]
    steps = _journey()["steps"]
    run = [s["do"]["run"]["command"].strip("\n") for s in steps if "run" in s["do"]]
    assert run[0] == QUIET and run[2:4] == [plan, LOAD_BLOCK]
    assert [s["id"] for s in steps][:6] == [
        "quiet",
        "create",
        "plan",
        "load",
        "list",
        "pause",
    ]
    assert not PLAN_PATH.startswith(str(REPO_ROOT)) and PLAN_PATH.startswith("/tmp/")


def test_the_create_block_is_the_scenario_s_experiment():
    block = _block("create")
    lines = block.splitlines()
    assert lines[0] == TOKEN_LINE
    (body,) = re.findall(r"-d '(\{\"name\": .*?\})'", block)
    created = json.loads(body)
    key = _key()
    assert created["key"] == key.experiment.key == SCENARIO.experiment
    assert key.experiment.search in created["name"]
    assert created["experiment_type"] == "split_url"
    arms = [(v["name"], v["traffic_allocation"]) for v in created["variants"]]
    assert arms == [tuple(a) for a in SCENARIO.allocations]
    assert [v["is_control"] for v in created["variants"]] == [True, False]
    urls = [
        (v["name"], v["url"], v["traffic_allocation"])
        for v in created["split_url_config"]["variants"]
    ]
    assert urls == [
        (name, SHOPLAB + PAGES[name], share) for name, share in SCENARIO.allocations
    ]
    (metric,) = created["metrics"]
    signup = _row("results")
    assert (metric["name"], metric["event_name"], metric["metric_type"]) == (
        signup.fields["metric"],
        SCENARIO.metric,
        signup.fields["metric_type"],
    )
    assert metric["is_primary"] is True
    assert signup.fields["event"] == SCENARIO.metric
    assert [_row(k).fields["allocation"] for k in ("srm", "segment")] == [
        [share for _, share in SCENARIO.allocations]
    ] * 2
    assert lines[-1].endswith("| jq -r '.key + \" \" + .status'")


def test_the_list_block_makes_the_key_s_list():
    block, row = _block("list"), _row("segment")
    assert block.splitlines()[0] == TOKEN_LINE
    created = json.dumps({"name": row.fields["segment"], "kind": "id_list"})
    assert f"-d '{created}'" in block
    event = row.fields["members_event"]
    assert event == SCENARIO.metric
    assert (
        f'select(.kind == "event" and .name == "{event}") | .user] | unique)}}\''
        f" {PLAN_PATH}"
    ) in block
    assert block.count("localhost:8000/api/v1/segments") == 2


def test_the_pause_block_finds_the_key_s_experiment_by_its_fragment():
    block, key = _block("pause"), _key()
    assert block.splitlines()[0] == TOKEN_LINE
    fragment = key.experiment.search.replace(" ", "%20")
    assert f"localhost:8000/api/v1/experiments/?search={fragment}'" in block
    assert f'select(.key == "{key.experiment.key}")' in block
    assert _step("find")["do"]["api"]["path"].endswith(f"?search={fragment}")
    assert '/pause" -H "Authorization: Bearer $TOKEN"' in block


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
    assert quoted >= 14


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
    ours = [r for r in records if r.get("exp") == key.experiment.key]
    assigned = sum(r["kind"] == "assign" for r in ours)
    tagged = sum(r["kind"] == "event" for r in ours)
    untagged = sum(r["kind"] == "event" and r["exp"] is None for r in records)
    # The loader writes an exposure for each assignment.
    assert (
        f"{assigned} assignments, {assigned + tagged} events (exposures included)"
    ) in text
    assert f"untagged history: {untagged} events" in text
    assert f"as a split URL test on {assigned:,} visitors" in text
    signers = len({r["user"] for r in ours if r["kind"] == "event"})
    assert (
        f'{{"added":{signers},"already_members":0,"member_count":{signers}}}'
    ) in text


def test_the_design_table_is_the_key_s_and_the_scenario_s():
    key = _key()
    rows = {row[0]: row[1] for row in _table(_page_text(), "Setting | Value | Why")}
    split = "/".join(str(share) for _, share in SCENARIO.allocations)
    assert rows["Type"] == (
        f"Split URL: {CONTROL} at {PAGES[CONTROL]}, {TREATMENT} at {PAGES[TREATMENT]}"
    )
    assert rows["Variants"] == (
        f"{CONTROL} (the offer first) and {TREATMENT} (the signup box first), {split}"
    )
    assert rows["Primary metric"] == (
        f"{_row('results').fields['metric']}: the share of visitors who subscribe"
        f" ({SCENARIO.metric})"
    )
    level = round(key.experiment.confidence_level * 100)
    assert rows["Analysis"].startswith(f"{level}% confidence; Fisher's exact test")
    assert rows["Length"] == f"{SCENARIO.history_days} days"


def test_the_overview_and_the_decision_are_the_key_s(expected):
    signup = expected["frozen.signup"]
    n_c, n_t = signup["control_users"], signup["treatment_users"]
    k_c, k_t = signup["control_conversions"], signup["treatment_conversions"]
    low, high = signup["absolute_difference_ci"]
    relative = (k_t / n_t) / (k_c / n_c) - 1
    header = "Variant | Visitors | Signed up | Change from the control, 95% interval"
    change = (
        f"{_points(signup['absolute_difference'])} points ({relative * 100:+.1f}%),"
        f" {_points(low)} to {_points(high)} points"
    )
    assert _table(_page_text(), header) == [
        [CONTROL, f"{n_c:,}", f"{_rate(k_c / n_c)}, {k_c}", ""],
        [TREATMENT, f"{n_t:,}", f"{_rate(k_t / n_t)}, {k_t}", change],
    ]
    assert signup["is_significant"] is True and signup["p_value"] < 0.001
    text = _flat()
    assert (
        f"{TREATMENT} signs up {_rate(k_t / n_t)} of its visitors against"
        f" {_rate(k_c / n_c)} for {CONTROL}: {_points(signup['absolute_difference'])}"
        f" points ({relative * 100:+.1f}%), with a 95% interval of {_points(low)} to"
        f" {_points(high)} points, and p < 0.001."
    ) in text
    reason = (
        f"{TREATMENT} shows {relative * 100:.1f}% improvement on"
        f" {_row('results').fields['metric']} (p=0.0000)."
    )
    assert text.count(reason) == 2
    results = _step("results")["expect"]["json"]
    assert results["summary.recommendation_reason"] == reason
    assert results["summary.recommendation"] == "SHIP_VARIANT"
    assert text.count("Ship Variant ✓") == 2
    assert (
        results["summary.total_users"],
        results["metrics.0.variants.0.sample_size"],
        results["metrics.0.variants.0.conversions"],
        results["metrics.0.variants.1.sample_size"],
        results["metrics.0.variants.1.conversions"],
    ) == (n_c + n_t, n_c, k_c, n_t, k_t)


def test_the_sample_ratio_checks_are_the_key_s(expected):
    split, listed = expected["frozen.split"], expected["frozen.subscribers"]
    text = _flat()
    assert WHOLE in text
    assert split["warning"] is False
    assert (
        f"{split['control_observed']:,} and {split['treatment_observed']:,} visitors"
        f" against 50/50 give {_srm_p(split['p_value'])}, so the comparison can be"
        " read."
    ) in text
    passed = (
        "Sample ratio check passed: the traffic split matches the allocation"
        f" ({_srm_p(split['p_value'])})."
    )
    for_all = (
        "Sample ratio check for all users passed: the traffic split matches the"
        f" allocation ({_srm_p(split['p_value'])})."
    )
    assert passed in text and for_all in text
    assert listed["warning"] is True and listed["p_value"] < 0.001
    assert listed["experiment_srm_warning"] is False
    members = listed["control_observed"] + listed["treatment_observed"]
    half = _expected_count(members)
    assert members == listed["member_count"]
    assert (
        f"{listed['control_observed']} {CONTROL} and {listed['treatment_observed']}"
        f" {TREATMENT} subscribers, where a 50/50 split expects about {half} of each,"
        " p < 0.001."
    ) in text
    name = _row("segment").fields["segment"]
    for arm in (CONTROL, TREATMENT):
        count = listed[f"{'control' if arm == CONTROL else 'treatment'}_observed"]
        assert f"{arm}: {count} users (expected {half})" in text
    assert f"Inside {name}, the traffic split does not match the allocation." in text
    assert f"Exploratory: {name} only" in text


def test_the_planted_table_and_the_seed_1_counts_are_the_scenario_s(expected):
    rows = {
        row[0]: row[1]
        for row in _table(_page_text(), "What the scenario plants | Value")
    }
    shares = dict(SCENARIO.allocations)
    rates = dict(SCENARIO.arm_rates)
    low, high = SCENARIO.visit_seconds
    assert rows == {
        "Split": f"{CONTROL} {shares[CONTROL]}%, {TREATMENT} {shares[TREATMENT]}%",
        "Visitors who sign up for the newsletter": (
            f"{CONTROL} {rates[CONTROL] * 100:g}%, {TREATMENT}"
            f" {rates[TREATMENT] * 100:g}%"
        ),
        "When they sign up": (
            f"as the visit ends, {low} to {high} seconds after they arrive"
        ),
    }
    text = _flat()
    assert (
        f"brings about {SCENARIO.history_visitors:,} visitors over"
        f" {SCENARIO.history_days} days" in text
    )
    assert f"global holdout, {SCENARIO.holdout_percentage:g}% of users" in text
    split = expected["frozen.split"]
    assigned = split["control_observed"] + split["treatment_observed"]
    assert landing.ARRIVALS_SEED_1 - landing.HELD_OUT_SEED_1 == assigned
    assert (
        f"At seed 1, {landing.ARRIVALS_SEED_1:,} visitors arrive,"
        f" {landing.HELD_OUT_SEED_1} of them are held out, and {assigned:,} are"
        " assigned."
    ) in text


def test_how_often_the_case_appears_is_said_word_for_word():
    assert landing.ALL_THREE == 199 and landing.FLOOR == 2000
    assert RARE.format(floor=landing.FLOOR, count=landing.ALL_THREE) in _flat()


# ---------------------------------------------------------------------------
# The journey's screens hold the plan's numbers
# ---------------------------------------------------------------------------
def test_the_screens_hold_the_key_s_numbers(expected):
    signup, listed = expected["frozen.signup"], expected["frozen.subscribers"]
    overview = _step("overview")["expect"]["aria"]
    for arm, users, converted in (
        (CONTROL, signup["control_users"], signup["control_conversions"]),
        (TREATMENT, signup["treatment_users"], signup["treatment_conversions"]),
    ):
        count = f"{users:,}".replace(",", ",?")
        assert f"{count} {_rate(converted / users)}".replace(".", r"\.") in overview
    total = f"{signup['control_users'] + signup['treatment_users']:,}"
    assert f"- paragraph: /{total.replace(',', ',?')}/" in overview
    segment = _step("segment")["expect"]["aria"]
    half = _expected_count(listed["member_count"])
    for arm, count in (
        (CONTROL, listed["control_observed"]),
        (TREATMENT, listed["treatment_observed"]),
    ):
        assert f'- listitem: "{arm}: {count} users (expected {half})"' in segment
    name = _row("segment").fields["segment"]
    assert f'- option "{name}" [selected]' in segment
    assert _step("segment")["do"]["select"] == {
        "label": "Show results for",
        "option": name,
    }


def _aria_problems(node: Any, where: str) -> List[str]:
    """Each mapping key of a parsed aria block that YAML split at a ": "
    inside a quoted name (its key holds an odd number of double quotes), and
    each mapping that is not one node."""
    found: List[str] = []
    if isinstance(node, list):
        for index, item in enumerate(node):
            found += _aria_problems(item, f"{where}[{index}]")
    elif isinstance(node, dict):
        if len(node) != 1:
            found.append(f"{where}: {len(node)} keys")
        for key, value in node.items():
            if not isinstance(key, str) or key.count('"') % 2:
                found.append(f"{where}: {key!r}")
            found += _aria_problems(value, f"{where}.{key}")
    return found


def test_every_aria_line_is_one_node():
    """A name holding ": " is quoted whole, or YAML reads the line as a
    mapping from half the name to the rest."""
    split = yaml.safe_load('- heading "ShopLab: Landing page" [level=2]\n')
    assert _aria_problems(split, "control") == ["control[0]: 'heading \"ShopLab'"]
    blocks = [s["expect"]["aria"] for s in _journey()["steps"] if "aria" in s["expect"]]
    assert len(blocks) == 6
    for index, aria in enumerate(blocks):
        assert _aria_problems(yaml.safe_load(aria), f"aria {index}") == []


def test_the_all_users_heading_is_the_dashboard_s_and_never_on_the_page():
    source = SAVED_SEGMENT.read_text(encoding="utf-8")
    assert f"heading: '{ALL_USERS_HEADING}'" in source
    assert ALL_USERS_HEADING not in _page_text()
    assert ALL_USERS_HEADING not in JOURNEY.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# What the blocks run and print
# ---------------------------------------------------------------------------
def test_no_block_traces_its_commands_or_prints_its_environment():
    for sample in ("set -x", "echo $X", "env", "printenv", "a | tee b", "curl -sv x"):
        assert TRACING.search(sample), sample
    for sample in ("--plan", ".env.local", "select(.kind)", "-qF", "--plan-out"):
        assert not TRACING.search(sample), sample
    for block in commands.shell_blocks(_page_text()):
        assert not TRACING.search(block), block


def test_the_token_goes_only_into_its_header():
    """Each block that talks to the API signs in on its first line and sends
    the token only as ``Authorization: Bearer``; the checker's goes only into
    its own variable."""
    header = '-H "Authorization: Bearer $TOKEN"'
    signed_in = 0
    for block in commands.shell_blocks(_page_text()):
        lines = block.splitlines()
        if "$TOKEN" in block:
            signed_in += 1
            assert lines[0] == TOKEN_LINE, block
            rest = "\n".join(lines[1:])
            assert rest.count("$TOKEN") == rest.count(header) > 0, block
            assert "TOKEN" not in rest.replace(header, ""), block
        if "CONTROLVAR_JOURNEY_TOKEN" in block:
            assert block.count("CONTROLVAR_JOURNEY_TOKEN") == 1
            assert lines[0].startswith("export CONTROLVAR_JOURNEY_TOKEN=")
    # The create, list and pause blocks.
    assert signed_in == 3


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
    assert WORDING.search(_prose("The " + "simul" + "ated visitors"))
    assert not WORDING.search(_prose("`demo/shoplab/simulator/traffic.py`"))
    page = _page_text()
    assert not WORDING.search(_prose(page))
    assert "traffic generator" in _prose(page)


def test_the_page_uses_none_of_the_words_it_may_not():
    for sample in ("the split is broken", "visitors dropped", "Lost", "P(best) 0.9"):
        assert NEVER.search(sample), sample
    for sample in ("brokenness", "drop-down", "lose", "closest"):
        assert not NEVER.search(sample), sample
    page = _page_text()
    assert not NEVER.search(page), NEVER.search(page)


def _numbered_bayesian_sentences(text: str) -> List[str]:
    """The prose sentences that name the Bayesian analysis, a chance or a
    probability and hold a digit."""
    found = []
    for paragraph in _paragraphs(_prose(text)):
        for sentence in re.split(r"(?<=[.!?])\s+", paragraph):
            if BAYESIAN_WORDS.search(sentence) and re.search(r"\d", sentence):
                found.append(sentence)
    return found


def test_no_sentence_gives_a_bayesian_number():
    control = "The Bayesian analysis gives redesign a 99% chance of being better."
    assert _numbered_bayesian_sentences(control) == [control]
    assert _numbered_bayesian_sentences(_page_text()) == []


# ---------------------------------------------------------------------------
# Every read comes after the pause; nothing visits the landing page
# ---------------------------------------------------------------------------
def test_every_read_of_the_experiment_comes_after_the_pause():
    ids = [step["id"] for step in _journey()["steps"]]
    pause = ids.index("pause")
    for step_id in READS_AFTER_PAUSE:
        assert ids.index(step_id) > pause, step_id
    assert _step("pause")["expect"]["output"] == ["shoplab_landing_page paused"]
    assert _step("find")["expect"]["json"]["items.0.status"] == "paused"
    assert _step("results")["expect"]["json"]["status"] == "paused"


def test_no_step_visits_the_landing_page():
    """A visit before the read adds an assignment no key predicts; after the
    pause the page is served and records nothing."""
    text = JOURNEY.read_text(encoding="utf-8")
    steps = _journey()["steps"]
    gotos = [s["do"]["goto"] for s in steps if "goto" in s["do"]]
    assert gotos == ["/results/{{landing-id}}"]
    assert "3200" not in "\n".join(
        line for line in text.splitlines() if "split_url_config" not in line
    )
