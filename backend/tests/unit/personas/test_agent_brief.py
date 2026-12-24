"""tests/personas/agent/BRIEF.md says what the candidate gate does, and says nothing it should not.

The brief is what a candidate-test session is told. The gate (reproduce.py,
candidate_lint.py, findings.schema.json) is what judges what the session
writes, so each fact the brief states about it is read back here from the
gate's own code: the layout of a session directory, the suffix and imports
of a candidate, the fields of a finding, and an example candidate that the lint
must accept. The last part refuses private words, a URL with a host and any
internal plan label in the brief and in the charters.

Each test is paired with the unplanted case (the real file), and the plants
change the brief's text, never the gate's. Reads files only: no database, no
network, no browser.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
PERSONAS_ROOT = REPO_ROOT / "tests" / "personas"
AGENT = PERSONAS_ROOT / "agent"
BRIEF = AGENT / "BRIEF.md"
CHARTERS = PERSONAS_ROOT / "charters"

if str(AGENT) not in sys.path:
    sys.path.insert(0, str(AGENT))

import candidate_lint  # the path is set first
import reproduce

pytestmark = pytest.mark.unit

SCHEMA = json.loads((AGENT / "findings.schema.json").read_text("utf-8"))
CONFIG_TEXT = (REPO_ROOT / "frontend" / "playwright.config.ts").read_text("utf-8")

GREP_SENTENCE = (
    "Grep the two OpenAPI files (`docs/api/openapi-v1.full.json` and "
    "`docs/api/openapi-v1.stable.json`); never Read one whole."
)


def _brief() -> str:
    return BRIEF.read_text("utf-8")


def _flat(text: str) -> str:
    return " ".join(text.split())


# ------------------------------------------------------ what the brief states


def _suffixes(text: str) -> set[str]:
    """The suffix of every ``<n>.<suffix>`` or ``<name>.<suffix>`` file name the brief writes."""
    return set(re.findall(r"<(?:n|name)>(\.[A-Za-z]+\.ts)", text))


def _modules(text: str) -> set[str]:
    return set(re.findall(r"@(?:personas|playwright)/[a-z-]+", text))


def _bullets(text: str, heading_line: str) -> list[str]:
    """The backticked first words of the bullets that follow ``heading_line``, up to the next blank-line paragraph that is not a bullet."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(heading_line))
    names: list[str] = []
    for line in lines[start + 1 :]:
        if line.startswith("- `"):
            names.append(re.match(r"- `([^`]+)`", line).group(1))
        elif names and line.strip() == "":
            break
    return names


def _layout(text: str) -> dict[str, str]:
    """The finding and candidate paths the brief's layout block names."""
    found = {}
    for line in text.splitlines():
        match = re.match(r"([a-z]+/(F-<n>\.json|<n>\.candidate\.ts))\s", line)
        if match:
            found["findings" if match.group(2).endswith(".json") else "candidates"] = (
                match.group(1)
            )
    return found


def _examples(text: str) -> list[str]:
    return re.findall(r"```ts\n(.*?)```", text, flags=re.S)


# -------------------------------------------------------- the brief and the gate


def test_the_candidate_suffix_is_the_lints():
    suffix = ".candidate.ts"
    assert candidate_lint.NAME.pattern.endswith(re.escape(suffix))
    assert _suffixes(_brief()) == {suffix}


def test_a_changed_suffix_in_the_brief_is_refused():
    changed = _brief().replace(".candidate.ts", ".cand.ts")
    assert _suffixes(changed) != {".candidate.ts"}


def test_the_imports_are_the_two_the_lint_allows_and_the_helpers_it_lists():
    modules = _modules(_brief())
    assert modules == {"@personas/fixture", "@personas/oracles"}
    assert modules <= set(candidate_lint.ALLOWED)
    assert set(_brief_helpers(_brief())) == set(
        candidate_lint.ALLOWED["@personas/oracles"] - {"ApiRequest"}
    )
    assert "`ApiRequest`" in _brief()
    assert "`test`" in _brief()
    assert candidate_lint.ALLOWED["@personas/fixture"] >= {"test"}


def test_another_import_named_in_the_brief_is_refused():
    changed = _brief().replace("@personas/fixture", "@playwright/test")
    assert _modules(changed) != {"@personas/fixture", "@personas/oracles"}


ORACLE_TS = REPO_ROOT / "frontend" / "tests" / "e2e" / "oracles" / "oracle.ts"
FIXTURE_TS = (
    REPO_ROOT / "frontend" / "tests" / "e2e" / "personas" / "persona.fixture.ts"
)


def _oracle_helpers() -> dict[str, list[str]]:
    """Each exported ``check*`` helper of oracle.ts and its argument names, as defined there."""
    text = ORACLE_TS.read_text("utf-8")
    found = {}
    for match in re.finditer(
        r"export async function (check\w+)\(([^)]*)\)", text, flags=re.S
    ):
        names = [
            part.split(":")[0].strip()
            for part in match.group(2).split(",")
            if part.strip()
        ]
        found[match.group(1)] = names
    return found


def _brief_helpers(text: str) -> dict[str, list[str]]:
    """Each helper the brief lists as ``- `name(args)`:`` and its argument names."""
    found = {}
    for match in re.finditer(r"^- `(check\w+)\(([^)]*)\)`:", text, flags=re.M):
        found[match.group(1)] = [a.strip() for a in match.group(2).split(",")]
    return found


def _helper_kinds() -> set[str]:
    """The oracle kind each helper of oracle.ts decides with."""
    text = ORACLE_TS.read_text("utf-8")
    return set(re.findall(r'decideAs\("check\w+", (?:true|false), id, "(\w+)"', text))


def test_each_helper_is_listed_with_the_arguments_oracle_ts_defines():
    defined = _oracle_helpers()
    assert set(defined) == {
        "checkApiState",
        "checkApiRefused",
        "checkCountDelta",
        "checkTextExact",
        "checkUiMatchesApi",
    }
    assert _brief_helpers(_brief()) == defined


def test_a_helper_line_changed_or_dropped_in_the_brief_is_noticed():
    brief = _brief()
    changed = brief.replace(
        "`checkApiRefused(api, id, request, status)`",
        "`checkApiRefused(api, id, request, expected)`",
    )
    assert changed != brief and _brief_helpers(changed) != _oracle_helpers()
    dropped = "\n".join(
        line
        for line in brief.splitlines()
        if not line.startswith("- `checkCountDelta(")
    )
    assert _brief_helpers(dropped) != _oracle_helpers()
    sentence = "The helpers and their arguments, exactly:"
    assert sentence in brief


def test_the_oracle_kinds_the_brief_lists_are_the_helpers_kinds():
    line = next(l for l in _brief().splitlines() if l.startswith("- `oracle_kind`"))
    listed = set(re.findall(r"`([a-z_]+)`", line.split("one of", 1)[1]))
    assert listed == _helper_kinds()
    assert listed <= set(SCHEMA["properties"]["oracle_kind"]["enum"])


def test_a_kind_without_a_helper_in_the_brief_is_noticed():
    line = next(l for l in _brief().splitlines() if l.startswith("- `oracle_kind`"))
    planted = line.replace("`text_exact`", "`text_exact`, `hash_vector`")
    listed = set(re.findall(r"`([a-z_]+)`", planted.split("one of", 1)[1]))
    assert listed != _helper_kinds()


def test_the_persona_and_time_zone_are_the_fixtures():
    fixture = FIXTURE_TS.read_text("utf-8")
    zone = re.search(r'open\(browser, "developer", "([A-Za-z_/]+)"\)', fixture).group(1)
    email = re.search(
        r'developer: \{ email: "([^"]+)".*?role: "([A-Z]+)"', fixture
    ).groups()
    brief = _brief()
    assert f"the {zone} time zone" in brief
    assert email[0] in brief and email == ("dev@demo.com", "DEVELOPER")
    assert f"role {email[1]}" in brief


def test_another_time_zone_in_the_brief_is_noticed():
    changed = _brief().replace("America/Los_Angeles", "Europe/Berlin")
    fixture = FIXTURE_TS.read_text("utf-8")
    zone = re.search(r'open\(browser, "developer", "([A-Za-z_/]+)"\)', fixture).group(1)
    assert f"the {zone} time zone" not in changed


def _minimal_finding(fields: list[str]) -> dict[str, Any]:
    values: dict[str, Any] = {
        "id": "F-1",
        "kind": "bug",
        "title": "a title",
        "oracle_id": "dev.save-refused",
        "oracle_kind": "api_refused",
        "candidate": "1.candidate.ts",
        "expected": "403",
        "base_sha": "0" * 40,
        "failed_on_sha": "0" * 40,
        "source": {"path": "guides/user-guide.md", "anchor": "a-section"},
        "security": False,
    }
    return {name: values[name] for name in fields}


def test_the_fields_the_brief_says_to_fill_are_the_schemas():
    brief = _brief()
    required = _bullets(brief, "`findings/F-<n>.json` is one JSON object.")
    optional = _bullets(brief, "Also fill, when they apply:")
    assert sorted(required) == sorted(SCHEMA["required"])
    properties = set(SCHEMA["properties"]) - {"gate"}
    assert set(optional) == properties - set(SCHEMA["required"])
    assert "gate" not in required + optional
    assert "Never write a `gate` field" in brief


def test_a_field_dropped_from_the_brief_is_noticed():
    changed = _brief().replace("- `failed_on_sha`:", "- `failed_on`:")
    required = _bullets(changed, "`findings/F-<n>.json` is one JSON object.")
    assert sorted(required) != sorted(SCHEMA["required"])


def test_a_finding_made_of_the_fields_the_brief_lists_passes_the_schema():
    brief = _brief()
    fields = _bullets(brief, "`findings/F-<n>.json` is one JSON object.") + _bullets(
        brief, "Also fill, when they apply:"
    )
    finding = _minimal_finding(fields)
    assert reproduce.schema_problem(finding, "F-1") is None
    assert reproduce.schema_problem({**finding, "gate": {}}, "F-1") is not None


class _Reached(Exception):
    """Raised by the runner the gate calls only once it has found and linted the candidate."""


class _Runner:
    def reset(self, index: int) -> None:
        raise _Reached(index)

    def run(self, *args: Any) -> Any:  # pragma: no cover - never reached
        raise AssertionError("run before reset")


def _session(root: Path, layout: dict[str, str]) -> Path:
    """A session directory laid out as the brief says, holding the brief's example."""
    session = root / "session"
    finding_path = session / layout["findings"].replace("<n>", "1")
    candidate_path = session / layout["candidates"].replace("<n>", "1")
    finding_path.parent.mkdir(parents=True)
    candidate_path.parent.mkdir(parents=True)
    candidate_path.write_text(_examples(_brief())[0], encoding="utf-8")
    brief = _brief()
    fields = _bullets(brief, "`findings/F-<n>.json` is one JSON object.")
    finding_path.write_text(json.dumps(_minimal_finding(fields)), encoding="utf-8")
    return session


def test_the_layout_in_the_brief_is_what_the_gate_reads(tmp_path):
    layout = _layout(_brief())
    assert set(layout) == {"findings", "candidates"}
    session = _session(tmp_path, layout)
    files = reproduce._finding_files(session)
    assert [f.name for f in files] == ["F-1.json"]
    # The gate finds the candidate the finding names under candidates/, lints
    # it, and only then resets the stack: _Reached is that reset.
    with pytest.raises(_Reached):
        reproduce.gate_finding(
            files[0], session, _Runner(), tmp_path / "out", tmp_path / "docs"
        )


def test_a_changed_directory_in_the_brief_is_not_what_the_gate_reads(tmp_path):
    changed = _brief().replace(
        "candidates/<n>.candidate.ts", "candidate/<n>.candidate.ts"
    )
    layout = _layout(changed)
    session = _session(tmp_path, layout)
    files = reproduce._finding_files(session)
    result = reproduce.gate_finding(
        files[0], session, _Runner(), tmp_path / "out", tmp_path / "docs"
    )
    assert result.verdict == "NO_CANDIDATE"


def test_the_brief_says_to_grep_the_openapi_files_and_never_read_one_whole():
    assert GREP_SENTENCE in _flat(_brief())


def test_a_brief_without_the_grep_sentence_is_noticed():
    changed = _brief().replace("never Read one whole", "read them as you like")
    assert GREP_SENTENCE not in _flat(changed)


def test_the_brief_says_every_expected_value_quotes_the_docs_copy_and_allows_three_findings():
    flat = _flat(_brief())
    assert "**At most three findings a session.**" in flat
    assert "the gate turns your finding into a `question`" in flat
    assert "`docs/` in the session directory is the one source you may quote" in flat
    assert "`charter.yaml`" in flat and "U-DEV" in flat


# -------------------------------------------------------------- the example


def test_the_example_candidate_is_accepted_by_the_lint():
    examples = _examples(_brief())
    assert examples, "the brief shows no example candidate"
    for example in examples:
        assert candidate_lint.refusals("1.candidate.ts", example, CONFIG_TEXT) == []


def test_the_example_with_an_import_of_the_test_runner_is_refused_by_the_lint():
    example = _examples(_brief())[0]
    planted = example.replace("@personas/fixture", "@playwright/test")
    found = candidate_lint.refusals("1.candidate.ts", planted, CONFIG_TEXT)
    assert "LINT: import test from @playwright/test refused" in found


def test_the_example_with_a_page_selector_is_refused_by_the_lint():
    example = _examples(_brief())[0]
    planted = example.replace(
        '  await checkApiState(developer.api, "example.email"',
        '  await developer.page.locator("#x").click();\n  await checkApiState(developer.api, "example.email"',
    )
    found = candidate_lint.refusals("1.candidate.ts", planted, CONFIG_TEXT)
    assert "LINT: CSS/XPath locator refused" in found


# --------------------------------------------------- nothing private is public


def _j(*parts: str) -> str:
    """Join fragments at run time, so that this file never spells what it refuses."""
    return "".join(parts)


_VENDOR = [
    _j("op", "us"),
    _j("son", "net"),
    _j("hai", "ku"),
    _j("fa", "ble"),
    _j("g", "pt"),
    _j("gem", "ini"),
    _j("cla", "ude"),
    _j("anthro", "pic"),
    _j("m", "cp"),
]
PRIVATE_WORDS = re.compile(
    r"(?i)\b(?:" + "|".join(_VENDOR) + r")\b|" + _j("api", "[ _-]?", "key")
)
URL_WITH_HOST = re.compile(
    r"(?i)\b[a-z][a-z0-9+.-]*://[^\s/]+|(?<![\w/])//[a-z0-9.-]+\.[a-z]{2,}"
)
_LAYER = _j("Lay", "er", r"\s", "B")
_PIECE = r"B[0-2][a-z]?|S[0-4]"
_INTERNAL_IDS = r"(?:EM|PE|CK)[A-Z0-9]*"
PLAN_LABELS = re.compile(
    rf"\b{_LAYER}\b"
    rf"|\b(?:{_PIECE})\b"
    r"|\bD\d{2,4}\b"
    rf"|\b{_INTERNAL_IDS}-\d+"
    r"|\bT3\d\d\b"
    r"|\bV-[A-Z]?\d+[a-z]?\b"
    r"|\bK-?\d+\b"
    r"|\bC-?\d+[a-z]?\b"
)


def private_problems(text: str) -> list[str]:
    found = []
    for name, pattern in (
        ("a private word", PRIVATE_WORDS),
        ("a URL with a host", URL_WITH_HOST),
        ("a plan label", PLAN_LABELS),
    ):
        for match in pattern.finditer(text):
            found.append(f"{name}: {match.group(0)}")
    return found


PUBLIC_FILES = [BRIEF, *sorted(CHARTERS.glob("*.yaml"))]


def test_the_files_to_check_are_the_brief_and_both_charters():
    assert [p.name for p in PUBLIC_FILES] == ["BRIEF.md", "q-data.yaml", "q-neg.yaml"]


@pytest.mark.parametrize("path", PUBLIC_FILES, ids=lambda p: p.name)
def test_nothing_private_is_in_a_public_file(path):
    assert private_problems(path.read_text("utf-8")) == []


PLANTS = [
    ("a_model_name", _j("the session runs on ", "Son", "net")),
    ("a_vendor_name", _j("ask ", "Cla", "ude")),
    ("a_company_name", _j("An", "thropic", "'s service")),
    ("an_api_key", _j("paste the ", "API", " ", "key", " here")),
    ("a_protocol_name", _j("through an ", "M", "CP", " server")),
    ("a_url_with_a_host", _j("see ht", "tps://example", ".com/page")),
    ("a_layer_name", _j("built in ", "Lay", "er", " ", "B")),
    ("a_piece_name", _j("the ", "B", "0", "c piece")),
    ("a_decision_number", _j("settled in ", "D", "6", "25")),
    ("a_review_number", _j("ruled in ", "EM", "B", "2", "-3")),
    ("a_ticket_number", _j("see ", "T", "3", "62")),
    ("a_verification_row", _j("row ", "V", "-", "C7")),
]


@pytest.mark.parametrize(
    ("plant", "sentence"), PLANTS, ids=[name for name, _ in PLANTS]
)
@pytest.mark.parametrize("path", PUBLIC_FILES, ids=lambda p: p.name)
def test_one_planted_private_word_is_refused(path, plant, sentence):
    planted = path.read_text("utf-8") + "\n" + sentence + "\n"
    assert private_problems(planted), (plant, path.name)
