"""The ruleset's second format at the relay: it asks for ``?schema=2``, reads
whichever schema the server sends, and answers split flags, rules' own values
and prerequisites itself from schema 2.

The server is conftest's ``Documents``. With ``ruleset_2`` set it answers
``?schema=2`` with the schema 2 vectors' ruleset (conftest's ``vectors_2``) or
a document written here, and any other query with schema 1, as Controlvar
0.51.0 does; without it, it answers schema 1 to ``?schema=2`` too, as an older
server does. Every count is worked out from the vectors files.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import stat
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

import httpx
import pytest
from controlvar.evaluator import DEFER
from controlvar_relay import schema2
from controlvar_relay.forward import MAX_ANSWER_BYTES
from controlvar_relay.polls import (
    POLL_TOO_LARGE,
    REFUSED_RETRY_SECONDS,
    RULESET_FORMAT,
    SCHEMA_CHANGED,
)
from controlvar_relay.store import FILE_IGNORED, Store

pytestmark = [pytest.mark.unit]

EVALUATE = "/api/v1/feature-flags/evaluate/"
USER = "/api/v1/feature-flags/user/"
ANSWER_KEYS = ["key", "enabled", "value", "value_type", "config", "reason"]
SERVER_ANSWER = {"from": "the server"}
USER_ID_MAX_LENGTH = 255
#: The must_local cases of the schema 2 vectors whose user id (300
#: characters) the server's route refuses: the relay forwards them.
REFUSED_USER_ID_CASES = {
    "rollout-0#25",
    "rollout-1#25",
    "rollout-25#25",
    "rollout-50#25",
    "rollout-99#25",
    "rollout-100#25",
    "split-string#25",
}


def as_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True)


def escaped(text: str) -> str:
    return quote(text.encode("utf-8", "surrogatepass"), safe="")


def get_target(flag: str, user_id: str, context: Any = None) -> bytes:
    target = EVALUATE + escaped(flag) + "?user_id=" + escaped(user_id)
    if context is not None:
        target += "&context=" + quote(
            json.dumps(context, separators=(",", ":")), safe=""
        )
    return target.encode("ascii")


def forwarded_checks(upstream: Any) -> List[httpx.Request]:
    return [
        r for r in upstream.requests if r.url.path.startswith("/api/v1/feature-flags/")
    ]


def ask(
    app: Any,
    call: Any,
    tools: Any,
    upstream: Any,
    flag: str,
    user: str = "u-1",
    context: Any = None,
) -> Tuple[Any, int]:
    """One GET check: the relay's answer, and the checks sent upstream."""
    before = len(forwarded_checks(upstream))
    answer = call(
        app,
        "GET",
        get_target(flag, user, context),
        headers=[("X-API-Key", tools.CLIENT_KEY)],
    )
    return answer, len(forwarded_checks(upstream)) - before


def local_answer(
    app: Any, call: Any, tools: Any, upstream: Any, flag: str, **kw: Any
) -> Dict[str, Any]:
    answer, sent = ask(app, call, tools, upstream, flag, **kw)
    assert (answer.status, sent) == (200, 0), (flag, answer.status, sent)
    body = json.loads(answer.body)
    assert list(body) == ANSWER_KEYS
    return body


def is_forwarded(
    app: Any, call: Any, tools: Any, upstream: Any, flag: str, **kw: Any
) -> bool:
    answer, sent = ask(app, call, tools, upstream, flag, **kw)
    assert answer.status == 200, answer.status
    return (sent, json.loads(answer.body)) == (1, SERVER_ANSWER)


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    path = tmp_path / "relay-data"
    path.mkdir(mode=0o700)
    os.chmod(path, 0o700)
    return path


@pytest.fixture
def served2(documents: Any, tools: Any) -> Any:
    """A server of 0.51.0: vectors-2's ruleset to ``?schema=2``."""
    documents.ruleset_2 = tools.vectors_2()["ruleset"]
    documents.other = lambda request: httpx.Response(200, json=SERVER_ANSWER)
    return documents


# --------------------------------------------------------------------------- hand-written documents


def document(*entries: Dict[str, Any], version: str = "v-hand") -> Dict[str, Any]:
    return {
        "schema": 2,
        "version": version,
        "bucketing": "md5-mod100-v1",
        "split_bucketing": "md5-mod100-split-v1",
        "flags": list(entries),
    }


def local(
    key: str,
    rollout: int = 100,
    rules: Optional[List[Dict[str, Any]]] = None,
    default_rule: Optional[Dict[str, Any]] = None,
    requires: Optional[List[Dict[str, Any]]] = None,
    **values: Any,
) -> Dict[str, Any]:
    entry: Dict[str, Any] = {
        "key": key,
        "active": True,
        "evaluation": "local",
        "rollout_percentage": rollout,
        "rules": rules or [],
        "default_rule": default_rule,
        **values,
    }
    if requires:
        entry["prerequisites"] = requires
    return entry


def on(key: str) -> Dict[str, Any]:
    return {"key": key, "is": "on"}


def equal_to(key: str, value: Any) -> Dict[str, Any]:
    return {"key": key, "value": value}


def inactive(key: str, **values: Any) -> Dict[str, Any]:
    return {"key": key, "active": False, **values}


def remote(key: str) -> Dict[str, Any]:
    return {"key": key, "active": True, "evaluation": "remote"}


STRING = {"value_type": "string", "on_value": "on", "off_value": "off"}


@pytest.fixture
def hand(relay: Any, documents: Any, tools: Any) -> Any:
    """``hand(document)``: a relay that has polled a server answering
    ``?schema=2`` with *document*."""
    documents.other = lambda request: httpx.Response(200, json=SERVER_ANSWER)

    def build(served: Dict[str, Any], **settings: Any) -> Any:
        documents.ruleset_2 = served
        app = relay(**settings)
        tools.run(app.poller.poll_once)
        return app

    return build


# --------------------------------------------------------------------------- every case of the file


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_every_vectors_2_case_is_answered_locally_or_forwarded_once(
    relay, upstream, served2, call, tools, method
):
    vectors = tools.vectors_2()
    flags = {entry["key"]: entry for entry in vectors["ruleset"]["flags"]}
    app = relay()
    tools.run(app.poller.poll_once)
    assert app.poller.ruleset.value.schema == 2
    local_cases = [
        case
        for case in vectors["cases"]
        if case["must_local"] and 1 <= len(case["user_id"]) <= USER_ID_MAX_LENGTH
    ]
    refused = {c["id"] for c in vectors["cases"] if c["must_local"]} - {
        c["id"] for c in local_cases
    }
    assert refused == REFUSED_USER_ID_CASES
    assert len(local_cases) == vectors["counts"]["must_local"] - len(refused)
    local_ids = {case["id"] for case in local_cases}
    upstream.requests.clear()

    wrong, answered, forwarded, values = [], 0, 0, 0
    for case in vectors["cases"]:
        before = len(forwarded_checks(upstream))
        if method == "GET":
            answer = call(
                app,
                "GET",
                get_target(case["flag"], case["user_id"], case["context"]),
                headers=[("X-API-Key", tools.CLIENT_KEY)],
            )
        else:
            answer = call(
                app,
                "POST",
                (EVALUATE + escaped(case["flag"])).encode("ascii"),
                headers=[
                    ("X-API-Key", tools.CLIENT_KEY),
                    ("Content-Type", "application/json"),
                ],
                body=json.dumps(
                    {"user_id": case["user_id"], "context": case["context"]}
                ).encode(),
            )
        sent = len(forwarded_checks(upstream)) - before
        body = json.loads(answer.body)
        if case["id"] not in local_ids:
            if (sent, body) == (1, SERVER_ANSWER):
                forwarded += 1
            else:
                wrong.append((case["id"], f"forwarded {sent} times"))
            continue
        entry = flags[case["flag"]]
        value_type = entry.get("value_type", "boolean")
        problem = None
        if sent or answer.status != 200 or list(body) != ANSWER_KEYS:
            problem = f"sent {sent}, status {answer.status}"
        elif {"enabled": body["enabled"], "reason": body["reason"]} != case["expected"]:
            problem = f"answer {body['enabled']}, {body['reason']}"
        elif (body["key"], body["value_type"], body["config"]) != (
            case["flag"],
            value_type,
            None,
        ):
            problem = f"body {body}"
        elif "expected_value" in case:
            values += 1
            if as_json(body["value"]) != as_json(case["expected_value"]):
                problem = f"value {body['value']!r}"
        elif value_type != "boolean" or body["value"] is not body["enabled"]:
            problem = f"value {body['value']!r}"
        if problem:
            wrong.append((case["id"], problem))
        else:
            answered += 1

    assert wrong == []
    assert answered == len(local_cases)
    assert forwarded == len(vectors["cases"]) - len(local_cases)
    assert values == sum(1 for case in local_cases if "expected_value" in case)
    assert app.answers.counters.answered_locally == len(local_cases)


@pytest.mark.regression
def test_every_value_of_a_split_below_100_percent_is_served_by_the_relay(
    relay, upstream, served2, call, tools
):
    """The split's bucket is not the rollout's: a flag on for 30% or 40% of
    the users still serves each of its values of weight above 0."""
    vectors = tools.vectors_2()
    stored = {flag["key"]: flag for flag in vectors["stored_flags"]}
    app = relay()
    tools.run(app.poller.poll_once)
    checked = []
    for entry in vectors["ruleset"]["flags"]:
        if "split" not in entry or stored[entry["key"]]["rollout_percentage"] >= 100:
            continue
        served = set()
        for case in vectors["cases"]:
            if case["flag"] != entry["key"] or case["id"] in REFUSED_USER_ID_CASES:
                continue
            if not case["must_local"]:
                continue
            body = local_answer(
                app,
                call,
                tools,
                upstream,
                case["flag"],
                user=case["user_id"],
                context=case["context"],
            )
            if body["enabled"]:
                served.add(as_json(body["value"]))
        wanted = {as_json(part["value"]) for part in entry["split"] if part["weight"]}
        assert wanted <= served, (entry["key"], wanted - served)
        checked.append(entry["key"])
    assert sorted(checked) == ["s2-split-number-40", "split-rule", "split-string-30"]


def test_the_relay_reads_as_local_exactly_the_entries_the_document_lists_local(tools):
    """Derived by the relay, not copied: each entry and its prerequisites are
    read and followed when the document is indexed."""
    ruleset = tools.vectors_2()["ruleset"]
    index = schema2.index_ruleset(ruleset)
    listed = {
        entry["key"]
        for entry in ruleset["flags"]
        if entry["active"] and entry["evaluation"] == "local"
    }
    assert len(listed) == 171
    answered = {key for key in index.answerable if index.flags[key]["active"]}
    assert answered == listed
    assert index.every_entry_read is True
    assert index.local_flags() == 171 and index.active_flags() == 225


def test_the_user_route_is_answered_from_schema_2_when_every_entry_is_local(
    relay, upstream, documents, call, tools
):
    """vectors-2 without its remote entries: every active flag, prerequisites
    included, answered by the relay; each one the same as its own check
    through the relay, and reported once per request."""
    vectors = tools.vectors_2()
    reduced = copy.deepcopy(vectors["ruleset"])
    reduced["flags"] = [
        e for e in reduced["flags"] if not e["active"] or e["evaluation"] == "local"
    ]
    documents.ruleset_2 = reduced
    documents.other = lambda request: httpx.Response(200, json=SERVER_ANSWER)
    app = relay()
    tools.run(app.poller.poll_once)
    expected_by_case = {
        (case["flag"], case["user_id"]): case["expected"]["enabled"]
        for case in vectors["cases"]
        if case["context"] is None and case["must_local"]
    }
    active = sorted(e["key"] for e in reduced["flags"] if e["active"])
    users = [f"user-{i}" for i in range(12)]
    upstream.requests.clear()
    compared = 0
    for user in users:
        answer = call(
            app,
            "GET",
            (USER + user).encode(),
            headers=[("X-API-Key", tools.CLIENT_KEY)],
        )
        assert answer.status == 200
        got = json.loads(answer.body)
        assert sorted(got) == active
        for key in active:
            if (key, user) in expected_by_case:
                assert got[key] is expected_by_case[(key, user)], (key, user)
                compared += 1
    assert forwarded_checks(upstream) == []
    assert compared > 0
    assert app.reporter._tallies == {
        key: [len(users), app.reporter._tallies[key][1]] for key in active
    }
    for user in users[:3]:
        got = json.loads(
            call(
                app,
                "GET",
                (USER + user).encode(),
                headers=[("X-API-Key", tools.CLIENT_KEY)],
            ).body
        )
        for key in active:
            assert (
                local_answer(app, call, tools, upstream, key, user=user)["enabled"]
                is got[key]
            )


def test_the_user_route_is_forwarded_when_one_flag_defers_through_its_prerequisite(
    hand, upstream, call, tools
):
    """``gate`` cannot be answered for a plan holding a space (the server
    trims it), so neither can ``gated``, nor the whole route."""
    gate = local(
        "gate",
        rollout=0,
        rules=[
            {
                "id": "r",
                "rollout_percentage": 100,
                "match": {
                    "op": "and",
                    "conditions": [
                        {"attribute": "plan", "operator": "is_null", "value": None}
                    ],
                    "groups": [],
                },
            }
        ],
    )
    app = hand(document(gate, local("gated", requires=[on("gate")]), local("other")))
    path = (USER + "u-1").encode()
    upstream.requests.clear()
    answer = call(app, "GET", path, headers=[("X-API-Key", tools.CLIENT_KEY)])
    assert (json.loads(answer.body), forwarded_checks(upstream)) == (
        {"gate": True, "gated": True, "other": True},
        [],
    )
    spaced = path + b"?context=" + quote('{"plan":" "}', safe="").encode()
    answer = call(app, "GET", spaced, headers=[("X-API-Key", tools.CLIENT_KEY)])
    assert json.loads(answer.body) == SERVER_ANSWER
    assert len(forwarded_checks(upstream)) == 1
    assert is_forwarded(app, call, tools, upstream, "gated", context={"plan": " "})
    assert local_answer(app, call, tools, upstream, "other", context={"plan": " "})


# --------------------------------------------------------------------------- the body decides


@pytest.mark.regression
def test_a_server_answering_schema_1_is_read_as_schema_1_and_each_switch_follows_the_body(
    relay, upstream, documents, call, tools, data_dir, caplog
):
    """Asked for schema 2, a server older than 0.51.0 answers schema 1: the
    relay reads it as schema 1 (vectors-1's counts), says so in health and in
    one log line. A server that then sends schema 2, and then schema 1 again
    (a rollback), is followed at the next poll each time, and the data
    directory holds the schema the relay holds."""
    documents.other = lambda request: httpx.Response(200, json=SERVER_ANSWER)
    tag = Store(str(data_dir), tools.API_URL, tools.SERVER_KEY).tag

    def ruleset_files() -> List[str]:
        return sorted(
            p.name for p in data_dir.iterdir() if p.name.startswith("ruleset-")
        )

    def schema_lines() -> List[str]:
        return [
            r.getMessage()
            for r in caplog.records
            if r.getMessage().startswith("ruleset schema")
        ]

    caplog.set_level(logging.DEBUG, logger="controlvar_relay")
    app = relay(RELAY_DATA_DIR=str(data_dir))
    tools.run(app.poller.poll_once)
    assert app.poller.ruleset.value.schema == 1
    assert ruleset_files() == [f"ruleset-1-{tag}.json"]
    health = json.loads(call(app, "GET", b"/health").body)
    assert health["ruleset_schema"] == 1
    assert schema_lines() == [SCHEMA_CHANGED % (1, "none")]

    vectors = tools.vectors()
    local_ids = {
        case["id"]
        for case in vectors["cases"]
        if case["must_local"] and 1 <= len(case["user_id"]) <= USER_ID_MAX_LENGTH
    }
    assert len(local_ids) == vectors["counts"]["must_local"] - 6
    answered = forwarded = 0
    upstream.requests.clear()
    for case in vectors["cases"]:
        answer, sent = ask(
            app,
            call,
            tools,
            upstream,
            case["flag"],
            user=case["user_id"],
            context=case["context"],
        )
        if case["id"] in local_ids:
            body = json.loads(answer.body)
            answered += (sent, body["enabled"], body["reason"]) == (
                0,
                case["expected"]["enabled"],
                case["expected"]["reason"],
            )
        else:
            forwarded += (sent, json.loads(answer.body)) == (1, SERVER_ANSWER)
    assert answered == len(local_ids)
    assert forwarded == len(vectors["cases"]) - len(local_ids)

    tools.run(app.poller.poll_once)
    assert schema_lines() == [SCHEMA_CHANGED % (1, "none")]

    split_check = ("split-string-30", "user-1", None)
    assert is_forwarded(app, call, tools, upstream, split_check[0], user=split_check[1])

    documents.ruleset_2 = tools.vectors_2()["ruleset"]
    tools.run(app.poller.poll_once)
    assert app.poller.ruleset.value.schema == 2
    assert ruleset_files() == [f"ruleset-2-{tag}.json"]
    assert json.loads(call(app, "GET", b"/health").body)["ruleset_schema"] == 2
    assert local_answer(app, call, tools, upstream, split_check[0], user=split_check[1])
    tools.run(app.poller.poll_once)
    documents.ruleset_2 = {**documents.ruleset_2, "version": "a-later-version"}
    tools.run(app.poller.poll_once)
    assert app.poller.ruleset.value.version == "a-later-version"
    assert schema_lines() == [SCHEMA_CHANGED % (1, "none"), SCHEMA_CHANGED % (2, 1)]

    documents.ruleset_2 = None
    tools.run(app.poller.poll_once)
    assert app.poller.ruleset.value.schema == 1
    assert ruleset_files() == [f"ruleset-1-{tag}.json"]
    assert json.loads(call(app, "GET", b"/health").body)["ruleset_schema"] == 1
    assert is_forwarded(app, call, tools, upstream, split_check[0], user=split_check[1])
    assert schema_lines() == [
        SCHEMA_CHANGED % (1, "none"),
        SCHEMA_CHANGED % (2, 1),
        SCHEMA_CHANGED % (1, 2),
    ]
    for line in schema_lines():
        assert "controlvar-api.internal" not in line and tools.SERVER_KEY not in line

    restarted = relay(RELAY_DATA_DIR=str(data_dir))
    assert restarted.poller.ruleset.value.schema == 1


def test_a_422_to_the_ruleset_poll_drops_the_ruleset_and_its_file(
    relay, upstream, served2, data_dir, tools
):
    app = relay(RELAY_DATA_DIR=str(data_dir))
    tools.run(app.poller.poll_once)
    assert app.poller.ruleset.value.schema == 2
    upstream.reply = lambda request: (
        httpx.Response(422, json={"detail": "The ruleset schema must be 1 or 2."})
        if request.url.path == tools.RULESET_PATH
        else served2.reply(request)
    )
    assert tools.run(app.poller.poll_once) == REFUSED_RETRY_SECONDS
    assert app.poller.ruleset is None and app.poller.keys is not None
    assert app.poller.last_error == RULESET_FORMAT
    assert [p.name.split("-")[0] for p in data_dir.iterdir()] == ["keys"]


@pytest.mark.regression
def test_a_ruleset_larger_than_the_relay_reads_is_dropped_with_its_file(
    relay, upstream, served2, data_dir, call, tools
):
    """The relay cannot read the server's ruleset as it is now, so the one it
    holds is no longer the server's: it holds none, forwards every check and
    asks again in 10 minutes. A key list that large still keeps what is held
    (test_polls.py)."""
    app = relay(RELAY_DATA_DIR=str(data_dir))
    tools.run(app.poller.poll_once)
    assert app.poller.ruleset.value.schema == 2
    upstream.reply = lambda request: (
        httpx.Response(200, content=b"x" * (MAX_ANSWER_BYTES + 1))
        if request.url.path == tools.RULESET_PATH
        else served2.reply(request)
    )
    assert tools.run(app.poller.poll_once) == REFUSED_RETRY_SECONDS
    assert app.poller.ruleset is None and app.poller.keys is not None
    assert app.poller.last_error == POLL_TOO_LARGE
    assert [p.name.split("-")[0] for p in data_dir.iterdir()] == ["keys"]
    assert call(app, "GET", b"/health/ready").status == 503
    assert is_forwarded(app, call, tools, upstream, "split-string")


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d.update(future=1),
        lambda d: d.update(split_bucketing="md5-mod100-split-v2"),
        lambda d: d.update(bucketing="md5-mod100-v2"),
        lambda d: d.update(schema=True),
        lambda d: d.update(schema=2.0),
        lambda d: d.update(version=7),
        lambda d: d.pop("split_bucketing"),
        lambda d: d["flags"].append(dict(d["flags"][0])),
        lambda d: d["flags"].append({"active": True}),
        lambda d: d["flags"].append("a flag"),
    ],
    ids=[
        "another key",
        "another split bucketing",
        "another bucketing",
        "schema true",
        "schema 2.0",
        "a version that is not text",
        "no split bucketing",
        "a key twice",
        "an entry with no key",
        "an entry that is not an object",
    ],
)
def test_a_schema_2_document_the_relay_does_not_read_is_dropped(
    relay, upstream, served2, call, tools, change
):
    """Never "keep the one held": the format is the server's to change."""
    app = relay()
    tools.run(app.poller.poll_once)
    assert app.poller.ruleset.value.schema == 2
    changed = copy.deepcopy(served2.ruleset_2)
    changed["version"] = "v-changed"
    change(changed)
    served2.ruleset_2 = changed
    assert tools.run(app.poller.poll_once) == REFUSED_RETRY_SECONDS
    assert app.poller.ruleset is None
    assert app.poller.last_error == RULESET_FORMAT
    assert is_forwarded(app, call, tools, upstream, "split-string")


def test_the_relays_copy_is_never_the_answer_to_a_ruleset_request(
    relay, upstream, served2, call, tools
):
    """Holding schema 2, the relay forwards ``GET /api/v1/sdk/ruleset`` as it
    came: without a query the server's schema 1 comes back, and the query a
    client sends is the one the server gets."""
    app = relay()
    tools.run(app.poller.poll_once)
    assert app.poller.ruleset.value.schema == 2
    for query, expected in ((b"", served2.ruleset), (b"schema=2", served2.ruleset_2)):
        upstream.requests.clear()
        target = b"/api/v1/sdk/ruleset" + (b"?" + query if query else b"")
        answer = call(app, "GET", target, headers=[("X-API-Key", tools.CLIENT_KEY)])
        assert json.loads(answer.body) == expected
        sent = upstream.only
        assert (sent.url.path, sent.url.query) == ("/api/v1/sdk/ruleset", query)
        assert sent.headers.get_list("x-api-key") == [tools.CLIENT_KEY]


# --------------------------------------------------------------------------- what the relay reads


def levels_document(level: Optional[str]) -> Dict[str, Any]:
    """``target`` holds a split, rules' own values and a prerequisite, its
    values objects with keys of their own (data, never key-checked);
    ``dependent`` and ``valuer`` require it; ``plain`` requires nothing. A
    key the relay does not know is planted at *level*."""
    match = {
        "op": "and",
        "conditions": [{"attribute": "plan", "operator": "eq", "value": "pro"}],
        "groups": [{"op": "or", "conditions": [], "groups": []}],
    }
    target = local(
        "target",
        rules=[
            {
                "id": "r1",
                "rollout_percentage": 100,
                "match": match,
                "value": {"rule": {"x": 1}},
            }
        ],
        default_rule={"id": "d", "rollout_percentage": 100, "value": {"default": True}},
        split=[{"value": {"s": 1}, "weight": 60}, {"value": ["t"], "weight": 40}],
        requires=[on("plain")],
        value_type="json",
        on_value={"anything": {"at": ["all"]}},
        off_value=["off"],
    )
    places = {
        "entry": target,
        "rule": target["rules"][0],
        "default_rule": target["default_rule"],
        "group": target["rules"][0]["match"],
        "nested group": target["rules"][0]["match"]["groups"][0],
        "condition": target["rules"][0]["match"]["conditions"][0],
        "split part": target["split"][0],
        "prerequisite": target["prerequisites"][0],
    }
    if level is not None:
        places[level]["future"] = 1
    return document(
        local("plain"),
        target,
        local("dependent", requires=[on("target")]),
        local("valuer", requires=[equal_to("target", {"default": True})]),
    )


LEVELS = [
    "entry",
    "rule",
    "default_rule",
    "group",
    "nested group",
    "condition",
    "split part",
    "prerequisite",
]


def test_with_nothing_unknown_every_flag_is_answered(hand, upstream, call, tools):
    app = hand(levels_document(None))
    for flag in ("plain", "target", "dependent", "valuer"):
        local_answer(app, call, tools, upstream, flag)
    assert local_answer(app, call, tools, upstream, "target")["value"] == {
        "default": True
    }
    assert local_answer(app, call, tools, upstream, "target", context={"plan": "pro"})[
        "value"
    ] == {"rule": {"x": 1}}
    health = json.loads(call(app, "GET", b"/health").body)
    assert (
        health["ruleset_schema"],
        health["local_flags"],
        health["remote_flags"],
    ) == (
        2,
        4,
        0,
    )
    upstream.requests.clear()
    user = call(
        app, "GET", (USER + "u-1").encode(), headers=[("X-API-Key", tools.CLIENT_KEY)]
    )
    assert json.loads(user.body) == {
        "plain": True,
        "target": True,
        "dependent": True,
        "valuer": True,
    }
    assert forwarded_checks(upstream) == []


@pytest.mark.regression
@pytest.mark.parametrize("level", LEVELS)
def test_a_key_the_relay_does_not_know_forwards_its_flag_and_every_flag_requiring_it(
    hand, upstream, call, tools, level
):
    app = hand(levels_document(level))
    assert local_answer(app, call, tools, upstream, "plain")["enabled"] is True
    for flag in ("target", "dependent", "valuer"):
        assert is_forwarded(app, call, tools, upstream, flag), flag
    health = json.loads(call(app, "GET", b"/health").body)
    assert (health["local_flags"], health["remote_flags"]) == (1, 3)
    upstream.requests.clear()
    user = call(
        app, "GET", (USER + "u-1").encode(), headers=[("X-API-Key", tools.CLIENT_KEY)]
    )
    assert json.loads(user.body) == SERVER_ANSWER
    assert len(forwarded_checks(upstream)) == 1


def test_an_inactive_or_remote_entry_with_a_key_the_relay_does_not_know_is_forwarded(
    hand, upstream, call, tools
):
    app = hand(
        document(
            inactive("off", future=1),
            {**remote("far"), "future": 1},
            local("needs-off", requires=[on("off")]),
            local("plain"),
        )
    )
    for flag in ("off", "far", "needs-off"):
        assert is_forwarded(app, call, tools, upstream, flag), flag
    local_answer(app, call, tools, upstream, "plain")


@pytest.mark.parametrize(
    "spoil",
    [
        lambda e: e.update(
            split=[{"value": "a", "weight": 50}, {"value": "b", "weight": 49}]
        ),
        lambda e: e.update(
            split=[{"value": "a", "weight": 101}, {"value": "b", "weight": -1}]
        ),
        lambda e: e.update(
            split=[{"value": "a", "weight": 50.0}, {"value": "b", "weight": 50}]
        ),
        lambda e: e.update(
            split=[{"value": "a", "weight": True}, {"value": "b", "weight": 99}]
        ),
        lambda e: e.update(
            split=[{"value": 1, "weight": 50}, {"value": "b", "weight": 50}]
        ),
        lambda e: e.update(split=[{"value": "a"}, {"value": "b", "weight": 100}]),
        lambda e: e.update(split=[]),
        lambda e: e["rules"].append(
            {
                "id": "r",
                "rollout_percentage": 100,
                "match": {"op": "and", "conditions": [], "groups": []},
                "value": 3,
            }
        ),
        lambda e: e.update(prerequisites=[]),
        lambda e: e.update(prerequisites=[{"key": "plain", "is": "off"}]),
        lambda e: e.update(prerequisites=[{"key": "plain", "is": True}]),
        lambda e: e.update(prerequisites=[{"key": "plain", "value": None}]),
        lambda e: e.update(prerequisites=[{"key": "plain", "is": "on", "value": "on"}]),
        lambda e: e.update(prerequisites=[on("plain"), on("plain")]),
        lambda e: e.update(prerequisites=[{"key": 7, "is": "on"}]),
        lambda e: e.update(rollout_percentage=50.0),
        lambda e: e.update(evaluation="later"),
        lambda e: e.pop("on_value"),
    ],
    ids=[
        "weights adding up to 99",
        "a weight above 100 and one below 0",
        "a weight 50.0",
        "a weight true",
        "a value of another type",
        "a part with no weight",
        "an empty split",
        "a rule value of another type",
        "no prerequisites listed",
        "is off",
        "is true",
        "a null value required",
        "both is and value",
        "a key twice",
        "a key that is not text",
        "a rollout that is not whole",
        "another evaluation",
        "no on value",
    ],
)
def test_an_entry_the_relay_cannot_read_is_forwarded_with_its_dependents(
    hand, upstream, call, tools, spoil
):
    spoilt = local("spoilt", **STRING)
    spoil(spoilt)
    app = hand(
        document(local("plain"), spoilt, local("needs-it", requires=[on("spoilt")]))
    )
    for flag in ("spoilt", "needs-it"):
        answer, sent = ask(app, call, tools, upstream, flag)
        assert (answer.status, sent, json.loads(answer.body)) == (
            200,
            1,
            SERVER_ANSWER,
        ), flag
    local_answer(app, call, tools, upstream, "plain")


@pytest.mark.regression
@pytest.mark.parametrize("key", [["x"], {"k": 1}, 7, None])
def test_a_prerequisite_whose_key_is_not_text_leaves_its_entry_unread(
    hand, upstream, call, tools, key
):
    """In any entry, remote and inactive ones included: the entry is not
    read, a flag requiring it is forwarded, and the rest of the document is
    still in use."""
    app = hand(
        document(
            {**remote("far"), "prerequisites": [{"key": key, "is": "on"}]},
            inactive("off", prerequisites=[{"key": key, "value": 1}]),
            local("needs-far", requires=[on("far")]),
            local("plain"),
        )
    )
    ruleset = app.poller.ruleset.value
    assert (ruleset.schema, ruleset.every_entry_read) == (2, False)
    assert sorted(ruleset.answerable) == ["plain"]
    for flag in ("far", "off", "needs-far"):
        assert is_forwarded(app, call, tools, upstream, flag), flag
    local_answer(app, call, tools, upstream, "plain")


def test_a_split_or_a_rule_value_on_a_boolean_flag_is_not_read(
    hand, upstream, call, tools
):
    rule = {
        "id": "r",
        "rollout_percentage": 100,
        "match": {"op": "and", "conditions": [], "groups": []},
        "value": True,
    }
    app = hand(
        document(
            local("split-bool", split=[{"value": True, "weight": 100}]),
            local("rule-bool", rules=[rule]),
            local("plain"),
        )
    )
    assert is_forwarded(app, call, tools, upstream, "split-bool")
    assert is_forwarded(app, call, tools, upstream, "rule-bool")
    local_answer(app, call, tools, upstream, "plain")


# --------------------------------------------------------------------------- prerequisites


@pytest.mark.regression
def test_an_off_prerequisite_never_meets_a_value_even_its_off_value(
    hand, upstream, call, tools
):
    """``base`` is inactive and its off value is the one required: still
    unmet, as the server answers it."""
    app = hand(
        document(
            inactive("base", value_type="string", off_value="v"),
            local("needs-v", requires=[equal_to("base", "v")], **STRING),
        )
    )
    body = local_answer(app, call, tools, upstream, "needs-v")
    assert (body["enabled"], body["reason"], body["value"]) == (
        False,
        "prerequisite",
        "off",
    )


NUMBER = {"value_type": "number", "off_value": 0}
JSON = {"value_type": "json", "off_value": []}


@pytest.mark.regression
@pytest.mark.parametrize(
    "required, value, met",
    [
        ({**NUMBER, "on_value": 3}, 3.0, True),
        ({**JSON, "on_value": {"a": 1}}, {"a": True}, False),
        ({**JSON, "on_value": [1]}, [True], False),
        ({**JSON, "on_value": {"a": 1, "b": [2, 3]}}, {"b": [2, 3.0], "a": 1}, True),
        ({**JSON, "on_value": {"a": 1}}, {"a": 1, "b": 2}, False),
        ({**JSON, "on_value": [1, 2]}, [2, 1], False),
        ({"value_type": "string", "on_value": "1", "off_value": "0"}, 1, None),
        ({**NUMBER, "on_value": 1}, True, None),
    ],
    ids=[
        "3 and 3.0",
        "true and 1",
        "[1] and [true]",
        "objects by keys",
        "another key",
        "order",
        "a number for a string flag",
        "true for a number flag",
    ],
)
def test_a_value_is_met_as_jsonb_compares(
    hand, upstream, call, tools, required, value, met
):
    app = hand(
        document(
            local("base", **required),
            local("needs", requires=[equal_to("base", value)]),
        )
    )
    if met is None:
        assert is_forwarded(app, call, tools, upstream, "needs")
        return
    body = local_answer(app, call, tools, upstream, "needs")
    assert (body["enabled"], body["reason"]) == (
        (True, "rollout") if met else (False, "prerequisite")
    )


def chain(length: int, prefix: str = "c") -> List[Dict[str, Any]]:
    """``c0`` requires ``c1`` ... requires ``c<length>``: *length* links."""
    return [
        local(f"{prefix}{i}", requires=[on(f"{prefix}{i + 1}")] if i < length else None)
        for i in range(length + 1)
    ]


@pytest.mark.regression
def test_four_links_are_forwarded_and_three_answered(hand, upstream, call, tools):
    app = hand(document(*chain(4)))
    assert sorted(app.poller.ruleset.value.answerable) == ["c1", "c2", "c3", "c4"]
    assert is_forwarded(app, call, tools, upstream, "c0")
    for flag in ("c1", "c2", "c3", "c4"):
        assert local_answer(app, call, tools, upstream, flag)["enabled"] is True


@pytest.mark.regression
def test_four_links_through_another_path_are_forwarded_whatever_is_evaluated_first(
    hand, upstream, call, tools
):
    """``top`` requires ``d`` (three links below it) and ``b``, which also
    requires ``d``: four links exist only through ``b``."""
    app = hand(
        document(
            local("top", requires=[on("d"), on("b")]),
            local("b", requires=[on("d")]),
            local("d", requires=[on("e")]),
            local("e", requires=[on("f")]),
            local("f"),
        )
    )
    assert sorted(app.poller.ruleset.value.answerable) == ["b", "d", "e", "f"]
    assert is_forwarded(app, call, tools, upstream, "top")
    for flag in ("b", "d", "e", "f"):
        local_answer(app, call, tools, upstream, flag)


@pytest.mark.regression
def test_more_than_twenty_flags_reached_are_forwarded_and_twenty_answered(
    hand, upstream, call, tools
):
    """``twenty-one`` reaches exactly 21 flags, through lists of at most 20:
    ``twenty`` and its 20."""
    leaves = [local(f"leaf{i}") for i in range(21)]
    app = hand(
        document(
            local("wide", requires=[on(f"leaf{i}") for i in range(21)]),
            local("twenty", requires=[on(f"leaf{i}") for i in range(20)]),
            local("twenty-one", requires=[on("twenty")]),
            local("over", requires=[on("twenty"), on("leaf20")]),
            *leaves,
        )
    )
    answerable = app.poller.ruleset.value.answerable
    assert {
        key: key in answerable for key in ("wide", "twenty-one", "over", "twenty")
    } == {"wide": False, "twenty-one": False, "over": False, "twenty": True}
    assert is_forwarded(app, call, tools, upstream, "wide")
    assert is_forwarded(app, call, tools, upstream, "twenty-one")
    assert is_forwarded(app, call, tools, upstream, "over")
    assert local_answer(app, call, tools, upstream, "twenty")["enabled"] is True


@pytest.mark.regression
def test_a_cycle_is_forwarded_and_so_is_every_flag_requiring_it(
    hand, upstream, call, tools
):
    app = hand(
        document(
            local("ping", requires=[on("pong")]),
            local("pong", requires=[on("ping")]),
            local("self", requires=[on("self")]),
            local("above", requires=[on("ping")]),
            local("plain"),
        )
    )
    assert sorted(app.poller.ruleset.value.answerable) == ["plain"]
    for flag in ("ping", "pong", "self", "above"):
        assert is_forwarded(app, call, tools, upstream, flag), flag
    local_answer(app, call, tools, upstream, "plain")


def test_a_long_chain_is_read_without_recursion_and_only_its_last_three_links_answered(
    hand, upstream, call, tools
):
    entries = chain(2000)
    app = hand(document(*entries))
    ruleset = app.poller.ruleset.value
    assert sorted(ruleset.answerable) == ["c1997", "c1998", "c1999", "c2000"]
    assert is_forwarded(app, call, tools, upstream, "c0")
    assert local_answer(app, call, tools, upstream, "c1997")["enabled"] is True


@pytest.mark.regression
@pytest.mark.parametrize(
    "required, requirement",
    [
        (remote("base"), on("base")),
        (None, on("base")),
        ({**local("base"), "future": 1}, on("base")),
        (local("base"), equal_to("base", True)),
        (inactive("base"), equal_to("base", False)),
        (local("base", **STRING), equal_to("base", 7)),
        (local("mid", requires=[on("base")]), on("mid")),
    ],
    ids=[
        "remote",
        "missing",
        "not read",
        "a boolean by value",
        "an inactive boolean by value",
        "a value of another type",
        "a flag requiring a missing one",
    ],
)
def test_a_local_flag_whose_prerequisite_the_relay_cannot_follow_is_forwarded(
    hand, upstream, call, tools, required, requirement
):
    """The document lists ``needs`` local; the relay decides for itself."""
    entries = [local("needs", requires=[requirement]), local("plain")]
    if required is not None:
        entries.append(required)
    app = hand(document(*entries))
    assert "needs" not in app.poller.ruleset.value.answerable
    assert is_forwarded(app, call, tools, upstream, "needs")
    local_answer(app, call, tools, upstream, "plain")


def test_a_prerequisite_that_cannot_be_answered_for_a_context_forwards_its_dependent(
    hand, upstream, call, tools
):
    gate = local(
        "gate",
        rules=[
            {
                "id": "r",
                "rollout_percentage": 100,
                "match": {
                    "op": "and",
                    "conditions": [
                        {"attribute": "plan", "operator": "is_not_null", "value": None}
                    ],
                    "groups": [],
                },
            }
        ],
    )
    app = hand(document(gate, local("gated", requires=[on("gate")])))
    assert (
        local_answer(app, call, tools, upstream, "gated", context={"plan": "pro"})[
            "enabled"
        ]
        is True
    )
    assert is_forwarded(app, call, tools, upstream, "gated", context={"plan": "a b"})


def test_the_evaluation_stops_at_its_limits_even_on_a_ruleset_built_by_hand():
    """The limits are decided when the document is read; the walk keeps them
    too, so no ruleset can make it longer."""
    flags = {e["key"]: e for e in chain(5)}
    flags.update(
        {
            e["key"]: e
            for e in (
                local("ping", requires=[on("pong")]),
                local("pong", requires=[on("ping")]),
            )
        }
    )
    wide = local("wide", requires=[on(f"leaf{i}") for i in range(21)])
    flags["wide"] = wide
    flags.update({f"leaf{i}": local(f"leaf{i}") for i in range(21)})
    ruleset = schema2.Ruleset2("v", flags, frozenset(flags), True)
    for key in ("c0", "c1", "ping", "pong", "wide"):
        assert schema2.evaluate(ruleset, key, "u-1", None) is DEFER, key
    assert schema2.evaluate(ruleset, "c2", "u-1", None)["enabled"] is True
    assert schema2.evaluate_all(ruleset, "u-1", None) is None


def test_a_flag_required_twice_on_one_check_is_evaluated_once(monkeypatch):
    flags = {
        e["key"]: e
        for e in (
            local("top", requires=[on("a"), on("b")]),
            local("a", requires=[on("shared")]),
            local("b", requires=[on("shared")]),
            local("shared"),
        )
    }
    ruleset = schema2.index_ruleset(document(*flags.values()))
    calls: List[str] = []
    real = schema2._Request._rules

    def counted(self, entry, key):
        calls.append(key)
        return real(self, entry, key)

    monkeypatch.setattr(schema2._Request, "_rules", counted)
    assert schema2.evaluate(ruleset, "top", "u-1", None)["enabled"] is True
    assert sorted(calls) == ["a", "b", "shared", "top"]


# --------------------------------------------------------------------------- reports, health, files


def test_a_prerequisite_evaluated_on_the_way_is_not_reported(
    hand, upstream, call, tools
):
    app = hand(document(local("gate"), local("gated", requires=[on("gate")])))
    for user in range(5):
        local_answer(app, call, tools, upstream, "gated", user=f"u-{user}")
    assert app.reporter._tallies == {"gated": [5, 5]}


def test_health_counts_the_flags_schema_2_answers(
    relay, upstream, served2, call, tools
):
    app = relay()
    tools.run(app.poller.poll_once)
    body = json.loads(call(app, "GET", b"/health").body)
    active = [e for e in served2.ruleset_2["flags"] if e["active"]]
    assert (body["ruleset_schema"], body["ruleset_version"]) == (
        2,
        served2.ruleset_2["version"],
    )
    assert (body["local_flags"], body["remote_flags"]) == (171, len(active) - 171)


def test_the_kept_ruleset_is_one_file_of_mode_0600_named_by_its_schema(
    relay, upstream, served2, data_dir, tools, call
):
    app = relay(RELAY_DATA_DIR=str(data_dir))
    tools.run(app.poller.poll_once)
    tag = hashlib.sha256(f"{tools.API_URL}\n{tools.SERVER_KEY}".encode()).hexdigest()[
        :16
    ]
    assert sorted(p.name for p in data_dir.iterdir()) == [
        f"keys-{tag}.json",
        f"ruleset-2-{tag}.json",
    ]
    for path in data_dir.iterdir():
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    kept = json.loads((data_dir / f"ruleset-2-{tag}.json").read_text(encoding="utf-8"))
    assert kept["document"] == served2.ruleset_2

    def down(request: Any) -> Any:
        raise httpx.ConnectError("down", request=request)

    upstream.reply = down
    restarted = relay(RELAY_DATA_DIR=str(data_dir))
    assert restarted.poller.ruleset.value.schema == 2
    upstream.requests.clear()
    body = json.loads(
        call(
            restarted,
            "GET",
            get_target("split-string", "user-3"),
            headers=[("X-API-Key", tools.CLIENT_KEY)],
        ).body
    )
    assert body["value"] in ("red", "green", "blue") and upstream.requests == []


def kept_files(data_dir: Path, tools: Any, times: Dict[int, float]) -> Store:
    """A ruleset file of each schema in *times*, confirmed at that time."""
    store = Store(str(data_dir), tools.API_URL, tools.SERVER_KEY)
    store.write(
        "keys", None, tools.keys_document(tools.CLIENT_KEY), None, min(times.values())
    )
    for schema, confirmed in times.items():
        held = (
            tools.vectors()["ruleset"] if schema == 1 else tools.vectors_2()["ruleset"]
        )
        store.write("ruleset", schema, held, None, confirmed)
    return store


@pytest.mark.regression
@pytest.mark.parametrize("later", [1, 2])
def test_with_both_files_at_start_the_one_confirmed_later_is_held_and_the_other_removed(
    relay, upstream, data_dir, tools, later
):
    clock = tools.FakeClock()
    times = {1: clock.now - 100, 2: clock.now - 100}
    times[later] = clock.now - 10
    store = kept_files(data_dir, tools, times)
    app = relay(clock=clock.clock(), RELAY_DATA_DIR=str(data_dir))
    assert app.poller.ruleset.value.schema == later
    assert app.poller.ruleset.age(app.clock) == 10
    names = sorted(p.name for p in data_dir.iterdir())
    assert names == sorted([store.name("keys"), store.name("ruleset", later)])


@pytest.mark.parametrize(
    "spoil",
    [
        lambda path: os.chmod(path, 0o644),
        lambda path: path.write_bytes(path.read_bytes()[:50]),
        None,
    ],
    ids=["one of mode 0644", "one truncated", "both confirmed at once"],
)
def test_with_both_files_at_start_and_one_unusable_neither_is_held(
    relay, upstream, data_dir, tools, caplog, spoil
):
    clock = tools.FakeClock()
    times = {1: clock.now - 100, 2: clock.now - 10}
    if spoil is None:
        times[1] = times[2]
    store = kept_files(data_dir, tools, times)
    if spoil is not None:
        spoil(data_dir / store.name("ruleset", 1))
    with caplog.at_level(logging.WARNING, logger="controlvar_relay"):
        app = relay(clock=clock.clock(), RELAY_DATA_DIR=str(data_dir))
    assert app.poller.ruleset is None and app.poller.keys is not None
    if spoil is not None:
        assert f"{FILE_IGNORED} ({store.name('ruleset', 1)})" in [
            r.getMessage() for r in caplog.records
        ]


def test_a_file_whose_name_says_another_schema_is_not_used(
    relay, upstream, data_dir, tools
):
    clock = tools.FakeClock()
    store = Store(str(data_dir), tools.API_URL, tools.SERVER_KEY)
    store.write(
        "keys", None, tools.keys_document(tools.CLIENT_KEY), None, clock.now - 5
    )
    store.write("ruleset", 1, tools.vectors_2()["ruleset"], None, clock.now - 5)
    app = relay(clock=clock.clock(), RELAY_DATA_DIR=str(data_dir))
    assert app.poller.ruleset is None


# --------------------------------------------------------------------------- values


@pytest.mark.parametrize(
    "a, b, equal",
    [
        (3, 3.0, True),
        (True, 1, False),
        (False, 0, False),
        ([1], [True], False),
        ({"a": 1, "b": [1, {"c": None}]}, {"b": [1.0, {"c": None}], "a": 1}, True),
        ({"a": 1}, {"a": 1, "b": None}, False),
        ([1, 2], [2, 1], False),
        ("1", 1, False),
        (None, None, True),
        (None, 0, False),
        ("é", "é", True),
    ],
)
def test_json_equal_compares_as_jsonb(a, b, equal):
    assert schema2.json_equal(a, b) is equal
    assert schema2.json_equal(b, a) is equal
