"""No published local evaluator reads ruleset schema 2.

``GET /api/v1/sdk/ruleset?schema=2`` (beta) serves a second format, which
``ruleset-vectors-2.json`` holds. The published releases ask for schema 1 and
must never evaluate from a schema 2 document: each one fed it reports the
refusal by format that ``published-sdks.json``'s ``format-refused`` expectation
declares, keeps its baseline, and so asks the server about every flag. The same
gate as ``test_published_ruleset.py``'s P4, over the real schema 2 document
rather than a planted number.

The release legs need the network (the npm and PyPI file hosts) and node, and
do not skip. The first two tests need neither.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "published_sdks", Path(__file__).parent / "published_sdks.py"
)
if "published_sdks" in sys.modules:
    ps = sys.modules["published_sdks"]
else:
    ps = importlib.util.module_from_spec(_spec)
    sys.modules["published_sdks"] = ps  # dataclasses look their module up here
    _spec.loader.exec_module(ps)

regression = pytest.mark.regression

ARTEFACTS = ps.load_pins()
IDS = [f"{a.language}-{a.version}" for a in ARTEFACTS]
VECTORS_2 = json.loads(ps.VECTORS_2_PATH.read_text(encoding="utf-8"))
REFUSAL = '(schema 2, bucketing "md5-mod100-v1")'


@regression
def test_the_schema_2_vectors_are_schema_2():
    """What the release legs below feed: a document whose format no published
    release knows. A copy that said schema 1 would be loaded and read, with
    fields those releases do not evaluate."""
    ruleset = VECTORS_2["ruleset"]
    assert VECTORS_2["schema"] == ruleset["schema"] == 2
    assert ruleset["split_bucketing"] == "md5-mod100-split-v1"
    assert VECTORS_2["counts"]["must_local"] > 0


def _report(artefact, extraction, loaded):
    """What a harness prints for *artefact*: the schema 2 document loaded, or
    refused by its format."""
    module = {"js": "package/dist/local.js", "python": "controlvar/local.py"}
    local = str(extraction / module[artefact.language])
    server = (
        {"ready": True, "version": VECTORS_2["ruleset"]["version"], "error": None}
        if loaded
        else {
            "ready": False,
            "version": ps.BASELINE_VERSION,
            "error": f"{ps.FORMAT_REFUSAL} {REFUSAL}",
        }
    )
    return {
        "identity": {
            "modules": [local],
            "local_module": local,
            "package": artefact.package,
            "version": artefact.version,
        },
        "steps": [
            {
                "label": "baseline",
                "version": ps.BASELINE_VERSION,
                "sentinel": ps.SENTINEL_ON,
            },
            {"label": "server", **server},
            {
                "label": "sentinel-off",
                "version": ps.OFF_VERSION,
                "sentinel": ps.SENTINEL_OFF,
            },
        ],
    }


@regression
def test_the_gate_refuses_a_release_that_loads_schema_2(tmp_path):
    """The judgement itself, offline: a refusal by format passes as declared,
    and a release that loaded the document fails, naming the version."""
    artefact = ARTEFACTS[0].replace(expectation="format-refused")
    extraction = tmp_path / "artefact"
    ps.check_report(
        artefact, extraction, _report(artefact, extraction, False), VECTORS_2
    )
    with pytest.raises(ps.GateError, match="expects 'format-refused', but it loaded"):
        ps.check_report(
            artefact, extraction, _report(artefact, extraction, True), VECTORS_2
        )


@pytest.fixture(scope="session")
def fetched(tmp_path_factory):
    """The verified bytes of an artefact, downloaded once per session."""
    cache = tmp_path_factory.mktemp("published-artefacts-schema-2")
    failures = {}

    def get(artefact):
        key = (artefact.url, artefact.digest)
        if key in failures:
            raise ps.GateError(failures[key])
        try:
            return ps.fetch(artefact, cache)
        except ps.GateError as exc:
            failures[key] = str(exc)
            raise

    return get


@regression
@pytest.mark.parametrize("artefact", ARTEFACTS, ids=IDS)
def test_every_published_release_refuses_the_schema_2_vectors(
    artefact, fetched, tmp_path
):
    extraction = tmp_path / "artefact"
    root = ps.extract(artefact, fetched(artefact), extraction)
    report = ps.run_harness(
        artefact, root, tmp_path / "cwd", ps.gate_config(ps.VECTORS_2_PATH)
    )
    declared = artefact.replace(expectation="format-refused")
    ps.check_report(declared, extraction, report, VECTORS_2)
    accepted = artefact.replace(expectation="accepted")
    with pytest.raises(ps.GateError) as failure:
        ps.check_report(accepted, extraction, report, VECTORS_2)
    assert "refused by format" in str(failure.value)
    assert REFUSAL in str(failure.value)
