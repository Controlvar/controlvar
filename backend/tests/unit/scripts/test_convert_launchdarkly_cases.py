"""
LaunchDarkly's own evaluation cases through the converter (#2216, beta).

``fixtures/launchdarkly/sdk-test-harness-server-side-eval.yml`` holds the 43
files of ``data/data-files/server-side-eval/`` of launchdarkly/sdk-test-harness
at a pinned commit, joined, each after a line with its path, size and sha256
(a byte changed fails here). Each file is expanded as the harness expands it
(``data/substitutions.go``): constants and parameters are substituted on the
YAML text, in three passes, before it is parsed, and it is parsed as YAML 1.2
(``on`` is a key, not ``true``). Each copy's ``sdkData`` is converted as the
production file of a project named ``harness``, and every evaluation is run
through the flag service as ``/feature-flags/evaluate`` runs it; the value
served must be the value LaunchDarkly's case expects.

Two things are changed in each copy's data before it is converted, so that
the cases test the rules rather than what the converter refuses by design
(its own tests pin both refusals): a flag whose key Controlvar's key rule
refuses is renamed, with its cases and prerequisites
(:func:`with_controlvar_keys`), and a flag with no off variation gets one
(:func:`with_off_variations`).

Cases left out, each class counted from the file:

* the flag is not converted (counted by the converter's reason);
* the flag, or a flag it requires, places users by a percentage or a split,
  which places users differently by design;
* the context is not one user (another kind, or several);
* the file is for SDKs with typed calls (``requireCapability``);
* the flag had no off variation and the case is answered from it (the
  flag is off, or a prerequisite failed): LaunchDarkly then serves the
  caller's default.

Every other case is compared. The ones that answer differently are listed
exactly in :data:`DIFFERENT`, by class: an attribute whose value is a list, a
value of another type than the rule's, a version written with fewer than
three parts or with a ``v`` before it. The converter's fixed warning names
the three.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import math
import re
import tomllib
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest
import yaml

from backend.app.core.flag_values import values_equal
from backend.app.services.flag_document import named_key
from backend.scripts import generate_ruleset_vectors as generator
from backend.scripts.convert_launchdarkly import convert
from backend.tests.unit.scripts.test_convert_flags import Converted

REPOSITORY = Path(__file__).resolve().parents[4]
CORPUS = (
    Path(__file__).parent
    / "fixtures"
    / "launchdarkly"
    / "sdk-test-harness-server-side-eval.yml"
)
CORPUS_PATH = "backend/tests/unit/scripts/fixtures/launchdarkly/" + CORPUS.name
COMMIT = "5d9bd5a882c49455916e37840f9f71bd2137a21f"
COPYRIGHT = "Copyright 2021 Catamorphic, Co."

#: What the pinned commit holds, as this expander reads it.
FILES = 43
COPIES = 422
EVALUATIONS = 991
#: The cases whose flag is in no copy's data: LaunchDarkly answers the
#: caller's default.
ABSENT = 18

#: The cases that answer differently, by the class the converter's fixed
#: warning names; each ``(file, copy, case name)``, the copy counted from 0
#: in the order the harness expands the file.
DIFFERENT: Dict[str, frozenset] = {
    "list": frozenset(
        {
            (
                "negation-and-iteration.yml",
                3,
                "match if expression matches any of multiple context values with single clause value",
            ),
            (
                "negation-and-iteration.yml",
                4,
                "negated, non-match if expression matches any of multiple context values with single clause value",
            ),
            (
                "negation-and-iteration.yml",
                5,
                "match if expression matches any of multiple context values with any of multiple clause values",
            ),
            (
                "negation-and-iteration.yml",
                6,
                "negated, non-match if expression matches any of multiple context values with any of multiple clause values",
            ),
            (
                "operators-equality.yml",
                0,
                "user with multiple values matches clause with single value",
            ),
            (
                "operators-equality.yml",
                1,
                "user with multiple values matches clause with single value",
            ),
            (
                "operators-equality.yml",
                2,
                "user with multiple values matches clause with single value",
            ),
            (
                "operators-equality.yml",
                3,
                "user with multiple values matches clause with single value",
            ),
            (
                "operators-equality.yml",
                4,
                "user with multiple values matches clause with single value",
            ),
            ("operators-string.yml", 0, "[prefix] startsWith prefix"),
            ("operators-string.yml", 1, "[prefixabc] startsWith prefix"),
            ("operators-string.yml", 4, "[suffix] endsWith suffix"),
            ("operators-string.yml", 5, "[abcsuffix] endsWith suffix"),
            ("operators-string.yml", 12, "[matchThisName] matches ^[A-Za-z]+"),
            ("operators-string.yml", 20, "[99] contains 99"),
            ("operators-string.yml", 21, "[99] matches 99"),
        }
    ),
    "type": frozenset(
        {
            (
                "operators-equality-bool-number.yml",
                0,
                "boolean true does not match integer clause value 1",
            ),
            (
                "operators-equality-bool-number.yml",
                1,
                "boolean true does not match double clause value 1.0",
            ),
            (
                "operators-equality-bool-number.yml",
                2,
                "boolean false does not match integer clause value 0",
            ),
            (
                "operators-equality-bool-number.yml",
                3,
                "boolean false does not match double clause value 0.0",
            ),
            (
                "operators-equality-bool-number.yml",
                4,
                "integer 1 does not match boolean clause value true",
            ),
            (
                "operators-equality-bool-number.yml",
                5,
                "integer 0 does not match boolean clause value false",
            ),
            (
                "operators-equality-bool-number.yml",
                6,
                "double 1.0 does not match boolean clause value true",
            ),
            (
                "operators-equality-bool-number.yml",
                7,
                "integer 1 does not match clause listing boolean and numeric values",
            ),
            (
                "operators-equality-bool-number.yml",
                8,
                "boolean true does not match clause listing numeric values",
            ),
            (
                "operators-equality-strict-strings-and-numbers.yml",
                0,
                "string 1 does not match number 1",
            ),
            (
                "operators-equality-strict-strings-and-numbers.yml",
                1,
                "number 1 does not match string 1",
            ),
            (
                "operators-equality-strict-strings-and-numbers.yml",
                2,
                "string 1.5 does not match number 1.5",
            ),
            (
                "operators-equality-strict-strings-and-numbers.yml",
                5,
                "string 0 does not match boolean false",
            ),
            (
                "operators-equality-strict-strings-and-numbers.yml",
                8,
                "string true does not match boolean true",
            ),
            (
                "operators-equality-strict-strings-and-numbers.yml",
                19,
                "string 007 does not match any numerically equal value in a list",
            ),
            ("operators-numeric.yml", 16, "99 lessThan 100"),
            ("operators-numeric.yml", 17, "100 lessThanOrEqual 100"),
            ("operators-numeric.yml", 18, "101 greaterThan 100"),
            ("operators-numeric.yml", 19, "100 greaterThanOrEqual 100"),
            ("operators-string.yml", 18, "99 startsWith 99"),
            ("operators-string.yml", 19, "99 endsWith 99"),
            ("operators-string.yml", 20, "99 contains 99"),
            ("operators-string.yml", 21, "99 matches 99"),
        }
    ),
    "version": frozenset(
        {
            ("operators-semver-bad-syntax.yml", 1, "v2.0.0 semVerEqual 2.0.0 fails"),
            ("operators-semver-equal.yml", 1, "2.0 semVerEqual 2.0.0 passes"),
            ("operators-semver-equal.yml", 2, "2 semVerEqual 2.0.0 passes"),
            ("operators-semver-equal.yml", 5, "2.0-rc semVerEqual 2.0.0-rc passes"),
            ("operators-semver-equal.yml", 6, "2-rc semVerEqual 2.0.0-rc passes"),
            ("operators-semver-unequal.yml", 1, "1.0 semVerLessThan 2.0 passes"),
            ("operators-semver-unequal.yml", 1, "2.0 semVerGreaterThan 1.0 passes"),
            ("operators-semver-unequal.yml", 2, "1 semVerLessThan 2 passes"),
            ("operators-semver-unequal.yml", 2, "2 semVerGreaterThan 1 passes"),
            ("operators-semver-unequal.yml", 4, "2.0 semVerLessThan 2.1 passes"),
            ("operators-semver-unequal.yml", 4, "2.1 semVerGreaterThan 2.0 passes"),
        }
    ),
}

_MARKER = re.compile(
    rb"# file: (data/data-files/server-side-eval/[a-z0-9-]+\.yml) "
    rb"bytes ([0-9]+) sha256 ([0-9a-f]{64})\n"
)


def corpus_parts(data: bytes) -> Tuple[bytes, List[Tuple[str, bytes]]]:
    """The header, then each file as ``(path, bytes)``; each file's size and
    sha256 are checked against its line."""
    first = _MARKER.search(data)
    assert first is not None
    start = first.start()
    header, place, parts = data[:start], start, []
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
        if not part.endswith(b"\n"):
            assert data[place : place + 1] == b"\n"
            place += 1
        parts.append((found.group(1).decode(), part))
    return header, parts


# --- YAML 1.2, as the harness's parser reads it ------------------------------


class Core(yaml.SafeLoader):
    """YAML 1.2's core schema: ``on`` and ``yes`` are text, ``1e5`` is a
    number, ``017`` is seventeen, and no timestamp is read."""


Core.yaml_implicit_resolvers = {}
for _tag, _pattern, _first in (
    ("null", r"^(?:~|null|Null|NULL|)$", ["~", "n", "N", ""]),
    ("bool", r"^(?:true|True|TRUE|false|False|FALSE)$", list("tTfF")),
    ("int", r"^(?:[-+]?[0-9]+|0o[0-7]+|0x[0-9a-fA-F]+)$", list("-+0123456789")),
    (
        "float",
        r"^(?:[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?"
        r"|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))$",
        list("-+0123456789."),
    ),
    ("merge", r"^(?:<<)$", ["<"]),
):
    Core.add_implicit_resolver(
        f"tag:yaml.org,2002:{_tag}", re.compile(_pattern), _first
    )


def _core_int(loader: Core, node: yaml.Node) -> int:
    text = loader.construct_scalar(node)
    if text.startswith("0o"):
        return int(text[2:], 8)
    if text.startswith("0x"):
        return int(text[2:], 16)
    return int(text, 10)


def _core_float(loader: Core, node: yaml.Node) -> float:
    text = loader.construct_scalar(node).lower()
    if text.endswith(".inf"):
        return -math.inf if text.startswith("-") else math.inf
    if text == ".nan":
        return math.nan
    return float(text)


Core.add_constructor("tag:yaml.org,2002:int", _core_int)
Core.add_constructor("tag:yaml.org,2002:float", _core_float)


def load(text: str) -> Any:
    return yaml.load(text, Loader=Core)


# --- data/substitutions.go ----------------------------------------------------


def _typed(value: Any) -> str:
    """A value as the harness writes it into the text: JSON, a whole number
    without a fraction."""
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e21:
        return str(int(value))
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _replaced(text: str, values: Dict[str, Any]) -> str:
    text = text.replace("\\u003c", "<").replace("\\u003e", ">")
    for name, value in values.items():
        typed = _typed(value)
        text = text.replace(f'"<{name}>"', typed)
        text = text.replace(f"<{name}>", value if isinstance(value, str) else typed)
    return text


def _parameter_sets(parameters: List[Any]) -> List[Dict[str, Any]]:
    if not parameters:
        return []
    if isinstance(parameters[0], dict):
        return list(parameters)
    lists = parameters
    indices = [0] * len(lists)
    sets = []
    while True:
        merged: Dict[str, Any] = {}
        for place, options in enumerate(lists):
            merged.update(options[indices[place]])
        sets.append(merged)
        position = 0
        while position < len(lists):
            indices[position] += 1
            if indices[position] < len(lists[position]):
                break
            indices[position] = 0
            position += 1
        if position == len(lists):
            return sets


def expand(text: str) -> List[str]:
    """The copies of one file, as texts (``expandSubstitutions``)."""
    head = load(text) or {}
    constants = head.get("constants") or {}
    parameters = head.get("parameters") or []
    if not constants and not parameters:
        return [text]
    sets = _parameter_sets(parameters)
    if not sets:
        return [_replaced(text, constants)]
    return [
        _replaced(_replaced(_replaced(text, constants), values), constants)
        for values in sets
    ]


# --- evaluating a converted document -----------------------------------------


def _json(value: Any) -> Any:
    """What a JSON file holds for *value*."""
    return json.loads(json.dumps(value))


def user_of(context: Any) -> Optional[Tuple[str, Dict[str, Any]]]:
    """``(user id, attributes)`` of a context that is one user, else
    ``None``. The old user shape's ``custom`` attributes are attributes."""
    if not isinstance(context, dict):
        return None
    kind = context.get("kind")
    if kind is None:
        attributes = {
            name: value
            for name, value in context.items()
            if name not in ("key", "custom", "secondary", "privateAttributeNames")
        }
        attributes.update(context.get("custom") or {})
    elif kind == "user":
        attributes = {
            name: value
            for name, value in context.items()
            if name not in ("kind", "key", "_meta")
        }
    else:
        return None
    key = context.get("key")
    if not isinstance(key, str):
        return None
    return key, attributes


def with_off_variations(flags: Dict[str, Any]) -> set:
    """Give each flag with no off variation one, and return their keys.

    The converter refuses a flag with none (Controlvar has an off value; an
    SDK there would serve the caller's own default). Most of the harness's
    flags have none, because their cases never turn them off, so each gets
    one here: a boolean flag its ``false``, another its last variation. A case
    LaunchDarkly answers from the missing off variation (the flag is off, or
    a prerequisite failed) is then left out: its answer is the caller's
    default, which no document holds."""
    supplied = set()
    for key, flag in flags.items():
        if not isinstance(flag, dict) or flag.get("offVariation") is not None:
            continue
        variations = flag.get("variations")
        if not isinstance(variations, list) or not variations:
            continue
        if all(isinstance(v, bool) for v in variations):
            if False not in variations:
                continue
            flag["offVariation"] = variations.index(False)
        else:
            flag["offVariation"] = len(variations) - 1
        supplied.add(key)
    return supplied


def with_controlvar_keys(flags: Dict[str, Any]) -> Dict[str, str]:
    """Rename each flag whose key Controlvar's key rule refuses (the
    harness's keys are often camelCase), in the flags and their
    prerequisites, and return the new key of each old one.

    The converter refuses such a key and never rewrites one (its own tests
    pin that); renaming here lets the case test the flag's rules."""
    renamed = {
        key: "renamed-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
        for key in flags
        if named_key(key) != key
    }
    for old, new in renamed.items():
        flag = flags.pop(old)
        if isinstance(flag, dict) and "key" in flag:
            flag["key"] = new
        flags[new] = flag
    for flag in flags.values():
        if isinstance(flag, dict) and isinstance(flag.get("prerequisites"), list):
            for prerequisite in flag["prerequisites"]:
                if (
                    isinstance(prerequisite, dict)
                    and prerequisite.get("key") in renamed
                ):
                    prerequisite["key"] = renamed[prerequisite["key"]]
    return renamed


def _from_off_variation(case: Dict[str, Any]) -> bool:
    reason = (case.get("expect") or {}).get("reason") or {}
    return reason.get("kind") in ("OFF", "PREREQUISITE_FAILED")


def run_corpus() -> Dict[str, Any]:
    """Every case of the corpus, sorted into what was compared, what was
    left out and why, and what answered differently."""
    header, parts = corpus_parts(CORPUS.read_bytes())
    copies = evaluations = 0
    left_out: Counter = Counter()
    not_converted: Counter = Counter()
    compared = 0
    different = set()
    with generator._quiet_logs():
        for path, data in parts:
            name = path.rsplit("/", 1)[1]
            for copy, text in enumerate(expand(data.decode("utf-8"))):
                copies += 1
                assert "<" + "NAME>" not in text
                suite = load(text)
                cases = suite.get("evaluations") or []
                evaluations += len(cases)
                if suite.get("requireCapability"):
                    left_out["typed calls"] += len(cases)
                    continue
                sdk = _json(suite.get("sdkData") or {})
                flags = sdk.get("flags") or {}
                # Some files give flags as JSON text, as the SDK reads it.
                for name, raw in (sdk.get("rawFlags") or {}).items():
                    flags[name] = json.loads(raw)
                renamed = with_controlvar_keys(flags)
                supplied = with_off_variations(flags)
                files = {
                    "production": {
                        "flags": flags,
                        "segments": sdk.get("segments") or {},
                    }
                }
                conversion = convert(files, "harness", "test")
                refused = {
                    note["key"]: note["reason"]
                    for note in conversion.document["conversion"]["not_converted"]
                    if note["kind"] == "flag"
                }
                converted = Converted(conversion.document)
                for case in cases:
                    user = user_of(case.get("context"))
                    key = renamed.get(case["flagKey"], case["flagKey"])
                    if user is None:
                        left_out["not one user"] += 1
                    elif key in supplied and _from_off_variation(case):
                        left_out["the caller's default (no off variation)"] += 1
                    elif key not in converted.flags:
                        left_out["not converted"] += 1
                        not_converted[refused.get(key, "not in the SDK data")] += 1
                    elif converted.placed(key):
                        left_out["percentage or split"] += 1
                    else:
                        compared += 1
                        served = converted.value(key, *user)
                        expected = _json(case["expect"]["value"])
                        if not values_equal(served, expected):
                            different.add((name, copy, case["name"]))
    return {
        "header": header.decode("utf-8"),
        "files": len(parts),
        "copies": copies,
        "evaluations": evaluations,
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
    assert f"commit\n# {COMMIT}" in corpus["header"]
    assert COPYRIGHT in corpus["header"]
    assert "otherwise\n# unchanged" in corpus["header"]


def test_the_corpus_is_credited_to_its_authors():
    """``reuse lint`` passes without the corpus's own annotation (``**``
    covers it), so the annotation is checked here: the last table that
    matches the file, with LaunchDarkly's copyright and licence; and NOTICE
    lists it."""
    reuse = tomllib.loads((REPOSITORY / "REUSE.toml").read_text(encoding="utf-8"))
    matching = [
        table
        for table in reuse["annotations"]
        if any(fnmatch.fnmatchcase(CORPUS_PATH, glob) for glob in table["path"])
    ]
    assert matching[-1]["path"] == [CORPUS_PATH]
    assert matching[-1]["SPDX-FileCopyrightText"] == "2021 Catamorphic, Co."
    assert matching[-1]["SPDX-License-Identifier"] == "Apache-2.0"
    notice = (REPOSITORY / "NOTICE").read_text(encoding="utf-8").splitlines()
    (line,) = [text for text in notice if text.strip().startswith(CORPUS_PATH)]
    for words in (
        "joined into one file, comment lines added, otherwise unchanged",
        "Apache-2.0",
        COPYRIGHT,
        "LICENSES/Apache-2.0.txt",
    ):
        assert words in line


def test_the_corpus_expands_as_the_harness_does(corpus):
    assert (corpus["copies"], corpus["evaluations"]) == (COPIES, EVALUATIONS)


def test_every_case_is_compared_or_left_out_for_a_reason(corpus):
    print(
        f"\ncompared {corpus['compared']}; left out {dict(corpus['left_out'])}; "
        f"not converted {dict(corpus['not_converted'])}"
    )
    assert (
        corpus["compared"] + sum(corpus["left_out"].values()) == corpus["evaluations"]
    )
    assert corpus["not_converted"]["not in the SDK data"] == ABSENT
    assert corpus["compared"] > 0


def test_only_the_listed_cases_answer_differently(corpus):
    listed = frozenset().union(*DIFFERENT.values())
    print(f"\ndifferent {sorted(corpus['different'])}")
    assert corpus["different"] == listed
