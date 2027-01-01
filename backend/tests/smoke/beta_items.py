"""Which item each beta operation of the API belongs to.

Not a test module (pytest does not collect it).
``test_openapi_snapshot.py::test_every_beta_operation_belongs_to_one_item``
holds ``BETA_ITEMS`` equal to the operations the full snapshot marks
``x-stability: beta``. An item leaves beta as a whole, so its operations are
listed together.

* A new beta operation: add it to its item here, or add an item.
* A promoted operation: take it out, in the pull request that deletes the
  route's ``x-stability`` line.
* A removed route: take it out, in the pull request that removes it.

Module operations are listed too, in a core build as well: both snapshots are
checked in there. Nothing here imports the application.
"""

from __future__ import annotations

from typing import Dict, FrozenSet, Tuple

#: Item name -> its ``(METHOD, path)`` operations.
BETA_ITEMS: Dict[str, FrozenSet[Tuple[str, str]]] = {
    "Administrator edits a user": frozenset(
        {
            ("PATCH", "/api/v1/admin/users/{user_id}"),
        }
    ),
    "Alert hooks": frozenset(
        {
            ("GET", "/api/v1/safety/alert-hooks"),
            ("POST", "/api/v1/safety/alert-hooks"),
            ("DELETE", "/api/v1/safety/alert-hooks/{hook_id}"),
            ("GET", "/api/v1/safety/alert-hooks/{hook_id}"),
            ("PATCH", "/api/v1/safety/alert-hooks/{hook_id}"),
        }
    ),
    "Approvals": frozenset(
        {
            ("GET", "/api/v1/approval-requests"),
            ("GET", "/api/v1/approval-requests/{request_id}"),
            ("POST", "/api/v1/approval-requests/{request_id}/approve"),
            ("POST", "/api/v1/approval-requests/{request_id}/cancel"),
            ("POST", "/api/v1/approval-requests/{request_id}/reject"),
            ("PUT", "/api/v1/environments/{environment}"),
        }
    ),
    "Audit log download": frozenset(
        {
            ("GET", "/api/v1/audit-logs/export"),
        }
    ),
    "Balanced split within groups": frozenset(
        {
            ("GET", "/api/v1/results/{experiment_id}/balanced-groups"),
        }
    ),
    "Bandit weight history": frozenset(
        {
            ("GET", "/api/v1/bandit/{experiment_id}/history"),
        }
    ),
    "Batch assignment": frozenset(
        {
            ("POST", "/api/v1/tracking/assign/batch"),
        }
    ),
    "Cognito sign-in": frozenset(
        {
            ("POST", "/api/v1/auth/cognito/exchange"),
            ("GET", "/api/v1/auth/config"),
        }
    ),
    "CUPED": frozenset(
        {
            ("GET", "/api/v1/results/{experiment_id}/cuped"),
        }
    ),
    "Decision criteria and recorded decisions": frozenset(
        {
            ("GET", "/api/v1/experiments/decision-defaults"),
            ("POST", "/api/v1/experiments/{experiment_id}/decision"),
        }
    ),
    "Erasing one app user's data": frozenset(
        {
            ("POST", "/api/v1/admin/app-users/erase"),
        }
    ),
    "Flag environments": frozenset(
        {
            ("GET", "/api/v1/environments"),
            ("GET", "/api/v1/environments/{environment}/feature-flag-settings"),
            ("GET", "/api/v1/feature-flags/{flag_id}/environments"),
            ("GET", "/api/v1/feature-flags/{flag_id}/environments/{environment}"),
            ("PUT", "/api/v1/feature-flags/{flag_id}/environments/{environment}"),
            ("POST", "/api/v1/feature-flags/{flag_id}/environments/{target}/promote"),
        }
    ),
    "Flag prerequisites": frozenset(
        {
            ("GET", "/api/v1/feature-flags/{flag_id}/prerequisites"),
            ("PUT", "/api/v1/feature-flags/{flag_id}/prerequisites"),
        }
    ),
    "Flag relay": frozenset(
        {
            ("GET", "/api/v1/sdk/relay/keys"),
        }
    ),
    "Holdout results": frozenset(
        {
            ("GET", "/api/v1/holdout/{holdout_id}/results"),
        }
    ),
    "ID-list segment members": frozenset(
        {
            ("POST", "/api/v1/segments/{segment_id}/members"),
            ("POST", "/api/v1/segments/{segment_id}/members/remove"),
        }
    ),
    "Interaction pair test": frozenset(
        {
            ("GET", "/api/v1/interactions/{exp_a_id}/{exp_b_id}"),
        }
    ),
    "Linking a visitor's ids": frozenset(
        {
            ("POST", "/api/v1/tracking/alias"),
        }
    ),
    "Local evaluation": frozenset(
        {
            ("GET", "/api/v1/sdk/ruleset"),
            ("POST", "/api/v1/tracking/evaluations"),
        }
    ),
    "Metric library": frozenset(
        {
            ("GET", "/api/v1/metric-library"),
            ("POST", "/api/v1/metric-library"),
            ("GET", "/api/v1/metric-library/uses"),
            ("GET", "/api/v1/metric-library/{id}"),
            ("PATCH", "/api/v1/metric-library/{id}"),
        }
    ),
    "Moving flags in and out": frozenset(
        {
            ("GET", "/api/v1/export/flags"),
            ("POST", "/api/v1/feature-flags/import"),
        }
    ),
    "Results for one saved segment": frozenset(
        {
            ("GET", "/api/v1/results/{experiment_id}/segments/{segment_id}"),
        }
    ),
    # Only a SAML sign-in uses this route. The two routes it shares with OpenID
    # Connect are in "Single sign-on from the dashboard".
    "SAML sign-in from the dashboard": frozenset(
        {
            ("POST", "/api/v1/auth/sso/saml/{config_id}/acs"),
        }
    ),
    "Single sign-on from the dashboard": frozenset(
        {
            ("POST", "/api/v1/auth/sso/exchange"),
            ("GET", "/api/v1/auth/sso/login"),
        }
    ),
    "Split URL experiments": frozenset(
        {
            ("POST", "/api/v1/tracking/split-url/assign"),
            ("GET", "/api/v1/tracking/split-url/routes"),
        }
    ),
    "Unarchiving a flag": frozenset(
        {
            ("POST", "/api/v1/feature-flags/{flag_id}/unarchive"),
        }
    ),
    "Unarchiving an experiment": frozenset(
        {
            ("POST", "/api/v1/experiments/{experiment_id}/unarchive"),
        }
    ),
    "Visual experiments": frozenset(
        {
            ("GET", "/api/v1/experiments/visual/page-origins"),
            ("POST", "/api/v1/experiments/{experiment_id}/visual/editor-tickets"),
            ("DELETE", "/api/v1/experiments/{experiment_id}/visual/preview-links"),
            ("POST", "/api/v1/experiments/{experiment_id}/visual/preview-links"),
            ("POST", "/api/v1/tracking/visual"),
            ("POST", "/api/v1/tracking/visual/preview"),
            ("POST", "/api/v1/visual-editor/sessions"),
            ("DELETE", "/api/v1/visual-editor/sessions/current"),
            ("GET", "/api/v1/visual-editor/sessions/current"),
            ("GET", "/api/v1/visual-editor/sessions/current/exclusion-groups"),
            ("PATCH", "/api/v1/visual-editor/sessions/current/experiment"),
            ("GET", "/api/v1/visual-editor/sessions/current/segments"),
            (
                "PUT",
                "/api/v1/visual-editor/sessions/current/variants/{variant_id}/changes",
            ),
            ("POST", "/api/v1/visual-editor/tickets/claim"),
        }
    ),
    "Warehouse analysis": frozenset(
        {
            ("GET", "/api/v1/warehouse/analysis/connections"),
            ("POST", "/api/v1/warehouse/analysis/connections"),
            ("POST", "/api/v1/warehouse/analysis/connections/test"),
            ("DELETE", "/api/v1/warehouse/analysis/connections/{connection_id}"),
            ("GET", "/api/v1/warehouse/analysis/connections/{connection_id}"),
            ("PUT", "/api/v1/warehouse/analysis/connections/{connection_id}"),
            (
                "POST",
                "/api/v1/warehouse/analysis/connections/{connection_id}/regenerate-key",
            ),
            ("POST", "/api/v1/warehouse/analysis/connections/{connection_id}/test"),
            ("GET", "/api/v1/warehouse/analysis/connectors"),
            ("GET", "/api/v1/warehouse/analysis/experiments/{experiment_id}/runs"),
            ("POST", "/api/v1/warehouse/analysis/experiments/{experiment_id}/runs"),
            ("GET", "/api/v1/warehouse/analysis/runs/{run_id}"),
            ("GET", "/api/v1/warehouse/analysis/sources"),
            ("POST", "/api/v1/warehouse/analysis/sources"),
            ("DELETE", "/api/v1/warehouse/analysis/sources/{source_id}"),
            ("GET", "/api/v1/warehouse/analysis/sources/{source_id}"),
            ("PUT", "/api/v1/warehouse/analysis/sources/{source_id}"),
            ("POST", "/api/v1/warehouse/analysis/sources/{source_id}/preview"),
            ("POST", "/api/v1/warehouse/analysis/sources/{source_id}/validate"),
        }
    ),
}
