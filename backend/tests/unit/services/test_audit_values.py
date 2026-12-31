"""What an audit entry may record, per entity (#221).

``AUDIT_VALUE_FIELDS`` (recorded as values) and ``AUDIT_NAME_ONLY_FIELDS``
(recorded by name when they change) name columns of the entity's model. A
field the model does not have at this base cannot be listed, and no list may
name a secret. ``AUDIT_NAME_ONLY_ROWS`` (an experiment's variants and metrics,
recorded by name when they change) reads relationships of the model, and every
column of the tables it reads is compared or listed here with a reason.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.app.models.alert_hook import AlertHook
from backend.app.models.api_key import APIKey
from backend.app.models.audit_log import EntityType
from backend.app.models.experiment import (
    Experiment,
    ExperimentStatus,
    Metric,
    MetricType,
    Variant,
)
from backend.app.models.feature_flag import FeatureFlag
from backend.app.models.global_holdout import GlobalHoldout
from backend.app.models.library_metric import LibraryMetric
from backend.app.models.mutual_exclusion_group import MutualExclusionGroup
from backend.app.models.segment import Segment
from backend.app.models.user import User, UserRole
from backend.app.services.audit_service import (
    AUDIT_NAME_ONLY_FIELDS,
    AUDIT_NAME_ONLY_ROWS,
    AUDIT_NAMED_ON_CREATE,
    AUDIT_REASON_MAX,
    AUDIT_VALUE_FIELDS,
    AUDIT_VALUE_MAX,
    AuditService,
    audit_changes,
    audit_created,
    audit_identity,
    audit_snapshot,
    role_value,
)

pytestmark = [pytest.mark.unit]

MODELS = {
    EntityType.FEATURE_FLAG: FeatureFlag,
    EntityType.EXPERIMENT: Experiment,
    EntityType.USER: User,
    EntityType.API_KEY: APIKey,
    EntityType.HOLDOUT: GlobalHoldout,
    EntityType.MUTUAL_EXCLUSION_GROUP: MutualExclusionGroup,
    EntityType.SEGMENT: Segment,
    EntityType.ALERT_HOOK: AlertHook,
    EntityType.LIBRARY_METRIC: LibraryMetric,
}

#: Columns no audit entry may hold. ``key`` is a public slug on flags and
#: experiments, but on an API key it is the key's hash; an alert hook's
#: ``token_hash`` is its token's digest (#2217).
NEVER_RECORDED = {"hashed_password", "password", "token", "secret"}
NEVER_RECORDED_FOR = {
    EntityType.API_KEY: {"key"},
    EntityType.ALERT_HOOK: {"token_hash"},
}


def test_every_entity_with_values_has_a_model():
    assert set(AUDIT_VALUE_FIELDS) == set(MODELS)
    assert set(AUDIT_NAME_ONLY_FIELDS) == set(MODELS)


@pytest.mark.parametrize("entity", sorted(MODELS, key=lambda e: e.value))
def test_every_allow_listed_field_is_a_column(entity):
    columns = {c.name for c in MODELS[entity].__table__.columns}
    listed = set(AUDIT_VALUE_FIELDS[entity]) | set(AUDIT_NAME_ONLY_FIELDS[entity])
    assert listed <= columns, sorted(listed - columns)


@pytest.mark.parametrize("entity", sorted(MODELS, key=lambda e: e.value))
def test_no_allow_list_names_a_secret(entity):
    listed = set(AUDIT_VALUE_FIELDS[entity]) | set(AUDIT_NAME_ONLY_FIELDS[entity])
    assert not (listed & (NEVER_RECORDED | NEVER_RECORDED_FOR.get(entity, set())))


def test_a_library_metric_change_records_each_value_before_and_after():
    """#2213: what repoints every later copy (the event and the type) is
    recorded as values; the description by name only."""
    row = SimpleNamespace(
        name="Revenue",
        description="what each user spends",
        event_name="purchase",
        metric_type="revenue",
        lower_is_better=False,
        conversion_window_hours=None,
        archived_at=None,
    )
    before = audit_snapshot(EntityType.LIBRARY_METRIC, row)
    row.event_name = "order_completed"
    row.metric_type = "count"
    row.conversion_window_hours = 24
    row.description = "orders"
    old, new = audit_changes(before, audit_snapshot(EntityType.LIBRARY_METRIC, row))
    assert old == {
        "event_name": "purchase",
        "metric_type": "revenue",
        "conversion_window_hours": None,
    }
    assert new == {
        "event_name": "order_completed",
        "metric_type": "count",
        "conversion_window_hours": 24,
        "changed_fields": ["description"],
    }


def test_an_update_records_changed_values_and_names_only_fields():
    row = SimpleNamespace(
        key="k",
        name="before",
        status=ExperimentStatus.DRAFT,
        start_date=None,
        end_date=None,
        description="secret plan",
        hypothesis="h",
        targeting_rules={"a": 1},
        metrics=None,
    )
    before = audit_snapshot(EntityType.EXPERIMENT, row)
    row.name = "after"
    row.status = ExperimentStatus.ACTIVE
    row.description = "a new secret plan"
    old, new = audit_changes(before, audit_snapshot(EntityType.EXPERIMENT, row))
    assert old == {"name": "before", "status": "draft"}
    assert new == {
        "name": "after",
        "status": "active",
        "changed_fields": ["description"],
    }
    assert "secret" not in json.dumps([old, new])


@pytest.mark.regression
def test_an_experiments_coverage_change_is_recorded_as_values():
    """#1932: a change of traffic coverage records the old and new values,
    and a create records the coverage it was made with. The snapshot reads a
    field the row lacks as null, so without the field in the list these
    entries would say nothing about coverage."""
    row = SimpleNamespace(key="k", name="n", status=ExperimentStatus.ACTIVE)
    row.coverage_percentage = 37
    before = audit_snapshot(EntityType.EXPERIMENT, row)
    row.coverage_percentage = 50

    old, new = audit_changes(before, audit_snapshot(EntityType.EXPERIMENT, row))

    assert (old, new) == ({"coverage_percentage": 37}, {"coverage_percentage": 50})
    assert audit_identity(before)["coverage_percentage"] == 37
    assert "coverage_percentage" in AUDIT_VALUE_FIELDS[EntityType.EXPERIMENT]


#: The feature-flag columns no audit entry records, each with its reason.
#: B8 (#1497): every column is a value field, a name-only field or listed
#: here, so a new column cannot be left unclassified.
FLAG_COLUMNS_NOT_AUDITED = {
    "id": "the entry's entity_id",
    "created_at": "the entry's own timestamp records the create",
    "updated_at": "the entry's own timestamp records the change",
    "owner_id": "set once, to the creator, who is the entry's actor",
    "default_value": "always false (D40); deprecated, dropped after launch",
    "workspace_id": "the workspaces module's column; nothing in the core reads it",
}


def test_tags_that_decide_an_alert_hooks_cover_are_recorded():
    """A flag's tags decide which flags an alert hook covers (#2217): a change
    to them is named, never stored (they have no size limit). The hook's own
    tags are values, as its flag ids are."""
    assert "tags" in AUDIT_NAME_ONLY_FIELDS[EntityType.FEATURE_FLAG]
    assert "tags" not in AUDIT_VALUE_FIELDS[EntityType.FEATURE_FLAG]
    assert "tags" in AUDIT_VALUE_FIELDS[EntityType.ALERT_HOOK]
    row = SimpleNamespace(key="k", name="n", tags=["a"])
    before = audit_snapshot(EntityType.FEATURE_FLAG, row)
    row.tags = ["a", "<!channel> b"]
    old, new = audit_changes(before, audit_snapshot(EntityType.FEATURE_FLAG, row))
    assert (old, new) == (None, {"changed_fields": ["tags"]})


def test_a_create_names_only_name_only_fields_that_hold_something():
    for entity, fields in AUDIT_NAMED_ON_CREATE.items():
        assert set(fields) <= set(AUDIT_NAME_ONLY_FIELDS[entity]), entity
    flag = {"key": "k", "name": "n", "tags": ["<!channel> b"]}
    assert audit_created(EntityType.FEATURE_FLAG, flag) == {
        "key": "k",
        "name": "n",
        "status": None,
        "rollout_percentage": None,
        "value_type": None,
        "changed_fields": ["tags"],
    }
    for empty in ([], None):
        assert "changed_fields" not in audit_created(
            EntityType.FEATURE_FLAG, {**flag, "tags": empty}
        )


@pytest.mark.regression
def test_every_feature_flag_column_is_classified():
    columns = {c.name for c in FeatureFlag.__table__.columns}
    value = set(AUDIT_VALUE_FIELDS[EntityType.FEATURE_FLAG])
    name_only = set(AUDIT_NAME_ONLY_FIELDS[EntityType.FEATURE_FLAG])
    unaudited = set(FLAG_COLUMNS_NOT_AUDITED)
    assert not (value & name_only) and not ((value | name_only) & unaudited)
    assert columns == value | name_only | unaudited, (
        "unclassified feature_flags columns: "
        f"{sorted(columns - value - name_only - unaudited)}; "
        f"listed but not columns: {sorted((value | name_only | unaudited) - columns)}"
    )


@pytest.mark.regression
def test_the_activation_event_is_recorded_as_a_value():
    """#2599: whom the results count. An update's entry holds the old and the
    new event, as it holds the decision criteria."""
    fields = AUDIT_VALUE_FIELDS[EntityType.EXPERIMENT]
    assert {"activation_event_name", "decision_criteria"} <= set(fields)
    assert "activation_event_name" not in AUDIT_NAME_ONLY_FIELDS[EntityType.EXPERIMENT]
    row = Experiment(id=uuid4(), name="e", activation_event_name="cart_view")
    before = audit_snapshot(EntityType.EXPERIMENT, row)
    row.activation_event_name = "page_view"
    old, new = audit_changes(before, audit_snapshot(EntityType.EXPERIMENT, row))
    assert old == {"activation_event_name": "cart_view"}
    assert new == {"activation_event_name": "page_view"}


#: The variant and metric columns a design save's entry does not compare, each
#: with its reason (#1782). Every column of the two tables is compared by a
#: member of ``AUDIT_NAME_ONLY_ROWS`` or listed here, so a new column cannot be
#: left unclassified.
ROW_COLUMNS_NOT_COMPARED = {
    "id": "every save deletes and re-creates the rows: a new id is no change",
    "created_at": "every save re-creates the rows: a new time is no change",
    "updated_at": "every save re-creates the rows: a new time is no change",
    "experiment_id": "the entry's entity_id",
}
#: Columns of one of the two tables that no request can set yet, each with its
#: reason: the change that lets a save set one compares it in
#: ``AUDIT_NAME_ONLY_ROWS``, and the test then refuses it here. The library
#: metric a metric was copied from (#2213) is compared since a save sets it,
#: and #2599's kind, definition, delay and lookback since a save writes them.
NOT_COMPARED_YET: dict = {}


#: A library metric's columns, each audited as a value, by name only, or not
#: at all with its reason (#2599 classifies its four). The event and the type
#: are recorded as answered: the public event (never a placeholder) and the
#: public type (the kind, when the metric has one). The definition is a value
#: as answered (#2599): a ratio's numerator and denominator or a funnel's
#: steps, null for a single-event metric, whose definition is its event.
LIBRARY_COLUMNS_NOT_AUDITED = {
    "id": "the entry's entity_id",
    "created_at": "the entry's own time",
    "updated_at": "the entry's own time",
    "kind": "recorded through metric_type, which the entry records as the kind",
}


@pytest.mark.regression
def test_every_library_metric_column_is_classified():
    columns = {c.name for c in LibraryMetric.__table__.columns}
    value = set(AUDIT_VALUE_FIELDS[EntityType.LIBRARY_METRIC])
    name_only = set(AUDIT_NAME_ONLY_FIELDS[EntityType.LIBRARY_METRIC])
    unaudited = set(LIBRARY_COLUMNS_NOT_AUDITED)
    assert not (value & name_only) and not ((value | name_only) & unaudited)
    assert columns == value | name_only | unaudited, (
        "unclassified library_metrics columns: "
        f"{sorted(columns - value - name_only - unaudited)}; "
        f"listed but not columns: {sorted((value | name_only | unaudited) - columns)}"
    )
    assert {"delay_hours", "lookback_hours", "definition"} <= value


@pytest.mark.regression
def test_a_metric_is_recorded_with_its_public_event_and_type():
    """A library metric with a delay stores the placeholder; its entry holds
    the event and the type as answered, and a change of its delay alone is
    recorded as values (#2599). An experiment's metrics compare the public
    event, so a save that re-creates them (new ids, new placeholders) is no
    change."""
    from backend.app.services.metric_definition import placeholder

    library_id = uuid4()
    row = SimpleNamespace(
        id=library_id,
        name="Day 7",
        event_name=placeholder(library_id),
        metric_type="conversion",
        kind="retention",
        definition={"event_name": "visit"},
        lower_is_better=False,
        conversion_window_hours=24,
        delay_hours=168,
        lookback_hours=None,
        archived_at=None,
        description=None,
    )
    snap = audit_snapshot(EntityType.LIBRARY_METRIC, row)
    assert (snap["event_name"], snap["metric_type"], snap["delay_hours"]) == (
        "visit",
        "retention",
        168,
    )
    row.delay_hours = 192
    old, new = audit_changes(snap, audit_snapshot(EntityType.LIBRARY_METRIC, row))
    assert (old["delay_hours"], new["delay_hours"]) == (168, 192)

    def experiment(metric_id):
        metric = SimpleNamespace(
            **{
                **dict.fromkeys(
                    AUDIT_NAME_ONLY_ROWS[EntityType.EXPERIMENT]["metrics"][1]
                ),
                "name": "Delayed",
                "event_name": placeholder(metric_id),
                "metric_type": "conversion",
                "definition": {"event_name": "purchase"},
                "delay_hours": 24,
            }
        )
        return SimpleNamespace(name="e", variants=[], metric_definitions=[metric])

    before = audit_snapshot(EntityType.EXPERIMENT, experiment(uuid4()))
    after = audit_snapshot(EntityType.EXPERIMENT, experiment(uuid4()))
    assert audit_changes(before, after) == (None, None)


@pytest.mark.regression
def test_a_library_ratio_s_definition_is_recorded_as_answered():
    """A library ratio's entry records its numerator and denominator as
    answered, and a change of the denominator alone is a change with both
    values (#2599); a single-event metric's stored definition (its event) is
    recorded as null, its event as ``event_name``."""
    from backend.app.services.metric_definition import placeholder

    library_id = uuid4()
    sides = {
        "numerator": {"event_name": "purchase", "value": "sum"},
        "denominator": {"event_name": "purchase", "value": "count"},
    }
    row = SimpleNamespace(
        id=library_id,
        name="Revenue per order",
        event_name=placeholder(library_id),
        metric_type="count",
        kind="ratio",
        definition=dict(sides),
        lower_is_better=False,
        conversion_window_hours=None,
        delay_hours=None,
        lookback_hours=None,
        archived_at=None,
        description=None,
    )
    snap = audit_snapshot(EntityType.LIBRARY_METRIC, row)
    assert (snap["event_name"], snap["metric_type"]) == ("purchase", "ratio")
    assert snap["definition"] == sides
    row.definition = {**sides, "denominator": {"event_name": "visit", "value": "count"}}
    old, new = audit_changes(snap, audit_snapshot(EntityType.LIBRARY_METRIC, row))
    assert old == {"definition": sides}
    assert new == {"definition": row.definition}
    delayed = SimpleNamespace(
        **{**vars(row), "kind": None, "definition": {"event_name": "visit"}}
    )
    assert audit_snapshot(EntityType.LIBRARY_METRIC, delayed)["definition"] is None


@pytest.mark.regression
def test_a_library_funnel_s_steps_are_recorded_as_answered():
    """A library funnel's entry records its steps, its first step's event and
    its public type, never the placeholder; a change of a later step alone is
    a change with both values (#2599)."""
    from backend.app.services.metric_definition import placeholder

    library_id = uuid4()
    row = SimpleNamespace(
        id=library_id,
        name="Checkout",
        event_name=placeholder(library_id),
        metric_type="conversion",
        kind="funnel",
        definition={"steps": ["view_item", "purchase"]},
        lower_is_better=False,
        conversion_window_hours=None,
        delay_hours=None,
        lookback_hours=None,
        archived_at=None,
        description=None,
    )
    snap = audit_snapshot(EntityType.LIBRARY_METRIC, row)
    assert (snap["event_name"], snap["metric_type"]) == ("view_item", "funnel")
    row.definition = {"steps": ["view_item", "checkout", "purchase"]}
    old, new = audit_changes(snap, audit_snapshot(EntityType.LIBRARY_METRIC, row))
    assert old == {"definition": {"steps": ["view_item", "purchase"]}}
    assert new == {"definition": row.definition}


def test_name_only_rows_read_relationships_of_the_entity():
    related = set()
    for entity, members in AUDIT_NAME_ONLY_ROWS.items():
        relationships = MODELS[entity].__mapper__.relationships
        fields = AUDIT_VALUE_FIELDS[entity] + AUDIT_NAME_ONLY_FIELDS[entity]
        for name, (relationship, columns) in members.items():
            assert relationship in relationships, (name, relationship)
            assert name not in fields, (
                f"{name} is also a field: one would hide the other"
            )
            assert len(set(columns)) == len(columns), name
            related.add(relationships[relationship].mapper.class_)
    assert related == {Variant, Metric}


@pytest.mark.parametrize("model", [Variant, Metric], ids=lambda m: m.__tablename__)
def test_every_variant_and_metric_column_is_classified(model):
    relationships = Experiment.__mapper__.relationships
    compared = {
        column
        for relationship, columns in AUDIT_NAME_ONLY_ROWS[
            EntityType.EXPERIMENT
        ].values()
        if relationships[relationship].mapper.class_ is model
        for column in columns
    }
    columns = {c.name for c in model.__table__.columns}
    not_yet = set(NOT_COMPARED_YET.get(model, {}))
    assert not (compared & not_yet), "a save compares it now: drop it here"
    unaudited = set(ROW_COLUMNS_NOT_COMPARED) | not_yet
    assert not (compared & unaudited)
    assert columns == compared | unaudited, (
        f"unclassified {model.__tablename__} columns: "
        f"{sorted(columns - compared - unaudited)}; "
        f"listed but not columns: {sorted((compared | unaudited) - columns)}"
    )


def _variant(name, share, **extra):
    """A variant row as a save re-creates it: a new id and a new time."""
    return SimpleNamespace(
        id=uuid4(),
        created_at=datetime.now(timezone.utc),
        experiment_id=None,
        name=name,
        description=None,
        is_control=name == "A",
        traffic_allocation=share,
        configuration=extra.get("configuration"),
    )


def test_variants_and_metrics_are_compared_by_their_columns_not_ids_or_order():
    metric = SimpleNamespace(
        id=uuid4(),
        name="Conversion",
        description="s3cr3t metric",
        event_name="purchase",
        metric_type=MetricType.CONVERSION,
        is_primary=True,
        aggregation_method="average",
        minimum_sample_size=100,
        expected_effect=None,
        event_value_path=None,
        lower_is_better=False,
    )
    row = SimpleNamespace(
        name="exp",
        variants=[_variant("A", 50), _variant("B", 50)],
        metric_definitions=[metric],
    )
    before = audit_snapshot(EntityType.EXPERIMENT, row)

    row.variants = [_variant("B", 50), _variant("A", 50)]
    row.metric_definitions = [SimpleNamespace(**{**vars(metric), "id": uuid4()})]
    assert audit_changes(before, audit_snapshot(EntityType.EXPERIMENT, row)) == (
        None,
        None,
    )

    row.variants = [_variant("A", 50), _variant("B", 50, configuration={"c": 1})]
    old, new = audit_changes(before, audit_snapshot(EntityType.EXPERIMENT, row))
    assert (old, new) == (None, {"changed_fields": ["variants"]})
    assert "s3cr3t" not in json.dumps([old, new])


@pytest.mark.regression
def test_a_flag_records_its_value_type_and_its_values_by_name_only():
    """Plan F ruling 3 (M2): ``value_type`` as a value, the two values by name."""
    row = SimpleNamespace(
        key="checkout-label",
        name="Checkout label",
        status="ACTIVE",
        rollout_percentage=10,
        value_type="string",
        on_value="s3cr3t on copy",
        off_value="s3cr3t off copy",
        description=None,
        targeting_rules=None,
        variants=None,
    )
    identity = audit_identity(audit_snapshot(EntityType.FEATURE_FLAG, row))
    assert identity == {
        "key": "checkout-label",
        "name": "Checkout label",
        "status": "ACTIVE",
        "rollout_percentage": 10,
        "value_type": "string",
    }
    before = audit_snapshot(EntityType.FEATURE_FLAG, row)
    row.on_value = "s3cr3t new copy"
    row.rollout_percentage = 50
    old, new = audit_changes(before, audit_snapshot(EntityType.FEATURE_FLAG, row))
    assert old == {"rollout_percentage": 10}
    assert new == {"rollout_percentage": 50, "changed_fields": ["on_value"]}
    assert "s3cr3t" not in json.dumps([identity, old, new])


def test_an_8_kib_value_does_not_cost_the_percentage_change():
    """Why by name: a recorded 8 KiB value would truncate the whole entry."""
    row = SimpleNamespace(
        key="k",
        name="n",
        status="ACTIVE",
        rollout_percentage=10,
        value_type="json",
        on_value={"a": "x" * 8000},
        off_value=[],
        description=None,
        targeting_rules=None,
        variants=None,
    )
    before = audit_snapshot(EntityType.FEATURE_FLAG, row)
    row.on_value = {"a": "y" * 8000}
    row.rollout_percentage = 20
    _, new = audit_changes(before, audit_snapshot(EntityType.FEATURE_FLAG, row))
    stored = AuditService.record(
        _Session(),
        actor=SimpleNamespace(id=None, email=None, username=None),
        action="feature_flag_update",
        entity_type="feature_flag",
        entity_id=uuid4(),
        entity_name="n",
        before=None,
        after=new,
    )
    assert json.loads(stored.new_value) == {
        "rollout_percentage": 20,
        "changed_fields": ["on_value"],
    }


def test_nothing_changed_records_no_values():
    row = SimpleNamespace(
        name="h", holdout_percentage=5, is_active=False, description=""
    )
    snap = audit_snapshot(EntityType.HOLDOUT, row)
    assert audit_changes(snap, dict(snap)) == (None, None)


def test_identity_is_the_value_fields_only():
    row = SimpleNamespace(
        name="k1",
        scopes="sdk:ruleset",
        expires_at=None,
        user_id=uuid4(),
        environment="staging",
        key="hash",
    )
    identity = audit_identity(audit_snapshot(EntityType.API_KEY, row))
    assert set(identity) == {"name", "scopes", "expires_at", "user_id", "environment"}
    assert identity["environment"] == "staging"
    assert "hash" not in json.dumps(identity)


def test_role_value_shape():
    user = SimpleNamespace(role=UserRole.ANALYST, is_superuser=True)
    assert role_value(user) == {"role": "ANALYST", "is_superuser": True}


class _Session:
    def __init__(self):
        self.added = []

    def add(self, row):
        self.added.append(row)


def test_record_caps_reason_name_and_values():
    db = _Session()
    actor = SimpleNamespace(id=None, email=None, username=None)
    row = AuditService.record(
        db,
        actor=actor,
        action="feature_flag_update",
        entity_type="feature_flag",
        entity_id=uuid4(),
        entity_name="n" * 300,
        before=None,
        after={"name": "x" * (AUDIT_VALUE_MAX + 10)},
        reason="r" * (AUDIT_REASON_MAX + 10),
    )
    assert db.added == [row]
    assert row.user_email == "system"
    assert len(row.entity_name) == 255
    assert len(row.reason) == AUDIT_REASON_MAX
    assert json.loads(row.new_value) == {"truncated": True, "changed_fields": ["name"]}
    assert row.timestamp <= datetime.now(timezone.utc)
