"""
``frontend/src/tests/fixtures/power-sample-size-vectors.json`` is what the
server computes (#2284).

The dashboard's Power Calculator computes in the browser, and
``frontend/src/tests/utils/power.test.ts`` holds it to this file exactly. That
is only worth something if the file is the server's, so it is regenerated
here, in-process, and compared byte for byte.

Regenerating alone would follow a change to the server's formula. So every
mean case is also held to statsmodels' ``NormalIndPower``, one-sided at alpha
/ 2 (the z_alpha of the power guide's The Formula, as Planning a mean says),
and every conversion case to the guide's formula written out here: a server
whose formula moves fails here even with the file regenerated.

No database, no ``.git`` and no shell, so it runs the same in a checkout, in
CI and in ``scripts/core_build.sh``'s copy.
"""

from __future__ import annotations

import itertools
import json
import math
import re
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient
from scipy.stats import norm
from statsmodels.stats.power import NormalIndPower

from backend.app.main import app
from backend.scripts import generate_power_vectors as generator

pytestmark = pytest.mark.unit

PAGE = generator.REPO_ROOT / "frontend" / "src" / "pages" / "power-calculator.tsx"

#: How far from a whole number every case's unrounded size must be, relative
#: to the size. The browser's normal quantile is an approximation (about 2e-9
#: off scipy's), which moves a size by a few billionths of itself; a case
#: closer to a whole number than this could round either way without a defect.
EDGE = 1e-8

#: How far a mean's closed form may be from statsmodels' size, relative to the
#: size. The solver's own error is about 2e-8 of n on these cases; a closed form
#: with a wrong factor, quantile or correction is off by far more.
AGREE = 1e-7


@pytest.fixture(scope="module")
def committed_text() -> str:
    assert generator.VECTORS_PATH.exists(), (
        "frontend/src/tests/fixtures/power-sample-size-vectors.json is missing; "
        "run `python -m backend.scripts.generate_power_vectors`"
    )
    return generator.VECTORS_PATH.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def cases(committed_text) -> List[Dict[str, Any]]:
    return json.loads(committed_text)["cases"]


def _sized(cases, metric_type: str) -> List[Dict[str, Any]]:
    return [
        c
        for c in cases
        if "refused" not in c and c["inputs"]["metric_type"] == metric_type
    ]


def _mean_size(inputs: Dict[str, Any]) -> float:
    """statsmodels' size for a mean: a two-sample z-test, one-sided at the
    Bonferroni-corrected alpha / 2. The oracle for each mean case's ceiling;
    its solver is not exact enough to say how far a size is from a whole
    number (see ``_mean_closed_form``)."""
    alpha = inputs["alpha"] / max(1, inputs["n_variants"] - 1)
    effect = (
        inputs["baseline_rate"]
        * inputs["minimum_detectable_effect"]
        / inputs["baseline_std"]
    )
    return float(
        NormalIndPower().solve_power(
            effect_size=effect,
            alpha=alpha / 2,
            power=inputs["power"],
            ratio=1.0,
            alternative="larger",
        )
    )


def _mean_closed_form(inputs: Dict[str, Any]) -> float:
    """The guide's formula for a mean (Planning a mean), written out:
    n = 2 * sd^2 * (z_alpha + z_power)^2 / (mean * effect)^2, at the
    Bonferroni-corrected alpha. statsmodels finds its size with a numerical
    solver whose own error reaches about 2e-8 of n on these cases, more than
    ``EDGE``, so the distance to a whole number is measured here instead."""
    alpha = inputs["alpha"] / max(1, inputs["n_variants"] - 1)
    z_alpha = norm.ppf(1 - alpha / 2)
    z_power = norm.ppf(inputs["power"])
    difference = inputs["baseline_rate"] * inputs["minimum_detectable_effect"]
    return float(
        2 * inputs["baseline_std"] ** 2 * (z_alpha + z_power) ** 2 / difference**2
    )


def _conversion_size(inputs: Dict[str, Any]) -> float:
    """The guide's formula (The Formula: Fleiss, the null's variance pooled,
    the alternative's not), two-sided at the Bonferroni-corrected alpha."""
    alpha = inputs["alpha"] / max(1, inputs["n_variants"] - 1)
    p1 = inputs["baseline_rate"]
    p2 = p1 + p1 * inputs["minimum_detectable_effect"]
    p_bar = (p1 + p2) / 2
    z_alpha = norm.ppf(1 - alpha / 2)
    z_power = norm.ppf(inputs["power"])
    return float(
        (
            z_alpha * math.sqrt(2 * p_bar * (1 - p_bar))
            + z_power * math.sqrt(p1 * (1 - p1) + p2 * (1 - p2))
        )
        ** 2
        / (p2 - p1) ** 2
    )


def _unrounded(inputs: Dict[str, Any]) -> float:
    if inputs["metric_type"] == "mean":
        return _mean_closed_form(inputs)
    return _conversion_size(inputs)


def test_the_committed_vectors_are_what_the_server_computes(committed_text):
    moved = generator.drift(generator.build_vectors(), committed_text)
    assert moved == [], (
        "power-sample-size-vectors.json is not what the server computes: run "
        "`python -m backend.scripts.generate_power_vectors`, then see whether "
        "the browser still agrees (power.test.ts)\n" + "\n".join(moved[:20])
    )


def test_each_mean_case_is_statsmodels_rounded_up(cases):
    sized = _sized(cases, "mean")
    assert len(sized) >= 50, len(sized)
    wrong = []
    for case in sized:
        expected = math.ceil(_mean_size(case["inputs"]))
        total = expected * case["inputs"]["n_variants"]
        if (case["per_variant"], case["total"]) != (expected, total):
            wrong.append(
                f"{case['name']!r}: {case['per_variant']}/{case['total']}, "
                f"statsmodels {expected}/{total}"
            )
    assert not wrong, "\n".join(wrong)


def test_each_conversion_case_is_the_guides_formula_rounded_up(cases):
    sized = _sized(cases, "proportion")
    assert len(sized) >= 10, len(sized)
    wrong = []
    for case in sized:
        expected = math.ceil(_conversion_size(case["inputs"]))
        total = expected * case["inputs"]["n_variants"]
        if (case["per_variant"], case["total"]) != (expected, total):
            wrong.append(
                f"{case['name']!r}: {case['per_variant']}/{case['total']}, "
                f"the formula {expected}/{total}"
            )
    assert not wrong, "\n".join(wrong)


def test_no_case_is_on_a_rounding_edge(cases):
    """Each case's unrounded size is at least 1e-8 of itself from a whole
    number, so the browser's quantile cannot round it the other way. A mean's
    size comes from the closed form, not from statsmodels' solver, and the
    closed form must agree with statsmodels to 1e-7 of n."""
    near = []
    apart = []
    for case in cases:
        if "refused" in case:
            continue
        n = _unrounded(case["inputs"])
        if case["inputs"]["metric_type"] == "mean":
            solved = _mean_size(case["inputs"])
            if abs(n - solved) > AGREE * n:
                apart.append(
                    f"{case['name']!r}: closed form {n!r}, statsmodels {solved!r}"
                )
        if abs(n - round(n)) < EDGE * n:
            near.append(f"{case['name']!r}: {n!r}")
    assert not apart, "the closed form and statsmodels disagree:\n" + "\n".join(apart)
    assert not near, "these sit on a rounding edge; choose other inputs:\n" + "\n".join(
        near
    )


def _page_options(select_id: str) -> List[float]:
    source = PAGE.read_text(encoding="utf-8")
    select = re.search(r'<select\s+id="%s".*?</select>' % select_id, source, re.S)
    assert select, f"power-calculator.tsx has no <select id={select_id!r}>"
    return sorted(
        float(v) for v in re.findall(r"<option value=\{([0-9.]+)\}", select.group(0))
    )


def test_the_cases_cover_every_option_the_page_offers(cases):
    """The page's mean default has a case at every significance level, power
    and variant count the page offers, read from the page itself."""
    alphas = _page_options("power-alpha")
    powers = _page_options("power-power")
    variants = [int(v) for v in _page_options("power-variants")]
    assert (len(alphas), len(powers), len(variants)) == (3, 4, 4), (
        alphas,
        powers,
        variants,
    )
    planned = {
        (c["inputs"]["alpha"], c["inputs"]["power"], c["inputs"]["n_variants"])
        for c in _sized(cases, "mean")
        if c["inputs"]["baseline_rate"] == generator.MEAN_DEFAULT["baseline_rate"]
        and c["inputs"]["baseline_std"] == generator.MEAN_DEFAULT["baseline_std"]
        and c["inputs"]["minimum_detectable_effect"] == generator.MDE_DEFAULT
    }
    missing = [
        combination
        for combination in itertools.product(alphas, powers, variants)
        if combination not in planned
    ]
    assert not missing, f"no case for the page's mean default at {missing}"


def test_every_refusal_is_a_422_and_a_range_one_says_so(cases):
    """What the API answers each refused case: 422, and for one whose numbers
    leave floating-point range, the sentence the browser shows."""
    refused = [c for c in cases if "refused" in c]
    kinds = sorted(c["refused"] for c in refused)
    assert kinds == ["range"] * 4 + ["value"] * 5, kinds
    client = TestClient(app, raise_server_exceptions=True)
    message = json.loads(generator.render(generator.build_vectors()))[
        "out_of_range_message"
    ]
    wrong = []
    for case in refused:
        response = client.post("/api/v1/power/sample-size", json=case["inputs"])
        if response.status_code != 422:
            wrong.append(f"{case['name']!r}: {response.status_code} {response.text}")
        elif case["refused"] == "range" and response.json()["detail"] != message:
            wrong.append(f"{case['name']!r}: {response.json()['detail']!r}")
    assert not wrong, "\n".join(wrong)
