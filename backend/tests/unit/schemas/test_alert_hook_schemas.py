"""The alert hook bodies (#2217), without a database.

* the alert: ``status`` and ``alert_id`` as documented, nothing else accepted,
  and ``title`` never refused for what it says;
* a hook: a name with no control character or ``<>&``, at most 100 flag keys
  and 20 tags of 1-100 characters (each tag kept once, in order), at least one
  key or tag, production only, and no field the contract does not name.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from backend.app.schemas.alert_hook import (
    ALERT_ID_REFUSED,
    NAME_REFUSED,
    NO_KEYS_OR_TAGS,
    PRODUCTION_ONLY,
    STATUS_REFUSED,
    AlertHookAlert,
    AlertHookCreate,
    AlertHookUpdate,
    clean_title,
)

pytestmark = [pytest.mark.unit]


def _messages(error: ValidationError):
    return [item["msg"] for item in error.errors()]


@pytest.mark.parametrize(
    "alert_id",
    ["a", "A1", "checkout-5xx:1234", "a.b_c-d:e", "9" * 128],
)
def test_alert_ids_accepted(alert_id):
    assert AlertHookAlert(status="triggered", alert_id=alert_id).alert_id == alert_id


@pytest.mark.parametrize(
    "alert_id",
    ["", "-a", ".a", "a b", "a/b", "a\n", "a" * 129, "café", 5, None],
)
def test_alert_ids_refused_with_the_rule(alert_id):
    with pytest.raises(ValidationError) as error:
        AlertHookAlert(status="triggered", alert_id=alert_id)
    assert _messages(error.value) == [ALERT_ID_REFUSED]


@pytest.mark.parametrize("status", ["warn", "Triggered", "", "firing", 1, None])
def test_statuses_refused_with_the_rule(status):
    with pytest.raises(ValidationError) as error:
        AlertHookAlert(status=status, alert_id="a")
    assert _messages(error.value) == [STATUS_REFUSED]


@pytest.mark.parametrize(
    "field", ["environment", "tags", "flag_keys", "rollback_percentage", "token"]
)
def test_no_other_field_is_accepted(field):
    with pytest.raises(ValidationError) as error:
        AlertHookAlert(status="triggered", alert_id="a", **{field: "x"})
    assert error.value.errors()[0]["type"] == "extra_forbidden"


@pytest.mark.parametrize(
    "title, kept",
    [
        (None, None),
        ("Checkout 5xx above 2%", "Checkout 5xx above 2%"),
        ("a\u0000b", "ab"),
        ("a\ud800b\udfffc", "abc"),
        ("a\tb\nc\x7f\x85d", "abcd"),
        ("<!channel> & <@here>", "<!channel> & <@here>"),
        ("é" * 300, "é" * 200),
        (12, None),
        (["a"], None),
    ],
)
def test_a_title_is_cleaned_never_refused(title, kept):
    assert AlertHookAlert(status="resolved", alert_id="a", title=title).title == kept


def test_cleaning_stops_after_200_kept():
    assert clean_title("\u0000" * 10 + "x" * 1000) == "x" * 200


def _create(**changes):
    body = {"name": "checkout", "flag_keys": ["checkout-v2"], **changes}
    return AlertHookCreate(**body)


def test_create_defaults():
    hook = _create()
    assert (hook.rollback_percentage, hook.is_active, hook.environment) == (
        0,
        True,
        "production",
    )


@pytest.mark.parametrize("name", ["a<b", "a>b", "a&b", "a\tb", "a\u0085b"])
def test_a_name_with_a_refused_character(name):
    with pytest.raises(ValidationError) as error:
        _create(name=name)
    assert NAME_REFUSED in _messages(error.value)


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"flag_keys": []}, NO_KEYS_OR_TAGS),
        ({"flag_keys": [], "tags": []}, NO_KEYS_OR_TAGS),
        ({"environment": "staging"}, PRODUCTION_ONLY),
        ({"environment": "development"}, PRODUCTION_ONLY),
    ],
)
def test_create_refusals_in_words(changes, message):
    with pytest.raises(ValidationError) as error:
        _create(**changes)
    assert _messages(error.value) == [message]


def test_neither_keys_nor_tags_is_refused():
    with pytest.raises(ValidationError) as error:
        AlertHookCreate(name="checkout")
    assert _messages(error.value) == [NO_KEYS_OR_TAGS]


@pytest.mark.parametrize(
    "changes, keys, tags",
    [
        ({"flag_keys": [], "tags": ["checkout"]}, [], ["checkout"]),
        (
            {"tags": ["b", "a", "b", " a", "A", "*"]},
            ["checkout-v2"],
            ["b", "a", " a", "A", "*"],
        ),
        ({"tags": ["t" * 100] + [str(i) for i in range(19)]}, ["checkout-v2"], None),
        ({"tags": ["<!channel>"]}, ["checkout-v2"], ["<!channel>"]),
    ],
)
def test_tags_are_taken_as_given_each_once(changes, keys, tags):
    hook = _create(**changes)
    assert hook.flag_keys == keys
    assert hook.tags == (changes["tags"] if tags is None else tags)


@pytest.mark.parametrize(
    "changes",
    [
        {"tags": "checkout"},
        {"tags": ["t"] * 21},
        {"tags": [""]},
        {"tags": ["t" * 101]},
        {"tags": [5]},
        {"tags": [None]},
        {"tags": [["checkout"]]},
        {"tags": ["a\u0000b"]},
        {"tags": ["a\ud800b"]},
        {"flag_keys": ["k"] * 101},
        {"flag_keys": [""]},
        {"rollback_percentage": -1},
        {"rollback_percentage": 101},
        {"rollback_percentage": 10.0},
        {"rollback_percentage": True},
        {"is_active": 1},
        {"name": ""},
        {"name": "n" * 101},
        {"name": "a\u0000b"},
    ],
)
def test_create_refuses(changes):
    with pytest.raises(ValidationError):
        _create(**changes)


def test_an_update_never_moves_the_environment_or_takes_null():
    for changes in ({"environment": "production"}, {"environment": "staging"}):
        with pytest.raises(ValidationError) as error:
            AlertHookUpdate(**changes)
        assert _messages(error.value) == [PRODUCTION_ONLY]
    for field in ("name", "flag_keys", "tags", "rollback_percentage", "is_active"):
        with pytest.raises(ValidationError) as error:
            AlertHookUpdate(**{field: None})
        assert error.value.errors()[0]["type"] == "null_not_allowed"
    assert AlertHookUpdate().model_dump(exclude_unset=True) == {}


def test_an_update_leaves_the_cover_to_the_hook_as_it_would_be():
    """An empty list is a valid change on its own: whether the hook still
    covers a flag depends on what it holds, which the service checks."""
    assert AlertHookUpdate(flag_keys=[]).model_dump(exclude_unset=True) == {
        "flag_keys": []
    }
    assert AlertHookUpdate(tags=[]).model_dump(exclude_unset=True) == {"tags": []}
    assert AlertHookUpdate(tags=["a", "b", "a"]).tags == ["a", "b"]
    for refused in (["t"] * 21, [""], ["t" * 101], [5], ["a\u0000b"]):
        with pytest.raises(ValidationError):
            AlertHookUpdate(tags=refused)
