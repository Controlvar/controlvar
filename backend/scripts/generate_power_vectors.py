"""
Generate ``frontend/src/tests/fixtures/power-sample-size-vectors.json``: the
Power Calculator's sample sizes as the server computes them (#2284).

The dashboard's Power Calculator computes in the browser
(``frontend/src/utils/power.ts``, a transcription of
``PowerCalculatorService``), so nothing at run time checks it against the
server. These vectors do: each case calls
``PowerCalculatorService().compute_sample_size(**inputs)`` and records
``per_variant`` and ``total``, or, when the service refuses the inputs,
``refused``: ``"value"`` for a ``ValueError`` (``POST /api/v1/power/sample-size``
answers 422 with its message) and ``"range"`` for an ``OverflowError`` (422
with :data:`OUT_OF_RANGE_MESSAGE`, also recorded here).
``frontend/src/tests/utils/power.test.ts`` holds the browser to every case
exactly: the same whole numbers, a throw for every refusal, and that sentence
for a ``range`` one.

The cases:

* conversion rates: the guide's example and the dashboard journey's other
  five inputs, and four more from the browser test's history;
* means: every significance level, power and variant count the page offers,
  at the page's mean default (45, standard deviation 12, effect 10%); the
  guide's example (effect 5%); the API journey's mean (0.2, 0.1); and a
  revenue, a count and a duration per user;
* refusals: a mean of 0 and of -5, no standard deviation, a standard
  deviation of 0 and of -1, and four whose numbers leave floating-point range
  (a standard deviation of 1e200 or 1e-200, a mean of 1e300 or 1e-200).

The file holds inputs, whole numbers and names, never an unrounded size, so
it is the same on every platform. No case's unrounded size is within 1e-8 of
itself of a whole number (``test_power_vectors.py``), and the browser's normal
quantile moves a size by a few billionths of itself at most, so it cannot
round any of them the other way.

Usage (from the repository root, venv active):

    python -m backend.scripts.generate_power_vectors          # rewrite the file
    python -m backend.scripts.generate_power_vectors --check  # exit 1 on drift

``backend/tests/unit/scripts/test_power_vectors.py`` runs the same comparison
in every backend job (no database, no ``.git``), and holds every mean case to
statsmodels as well, so a change to the server's formula fails there even when
the file is regenerated with it.
"""

from __future__ import annotations

import argparse
import itertools
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from backend.app.api.v1.endpoints.power_calculator import OUT_OF_RANGE_MESSAGE
from backend.app.services.power_calculator_service import PowerCalculatorService

REPO_ROOT = Path(__file__).resolve().parents[2]
VECTORS_PATH = (
    REPO_ROOT
    / "frontend"
    / "src"
    / "tests"
    / "fixtures"
    / "power-sample-size-vectors.json"
)

#: The options the page offers (power-calculator.tsx); the test reads the page
#: and fails if these fall behind it.
ALPHAS = (0.01, 0.05, 0.10)
POWERS = (0.70, 0.80, 0.90, 0.95)
VARIANTS = (2, 3, 4, 5)

#: The page's mean default: Baseline Mean per User, Standard Deviation per
#: User, and the effect slider's default.
MEAN_DEFAULT = {"baseline_rate": 45.0, "baseline_std": 12.0}
MDE_DEFAULT = 0.10


def _proportion(
    baseline: float, mde: float, alpha: float, power: float, variants: int
) -> Dict[str, Any]:
    return {
        "baseline_rate": baseline,
        "minimum_detectable_effect": mde,
        "alpha": alpha,
        "power": power,
        "n_variants": variants,
        "metric_type": "proportion",
    }


def _mean(
    baseline: float,
    std: Optional[float],
    mde: float,
    alpha: float = 0.05,
    power: float = 0.80,
    variants: int = 2,
) -> Dict[str, Any]:
    inputs: Dict[str, Any] = {
        "baseline_rate": baseline,
        "minimum_detectable_effect": mde,
        "alpha": alpha,
        "power": power,
        "n_variants": variants,
        "metric_type": "mean",
    }
    if std is not None:
        inputs["baseline_std"] = std
    return inputs


#: ``(name, inputs)``, in the file's order.
CASES: List[Tuple[str, Dict[str, Any]]] = [
    # Conversion rates. The first six are the dashboard journey's inputs.
    ("conversion: the guide's example", _proportion(0.05, 0.10, 0.05, 0.80, 2)),
    ("conversion: alpha 0.01, power 0.90", _proportion(0.05, 0.10, 0.01, 0.90, 2)),
    ("conversion: baseline 20%, effect 5%", _proportion(0.20, 0.05, 0.05, 0.90, 2)),
    ("conversion: three variants", _proportion(0.10, 0.20, 0.01, 0.80, 3)),
    ("conversion: four variants", _proportion(0.30, 0.15, 0.05, 0.80, 4)),
    ("conversion: the page's smallest inputs", _proportion(0.01, 0.01, 0.05, 0.80, 2)),
    ("conversion: four variants at 5%", _proportion(0.05, 0.10, 0.05, 0.80, 4)),
    (
        "conversion: alpha 0.01, power 0.90, baseline 20%",
        _proportion(0.2, 0.05, 0.01, 0.90, 2),
    ),
    ("conversion: power 0.95, three variants", _proportion(0.5, 0.2, 0.05, 0.95, 3)),
    ("conversion: baseline 1%, effect 50%", _proportion(0.01, 0.5, 0.05, 0.80, 2)),
    # Means.
    ("mean: the guide's example", _mean(45.0, 12.0, 0.05)),
    ("mean: the API journey's mean", _mean(0.2, 0.1, 0.10)),
    ("mean: revenue per user", _mean(31.75, 84.2, 0.03)),
    ("mean: events per user", _mean(2.4, 3.1, 0.05, power=0.90, variants=3)),
    ("mean: seconds per user", _mean(412.5, 610.0, 0.02, alpha=0.10, variants=5)),
    *[
        (
            f"mean: the page's default at alpha {alpha:.2f}, power {power:.2f}, "
            f"{variants} variants",
            _mean(
                MEAN_DEFAULT["baseline_rate"],
                MEAN_DEFAULT["baseline_std"],
                MDE_DEFAULT,
                alpha,
                power,
                variants,
            ),
        )
        for alpha, power, variants in itertools.product(ALPHAS, POWERS, VARIANTS)
    ],
    # Refusals.
    ("refused: a mean of 0", _mean(0.0, 12.0, 0.10)),
    ("refused: a mean of -5", _mean(-5.0, 12.0, 0.10)),
    ("refused: no standard deviation", _mean(45.0, None, 0.10)),
    ("refused: a standard deviation of 0", _mean(45.0, 0.0, 0.10)),
    ("refused: a standard deviation of -1", _mean(45.0, -1.0, 0.10)),
    ("refused: a standard deviation of 1e200", _mean(45.0, 1e200, 0.10)),
    ("refused: a standard deviation of 1e-200", _mean(45.0, 1e-200, 0.10)),
    ("refused: a mean of 1e300", _mean(1e300, 12.0, 0.10)),
    ("refused: a mean of 1e-200", _mean(1e-200, 12.0, 0.10)),
]


def _answer(inputs: Dict[str, Any]) -> Dict[str, Any]:
    """What the service answers: the sizes, or the kind of refusal."""
    # A size that leaves floating-point range divides by zero or overflows in
    # numpy first; the service then refuses it, which is what is recorded.
    with np.errstate(divide="ignore", over="ignore", invalid="ignore"):
        try:
            result = PowerCalculatorService().compute_sample_size(**inputs)
        except OverflowError:
            return {"refused": "range"}
        except ValueError:
            return {"refused": "value"}
    return {"per_variant": result.per_variant, "total": result.total}


def build_vectors() -> Dict[str, Any]:
    return {
        "generated_by": "python -m backend.scripts.generate_power_vectors",
        "out_of_range_message": OUT_OF_RANGE_MESSAGE,
        "cases": [
            {"name": name, "inputs": inputs, **_answer(inputs)}
            for name, inputs in CASES
        ],
    }


def render(vectors: Dict[str, Any]) -> str:
    return (
        json.dumps(
            vectors, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False
        )
        + "\n"
    )


def drift(vectors: Dict[str, Any], committed_text: str) -> List[str]:
    """How the committed file differs from ``vectors``: the cases whose inputs
    or answers moved, by name, or the whole file when only its text differs."""
    if render(vectors) == committed_text:
        return []
    try:
        committed = json.loads(committed_text)
    except ValueError:
        return ["the committed file is not JSON"]
    theirs = committed.get("cases", []) if isinstance(committed, dict) else []
    ours = vectors["cases"]
    moved = [
        f"{mine['name']!r}: {mine!r} != {other!r}"
        for mine, other in zip(ours, theirs)
        if mine != other
    ]
    if len(ours) != len(theirs):
        moved.append(f"{len(ours)} cases != {len(theirs)} committed")
    return moved or ["the file's text differs (run the generator to rewrite it)"]


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--check",
        action="store_true",
        help="compare with the committed file and exit 1 if it differs",
    )
    parser.add_argument("--output", type=Path, default=VECTORS_PATH)
    args = parser.parse_args(argv)

    vectors = build_vectors()
    if args.check:
        current = (
            args.output.read_text(encoding="utf-8") if args.output.exists() else ""
        )
        moved = drift(vectors, current)
        if moved:
            print(
                f"{args.output} is out of date: run "
                "`python -m backend.scripts.generate_power_vectors`",
                file=sys.stderr,
            )
            for line in moved[:20]:
                print(f"  {line}", file=sys.stderr)
            return 1
        print(f"{args.output} is current")
        return 0
    args.output.write_text(render(vectors), encoding="utf-8")
    print(f"wrote {args.output}: {len(CASES)} cases")
    return 0


if __name__ == "__main__":
    sys.exit(main())
