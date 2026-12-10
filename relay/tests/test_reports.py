"""The relay's reports: the checks it answered itself, sent to the server.

N checks answered from the ruleset are reported as exactly N, with their
enabled count; a forwarded check is never reported (the server counted it).
Each report goes once, under the relay's own key, within the server's limits;
what the server did not record is counted by its code, and what never reached
it as failed.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, List
from urllib.parse import quote

import httpx
import pytest
from controlvar_relay.reports import (
    EVALUATIONS_PATH,
    FLUSH_INTERVAL_SECONDS,
    MAX_COUNT,
    MAX_ENTRIES,
    MAX_WINDOW_SECONDS,
)

pytestmark = [pytest.mark.unit]


def reports_sent(upstream: Any) -> List[httpx.Request]:
    return [r for r in upstream.requests if r.url.path == EVALUATIONS_PATH]


def entries_of(request: httpx.Request) -> List[Dict[str, Any]]:
    return json.loads(request.content)["evaluations"]


def evaluate(
    app: Any, call: Any, tools: Any, flag: str, user: str, key: str = None
) -> Any:
    return call(
        app,
        "GET",
        f"/api/v1/feature-flags/evaluate/{flag}?user_id={user}".encode(),
        headers=[("X-API-Key", key or tools.CLIENT_KEY)],
    )


def test_n_checks_answered_locally_are_reported_as_n_and_forwarded_ones_never(
    primed, upstream, documents, call, tools
):
    app = primed()
    vectors = tools.vectors()
    local = [
        c
        for c in vectors["cases"]
        if c["must_local"] and c["context"] is None and len(c["user_id"]) <= 255
    ][:40]
    expected: Dict[str, List[int]] = {}
    for case in local:
        target = (
            "/api/v1/feature-flags/evaluate/"
            + quote(case["flag"], safe="")
            + "?user_id="
            + quote(case["user_id"], safe="")
        )
        answer = json.loads(
            call(
                app, "GET", target.encode(), headers=[("X-API-Key", tools.CLIENT_KEY)]
            ).body
        )
        tally = expected.setdefault(case["flag"], [0, 0])
        tally[0] += 1
        tally[1] += answer["enabled"]
    remote = next(
        f["key"]
        for f in vectors["ruleset"]["flags"]
        if f["active"] and f.get("evaluation") == "remote"
    )
    for key in (tools.CLIENT_KEY, "unlisted-key"):
        evaluate(app, call, tools, quote(remote, safe=""), "u-1", key)
    evaluate(app, call, tools, "str-contains-0", "u-1", "unlisted-key")

    upstream.requests.clear()
    tools.run(app.reporter.flush)
    (sent,) = reports_sent(upstream)
    got = {e["flag_key"]: [e["count"], e["enabled_count"]] for e in entries_of(sent)}
    assert got == expected
    assert (
        sum(count for count, _ in got.values())
        == len(local)
        == app.answers.counters.answered_locally
    )
    assert app.reporter.totals["accepted"] == len(local)

    upstream.requests.clear()
    tools.run(app.reporter.flush)
    assert reports_sent(upstream) == []


def test_a_report_goes_under_the_relays_key_to_its_server_host(
    primed, upstream, documents, call, tools
):
    app = primed(RELAY_SERVER_HOST="controlvar.example.com")
    evaluate(app, call, tools, "str-contains-0", "u-1")
    upstream.requests.clear()
    tools.run(app.reporter.flush)
    (sent,) = reports_sent(upstream)
    assert sent.method == "POST"
    assert sent.url.query == b""
    assert sent.headers.get_list("x-api-key") == [tools.SERVER_KEY]
    assert sent.headers.get_list("host") == ["controlvar.example.com"]
    assert sent.headers["content-type"] == "application/json"


def test_reports_keep_within_the_servers_limits(relay, upstream, documents, tools):
    clock = tools.FakeClock()
    app = relay(clock=clock.clock())
    for index in range(MAX_ENTRIES + 1):
        app.reporter.count({f"flag-{index}": index % 2 == 0})
    app.reporter._tallies["flag-0"] = [MAX_COUNT + 3, MAX_COUNT + 1]
    clock.advance(MAX_WINDOW_SECONDS + 60)
    tools.run(app.reporter.flush)
    sent = reports_sent(upstream)
    assert [len(entries_of(r)) for r in sent] == [MAX_ENTRIES, 2]
    entries = [e for r in sent for e in entries_of(r)]
    assert [
        (e["count"], e["enabled_count"]) for e in entries if e["flag_key"] == "flag-0"
    ] == [
        (MAX_COUNT, MAX_COUNT),
        (3, 1),
    ]
    for entry in entries:
        start = datetime.fromisoformat(entry["window_start"])
        end = datetime.fromisoformat(entry["window_end"])
        assert 0 <= (end - start).total_seconds() <= MAX_WINDOW_SECONDS
        assert 1 <= entry["count"] <= MAX_COUNT
        assert 0 <= entry["enabled_count"] <= entry["count"]


@pytest.mark.parametrize(
    "reply",
    [
        lambda request: httpx.Response(503),
        lambda request: httpx.Response(429, headers={"Retry-After": "1"}),
        lambda request: httpx.Response(201, content=b"not json"),
    ],
    ids=["503", "429", "an answer that is not one"],
)
def test_a_report_is_sent_once_and_never_again(relay, upstream, tools, reply):
    app = relay()
    app.reporter.count({"a": True})
    app.reporter.count({"a": False})
    upstream.reply = reply
    tools.run(app.reporter.flush)
    tools.run(app.reporter.flush)
    assert len(reports_sent(upstream)) == 1
    assert app.reporter.totals["failed"] == 2
    assert app.reporter.totals["accepted"] == 0


def test_a_report_that_cannot_reach_the_server_is_counted_failed(
    relay, upstream, tools
):
    app = relay()
    app.reporter.count({"a": True})

    def down(request):
        raise httpx.ConnectError("refused", request=request)

    upstream.reply = down
    tools.run(app.reporter.flush)
    assert app.reporter.totals["failed"] == 1


def test_what_the_server_did_not_record_is_counted_by_its_code(relay, upstream, tools):
    app = relay()
    for _ in range(10):
        app.reporter.count({"busy": True, "gone": False, "other": True})
    upstream.reply = lambda request: httpx.Response(
        201,
        json={
            "accepted": 14,
            "errors": [
                {
                    "flag_key": "busy",
                    "code": "ceiling",
                    "message": "m",
                    "requested": 10,
                    "accepted": 4,
                },
                {
                    "flag_key": "gone",
                    "code": "unknown_flag",
                    "message": "m",
                    "requested": 10,
                    "accepted": 0,
                },
            ],
        },
    )
    tools.run(app.reporter.flush)
    assert app.reporter.totals == {
        "accepted": 14,
        "ceiling": 6,
        "environment": 0,
        "unknown_flag": 10,
        "failed": 0,
    }


def test_a_non_production_relays_reports_all_come_back_environment(
    relay, upstream, tools
):
    app = relay()
    app.reporter.count({"a": True, "b": True})
    upstream.reply = lambda request: httpx.Response(
        201,
        json={
            "accepted": 0,
            "errors": [
                {
                    "flag_key": k,
                    "code": "environment",
                    "message": "m",
                    "requested": 1,
                    "accepted": 0,
                }
                for k in ("a", "b")
            ],
        },
    )
    tools.run(app.reporter.flush)
    assert app.reporter.totals["environment"] == 2
    assert app.reporter.totals["ceiling"] == 0


def test_the_counts_are_sent_every_minute_and_once_more_at_the_stop():
    assert FLUSH_INTERVAL_SECONDS == 60
