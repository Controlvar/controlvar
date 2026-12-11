"""A rollout schedule's guardrails without a database (#2218, beta).

* the request's fields: defaults, ranges, the one metric type, the two
  actions, at most ten with names of their own, the keys a GET answers
  dropped and any other refused, and nothing repeated from a long value;
* which stage is measured and when the metric-based gate opens, on real
  (unsaved) rows: a mocked stage answers every attribute;
* a metric-based stage needs a guardrail and cannot be first;
* each alert and each ending word for word, and one notification is one
  guardrail event, a ``safety_rollback`` event with ``source`` when the flag
  was rolled back, and one Slack message (a misspelt Slack method: ``0 !=
  1``);
* the pass reaches the decision only through ``check_conversion_arms``.
"""

from __future__ import annotations

import ast
import math
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

import pytest
from pydantic import ValidationError

from backend.app.core.config import settings
from backend.app.core.rollout_scheduler import (
    NO_BREACH,
    measured_stage,
    metric_gate_open,
)
from backend.app.models.guardrail import Guardrail
from backend.app.models.rollout_schedule import (
    RolloutStage,
    RolloutStageStatus,
    TriggerType,
)
from backend.app.schemas import rollout_schedule as schema
from backend.app.services import guardrail_check as g
from backend.app.services import rollout_guardrails as rg
from backend.app.services import slack_notifier as slack_module
from backend.app.services.notification_service import NotificationService
from backend.app.services.rollout_service import (
    MetricStageRefused,
    check_metric_stages,
)
from backend.app.services.sufficient_stats_analysis import BinomialVariant

SOURCE = Path(rg.__file__)
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


# --- the request --------------------------------------------------------------------


def _settings(**fields) -> schema.RolloutGuardrailSettings:
    body = {"name": "Checkout", "event_name": "purchase", "max_harm_percent": 2}
    body.update(fields)
    return schema.RolloutGuardrailSettings.model_validate(body)


def test_the_defaults():
    sent = _settings()
    assert (sent.metric_type, sent.lower_is_better, sent.action, sent.min_users) == (
        "conversion",
        False,
        "alert",
        1000,
    )


def test_the_defaults_agree_with_the_check_and_the_table():
    assert schema.ROLLOUT_GUARDRAIL_MIN_USERS_DEFAULT == g.MIN_USERS_DEFAULT
    assert Guardrail.__table__.c.min_users.server_default.arg.text == "1000"
    assert Guardrail.__table__.c.action.server_default.arg.text == "'alert'"
    assert NO_BREACH == g.NO_BREACH


def test_the_accepted_metric_types_have_one_source():
    assert schema.ROLLOUT_GUARDRAIL_METRIC_TYPES == ("conversion",)
    assert rg.ROLLOUT_GUARDRAIL_METRIC_TYPES is schema.ROLLOUT_GUARDRAIL_METRIC_TYPES


@pytest.mark.parametrize(
    "fields, sentence",
    [
        ({"action": "pause"}, schema.ROLLOUT_GUARDRAIL_PAUSE_REFUSED),
        ({"action": "stop"}, "alert"),
        ({"metric_type": "revenue"}, schema.ROLLOUT_GUARDRAIL_METRIC_TYPE_REFUSED),
        ({"metric_type": 1}, schema.ROLLOUT_GUARDRAIL_METRIC_TYPE_REFUSED),
        ({"name": "a & b"}, schema.ROLLOUT_GUARDRAIL_NAME_REFUSED),
        ({"name": "tab\there"}, schema.ROLLOUT_GUARDRAIL_NAME_REFUSED),
        ({"name": ""}, "at least 1"),
        ({"name": "n" * 101}, "at most 100"),
        ({"event_name": "e" * 101}, "at most 100"),
        ({"event_name": "nul\x00"}, "NUL"),
        ({"min_users": True}, "min_users must be an integer"),
        ({"min_users": "1000"}, "min_users must be an integer"),
        ({"min_users": 1000.0}, "min_users must be an integer"),
        ({"min_users": 99}, "min_users must be an integer"),
        ({"max_harm_percent": True}, "max_harm_percent must be a finite number"),
        ({"max_harm_percent": 101}, "max_harm_percent must be a finite number"),
        ({"max_harm_percent": math.nan}, "finite"),
        ({"lower_is_better": 1}, "valid boolean"),
        ({"lower_is_better": "true"}, "valid boolean"),
        ({"threshold": 3}, "Extra inputs are not permitted"),
    ],
)
def test_each_field_is_refused_with_its_sentence(fields, sentence):
    with pytest.raises(ValidationError) as raised:
        _settings(**fields)
    assert sentence in str(raised.value)


def test_a_number_sent_as_text_is_read_as_the_number():
    assert _settings(max_harm_percent="5").max_harm_percent == 5.0


def test_the_keys_a_get_answers_are_dropped():
    sent = _settings(
        id=str(uuid.uuid4()),
        state="breached",
        reason=None,
        checked_at="2026-12-01T00:00:00Z",
        measured_stage_id=str(uuid.uuid4()),
        reading={"margin": 1},
        acted_at=None,
        action_result="rolled_back",
    )
    assert sent.model_dump() == _settings().model_dump()


def _create(guardrails: List[Dict[str, Any]]) -> schema.RolloutScheduleCreate:
    return schema.RolloutScheduleCreate.model_validate(
        {
            "name": "Rollout",
            "feature_flag_id": str(uuid.uuid4()),
            "stages": [
                {
                    "name": "one",
                    "stage_order": 1,
                    "target_percentage": 10,
                    "trigger_type": "manual",
                }
            ],
            "guardrails": guardrails,
        }
    )


def test_at_most_ten_each_with_a_name_of_its_own():
    one = {"event_name": "purchase", "max_harm_percent": 2}
    assert len(_create([dict(one, name=f"G{i}") for i in range(10)]).guardrails) == 10
    with pytest.raises(ValidationError, match="at most 10 guardrails"):
        _create([dict(one, name=f"G{i}") for i in range(11)])
    with pytest.raises(ValidationError, match="its own name"):
        _create([dict(one, name="G"), dict(one, name="G")])


def test_a_put_keeps_them_when_left_out_and_refuses_null():
    assert (
        "guardrails"
        not in schema.RolloutScheduleUpdate.model_validate(
            {"name": "x"}
        ).model_fields_set
    )
    with pytest.raises(ValidationError, match="guardrails cannot be null"):
        schema.RolloutScheduleUpdate.model_validate({"guardrails": None})
    assert (
        schema.RolloutScheduleUpdate.model_validate({"guardrails": []}).guardrails == []
    )


@pytest.mark.parametrize("field", ["name", "event_name", "metric_type", "action"])
def test_a_refusal_never_repeats_a_long_value(field):
    with pytest.raises(ValidationError) as raised:
        _settings(**{field: "q" * 10_000})
    shown = str(
        [
            {key: e.get(key) for key in ("type", "loc", "msg", "ctx")}
            for e in raised.value.errors()
        ]
    )
    assert "q" * 200 not in shown


# --- the stage measured and the gate ------------------------------------------------


def _stage(order: int, status: RolloutStageStatus, started_hours_ago=None, **kw):
    started = (
        None if started_hours_ago is None else NOW - timedelta(hours=started_hours_ago)
    )
    return RolloutStage(
        id=uuid.uuid4(),
        stage_order=order,
        status=status,
        trigger_type=kw.get("trigger", TriggerType.TIME_BASED),
        started_at=started,
        updated_at=started or NOW,
    )


def _guardrail(stage, *, state=NO_BREACH, checked_at=NOW) -> Guardrail:
    return Guardrail(
        id=uuid.uuid4(),
        state=state,
        measured_stage_id=stage.id if stage is not None else None,
        checked_at=checked_at,
    )


def test_the_stage_measured_is_the_one_in_progress_else_the_last_started():
    first = _stage(1, RolloutStageStatus.COMPLETED, 5)
    second = _stage(2, RolloutStageStatus.COMPLETED, 2)
    third = _stage(3, RolloutStageStatus.IN_PROGRESS, 1)
    fourth = _stage(4, RolloutStageStatus.PENDING)
    assert measured_stage([fourth, third, second, first]) is third
    assert measured_stage([fourth, second, first]) is second
    assert measured_stage([fourth]) is None
    assert measured_stage([]) is None


def test_the_gate_opens_only_on_this_tick_s_no_breach_on_the_stage_measured():
    done = _stage(1, RolloutStageStatus.COMPLETED, 2)
    waiting = _stage(2, RolloutStageStatus.PENDING, trigger=TriggerType.METRIC_BASED)
    stages = [done, waiting]
    assert metric_gate_open([_guardrail(done)], stages, NOW) is True
    assert metric_gate_open([_guardrail(done), _guardrail(done)], stages, NOW) is True
    # Each of these holds it.
    assert metric_gate_open([], stages, NOW) is False
    assert metric_gate_open([_guardrail(done, state="breached")], stages, NOW) is False
    assert (
        metric_gate_open([_guardrail(done, state="not_measured")], stages, NOW) is False
    )
    assert (
        metric_gate_open(
            [_guardrail(done, checked_at=NOW - timedelta(seconds=1))], stages, NOW
        )
        is False
    )
    assert metric_gate_open([_guardrail(done, checked_at=None)], stages, NOW) is False
    assert metric_gate_open([_guardrail(waiting)], stages, NOW) is False
    assert (
        metric_gate_open(
            [_guardrail(done), _guardrail(done, state="not_measured")], stages, NOW
        )
        is False
    )
    # Nothing started: nothing measured.
    assert metric_gate_open([_guardrail(None)], [waiting], NOW) is False


# --- metric-based stages -------------------------------------------------------------


def test_a_metric_based_stage_needs_a_guardrail_and_cannot_be_first():
    metric = TriggerType.METRIC_BASED
    time_based = TriggerType.TIME_BASED
    check_metric_stages([(1, time_based), (2, metric)], lambda: 1)
    check_metric_stages([(1, time_based)], lambda: 0)
    with pytest.raises(MetricStageRefused, match="needs a guardrail"):
        check_metric_stages([(1, time_based), (2, metric)], lambda: 0)
    with pytest.raises(MetricStageRefused, match="first stage"):
        check_metric_stages([(2, time_based), (1, "metric_based")], lambda: 1)


def test_the_guardrails_are_counted_only_when_a_stage_is_metric_based():
    def never() -> int:
        raise AssertionError("counted")

    check_metric_stages([(1, TriggerType.MANUAL)], never)


# --- the alerts ----------------------------------------------------------------------


def _check(off, on, **settings_):
    words = {
        "lower_is_better": False,
        "max_harm_percent": 2.0,
        "min_users": 100,
        "newest_event_at": NOW,
        "now": NOW,
    }
    words.update(settings_)
    return g.check_conversion_arms(
        [
            (BinomialVariant("off", "off", True), *off),
            (BinomialVariant("on", "on", False), *on),
        ],
        **words,
    )


def _alert(check, closing="Nothing was changed.", **changes) -> str:
    words = {
        "guardrail_name": "Checkout",
        "schedule_name": "Checkout rollout",
        "flag_key": "new-checkout",
        "event_name": "purchase",
        "state": check.state,
        "reason": check.reason,
        "reading": rg.reading_of(check, NOW),
        "max_harm_percent": 2.0,
        "min_users": 100,
        "closing": closing,
    }
    words.update(changes)
    return rg.alert_text(**words)


WHERE = "“Checkout” on rollout schedule “Checkout rollout” of flag “new-checkout”"


def test_a_breach_word_for_word():
    check = _check((1000, 200), (1000, 50))
    assert check.state == g.BREACHED
    assert _alert(check) == (
        f"Guardrail breached: {WHERE}: 75% lower with the flag on than off "
        "(threshold 2%), 1,000 users per group. Nothing was changed."
    )


@pytest.mark.parametrize(
    "reason, words",
    [
        (g.TOO_FEW_USERS, "99 of 100 users in each group so far."),
        (
            g.EVALUATED_LOCALLY,
            "This flag is evaluated in your app (local evaluation or a relay), "
            "which reports counts without user ids, so users with and without it "
            "cannot be compared.",
        ),
        (
            g.CHECK_FAILED,
            "The last check could not be computed; it runs again at the next check.",
        ),
    ],
)
def test_each_not_measured_alert_word_for_word(reason, words):
    if reason == g.TOO_FEW_USERS:
        check = _check((99, 20), (99, 5))
        reading = rg.reading_of(check, NOW)
    else:
        check = None
        reading = None
    said = rg.alert_text(
        guardrail_name="Checkout",
        schedule_name="Checkout rollout",
        flag_key="new-checkout",
        event_name="purchase",
        state=g.NOT_MEASURED,
        reason=reason,
        reading=reading,
        max_harm_percent=2.0,
        min_users=100,
        closing="Nothing was changed.",
    )
    assert said == f"Guardrail not measured: {WHERE}: {words} Nothing was changed."
    assert check is None or check.reason == reason


@pytest.mark.parametrize(
    "result, words",
    [
        (None, "Nothing was changed."),
        (
            rg.AUTOMATIC_ROLLBACKS_OFF,
            "Automatic rollbacks are off (Admin → Safety), so the flag was not "
            "rolled back; schedule “Checkout rollout” paused.",
        ),
        (
            rg.NOTHING_TO_ROLL_BACK,
            "The flag was already at or below its rollback percentage; schedule "
            "“Checkout rollout” paused.",
        ),
        (rg.FAILED, "The rollback failed; it is tried again at the next check."),
    ],
)
def test_each_ending_word_for_word(result, words):
    assert (
        rg.ending(result, flag_key="new-checkout", schedule_name="Checkout rollout")
        == words
    )


def test_a_rollback_ends_with_what_it_did():
    assert rg.ending(
        rg.ROLLED_BACK,
        flag_key="new-checkout",
        schedule_name="Checkout rollout",
        previous_percentage=25,
        new_percentage=0,
        deactivated=True,
    ) == (
        "Flag “new-checkout” turned off and rolled back from 25% to 0%; schedule "
        "“Checkout rollout” paused."
    )
    assert rg.ending(
        rg.ROLLED_BACK,
        flag_key="new-checkout",
        schedule_name="Checkout rollout",
        previous_percentage=25,
        new_percentage=5,
    ) == (
        "Flag “new-checkout” rolled back from 25% to 5%; schedule “Checkout "
        "rollout” paused."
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
        settings, "NOTIFICATION_WEBHOOK_URL", "http://127.0.0.1:59579/hook"
    )
    monkeypatch.setattr(slack_module, "WebClient", Client)
    monkeypatch.setattr(slack_module, "SLACK_SDK_AVAILABLE", True)
    monkeypatch.setattr("backend.app.services.notification_service.httpx.post", post)
    return recorded


def _notify(**changes) -> bool:
    words = {
        "feature_flag_id": "f1",
        "feature_flag_key": "new-checkout",
        "rollout_schedule_id": "s1",
        "rollout_schedule_name": "Checkout <rollout>",
        "guardrail_id": "g1",
        "guardrail_name": "Checkout",
        "event_name": "purchase",
        "state": g.BREACHED,
        "reason": None,
        "action": "roll_back",
        "action_result": None,
        "reading": {"margin": 1.0},
        "message": "Guardrail breached: “Checkout” & more.",
    }
    words.update(changes)
    return NotificationService().notify_rollout_guardrail(**words)


METADATA_KEYS = {
    "feature_flag_id",
    "feature_flag_key",
    "rollout_schedule_id",
    "rollout_schedule_name",
    "guardrail_id",
    "guardrail_name",
    "event_name",
    "state",
    "reason",
    "action",
    "action_result",
    "reading",
}


@pytest.mark.parametrize(
    "state, reason, event_type",
    [
        (g.BREACHED, None, "guardrail_breached"),
        (g.NOT_MEASURED, g.EVALUATED_LOCALLY, "guardrail_not_measured"),
    ],
)
def test_one_alert_is_one_webhook_event_and_one_slack_message(
    recorded, state, reason, event_type
):
    assert _notify(state=state, reason=reason) is True
    (sent,) = recorded.webhook
    assert sent["event_type"] == event_type
    assert sent["feature_flag_id"] == "f1"
    assert set(sent["metadata"]) == METADATA_KEYS
    assert sent["message"] == "Guardrail breached: “Checkout” & more."
    (posted,) = recorded.slack
    assert posted["text"] == "Guardrail breached: “Checkout” &amp; more."


def test_a_rollback_adds_one_safety_rollback_event_and_no_second_message(recorded):
    reason = "guardrail g1 “Checkout” breached on rollout schedule “Checkout”"
    assert _notify(action_result=rg.ROLLED_BACK, rollback_reason=reason) is True
    guardrail_event, rollback = recorded.webhook
    assert guardrail_event["event_type"] == "guardrail_breached"
    assert rollback["event_type"] == "safety_rollback"
    assert rollback["message"] == (
        f"Feature flag 'new-checkout' was automatically rolled back. Reason: {reason}"
    )
    assert rollback["metadata"] == {
        "feature_flag_name": "new-checkout",
        "reason": reason,
        "metric": None,
        "value": None,
        "threshold": None,
        "error_rate": None,
        "source": "guardrail",
        "guardrail_id": "g1",
        "guardrail_name": "Checkout",
    }
    assert len(recorded.slack) == 1


# --- the switch the rollback needs ---------------------------------------------------


def test_the_demo_seeds_turn_automatic_rollbacks_on_and_streampulse_back_on():
    """Automatic rollbacks are off on a fresh database; the demo seeds turn
    them on, and the StreamPulse seed turns them back on."""
    from unittest.mock import MagicMock

    from backend.app.models import register_core_models
    from backend.app.models.safety import SafetySettings
    from backend.scripts import seed_demo_data, seed_streampulse

    register_core_models()
    for seed in (seed_demo_data, seed_streampulse):
        fresh = MagicMock()
        fresh.query.return_value.first.return_value = None
        seed.seed_safety_settings(fresh)
        (created,) = [c.args[0] for c in fresh.add.call_args_list]
        assert created.enable_automatic_rollbacks is True

    turned_off = SafetySettings(enable_automatic_rollbacks=False, default_metrics={})
    again = MagicMock()
    again.query.return_value.first.return_value = turned_off
    seed_streampulse.seed_safety_settings(again)
    assert turned_off.enable_automatic_rollbacks is True


# --- what the pass may call -----------------------------------------------------------

REFUSED = {"decide", "_mean_msprt", "prepared_for_tests", "prepare_mean_arms"}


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


def test_the_pass_reaches_the_decision_only_through_the_conversion_check():
    assert _named(SOURCE.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize(
    "line",
    [
        "from backend.app.services.guardrail_check import decide",
        "check = guardrail_check.decide(comparisons)",
        "SequentialTestingService().compare_conversion_arms(arms)",
        "from backend.app.services.sequential_testing_service import _mean_msprt",
        "prepared = mean_arms.prepared_for_tests(rows)",
        "from backend.app.services.mean_arms import prepare_mean_arms",
        "from backend.app.api import experiment_cache",
        "import backend.app.services.cache_service",
    ],
)
def test_the_scan_finds_each_name_it_refuses(line):
    """The control: each way the pass could reach around the check."""
    assert _named(line) != []
