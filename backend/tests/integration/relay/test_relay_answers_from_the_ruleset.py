"""The flag relay answers flag checks from the real server's ruleset.

The relay's upstream is the API itself (``httpx.ASGITransport`` around
``backend.app.main.app``), on a real database, with real keys: the relay polls
the server's key list and ruleset, and each answer it gives is compared with
the same request sent to the API directly (status, parsed body and, for the
evaluate routes, the order of its keys). A recording transport counts what
reaches the server, so a local answer is one that did not.

The relay's limits are the server's, read by importing both.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Tuple, get_args
from urllib.parse import quote

import anyio
import httpx
import pytest
from controlvar_relay import answers as relay_answers
from controlvar_relay import polls as relay_polls
from controlvar_relay import reports as relay_reports
from controlvar_relay.app import RelayApp, create_app
from controlvar_relay.settings import Settings

from backend.app.api.v1.endpoints import feature_flags as flag_routes
from backend.app.api.v1.endpoints import flag_evaluations
from backend.app.core import context_limits
from backend.app.main import app
from backend.app.models.api_key import APIKey
from backend.app.models.feature_flag import FeatureFlag, FeatureFlagStatus
from backend.app.models.metrics.metric import MetricType, RawMetric
from backend.app.models.user import User, UserRole
from backend.app.services import sdk_evaluation_service
from backend.tests.integration.api.route_helpers import api_client, make_user
from backend.tests.integration.key_environments import configure, environment_key

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[4]
API_URL = "http://controlvar-api.internal:8000"
EVALUATE = "/api/v1/feature-flags/evaluate/"
USER = "/api/v1/feature-flags/user/"
ANSWER_KEYS = ["key", "enabled", "value", "value_type", "config", "reason"]
US = {
    "logical_operator": "AND",
    "groups": [
        {
            "logical_operator": "AND",
            "conditions": [
                {"attribute": "country", "operator": "equals", "value": "US"}
            ],
        }
    ],
}
SEMVER = {
    "logical_operator": "AND",
    "groups": [
        {
            "logical_operator": "AND",
            "conditions": [
                {"attribute": "app_version", "operator": "semver_gte", "value": "2.0.0"}
            ],
        }
    ],
}


class Recording(httpx.AsyncBaseTransport):
    """The API, counting each request the relay sends it."""

    def __init__(self) -> None:
        self.inner = httpx.ASGITransport(app=app)
        self.sent: List[Tuple[str, str]] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.sent.append((request.method, request.url.path))
        return await self.inner.handle_async_request(request)

    def checks(self) -> int:
        return sum(
            1 for _, path in self.sent if path.startswith("/api/v1/feature-flags/")
        )


def make_relay(server_key: str, **environ: str) -> Tuple[RelayApp, Recording]:
    upstream = Recording()
    relay = create_app(
        Settings.from_environ(
            {
                "CONTROLVAR_API_URL": API_URL,
                "CONTROLVAR_SERVER_KEY": server_key,
                **environ,
            }
        ),
        transport=upstream,
    )
    return relay, upstream


def poll(relay: RelayApp) -> float:
    return anyio.run(relay.poller.poll_once)


def through(
    relay: RelayApp,
    method: str,
    path: str,
    headers: Dict[str, str],
    content: bytes = b"",
) -> httpx.Response:
    async def go() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=relay), base_url="http://relay.test:8081"
        ) as c:
            response = await c.request(method, path, headers=headers, content=content)
            await response.aread()
            return response

    return anyio.run(go)


@pytest.fixture
def world(db_session):
    """A developer, a relay key and an application key of each environment."""
    owner = make_user(db_session, UserRole.DEVELOPER, tag="relay")
    keys = {
        (environment, kind): environment_key(
            db_session, owner, environment, "sdk:ruleset" if kind == "relay" else None
        )["X-API-Key"]
        for environment in ("production", "staging", "development")
        for kind in ("relay", "app")
    }
    with api_client(db_session) as client:
        yield owner, keys, client


def flag(db_session, owner: User, **fields: Any) -> FeatureFlag:
    row = FeatureFlag(
        key=f"relay-{uuid.uuid4().hex[:10]}",
        name="Relay answers",
        owner_id=owner.id,
        status=fields.pop("status", FeatureFlagStatus.ACTIVE),
        rollout_percentage=fields.pop("rollout_percentage", 100),
        **fields,
    )
    db_session.add(row)
    db_session.commit()
    db_session.refresh(row)
    return row


def the_flags(db_session, owner: User) -> Dict[str, FeatureFlag]:
    return {
        "boolean": flag(db_session, owner),
        "rollout": flag(db_session, owner, rollout_percentage=50),
        "string, rule": flag(
            db_session,
            owner,
            rollout_percentage=0,
            targeting_rules=US,
            value_type="string",
            on_value="blue",
            off_value="grey",
        ),
        "number": flag(
            db_session,
            owner,
            rollout_percentage=50,
            value_type="number",
            on_value=2.5,
            off_value=1,
        ),
        "json": flag(
            db_session,
            owner,
            value_type="json",
            on_value={"b": 1, "aa": [1, 2]},
            off_value={"off": True},
        ),
        "inactive": flag(db_session, owner, status=FeatureFlagStatus.INACTIVE),
        "remote": flag(db_session, owner, rollout_percentage=0, targeting_rules=SEMVER),
    }


CONTEXTS = [None, {"country": "US"}, {"country": "FR", "app_version": "2.1.0"}]
USERS = [f"user-{i}" for i in range(8)]


def compare(
    client: Any,
    relay: RelayApp,
    upstream: Recording,
    key: str,
    local: bool,
    flag_key: str,
) -> List[str]:
    """Every user and context, GET and POST, through the relay and direct."""
    problems = []
    for user in USERS:
        for context in CONTEXTS:
            query = f"?user_id={user}"
            if context is not None:
                query += "&context=" + quote(json.dumps(context), safe="")
            post = json.dumps({"user_id": user, "context": context}).encode()
            for method, path, content in (
                ("GET", EVALUATE + flag_key + query, b""),
                ("POST", EVALUATE + flag_key, post),
            ):
                headers = {"X-API-Key": key, "Content-Type": "application/json"}
                direct = client.request(method, path, headers=headers, content=content)
                before = upstream.checks()
                relayed = through(relay, method, path, headers, content)
                sent = upstream.checks() - before
                if (relayed.status_code, relayed.json()) != (
                    direct.status_code,
                    direct.json(),
                ):
                    problems.append(f"{method} {flag_key} {user} {context}: differs")
                elif list(relayed.json()) != list(direct.json()):
                    problems.append(
                        f"{method} {flag_key}: key order {list(relayed.json())}"
                    )
                elif sent != (0 if local else 1):
                    problems.append(
                        f"{method} {flag_key} {user} {context}: sent {sent}"
                    )
    return problems


def entries(relay: RelayApp) -> Dict[str, Dict[str, Any]]:
    return dict(relay.poller.ruleset.value.flags)


def test_the_evaluator_the_relay_uses_is_this_trees():
    """Both schemas: schema 1 through ``evaluate_locally``, schema 2 through
    the same evaluator's public names."""
    import controlvar.evaluator
    from controlvar_relay import schema2 as relay_schema2

    origin = Path(controlvar.evaluator.__file__).resolve()
    assert origin == (REPO / "sdk" / "python" / "controlvar" / "evaluator.py").resolve()
    assert relay_answers.evaluate_locally is controlvar.evaluator.evaluate_locally
    for name in ("evaluate_group", "flatten_context", "in_rollout", "entry_value_type"):
        assert getattr(relay_schema2, name) is getattr(controlvar.evaluator, name), name
    assert relay_schema2.index_schema_1 is controlvar.evaluator.index_ruleset


@pytest.mark.parametrize("environment", ["production", "staging"])
def test_each_flag_through_the_relay_is_the_servers_answer(
    db_session, world, environment
):
    owner, keys, client = world
    flags = the_flags(db_session, owner)
    if environment != "production":
        for name, row in flags.items():
            configure(
                db_session,
                row,
                environment,
                is_active=name != "inactive",
                rollout_percentage=row.rollout_percentage,
                targeting_rules=row.targeting_rules,
            )
    relay, upstream = make_relay(keys[(environment, "relay")])
    assert poll(relay) > 0 and relay.poller.usable() is not None
    held = entries(relay)
    assert relay.poller.keys.value.environment == environment
    for name, row in flags.items():
        entry = held[row.key]
        expected = {"inactive": False, "remote": "remote"}.get(name, "local")
        assert (entry["active"] and entry.get("evaluation")) == expected, (name, entry)

    problems = []
    for name, row in flags.items():
        problems += compare(
            client,
            relay,
            upstream,
            keys[(environment, "app")],
            name != "remote",
            row.key,
        )
    assert problems == []

    # Byte for byte for the flags whose values JSON writes one way only.
    for name in ("boolean", "rollout", "string, rule", "number", "inactive"):
        path = (
            EVALUATE
            + flags[name].key
            + "?user_id=user-3&context=%7B%22country%22%3A%22US%22%7D"
        )
        headers = {"X-API-Key": keys[(environment, "app")]}
        assert (
            through(relay, "GET", path, headers).content
            == client.get(path, headers=headers).content
        )


def test_the_user_route_through_the_relay_is_the_servers(db_session, world):
    """In development, where only the flags this test configures are on
    (unless another test of the same run configured some there too): with a
    remote flag on, the route is the server's; with it off, every active
    flag is local and the relay answers it."""
    owner, keys, client = world
    flags = the_flags(db_session, owner)
    for name, row in flags.items():
        configure(
            db_session,
            row,
            "development",
            is_active=name != "inactive",
            rollout_percentage=row.rollout_percentage,
            targeting_rules=row.targeting_rules,
        )
    relay, upstream = make_relay(keys[("development", "relay")])
    headers = {"X-API-Key": keys[("development", "app")]}
    for remote_on in (True, False):
        if not remote_on:
            configure(db_session, flags["remote"], "development", is_active=False)
        poll(relay)
        every_one_local = all(
            entry.get("evaluation") == "local"
            for entry in entries(relay).values()
            if entry["active"]
        )
        for user in USERS[:3]:
            for context in CONTEXTS:
                path = (
                    USER
                    + user
                    + (
                        ""
                        if context is None
                        else "?context=" + quote(json.dumps(context), safe="")
                    )
                )
                direct = client.get(path, headers=headers)
                before = upstream.checks()
                relayed = through(relay, "GET", path, headers)
                assert (relayed.status_code, relayed.json()) == (200, direct.json())
                assert set(relayed.json()) == set(direct.json())
                sent = upstream.checks() - before
                if remote_on:
                    assert sent == 1
                else:
                    assert sent == (0 if every_one_local else 1)


def answered(
    relay: RelayApp, upstream: Recording, key: str, flag_key: str
) -> Tuple[int, bool]:
    before = upstream.checks()
    response = through(
        relay, "GET", EVALUATE + flag_key + "?user_id=user-1", {"X-API-Key": key}
    )
    return response.status_code, upstream.checks() == before


@pytest.mark.parametrize("change", ["revoked", "expired", "owner inactive"])
def test_a_key_the_server_stops_accepting_is_forwarded_after_the_next_poll(
    db_session, world, change
):
    """Until the next poll the relay still answers for it (the lag the docs
    state); after it, the request is forwarded and the server's 401 comes
    back, as the server answers it directly."""
    owner, keys, client = world
    holder = make_user(db_session, UserRole.DEVELOPER, tag="holder")
    app_key = environment_key(db_session, holder, "production")["X-API-Key"]
    row = flag(db_session, owner)
    relay, upstream = make_relay(keys[("production", "relay")])
    poll(relay)
    assert answered(relay, upstream, app_key, row.key) == (200, True)

    stored = db_session.query(APIKey).filter(APIKey.user_id == holder.id).one()
    if change == "revoked":
        stored.is_active = False
    elif change == "expired":
        stored.expires_at = datetime.utcnow() - timedelta(minutes=1)
    else:
        db_session.query(User).filter(User.id == holder.id).update({"is_active": False})
    db_session.commit()
    assert answered(relay, upstream, app_key, row.key) == (200, True)

    poll(relay)
    path = EVALUATE + row.key + "?user_id=user-1"
    direct = client.get(path, headers={"X-API-Key": app_key})
    relayed = through(relay, "GET", path, {"X-API-Key": app_key})
    assert (relayed.status_code, relayed.json()) == (direct.status_code, direct.json())
    assert direct.status_code == 401
    assert relay.answers.counters.forwarded_unlisted_key >= 1


def test_local_answers_are_reported_and_recorded_exactly(db_session, world):
    owner, keys, client = world
    row = flag(db_session, owner, rollout_percentage=50)
    relay, upstream = make_relay(keys[("production", "relay")])
    poll(relay)
    enabled = 0
    for user in USERS:
        response = through(
            relay,
            "GET",
            EVALUATE + row.key + f"?user_id={user}",
            {"X-API-Key": keys[("production", "app")]},
        )
        enabled += response.json()["enabled"]
    assert upstream.checks() == 0
    direct = client.get(
        EVALUATE + row.key + "?user_id=user-0",
        headers={"X-API-Key": keys[("production", "app")]},
    )
    assert direct.status_code == 200
    anyio.run(relay.reporter.flush)
    assert relay.reporter.totals["accepted"] == len(USERS)

    relay_key_id = (
        db_session.query(APIKey.id)
        .filter(APIKey.key == sdk_key_hash(keys[("production", "relay")]))
        .scalar()
    )
    db_session.expire_all()
    rows = (
        db_session.query(RawMetric)
        .filter(
            RawMetric.feature_flag_id == row.id,
            RawMetric.metric_type == MetricType.FLAG_EVALUATION.value,
        )
        .all()
    )
    reported = [
        r for r in rows if (r.meta_data or {}).get("api_key_id") == str(relay_key_id)
    ]
    assert sum(r.count for r in reported) == len(USERS)
    assert sum(r.meta_data["enabled_count"] for r in reported) == enabled
    assert all(r.meta_data["source"] == sdk_evaluation_service.SOURCE for r in reported)


def test_a_staging_relays_reports_come_back_environment_and_record_nothing(
    db_session, world
):
    owner, keys, client = world
    row = flag(db_session, owner)
    configure(db_session, row, "staging", is_active=True, rollout_percentage=100)
    relay, upstream = make_relay(keys[("staging", "relay")])
    poll(relay)
    for user in USERS[:3]:
        through(
            relay,
            "GET",
            EVALUATE + row.key + f"?user_id={user}",
            {"X-API-Key": keys[("staging", "app")]},
        )
    anyio.run(relay.reporter.flush)
    assert relay.reporter.totals["environment"] == 3
    assert relay.reporter.totals["accepted"] == 0


def sdk_key_hash(key: str) -> str:
    from backend.app.core.security import hash_api_key

    return hash_api_key(key)


def test_the_relays_limits_are_the_servers():
    assert relay_answers.USER_ID_MAX_LENGTH == flag_routes.USER_ID_MAX_LENGTH
    assert relay_answers.MAX_CONTEXT_BYTES == context_limits.MAX_CONTEXT_BYTES
    assert relay_answers.MAX_CONTEXT_DEPTH == context_limits.MAX_CONTEXT_DEPTH
    assert relay_reports.MAX_ENTRIES == flag_evaluations.MAX_ENTRIES
    assert relay_reports.MAX_COUNT == flag_evaluations.MAX_COUNT
    assert (
        relay_reports.MAX_WINDOW_SECONDS == flag_evaluations.MAX_WINDOW.total_seconds()
    )
    code = flag_evaluations.FlagEvaluationError.model_fields["code"].annotation
    assert set(relay_reports.CODES) == set(get_args(code))
    routes = {(m.upper(), p) for p, ops in app.openapi()["paths"].items() for m in ops}
    assert {
        ("GET", relay_polls.KEYS_PATH),
        ("GET", relay_polls.RULESET_PATH),
        ("POST", relay_reports.EVALUATIONS_PATH),
    } <= routes


def deep(depth: int) -> Dict[str, Any]:
    context: Dict[str, Any] = {"country": "US"}
    for _ in range(depth - 1):
        context = {"n": context}
    return context


def sized(size: int) -> Dict[str, str]:
    context = {"a": ""}
    context["a"] = "x" * (size - len(json.dumps(context, separators=(",", ":"))))
    return context


@pytest.mark.parametrize(
    "query, local",
    [
        ("user_id=" + "u" * 255, True),
        ("user_id=" + "u" * 256, False),
        (
            "user_id=u-1&context="
            + quote(json.dumps(sized(8192), separators=(",", ":")), safe=""),
            True,
        ),
        (
            "user_id=u-1&context="
            + quote(json.dumps(sized(8193), separators=(",", ":")), safe=""),
            False,
        ),
        (
            "user_id=u-1&context="
            + quote(json.dumps(deep(10), separators=(",", ":")), safe=""),
            True,
        ),
        (
            "user_id=u-1&context="
            + quote(json.dumps(deep(11), separators=(",", ":")), safe=""),
            False,
        ),
        ("user_id=u%00", False),
        ("user_id=", False),
        ("user_id=u-1&context=null", False),
    ],
)
def test_at_each_limit_the_relay_answers_as_the_server_does(
    db_session, world, query, local
):
    owner, keys, client = world
    row = flag(db_session, owner, rollout_percentage=50)
    relay, upstream = make_relay(keys[("production", "relay")])
    poll(relay)
    path = EVALUATE + row.key + "?" + query
    headers = {"X-API-Key": keys[("production", "app")]}
    direct = client.get(path, headers=headers)
    relayed = through(relay, "GET", path, headers)
    assert (relayed.status_code, relayed.json()) == (direct.status_code, direct.json())
    assert upstream.checks() == (0 if local else 1)


def test_the_relays_own_key_revoked_leaves_it_not_ready_with_no_files(
    db_session, world, tmp_path
):
    owner, keys, client = world
    data = tmp_path / "relay-data"
    data.mkdir(mode=0o700)
    os.chmod(data, 0o700)
    relay, upstream = make_relay(
        keys[("production", "relay")], RELAY_DATA_DIR=str(data)
    )
    poll(relay)
    assert len(list(data.iterdir())) == 2
    assert through(relay, "GET", "/health/ready", {}).status_code == 200

    db_session.query(APIKey).filter(
        APIKey.key == sdk_key_hash(keys[("production", "relay")])
    ).update({"is_active": False})
    db_session.commit()
    assert poll(relay) == relay_polls.REFUSED_RETRY_SECONDS
    assert through(relay, "GET", "/health/ready", {}).status_code == 503
    health = through(relay, "GET", "/health", {}).json()
    assert (health["status"], health["last_error"]) == (
        "no_ruleset",
        relay_polls.KEY_REFUSED_401,
    )
    assert list(data.iterdir()) == []


def test_without_the_scope_the_relays_key_is_refused_403(db_session, world):
    owner, keys, client = world
    relay, upstream = make_relay(keys[("production", "app")])
    assert poll(relay) == relay_polls.REFUSED_RETRY_SECONDS
    assert relay.poller.last_error == relay_polls.KEY_REFUSED_403
