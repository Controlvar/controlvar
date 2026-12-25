"""The dashboard's permission table equals the server's (#891, check #41).

``frontend/src/tests/fixtures/permission-table.json`` is the truth the
dashboard's Jest matrix (``frontend/src/tests/utils/permissionMatrix.test.ts``,
run by both profiles' Jest) holds every permission helper to:

* ``role_permissions``: which built-in roles hold each experiment and
  feature-flag action (``ROLE_PERMISSIONS``);
* ``unarchive_experiment_route``: who ``POST /api/v1/experiments/{id}/unarchive``
  admits, read by calling the route for each role, once without and once with
  the superuser flag (#2278);
* ``audit_log_read_roles``: which read other users' audit entries
  (``AUDIT_LOG_READ_ALL_ROLES``);
* ``administer_eligibility_roles``: which may archive exclusion groups and run
  global holdouts (what both ``_require_admin`` functions admit);
* ``override_bandit_weights_roles``: which may set a bandit's weights by hand
  (what ``override_bandit_weights``, ``PUT /api/v1/bandit/{id}/weights``,
  admits; #1957);
* ``analyse_interactions_roles``: which may run the interaction scan and pair
  test (what ``interactions._require_developer`` admits, #1960);
* ``change_experiment_route``: who the experiment change routes admit (what
  ``deps.get_experiment_change_access`` does for each role, once without and
  once with the superuser flag; ``PUT /experiments/{id}/schedule``, which a
  paused experiment's resume time uses, calls it; #2283);
* ``holdout_check_route``: who ``GET /api/v1/holdout/check/{user_id}`` admits
  (what ``global_holdout._require_developer`` does for each role, once without
  and once with the superuser flag; #2276);
* ``experiment_metadata_route``: who ``POST /experiments/{id}/metadata`` admits
  (what ``deps.get_experiment_change_access`` does for each role, once without
  and once with the superuser flag; the notes and learnings on an experiment's
  page use it; #2274);
* ``notification_settings_route``: who ``GET /notifications/admin/preferences``
  and ``GET /notifications/delivery-log`` admit (both check ``role == ADMIN``;
  the superuser flag adds nothing, so a VIEWER superuser is refused and an
  ADMIN who is not a superuser is accepted; #2277);
* ``scheduler_webhook_test_route``: who ``POST /scheduler/notify/test`` admits
  (``deps.get_current_superuser``: the flag and nothing else; #2277);
* ``flag_safety_config_route``: who ``POST /safety/feature-flags/{id}/config``
  admits (the ``current_user`` dependency the route declares, read from the
  route and called for each role, once without and once with the superuser
  flag; the flag page's safety configuration form saves with it);
* ``flag_rollback_route``: who ``POST /safety/feature-flags/{id}/rollback``
  admits (the ``current_user`` dependency the route declares, read from the
  route and called for each role, once without and once with the superuser
  flag; the flag page's Roll back to 0% sends it);
* ``admin_user_edit_route``: who ``PUT`` and ``PATCH /admin/users/{user_id}``
  admit (the ``current_user`` dependency each route declares, read from the
  route and called for each role, once without and once with the superuser
  flag; the Edit user dialog sends both; #2279);
* ``grantable``: the eleven pairs a custom role or direct grant can hold
  (``GRANTABLE``).

This test builds the table again from those and compares it with the file,
so the JSON cannot drift from the backend. After a change on either side,
write it again (from the repository root) with::

    python -m backend.tests.unit.core.test_dashboard_permission_table --write
"""

from __future__ import annotations

import asyncio
import json
import pathlib
import sys
import uuid
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
from fastapi import HTTPException

from backend.app.api import deps
from backend.app.api.v1.endpoints import (
    admin,
    bandit,
    experiments,
    global_holdout,
    interactions,
    mutual_exclusion_groups,
    notifications,
    safety,
)
from backend.app.core.permissions import (
    AUDIT_LOG_READ_ALL_ROLES,
    GRANTABLE,
    ROLE_PERMISSIONS,
    Action,
    ResourceType,
)
from backend.app.models.experiment import ExperimentStatus
from backend.app.models.user import UserRole
from backend.app.schemas.bandit import BanditUpdateRequest

pytestmark = [pytest.mark.unit]

REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]
TABLE = REPO_ROOT / "frontend" / "src" / "tests" / "fixtures" / "permission-table.json"
WRITE_COMMAND = (
    "python -m backend.tests.unit.core.test_dashboard_permission_table --write"
)

#: The resources the dashboard's helpers decide from ROLE_PERMISSIONS.
RESOURCES = (ResourceType.EXPERIMENT, ResourceType.FEATURE_FLAG)
#: The built-in roles, in the dashboard's order (``Role`` in services/api.ts).
ROLE_ORDER = ("ADMIN", "DEVELOPER", "ANALYST", "VIEWER")


def _admitted_by(require_admin) -> List[str]:
    admitted = []
    for name in ROLE_ORDER:
        try:
            require_admin(SimpleNamespace(role=UserRole[name], is_superuser=False))
        except HTTPException as refused:
            assert refused.status_code == 403
        else:
            admitted.append(name)
    return admitted


def _admitted_by_change_access(is_superuser: bool) -> List[str]:
    """The roles ``get_experiment_change_access`` admits, as the route calls it."""
    admitted = []
    experiment = SimpleNamespace(id=uuid.uuid4(), owner_id=uuid.uuid4())
    for name in ROLE_ORDER:
        user = SimpleNamespace(
            id=uuid.uuid4(),
            role=UserRole[name],
            is_superuser=is_superuser,
            is_active=True,
        )
        try:
            deps.get_experiment_change_access(experiment, user)
        except HTTPException as refused:
            assert refused.status_code == 403
        else:
            admitted.append(name)
    return admitted


def _admitted_by_metadata_route(is_superuser: bool) -> List[str]:
    """The roles the metadata route's own check admits, as the route calls it."""
    admitted = []
    experiment = SimpleNamespace(id=uuid.uuid4(), owner_id=uuid.uuid4())
    for name in ROLE_ORDER:
        user = SimpleNamespace(
            id=uuid.uuid4(),
            role=UserRole[name],
            is_superuser=is_superuser,
            is_active=True,
        )
        try:
            deps.get_experiment_change_access(experiment, user)
        except HTTPException as refused:
            assert refused.status_code == 403
        else:
            admitted.append(name)
    return admitted


def _admitted_by_holdout_check(is_superuser: bool) -> List[str]:
    """The roles the holdout check route's own check admits."""
    admitted = []
    for name in ROLE_ORDER:
        user = SimpleNamespace(role=UserRole[name], is_superuser=is_superuser)
        try:
            global_holdout._require_developer(user)
        except HTTPException as refused:
            assert refused.status_code == 403
        else:
            admitted.append(name)
    return admitted


class _ReachedTheDatabase(Exception):
    pass


class _NoDatabase:
    """A session that refuses every use: only a caller the route admits reaches it."""

    def __getattr__(self, name: str):
        raise _ReachedTheDatabase(name)


def _admitted_by_notification_route(call, is_superuser: bool) -> List[str]:
    """The roles a notification route admits: the ones that reach the stand-in session."""
    admitted = []
    for name in ROLE_ORDER:
        user = SimpleNamespace(role=UserRole[name], is_superuser=is_superuser)
        try:
            call(user)
        except HTTPException as refused:
            assert refused.status_code == 403
        except _ReachedTheDatabase:
            admitted.append(name)
    return admitted


def _notification_settings_route(is_superuser: bool) -> List[str]:
    preferences = _admitted_by_notification_route(
        lambda user: notifications.list_all_preferences(
            current_user=user, db=_NoDatabase()
        ),
        is_superuser,
    )
    delivery_log = _admitted_by_notification_route(
        lambda user: notifications.get_delivery_log(
            page=1,
            limit=20,
            event_type=None,
            status=None,
            current_user=user,
            db=_NoDatabase(),
        ),
        is_superuser,
    )
    # The dashboard shows both from one helper; they must admit the same people.
    assert preferences == delivery_log, (preferences, delivery_log)
    return preferences


def _scheduler_webhook_test_route(is_superuser: bool) -> List[str]:
    """The roles ``Depends(get_current_superuser)`` admits."""
    admitted = []
    for name in ROLE_ORDER:
        user = SimpleNamespace(role=UserRole[name], is_superuser=is_superuser)
        try:
            asyncio.run(deps.get_current_superuser(current_user=user))
        except HTTPException as refused:
            assert refused.status_code == 403
        else:
            admitted.append(name)
    return admitted


class _OneDraft:
    """A session whose one experiment is a draft. The unarchive route looks
    it up, decides who may act, then refuses a draft with 400 before any write."""

    def query(self, *_):
        return self

    def filter(self, *_):
        return self

    def first(self):
        return SimpleNamespace(
            id=None, status=ExperimentStatus.DRAFT, start_date=None, end_date=None
        )


def _admitted_by_unarchive(is_superuser: bool) -> List[str]:
    """The roles the unarchive route admits: 403 for a refused caller, 400
    (not archived) for one it admits."""
    admitted = []
    for name in ROLE_ORDER:
        user = SimpleNamespace(role=UserRole[name], is_superuser=is_superuser, id=None)
        try:
            asyncio.run(
                experiments.unarchive_experiment(
                    experiment_id=uuid.uuid4(),
                    db=_OneDraft(),
                    current_user=user,
                    cache_control={},
                )
            )
        except HTTPException as answer:
            assert answer.status_code in (400, 403), answer.status_code
            if answer.status_code == 400:
                assert answer.detail == "Experiment is not archived"
                admitted.append(name)
        else:
            raise AssertionError("the route unarchived a draft")
    return admitted


def _current_user_check(router, path: str, method: str):
    """The dependency the route declares for ``current_user``, read from the route.

    Read from the route rather than named here, so the route moving to another
    dependency moves the table with it.
    """
    routes = [
        route
        for route in router.routes
        if getattr(route, "path", None) == path
        and method in getattr(route, "methods", set())
    ]
    assert len(routes) == 1, (path, method, routes)
    checks = [
        dependency.call
        for dependency in routes[0].dependant.dependencies
        if dependency.name == "current_user"
    ]
    assert len(checks) == 1, (path, method, checks)
    return checks[0]


def _admitted_by_dependency(check, is_superuser: bool) -> List[str]:
    """The roles a ``current_user`` dependency admits, called as FastAPI calls it."""
    admitted = []
    for name in ROLE_ORDER:
        user = SimpleNamespace(
            role=UserRole[name], is_superuser=is_superuser, is_active=True
        )
        try:
            answer = check(current_user=user)
            if asyncio.iscoroutine(answer):
                asyncio.run(answer)
        except HTTPException as refused:
            assert refused.status_code == 403
        else:
            admitted.append(name)
    return admitted


def _flag_safety_config_route(is_superuser: bool) -> List[str]:
    """Who ``POST /safety/feature-flags/{id}/config`` admits."""
    return _admitted_by_dependency(
        _current_user_check(
            safety.router, "/feature-flags/{feature_flag_id}/config", "POST"
        ),
        is_superuser,
    )


def _flag_rollback_route(is_superuser: bool) -> List[str]:
    """Who ``POST /safety/feature-flags/{id}/rollback`` admits."""
    return _admitted_by_dependency(
        _current_user_check(
            safety.router, "/feature-flags/{feature_flag_id}/rollback", "POST"
        ),
        is_superuser,
    )


def _admin_user_edit_route(is_superuser: bool) -> List[str]:
    """Who ``PUT`` and ``PATCH /admin/users/{user_id}`` admit; the dialog sends both."""
    put = _admitted_by_dependency(
        _current_user_check(admin.router, "/users/{user_id}", "PUT"), is_superuser
    )
    patch = _admitted_by_dependency(
        _current_user_check(admin.router, "/users/{user_id}", "PATCH"), is_superuser
    )
    # The dashboard decides both from one helper; they must admit the same people.
    assert put == patch, (put, patch)
    return put


def _admitted_by_override() -> List[str]:
    # The route refuses with 403 before it touches the database, so the roles
    # that reach the stand-in session are the ones it admits.
    admitted = []
    for name in ROLE_ORDER:
        try:
            bandit.override_bandit_weights(
                experiment_id=uuid.uuid4(),
                body=BanditUpdateRequest(weights={"variant": 1.0}),
                db=_NoDatabase(),
                current_user=SimpleNamespace(role=UserRole[name], is_superuser=False),
            )
        except HTTPException as refused:
            assert refused.status_code == 403
        except _ReachedTheDatabase:
            admitted.append(name)
    return admitted


def build_table() -> Dict[str, Any]:
    """The table as the backend says it is now."""
    role_permissions = {
        resource.value: {
            action.value: [
                name
                for name in ROLE_ORDER
                if action in ROLE_PERMISSIONS.get(UserRole[name], {}).get(resource, [])
            ]
            for action in Action
        }
        for resource in RESOURCES
    }
    holdout_admins = _admitted_by(global_holdout._require_admin)
    group_admins = _admitted_by(mutual_exclusion_groups._require_admin)
    assert holdout_admins == group_admins, (holdout_admins, group_admins)
    return {
        "_generated_by": WRITE_COMMAND,
        "roles": list(ROLE_ORDER),
        "role_permissions": role_permissions,
        "unarchive_experiment_route": {
            "role": _admitted_by_unarchive(False),
            "superuser": _admitted_by_unarchive(True),
        },
        "audit_log_read_roles": [
            n for n in ROLE_ORDER if UserRole[n] in AUDIT_LOG_READ_ALL_ROLES
        ],
        "administer_eligibility_roles": holdout_admins,
        "override_bandit_weights_roles": _admitted_by_override(),
        "analyse_interactions_roles": _admitted_by(interactions._require_developer),
        "change_experiment_route": {
            "role": _admitted_by_change_access(False),
            "superuser": _admitted_by_change_access(True),
        },
        "holdout_check_route": {
            "role": _admitted_by_holdout_check(False),
            "superuser": _admitted_by_holdout_check(True),
        },
        "experiment_metadata_route": {
            "role": _admitted_by_metadata_route(False),
            "superuser": _admitted_by_metadata_route(True),
        },
        "notification_settings_route": {
            "role": _notification_settings_route(False),
            "superuser": _notification_settings_route(True),
        },
        "scheduler_webhook_test_route": {
            "role": _scheduler_webhook_test_route(False),
            "superuser": _scheduler_webhook_test_route(True),
        },
        "flag_safety_config_route": {
            "role": _flag_safety_config_route(False),
            "superuser": _flag_safety_config_route(True),
        },
        "flag_rollback_route": {
            "role": _flag_rollback_route(False),
            "superuser": _flag_rollback_route(True),
        },
        "admin_user_edit_route": {
            "role": _admin_user_edit_route(False),
            "superuser": _admin_user_edit_route(True),
        },
        "grantable": [list(pair) for pair in sorted(GRANTABLE)],
    }


def render(table: Dict[str, Any]) -> str:
    return json.dumps(table, indent=2) + "\n"


def test_the_committed_table_is_the_servers():
    committed = json.loads(TABLE.read_text("utf-8"))
    assert committed == build_table(), (
        f"{TABLE.relative_to(REPO_ROOT)} differs from the backend; "
        f"write it again with: {WRITE_COMMAND}"
    )


def test_the_table_is_not_empty():
    # A table built from an empty source would compare equal to an empty file.
    table = build_table()
    assert len(table["grantable"]) == 11
    assert table["roles"] == ["ADMIN", "DEVELOPER", "ANALYST", "VIEWER"]
    assert table["role_permissions"]["experiment"]["create"] == ["ADMIN", "DEVELOPER"]
    assert table["role_permissions"]["feature_flag"]["update"] == ["ADMIN", "DEVELOPER"]
    assert table["unarchive_experiment_route"] == {
        "role": ["ADMIN", "DEVELOPER"],
        "superuser": ["ADMIN", "DEVELOPER", "ANALYST", "VIEWER"],
    }
    assert table["audit_log_read_roles"] == ["ADMIN", "ANALYST"]
    assert table["administer_eligibility_roles"] == ["ADMIN"]
    assert table["override_bandit_weights_roles"] == ["ADMIN"]
    assert table["analyse_interactions_roles"] == ["ADMIN", "DEVELOPER", "ANALYST"]
    assert table["change_experiment_route"] == {
        "role": ["ADMIN", "DEVELOPER"],
        "superuser": ["ADMIN", "DEVELOPER", "ANALYST", "VIEWER"],
    }
    assert table["holdout_check_route"] == {
        "role": ["ADMIN", "DEVELOPER"],
        "superuser": ["ADMIN", "DEVELOPER", "ANALYST", "VIEWER"],
    }
    assert table["experiment_metadata_route"] == {
        "role": ["ADMIN", "DEVELOPER"],
        "superuser": ["ADMIN", "DEVELOPER", "ANALYST", "VIEWER"],
    }
    # Measured: the VIEWER superuser is refused, the ADMIN who is not a superuser is not.
    assert table["notification_settings_route"] == {
        "role": ["ADMIN"],
        "superuser": ["ADMIN"],
    }
    assert table["scheduler_webhook_test_route"] == {
        "role": [],
        "superuser": ["ADMIN", "DEVELOPER", "ANALYST", "VIEWER"],
    }
    assert table["flag_safety_config_route"] == {
        "role": [],
        "superuser": ["ADMIN", "DEVELOPER", "ANALYST", "VIEWER"],
    }
    # The rollback the flag page's Roll back to 0% sends: the flag and no role.
    assert table["flag_rollback_route"] == {
        "role": [],
        "superuser": ["ADMIN", "DEVELOPER", "ANALYST", "VIEWER"],
    }
    # The superuser flag and no role: an ADMIN who is not a superuser is refused.
    assert table["admin_user_edit_route"] == {
        "role": [],
        "superuser": ["ADMIN", "DEVELOPER", "ANALYST", "VIEWER"],
    }


def test_a_changed_role_list_is_a_difference():
    # The positive control: the comparison above sees a single role moved.
    table = build_table()
    changed = json.loads(render(table))
    changed["role_permissions"]["experiment"]["create"].append("ANALYST")
    assert changed != table


if __name__ == "__main__":  # pragma: no cover - the writer
    if sys.argv[1:] != ["--write"]:
        sys.exit(f"usage: {WRITE_COMMAND}")
    TABLE.write_text(render(build_table()), "utf-8")
    print(f"wrote {TABLE.relative_to(REPO_ROOT)}")
