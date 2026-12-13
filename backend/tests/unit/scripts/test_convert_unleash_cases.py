"""
Unleash's own client specification cases through the converter (#2216, beta).

``fixtures/unleash/client-specification.txt`` holds 20 files of
``specifications/`` of Unleash/client-specification at a pinned commit,
joined, each after a line with its path, size and sha256 (a byte changed
fails here). Each file's ``state`` is an answer of Unleash's client API; it
is converted as the production file of a source named ``spec``, and every
case is run through the flag service as ``/feature-flags/evaluate`` runs it:
the flag must be on exactly when Unleash's case expects it to be.

One thing is changed in each state before it is converted, so that the cases
test the rules rather than what the converter refuses by design (its own
tests pin that refusal): a feature whose name Controlvar's key rule refuses
is renamed, with its cases and the dependencies on it
(:func:`with_controlvar_keys`).

A case's context: ``userId`` is the user's id (a case without one asks for
a user id no list holds), and ``properties`` are its attributes. The fields
an Unleash SDK fills in itself (``environment``, ``appName``, ``sessionId``,
``remoteAddress``, ``currentTime``) are not sent: the converter refuses a
rule on them.

Cases left out, each class counted:

* the flag is not converted (counted by the converter's reason);
* the flag, or a flag it requires, serves a percentage from 1 to 99, which
  places users differently by design;
* the file has no such flag;
* a variant case that does not say whether the flag is on
  (``feature_enabled``).

Every other case is compared, and none answers differently.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import re
import tomllib
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

from backend.app.services.flag_document import named_key
from backend.scripts import generate_ruleset_vectors as generator
from backend.scripts.convert_unleash import convert
from backend.tests.unit.scripts.test_convert_flags import Converted

REPOSITORY = Path(__file__).resolve().parents[4]
CORPUS = Path(__file__).parent / "fixtures" / "unleash" / "client-specification.txt"
CORPUS_PATH = "backend/tests/unit/scripts/fixtures/unleash/" + CORPUS.name
COMMIT = "c826473b5bce556ed7e2f2486536d3be225d9204"
#: The credit: the repository's licence names no holder.
AUTHORS = "The authors of Unleash/client-specification"

#: What the pinned commit holds.
FILES = 20
CASES = 290
#: What the converter gives, read from the file: the cases compared, the
#: cases left out by class, the features renamed.
COMPARED = 101
LEFT_OUT = {
    "not converted": 176,
    "a percentage from 1 to 99": 11,
    "no such flag": 2,
}
RENAMED = 158
#: The cases whose flag is not converted, by the words of the converter's
#: reason (each reason holds exactly one of them).
NOT_CONVERTED = {
    "(IN_CIDR)": 12,
    "(DATE_AFTER or DATE_BEFORE)": 8,
    "compares userId": 34,
    "not a full version": 2,
    "(caseInsensitive)": 4,
    "(NUM_EQ)": 2,
    "reads appName": 3,
    "reads environment": 17,
    '"NOT_A_VALID_OPERATOR"': 1,
    "another flag being off": 8,
    "another flag's variants": 11,
    "It has variants": 25,
    "Strategy 1 in production has variants": 31,
    "older gradual rollout": 10,
    "(remoteAddress)": 6,
    "names a segment that is not in the file": 1,
    "(stickiness sessionId)": 1,
}

#: A user id no list holds: the user of a case without ``userId``.
NO_USER = "no-user-id-given"

_MARKER = re.compile(
    rb"# file: (specifications/[0-9a-z-]+\.json) "
    rb"bytes ([0-9]+) sha256 ([0-9a-f]{64})\n"
)


def corpus_parts(data: bytes) -> Tuple[bytes, List[Tuple[str, bytes]]]:
    """The header, then each file as ``(path, bytes)``; each file's size and
    sha256 are checked against its line."""
    first = _MARKER.search(data)
    assert first is not None
    header, place, parts = data[: first.start()], first.start(), []
    while place < len(data):
        found = _MARKER.match(data, place)
        assert found is not None, f"no file line at byte {place}"
        size = int(found.group(2))
        part = data[found.end() : found.end() + size]
        assert len(part) == size, found.group(1)
        assert hashlib.sha256(part).hexdigest() == found.group(3).decode(), (
            f"{found.group(1).decode()} is not the file of commit {COMMIT}"
        )
        place = found.end() + size
        parts.append((found.group(1).decode(), part))
    return header, parts


def with_controlvar_keys(features: List[Any]) -> Dict[str, str]:
    """Rename each feature whose name Controlvar's key rule refuses (the
    specification's names hold dots and capitals), in the features and the
    dependencies on them, and return the new name of each old one.

    The converter refuses such a name and never rewrites one (its own tests
    pin that); renaming here lets the case test the feature's rules."""
    renamed = {
        feature["name"]: "renamed-"
        + hashlib.sha256(feature["name"].encode("utf-8")).hexdigest()[:16]
        for feature in features
        if named_key(feature["name"]) != feature["name"]
    }
    for feature in features:
        feature["name"] = renamed.get(feature["name"], feature["name"])
        for dependency in feature.get("dependencies") or []:
            dependency["feature"] = renamed.get(
                dependency["feature"], dependency["feature"]
            )
    return renamed


def user_of(context: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
    """``(user id, attributes)`` of a case's context."""
    user_id = context.get("userId")
    return (
        user_id if isinstance(user_id, str) else NO_USER,
        dict(context.get("properties") or {}),
    )


def expected_of(case: Dict[str, Any], variant: bool) -> Optional[bool]:
    """Whether Unleash's case expects the flag on; ``None``: it does not
    say."""
    if not variant:
        return case["expectedResult"]
    return case["expectedResult"].get("feature_enabled")


def _reason(text: str) -> str:
    """The words of :data:`NOT_CONVERTED` that *text* holds, or *text*
    itself when it holds none or several (a new reason: the pin fails)."""
    found = [words for words in NOT_CONVERTED if words in text]
    return found[0] if len(found) == 1 else text


def run_corpus() -> Dict[str, Any]:
    """Every case of the corpus, sorted into what was compared, what was
    left out and why, and what answered differently."""
    header, parts = corpus_parts(CORPUS.read_bytes())
    cases = 0
    renamed_count = 0
    compared = 0
    left_out: Counter = Counter()
    not_converted: Counter = Counter()
    different = set()
    with generator._quiet_logs():
        for path, data in parts:
            name = path.rsplit("/", 1)[1]
            spec = json.loads(data)
            state = spec["state"]
            renamed = with_controlvar_keys(state["features"])
            renamed_count += len(renamed)
            conversion = convert({"production": state}, "spec", "test")
            refused = {
                note["key"]: note["reason"]
                for note in conversion.document["conversion"]["not_converted"]
                if note["kind"] == "flag"
            }
            converted = Converted(conversion.document)
            members = {
                member
                for segment in conversion.document["segments"]
                for member in segment.get("members", ())
            }
            assert NO_USER not in members
            names = {feature["name"] for feature in state["features"]}
            for variant, listed in (
                (False, spec.get("tests") or []),
                (True, spec.get("variantTests") or []),
            ):
                for case in listed:
                    cases += 1
                    key = renamed.get(case["toggleName"], case["toggleName"])
                    expected = expected_of(case, variant)
                    if key not in names:
                        left_out["no such flag"] += 1
                    elif expected is None:
                        left_out["a variant case that does not say"] += 1
                    elif key not in converted.flags:
                        left_out["not converted"] += 1
                        not_converted[_reason(refused[key])] += 1
                    elif converted.placed(key):
                        left_out["a percentage from 1 to 99"] += 1
                    else:
                        compared += 1
                        served = converted.value(key, *user_of(case["context"]))
                        if served is not expected:
                            different.add((name, case["description"]))
    return {
        "header": header.decode("utf-8"),
        "files": len(parts),
        "cases": cases,
        "renamed": renamed_count,
        "compared": compared,
        "left_out": left_out,
        "not_converted": not_converted,
        "different": different,
    }


@pytest.fixture(scope="module")
def corpus() -> Dict[str, Any]:
    return run_corpus()


def test_the_corpus_is_the_pinned_commits_files_unchanged(corpus):
    assert corpus["files"] == FILES
    header = corpus["header"]
    assert f"commit\n# {COMMIT}" in header
    assert f"\n# {AUTHORS}\n" in header
    assert "Apache-2.0" in header and "LICENSES/Apache-2.0.txt" in header
    assert "names no\n# holder" in header
    assert "joined into one file, comment lines added, otherwise\n# unchanged" in header


def test_the_corpus_is_credited_to_its_authors():
    """``reuse lint`` passes without the corpus's own annotation (``**``
    covers it), so the annotation is checked here: the last table that
    matches the file, with the authors and the licence; and NOTICE lists
    it."""
    reuse = tomllib.loads((REPOSITORY / "REUSE.toml").read_text(encoding="utf-8"))
    matching = [
        table
        for table in reuse["annotations"]
        if any(fnmatch.fnmatchcase(CORPUS_PATH, glob) for glob in table["path"])
    ]
    assert matching[-1]["path"] == [CORPUS_PATH]
    assert matching[-1]["SPDX-FileCopyrightText"] == AUTHORS
    assert matching[-1]["SPDX-License-Identifier"] == "Apache-2.0"
    notice = (REPOSITORY / "NOTICE").read_text(encoding="utf-8").splitlines()
    (line,) = [text for text in notice if text.strip().startswith(CORPUS_PATH)]
    for words in (
        "joined into one file, comment lines added, otherwise unchanged",
        "Apache-2.0",
        AUTHORS,
        "LICENSES/Apache-2.0.txt",
        COMMIT[:8],
    ):
        assert words in line


def test_every_case_is_compared_or_left_out_for_a_reason(corpus):
    print(
        f"\ncases {corpus['cases']}; renamed {corpus['renamed']}; compared "
        f"{corpus['compared']}; left out {dict(corpus['left_out'])}; not "
        f"converted {dict(corpus['not_converted'])}"
    )
    assert corpus["cases"] == CASES
    assert corpus["compared"] + sum(corpus["left_out"].values()) == CASES
    assert corpus["compared"] == COMPARED
    assert dict(corpus["left_out"]) == LEFT_OUT
    assert dict(corpus["not_converted"]) == NOT_CONVERTED
    assert corpus["renamed"] == RENAMED


def test_no_case_answers_differently(corpus):
    print(f"\ndifferent {sorted(corpus['different'])}")
    assert corpus["different"] == set()
