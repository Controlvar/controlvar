"""The version-gated rollout use case, its journey and its answer key agree.

``docs/use-cases/version-gated-rollout.md`` is walked by one journey
(``tests/acceptance/docs/journeys/version-gated-rollout.yaml``), whose check
blocks run ``tests/ground_truth/journey_check.py`` against the answer key
(``tests/ground_truth/journeys/version-gated-rollout.toml``). ``doc_claims``
only checks that a cited target exists, so a number changed on the page alone
would pass it; this file holds the page to the key and to the journey:

* the design table's first audience, schedule, safety limits, rollback and
  fixed-build rule are the key's;
* the moments table gives each api moment of the key, in order, with its
  rollout percentage, rules, schedule and number of rows;
* the adoption table is the key's knots, the device mix is the traffic
  generator's, and the Android 12 preset's bucket is the flag hash's;
* each check block is the same three lines, the moment aside; the blocks name
  every api moment of the key once, in order, and each one's section says, and
  its journey step expects, "N of N assertions passed" with N its rows;
* every shell block of the page is run by exactly one journey step, and what
  the page quotes after "You will see" is something a step of that section
  checks;
* the reset block stops the generator ``demo/setup-local.sh`` started (its
  three stop lines, the ``kill`` included), refuses an empty app key before the
  reset and a different one after the reseed, each check ending the block in a
  reader's own shell as well as under the runner's ``bash -e`` (``|| exit 1``),
  and starts the generator again as ``demo/setup-local.sh`` does;
* no block traces its commands or prints its environment;
* the prose says "traffic generator" and never "simulat...": the generator's
  path is a literal, not a word of the prose.

Reads files only; no stack, no network.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

import pytest
import yaml

from backend.tests.unit.ground_truth.library import LIBRARY_ROOT, hashing, journey

pytestmark = [pytest.mark.unit]

REPO_ROOT = Path(__file__).resolve().parents[4]
RUNNER_ROOT = REPO_ROOT / "tests" / "acceptance" / "docs"
if str(RUNNER_ROOT) not in sys.path:
    sys.path.insert(0, str(RUNNER_ROOT))

from docs_runner import commands, guide, loader

PAGE = "use-cases/version-gated-rollout.md"
PAGE_PATH = REPO_ROOT / "docs" / PAGE
JOURNEY = RUNNER_ROOT / "journeys" / "version-gated-rollout.yaml"
KEY_PATH = LIBRARY_ROOT / "journeys" / "version-gated-rollout.toml"
DEVICES = REPO_ROOT / "demo" / "streampulse" / "simulator" / "devices.py"
SETUP_LOCAL = REPO_ROOT / "demo" / "setup-local.sh"
#: The Android 12 preset the app steps pick (its device id in the key).
GALAXY = "sp-galaxy-s10-us-premium"
RESET_ANCHOR = "before-you-start"

#: A check block, line by line; ``{moment}`` is the only part that differs.
CHECK_LINES = (
    'export CONTROLVAR_JOURNEY_TOKEN="$(curl -s -X POST localhost:8000/api/v1/auth/login'
    " -H 'content-type: application/json'"
    ' -d \'{"email":"admin@demo.com","password":"Demo1234!"}\''
    ' | jq -r .access_token)"',
    'export CONTROLVAR_JOURNEY_API_KEY="$(cat demo/streampulse/.api_key)"',
    "python tests/ground_truth/journey_check.py"
    " tests/ground_truth/journeys/version-gated-rollout.toml --moment {moment}"
    " --api-url http://localhost:8000 --profile full",
)
MOMENT = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")

#: The reset block's lines that stop the generator, keep the app key and
#: restart the generator. A check ends with ``|| exit 1``, so it ends the block
#: in a reader's shell too, which has no ``-e``.
GENERATOR_PATH = "demo/streampulse/simulator/traffic.py"
PID_FILE = "demo/.pids/streampulse-simulator.pid"
STOP_LINES = (
    f'pid="$(cat {PID_FILE})"',
    f'if ps -o args= -p "$pid" | grep -qF {GENERATOR_PATH}; then kill "$pid"; fi',
    f'while ps -o args= -p "$pid" | grep -qF {GENERATOR_PATH}; do sleep 1; done',
)
STOPS = " || exit 1"
READ_KEY = 'STREAMPULSE_API_KEY="$(cat demo/streampulse/.api_key)"'
EXPORT_KEY = "export STREAMPULSE_API_KEY"
KEY_SET = 'test -n "$STREAMPULSE_API_KEY"' + STOPS
RESET = "python backend/scripts/seed_streampulse.py --reset"
RESEED = "python backend/scripts/seed_streampulse.py --no-history"
SAME_KEY = 'test "$(cat demo/streampulse/.api_key)" = "$STREAMPULSE_API_KEY"' + STOPS
GENERATOR = f"nohup python {GENERATOR_PATH} --rate 3"
LOG = "demo/.logs/streampulse-simulator.log"
RESTART = f"{GENERATOR} >> {LOG} 2>&1 &"
PID_WRITE = f"printf '%s\\n' \"$!\" > {PID_FILE}"
ALIVE = f'kill -0 "$(cat {PID_FILE})"'

#: A command word or option that traces a block or prints its environment.
TRACING = re.compile(
    r"(?<![\w./-])(?:echo|env|printenv|tee|set|xtrace)(?![\w.-])"
    r"|(?<![\w-])(?:--verbose|-[A-Za-z0-9]*v[A-Za-z0-9]*)(?![\w-])"
)
#: What the prose says instead of "traffic generator" (paths aside).
WORDING = re.compile(r"simulat", re.IGNORECASE)
FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")


# ---------------------------------------------------------------------------
# Reading the page, the journey and the key
# ---------------------------------------------------------------------------
def _page_text() -> str:
    return PAGE_PATH.read_text(encoding="utf-8")


def _page() -> guide.Guide:
    return guide.parse(PAGE, _page_text())


def _journey() -> Dict[str, Any]:
    return yaml.safe_load(JOURNEY.read_text(encoding="utf-8"))


def _key() -> journey.Key:
    return journey.load(KEY_PATH)


def _api_moments(key: journey.Key) -> List[journey.Moment]:
    return [moment for moment in key.moments if moment.source == "api"]


def _row(moment: journey.Moment, kind: str) -> Dict[str, Any]:
    (row,) = [row for row in moment.rows if row.kind == kind]
    return dict(row.fields)


def _check_moment(block: str) -> Optional[str]:
    """The moment a check block names, or None for any other block."""
    if "journey_check.py" not in block:
        return None
    found = re.search(r"--moment (\S+)", block)
    return found.group(1) if found else ""


def _step_sections(page: guide.Guide) -> List[str]:
    """The anchors of the reset section and of every numbered step."""
    return [RESET_ANCHOR] + [h.anchor for h in page.headings if h.level == 3]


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


def _percent(text: str) -> List[int]:
    return [int(n) for n in re.findall(r"(\d+)%", text)]


def _rule_words(cell: str) -> List[List[List[Any]]]:
    """A moments-table rules cell as the key writes rules: one group per item."""
    if cell == "none":
        return []
    groups: List[List[List[Any]]] = []
    for item in cell.split(", "):
        version = re.fullmatch(r"app (\S+) or later", item)
        if item == "employee":
            groups.append([["employee", "equals", True]])
        elif version:
            groups.append([["app_version", "semver_gte", version.group(1)]])
        else:
            raise AssertionError(f"rules cell item {item!r} is not one the test reads")
    return groups


def _schedule_words(cell: str) -> Tuple[str, List[int]]:
    status, _, progress = cell.partition(", ")
    stage = re.fullmatch(r"stage (\d+) in progress", progress)
    if progress == "none in progress":
        return status, []
    assert stage, f"schedule cell {cell!r} is not one the test reads"
    return status, [int(stage.group(1))]


def _run_steps() -> List[Dict[str, Any]]:
    return [step for step in _journey()["steps"] if "run" in step["do"]]


def _module_constant(path: Path, name: str) -> Any:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        targets = (
            [node.target]
            if isinstance(node, ast.AnnAssign)
            else node.targets
            if isinstance(node, ast.Assign)
            else []
        )
        if any(isinstance(t, ast.Name) and t.id == name for t in targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f"{path.name} has no {name}")


# ---------------------------------------------------------------------------
# The journey and the page's blocks
# ---------------------------------------------------------------------------
def test_the_journey_loads_and_runs_every_block_of_the_page_once():
    walked = loader.load(JOURNEY, loader.context_for(REPO_ROOT))
    assert walked.stack == "demo-local" and walked.profile == "full"
    assert walked.video is False
    blocks = commands.shell_blocks(_page_text())
    run = [step.do.run.command.strip("\n") for step in walked.steps if step.do.run]
    assert sorted(run) == sorted(blocks)
    assert len(set(run)) == len(run)


def test_each_check_block_is_the_three_line_form():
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
    assert named == [moment.name for moment in _api_moments(_key())]


def test_each_check_says_and_expects_its_moment_s_rows():
    key, page = _key(), _page()
    expected = {
        step["do"]["run"]["command"].strip("\n"): step["expect"]
        for step in _run_steps()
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
    assert checked == len(_api_moments(key))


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


def test_the_seen_quotes_are_read_sentence_by_sentence():
    section = (
        "### 1. A step {#a}\n\nYou will see `one`. Then check the `quarter`"
        " moment:\n\nYou will see `two` and `three.` Then check the `half`"
        " moment:\n\nYou will see `four:` beside it: `not this`.\n"
    )
    assert _seen_quotes(section) == ["one", "two", "three.", "four:"]


# ---------------------------------------------------------------------------
# The page's numbers
# ---------------------------------------------------------------------------
def test_the_design_table_is_the_key_s():
    key = _key()
    start = key.moment("internal-5")
    flag, schedule = _row(start, "flag"), _row(start, "schedule")
    safety = _row(start, "safety_config")
    fixed = _row(key.moment("fixed-build"), "flag")
    rows = {row[0]: row[1] for row in _table(_page_text(), "Setting | Value | Why")}

    first = re.fullmatch(r"(\w+) (\w+) (\w+) → on", rows["Who gets it first"])
    assert first, rows["Who gets it first"]
    attribute, operator, value = first.groups()
    assert flag["rules"] == [[[attribute, operator, value == "true"]]]

    assert _percent(rows["Rollout schedule"]) == schedule["stages"]

    limits = re.fullmatch(
        r"error rate warns above (\d+)%, critical above (\d+)%", rows["Safety limits"]
    )
    assert limits, rows["Safety limits"]
    assert safety["error_rate_comparison"] == "greater_than"
    assert int(limits.group(1)) == round(safety["error_rate_warning"] * 100)
    assert int(limits.group(2)) == round(safety["error_rate_critical"] * 100)

    rollback = re.fullmatch(r"to (\d+)%, pausing the schedule", rows["Rollback"])
    assert rollback, rows["Rollback"]
    assert int(rollback.group(1)) == safety["rollback_percentage"]
    audit = _row(key.moment("rolled-back"), "audit")
    assert audit["new_percentage"] == safety["rollback_percentage"]
    assert audit["paused_schedule"] is True

    added = [group for group in fixed["rules"] if group not in flag["rules"]]
    build = re.fullmatch(r"(\w+) (\w+) (\S+) → on", rows["The fixed build"])
    assert build, rows["The fixed build"]
    assert added == [[list(build.groups())]]


def test_the_moments_table_is_the_key_s():
    key = _key()
    rows = _table(_page_text(), "Moment | After | Player v2 | Rules | Schedule | Rows")
    assert [row[0] for row in rows] == [m.name for m in _api_moments(key)]
    for name, _after, percent, rules, schedule, count in rows:
        moment = key.moment(name)
        flag, stages = _row(moment, "flag"), _row(moment, "schedule")
        assert _percent(percent) == [flag["rollout_percentage"]], name
        assert _rule_words(rules) == flag["rules"], name
        assert _schedule_words(schedule) == (
            stages["status"],
            list(stages["in_progress"]),
        ), name
        assert int(count) == len(moment.rows), name


def test_the_adoption_table_is_the_key_s_knots():
    key = _key()
    assert key.planted is not None
    rows = _table(
        _page_text(), f"Days after the release | Devices on {key.planted.version}"
    )
    assert [(float(day), _percent(share)) for day, share in rows] == [
        (day, [round(share * 100)]) for day, share in key.planted.knots
    ]


def test_the_device_mix_is_the_generator_s_and_the_bucket_the_flag_hash_s():
    text = guide.normalise_space(_page_text())
    mix = _module_constant(DEVICES, "APP_VERSION_MIX")
    versions = ", ".join(v for v, _ in mix[:-1]) + f" and {mix[-1][0]}"
    shares = ", ".join(f"{round(s * 100)}%" for _, s in mix[:-1])
    shares += f" and {round(mix[-1][1] * 100)}%"
    assert f"{versions} for {shares} of them" in text
    assert "/".join(str(round(s * 100)) for _, s in mix) + " mix" in text

    key = _key()
    bucket = hashing.flag_bucket(GALAXY, key.flag)
    low = _row(key.moment("internal-5"), "flag")["rollout_percentage"]
    high = _row(key.moment("quarter"), "flag")["rollout_percentage"]
    assert low <= bucket < high
    assert (
        f"this device's bucket is {bucket}, and at {low}% only buckets 0 to"
        f" {low - 1} get the flag" in text
    )
    assert f"bucket {bucket} is under {high}" in text


# ---------------------------------------------------------------------------
# The reset block and what the blocks print
# ---------------------------------------------------------------------------
def test_the_reset_block_keeps_the_app_key_and_restarts_the_generator():
    (block,) = commands.shell_blocks(_page().section(RESET_ANCHOR))
    lines = block.splitlines()
    for line in (READ_KEY, EXPORT_KEY, KEY_SET, RESET, RESEED, SAME_KEY):
        assert lines.count(line) == 1, line
    assert lines.index(READ_KEY) < lines.index(EXPORT_KEY) < lines.index(KEY_SET)
    assert lines.index(KEY_SET) < lines.index(RESET) < lines.index(RESEED)
    assert lines.index(RESEED) < lines.index(SAME_KEY)
    assert not [line for line in lines if line.startswith(f"{EXPORT_KEY}=")]
    assert lines[-3:] == [RESTART, PID_WRITE, ALIVE]
    assert lines.index(SAME_KEY) < lines.index(RESTART)
    assert lines[:3] == list(STOP_LINES)
    checks = [line for line in lines if line.split(" ", 1)[0] in ("test", "[", "[[")]
    assert checks == [KEY_SET, SAME_KEY]
    setup = SETUP_LOCAL.read_text(encoding="utf-8")
    assert GENERATOR in setup
    assert '"$DEMO_DIR/.logs/streampulse-simulator.log"' in setup
    assert '"$DEMO_DIR/.pids/streampulse-simulator.pid"' in setup


def test_no_block_traces_its_commands_or_prints_its_environment():
    for sample in ("set -x", "echo $X", "env", "printenv", "a | tee b", "curl -sv x"):
        assert TRACING.search(sample), sample
    for sample in ("--reset", ".env.local", "venv/bin", "-qF", "kill -0"):
        assert not TRACING.search(sample), sample
    for block in commands.shell_blocks(_page_text()):
        assert not TRACING.search(block), block


def test_the_prose_says_traffic_generator_and_never_simulat():
    def prose(text: str) -> str:
        text = _without_fences(text)
        text = re.sub(r"`[^`]*`", " ", text)
        return re.sub(r"\]\([^)]*\)", "]", text)

    # The control's word is put together here, so no line of this file has it.
    assert WORDING.search(prose("The " + "simul" + "ated devices"))
    assert not WORDING.search(prose("`demo/streampulse/simulator/traffic.py`"))
    assert not WORDING.search(prose("[a page](demo/streampulse/simulator/README.md)"))
    page = _page_text()
    assert not WORDING.search(prose(page))
    assert "traffic generator" in prose(page)
