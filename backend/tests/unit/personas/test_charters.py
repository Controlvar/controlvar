"""The charters of tests/personas/charters/ and the model that loads them.

A charter is what one candidate-test session is asked to explore, as one
persona: "Explore <target> with <resources> to discover <information>". Each
refusal below is a *plant*: the real charter with one thing broken, paired with
the unbroken charter, which is accepted, so a plant refused for another reason
cannot pass for the right one.

Reads files and parses YAML: no database, no network, no browser, no docs/.
"""

from __future__ import annotations

import copy
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[4]
PERSONAS_ROOT = REPO_ROOT / "tests" / "personas"
CHARTERS = PERSONAS_ROOT / "charters"
AGENT = PERSONAS_ROOT / "agent"

for path in (PERSONAS_ROOT, AGENT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import catalogue  # the paths are set first
import reproduce

pytestmark = pytest.mark.unit

PILOT = ("Q-DATA", "Q-NEG")


def _charter(name: str = "q-neg") -> dict[str, Any]:
    return yaml.safe_load((CHARTERS / f"{name}.yaml").read_text("utf-8"))


def _personas() -> list[catalogue.Persona]:
    return catalogue.load_personas(PERSONAS_ROOT / "personas", REPO_ROOT)


def _problems(data: Any, name: str = "Q-NEG") -> list[str]:
    try:
        charter = catalogue.parse_charter(data, name)
    except catalogue.CatalogueError as exc:
        return str(exc).splitlines()
    return catalogue.charter_problems(charter, _personas(), "q-neg.yaml")


def test_the_two_pilot_charters_load_as_u_dev_and_neither_is_marked_security():
    charters = catalogue.load_charters(CHARTERS, _personas())
    assert tuple(sorted(c.id for c in charters)) == PILOT
    for charter in charters:
        assert charter.persona == "U-DEV"
        assert charter.pilot is True
        assert charter.security is False


def test_a_charter_reads_as_the_explore_sentence():
    for charter in catalogue.load_charters(CHARTERS, _personas()):
        sentence = charter.statement()
        assert sentence.startswith("Explore ")
        assert " with " in sentence and " to discover " in sentence
        assert sentence.index(" with ") < sentence.index(" to discover ")


@pytest.mark.parametrize("name", ["q-neg", "q-data"])
def test_a_pilot_charter_copied_in_as_charter_yaml_reads_as_not_security(
    name, tmp_path
):
    # The gate reads the session's own copy: not None (no file), not True
    # (unreadable, or security), but exactly False.
    session = tmp_path / "session"
    session.mkdir()
    (session / "charter.yaml").write_text(
        (CHARTERS / f"{name}.yaml").read_text("utf-8"), encoding="utf-8"
    )
    assert reproduce.charter_security(session) is False


def test_the_unbroken_charter_is_accepted():
    # The negative control of every plant below.
    assert _problems(_charter()) == []


def test_a_charter_with_a_url_is_refused_in_the_measured_form():
    # The stack's address lives in the job that starts a session, never in a
    # charter: the model has no URL field and forbids any extra field.
    data = copy.deepcopy(_charter())
    data["url"] = "http://127.0.0.1:3100"
    assert "Q-NEG: url: Extra inputs are not permitted" in _problems(data)


def test_a_charter_file_with_a_url_is_refused_by_file_name(tmp_path):
    for source in CHARTERS.glob("*.yaml"):
        (tmp_path / source.name).write_text(source.read_text("utf-8"), "utf-8")
    broken = _charter("q-data")
    broken["url"] = "http://127.0.0.1:3100"
    (tmp_path / "q-data.yaml").write_text(yaml.safe_dump(broken), "utf-8")
    with pytest.raises(catalogue.CatalogueError) as raised:
        catalogue.load_charters(tmp_path, _personas())
    assert "q-data.yaml: url: Extra inputs are not permitted" in str(raised.value)


def _drop(field: str):
    def plant(data: dict[str, Any]) -> None:
        del data[field]

    return plant


def _set(field: str, value: Any):
    def plant(data: dict[str, Any]) -> None:
        data[field] = value

    return plant


CHARTER_PLANTS = [
    ("no_security", _drop("security"), "security: Field required"),
    ("no_pilot", _drop("pilot"), "pilot: Field required"),
    ("no_persona", _drop("persona"), "persona: Field required"),
    (
        "security_as_text",
        _set("security", "no"),
        "security: Input should be a valid boolean",
    ),
    ("pilot_as_text", _set("pilot", "yes"), "pilot: Input should be a valid boolean"),
    (
        "empty_target",
        _set("target", ""),
        "target: String should have at least 1 character",
    ),
    (
        "empty_information",
        _set("information", ""),
        "information: String should have at least 1 character",
    ),
    (
        "a_tester_id_that_is_not_a_charter_id",
        _set("id", "U-DEV"),
        "id: String should match pattern",
    ),
    (
        "a_persona_that_is_not_a_persona_id",
        _set("persona", "dev"),
        "persona: String should match pattern",
    ),
    (
        "a_base_url",
        _set("base_url", "http://127.0.0.1:8000"),
        "base_url: Extra inputs are not permitted",
    ),
    (
        "a_persona_with_no_card",
        _set("persona", "U-NOBODY"),
        "Q-NEG: persona U-NOBODY has no card",
    ),
]


@pytest.mark.parametrize(
    ("plant", "expected"),
    [(p, e) for _, p, e in CHARTER_PLANTS],
    ids=[name for name, _, _ in CHARTER_PLANTS],
)
def test_a_charter_with_this_planted_defect_is_refused(plant, expected):
    data = copy.deepcopy(_charter())
    plant(data)
    problems = _problems(data)
    assert any(expected in line for line in problems), (expected, problems)


def test_a_charter_that_is_not_an_object_is_refused_not_crashed():
    with pytest.raises(catalogue.CatalogueError):
        catalogue.parse_charter(["not", "a", "charter"])


def test_a_charter_whose_id_is_not_its_file_name_is_refused():
    charter = catalogue.parse_charter(_charter())
    problems = catalogue.charter_problems(charter, _personas(), "q-data.yaml")
    assert "q-data.yaml: charter id Q-NEG does not match the file name" in problems


def test_a_charter_id_used_by_two_files_is_refused(tmp_path):
    for name in ("q-neg", "q-data"):
        (tmp_path / f"{name}.yaml").write_text(
            (CHARTERS / "q-neg.yaml").read_text("utf-8"), "utf-8"
        )
    with pytest.raises(catalogue.CatalogueError) as raised:
        catalogue.load_charters(tmp_path, _personas())
    assert "Q-NEG: duplicate charter id" in str(raised.value)
    assert "q-data.yaml: charter id Q-NEG does not match the file name" in str(
        raised.value
    )
