"""The metric library's routes and each metric's library link, on PostgreSQL
through the real routes (#2213, beta).

Users of each role sign in with local tokens; the only override is
``deps.get_db``. Rows are never truncated and the name index covers the whole
table, so every library metric here is named with this test's own suffix and
every list and total is read through ``search`` for it.

* Library  create, read, list (``search`` matched literally, case ignored;
           ``include_archived``; ``limit``; name order), change, archive and
           restore; ``DELETE`` 405 and the row stays.
* Names    the rule (1 to 100 characters, no control character, none of
           ``<>&``, not only spaces) on create and change; a taken name
           answers 409 with exactly ``{"code", "message"}`` on create, on a
           rename and on a restore, and neither the answer nor any log record
           holds the name as the database compares it (lowered and trimmed);
           an archived name is free; two creates at once, one held back by
           the database until the other commits, give one 201 and one 409.
* Window   each value of the boundary set is answered on a library metric's
           body exactly as on an experiment metric's.
* Link     ``library_metric_id`` on create, a draft's PUT and the visual
           editor's save: an id that names no library metric answers 422 at
           the metric's field and nothing is written; an archived one is
           taken; a PUT that leaves it out clears it; a clone keeps it; a
           metric with a guardrail keeps both.
* Uses     by library metric and by experiment: each use's experiment, metric
           and ``differing_fields`` (empty, then exactly the changed fields,
           then empty again once reverted); ``experiment_count``; at most
           ``USES_MAX``; 404 and 422.
"""

from __future__ import annotations

import logging
import threading
import uuid
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from backend.app.api import deps
from backend.app.core.config import settings
from backend.app.main import app
from backend.app.models.experiment import Experiment, ExperimentStatus, Metric
from backend.app.models.library_metric import LibraryMetric
from backend.app.models.user import UserRole
from backend.app.services import library_metric_service
from backend.tests.integration.api.route_helpers import (
    auth,
    local_sign_in,
    make_user,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

SCHEMA = "test_experimentation"
LIBRARY = "/api/v1/metric-library"
EXPERIMENTS = "/api/v1/experiments"
TAG = "lib2213"
NAME_TAKEN = {
    "detail": {
        "code": "library_metric_name_taken",
        "message": "A library metric that is not archived already has this name.",
    }
}
UNKNOWN_LINK = "no library metric has this id"
SHOP = "https://shop.example.com"
DASHBOARD = "https://dash.example.com"


@pytest.fixture(autouse=True)
def _sign_in(monkeypatch):
    local_sign_in(monkeypatch)
    monkeypatch.setattr(settings, "CACHE_ENABLED", False)
    monkeypatch.setattr(settings, "BACKEND_CORS_ORIGINS", [])
    monkeypatch.setattr(settings, "CORS_ORIGINS", [SHOP])
    monkeypatch.setattr(settings, "DASHBOARD_ORIGINS", [DASHBOARD])
    monkeypatch.setattr(settings, "PUBLIC_BASE_URL", None)


@pytest.fixture
def client(db_session):
    factory = sessionmaker(
        bind=db_session.get_bind(), autocommit=False, autoflush=False
    )

    def override_get_db():
        session = factory()
        session.execute(text(f"SET search_path TO {SCHEMA}"))
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[deps.get_db] = override_get_db
    try:
        with TestClient(app, raise_server_exceptions=False) as c:
            yield c
    finally:
        app.dependency_overrides.pop(deps.get_db, None)


@pytest.fixture
def developer(db_session):
    return make_user(db_session, UserRole.DEVELOPER, tag=TAG)


@pytest.fixture
def suffix() -> str:
    """This test's own: in every name it makes, and its ``search``."""
    return f"{TAG}x{uuid.uuid4().hex[:10]}"


@pytest.fixture(autouse=True)
def _remove_what_the_tests_made(db_session):
    yield
    db_session.rollback()
    db_session.execute(
        text("DELETE FROM experiments WHERE name LIKE :p"), {"p": f"%{TAG}%"}
    )
    db_session.execute(
        text("DELETE FROM library_metrics WHERE name ILIKE :p"), {"p": f"%{TAG}%"}
    )
    db_session.commit()


# --- helpers --------------------------------------------------------------------


def _library_body(name: str, **fields) -> Dict[str, Any]:
    return {
        "name": name,
        "description": "What each user spends",
        "event_name": "purchase",
        "metric_type": "revenue",
        "lower_is_better": False,
        "conversion_window_hours": 168,
        **fields,
    }


def _create(client, user, name: str, **fields) -> Dict[str, Any]:
    response = client.post(
        LIBRARY, json=_library_body(name, **fields), headers=auth(user)
    )
    assert response.status_code == 201, response.text
    return response.json()


def _patch(client, user, library_id: str, body: Dict[str, Any]):
    return client.patch(f"{LIBRARY}/{library_id}", json=body, headers=auth(user))


def _listed(client, user, suffix: str, **params) -> Dict[str, Any]:
    response = client.get(
        LIBRARY, params={"search": suffix, **params}, headers=auth(user)
    )
    assert response.status_code == 200, response.text
    return response.json()


def _copied(library: Dict[str, Any], **fields) -> Dict[str, Any]:
    """An experiment's metric copied from *library*, with its link."""
    return {
        "name": library["name"],
        "description": library["description"],
        "event_name": library["event_name"],
        "metric_type": library["metric_type"],
        "lower_is_better": library["lower_is_better"],
        "conversion_window_hours": library["conversion_window_hours"],
        "library_metric_id": library["id"],
        **fields,
    }


def _experiment_body(suffix: str, *metrics: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "name": f"{suffix} experiment {uuid.uuid4().hex[:6]}",
        "hypothesis": "a library metric is copied",
        "experiment_type": "a_b",
        "variants": [
            {"name": "Control", "is_control": True, "traffic_allocation": 50},
            {"name": "Treatment", "is_control": False, "traffic_allocation": 50},
        ],
        "metrics": list(metrics)
        or [{"name": "Signup", "event_name": "signup", "is_primary": True}],
    }


def _experiment(client, user, suffix: str, *metrics) -> Dict[str, Any]:
    response = client.post(
        f"{EXPERIMENTS}/", json=_experiment_body(suffix, *metrics), headers=auth(user)
    )
    assert response.status_code == 201, response.text
    return response.json()


def _links(experiment: Dict[str, Any]) -> Dict[str, Any]:
    return {m["name"]: m["library_metric_id"] for m in experiment["metrics"]}


def _stored_experiments(db_session, suffix: str) -> int:
    db_session.expire_all()
    return (
        db_session.query(Experiment).filter(Experiment.name.like(f"{suffix}%")).count()
    )


# --- the library ----------------------------------------------------------------


@pytest.mark.regression
def test_create_read_list_change_archive_and_restore(client, developer, suffix):
    made = _create(client, developer, f"Revenue {suffix}")
    assert {
        k: v for k, v in made.items() if k not in ("id", "created_at", "updated_at")
    } == {
        "name": f"Revenue {suffix}",
        "description": "What each user spends",
        "event_name": "purchase",
        "metric_type": "revenue",
        "lower_is_better": False,
        "conversion_window_hours": 168,
        "archived": False,
        "archived_at": None,
        "experiment_count": 0,
        # #2599: no delay, no lookback, a definition that is not lost, and
        # no ratio's numerator and denominator.
        "delay_hours": None,
        "lookback_hours": None,
        "unavailable_reason": None,
        "definition": None,
    }
    read = client.get(f"{LIBRARY}/{made['id']}", headers=auth(developer))
    assert read.status_code == 200 and read.json() == made

    changed = _patch(
        client,
        developer,
        made["id"],
        {
            "event_name": "order_completed",
            "description": None,
            "conversion_window_hours": None,
        },
    )
    assert changed.status_code == 200, changed.text
    after = changed.json()
    assert (
        after["event_name"],
        after["description"],
        after["conversion_window_hours"],
    ) == (
        "order_completed",
        None,
        None,
    )
    assert after["name"] == made["name"] and after["metric_type"] == "revenue"

    unchanged = _patch(client, developer, made["id"], {})
    assert unchanged.status_code == 200 and unchanged.json() == after

    archived = _patch(client, developer, made["id"], {"archived": True})
    assert archived.status_code == 200, archived.text
    assert archived.json()["archived"] is True and archived.json()["archived_at"]
    assert _listed(client, developer, suffix) == {"items": [], "total": 0}
    listed = _listed(client, developer, suffix, include_archived="true")
    assert [m["id"] for m in listed["items"]] == [made["id"]] and listed["total"] == 1

    restored = _patch(client, developer, made["id"], {"archived": False})
    assert restored.status_code == 200, restored.text
    assert (restored.json()["archived"], restored.json()["archived_at"]) == (
        False,
        None,
    )
    assert _listed(client, developer, suffix)["total"] == 1


@pytest.mark.regression
def test_there_is_no_delete_and_the_row_stays(client, developer, suffix, db_session):
    made = _create(client, developer, f"Kept {suffix}")
    response = client.delete(f"{LIBRARY}/{made['id']}", headers=auth(developer))
    assert response.status_code == 405, response.text
    db_session.expire_all()
    assert db_session.get(LibraryMetric, uuid.UUID(made["id"])) is not None


def test_get_and_patch_answer_404_for_an_unknown_id(client, developer):
    unknown = uuid.uuid4()
    assert (
        client.get(f"{LIBRARY}/{unknown}", headers=auth(developer)).status_code == 404
    )
    response = _patch(client, developer, str(unknown), {"event_name": "x"})
    assert response.status_code == 404
    assert response.json() == {"detail": "No library metric has this id."}
    assert (
        client.get(f"{LIBRARY}/not-an-id", headers=auth(developer)).status_code == 422
    )


def test_the_list_is_by_name_case_ignored_and_limited(client, developer, suffix):
    for name in ("banana", "Apple", "cherry"):
        _create(client, developer, f"{name} {suffix}")
    listed = _listed(client, developer, suffix)
    assert [m["name"] for m in listed["items"]] == [
        f"Apple {suffix}",
        f"banana {suffix}",
        f"cherry {suffix}",
    ]
    assert listed["total"] == 3
    two = _listed(client, developer, suffix, limit=2)
    assert len(two["items"]) == 2 and two["total"] == 3
    for limit in (0, 501):
        response = client.get(
            LIBRARY, params={"search": suffix, "limit": limit}, headers=auth(developer)
        )
        assert response.status_code == 422, limit


@pytest.mark.regression
def test_search_is_matched_literally_and_refuses_a_control_character(
    client, developer, suffix
):
    for name in (f"100% {suffix}", f"100x {suffix}", f"a_b {suffix}", f"axb {suffix}"):
        _create(client, developer, name)
    assert [
        m["name"] for m in _listed(client, developer, f"100% {suffix}")["items"]
    ] == [f"100% {suffix}"]
    assert [
        m["name"] for m in _listed(client, developer, f"A_B {suffix}")["items"]
    ] == [f"a_b {suffix}"]
    for search in ("a\x00b", "a\x1fb"):
        response = client.get(
            LIBRARY, params={"search": search}, headers=auth(developer)
        )
        assert response.status_code == 422, search
        assert response.json() == {
            "detail": [
                {
                    "loc": ["query", "search"],
                    "msg": "search must not contain a control character.",
                    "type": "value_error",
                }
            ]
        }
    too_long = client.get(
        LIBRARY, params={"search": "x" * 101}, headers=auth(developer)
    )
    assert too_long.status_code == 422


# --- names --------------------------------------------------------------------------


@pytest.mark.regression
@pytest.mark.parametrize(
    "name, taken",
    [
        ("x" * 82, True),
        ("x" * 101, False),
        ("a\x00b", False),
        ("a\x1fb", False),
        ("a\x7fb", False),
        ("a < b", False),
        ("a > b", False),
        ("Sales & returns", False),
        ("   ", False),
    ],
    ids=["100 characters", "101", "NUL", "\\x1f", "\\x7f", "<", ">", "&", "spaces"],
)
def test_the_name_rule_on_create_and_change(client, developer, suffix, name, taken):
    full = f"{suffix}{name}" if taken else name
    response = client.post(LIBRARY, json=_library_body(full), headers=auth(developer))
    if taken:
        assert len(full) == 100
        assert response.status_code == 201, response.text
        return
    assert response.status_code == 422, response.text
    (error,) = response.json()["detail"]
    assert error["loc"] == ["body", "name"], error
    made = _create(client, developer, f"Named {suffix}")
    changed = _patch(client, developer, made["id"], {"name": name})
    assert changed.status_code == 422, changed.text
    assert changed.json()["detail"][0]["loc"] == ["body", "name"]


@pytest.mark.parametrize(
    "field, value",
    [("is_primary", True), ("event_value_path", "value"), ("library_metric_id", None)],
)
def test_a_field_a_library_metric_does_not_have_answers_422(
    client, developer, suffix, field, value
):
    response = client.post(
        LIBRARY,
        json=_library_body(f"Extra {suffix}", **{field: value}),
        headers=auth(developer),
    )
    assert response.status_code == 422, response.text
    (error,) = response.json()["detail"]
    assert (error["type"], error["loc"]) == ("extra_forbidden", ["body", field])


def _assert_taken(response) -> None:
    """409, and exactly the fixed body."""
    assert response.status_code == 409, response.text
    assert response.json() == NAME_TAKEN


def _name_records(caplog, compared: str) -> List[str]:
    """The text of every log record that holds *compared*."""
    found = []
    for record in caplog.records:
        texts = [str(record.msg), record.getMessage(), str(record.args)]
        texts.append(record.exc_text or "")
        if record.exc_info:
            texts.append(logging.Formatter().formatException(record.exc_info))
        found.extend(t for t in texts if compared in t)
    return found


@pytest.mark.regression
def test_a_taken_name_answers_409_on_create_rename_and_restore_with_no_name(
    client, developer, suffix, caplog
):
    """``Secret Name X`` and `` SECRET NAME X `` are one name to the index,
    which compares ``secret name x`` (lowered, trimmed). No request sends that
    text, so only the database's refusal could carry it: it is in no answer
    and no log record."""
    base = f"Secret Name {suffix.upper()}"
    compared = base.strip().lower()
    caplog.set_level(logging.DEBUG)
    held = _create(client, developer, base)

    created = client.post(
        LIBRARY, json=_library_body(f"  {base.upper()} "), headers=auth(developer)
    )
    _assert_taken(created)

    other = _create(client, developer, f"Other {suffix}")
    renamed = _patch(client, developer, other["id"], {"name": base.upper()})
    _assert_taken(renamed)

    archived = _patch(client, developer, held["id"], {"archived": True})
    assert archived.status_code == 200, archived.text
    taker = _create(client, developer, f" {base} ")
    restored = _patch(client, developer, held["id"], {"archived": False})
    _assert_taken(restored)

    for answer in (created, renamed, restored):
        assert compared not in answer.text.lower(), answer.text
    assert _name_records(caplog, compared) == []
    # Nothing changed: the rename and the restore were refused whole.
    assert (
        client.get(f"{LIBRARY}/{other['id']}", headers=auth(developer)).json()["name"]
        == f"Other {suffix}"
    )
    assert (
        client.get(f"{LIBRARY}/{held['id']}", headers=auth(developer)).json()[
            "archived"
        ]
        is True
    )
    assert taker["name"] == f" {base} "


@pytest.mark.regression
def test_an_archived_name_is_free(client, developer, suffix):
    first = _create(client, developer, f"Revenue {suffix}")
    assert _patch(client, developer, first["id"], {"archived": True}).status_code == 200
    second = _create(client, developer, f" revenue {suffix.upper()} ")
    assert second["id"] != first["id"]


def _backends_held_by(test_db, holder_pid: int) -> int:
    with test_db.connect() as conn:
        return conn.execute(
            text(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE :pid = ANY(pg_blocking_pids(pid))"
            ),
            {"pid": holder_pid},
        ).scalar()


@pytest.mark.regression
def test_two_creates_of_one_name_at_once_give_one_201_and_one_409(
    client, developer, suffix, test_db
):
    """The test holds an uncommitted insert of the name on a connection of its
    own; the API's create waits on the index behind it (``pg_blocking_pids``
    says so), and once the holder commits the create answers 409. Nothing
    reads the name before writing it, so only the index can decide."""
    name = f"Raced {suffix}"
    holder = test_db.connect()
    transaction = holder.begin()
    answers: Dict[str, Any] = {}
    try:
        holder.execute(text(f"SET search_path TO {SCHEMA}"))
        holder_pid = holder.execute(text("SELECT pg_backend_pid()")).scalar()
        holder.execute(
            text(
                "INSERT INTO library_metrics (id, name, event_name, metric_type, "
                "lower_is_better, created_at, updated_at) VALUES "
                "(:id, :name, 'purchase', 'revenue', false, now(), now())"
            ),
            {"id": str(uuid.uuid4()), "name": f" {name.upper()}"},
        )

        def create():
            answers["response"] = client.post(
                LIBRARY, json=_library_body(name), headers=auth(developer)
            )

        racing = threading.Thread(target=create)
        racing.start()
        for _ in range(400):
            if _backends_held_by(test_db, holder_pid) or not racing.is_alive():
                break
            threading.Event().wait(0.025)
        assert _backends_held_by(test_db, holder_pid) == 1, "the create never waited"
        transaction.commit()
        racing.join(timeout=30)
        assert not racing.is_alive()
    finally:
        if transaction.is_active:
            transaction.rollback()
        holder.close()
    _assert_taken(answers["response"])
    listed = _listed(client, developer, suffix)
    assert listed["total"] == 1 and listed["items"][0]["name"] == f" {name.upper()}"


# --- the window: a library metric's body answers as a metric's ------------------------

WINDOWS = [0, 1, 8760, 8761, -1, 1.5, True, "24", None]


def _refusal(response):
    if response.status_code != 422:
        return response.status_code
    return [
        {k: v for k, v in error.items() if k not in ("loc", "input", "url")}
        for error in response.json()["detail"]
    ]


@pytest.mark.regression
@pytest.mark.parametrize("value", WINDOWS, ids=repr)
def test_the_window_is_answered_as_on_a_metric(client, developer, suffix, value):
    library = client.post(
        LIBRARY,
        json=_library_body(f"Window {suffix}", conversion_window_hours=value),
        headers=auth(developer),
    )
    metric = {"name": "Purchase", "event_name": "purchase", "is_primary": True}
    experiment = client.post(
        f"{EXPERIMENTS}/",
        json=_experiment_body(suffix, {**metric, "conversion_window_hours": value}),
        headers=auth(developer),
    )
    assert experiment.status_code in (201, 422), experiment.text
    assert library.status_code == experiment.status_code, library.text
    assert _refusal(library) == _refusal(experiment)
    if library.status_code == 201:
        assert experiment.status_code == 201, experiment.text
        assert library.json()["conversion_window_hours"] == value
        assert experiment.json()["metrics"][0]["conversion_window_hours"] == value
    else:
        assert library.json()["detail"][0]["loc"] == ["body", "conversion_window_hours"]
        assert experiment.json()["detail"][0]["loc"] == [
            "body",
            "metrics",
            0,
            "conversion_window_hours",
        ]


# --- the link ------------------------------------------------------------------------


def _unknown_link_answer(position: int) -> Dict[str, Any]:
    return {
        "detail": [
            {
                "loc": ["body", "metrics", position, "library_metric_id"],
                "msg": UNKNOWN_LINK,
                "type": "value_error",
            }
        ]
    }


@pytest.mark.regression
def test_create_refuses_a_link_to_no_library_metric_and_writes_nothing(
    client, developer, suffix, db_session
):
    library = _create(client, developer, f"Revenue {suffix}")
    plain = {"name": "Signup", "event_name": "signup", "is_primary": True}
    body = _experiment_body(
        suffix, plain, _copied(library, library_metric_id=str(uuid.uuid4()))
    )
    response = client.post(f"{EXPERIMENTS}/", json=body, headers=auth(developer))
    assert (response.status_code, response.json()) == (422, _unknown_link_answer(1))
    assert _stored_experiments(db_session, suffix) == 0

    not_an_id = _experiment_body(suffix, plain, _copied(library, library_metric_id="x"))
    response = client.post(f"{EXPERIMENTS}/", json=not_an_id, headers=auth(developer))
    assert response.status_code == 422
    (error,) = response.json()["detail"]
    assert (error["type"], error["loc"]) == (
        "uuid_parsing",
        ["body", "metrics", 1, "library_metric_id"],
    )
    assert _stored_experiments(db_session, suffix) == 0


@pytest.mark.regression
def test_create_takes_a_link_archived_ones_included_and_the_same_one_twice(
    client, developer, suffix
):
    library = _create(client, developer, f"Revenue {suffix}")
    assert (
        _patch(client, developer, library["id"], {"archived": True}).status_code == 200
    )
    made = _experiment(
        client,
        developer,
        suffix,
        _copied(library, is_primary=True),
        _copied(library, name="Revenue again"),
        {"name": "Signup", "event_name": "signup"},
    )
    assert _links(made) == {
        library["name"]: library["id"],
        "Revenue again": library["id"],
        "Signup": None,
    }
    read = client.get(f"{EXPERIMENTS}/{made['id']}", headers=auth(developer)).json()
    assert _links(read) == _links(made)
    listed = client.get(f"{LIBRARY}/{library['id']}", headers=auth(developer)).json()
    assert listed["experiment_count"] == 1


@pytest.mark.regression
def test_put_refuses_a_link_to_no_library_metric_and_keeps_the_draft(
    client, developer, suffix
):
    library = _create(client, developer, f"Revenue {suffix}")
    made = _experiment(client, developer, suffix, _copied(library, is_primary=True))
    url = f"{EXPERIMENTS}/{made['id']}"
    before = client.get(url, headers=auth(developer)).json()
    response = client.put(
        url,
        json={
            "name": "renamed",
            "metrics": [
                {"name": "Signup", "event_name": "signup", "is_primary": True},
                _copied(library, library_metric_id=str(uuid.uuid4())),
            ],
        },
        headers=auth(developer),
    )
    assert (response.status_code, response.json()) == (422, _unknown_link_answer(1))
    after = client.get(url, headers=auth(developer)).json()
    assert after == before

    taken = client.put(
        url,
        json={"metrics": [_copied(library, is_primary=True, name="Renamed copy")]},
        headers=auth(developer),
    )
    assert taken.status_code == 200, taken.text
    assert _links(taken.json()) == {"Renamed copy": library["id"]}


@pytest.mark.regression
def test_a_put_that_leaves_the_link_out_clears_it_and_a_clone_keeps_it(
    client, developer, suffix
):
    library = _create(client, developer, f"Revenue {suffix}")
    made = _experiment(client, developer, suffix, _copied(library, is_primary=True))
    clone = client.post(f"{EXPERIMENTS}/{made['id']}/clone", headers=auth(developer))
    assert clone.status_code == 201, clone.text
    assert _links(clone.json()) == {library["name"]: library["id"]}
    without = _copied(library, is_primary=True)
    del without["library_metric_id"]
    cleared = client.put(
        f"{EXPERIMENTS}/{made['id']}",
        json={"metrics": [without]},
        headers=auth(developer),
    )
    assert cleared.status_code == 200, cleared.text
    assert _links(cleared.json()) == {library["name"]: None}
    # The clone kept its own copy.
    read = client.get(f"{EXPERIMENTS}/{clone.json()['id']}", headers=auth(developer))
    assert _links(read.json()) == {library["name"]: library["id"]}


#: A guardrail's settings (#2218), on a conversion metric so ``pause`` is taken.
GUARDRAIL = {"max_harm_percent": 2.0, "action": "pause", "min_users": 500}


def _links_and_guardrails(experiment: Dict[str, Any]) -> Dict[str, Any]:
    """Each metric's link and its guardrail's settings (its last check left out)."""
    return {
        m["name"]: (
            m["library_metric_id"],
            {k: m["guardrail"][k] for k in GUARDRAIL} if m["guardrail"] else None,
        )
        for m in experiment["metrics"]
    }


@pytest.mark.regression
def test_a_metric_with_a_guardrail_and_a_library_link_keeps_both(
    client, developer, suffix
):
    """One metric may carry a guardrail and a library link at once: create,
    ``GET``, the list, a draft's ``PUT`` and clone answer both, and neither
    takes the other's place. Planted defects, each red here: the experiment's
    answer leaving out the link of a metric that has a guardrail, and leaving
    out the guardrail of a metric that has a link."""
    library = _create(
        client,
        developer,
        f"Checkout {suffix}",
        event_name="checkout",
        metric_type="conversion",
    )
    made = _experiment(
        client,
        developer,
        suffix,
        _copied(library, is_primary=True, guardrail=GUARDRAIL),
        {"name": "Signup", "event_name": "signup"},
    )
    both = {library["name"]: (library["id"], GUARDRAIL), "Signup": (None, None)}
    assert _links_and_guardrails(made) == both
    url = f"{EXPERIMENTS}/{made['id']}"
    read = client.get(url, headers=auth(developer))
    assert read.status_code == 200, read.text
    assert _links_and_guardrails(read.json()) == both
    listed = client.get(
        f"{EXPERIMENTS}/", params={"search": made["name"]}, headers=auth(developer)
    )
    assert listed.status_code == 200, listed.text
    (item,) = [i for i in listed.json()["items"] if i["id"] == made["id"]]
    assert _links_and_guardrails(item) == both

    changed = {**GUARDRAIL, "max_harm_percent": 3.0}
    put = client.put(
        url,
        json={
            "metrics": [
                _copied(library, is_primary=True, guardrail=changed),
                {"name": "Signup", "event_name": "signup"},
            ]
        },
        headers=auth(developer),
    )
    assert put.status_code == 200, put.text
    both = {library["name"]: (library["id"], changed), "Signup": (None, None)}
    assert _links_and_guardrails(put.json()) == both
    clone = client.post(f"{url}/clone", headers=auth(developer))
    assert clone.status_code == 201, clone.text
    assert _links_and_guardrails(clone.json()) == both


@pytest.mark.regression
def test_a_started_experiment_s_link_cannot_be_changed(
    client, developer, suffix, db_session
):
    """The link is one of the metrics' fields, which are fixed once the
    experiment leaves draft: even a superuser's PUT is refused (400) and the
    link stays."""
    superuser = make_user(db_session, UserRole.ADMIN, superuser=True, tag=TAG)
    library = _create(client, developer, f"Revenue {suffix}")
    made = _experiment(client, developer, suffix, _copied(library, is_primary=True))
    row = db_session.get(Experiment, uuid.UUID(made["id"]))
    row.status = ExperimentStatus.ACTIVE
    db_session.commit()
    without = _copied(library, is_primary=True)
    del without["library_metric_id"]
    for user, detail in (
        (superuser, "Cannot update metrics for experiments in active status"),
        (developer, "Cannot update experiments in active status"),
    ):
        response = client.put(
            f"{EXPERIMENTS}/{made['id']}",
            json={"metrics": [without]},
            headers=auth(user),
        )
        assert (response.status_code, response.json()) == (400, {"detail": detail})
    read = client.get(f"{EXPERIMENTS}/{made['id']}", headers=auth(developer))
    assert _links(read.json()) == {library["name"]: library["id"]}


def _editor_token(client, user, experiment_id: str) -> str:
    """A visual editor session on *experiment_id*, opened as the panel does."""
    minted = client.post(
        f"{EXPERIMENTS}/{experiment_id}/visual/editor-tickets",
        headers={**auth(user), "Origin": DASHBOARD},
    )
    assert minted.status_code == 201, minted.text
    ticket = minted.json()["open_url"].partition("#controlvar-editor=")[2]
    claim = uuid.uuid4().hex + uuid.uuid4().hex[:11]
    claimed = client.post(
        "/api/v1/visual-editor/tickets/claim",
        json={"ticket": ticket, "claim": claim},
        headers={"Origin": SHOP},
    )
    assert claimed.status_code == 201, claimed.text
    opened = client.post(
        "/api/v1/visual-editor/sessions",
        json={"claim": claim, "page_origin": SHOP},
        headers={"Origin": DASHBOARD},
    )
    assert opened.status_code == 201, opened.text
    return opened.json()["token"]


@pytest.mark.regression
def test_the_visual_editor_save_refuses_a_link_to_no_library_metric(
    client, developer, suffix
):
    library = _create(client, developer, f"Revenue {suffix}")
    page = {"match": "prefix", "url": f"{SHOP}/"}
    body = _experiment_body(suffix, _copied(library, is_primary=True))
    body["visual_config"] = {"version": 1, "editor_url": f"{SHOP}/", "pages": [page]}
    created = client.post(f"{EXPERIMENTS}/", json=body, headers=auth(developer))
    assert created.status_code == 201, created.text
    experiment = created.json()
    token = _editor_token(client, developer, experiment["id"])
    editor = {"Authorization": f"Bearer {token}", "Origin": DASHBOARD}
    url = f"{EXPERIMENTS}/{experiment['id']}"
    before = client.get(url, headers=auth(developer)).json()

    refused = client.patch(
        "/api/v1/visual-editor/sessions/current/experiment",
        json={
            "design_etag": before["design_etag"],
            "metrics": [
                _copied(library, is_primary=True, library_metric_id=str(uuid.uuid4()))
            ],
        },
        headers=editor,
    )
    assert (refused.status_code, refused.json()) == (422, _unknown_link_answer(0))
    assert client.get(url, headers=auth(developer)).json() == before

    saved = client.patch(
        "/api/v1/visual-editor/sessions/current/experiment",
        json={
            "design_etag": before["design_etag"],
            "metrics": [_copied(library, is_primary=True, name="Saved copy")],
        },
        headers=editor,
    )
    assert saved.status_code == 200, saved.text
    after = client.get(url, headers=auth(developer)).json()
    assert _links(after) == {"Saved copy": library["id"]}
    assert after["design_etag"] != before["design_etag"]


# --- the uses -----------------------------------------------------------------------


@pytest.mark.regression
def test_the_uses_name_each_copy_and_what_differs(client, developer, suffix):
    library = _create(client, developer, f"Revenue {suffix}")
    made = _experiment(
        client,
        developer,
        suffix,
        _copied(library, is_primary=True),
        {"name": "Signup", "event_name": "signup"},
    )
    metric = next(m for m in made["metrics"] if m["name"] == library["name"])

    def uses(**params):
        response = client.get(f"{LIBRARY}/uses", params=params, headers=auth(developer))
        assert response.status_code == 200, response.text
        return response.json()

    expected_use = {
        "experiment_id": made["id"],
        "experiment_name": made["name"],
        "experiment_status": "draft",
        "metric_id": metric["id"],
        "metric_name": library["name"],
        "library_metric_id": library["id"],
        "differing_fields": [],
    }
    assert uses(library_metric_id=library["id"]) == {
        "items": [expected_use],
        "total": 1,
    }
    assert uses(experiment_id=made["id"]) == {"items": [expected_use], "total": 1}
    assert _listed(client, developer, suffix)["items"][0]["experiment_count"] == 1

    renamed = _patch(
        client, developer, library["id"], {"name": f"Revenue per user {suffix}"}
    )
    assert renamed.status_code == 200
    assert uses(library_metric_id=library["id"])["items"][0]["differing_fields"] == [
        "name"
    ]
    _patch(
        client,
        developer,
        library["id"],
        {"event_name": "order", "metric_type": "count"},
    )
    assert uses(experiment_id=made["id"])["items"][0]["differing_fields"] == [
        "name",
        "event_name",
        "metric_type",
    ]
    _patch(
        client,
        developer,
        library["id"],
        {"name": library["name"], "event_name": "purchase", "metric_type": "revenue"},
    )
    assert uses(library_metric_id=library["id"])["items"][0]["differing_fields"] == []


def test_the_uses_are_at_most_uses_max_with_the_total(
    client, developer, suffix, monkeypatch
):
    library = _create(client, developer, f"Revenue {suffix}")
    for _ in range(3):
        _experiment(client, developer, suffix, _copied(library, is_primary=True))
    monkeypatch.setattr(library_metric_service, "USES_MAX", 2)
    response = client.get(
        f"{LIBRARY}/uses",
        params={"library_metric_id": library["id"]},
        headers=auth(developer),
    )
    assert response.status_code == 200, response.text
    assert (len(response.json()["items"]), response.json()["total"]) == (2, 3)
    names = [use["experiment_name"] for use in response.json()["items"]]
    assert names == sorted(names, key=str.lower)
    assert _listed(client, developer, suffix)["items"][0]["experiment_count"] == 3


@pytest.mark.parametrize(
    "params",
    [{}, {"library_metric_id": str(uuid.uuid4()), "experiment_id": str(uuid.uuid4())}],
    ids=["neither", "both"],
)
def test_the_uses_take_exactly_one_of_the_two(client, developer, params):
    response = client.get(f"{LIBRARY}/uses", params=params, headers=auth(developer))
    assert response.status_code == 422, response.text


@pytest.mark.parametrize("param", ["library_metric_id", "experiment_id"])
def test_the_uses_answer_404_for_an_id_that_names_nothing(client, developer, param):
    response = client.get(
        f"{LIBRARY}/uses", params={param: str(uuid.uuid4())}, headers=auth(developer)
    )
    assert response.status_code == 404, response.text


def test_a_started_experiment_s_use_says_its_status(
    client, developer, suffix, db_session
):
    library = _create(client, developer, f"Revenue {suffix}")
    made = _experiment(client, developer, suffix, _copied(library, is_primary=True))
    row = db_session.get(Experiment, uuid.UUID(made["id"]))
    row.status = ExperimentStatus.ACTIVE
    db_session.commit()
    response = client.get(
        f"{LIBRARY}/uses", params={"experiment_id": made["id"]}, headers=auth(developer)
    )
    assert response.json()["items"][0]["experiment_status"] == "active"
    assert db_session.query(Metric).filter(
        Metric.experiment_id == uuid.UUID(made["id"])
    ).one().library_metric_id == uuid.UUID(library["id"])
