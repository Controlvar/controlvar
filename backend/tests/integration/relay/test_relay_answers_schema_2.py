"""The flag relay reads the real server's ruleset schema 2 and answers split
flags, rules' own values and prerequisites itself, as the server answers them.

As in test_relay_answers_from_the_ruleset.py: the relay's upstream is the API
itself on a real database, each answer is compared with the same request sent
to the API directly, and a recording transport counts what reaches the server.
Prerequisite rows are written as no route writes them yet. What the relay does
where its rules and the server's meet is checked by importing both: jsonb
equality, the split's bucket, and the limits on following prerequisites.
"""

from __future__ import annotations

import itertools
import json
import random
import uuid
from typing import Any, Dict, Iterator, List, Tuple
from urllib.parse import quote

import anyio
import httpx
import pytest
from controlvar_relay import schema2
from controlvar_relay.app import RelayApp, create_app
from controlvar_relay.settings import Settings
from sqlalchemy import select

from backend.app.core import flag_prerequisites, flag_values
from backend.app.models.api_key import APIKey
from backend.app.models.feature_flag import (
    FeatureFlag,
    FeatureFlagStatus,
    FlagEnvironmentSetting,
)
from backend.app.models.flag_prerequisite import FlagPrerequisite
from backend.app.models.metrics.metric import MetricType, RawMetric
from backend.app.models.user import UserRole
from backend.app.services.sdk_ruleset import _read_as_the_server_reads
from backend.tests.integration.api.route_helpers import api_client, make_user
from backend.tests.integration.key_environments import configure, environment_key
from backend.tests.integration.relay.test_relay_answers_from_the_ruleset import (
    API_URL,
    CONTEXTS,
    EVALUATE,
    US,
    USER,
    USERS,
    Recording,
    compare,
    sdk_key_hash,
    through,
)

pytestmark = pytest.mark.integration

SPLIT = [
    {"value": "a", "weight": 50},
    {"value": "b", "weight": 25},
    {"value": "c", "weight": 25},
]
STAGING_SPLIT = [
    {"value": "x", "weight": 50},
    {"value": "y", "weight": 50},
    {"value": "z", "weight": 0},
]
RULESET_POLL = "/api/v1/sdk/ruleset"


class Asked(Recording):
    """The API, recording each request's path and query too."""

    def __init__(self) -> None:
        super().__init__()
        self.queries: List[Tuple[str, bytes]] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.queries.append((request.url.path, request.url.query))
        return await super().handle_async_request(request)


def make_relay(server_key: str) -> Tuple[RelayApp, Asked]:
    upstream = Asked()
    relay = create_app(
        Settings.from_environ(
            {"CONTROLVAR_API_URL": API_URL, "CONTROLVAR_SERVER_KEY": server_key}
        ),
        transport=upstream,
    )
    return relay, upstream


def poll(relay: RelayApp) -> float:
    return anyio.run(relay.poller.poll_once)


@pytest.fixture
def world(db_session) -> Iterator[Tuple[Any, Dict[Tuple[str, str], str], Any]]:
    owner = make_user(db_session, UserRole.DEVELOPER, tag="relay2")
    keys = {
        (environment, kind): environment_key(
            db_session, owner, environment, "sdk:ruleset" if kind == "relay" else None
        )["X-API-Key"]
        for environment in ("production", "staging", "development")
        for kind in ("relay", "app")
    }
    with api_client(db_session) as client:
        yield owner, keys, client


def stored(db_session, owner, **fields: Any) -> FeatureFlag:
    row = FeatureFlag(
        key=f"relay2-{uuid.uuid4().hex[:10]}",
        name="Relay schema 2",
        owner_id=owner.id,
        status=fields.pop("status", FeatureFlagStatus.ACTIVE),
        rollout_percentage=fields.pop("rollout_percentage", 100),
        **fields,
    )
    db_session.add(row)
    db_session.commit()
    db_session.refresh(row)
    return row


def requires(
    db_session, flag: FeatureFlag, required: FeatureFlag, value: Any = None
) -> None:
    db_session.add(
        FlagPrerequisite(
            feature_flag_id=flag.id,
            prerequisite_flag_id=required.id,
            requirement="on" if value is None else "value",
            required_value=value,
        )
    )
    db_session.commit()


@pytest.fixture
def flags(db_session, world) -> Iterator[Dict[str, FeatureFlag]]:
    """A split at 30%, rules with values of their own, prerequisites (one met
    by a split's value, one through it, one on an inactive flag at its off
    value), and a cycle with a flag above it."""
    owner = world[0]
    rows = {
        "split": stored(
            db_session,
            owner,
            rollout_percentage=30,
            value_type="string",
            on_value="on",
            off_value="off",
            split=SPLIT,
        ),
        "rule value": stored(
            db_session,
            owner,
            rollout_percentage=0,
            value_type="string",
            on_value="on",
            off_value="off",
            targeting_rules={**US, "value": "us-copy"},
        ),
        "number split": stored(
            db_session,
            owner,
            value_type="number",
            on_value=0,
            off_value=9,
            split=[
                {"value": 1, "weight": 34},
                {"value": 2.5, "weight": 33},
                {"value": -3, "weight": 33},
            ],
        ),
        "json rule": stored(
            db_session,
            owner,
            rollout_percentage=50,
            value_type="json",
            on_value={"plan": "default"},
            off_value={"off": True},
            targeting_rules={**US, "value": {"plan": "us", "n": [1, 2]}},
        ),
        "a": stored(db_session, owner),
        "b": stored(db_session, owner, rollout_percentage=50),
        "inactive": stored(
            db_session,
            owner,
            status=FeatureFlagStatus.INACTIVE,
            value_type="string",
            on_value="v-on",
            off_value="v",
        ),
        "needs inactive": stored(db_session, owner),
        "c": stored(db_session, owner),
        "d": stored(db_session, owner),
        "above c": stored(db_session, owner),
    }
    requires(db_session, rows["a"], rows["split"], "a")
    requires(db_session, rows["b"], rows["a"])
    requires(db_session, rows["needs inactive"], rows["inactive"], "v")
    requires(db_session, rows["c"], rows["d"])
    requires(db_session, rows["d"], rows["c"])
    requires(db_session, rows["above c"], rows["c"])
    try:
        yield rows
    finally:
        ids = [row.id for row in rows.values()]
        db_session.query(FlagPrerequisite).filter(
            FlagPrerequisite.feature_flag_id.in_(ids)
        ).delete(synchronize_session=False)
        db_session.query(FlagEnvironmentSetting).filter(
            FlagEnvironmentSetting.feature_flag_id.in_(ids)
        ).update({"is_active": False}, synchronize_session=False)
        db_session.commit()


#: The flags the server's schema 2 lists as remote: the cycle, and the flag
#: that requires it.
REMOTE = {"c", "d", "above c"}


def configure_staging(db_session, rows: Dict[str, FeatureFlag]) -> None:
    for name, row in rows.items():
        configure(
            db_session,
            row,
            "staging",
            is_active=name != "inactive",
            rollout_percentage=70 if name == "split" else row.rollout_percentage,
            targeting_rules=row.targeting_rules,
            split=STAGING_SPLIT if name == "split" else row.split,
        )


@pytest.mark.parametrize("environment", ["production", "staging"])
def test_each_schema_2_flag_through_the_relay_is_the_servers_answer(
    db_session, world, flags, environment
):
    owner, keys, client = world
    if environment == "staging":
        configure_staging(db_session, flags)
    relay, upstream = make_relay(keys[(environment, "relay")])
    assert poll(relay) > 0 and relay.poller.usable() is not None
    assert (RULESET_POLL, b"schema=2") in upstream.queries
    held = relay.poller.ruleset.value
    assert held.schema == 2
    health = through(relay, "GET", "/health", {}).json()
    assert (health["ruleset_schema"], health["flag_environment"]) == (2, environment)
    for name, row in flags.items():
        entry = held.flags[row.key]
        expected = (
            False if name == "inactive" else "remote" if name in REMOTE else "local"
        )
        assert (entry["active"] and entry["evaluation"]) == expected, (name, entry)
        assert (row.key in held.answerable) is (name not in REMOTE), name
    split_entry = held.flags[flags["split"].key]["split"]
    assert split_entry == (STAGING_SPLIT if environment == "staging" else SPLIT)

    problems: List[str] = []
    for name, row in flags.items():
        problems += compare(
            client,
            relay,
            upstream,
            keys[(environment, "app")],
            name not in REMOTE,
            row.key,
        )
    assert problems == []


def test_every_value_of_the_split_at_30_percent_comes_from_the_relay(
    db_session, world, flags
):
    owner, keys, client = world
    relay, upstream = make_relay(keys[("production", "relay")])
    poll(relay)
    headers = {"X-API-Key": keys[("production", "app")]}
    seen = set()
    for index in range(200):
        path = EVALUATE + flags["split"].key + f"?user_id=user-{index}"
        relayed = through(relay, "GET", path, headers)
        assert relayed.json() == client.get(path, headers=headers).json()
        if relayed.json()["enabled"]:
            seen.add(relayed.json()["value"])
    assert seen == {"a", "b", "c"}
    assert upstream.checks() == 0


def test_the_user_route_is_the_servers_and_answered_locally_once_every_flag_is(
    db_session, world, flags
):
    """In development: with the cycle on, the route is the server's; with it
    off, every active flag is local and the relay answers the route itself,
    reporting each flag once per request."""
    owner, keys, client = world
    mine = {row.id for row in flags.values()}
    db_session.query(FlagEnvironmentSetting).filter(
        FlagEnvironmentSetting.environment == "development",
        FlagEnvironmentSetting.feature_flag_id.notin_(mine),
    ).update({"is_active": False}, synchronize_session=False)
    db_session.commit()
    for name, row in flags.items():
        configure(
            db_session,
            row,
            "development",
            is_active=name != "inactive",
            rollout_percentage=row.rollout_percentage,
            targeting_rules=row.targeting_rules,
            split=row.split,
        )
    relay, upstream = make_relay(keys[("development", "relay")])
    headers = {"X-API-Key": keys[("development", "app")]}
    for cycle_on in (True, False):
        if not cycle_on:
            for name in REMOTE:
                configure(db_session, flags[name], "development", is_active=False)
        poll(relay)
        for user in USERS[:4]:
            for context in CONTEXTS:
                path = USER + user
                if context is not None:
                    path += "?context=" + quote(json.dumps(context), safe="")
                direct = client.get(path, headers=headers)
                before = upstream.checks()
                relayed = through(relay, "GET", path, headers)
                assert (relayed.status_code, relayed.json()) == (200, direct.json())
                assert upstream.checks() - before == (1 if cycle_on else 0)
    active = {
        row.key for name, row in flags.items() if name not in REMOTE | {"inactive"}
    }
    tallies = relay.reporter._tallies
    assert set(tallies) == active
    assert {key: tally[0] for key, tally in tallies.items()} == {
        key: 4 * len(CONTEXTS) for key in active
    }


def test_the_recorded_evaluations_are_the_local_answers_of_the_flag_asked_for(
    db_session, world, flags
):
    """``b`` requires ``a``, which requires the split: each answer of ``b``
    is reported once, and nothing for the flags evaluated on the way."""
    owner, keys, client = world
    relay, upstream = make_relay(keys[("production", "relay")])
    poll(relay)
    enabled = 0
    for user in USERS:
        response = through(
            relay,
            "GET",
            EVALUATE + flags["b"].key + f"?user_id={user}",
            {"X-API-Key": keys[("production", "app")]},
        )
        enabled += response.json()["enabled"]
    assert upstream.checks() == 0
    anyio.run(relay.reporter.flush)
    assert relay.reporter.totals["accepted"] == len(USERS)
    relay_key_id = str(
        db_session.execute(
            select(APIKey.id).where(
                APIKey.key == sdk_key_hash(keys[("production", "relay")])
            )
        ).scalar()
    )
    db_session.expire_all()
    rows = (
        db_session.query(RawMetric)
        .filter(
            RawMetric.feature_flag_id.in_([row.id for row in flags.values()]),
            RawMetric.metric_type == MetricType.FLAG_EVALUATION.value,
        )
        .all()
    )
    reported: Dict[Any, int] = {}
    enabled_reported = 0
    for row in rows:
        if (row.meta_data or {}).get("api_key_id") == relay_key_id:
            reported[row.feature_flag_id] = (
                reported.get(row.feature_flag_id, 0) + row.count
            )
            enabled_reported += row.meta_data["enabled_count"]
    assert reported == {flags["b"].id: len(USERS)}
    assert enabled_reported == enabled


# --------------------------------------------------------------------------- parity, by importing both

VALUES: List[Any] = [
    True,
    False,
    None,
    0,
    1,
    1.0,
    3,
    3.0,
    -0.0,
    2.5,
    "1",
    "",
    "é",
    [],
    [1],
    [1.0],
    [True],
    [1, 2],
    [2, 1],
    {},
    {"a": 1},
    {"a": 1.0},
    {"a": True},
    {"a": 1, "b": None},
    {"b": [1, {"c": "x"}]},
    {"b": [1.0, {"c": "x"}]},
]


def test_the_relays_jsonb_equality_is_the_servers():
    for a, b in itertools.product(VALUES, repeat=2):
        assert schema2.json_equal(a, b) is flag_values.values_equal(a, b), (a, b)


def test_the_relays_split_bucket_is_the_servers():
    for index in range(1000):
        user = f"user-{index}" if index % 3 else f"ü-{index}-é"
        for key in ("split-a", "flag.with.dots"):
            assert schema2.split_bucket(user, key) == flag_values.split_bucket(
                user, key
            )


def test_the_relays_limits_on_prerequisites_are_the_servers():
    assert schema2.MAX_LINKS == flag_prerequisites.MAX_DEPTH
    assert schema2.MAX_REACH == flag_prerequisites.MAX_REACH


def _graph_document(edges: Dict[str, List[str]]) -> Dict[str, Any]:
    entries = []
    for key in sorted(edges):
        entry: Dict[str, Any] = {
            "key": key,
            "active": True,
            "evaluation": "local",
            "rollout_percentage": 100,
            "rules": [],
            "default_rule": None,
        }
        if edges[key]:
            entry["prerequisites"] = [{"key": k, "is": "on"} for k in edges[key]]
        entries.append(entry)
    return {
        "schema": 2,
        "version": "graph",
        "bucketing": "md5-mod100-v1",
        "split_bucketing": "md5-mod100-split-v1",
        "flags": entries,
    }


def _random_graph(
    rng: random.Random, size: int, density: float
) -> Dict[str, List[str]]:
    keys = [f"f{i}" for i in range(size)]
    return {key: [other for other in keys if rng.random() < density] for key in keys}


def test_the_relay_follows_prerequisites_exactly_where_the_server_does():
    """Over generated graphs (chains, diamonds, cycles, wide and deep ones):
    a flag is answered by the relay exactly when the server's own check finds
    no problem in following its prerequisites."""
    rng = random.Random(2212)
    graphs: List[Dict[str, List[str]]] = []
    for size, density in itertools.product(
        (4, 8, 16, 30, 45), (0.02, 0.05, 0.1, 0.2, 0.5)
    ):
        graphs.extend(_random_graph(rng, size, density) for _ in range(12))
    graphs.append({f"c{i}": [f"c{i + 1}"] if i < 6 else [] for i in range(7)})
    graphs.append({"top": ["d", "b"], "b": ["d"], "d": ["e"], "e": ["f"], "f": []})
    graphs.append(
        {"w": [f"l{i}" for i in range(20)], **{f"l{i}": [] for i in range(21)}}
    )
    graphs.append(
        {"w": [f"l{i}" for i in range(21)], **{f"l{i}": [] for i in range(21)}}
    )
    graphs.append(
        {
            "top": ["w"],
            "w": [f"l{i}" for i in range(20)],
            **{f"l{i}": [] for i in range(20)},
        }
    )
    compared = {True: 0, False: 0}
    for edges in graphs:
        index = schema2.index_ruleset(_graph_document(edges))
        for key in edges:
            read = _read_as_the_server_reads(edges, key)
            server_follows = flag_prerequisites.evaluation_problem(read, key) is None
            assert server_follows is (
                flag_prerequisites.evaluation_problem(edges, key) is None
            ), key
            assert (key in index.answerable) is server_follows, (key, edges)
            compared[server_follows] += 1
    assert min(compared.values()) > 100, compared
