"""Every flag change route and every request field has one approval class (#2013).

While an environment requires approval for flag changes, each route that can
change a flag is held, refused or applies, as classified here:

* :data:`APPROVAL_CLASS`, whose keys are exactly the routes of
  ``test_flag_change_routes_guarded.py``'s inventory, with an exact count per
  class: a new route fails here until it is classified. What each class does
  is proven by behaviour, on Postgres, in
  ``backend/tests/integration/api/test_flag_approval_refusals.py``, which
  imports this table;
* :data:`FIELD_CLASS`, every field of ``FeatureFlagUpdate`` and
  ``FlagEnvironmentUpdate``: a new field fails here until it is classified,
  and the serving and flag-level sets are the ones the gate compares;
* the refusals' words, verbatim.
"""

from __future__ import annotations

import inspect
from collections import Counter

import pytest

from backend.app.api import flag_approval_gate as gate
from backend.app.main import app
from backend.app.schemas.feature_flag import FeatureFlagUpdate
from backend.app.schemas.flag_environment import FlagEnvironmentUpdate
from backend.app.services.feature_flag_service import (
    LIST_ITEM_FIELDS,
    READ_ONLY_FIELDS,
)
from backend.tests.smoke.test_flag_change_routes_guarded import (
    INVENTORY,
    _mutating_routes,
)

pytestmark = [pytest.mark.smoke, pytest.mark.regression]

# --- the route classes ------------------------------------------------------

#: Held: answers 202 with an approval request, and nothing is applied.
GATED_202 = "GATED_202"
#: Refused with 403 while production requires approval.
REFUSED_403 = "REFUSED_403"
#: Refused with 403 while any environment requires approval: it applies in all.
FLAG_LEVEL_403 = "FLAG_LEVEL_403"
#: Per flag ``success: false`` while protected; the others are processed.
BULK = "BULK"
#: Applies: it serves nothing new (unarchive leaves the flag off).
ALLOWED = "ALLOWED"
#: Rollout activate (resume) and manual advance: 403 while production requires it.
ROLLOUT_403 = "ROLLOUT_403"
#: A change to an active schedule or its stages: 403 while production requires it.
ROLLOUT_403_IF_ACTIVE = "ROLLOUT_403_IF_ACTIVE"
#: Rollout routes that serve nothing new: create, delete, pause, cancel.
ROLLOUT_ALLOWED = "ROLLOUT_ALLOWED"
#: A superuser's rollback, and an alert hook's: never waits.
SYSTEM = "SYSTEM"
#: Changes nothing an environment serves.
NOT_SERVING = "NOT_SERVING"
#: An API-key evaluation: changes nothing.
API_KEY = "API_KEY"
#: An approver applies a held change: the one way it applies.
APPROVE = "APPROVE"
#: A superuser's approval setting: changes who must approve; changes no flag.
POLICY = "POLICY"
#: The flag document import (#2216): it cannot be sent for approval, so each
#: row a protected environment would hold is refused (``approval_required``)
#: and an apply with one answers 409, whoever asks.
IMPORT_409 = "IMPORT_409"

F = "/api/v1/feature-flags"
R = "/api/v1/rollout-schedules"
S = "/api/v1/safety"

APPROVAL_CLASS = {
    ("POST", f"{F}/"): REFUSED_403,
    ("POST", F): REFUSED_403,
    ("POST", f"{F}/bulk-toggle"): BULK,
    ("POST", f"{F}/evaluate/{{flag_key}}"): API_KEY,
    ("PUT", f"{F}/{{flag_id}}"): REFUSED_403,
    ("DELETE", f"{F}/{{flag_id}}"): FLAG_LEVEL_403,
    ("POST", f"{F}/{{flag_id}}/activate"): REFUSED_403,
    ("POST", f"{F}/{{flag_id}}/deactivate"): REFUSED_403,
    ("POST", f"{F}/{{flag_id}}/toggle"): REFUSED_403,
    ("POST", f"{F}/{{flag_id}}/enable"): REFUSED_403,
    ("POST", f"{F}/{{flag_id}}/disable"): REFUSED_403,
    ("POST", f"{F}/{{flag_id}}/unarchive"): ALLOWED,
    ("PUT", f"{F}/{{flag_id}}/environments/{{environment}}"): GATED_202,
    ("POST", f"{F}/{{flag_id}}/environments/{{target}}/promote"): GATED_202,
    # The flags a flag requires (#2014) apply in every environment.
    ("PUT", f"{F}/{{flag_id}}/prerequisites"): FLAG_LEVEL_403,
    ("PUT", "/api/v1/environments/{environment}"): POLICY,
    ("POST", f"{F}/import"): IMPORT_409,
    ("POST", f"{R}/"): ROLLOUT_ALLOWED,
    ("PUT", f"{R}/{{schedule_id}}"): ROLLOUT_403_IF_ACTIVE,
    ("DELETE", f"{R}/{{schedule_id}}"): ROLLOUT_ALLOWED,
    ("POST", f"{R}/{{schedule_id}}/activate"): ROLLOUT_403,
    ("POST", f"{R}/{{schedule_id}}/pause"): ROLLOUT_ALLOWED,
    ("POST", f"{R}/{{schedule_id}}/cancel"): ROLLOUT_ALLOWED,
    ("POST", f"{R}/{{schedule_id}}/stages"): ROLLOUT_403_IF_ACTIVE,
    ("PUT", f"{R}/stages/{{stage_id}}"): ROLLOUT_403_IF_ACTIVE,
    ("DELETE", f"{R}/stages/{{stage_id}}"): ROLLOUT_ALLOWED,
    ("POST", f"{R}/stages/{{stage_id}}/advance"): ROLLOUT_403,
    ("POST", f"{S}/settings"): NOT_SERVING,
    ("POST", f"{S}/feature-flags/{{feature_flag_id}}/config"): NOT_SERVING,
    ("POST", f"{S}/feature-flags/{{feature_flag_id}}/rollback"): SYSTEM,
    # Alert hooks (#2217): an alert never waits; managing hooks serves nothing.
    ("POST", f"{S}/alerts/{{hook_id}}"): SYSTEM,
    ("POST", f"{S}/alert-hooks"): NOT_SERVING,
    ("PATCH", f"{S}/alert-hooks/{{hook_id}}"): NOT_SERVING,
    ("DELETE", f"{S}/alert-hooks/{{hook_id}}"): NOT_SERVING,
    ("POST", "/api/v1/approval-requests/{request_id}/approve"): APPROVE,
    ("POST", "/api/v1/approval-requests/{request_id}/reject"): NOT_SERVING,
    ("POST", "/api/v1/approval-requests/{request_id}/cancel"): NOT_SERVING,
}

#: How many routes each class holds.
CLASS_COUNTS = {
    GATED_202: 2,
    REFUSED_403: 8,
    FLAG_LEVEL_403: 2,
    BULK: 1,
    ALLOWED: 1,
    ROLLOUT_403: 2,
    ROLLOUT_403_IF_ACTIVE: 3,
    ROLLOUT_ALLOWED: 5,
    SYSTEM: 2,
    NOT_SERVING: 7,
    API_KEY: 1,
    APPROVE: 1,
    POLICY: 1,
    IMPORT_409: 1,
}

#: The rollout classes, as the value each route passes to
#: ``_require_update_on_flag``.
ROLLOUT_WHEN = {
    ROLLOUT_403: "ALWAYS",
    ROLLOUT_403_IF_ACTIVE: "IF_ACTIVE",
    ROLLOUT_ALLOWED: "NEVER",
}


def unclassified(inventory, classes):
    """What is wrong with *classes* against *inventory*; [] if nothing."""
    found = []
    missing = sorted(set(inventory) - set(classes))
    if missing:
        found.append(f"no approval class: {missing}")
    extra = sorted(set(classes) - set(inventory))
    if extra:
        found.append(f"not a flag change route: {extra}")
    return found


def test_every_flag_change_route_has_exactly_one_approval_class():
    assert unclassified(INVENTORY, APPROVAL_CLASS) == []
    assert dict(Counter(APPROVAL_CLASS.values())) == CLASS_COUNTS
    assert sum(CLASS_COUNTS.values()) == len(INVENTORY)


def test_a_route_added_to_the_inventory_only_has_no_class():
    """The plant: a route in the inventory and not here is reported."""
    added = {**INVENTORY, ("POST", f"{F}/{{flag_id}}/new"): "x"}
    assert unclassified(added, APPROVAL_CLASS) == [
        f"no approval class: {[('POST', f'{F}/{{flag_id}}/new')]}"
    ]


@pytest.mark.parametrize(
    "key",
    sorted(k for k, c in APPROVAL_CLASS.items() if c in ROLLOUT_WHEN),
    ids=lambda k: f"{k[0]} {k[1]}",
)
def test_each_rollout_route_passes_its_class_to_the_permission_check(key):
    source = inspect.getsource(_mutating_routes(app)[key].endpoint)
    when = ROLLOUT_WHEN[APPROVAL_CLASS[key]]
    assert f"_require_update_on_flag(db, current_user, {when}," in source


# --- the request fields ---------------------------------------------------------

#: What a protected environment serves; held or refused when it differs.
SERVING_ENV = "SERVING_ENV"
#: Applies in every environment; refused while any environment requires approval.
FLAG_LEVEL = "FLAG_LEVEL"
#: Read-only: a differing value answers 422 ``read_only`` whatever the policy.
READ_ONLY = "READ_ONLY"
#: Serves nothing: applies as before.
NOT_SERVING_FIELD = "NOT_SERVING"
#: A response field accepted so a GET body can be sent back, and ignored.
IGNORED = "IGNORED"

FIELD_CLASS = {
    FeatureFlagUpdate: {
        SERVING_ENV: {"is_active", "rollout_percentage", "targeting_rules", "split"},
        FLAG_LEVEL: {"key", "on_value", "off_value"},
        READ_ONLY: {"value_type", "status"},
        NOT_SERVING_FIELD: {"name", "description", "tags", "default_value"},
        IGNORED: {
            "id",
            "owner_id",
            "created_at",
            "updated_at",
            "stale",
            "stale_reasons",
        },
    },
    FlagEnvironmentUpdate: {
        SERVING_ENV: {"is_active", "rollout_percentage", "targeting_rules", "split"},
    },
}


def field_problems(model, classes):
    """What is wrong with *classes* against *model*'s fields; [] if nothing."""
    found = []
    named = [name for fields in classes.values() for name in fields]
    twice = sorted(name for name, n in Counter(named).items() if n > 1)
    if twice:
        found.append(f"in two classes: {twice}")
    missing = sorted(set(model.model_fields) - set(named))
    if missing:
        found.append(f"unclassified field: {missing}")
    gone = sorted(set(named) - set(model.model_fields))
    if gone:
        found.append(f"not a field: {gone}")
    return found


@pytest.mark.parametrize("model", list(FIELD_CLASS), ids=lambda m: m.__name__)
def test_every_request_field_has_exactly_one_class(model):
    assert field_problems(model, FIELD_CLASS[model]) == []


def test_the_counts_are_the_measured_ones():
    assert len(FeatureFlagUpdate.model_fields) == 19
    assert len(FlagEnvironmentUpdate.model_fields) == 4


def test_the_gate_compares_exactly_the_serving_and_flag_level_fields():
    for classes in FIELD_CLASS.values():
        assert classes[SERVING_ENV] == set(gate.SERVING_ENV_FIELDS)
    assert FIELD_CLASS[FeatureFlagUpdate][FLAG_LEVEL] == set(gate.FLAG_LEVEL_FIELDS)


def test_the_ignored_fields_are_the_ones_the_update_drops():
    """IGNORED is what the flag update removes before writing, less ``status``,
    which it checks (READ_ONLY)."""
    dropped = set(READ_ONLY_FIELDS) | set(LIST_ITEM_FIELDS)
    assert FIELD_CLASS[FeatureFlagUpdate][IGNORED] == dropped - {"status"}


def test_a_field_added_to_the_environment_model_is_unclassified():
    """The plant: a new field of ``FlagEnvironmentUpdate`` nobody classified."""
    classes = FIELD_CLASS[FlagEnvironmentUpdate]

    class Wider(FlagEnvironmentUpdate):
        prerequisites: list = []

    assert field_problems(Wider, classes) == ["unclassified field: ['prerequisites']"]


# --- the words ------------------------------------------------------------------


def test_the_stable_route_refusal_is_verbatim():
    assert gate.production_refusal_text("<id>") == (
        "Production requires approval for flag changes. Request this change with "
        "PUT /api/v1/feature-flags/<id>/environments/production; it applies when "
        "an approver approves it. Nothing was changed."
    )


def test_the_flag_level_refusal_is_verbatim():
    assert gate.flag_level_refusal_text(["<environments>"]) == (
        "A flag's key, values, prerequisites, archiving and deletion apply in every "
        "environment and cannot be sent for approval yet, so they are refused while an "
        "environment requires approval (<environments>). A superuser can turn "
        "approval off. Nothing was changed."
    )
    assert "(production, staging)" in gate.flag_level_refusal_text(
        ("production", "staging")
    )


def test_the_import_refusal_is_verbatim():
    """A flag document import's row refused because an environment requires
    approval (#2216): a created flag, a replace of a flag stored on there, and
    a replace of a flag stored off there; a field that applies in every
    environment gets the flag-level sentence above, and a change to an
    existing segment its own."""
    from backend.app.services.flag_document_import import (
        import_refusal_text,
        segment_refusal_text,
    )

    assert import_refusal_text("staging", stored_on=None) == (
        "Staging requires approval for flag changes, and an import cannot be sent "
        "for approval. Import the flag off in Staging and request turning it on "
        "there, or ask a superuser to turn approval off for the import."
    )
    assert import_refusal_text("staging", stored_on=True) == (
        "Staging requires approval for flag changes, and an import cannot be sent "
        "for approval. The flag is on in Staging: request this change with PUT "
        "/api/v1/feature-flags/{flag_id}/environments/staging, which applies it "
        "when an approver approves it, or ask a superuser to turn approval off "
        "for the import."
    )
    assert import_refusal_text("staging", stored_on=False) == (
        "Staging requires approval for flag changes, and an import cannot be sent "
        "for approval. Request this change with PUT "
        "/api/v1/feature-flags/{flag_id}/environments/staging, which applies it "
        "when an approver approves it, or ask a superuser to turn approval off "
        "for the import."
    )
    assert segment_refusal_text(["<environments>"]) == (
        "An import does not change an existing segment while an environment "
        "requires approval (<environments>): a segment applies in every "
        "environment, and an import cannot send a change for approval. A "
        "superuser can turn approval off. Nothing was changed."
    )


def test_the_rollout_refusal_is_verbatim():
    assert gate.ROLLOUT_REFUSED == (
        "Production requires approval for flag changes, so a rollout schedule "
        "cannot be activated, resumed, advanced by hand or changed while it is "
        "active. A superuser can turn approval off. Nothing was changed."
    )


def test_the_create_refusal_is_verbatim():
    assert gate.create_refusal_text() == (
        "Production requires approval for flag changes. Create the flag off, then "
        "request turning it on there. Nothing was created."
    )


def test_a_bulk_toggle_reports_the_stable_or_the_flag_level_refusal():
    p, s = ("production",), ("staging",)
    assert gate.bulk_refusal_text(p, "enable", "f1") == gate.production_refusal_text(
        "f1"
    )
    assert gate.bulk_refusal_text(p, "disable", "f1") == (
        gate.production_refusal_text("f1")
    )
    assert gate.bulk_refusal_text(s, "archive", "f1") == (
        gate.flag_level_refusal_text(s)
    )
    assert gate.bulk_refusal_text(s, "enable", "f1") is None
    assert gate.bulk_refusal_text((), "archive", "f1") is None


def test_the_second_change_refusal_is_verbatim():
    assert gate.pending_refusal_text("<environment>", "<id>") == (
        "This flag already has a change waiting for approval in <environment> "
        "(approval request <id>). Nothing was changed."
    )


def test_the_approver_refusal_is_verbatim_under_both_policies():
    assert gate.approver_refusal_text("<environment>", "ADMIN") == (
        "Only an approver for <environment> can approve or reject this change: a "
        "user with the ADMIN role, or a superuser."
    )
    assert gate.approver_refusal_text("<environment>", "DEVELOPER") == (
        "Only an approver for <environment> can approve or reject this change: a "
        "user with the DEVELOPER or ADMIN role, or a superuser."
    )


def test_the_own_request_refusal_is_verbatim():
    assert gate.OWN_REQUEST_REFUSED == (
        "You requested this change. Another approver must approve it."
    )


def test_the_stale_refusal_is_verbatim():
    assert gate.stale_refusal_text("<environment>") == (
        "This flag's settings in <environment> changed after the request was made, "
        "so the request failed and nothing was applied. Request the change again."
    )


def test_the_decided_refusal_is_verbatim():
    assert gate.decided_refusal_text("<status>") == (
        "This approval request is already <status>."
    )


def test_the_cancel_refusal_is_verbatim():
    assert gate.CANCEL_REFUSED == (
        "Only the user who requested this change, or a superuser, can cancel it."
    )
