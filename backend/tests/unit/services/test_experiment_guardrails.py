"""The experiment scheduler's guardrail pass, read without a database (#2218).

* ``reading`` has exactly its keys, at both levels, for every reason the
  check can give, and never a number that is not finite;
* the pass reaches the decision only through ``check_mean_arms`` and
  ``check_conversion_arms``: its source names neither ``decide``, a
  ``compare_*`` entry, the statistics' own helper, the test constructor nor a
  cache module;
* each alert, word for word;
* ``NotificationService.notify_guardrail`` sends one webhook event and one
  Slack message through the real ``SlackNotifier``.

The pass itself, on PostgreSQL through the real tick, is
``backend/tests/integration/services/test_experiment_guardrails_tick.py``.
"""

from __future__ import annotations

import ast
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.app.core.config import settings
from backend.app.services import experiment_guardrails as eg
from backend.app.services import guardrail_check as g
from backend.app.services import slack_notifier as slack_module
from backend.app.services.mean_arms import prepared_for_tests
from backend.app.services.notification_service import NotificationService
from backend.app.services.sufficient_stats_analysis import BinomialVariant

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
SOURCE = REPO_ROOT / "backend" / "app" / "services" / "experiment_guardrails.py"
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
CONTROL = BinomialVariant("c", "Control", True)
TREATMENT = BinomialVariant("t", "Treatment", False)

READING_KEYS = {
    "margin",
    "control_users",
    "control_mean",
    "control_largest_user_share",
    "newest_event_at",
    "treatments",
}
TREATMENT_KEYS = {
    "variant_name",
    "users",
    "mean",
    "difference",
    "lower",
    "upper",
    "relative_difference_percent",
    "breached",
    "largest_user_share",
}


def _settings(**changes) -> Dict[str, Any]:
    keywords = {
        "lower_is_better": False,
        "max_harm_percent": 2.0,
        "min_users": 100,
        "newest_event_at": NOW,
        "now": NOW,
    }
    keywords.update(changes)
    return keywords


def _conversion(control, treatment, **changes) -> g.GuardrailCheck:
    return g.check_conversion_arms(
        [(CONTROL, *control), (TREATMENT, *treatment)], **_settings(**changes)
    )


def _mean(control: List[float], treatment: List[float], **changes):
    prepared = prepared_for_tests(
        [
            (CONTROL, len(control), len(control), control),
            (TREATMENT, len(treatment), len(treatment), treatment),
        ]
    )
    return g.check_mean_arms(prepared, **_settings(**changes))


#: One check per reason ``decide`` gives, and both measured states.
CHECKS = {
    "breached": lambda: _conversion((500, 200), (500, 50)),
    "no_breach": lambda: _conversion((500, 200), (500, 200)),
    "too_few_users": lambda: _conversion((99, 40), (100, 40)),
    "no_recent_events": lambda: _conversion(
        (500, 200), (500, 50), newest_event_at=NOW - timedelta(hours=25)
    ),
    "no_comparison_group": lambda: _conversion((500, 200), (0, 0)),
    "control_is_zero": lambda: _conversion((500, 0), (500, 50)),
    "no_variance": lambda: _mean([2.0] * 200, [3.0] * 200),
    "mean": lambda: _mean([10.0, 12.0] * 150, [5.0, 7.0] * 150),
}


@pytest.mark.parametrize("name", sorted(CHECKS))
def test_reading_has_exactly_its_keys_for_each_reason(name):
    check = CHECKS[name]()
    if name not in ("breached", "no_breach", "mean"):
        assert check.reason == name
    reading = eg.reading_of(check, NOW)
    assert set(reading) == READING_KEYS
    assert reading["treatments"], "a check with no treatment reading"
    for treatment in reading["treatments"]:
        assert set(treatment) == TREATMENT_KEYS
    assert reading["newest_event_at"] == NOW.isoformat()


def test_a_number_that_is_not_finite_is_stored_as_null():
    check = g.GuardrailCheck(
        g.BREACHED,
        None,
        math.inf,
        100,
        math.nan,
        (
            g.TreatmentReading(
                "Treatment", 100, -math.inf, 1.0, math.nan, 2.0, 3.0, True, math.inf
            ),
        ),
        control_largest_user_share=math.nan,
    )
    reading = eg.reading_of(check, None)
    assert reading["margin"] is None and reading["control_mean"] is None
    assert reading["control_largest_user_share"] is None
    (treatment,) = reading["treatments"]
    assert [treatment[k] for k in ("mean", "lower", "largest_user_share")] == [
        None,
        None,
        None,
    ]
    assert reading["newest_event_at"] is None


def test_a_mean_reading_carries_each_group_s_largest_share():
    reading = eg.reading_of(CHECKS["mean"](), NOW)
    assert reading["control_largest_user_share"] == pytest.approx(12.0 / 3300.0)
    (treatment,) = reading["treatments"]
    assert treatment["largest_user_share"] == pytest.approx(7.0 / 1800.0)
    conversion = eg.reading_of(CHECKS["breached"](), NOW)
    assert conversion["control_largest_user_share"] is None


# --- what the pass may call -----------------------------------------------------------

#: Names the pass never uses: the decision is reached only through the two
#: ``check_*`` entries, which hold the arms to what the results read.
REFUSED = {"decide", "_mean_msprt", "prepared_for_tests"}


def _named(source: str) -> List[str]:
    """Every refused name, ``compare_*`` name and cache module *source*
    names: as a name, an attribute, an import or an imported module."""
    found = []
    for node in ast.walk(ast.parse(source)):
        names: List[str] = []
        if isinstance(node, ast.Name):
            names = [node.id]
        elif isinstance(node, ast.Attribute):
            names = [node.attr]
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [alias.name.split(".")[-1] for alias in node.names]
            names += [alias.asname for alias in node.names if alias.asname]
            module = getattr(node, "module", None) or ""
            modules = [module] + [alias.name for alias in node.names]
            found += [m for m in modules if "cache" in m.lower()]
        found += [
            n for n in names if n in REFUSED or n.startswith("compare_") or "cache" in n
        ]
    return found


def test_the_pass_reaches_the_decision_only_through_the_two_checks():
    assert _named(SOURCE.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize(
    "line",
    [
        "from backend.app.services.guardrail_check import decide",
        "check = guardrail_check.decide(comparisons)",
        "SequentialTestingService().compare_conversion_arms(arms)",
        "from backend.app.services.sequential_testing_service import _mean_msprt",
        "prepared = mean_arms.prepared_for_tests(rows)",
        "from backend.app.api import experiment_cache",
        "from backend.app.api.v1.endpoints.results import _get_cache_service",
        "import backend.app.services.cache_service",
    ],
)
def test_the_scan_finds_each_name_it_refuses(line):
    """The control: each way the pass could reach around the two checks."""
    assert _named(line) != []


# --- the alerts ------------------------------------------------------------------------


def _alert(check: g.GuardrailCheck, **changes) -> str:
    words = {
        "experiment_name": "Checkout copy",
        "metric_name": "Revenue per user",
        "event_name": "purchase",
        "kind": "proportion",
        "state": check.state,
        "reason": check.reason,
        "reading": eg.reading_of(check, NOW),
        "max_harm_percent": 2.0,
        "min_users": 1000,
        "action_result": None,
    }
    words.update(changes)
    return eg.alert_text(**words)


GOLDEN = {
    "breached": (
        "Guardrail breached: “Revenue per user” on experiment “Checkout copy”: "
        "75% lower in Treatment than control (threshold 2%), 500 users per "
        "group. Nothing was changed."
    ),
    "too_few_users": (
        "Guardrail not measured: “Revenue per user” on experiment “Checkout "
        "copy”: 99 of 1,000 users in each group so far. Nothing was changed."
    ),
    "no_recent_events": (
        "Guardrail not measured: “Revenue per user” on experiment “Checkout "
        "copy”: No “purchase” event since 2026-12-01 12:00 UTC. Nothing was "
        "changed."
    ),
    "no_comparison_group": (
        "Guardrail not measured: “Revenue per user” on experiment “Checkout "
        "copy”: There is no control or no treatment with users to compare. "
        "Nothing was changed."
    ),
    "control_is_zero": (
        "Guardrail not measured: “Revenue per user” on experiment “Checkout "
        "copy”: The control's value is 0, and the threshold is a share of it, "
        "so no treatment is compared until the control has some. Treatment: "
        "500 users, value 0.1. Nothing was changed."
    ),
    "no_variance": (
        "Guardrail not measured: “Revenue per user” on experiment “Checkout "
        "copy”: Every user in a group has the same value, so the groups cannot "
        "be compared yet. Users, and the largest single user's share of the "
        "group's total: control 200 (0.5%), Treatment 200 (0.5%). Nothing was "
        "changed."
    ),
}


@pytest.mark.parametrize("name", sorted(GOLDEN))
def test_each_alert_word_for_word(name):
    check = CHECKS[name]()
    kind = "mean" if name == "no_variance" else "proportion"
    assert _alert(check, kind=kind) == GOLDEN[name]


@pytest.mark.regression
def test_the_alert_reads_the_metric_s_kind_never_its_stored_label(monkeypatch):
    """A metric stored under an existing label with a kind of its own (#2599:
    a ratio is stored as ``count``) is described by its kind, through the
    check's own record (``_record``): the mean's largest-share sentence for a
    count metric, never for a ratio stored as ``count``."""
    import uuid
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from backend.app.services.metric_definition import placeholder

    monkeypatch.setattr(eg, "_claim", lambda *a, **k: True)
    monkeypatch.setattr(eg, "_alerts", lambda *a: True)
    monkeypatch.setattr(eg.AuditService, "record_in_savepoint", lambda *a, **k: None)
    check = CHECKS["no_variance"]()

    def alert_for(metric) -> str:
        guardrail = SimpleNamespace(
            id=uuid.uuid4(),
            state=None,
            reason=None,
            max_harm_percent=2.0,
            min_users=1000,
            action="alert",
        )
        experiment = SimpleNamespace(id=uuid.uuid4(), name="Checkout copy")
        outcome = eg._record(
            MagicMock(),
            experiment,
            metric,
            guardrail,
            NOW,
            state=check.state,
            reason=check.reason,
            reading=eg.reading_of(check, NOW),
            acts=False,
        )
        return outcome.alert["message"]

    count = SimpleNamespace(
        name="Revenue per user",
        metric_type="count",
        kind=None,
        definition=None,
        event_name="purchase",
    )
    ratio_id = uuid.uuid4()
    ratio = SimpleNamespace(
        name="Revenue per user",
        metric_type="count",
        kind="ratio",
        definition={"numerator": {"event_name": "order"}},
        event_name=placeholder(ratio_id),
    )
    assert "largest single user's share" in alert_for(count)
    assert "largest single user's share" not in alert_for(ratio)


def test_a_pause_and_a_failed_check_end_as_they_should():
    paused = _alert(CHECKS["breached"](), action_result=eg.PAUSED)
    assert paused == GOLDEN["breached"].replace(
        "Nothing was changed.", "The experiment is paused."
    )
    failed = eg.alert_text(
        experiment_name="Checkout copy",
        metric_name="Revenue per user",
        event_name="purchase",
        kind="proportion",
        state=g.NOT_MEASURED,
        reason=g.CHECK_FAILED,
        reading=None,
        max_harm_percent=2.0,
        min_users=1000,
        action_result=None,
    )
    assert failed == (
        "Guardrail not measured: “Revenue per user” on experiment “Checkout "
        "copy”: The last check could not be computed; it runs again at the next "
        "check. Nothing was changed."
    )


def test_an_event_never_received_says_so():
    check = CHECKS["no_recent_events"]()
    assert _alert(check, reading={**eg.reading_of(check, None)}).startswith(
        "Guardrail not measured: “Revenue per user” on experiment “Checkout "
        "copy”: No “purchase” event yet."
    )


# --- the notification ---------------------------------------------------------------


class _Recorded:
    def __init__(self) -> None:
        self.slack: List[Dict[str, Any]] = []
        self.webhook: List[Dict[str, Any]] = []


@pytest.fixture
def recorded(monkeypatch) -> _Recorded:
    recorded = _Recorded()

    class Client:
        def __init__(self, token=None, **kwargs):
            pass

        def chat_postMessage(self, **kwargs):
            recorded.slack.append(kwargs)
            return {"ok": True}

    class Response:
        status_code = 200

    def post(url, json=None, timeout=None):
        recorded.webhook.append(json)
        return Response()

    monkeypatch.setattr(settings, "SLACK_ENABLED", True)
    monkeypatch.setattr(settings, "SLACK_BOT_TOKEN", "token-for-tests")
    monkeypatch.setattr(
        settings, "NOTIFICATION_WEBHOOK_URL", "http://127.0.0.1:59299/hook"
    )
    monkeypatch.setattr(slack_module, "WebClient", Client)
    monkeypatch.setattr(slack_module, "SLACK_SDK_AVAILABLE", True)
    monkeypatch.setattr("backend.app.services.notification_service.httpx.post", post)
    return recorded


@pytest.mark.parametrize(
    "state, reason, event_type",
    [
        (g.BREACHED, None, "guardrail_breached"),
        (g.NOT_MEASURED, g.TOO_FEW_USERS, "guardrail_not_measured"),
    ],
)
def test_one_alert_is_one_webhook_event_and_one_slack_message(
    recorded, state, reason, event_type
):
    message = "Guardrail breached: “Revenue <per> user” & more."
    sent = NotificationService().notify_guardrail(
        experiment_id="e1",
        experiment_name="Checkout copy",
        metric_name="Revenue <per> user",
        guardrail_id="g1",
        state=state,
        reason=reason,
        action="pause",
        action_result=None,
        reading={"margin": 1.0},
        message=message,
    )
    assert sent is True
    (event,) = recorded.webhook
    assert event["event_type"] == event_type
    assert event["message"] == message
    assert event["metadata"] == {
        "experiment_id": "e1",
        "experiment_name": "Checkout copy",
        "metric_name": "Revenue <per> user",
        "guardrail_id": "g1",
        "state": state,
        "reason": reason,
        "action": "pause",
        "action_result": None,
        "reading": {"margin": 1.0},
    }
    (posted,) = recorded.slack
    assert posted["text"] == (
        "Guardrail breached: “Revenue &lt;per&gt; user” &amp; more."
    )
