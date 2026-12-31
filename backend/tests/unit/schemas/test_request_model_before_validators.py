"""Every ``mode="before"`` field validator of a request body model survives a
value of the wrong type (#957).

A ``before`` validator sees the raw value before pydantic checks its type. One
that compares or iterates it (``1 <= v``, ``for s in v``) raises ``TypeError``
for a value of another type, and pydantic does not turn a ``TypeError`` into a
422, so the request answered 500. Five fields did: ``holdout_percentage`` and
``traffic_allocation`` on create and update, and an API key's ``scopes``.

This walks every request body model the application serves, nested models
included, takes each field a ``before`` validator covers, and validates
``{field: probe}`` for each of ``{}``, ``[]``, ``false`` and ``null``: anything
raised but a ``ValidationError`` fails, naming the model, the field and the
probe.

Routes are read through ``effective_route_contexts`` (FastAPI keeps
``include_router`` lazy: ``app.routes`` alone shows no body), and the counts are
pinned per profile, so a walk that sees fewer models fails instead of passing on
fewer. A new ``before`` validator changes the count: it is probed like the
others, and the number is bumped. The profile is decided as the application
decides it: whether ``modules`` imports.
"""

from __future__ import annotations

import importlib.util
import typing
from typing import Iterator, List, Set, Tuple, Type

import pytest
from fastapi.routing import APIRoute
from pydantic import BaseModel, ValidationError

from backend.app.main import app

pytestmark = [pytest.mark.unit]

#: Request body models reachable from the routes, per profile. #1545 added 11
#: to both: /start's body, VisualConfig with its page and two goal kinds, and
#: VisualChanges with its five change operations. #826 added 2 to the full
#: profile: the Redshift create and update bodies. #1545's delivery routes
#: added 3 more to both: the bodies of /tracking/visual (VisualTrackingRequest),
#: /tracking/visual/preview (VisualPreviewRequest) and a preview link's create
#: (PreviewLinkCreate). #1812 added 3 to both: the bodies of /auth/mfa/verify
#: (MfaVerifyRequest), /users/me/2fa/confirm and /recovery-codes
#: (TwoFactorCodeRequest) and /users/me/2fa/disable (TwoFactorDisableRequest);
#: its required roles 2 more to both: /auth/mfa/enroll (MfaEnrolRequest) and
#: /auth/mfa/enroll/confirm (MfaEnrolConfirmRequest). Then 1 more to both: the
#: current password at /users/me/2fa/enroll (TwoFactorEnrolRequest). #1545's
#: visual editor sign-in added 2 to both: the bodies of
#: /visual-editor/tickets/claim (TicketClaim) and /visual-editor/sessions
#: (ClaimExchange). #537 removed 3 from both with the wizard routes:
#: WizardDraftCreate, WizardStepUpdate and WizardValidationRequest. #2042
#: added 1 to both: /admin/app-users/erase (AppUserEraseRequest). #449 added
#: 1 to both: the body of /tracking/alias (AliasRequest). #2011 added 2 to
#: both: the bodies of a flag's environment PUT (FlagEnvironmentUpdate) and
#: promotion (FlagPromotion). #1545's visual editor design save added 2 to
#: both: its body (EditorDesignChange) and a variant's share in it
#: (EditorSplitShare). #2013 added 2 to both: the bodies of an approval
#: request's approve (ApprovalDecision) and reject (RejectionDecision).
#: #2014 added 2 to both: the body of a flag's prerequisites PUT
#: (FlagPrerequisitesUpdate) and its entry (Prerequisite).
#: #2218 added 1 to both: a metric's guardrail (GuardrailSettings), then 1
#: more to both: a rollout schedule's guardrail (RolloutGuardrailSettings).
#: #2013 then added 1 more to both: an environment's approval setting
#: (FlagEnvironmentPolicyUpdate).
#: #2217 added 3 to both: the alert hook receiver's body
#: (AlertHookAlert) and a hook's create and update (AlertHookCreate,
#: AlertHookUpdate).
#: #2213 added 2 to both: the metric library's create and change bodies
#: (LibraryMetricCreate, LibraryMetricUpdate).
#: #2598 added 2 to both: an experiment's decision criteria
#: (DecisionCriteria) and their target effect (TargetEffect), then 1 more to
#: both: a decision to record (DecisionRecordRequest).
#: #1605 added 3 to the full profile: the Databricks create, update and
#: test-before-save bodies.
#: #2599 added 2 to both: a ratio metric's definition (RatioDefinition) and
#: each of its sides (RatioSide), then 1 more to both: a funnel's
#: (FunnelDefinition).
CORE_MODEL_COUNT = 122
FULL_MODEL_COUNT = 169

#: ``(model, field)`` pairs that a ``mode="before"`` field validator covers.
#: #2011 added 2: FlagEnvironmentUpdate's is_active and rollout_percentage.
#: #2163 added 5: targeting_rules and tags on FeatureFlagCreate and
#: FeatureFlagUpdate, and FlagEnvironmentUpdate's targeting_rules. #2180 added
#: 18: name, description, hypothesis, targeting_rules and tags on
#: ExperimentCreate (5) and ExperimentUpdate (4: its name had one), a
#: variant's name, description and configuration (3), a metric's name,
#: description, event_name, aggregation_method and event_value_path (5), and
#: APIKeyCreate's description (1: its name and scopes had one, as had
#: FeatureFlagSafetyConfigUpdate's metrics), then 3 more: SplitUrlConfig's
#: cookie_name and canonical_url and VarianceReductionConfig's
#: covariate_metric_id. #2181 added 26 to both: name and description on
#: GlobalHoldoutCreate, GlobalHoldoutUpdate, MutualExclusionGroupCreate and
#: MutualExclusionGroupUpdate (8); username and full_name on UserCreate and
#: UserUpdate (4); NotificationPreferenceUpdate's slack_channel and
#: email_override (2); description on FeatureFlagCreate and FeatureFlagUpdate
#: (2: their name had one); name, description and config_data on
#: RolloutScheduleCreate (3), and name, description and trigger_configuration
#: on RolloutStageCreate (3); description and config_data on
#: RolloutScheduleUpdate, and description and trigger_configuration on
#: RolloutStageUpdate (4: their name had one). And 6 more to the full profile:
#: name and description on CreateWorkspaceRequest and UpdateWorkspaceRequest
#: (4), and description on CustomRoleCreate and CustomRoleUpdate (2). #2013
#: added 2 to both: the comment on ApprovalDecision and RejectionDecision,
#: then 2 more: FlagEnvironmentPolicyUpdate's requires_approval and
#: approver_role.
#: #2218 added 3 to both: GuardrailSettings' max_harm_percent, action and
#: min_users; then 7 more to both: RolloutGuardrailSettings' name,
#: event_name, metric_type, max_harm_percent, action and min_users (6), and
#: RolloutScheduleUpdate's guardrails (1).
#: #2217 added 11 to both: an alert's status, alert_id and title (3), a hook's
#: name and environment on create (2), and on update its name, flag_keys,
#: tags, rollback_percentage, is_active and environment (6).
#: #2213 added 6 to both: name, description and event_name on
#: LibraryMetricCreate and LibraryMetricUpdate.
#: #1932 added 2 to both: coverage_percentage on ExperimentCreate and
#: ExperimentUpdate (the update's also refuses null).
#: #1605 added 3 to the full profile: workspace_host on the Databricks create,
#: update and test-before-save bodies.
#: #2599 added 1 to both: a ratio side's event_name (RatioSide), then 1 more
#: to both: a funnel's steps (FunnelDefinition).
CORE_BEFORE_COUNT = 137
FULL_BEFORE_COUNT = 147

PROBES = ({}, [], False, None)


def _full_profile() -> bool:
    return importlib.util.find_spec("modules") is not None


def _contexts() -> Iterator[object]:
    for route in app.routes:
        contexts = getattr(route, "effective_route_contexts", None)
        if contexts is None:
            if not isinstance(route, APIRoute):
                continue
            contexts = (route,)
        yield from contexts() if callable(contexts) else contexts


def _models_in(annotation, seen: Set[type]) -> List[Type[BaseModel]]:
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        if annotation in seen:
            return []
        seen.add(annotation)
        found = [annotation]
        for field in annotation.model_fields.values():
            found.extend(_models_in(field.annotation, seen))
        return found
    found = []
    for argument in typing.get_args(annotation):
        found.extend(_models_in(argument, seen))
    return found


def _request_models() -> List[Type[BaseModel]]:
    seen: Set[type] = set()
    models: List[Type[BaseModel]] = []
    for ctx in _contexts():
        body_field = getattr(ctx, "body_field", None)
        if body_field is not None:
            models.extend(_models_in(body_field.field_info.annotation, seen))
    return models


def _before_fields(models) -> List[Tuple[Type[BaseModel], str]]:
    pairs = []
    for model in models:
        validators = model.__pydantic_decorators__.field_validators.values()
        for validator in validators:
            if validator.info.mode != "before":
                continue
            fields = validator.info.fields
            if "*" in fields:
                fields = tuple(model.model_fields)
            for field in fields:
                if field in model.model_fields:
                    pairs.append((model, field))
    return sorted(set(pairs), key=lambda p: (p[0].__module__, p[0].__name__, p[1]))


MODELS = _request_models()
BEFORE = _before_fields(MODELS)


def _named(pairs) -> List[str]:
    return [f"{model.__module__}.{model.__name__}.{field}" for model, field in pairs]


def test_the_request_models_are_counted_per_profile():
    expected = FULL_MODEL_COUNT if _full_profile() else CORE_MODEL_COUNT
    assert len(MODELS) == expected, (
        f"{len(MODELS)} request body models reachable from the routes, "
        f"{expected} expected"
    )


def test_the_before_validated_fields_are_counted_per_profile():
    expected = FULL_BEFORE_COUNT if _full_profile() else CORE_BEFORE_COUNT
    assert len(BEFORE) == expected, (
        f"{len(BEFORE)} (model, field) pairs with a mode='before' validator, "
        f"{expected} expected: a new one is probed below like the others; bump "
        "the count. Found: " + ", ".join(_named(BEFORE))
    )


def test_no_before_validator_raises_anything_but_a_validation_error():
    crashes = []
    for model, field in BEFORE:
        for probe in PROBES:
            try:
                model.model_validate({field: probe})
            except ValidationError:
                pass
            except Exception as exc:  # the defect: this would answer 500
                crashes.append(
                    f"{model.__module__}.{model.__name__}.{field} = {probe!r}: "
                    f"{type(exc).__name__}"
                )
    assert crashes == []
