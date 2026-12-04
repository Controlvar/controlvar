"""The sequential analysis of a mean metric compares the means (#2214).

``/sequential`` and the results' ``sequential_testing`` block compared every
metric as the share of users who sent its event.  A revenue, count, duration
or custom metric is now compared as its mean per assigned user, on the values
``/results`` reads (``mean_arms.prepare_mean_arms``), with:

* ``V = s2p * (1 / n_c + 1 / n_t)``, ``s2p`` the per-user variance pooled
  over both arms;
* the mixing variance ``tau_squared * s2p``;
* the mSPRT and the confidence sequence that inverts it, as for a proportion,
  without the [-1, 1] clip.

The known answers below are worked out with ``fractions`` and ``decimal``
alone, to 50 digits, from each dataset's definition (the arithmetic is in
``test_the_known_answers_are_the_datasets_own``).  On ``SHARE_IS_NOT_THE_MEAN``
both arms have 2,000 users, where the pooled and the per-arm variance are the
same, so a second dataset with the same shares and spends at 600 and 5,400
users tells them apart.
"""

from __future__ import annotations

import math
from decimal import Decimal, localcontext
from fractions import Fraction
from typing import List, Sequence, Tuple

import pytest

from backend.app.api.v1.endpoints import results as results_module
from backend.app.models.experiment import MetricType
from backend.app.services import sequential_testing_service as sequential_module
from backend.app.services.mean_arms import PreparedMeanArms, prepared_for_tests
from backend.app.services.sequential_testing_service import (
    EvidenceStrength,
    SequentialTestingService,
)
from backend.app.services.sufficient_stats_analysis import BinomialVariant
from backend.tests.unit.services import mean_metrics_harness as harness

pytestmark = [pytest.mark.unit]

ALPHA = 0.05
TAU_SQUARED = 0.001
CONFIG = {"tau_squared": TAU_SQUARED, "alpha": ALPHA}

#: ``SHARE_IS_NOT_THE_MEAN``: 2,000 users per arm, means 5.0 and 6.5.
F1_LAMBDA = Decimal("4.1878082118746235926907162221737121244347176635284")
F1_HALF_WIDTH = Decimal("2.0561593321639504432303458662156095790626827503747")

#: The same spends and shares at 600 and 5,400 users: 30 + 30 control buyers
#: spending 40 and 60, 270 + 270 treatment buyers spending 52 and 78.
UNEVEN_LAMBDA = Decimal("1.4093435677184308581711090835330804398771792820840")
UNEVEN_HALF_WIDTH = Decimal("3.5953547130564166998181643638029028123457735527670")
#: What each arm's own variance (``s2_c / n_c + s2_t / n_t``) would give.
UNEVEN_PER_ARM_HALF_WIDTH = Decimal(
    "2.6120510868940145504036997124757196599921156164440"
)

#: Agreement asked of a double against a 50-digit answer.
REL = 1e-12

CONTROL = BinomialVariant("c", "Control", True)
TREATMENT = BinomialVariant("t", "Treatment", False)


def _values(spends: Sequence[Tuple[float, int]]) -> List[float]:
    return [value for value, count in spends for _ in range(count)]


def _uneven(scale: float = 1.0) -> PreparedMeanArms:
    control = _values([(40.0 * scale, 30), (60.0 * scale, 30)])
    treatment = _values([(52.0 * scale, 270), (78.0 * scale, 270)])
    return prepared_for_tests(
        [
            (CONTROL, 600, len(control), control),
            (TREATMENT, 5400, len(treatment), treatment),
        ]
    )


def _close(value: float, literal: Decimal) -> bool:
    return math.isclose(value, float(literal), rel_tol=REL)


def _route(monkeypatch, metric_type=MetricType.REVENUE):
    session = harness.ViewsSession(harness.experiment())
    session.experiment.metric_definitions[0].metric_type = metric_type
    harness.install(session, monkeypatch)
    response = results_module._compute_sequential_response(
        session.experiment, session, alpha=None
    )
    assert session.unexpected == [], session.unexpected
    return response


@pytest.mark.regression
def test_the_route_compares_the_means_of_a_revenue_metric(monkeypatch):
    """Both arms have the same share of buyers (0.10) and the means 5.0 and
    6.5: the interval is centred on 1.5, not 0, and it is the 50-digit one."""
    response = _route(monkeypatch)
    cs = response.confidence_sequence
    assert (cs.lower + cs.upper) / 2 == pytest.approx(1.5, rel=REL)
    assert _close((cs.upper - cs.lower) / 2, F1_HALF_WIDTH), cs
    assert _close(response.msprt_result.lambda_ratio, F1_LAMBDA)
    assert response.analysis == "mean"
    assert str(response.metric_id) == harness.METRIC_ID
    assert cs.sample_size == 4000
    assert response.msprt_result.can_stop is False
    assert response.recommended_action == "continue"
    assert response.evidence_trajectory[0].lambda_ratio == (
        response.msprt_result.lambda_ratio
    )


def test_a_count_metric_is_compared_by_its_number_of_events(monkeypatch):
    """A count metric's value is the user's number of events
    (``event_counts``: 1 for each buyer here), so both means are 0.1."""
    response = _route(monkeypatch, MetricType.COUNT)
    cs = response.confidence_sequence
    assert response.analysis == "mean"
    assert (cs.lower + cs.upper) / 2 == pytest.approx(0.0, abs=1e-15)
    assert cs.sample_size == 4000


def test_a_conversion_metric_is_compared_as_a_proportion(monkeypatch):
    """The same dataset with a conversion primary: the shares, 200 of 2,000
    in each arm, exactly as before."""
    response = _route(monkeypatch, MetricType.CONVERSION)
    expected = SequentialTestingService().run_sequential_analysis(
        200, 2000, 200, 2000, {"tau_squared": TAU_SQUARED, "alpha": ALPHA}
    )
    assert response.analysis == "proportion"
    assert str(response.metric_id) == harness.METRIC_ID
    assert response.msprt_result.lambda_ratio == expected.msprt_result.lambda_ratio
    assert response.confidence_sequence.lower == expected.confidence_sequence.lower
    assert response.confidence_sequence.upper == expected.confidence_sequence.upper


def test_an_uneven_split_reads_the_pooled_variance():
    analysis = SequentialTestingService().run_mean_sequential_analysis(
        _uneven(), CONFIG
    )
    cs = analysis.confidence_sequence
    half_width = (cs.upper - cs.lower) / 2
    assert (cs.lower + cs.upper) / 2 == pytest.approx(1.5, rel=REL)
    assert _close(half_width, UNEVEN_HALF_WIDTH)
    assert _close(analysis.msprt_result.lambda_ratio, UNEVEN_LAMBDA)
    # The dataset tells the two variances apart.
    assert abs(half_width - float(UNEVEN_PER_ARM_HALF_WIDTH)) > 0.9
    assert cs.sample_size == 6000


def test_the_known_answers_are_the_datasets_own():
    """The literals above, recomputed here from each dataset's definition
    with fractions and 60-digit decimals: no product code."""

    def arm(n, spends):
        total = sum(Fraction(v) * c for v, c in spends)
        squares = sum(Fraction(v) ** 2 * c for v, c in spends)
        return n, total, squares

    def answer(control, treatment, pooled=True):
        (nc, sc, qc), (nt, st, qt) = control, treatment
        ss_c, ss_t = qc - sc * sc / nc, qt - st * st / nt
        s2p = (ss_c + ss_t) / (nc + nt - 2)
        if pooled:
            v = s2p * (Fraction(1, nc) + Fraction(1, nt))
        else:
            v = ss_c / (nc - 1) / nc + ss_t / (nt - 1) / nt
        with localcontext() as ctx:
            ctx.prec = 60
            V = Decimal(v.numerator) / v.denominator
            mix = Decimal(s2p.numerator) / s2p.denominator / 1000
            delta = st / nt - sc / nc
            d = Decimal(delta.numerator) / delta.denominator
            lam = ((V / (V + mix)).ln() / 2 + mix * (d * d / V) / (2 * (V + mix))).exp()
            half = (
                V * (V + mix) / mix * (2 * Decimal(20).ln() + ((V + mix) / V).ln())
            ).sqrt()
        return lam, half

    def same(a, b):
        return abs(a - b) < Decimal("1e-45")

    reference = harness.reference()
    assert reference.pooled_variance == Fraction(632150, 1999)
    f1 = answer(arm(2000, [(40, 100), (60, 100)]), arm(2000, [(52, 100), (78, 100)]))
    assert same(f1[0], F1_LAMBDA) and same(f1[1], F1_HALF_WIDTH)
    control, treatment = (
        arm(600, [(40, 30), (60, 30)]),
        arm(5400, [(52, 270), (78, 270)]),
    )
    uneven = answer(control, treatment)
    assert same(uneven[0], UNEVEN_LAMBDA) and same(uneven[1], UNEVEN_HALF_WIDTH)
    assert same(answer(control, treatment, pooled=False)[1], UNEVEN_PER_ARM_HALF_WIDTH)


def test_the_entry_is_the_pure_function_of_each_arms_sums():
    """``run_mean_sequential_analysis`` reads each arm's (n, sum, sum of
    squares) and nothing else; the statistic is ``_mean_msprt`` of those."""
    prepared = _uneven()
    analysis = SequentialTestingService().run_mean_sequential_analysis(prepared, CONFIG)
    (_, n_c, _, values_c), (_, n_t, _, values_t) = prepared.arms
    msprt, cs = sequential_module._mean_msprt(
        (n_c, math.fsum(values_c), math.fsum(v * v for v in values_c)),
        (n_t, math.fsum(values_t), math.fsum(v * v for v in values_t)),
        tau_squared=TAU_SQUARED,
        alpha=ALPHA,
    )
    assert analysis.msprt_result == msprt
    assert analysis.confidence_sequence == cs


def test_the_answer_is_the_same_in_any_unit():
    """The mixing variance is a multiple of the per-user variance, so values
    100 times larger give the same evidence and an interval 100 times wider."""
    service = SequentialTestingService()
    one = service.run_mean_sequential_analysis(_uneven(), CONFIG)
    hundred = service.run_mean_sequential_analysis(_uneven(100.0), CONFIG)
    assert hundred.msprt_result.lambda_ratio == pytest.approx(
        one.msprt_result.lambda_ratio, rel=REL
    )
    assert hundred.confidence_sequence.lower == pytest.approx(
        100 * one.confidence_sequence.lower, rel=REL
    )
    assert hundred.confidence_sequence.upper == pytest.approx(
        100 * one.confidence_sequence.upper, rel=REL
    )


@pytest.mark.parametrize("raw", [[], [(CONTROL, 2, 1, [1.0])], {"arms": ()}])
def test_only_the_arms_prepare_mean_arms_read_are_taken(raw):
    with pytest.raises(TypeError, match="PreparedMeanArms"):
        SequentialTestingService().run_mean_sequential_analysis(raw, CONFIG)


def test_arms_without_a_control_are_refused():
    prepared = prepared_for_tests(
        [
            (TREATMENT, 10, 1, [1.0]),
            (BinomialVariant("u", "Other", False), 10, 1, [2.0]),
        ]
    )
    with pytest.raises(ValueError, match="control"):
        SequentialTestingService().run_mean_sequential_analysis(prepared, CONFIG)


@pytest.mark.parametrize(
    "prepared",
    [
        pytest.param(
            prepared_for_tests(
                [(CONTROL, 1, 1, [5.0]), (TREATMENT, 50, 2, [1.0, 9.0])]
            ),
            id="one_control_user",
        ),
        pytest.param(
            prepared_for_tests(
                [(CONTROL, 50, 2, [1.0, 9.0]), (TREATMENT, 1, 1, [5.0])]
            ),
            id="one_treatment_user",
        ),
        pytest.param(
            prepared_for_tests([(CONTROL, 50, 0, []), (TREATMENT, 40, 0, [])]),
            id="no_values",
        ),
        pytest.param(
            prepared_for_tests(
                [(CONTROL, 3, 3, [2.0, 2.0, 2.0]), (TREATMENT, 2, 2, [7.0, 7.0])]
            ),
            id="no_variance",
        ),
        pytest.param(
            prepared_for_tests([(CONTROL, 50, 2, [1.0, 9.0])]), id="no_treatment"
        ),
        pytest.param(None, id="no_control_or_treatment_variant"),
    ],
)
def test_nothing_is_measured_below_two_users_or_without_variance(prepared):
    analysis = SequentialTestingService().run_mean_sequential_analysis(prepared, CONFIG)
    msprt = analysis.msprt_result
    assert (msprt.lambda_ratio, msprt.always_valid_p_value, msprt.can_stop) == (
        1.0,
        1.0,
        False,
    )
    assert msprt.evidence_strength is EvidenceStrength.INCONCLUSIVE
    assert analysis.confidence_sequence is None
    assert analysis.recommended_action == "continue"


def _same_value(variant: BinomialVariant, n: int, value: float):
    """An arm of ``n`` users who all have ``value``."""
    if value == 0.0:
        return (variant, n, 0, [])
    return (variant, n, n, [value] * n)


@pytest.mark.regression
@pytest.mark.parametrize(
    "control, treatment",
    [
        pytest.param((5, 0.1), (5, 0.1), id="0.1_in_both"),
        pytest.param((5, 9.99), (6, 9.99), id="9.99_in_both"),
        pytest.param((3, 19.99), (7, 19.99), id="19.99_in_both"),
        pytest.param((10, 12.34), (21, 12.34), id="12.34_in_both"),
        pytest.param((5, 0.1), (5, 0.0), id="0.1_against_0"),
        pytest.param((6, 9.99), (6, 19.99), id="9.99_against_19.99"),
        pytest.param((8, 12.34), (9, 0.2), id="12.34_against_0.2"),
        pytest.param((7, 1.1), (15, 2.2), id="1.1_against_2.2"),
    ],
)
def test_nothing_is_measured_when_each_arm_has_one_value(control, treatment):
    """Values with no exact binary form.  Rounding left each arm's sum of
    squared deviations a little off 0, so a variance was measured: an
    interval for the same value in both arms, and for two different values a
    lambda at the largest float, which stopped."""
    prepared = prepared_for_tests(
        [_same_value(CONTROL, *control), _same_value(TREATMENT, *treatment)]
    )
    analysis = SequentialTestingService().run_mean_sequential_analysis(prepared, CONFIG)
    msprt = analysis.msprt_result
    assert (msprt.lambda_ratio, msprt.always_valid_p_value, msprt.can_stop) == (
        1.0,
        1.0,
        False,
    )
    assert analysis.confidence_sequence is None
    assert analysis.recommended_action == "continue"


@pytest.mark.regression
def test_an_arm_with_one_value_leaves_the_other_arms_spread_measured():
    """What rounding leaves is set to 0 in each arm, on that arm's scale.  10
    users at 999,999.91 leave a residue of about 0.002, which widened the
    interval; set to 0, it does not hide the spread of 10 users at 0 and 1.
    The variance is the treatment's alone, s2p = 2.5 / 18, and it stops."""
    prepared = prepared_for_tests(
        [(CONTROL, 10, 10, [999999.91] * 10), (TREATMENT, 10, 10, [0.0, 1.0] * 5)]
    )
    analysis = SequentialTestingService().run_mean_sequential_analysis(prepared, CONFIG)
    cs = analysis.confidence_sequence
    assert analysis.msprt_result.can_stop is True
    assert cs is not None and cs.upper < 0
    pooled = 2.5 / 18
    variance = pooled * (1 / 10 + 1 / 10)
    half_width = SequentialTestingService.confidence_sequence_half_width(
        variance, TAU_SQUARED * pooled, ALPHA
    )
    # Both ends are near -1e6, where a double carries about 1e-10.
    assert (cs.upper - cs.lower) / 2 == pytest.approx(half_width, abs=1e-9)
    assert (cs.lower + cs.upper) / 2 == pytest.approx(0.5 - 999999.91, rel=REL)


def test_an_overwhelming_difference_stays_finite():
    """As for a proportion, the evidence ratio is capped at the largest
    finite double, so it serialises, and it still stops."""
    prepared = prepared_for_tests(
        [
            (CONTROL, 20_000, 20_000, [1.0, 1.1] * 10_000),
            (TREATMENT, 20_000, 20_000, [101.0, 101.1] * 10_000),
        ]
    )
    analysis = SequentialTestingService().run_mean_sequential_analysis(prepared, CONFIG)
    assert math.isfinite(analysis.msprt_result.lambda_ratio)
    assert analysis.msprt_result.can_stop is True
    assert analysis.confidence_sequence.lower > 0
