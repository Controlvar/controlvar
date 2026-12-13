"""Every delete statement and call in the optional modules is classified.

The twin of the delete-site inventory in
``backend/tests/unit/api/test_documented_limits.py``, over
``modules/backend/app``. It uses the same scan and the same comparison, so a
site is the same thing: a delete statement or call, SQL text that deletes, an
ORM collection change that can delete an event or an assignment, or SQL text
the scan cannot read. ``MODULE_DELETE_SITES`` names each function that holds
one, with its number of sites, grouped by what they delete.

The comparison is exact: a new site, one that moved or one that is gone fails
here until it is classified, and so does a scan that did not read every
top-level directory of ``modules/backend/app``. One site deletes rows by age:
the SAML sign-in's own requests, an hour after they expire. Nothing else in the
modules does, so nothing deletes the PHI access records the HIPAA module keeps
for six years.
"""

from __future__ import annotations

import pytest

from backend.tests.unit.api.test_documented_limits import (
    BY_AGE,
    BY_ID,
    ROOT,
    UNREAD_SQL,
    delete_site_problems,
)

pytestmark = [pytest.mark.unit, pytest.mark.regression]

APP = ROOT / "modules" / "backend" / "app"

#: Every function in modules/backend/app that holds a delete site, with its
#: number of sites, grouped by what they delete.
MODULE_DELETE_SITES = {
    # The sign-in's own requests (SSOSAMLRequest), deleted when the next one is
    # recorded, once they expired more than an hour ago.
    BY_AGE: {
        "modules/backend/app/services/sso_service.py::record_saml_request": 1,
    },
    BY_ID: {
        "modules/backend/app/api/v1/endpoints/integrations.py::delete_integration": 1,
        "modules/backend/app/api/v1/endpoints/warehouse_analysis.py::delete_connection": 1,
        "modules/backend/app/api/v1/endpoints/warehouse_analysis.py::delete_source": 1,
        "modules/backend/app/services/rbac_service.py::RBACService.delete_custom_role": 1,
        "modules/backend/app/services/rbac_service.py::RBACService.revoke_direct_permission": 1,
        "modules/backend/app/services/rbac_service.py::RBACService.revoke_role": 1,
        "modules/backend/app/services/sso_service.py::delete_sso_config": 1,
        "modules/backend/app/services/workspace_service.py::WorkspaceService.delete_workspace": 1,
        "modules/backend/app/services/workspace_service.py::WorkspaceService.remove_member": 1,
    },
    # An index predicate built at run time.
    UNREAD_SQL: {
        "modules/backend/app/models/warehouse_analysis_run.py::WarehouseAnalysisRun.__table_args__": 1,
    },
}


def test_every_module_delete_statement_and_call_is_in_the_inventory():
    problems = delete_site_problems([APP], MODULE_DELETE_SITES)
    assert not problems, "\n".join(problems)


def test_the_modules_delete_by_age_only_the_saml_sign_in_requests():
    """The inventory's rows older than a cut-off: one site, the SAML sign-in's
    requests. Checked against the scan first, so that a stale inventory cannot
    pass."""
    problems = delete_site_problems([APP], MODULE_DELETE_SITES)
    assert not problems, "\n".join(problems)
    assert MODULE_DELETE_SITES[BY_AGE] == {
        "modules/backend/app/services/sso_service.py::record_saml_request": 1
    }
