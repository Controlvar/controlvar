"""Flag checks the relay answers from the server's ruleset, and the ones it
forwards.

The relay holds tests/sdk-contract/ruleset-vectors.json's ruleset and a key
list with one application key (conftest's ``primed`` and ``documents``).
Every case of that file goes through the relay's HTTP: a case the file marks
``must_local`` whose user id the server's route takes is answered by the
relay with the file's ``enabled`` and ``reason`` and nothing sent upstream;
every other case reaches the server once. The counts are worked out from the
file, so a file that gains cases moves them.

Then each condition of a local answer, one at a time: a request that misses
it is forwarded, and the server's answer, whatever it is, comes back.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import httpx
import pytest
from controlvar_relay.polls import parse_utc

#: The server's limits, written out: the edges below are the server's, so a
#: relay limit that moved fails here. backend/tests/integration/relay pins the
#: relay's own constants equal to the server's by importing both.
USER_ID_MAX_LENGTH = 255
MAX_CONTEXT_BYTES = 8192
MAX_CONTEXT_DEPTH = 10

pytestmark = [pytest.mark.unit]

EVALUATE = "/api/v1/feature-flags/evaluate/"
USER = "/api/v1/feature-flags/user/"
#: evaluation_answer's keys, in its order.
ANSWER_KEYS = ["key", "enabled", "value", "value_type", "config", "reason"]
#: What the stub server answers to a check the relay forwards.
SERVER_ANSWER = {"from": "the server"}


def compact(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def escaped(text: str) -> str:
    """*text* percent-encoded as UTF-8, a lone surrogate included (it then
    arrives as bytes that are not UTF-8)."""
    return quote(text.encode("utf-8", "surrogatepass"), safe="")


def get_target(flag: str, user_id: str, context: Any = None) -> bytes:
    """The SDKs' request: the context as JSON with non-ASCII escaped."""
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


@pytest.fixture
def served(documents: Any) -> Any:
    documents.other = lambda request: httpx.Response(200, json=SERVER_ANSWER)
    return documents


def local_cases(vectors: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The cases the relay answers: ``must_local``, with a user id the
    server's route takes (1 to 255 characters)."""
    return [
        case
        for case in vectors["cases"]
        if case["must_local"] and 1 <= len(case["user_id"]) <= USER_ID_MAX_LENGTH
    ]


def check_answer(
    answer: Any, case: Dict[str, Any], ruleset: Dict[str, Any]
) -> Optional[str]:
    """What is wrong with a local answer to *case*, or None."""
    if answer.status != 200:
        return f"status {answer.status}"
    body = json.loads(answer.body)
    if list(body) != ANSWER_KEYS:
        return f"keys {list(body)}"
    if (body["enabled"], body["reason"]) != (
        case["expected"]["enabled"],
        case["expected"]["reason"],
    ):
        return f"answer {body['enabled']}, {body['reason']}"
    entry = next(f for f in ruleset["flags"] if f["key"] == case["flag"])
    if "value_type" not in entry:
        expected_value: Any = body["enabled"]
        expected_type = "boolean"
    else:
        expected_value = entry["on_value"] if body["enabled"] else entry["off_value"]
        expected_type = entry["value_type"]
    if (body["key"], body["value"], body["value_type"], body["config"]) != (
        case["flag"],
        expected_value,
        expected_type,
        None,
    ):
        return f"body {body}"
    return None


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_every_vector_case_is_answered_locally_or_forwarded_once(
    primed, upstream, served, call, tools, method
):
    vectors = tools.vectors()
    app = primed()
    local = local_cases(vectors)
    local_ids = {case["id"] for case in local}
    # The file's own count, less the six cases whose 300-character user id
    # the route refuses: they are forwarded, and the server answers 422.
    assert len(local) == vectors["counts"]["must_local"] - 6
    upstream.requests.clear()

    wrong, local_answers, forwarded = [], 0, 0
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
        if case["id"] in local_ids:
            problem = (
                "sent upstream"
                if sent
                else check_answer(answer, case, vectors["ruleset"])
            )
            local_answers += not problem
        else:
            problem = (
                None
                if (sent, json.loads(answer.body)) == (1, SERVER_ANSWER)
                else (f"forwarded {sent} times")
            )
            forwarded += not problem
        if problem:
            wrong.append((case["id"], problem))

    assert wrong == []
    assert local_answers == len(local)
    assert forwarded == len(vectors["cases"]) - len(local)
    assert app.answers.counters.answered_locally == len(local)


def test_the_user_route_is_answered_when_every_active_flag_answers(
    relay, upstream, documents, call, tools
):
    """Every active flag of the ruleset, inactive ones left out."""
    flags = [
        {
            "key": "all-on",
            "active": True,
            "evaluation": "local",
            "rollout_percentage": 100,
            "rules": [],
        },
        {
            "key": "all-off",
            "active": True,
            "evaluation": "local",
            "rollout_percentage": 0,
            "rules": [],
        },
        {
            "key": "us-only",
            "active": True,
            "evaluation": "local",
            "rollout_percentage": 0,
            "rules": [
                {
                    "id": "r1",
                    "rollout_percentage": 100,
                    "match": {
                        "op": "and",
                        "conditions": [
                            {"attribute": "country", "operator": "eq", "value": "US"}
                        ],
                        "groups": [],
                    },
                }
            ],
        },
        {"key": "switched-off", "active": False},
    ]
    documents.ruleset = {
        "schema": 1,
        "bucketing": "md5-mod100-v1",
        "version": "v-user",
        "flags": flags,
    }
    app = relay()
    tools.run(app.poller.poll_once)
    upstream.requests.clear()
    key = [("X-API-Key", tools.CLIENT_KEY)]

    answer = call(
        app,
        "GET",
        USER.encode() + b"u-1?context=%7B%22country%22%3A%22US%22%7D",
        headers=key,
    )
    assert json.loads(answer.body) == {
        "all-on": True,
        "all-off": False,
        "us-only": True,
    }
    answer = call(app, "GET", USER.encode() + b"u-1", headers=key)
    assert json.loads(answer.body) == {
        "all-on": True,
        "all-off": False,
        "us-only": False,
    }
    assert upstream.requests == []
    assert app.answers.counters.answered_locally == 2
    assert app.reporter._tallies == {
        "all-on": [2, 2],
        "all-off": [2, 0],
        "us-only": [2, 1],
    }


def test_the_user_route_is_forwarded_when_one_active_flag_is_the_servers(
    primed, upstream, served, call, tools
):
    """The vectors' ruleset has remote flags: the whole route is the server's."""
    app = primed()
    upstream.requests.clear()
    answer = call(
        app, "GET", USER.encode() + b"u-1", headers=[("X-API-Key", tools.CLIENT_KEY)]
    )
    assert json.loads(answer.body) == SERVER_ANSWER
    assert len(forwarded_checks(upstream)) == 1
    assert app.answers.counters.answered_locally == 0


# ----------------------------------------------------------------- the key

LOCAL_CASE = ("str-contains-0", "user-1", {"other": "x"})


def ask(app: Any, call: Any, headers: List[Any]) -> Any:
    return call(app, "GET", get_target(*LOCAL_CASE), headers=headers)


def test_a_listed_key_is_answered_locally(primed, upstream, served, call, tools):
    app = primed()
    upstream.requests.clear()
    answer = ask(app, call, [("X-API-Key", tools.CLIENT_KEY)])
    assert answer.status == 200 and list(json.loads(answer.body)) == ANSWER_KEYS
    assert forwarded_checks(upstream) == []


@pytest.mark.parametrize(
    "headers",
    [
        [],
        [("X-API-Key", "")],
        [("X-API-Key", "another-key")],
        [("X-API-Key", "client-key-1 ")],
        [("X-API-Key", "client-key-é")],
        [("X-API-Key", "another-key"), ("X-API-Key", "client-key-1")],
        [("X-API-Key", "client-key-1"), ("X-API-Key", "another-key")],
        [("X-API-Key", "client-key-1"), ("X-API-Key", "client-key-1")],
    ],
    ids=[
        "none",
        "empty",
        "unlisted",
        "a space",
        "not ascii",
        "two, listed second",
        "two, listed first",
        "the listed one twice",
    ],
)
def test_any_other_key_is_forwarded_and_the_server_answers(
    primed, upstream, served, call, tools, headers
):
    """The relay never answers 401 or 403 itself: the server's answer comes
    back, whatever it is."""
    served.other = lambda request: httpx.Response(
        401, json={"detail": "Invalid API Key"}
    )
    app = primed()
    upstream.requests.clear()
    answer = ask(app, call, headers)
    assert (answer.status, json.loads(answer.body)) == (
        401,
        {"detail": "Invalid API Key"},
    )
    assert len(forwarded_checks(upstream)) == 1
    assert app.answers.counters.forwarded_unlisted_key == 1
    assert app.answers.counters.answered_locally == 0


def test_a_key_outside_ascii_is_forwarded_whatever_the_list_holds(
    relay, upstream, served, call, tools
):
    """The server reads a header's bytes as Latin-1 and hashes them as UTF-8;
    the relay does not try to repeat that, whichever hash the list holds."""
    sent = "client-key-é"
    served.keys = {
        "environment": "production",
        "version": "v-non-ascii",
        "keys": sorted(
            (
                {"hash": hashlib.sha256(raw).hexdigest(), "expires_at": None}
                for raw in (sent.encode("utf-8"), sent.encode("latin-1"))
            ),
            key=lambda entry: entry["hash"],
        ),
    }
    app = relay()
    tools.run(app.poller.poll_once)
    upstream.requests.clear()
    answer = ask(app, call, [("X-API-Key", sent)])
    assert json.loads(answer.body) == SERVER_ANSWER
    assert app.answers.counters.forwarded_unlisted_key == 1


def test_a_key_past_its_expiry_is_forwarded(relay, upstream, served, call, tools):
    expires_at = "2026-12-01T00:00:10.000000Z"
    moment = parse_utc(expires_at)
    assert moment == datetime(2026, 12, 1, 0, 0, 10, tzinfo=timezone.utc).timestamp()
    clock = tools.FakeClock(wall=moment - 3600)
    served.keys = tools.keys_document(
        tools.CLIENT_KEY, expires={tools.CLIENT_KEY: expires_at}
    )
    app = relay(clock=clock.clock())
    tools.run(app.poller.poll_once)
    clock.now = moment - 0.001
    upstream.requests.clear()
    assert ask(app, call, [("X-API-Key", tools.CLIENT_KEY)]).status == 200
    assert forwarded_checks(upstream) == []
    clock.now = moment
    assert (
        json.loads(ask(app, call, [("X-API-Key", tools.CLIENT_KEY)]).body)
        == SERVER_ANSWER
    )
    assert len(forwarded_checks(upstream)) == 1


def test_nothing_is_answered_without_both_documents(
    relay, upstream, served, call, tools
):
    app = relay()
    upstream.requests.clear()
    assert (
        json.loads(ask(app, call, [("X-API-Key", tools.CLIENT_KEY)]).body)
        == SERVER_ANSWER
    )
    served.ruleset = {
        "schema": 3,
        "bucketing": "md5-mod100-v1",
        "version": "v3",
        "flags": [],
    }
    tools.run(app.poller.poll_once)
    assert app.poller.keys is not None and app.poller.ruleset is None
    assert (
        json.loads(ask(app, call, [("X-API-Key", tools.CLIENT_KEY)]).body)
        == SERVER_ANSWER
    )
    assert app.answers.counters.answered_locally == 0


def test_an_error_in_a_local_answer_forwards_the_check(
    primed, upstream, served, call, tools, monkeypatch
):
    app = primed()

    def broken(*args):
        raise KeyError("a bug")

    monkeypatch.setattr(app.answers, "_listed", broken)
    upstream.requests.clear()
    answer = ask(app, call, [("X-API-Key", tools.CLIENT_KEY)])
    assert (answer.status, json.loads(answer.body)) == (200, SERVER_ANSWER)
    assert len(forwarded_checks(upstream)) == 1


def test_the_ruleset_itself_is_always_the_servers_answer(
    primed, upstream, served, call, tools
):
    """The relay never serves its own copy, to any key: GET /sdk/ruleset is
    forwarded, and the server decides who may have it."""
    served_body = b'{"served":"by the server"}'
    app = primed()
    upstream.reply = lambda request: (
        httpx.Response(403, content=served_body)
        if request.headers.get("x-api-key") != tools.SERVER_KEY
        else served.reply(request)
    )
    upstream.requests.clear()
    answer = call(
        app, "GET", b"/api/v1/sdk/ruleset", headers=[("X-API-Key", tools.CLIENT_KEY)]
    )
    assert (answer.status, answer.body) == (403, served_body)
    assert [r.url.path for r in upstream.requests] == ["/api/v1/sdk/ruleset"]
    assert upstream.requests[0].headers.get_list("x-api-key") == [tools.CLIENT_KEY]


def test_a_flag_keyed_activate_is_answered_from_the_ruleset_on_post_as_on_get(
    relay, upstream, documents, call, tools
):
    """A flag keyed ``activate`` is checked like any other key: the server's
    POST evaluate route takes ``POST .../evaluate/activate`` (#2413), so with
    the flag in the ruleset and a listed key, the relay answers it itself and
    sends nothing, as it answers GET."""
    documents.ruleset = {
        "schema": 1,
        "bucketing": "md5-mod100-v1",
        "version": "v-activate",
        "flags": [
            {
                "key": "activate",
                "active": True,
                "evaluation": "local",
                "rollout_percentage": 100,
                "rules": [],
            }
        ],
    }
    app = relay()
    tools.run(app.poller.poll_once)
    upstream.requests.clear()
    answer = call(
        app,
        "POST",
        EVALUATE.encode() + b"activate",
        headers=[("X-API-Key", tools.CLIENT_KEY), ("Content-Type", "application/json")],
        body=b'{"user_id":"u-1"}',
    )
    assert answer.status == 200, (answer.status, answer.body)
    assert json.loads(answer.body)["key"] == "activate"
    assert upstream.requests == []
    assert app.answers.counters.answered_locally == 1
    get = call(
        app,
        "GET",
        get_target("activate", "u-1"),
        headers=[("X-API-Key", tools.CLIENT_KEY)],
    )
    assert json.loads(get.body)["enabled"] is True


# ----------------------------------------------------------------- the inputs


def text_of_size(size: int) -> Dict[str, str]:
    """A context whose compact JSON is *size* bytes."""
    context = {"a": ""}
    context["a"] = "x" * (size - len(compact(context).encode()))
    assert len(compact(context).encode()) == size
    return context


def nested(depth: int) -> Dict[str, Any]:
    """A context *depth* levels deep, the context itself level 1."""
    context: Dict[str, Any] = {"country": "US"}
    for _ in range(depth - 1):
        context = {"n": context}
    return context


#: (name, GET target query or POST body, answered locally?)
GET_EDGES = [
    ("user id of the longest length", "user_id=" + "u" * USER_ID_MAX_LENGTH, True),
    ("user id one longer", "user_id=" + "u" * (USER_ID_MAX_LENGTH + 1), False),
    ("empty user id", "user_id=", False),
    ("no user id", "context=%7B%7D", False),
    ("user id twice", "user_id=u-1&user_id=u-1", False),
    ("context twice", "user_id=u-1&context=%7B%7D&context=%7B%7D", False),
    ("another parameter", "user_id=u-1&flag=x", False),
    ("a NUL in the user id", "user_id=u%00", False),
    ("a context of null: the server answers 422", "user_id=u-1&context=null", False),
    ("a user id whose escapes are not UTF-8", "user_id=u%FF", False),
    ("an encoded surrogate in the user id", "user_id=u%ED%A0%80", False),
    ("an empty context", "user_id=u-1&context=", True),
    (
        "context of the largest size",
        "user_id=u-1&context="
        + quote(compact(text_of_size(MAX_CONTEXT_BYTES)), safe=""),
        True,
    ),
    (
        "context one byte larger",
        "user_id=u-1&context="
        + quote(compact(text_of_size(MAX_CONTEXT_BYTES + 1)), safe=""),
        False,
    ),
    (
        "context text larger, compact JSON not",
        "user_id=u-1&context="
        + quote(compact(text_of_size(MAX_CONTEXT_BYTES - 1)) + " ", safe=""),
        True,
    ),
    (
        "context text two bytes larger",
        "user_id=u-1&context="
        + quote(compact(text_of_size(MAX_CONTEXT_BYTES - 1)) + "  ", safe=""),
        False,
    ),
    (
        "context of the greatest depth",
        "user_id=u-1&context=" + quote(compact(nested(MAX_CONTEXT_DEPTH)), safe=""),
        True,
    ),
    (
        "context one deeper",
        "user_id=u-1&context=" + quote(compact(nested(MAX_CONTEXT_DEPTH + 1)), safe=""),
        False,
    ),
    (
        "a NUL in the context",
        "user_id=u-1&context=" + quote('{"a":"\\u0000"}', safe=""),
        False,
    ),
    (
        "a NUL in a context key",
        "user_id=u-1&context=" + quote('{"\\u0000":"a"}', safe=""),
        False,
    ),
    (
        "a lone surrogate in the context",
        "user_id=u-1&context=" + quote('{"a":"\\ud800"}', safe=""),
        False,
    ),
    ("NaN in the context", "user_id=u-1&context=" + quote('{"a":NaN}', safe=""), False),
    (
        "an infinite number",
        "user_id=u-1&context=" + quote('{"a":1e400}', safe=""),
        False,
    ),
    ("a context that is a list", "user_id=u-1&context=%5B%5D", False),
    ("a context that is not JSON", "user_id=u-1&context=%7Bx", False),
]


@pytest.mark.parametrize("name, query, local", GET_EDGES, ids=[e[0] for e in GET_EDGES])
def test_each_edge_of_a_get_check(
    primed, upstream, served, call, tools, name, query, local
):
    app = primed()
    upstream.requests.clear()
    answer = call(
        app,
        "GET",
        (EVALUATE + "str-contains-0?" + query).encode("ascii"),
        headers=[("X-API-Key", tools.CLIENT_KEY)],
    )
    sent = len(forwarded_checks(upstream))
    if local:
        assert (sent, list(json.loads(answer.body))) == (0, ANSWER_KEYS)
    else:
        assert (sent, json.loads(answer.body)) == (1, SERVER_ANSWER)


POST_EDGES = [
    ("user id and context", {"user_id": "u-1", "context": {"other": "x"}}, None, True),
    ("user id only", {"user_id": "u-1"}, None, True),
    ("a null context", {"user_id": "u-1", "context": None}, None, True),
    ("a charset", {"user_id": "u-1"}, "application/json; charset=utf-8", True),
    (
        "user id of the longest length",
        {"user_id": "u" * USER_ID_MAX_LENGTH},
        None,
        True,
    ),
    ("user id one longer", {"user_id": "u" * (USER_ID_MAX_LENGTH + 1)}, None, False),
    ("another key", {"user_id": "u-1", "extra": 1}, None, False),
    ("no user id", {"context": {}}, None, False),
    ("a number for a user id", {"user_id": 123}, None, False),
    ("true for a user id", {"user_id": True}, None, False),
    ("an empty user id", {"user_id": ""}, None, False),
    ("a NUL in the user id", {"user_id": "u\u0000"}, None, False),
    ("a context that is a list", {"user_id": "u-1", "context": []}, None, False),
    ("a context that is a string", {"user_id": "u-1", "context": "{}"}, None, False),
    (
        "context one deeper",
        {"user_id": "u-1", "context": nested(MAX_CONTEXT_DEPTH + 1)},
        None,
        False,
    ),
    (
        "context one byte larger",
        {"user_id": "u-1", "context": text_of_size(MAX_CONTEXT_BYTES + 1)},
        None,
        False,
    ),
    (
        "context of the largest size",
        {"user_id": "u-1", "context": text_of_size(MAX_CONTEXT_BYTES)},
        None,
        True,
    ),
    ("plain text", {"user_id": "u-1"}, "text/plain", False),
    ("no content type", {"user_id": "u-1"}, "", False),
    ("another JSON type", {"user_id": "u-1"}, "application/merge-patch+json", False),
    ("not an object", ["u-1"], None, False),
]


@pytest.mark.parametrize(
    "name, document, content_type, local", POST_EDGES, ids=[e[0] for e in POST_EDGES]
)
def test_each_edge_of_a_post_check(
    primed, upstream, served, call, tools, name, document, content_type, local
):
    app = primed()
    upstream.requests.clear()
    headers = [("X-API-Key", tools.CLIENT_KEY)]
    if content_type != "":
        headers.append(("Content-Type", content_type or "application/json"))
    answer = call(
        app,
        "POST",
        (EVALUATE + "str-contains-0").encode(),
        headers=headers,
        body=json.dumps(document).encode(),
    )
    sent = len(forwarded_checks(upstream))
    if local:
        assert (sent, list(json.loads(answer.body))) == (0, ANSWER_KEYS)
    else:
        assert (sent, json.loads(answer.body)) == (1, SERVER_ANSWER)


@pytest.mark.parametrize(
    "body",
    [
        b'{"user_id":"u-1"',
        b"\xef\xbb\xbf" + b'{"user_id":"u-1"}',
        b'{"user_id":"u\xed\xa0\x80"}',
    ],
    ids=["not JSON", "a byte order mark", "an encoded surrogate"],
)
def test_a_post_body_the_relay_would_read_otherwise_is_forwarded(
    primed, upstream, served, call, tools, body
):
    app = primed()
    upstream.requests.clear()
    answer = call(
        app,
        "POST",
        (EVALUATE + "str-contains-0").encode(),
        headers=[("X-API-Key", tools.CLIENT_KEY), ("Content-Type", "application/json")],
        body=body,
    )
    assert (len(forwarded_checks(upstream)), json.loads(answer.body)) == (
        1,
        SERVER_ANSWER,
    )


def test_two_content_types_are_forwarded(primed, upstream, served, call, tools):
    app = primed()
    upstream.requests.clear()
    answer = call(
        app,
        "POST",
        (EVALUATE + "str-contains-0").encode(),
        headers=[
            ("X-API-Key", tools.CLIENT_KEY),
            ("Content-Type", "application/json"),
            ("Content-Type", "text/plain"),
        ],
        body=b'{"user_id":"u-1"}',
    )
    assert json.loads(answer.body) == SERVER_ANSWER


@pytest.mark.parametrize(
    "path, local",
    [
        (EVALUATE + "str-contains-0", True),
        (EVALUATE + "str-contains-%30", True),
        (EVALUATE + "drapeau-%C3%A9t%C3%A9", True),
        (EVALUATE + "drapeau-%E9t%E9", False),
        # Decoded once, as the server decodes it, this is "str%2Dcontains-0":
        # no such flag, and the server answers 404.
        (EVALUATE + "str%252Dcontains-0", False),
        (EVALUATE + "no-such-flag", False),
    ],
)
def test_the_flag_key_is_the_path_decoded_once_as_utf8(
    primed, upstream, served, call, tools, path, local
):
    app = primed()
    upstream.requests.clear()
    answer = call(
        app,
        "GET",
        (path + "?user_id=user-1").encode(),
        headers=[("X-API-Key", tools.CLIENT_KEY)],
    )
    if local:
        assert len(forwarded_checks(upstream)) == 0
        assert json.loads(answer.body)["key"] == path.rsplit("/", 1)[1].replace(
            "%30", "0"
        ).replace("%C3%A9", "é")
    else:
        assert json.loads(answer.body) == SERVER_ANSWER


@pytest.mark.parametrize(
    "target, local",
    [
        (USER + "u-1", True),
        (USER + "u-1?context=%7B%7D", True),
        (USER + "u" * USER_ID_MAX_LENGTH, True),
        (USER + "u" * (USER_ID_MAX_LENGTH + 1), False),
        (USER + "u-1?user_id=u-1", False),
        (USER + "u-1?context=%7B%7D&context=%7B%7D", False),
        (USER + "u-1?other=1", False),
        (USER + "u%00", False),
        (
            USER
            + "u-1?context="
            + quote(compact(nested(MAX_CONTEXT_DEPTH + 1)), safe=""),
            False,
        ),
    ],
)
def test_each_edge_of_the_user_route(
    relay, upstream, served, call, tools, target, local
):
    served.ruleset = {
        "schema": 1,
        "bucketing": "md5-mod100-v1",
        "version": "v-user-edges",
        "flags": [
            {
                "key": "all-on",
                "active": True,
                "evaluation": "local",
                "rollout_percentage": 100,
                "rules": [],
            }
        ],
    }
    app = relay()
    tools.run(app.poller.poll_once)
    upstream.requests.clear()
    answer = call(
        app, "GET", target.encode(), headers=[("X-API-Key", tools.CLIENT_KEY)]
    )
    if local:
        assert (len(forwarded_checks(upstream)), json.loads(answer.body)) == (
            0,
            {"all-on": True},
        )
    else:
        assert json.loads(answer.body) == SERVER_ANSWER


def test_a_local_answer_carries_the_relays_cors_headers_for_a_listed_site(
    primed, upstream, served, call, tools
):
    app = primed(CORS_ORIGINS="https://app.example.com")
    answer = call(
        app,
        "GET",
        get_target(*LOCAL_CASE),
        headers=[
            ("X-API-Key", tools.CLIENT_KEY),
            ("Origin", "https://app.example.com"),
        ],
    )
    assert answer.status == 200
    assert answer.header("access-control-allow-origin") == "https://app.example.com"
    assert answer.header("content-type") == "application/json"
    other = call(
        app,
        "GET",
        get_target(*LOCAL_CASE),
        headers=[
            ("X-API-Key", tools.CLIENT_KEY),
            ("Origin", "https://other.example.com"),
        ],
    )
    assert other.status == 200
    assert [n for n in other.names() if n.startswith("access-control-")] == []
