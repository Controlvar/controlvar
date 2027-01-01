# Feature flag management service
# backend/app/services/feature_flag_service.py
import enum
import json
import logging
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple, Union
from uuid import UUID, uuid4

from pydantic_core import PydanticCustomError
from sqlalchemy import delete, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from backend.app.core.flag_environments import PRODUCTION, FlagInEnvironment
from backend.app.core.flag_prerequisites import (
    ON,
    PrerequisiteGraph,
    evaluation_problem,
    requirement_met,
)
from backend.app.core.flag_values import (
    BOOLEAN,
    SERVING_FIELDS,
    VALUE_FIELDS,
    VALUE_TYPE_READ_ONLY,
    flag_value_type,
    percent_bucket,
    serve,
    serving_errors,
    stored_values,
    values_equal_refusal,
    write_errors,
)
from backend.app.core.pattern_match import PatternUnevaluable, report_unevaluable
from backend.app.core.rules_engine import (
    SegmentMembershipUnavailable,
    TimeWindowUnreadable,
)
from backend.app.core.targeting_adapter import (
    expand_context,
    match_targeting_rule,
    normalise_targeting_rules,
    report_unreadable_rules,
    segment_ids_in,
)
from backend.app.models.feature_flag import (
    FLAG_VALUES_CHECK,
    ArchivedFlagError,
    FeatureFlag,
    FeatureFlagStatus,
    flag_status_name,
)
from backend.app.models.metrics.metric import (
    REPORT_ENVIRONMENT,
    AggregatedMetric,
    ErrorLog,
    RawMetric,
)
from backend.app.schemas.feature_flag import (
    LIST_ITEM_FIELDS,
    READ_ONLY_FIELDS,
    FeatureFlagCreate,
    FeatureFlagRead,
    FeatureFlagUpdate,
    flag_to_read,
)
from backend.app.schemas.metrics import ErrorLogCreate
from backend.app.services.flag_environment_reads import (
    flags_on_in,
    prerequisite_graph,
    prerequisites_of,
)
from backend.app.services.metrics_service import MetricsService
from backend.app.services.segment_membership import (
    SegmentMemberships,
    log_unavailable,
    resolve_segment_memberships,
    with_memberships,
)

logger = logging.getLogger(__name__)

# Reasons reported by ``evaluate_flag_detailed``:
#   targeting_rule - a targeting rule matched; its rollout % decided
#   rollout        - no rule matched (or none defined); the global rollout % decided
#   inactive       - the flag is not ACTIVE
#   prerequisite   - the flag is ACTIVE, and a flag it requires (#2014) is not
#                    on for this user, or does not serve the value required
#   error          - evaluation raised, or a pattern condition could not be
#                    evaluated, or the flag's prerequisites cannot be followed;
#                    the flag defaulted to off
REASON_TARGETING_RULE = "targeting_rule"
REASON_ROLLOUT = "rollout"
REASON_INACTIVE = "inactive"
REASON_PREREQUISITE = "prerequisite"
REASON_ERROR = "error"


class PrerequisitesUnreadable(Exception):
    """A flag's prerequisites cannot be followed: a cycle, a chain or a reach
    past the limits, which only a direct database write leaves. The flag
    answers ``error``, one WARNING names it, and no error-log row is
    written."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


def _environment_of(flag: Any) -> str:
    return flag.environment if isinstance(flag, FlagInEnvironment) else PRODUCTION


# The operators a legacy (list-shaped) ``context`` condition understands. A
# tuple, not a set: a stored operator can be any JSON value, a list among them.
_LEGACY_OPERATORS = ("eq", "ne", "gt", "lt", "contains", "in")

#: ``update_feature_flag``'s ``split`` when the caller passes none: the stored
#: split is kept. Not ``None``, which clears it.
KEEP_SPLIT: Any = object()

#: The flag's JSON columns an update writes. Each is stored whenever its JSON
#: changes, including a change Python's ``==`` does not see (``true`` for
#: ``1``, ``1.0`` for ``1``), which the session would otherwise leave unwritten.
JSON_FIELDS = ("targeting_rules", "on_value", "off_value", "split", "tags")


def _json_text(value: Any) -> str:
    """*value* as JSON text with sorted keys: two values with the same text
    are stored the same."""
    return json.dumps(value, sort_keys=True, default=str)


def _store_changed_json(flag: FeatureFlag, before: Dict[str, str]) -> None:
    """Mark each of :data:`JSON_FIELDS` whose JSON text differs from *before*
    as changed, so the update writes it even when ``==`` says it is equal."""
    for field, text in before.items():
        if _json_text(getattr(flag, field, None)) != text:
            flag_modified(flag, field)


class FlagStatusReadOnly(Exception):
    """A request's ``status`` differs from the flag's status.

    ``status`` is read-only (#94): a GET body may send it back, so it is
    accepted when it equals the stored status (on create, the status
    ``is_active`` gives the new flag), compared case-insensitively, and never
    written.  Any other value is refused rather than ignored -- ignoring it was
    the silent no-op #94 reported.  Not a ``ValueError``: the routes answer a
    ``ValueError`` with its text, and this one has a fixed 422.
    """


class FlagValuesRefused(Exception):
    """An update's ``value_type`` or values do not fit the stored flag (#1497).

    ``errors`` holds ``(field, PydanticCustomError)`` pairs; the route answers
    them as a 422 at ``["body", <field>]``, the shape of every request
    validation error.  Raised before anything is written.  Not a
    ``ValueError``, for the reason :class:`FlagStatusReadOnly` gives.
    """

    def __init__(self, errors: List[Tuple[str, PydanticCustomError]]) -> None:
        super().__init__("flag values refused")
        self.errors = errors


def _check_sent_values(
    flag_data: FeatureFlagUpdate, flag: FeatureFlag, split: Any = KEEP_SPLIT
) -> None:
    """Raise :class:`FlagValuesRefused` when an update's values do not fit.

    ``value_type`` is read-only: sent, it must equal the stored type, compared
    exactly. Each sent value is checked against the stored type, and the pair
    as it will be stored (each value as sent, otherwise as stored) must differ
    (EMF-5). The update route reads *flag* and locks the row when
    a value is sent, so the stored pair is the committed one and a concurrent
    update of the same flag waits for this one. A check violation that still
    reaches the commit -- a writer that does not take that lock -- is answered
    as the same 422 by :meth:`FeatureFlagService.update_feature_flag`.
    A boolean flag accepts ``on_value: true`` and ``off_value: false`` -- its
    GET body sent back -- and stores neither.

    A sent ``split`` and sent ``targeting_rules`` are checked by
    ``flag_values.serving_errors`` against the stored type and the stored split
    and rules; their places are tuples (``("split", 2, "weight")``). The update
    route locks the row when either is sent, as for a value, and the
    environment routes always do. *split* is
    the split the update writes beside the request (``update_feature_flag``'s
    ``split``): the environment PUT and a promotion into production pass it,
    and their route checks it first, with the same function
    (``flag_environments._refuse_what_cannot_be_served``). Sent rules are
    counted with that split, not the one it replaces.
    """
    fields_set = flag_data.model_fields_set
    stored_type = flag_value_type(flag)
    if "value_type" in fields_set and flag_data.value_type != stored_type:
        raise FlagValuesRefused(
            [("value_type", PydanticCustomError("read_only", VALUE_TYPE_READ_ONLY))]
        )
    sent = {
        field: getattr(flag_data, field)
        for field in VALUE_FIELDS
        if field in fields_set
    }
    errors = []
    if sent:
        errors += write_errors(
            stored_type,
            sent,
            {"on_value": flag.on_value, "off_value": flag.off_value},
        )
    serving = {
        field: getattr(flag_data, field)
        for field in SERVING_FIELDS
        if field in fields_set
    }
    if serving:
        stored = {field: getattr(flag, field, None) for field in SERVING_FIELDS}
        if split is not KEEP_SPLIT:
            stored["split"] = split
        errors += serving_errors(stored_type, serving, stored)
    if errors:
        raise FlagValuesRefused(errors)


#: PostgreSQL's SQLSTATE for a CHECK constraint violation.
_CHECK_VIOLATION = "23514"


def _violates_flag_values_check(exc: IntegrityError) -> bool:
    """Whether *exc* is ``check_flag_values`` refusing a row, by SQLSTATE and
    constraint name, never by parsing the message."""
    orig = getattr(exc, "orig", None)
    code = getattr(orig, "pgcode", None) or getattr(orig, "sqlstate", None)
    constraint = getattr(getattr(orig, "diag", None), "constraint_name", None)
    return code == _CHECK_VIOLATION and constraint == FLAG_VALUES_CHECK


def _status_value(status: Any) -> str:
    """``FeatureFlagStatus`` or its string value, as the upper-case string."""
    return str(getattr(status, "value", status))


def _check_sent_status(
    flag_data: Union[FeatureFlagCreate, FeatureFlagUpdate], expected: Any
) -> None:
    """Raise :class:`FlagStatusReadOnly` when a sent ``status`` is not *expected*."""
    if "status" not in flag_data.model_fields_set:
        return
    sent = flag_data.status
    if not (isinstance(sent, str) and sent.upper() == _status_value(expected)):
        raise FlagStatusReadOnly()


class FlagVerb(enum.Enum):
    """What a request asks of a flag's status (#631)."""

    ON = "on"
    OFF = "off"
    ARCHIVE = "archive"
    UNARCHIVE = "unarchive"


def transition(current: Any, verb: FlagVerb) -> FeatureFlagStatus:
    """The status a flag in *current* moves to for *verb* (#631).

    The one rule every route that changes a flag's status follows:

    * ON: ACTIVE, except that an ARCHIVED flag is refused with
      :class:`ArchivedFlagError` -- it has to be unarchived first;
    * OFF: INACTIVE, except that an ARCHIVED flag stays ARCHIVED (off is
      already what an archived flag serves, so this succeeds and changes
      nothing);
    * ARCHIVE: ARCHIVED, from any status;
    * UNARCHIVE: an ARCHIVED flag becomes INACTIVE; any other flag keeps its
      status.

    *current* may be the enum or its string value. Nothing is written here, so
    a caller can refuse before it changes anything.
    """
    stored = FeatureFlagStatus(flag_status_name(current))
    archived = stored is FeatureFlagStatus.ARCHIVED
    if verb is FlagVerb.ON:
        if archived:
            raise ArchivedFlagError()
        return FeatureFlagStatus.ACTIVE
    if verb is FlagVerb.OFF:
        return stored if archived else FeatureFlagStatus.INACTIVE
    if verb is FlagVerb.ARCHIVE:
        return FeatureFlagStatus.ARCHIVED
    if verb is FlagVerb.UNARCHIVE:
        return FeatureFlagStatus.INACTIVE if archived else stored
    raise ValueError(f"unknown verb {verb!r}")  # pragma: no cover


class FeatureFlagService:
    """
    Service for managing feature flags in the platform.

    This service handles:
    - Creating and updating feature flags
    - Evaluating feature flags for users
    - Managing targeting rules and rollout percentages
    """

    def __init__(self, db: Session):
        """Initialize with a database session."""
        self.db = db

    def _commit(
        self, flag: FeatureFlag, record: Optional[Callable[[FeatureFlag], None]]
    ) -> None:
        """Commit the change, together with its audit entries when ``record``
        is given (#1042).

        ``record(flag)`` adds the entries to this transaction; it flushes the
        change first (``AuditService.audit_with_change``). If it raises, the
        session is rolled back and the error re-raised: neither the change nor
        an entry is saved. With ``None`` the change is committed alone.
        """
        if record is not None:
            try:
                record(flag)
            except BaseException:
                self.db.rollback()
                raise
        self.db.commit()

    def get_feature_flag(self, flag_id: Union[str, UUID]) -> Optional[FeatureFlagRead]:
        """
        Get a feature flag by ID.

        Args:
            flag_id: ID of the feature flag

        Returns:
            The feature flag's response representation, or None if not found
        """
        flag = self.db.query(FeatureFlag).filter(FeatureFlag.id == flag_id).first()

        if not flag:
            return None

        return flag_to_read(flag)

    def get_feature_flags(
        self, skip: int = 0, limit: int = 100, status: Optional[str] = None
    ) -> List[FeatureFlagRead]:
        """
        Get all feature flags with optional status filter.

        Args:
            skip: Number of records to skip for pagination
            limit: Maximum number of records to return
            status: Optional status filter

        Returns:
            List of feature flag response representations
        """
        query = self.db.query(FeatureFlag)

        if status:
            query = query.filter(FeatureFlag.status == status)

        flags = query.offset(skip).limit(limit).all()
        return [flag_to_read(flag) for flag in flags]

    def count_feature_flags(self, status: Optional[str] = None) -> int:
        """
        Count feature flags with optional status filter.

        Args:
            status: Optional status filter

        Returns:
            Count of matching feature flags
        """
        query = self.db.query(func.count(FeatureFlag.id))

        if status:
            query = query.filter(FeatureFlag.status == status)

        return query.scalar() or 0

    def create_feature_flag(
        self,
        flag_data: FeatureFlagCreate,
        owner_id: UUID,
        *,
        record: Optional[Callable[[FeatureFlag], None]] = None,
    ) -> FeatureFlag:
        """Create a new feature flag owned by *owner_id*.

        *owner_id* is required on purpose: the request's ``owner_id`` is
        read-only and removed below, so the creator is always the owner and a
        caller that forgets it would store a flag with no owner.

        The read-only fields (``READ_ONLY_FIELDS``) are removed here, not only
        by the route, because each of them names a column: one that reached the
        row would rewrite the primary key, the owner or a timestamp.  A sent
        ``status`` must equal the status ``is_active`` gives the new flag.

        The values were checked by ``FeatureFlagCreate``; a boolean flag stores
        neither (its ``true``/``false``, when sent, are not written).

        ``record``, when given, writes the audit entries in the same
        transaction (see ``_commit``); the new flag has its id before then.

        Raises:
            FlagStatusReadOnly: a sent ``status`` differs from that status.
        """
        status = (
            FeatureFlagStatus.ACTIVE
            if flag_data.is_active
            else FeatureFlagStatus.INACTIVE
        )
        _check_sent_status(flag_data, status)

        flag_dict = flag_data.model_dump(
            exclude=READ_ONLY_FIELDS | LIST_ITEM_FIELDS | {"is_active"}
        )
        flag_dict["on_value"], flag_dict["off_value"] = stored_values(
            flag_dict["value_type"], flag_dict["on_value"], flag_dict["off_value"]
        )
        try:
            flag = FeatureFlag(
                **flag_dict, id=uuid4(), status=status, owner_id=owner_id
            )

            # Add and commit to DB
            self.db.add(flag)
            self._commit(flag, record)
            self.db.refresh(flag)

            return flag
        except Exception as e:
            logger.error(f"Error creating feature flag: {e!s}")
            self.db.rollback()
            raise

    def update_feature_flag(
        self,
        flag_id: Union[str, UUID, FeatureFlag],
        flag_data: FeatureFlagUpdate,
        *,
        record: Optional[Callable[[FeatureFlag], None]] = None,
        split: Any = KEEP_SPLIT,
    ) -> Optional[FeatureFlag]:
        """Update an existing feature flag; returns the stored row, or None.

        Only the fields the request sent change.  The read-only fields are
        removed here (see ``create_feature_flag``), and a sent ``status`` must
        equal the stored one.

        ``is_active`` sets the status through :func:`transition`: true turns
        the flag on and false turns it off.  An ARCHIVED flag sent false stays
        ARCHIVED, so its GET body can be sent back unchanged; sent true, it is
        refused before anything is written.

        ``value_type`` is never written: sent, it must equal the stored type.
        The values are checked against the stored flag
        (:func:`_check_sent_values`), and a boolean flag's are not written.

        ``record``, when given, writes the audit entries in the same
        transaction (see ``_commit``).

        ``split``, when given, is stored as the flag's split in the same
        transaction, and ``None`` clears it; left out, the stored split is
        kept. A request sets it as ``flag_data.split``, checked by
        :func:`_check_sent_values`; the environment PUT and a promotion into
        production pass the split they write here, checked by their route
        (``flag_environments.py``, #2012), and sent rules are checked with it.

        A JSON column is written whenever its JSON changes, even where
        Python's ``==`` holds the two equal (:data:`JSON_FIELDS`).

        Raises:
            FlagStatusReadOnly: a sent ``status`` differs from the stored one.
            FlagValuesRefused: ``value_type`` or a value does not fit the flag.
            ArchivedFlagError: ``is_active: true`` on an archived flag.
        """
        # Handle if a FeatureFlag object was passed instead of an ID
        if isinstance(flag_id, FeatureFlag):
            flag = flag_id
        else:
            flag = self.db.query(FeatureFlag).filter(FeatureFlag.id == flag_id).first()

        if not flag:
            return None

        stored = FeatureFlagStatus(_status_value(flag.status))
        _check_sent_status(flag_data, stored)
        _check_sent_values(flag_data, flag, split)

        update_data = flag_data.model_dump(
            exclude_unset=True, exclude=READ_ONLY_FIELDS | LIST_ITEM_FIELDS
        )
        update_data.pop("value_type", None)
        if flag_value_type(flag) == BOOLEAN:
            for field in VALUE_FIELDS:
                update_data.pop(field, None)
        if "is_active" in update_data:
            verb = FlagVerb.ON if update_data.pop("is_active") else FlagVerb.OFF
            update_data["status"] = transition(stored, verb)

        flag_id = flag.id
        before = {
            field: _json_text(getattr(flag, field, None)) for field in JSON_FIELDS
        }
        try:
            for field, value in update_data.items():
                setattr(flag, field, value)
            if split is not KEEP_SPLIT:
                flag.split = split
            _store_changed_json(flag, before)

            # Commit changes
            self._commit(flag, record)
            self.db.refresh(flag)

            return flag
        except IntegrityError as e:
            self.db.rollback()
            if _violates_flag_values_check(e):
                # Another writer changed the other value after the check
                # (only one that does not lock the row can). The database
                # refused an equal pair; nothing was written. Answered as the
                # check would have answered it, and logged without the
                # exception's text, which carries both values.
                logger.warning(
                    "Feature flag %s: update refused by %s at commit; answered "
                    "422 values_equal",
                    flag_id,
                    FLAG_VALUES_CHECK,
                )
                raise FlagValuesRefused(
                    [values_equal_refusal(flag_data.model_fields_set)]
                ) from None
            logger.error(f"Error updating feature flag: {e!s}")
            raise
        except Exception as e:
            logger.error(f"Error updating feature flag: {e!s}")
            self.db.rollback()
            raise

    def delete_feature_flag(
        self,
        flag: FeatureFlag,
        *,
        record: Optional[Callable[[FeatureFlag], None]] = None,
    ) -> None:
        """
        Delete a feature flag.

        Args:
            flag: Feature flag model object
            record: writes the audit entries in the same transaction, when
                given (see ``_commit``)
        """
        flag_id = str(flag.id)
        flag_name = flag.name

        # The flag's metrics and error logs go with it, one DELETE per table
        # in the same transaction as the flag. Error logs are removed here
        # (their foreign key is SET NULL, which would keep them untagged).
        for model in (RawMetric, AggregatedMetric, ErrorLog):
            self.db.execute(
                delete(model).where(model.feature_flag_id == flag.id),
                execution_options={"synchronize_session": False},
            )

        self.db.delete(flag)
        self._commit(flag, record)

        logger.info(f"Deleted feature flag {flag_id}: {flag_name}")

    def activate_feature_flag(
        self,
        flag: FeatureFlag,
        *,
        record: Optional[Callable[[FeatureFlag], None]] = None,
    ) -> FeatureFlagRead:
        """
        Activate a feature flag.

        Args:
            flag: Feature flag model object
            record: writes the audit entries in the same transaction, when
                given (see ``_commit``)

        Returns:
            The updated feature flag's response representation

        Raises:
            ArchivedFlagError: the flag is archived.
        """
        flag.status = transition(flag.status, FlagVerb.ON).value
        flag.updated_at = datetime.now(timezone.utc)

        self._commit(flag, record)
        self.db.refresh(flag)

        logger.info(f"Activated feature flag {flag.id}: {flag.name}")
        return flag_to_read(flag)

    def deactivate_feature_flag(
        self,
        flag: FeatureFlag,
        *,
        record: Optional[Callable[[FeatureFlag], None]] = None,
    ) -> FeatureFlagRead:
        """
        Deactivate a feature flag.

        Args:
            flag: Feature flag model object
            record: writes the audit entries in the same transaction, when
                given (see ``_commit``); not called when nothing changes

        Returns:
            The updated feature flag's response representation
        """
        new_status = transition(flag.status, FlagVerb.OFF)
        if flag_status_name(flag.status) == new_status.value:
            # Already off, or archived: nothing to write.
            return flag_to_read(flag)
        flag.status = new_status.value
        flag.updated_at = datetime.now(timezone.utc)

        self._commit(flag, record)
        self.db.refresh(flag)

        logger.info(f"Deactivated feature flag {flag.id}: {flag.name}")
        return flag_to_read(flag)

    def get_user_flags(
        self,
        user_id: str,
        context: Optional[Dict[str, Any]] = None,
        environment: str = PRODUCTION,
    ) -> Dict[str, Any]:
        """
        Get all active feature flags with their evaluation for a specific user.

        Args:
            user_id: ID of the user
            context: Optional context data for rule evaluation
            environment: The flag environment to answer for (#2011). Outside
                production, the flags that are on there, as it serves them,
                and no evaluation metric is recorded.

        Returns:
            Dictionary mapping flag keys to their values for this user. A
            flag whose stored rules cannot be read answers ``False``, and the
            other flags are unaffected (#1674).

        Every flag's prerequisites (#2014) are read in one statement, before
        any flag is evaluated: if they cannot be read the call fails, and no
        flag is answered without them.
        """
        # Get all active flags
        flags = flags_on_in(self.db, environment)
        prerequisites = prerequisites_of(self.db, flags)
        record_metrics = environment == PRODUCTION

        # Segment membership is resolved once for every segment any flag
        # references (#440). A flag fails only if it references a segment
        # whose membership could not be decided, so each flag answers here
        # as it does on /evaluate.
        referenced = set()
        for flag in flags:
            rules = flag.targeting_rules
            if rules and not isinstance(rules, list):
                owner = f"flag:{flag.key}"
                # Around the pure read only (#1674): stored rules that raise
                # (only a direct database write leaves them) cost this flag
                # its segments, and its own evaluation below raises inside
                # evaluate_flag_detailed's catch and answers false. The other
                # flags are answered as before.
                try:
                    referenced |= segment_ids_in(
                        normalise_targeting_rules(rules, owner=owner)
                    )
                except Exception as exc:
                    report_unreadable_rules(owner, exc)
        memberships = None
        if referenced:
            memberships = resolve_segment_memberships(
                self.db, user_id, expand_context(context or {}), referenced
            )
            if memberships.unavailable:
                log_unavailable("feature flags", memberships.unavailable)

        # Evaluate each flag for the user. The options are given only when they
        # differ from the defaults; the prerequisites always, so that no flag
        # reads them again.
        options: Dict[str, Any] = {"prerequisites": prerequisites}
        if memberships is not None:
            options["memberships"] = memberships
        if not record_metrics:
            options["record_metrics"] = False
        result = {}
        for flag in flags:
            result[flag.key] = self.evaluate_flag(flag, user_id, context, **options)

        return result

    def evaluate_flag(
        self,
        flag: Union[FeatureFlag, FlagInEnvironment],
        user_id: str,
        context: Optional[Dict[str, Any]] = None,
        memberships: Optional[SegmentMemberships] = None,
        record_metrics: bool = True,
        prerequisites: Optional[PrerequisiteGraph] = None,
    ) -> bool:
        """
        Evaluate a feature flag for a specific user.

        Args:
            flag: Feature flag model object, or its view in an environment
            user_id: ID of the user
            context: Optional context data for rule evaluation
            memberships: As for :meth:`evaluate_flag_detailed`
            record_metrics: As for :meth:`evaluate_flag_detailed`
            prerequisites: As for :meth:`evaluate_flag_detailed`

        Returns:
            Boolean indicating if the flag is enabled for this user
        """
        options: Dict[str, Any] = {}
        if memberships is not None:
            options["memberships"] = memberships
        if not record_metrics:
            options["record_metrics"] = False
        if prerequisites is not None:
            options["prerequisites"] = prerequisites
        return self.evaluate_flag_detailed(flag, user_id, context, **options)["enabled"]

    def evaluate_flag_detailed(
        self,
        flag: Union[FeatureFlag, FlagInEnvironment],
        user_id: str,
        context: Optional[Dict[str, Any]] = None,
        memberships: Optional[SegmentMemberships] = None,
        record_metrics: bool = True,
        prerequisites: Optional[PrerequisiteGraph] = None,
        record_errors: bool = True,
        *,
        _answers: Optional[Dict[Any, Tuple[bool, bool, Any]]] = None,
    ) -> Dict[str, Any]:
        """
        Evaluate a feature flag for a user and explain the outcome.

        An ACTIVE flag is first checked against its prerequisites (#2014),
        before its rules: each flag it requires is evaluated for the same user
        and context, in the same environment, recording no metric and no
        error-log row. ``on`` is met when that flag is enabled; a value only
        when it is enabled and serves that value
        (:func:`~backend.app.core.flag_prerequisites.requirement_met`). Any
        requirement unmet, including one whose flag failed to evaluate or does
        not exist: ``enabled: false``, ``reason: "prerequisite"``, no rule.
        Prerequisites that cannot be followed (a cycle, a chain or a reach
        past the limits, only a direct database write leaves one): ``reason:
        "error"``, one WARNING, no error-log row.

        Targeting rules are honoured in every stored shape:

        * dashboard editor shape (``{"logical_operator", "groups": [...]}``)
          and native ``TargetingRules`` — converted by
          :mod:`backend.app.core.targeting_adapter` and matched by the Enhanced
          Rules Engine against ``expand_context(context)`` (dotted keys plus
          ``user.``/``device.``/``app.`` aliases); the first matching rule's
          ``rollout_percentage`` decides, using the same ``user_id:flag.key``
          hash as the global rollout;
        * legacy list shape (``[{"type": "user_id"|"context", ...}]``) —
          evaluated by :meth:`_evaluate_rule` exactly as before.

        When no rule matches (or the rules cannot be interpreted) the flag's
        global ``rollout_percentage`` decides.

        When a pattern (``regex``) condition anywhere in the rules cannot be
        evaluated (RE2 refuses the pattern, or the value is too long or not
        encodable), the whole ruleset is abandoned: the flag is disabled with
        reason ``error``. Neither the global rollout nor a ``default_rule`` is
        consulted, and no error-log row is written, so the safety monitor does
        not count it. The same holds when the evaluation reaches a
        ``time_window`` condition the engine cannot read
        (``TimeWindowUnreadable``, #1145).

        A rule that uses a segment (``in_segment``/``not_in_segment``, #440)
        is matched on membership resolved from the database for ``user_id``
        (:mod:`backend.app.services.segment_membership`), never on the
        context. When any referenced segment's membership cannot be decided
        (unknown, not active, rules not valid, a database error), the flag is
        disabled with reason ``error``, one WARNING names the segments, and
        no error-log row is written.

        A flag outside production is given as its view there
        (``flag_in_environment``), with ``record_metrics=False``: no
        ``raw_metrics`` row is written, and the error row of a failed
        evaluation names the environment in ``request_data``, so safety
        monitoring, which measures production only, does not count it.

        Args:
            flag: Feature flag model object, or its view in an environment
            user_id: ID of the user
            context: Optional context data for rule evaluation
            memberships: Membership already resolved for this user
                (``get_user_flags`` resolves every flag's segments at once).
                Its unavailable segments were logged by the caller.
            record_metrics: Whether the evaluation is recorded as metrics
            prerequisites: The flag's prerequisites as read for this
                evaluation. ``None`` reads them from the database, before the
                evaluation and outside its catch, so a database error fails the
                call and nothing is recorded: never an answer without them.
                With no database (``db=None``) and none given, the flag
                requires nothing. ``get_user_flags`` and the vectors generator
                pass them.
            record_errors: Whether a failed evaluation writes its error-log
                row. A prerequisite's own evaluation never does: the safety
                monitor counts those rows against that flag.

        Returns:
            ``{"enabled": bool, "reason": "targeting_rule" | "rollout" |
            "inactive" | "prerequisite" | "error", "rule_id": Optional[str]}``
        """
        if prerequisites is None and self.db is not None:
            prerequisites = prerequisite_graph(self.db, flag, _environment_of(flag))
        if _answers is None:
            _answers = {}

        # Track evaluation time for latency metrics
        start_time = time.time()

        # Read now: after a failed write the flag's row may not be readable.
        flag_key = flag.key

        # Initialize tracking variables
        targeting_rule_id: Optional[str] = None
        result = False
        reason = REASON_ROLLOUT
        error = None

        try:
            # If flag is not active, return False
            # Handle both enum member (FeatureFlagStatus.ACTIVE) and string value ("ACTIVE")
            # SQLAlchemy returns the enum member when reading from the DB column,
            # but some code paths store the raw string value.
            if flag.status not in (
                FeatureFlagStatus.ACTIVE,
                FeatureFlagStatus.ACTIVE.value,
            ):
                result = False
                reason = REASON_INACTIVE
            elif prerequisites is not None and not self._prerequisites_met(
                flag, user_id, context, memberships, prerequisites, _answers
            ):
                result = False
                reason = REASON_PREREQUISITE
            else:
                matched = self._match_targeting_rule(
                    flag, user_id, context or {}, memberships
                )
                if matched is not None:
                    targeting_rule_id, rule_percentage = matched
                    reason = REASON_TARGETING_RULE
                    result = self._evaluate_percentage_rollout(
                        flag, user_id, rule_percentage
                    )
                else:
                    # No rules, no match, or an uninterpretable shape: global rollout
                    reason = REASON_ROLLOUT
                    result = self._evaluate_percentage_rollout(flag, user_id)

        except PatternUnevaluable as exc:
            # Abandon the whole ruleset: falling through to the global rollout
            # would serve the flag to users a rule was written to leave out.
            report_unevaluable(exc, f"flag:{flag.key}")
            targeting_rule_id = None
            result = False
            reason = REASON_ERROR

        except TimeWindowUnreadable:
            # The same for a time_window the engine cannot read (#1145),
            # already reported by the rules engine. No error-log row: the
            # rule, not the flag's behaviour, is at fault.
            targeting_rule_id = None
            result = False
            reason = REASON_ERROR

        except SegmentMembershipUnavailable as exc:
            # The same: membership of a referenced segment is unknown, so the
            # ruleset is abandoned. No error-log row: the safety monitor
            # counts those, and a segment archived or a database blip is not
            # the flag misbehaving.
            if memberships is None:
                log_unavailable(f"flag:{flag.key}", exc.segment_ids)
            targeting_rule_id = None
            result = False
            reason = REASON_ERROR

        except PrerequisitesUnreadable as exc:
            # The same: no error-log row, which the safety monitor would count
            # against the flag for a list no route can store.
            logger.warning(
                "Cannot follow the prerequisites of flag:%s (%s); it answers "
                'false (reason "error").',
                flag.key,
                exc.kind,
            )
            targeting_rule_id = None
            result = False
            reason = REASON_ERROR

        except Exception as e:
            # Log and record the error
            error = str(e)
            # The type only: the exception's text can repeat a user's value.
            # The full text is still recorded in error_logs below.
            logger.error(f"Error evaluating flag {flag.key}: {type(e).__name__}")

            # Default behavior on error is to return False
            result = False
            reason = REASON_ERROR

        finally:
            # Calculate latency
            latency_ms = (time.time() - start_time) * 1000  # Convert to milliseconds

            try:
                # Record metrics (in a separate try-except to avoid affecting the main flow)
                if record_metrics:
                    # The answer, when the percentage rollout decided it:
                    # what a rollout schedule's guardrails compare (#2218).
                    MetricsService.record_flag_evaluation(
                        db=self.db,
                        feature_flag_id=flag.id,
                        user_id=user_id,
                        targeting_rule_id=targeting_rule_id,
                        latency_ms=latency_ms,
                        value=(
                            (1.0 if result else 0.0)
                            if reason == REASON_ROLLOUT
                            else None
                        ),
                    )

                # If there was an error, log it separately
                if error and record_errors:
                    request_data: Dict[str, Any] = {"context": context}
                    if isinstance(flag, FlagInEnvironment):
                        request_data[REPORT_ENVIRONMENT] = flag.environment
                    error_data = ErrorLogCreate(
                        error_type="flag_evaluation_error",
                        feature_flag_id=flag.id,
                        user_id=user_id,
                        message=error,
                        request_data=request_data,
                    )
                    MetricsService.log_error(db=self.db, data=error_data)
            except Exception as metrics_error:
                # Don't let metrics collection errors affect flag evaluation
                # The type only: a database error's text repeats the row's
                # parameters, the user id among them.
                logger.error(
                    f"Failed to record metrics for flag {flag_key}: "
                    f"{type(metrics_error).__name__}"
                )
                self._discard_failed_record()

        return {"enabled": result, "reason": reason, "rule_id": targeting_rule_id}

    def _discard_failed_record(self) -> None:
        """Roll the session back after an evaluation's rows could not be
        stored: none of them is left to go out with a later commit, and the
        session serves the rest of the request (the flag's own value, the
        other flags of ``get_user_flags``). Never raises."""
        if self.db is None:
            return
        try:
            self.db.rollback()
        except Exception as rollback_error:
            logger.error(
                f"Failed to roll back metrics: {type(rollback_error).__name__}"
            )

    def _prerequisites_met(
        self,
        flag: Any,
        user_id: str,
        context: Optional[Dict[str, Any]],
        memberships: Optional[SegmentMemberships],
        graph: PrerequisiteGraph,
        answers: Dict[Any, Tuple[bool, bool, Any]],
    ) -> bool:
        """Whether every requirement of *flag* is met for this user.

        Raises :class:`PrerequisitesUnreadable` when they cannot be followed.
        Each flag required is evaluated once per call (*answers*), however
        many flags below require it.
        """
        entries = graph.requirements.get(flag.id, ())
        if not entries:
            return True
        problem = evaluation_problem(graph.edges, flag.id)
        if problem is not None:
            raise PrerequisitesUnreadable(problem.kind)
        for entry in entries:
            if entry.prerequisite not in answers:
                answers[entry.prerequisite] = self._answer_as_prerequisite(
                    graph.served.get(entry.prerequisite),
                    user_id,
                    context,
                    memberships,
                    graph,
                    answers,
                )
            enabled, servable, value = answers[entry.prerequisite]
            if entry.requirement != ON and not servable:
                return False
            if not requirement_met(
                entry.requirement, entry.required_value, enabled, value
            ):
                return False
        return True

    def _answer_as_prerequisite(
        self,
        served: Any,
        user_id: str,
        context: Optional[Dict[str, Any]],
        memberships: Optional[SegmentMemberships],
        graph: PrerequisiteGraph,
        answers: Dict[Any, Tuple[bool, bool, Any]],
    ) -> Tuple[bool, bool, Any]:
        """``(enabled, servable, value)`` of a required flag for this user: off
        when the environment serves nothing for it, or when anything about
        it raises. Records no metric and no error-log row."""
        if served is None:
            return False, False, None
        try:
            evaluation = self.evaluate_flag_detailed(
                served,
                user_id,
                context,
                memberships=memberships,
                record_metrics=False,
                prerequisites=graph,
                record_errors=False,
                _answers=answers,
            )
            servable, value = serve(served, evaluation, user_id)
        except Exception as exc:
            # The type only: the text can repeat a user's value.
            logger.error(
                f"Error evaluating flag {served.key} as a prerequisite: "
                f"{type(exc).__name__}"
            )
            return False, False, None
        return evaluation["enabled"] is True, servable, value

    def _match_targeting_rule(
        self,
        flag: FeatureFlag,
        user_id: str,
        context: Dict[str, Any],
        memberships: Optional[SegmentMemberships] = None,
    ) -> Optional[Tuple[str, int]]:
        """
        Find the first targeting rule of ``flag`` that matches ``user_id``/``context``.

        Returns:
            ``(rule_id, rollout_percentage)`` for the matching rule, or ``None``
            when the flag has no rules, none match, or the stored shape cannot
            be interpreted (the caller then applies the global rollout).

        Raises:
            SegmentMembershipUnavailable: the rules reference a segment whose
                membership could not be decided.
        """
        rules = flag.targeting_rules
        if not rules:
            return None

        # Legacy list shape — evaluated in-service, unchanged.
        if isinstance(rules, list):
            for i, rule in enumerate(rules):
                if not isinstance(rule, dict):
                    continue
                rule_id = str(rule.get("id", f"rule_{i}"))
                if self._evaluate_rule(rule, user_id, context):
                    percentage = rule.get("percentage", 100)
                    return rule_id, 100 if percentage is None else int(percentage)
            return None

        # Dashboard / native shapes — Enhanced Rules Engine.
        native_rules = normalise_targeting_rules(rules, owner=f"flag:{flag.key}")
        if native_rules is None:
            return None
        expanded = expand_context(context)
        segment_ids = segment_ids_in(native_rules)
        members = None
        if segment_ids:
            if memberships is None:
                memberships = resolve_segment_memberships(
                    self.db, user_id, expanded, segment_ids
                )
            undecided = memberships.undecided(segment_ids)
            if undecided:
                raise SegmentMembershipUnavailable(undecided)
            members = memberships.members
        matched = match_targeting_rule(
            native_rules, with_memberships(expanded, members)
        )
        if matched is None:
            return None
        return matched.id, int(matched.rollout_percentage)

    def _evaluate_rule(
        self, rule: Dict[str, Any], user_id: str, context: Dict[str, Any]
    ) -> bool:
        """
        Evaluate a targeting rule for a user.

        A ``context`` condition matches only through one of the operators in
        ``_LEGACY_OPERATORS``; any other operator, or none, does not match.

        Args:
            rule: Rule dictionary from feature flag
            user_id: ID of the user
            context: Context data for rule evaluation

        Returns:
            Boolean indicating if the rule matches
        """
        # Get rule type and conditions
        rule_type = rule.get("type", "")
        conditions = rule.get("conditions", [])

        # Handle different rule types
        if rule_type == "user_id":
            # Direct user ID match
            target_ids = rule.get("user_ids", [])
            return user_id in target_ids

        elif rule_type == "context":
            # Context attribute match (all conditions must match)
            if not conditions:
                return False

            for condition in conditions:
                attribute = condition.get("attribute", "")
                operator = condition.get("operator", "")
                value = condition.get("value")

                # Skip if attribute not in context
                if attribute not in context:
                    return False

                # Get context value
                context_value = context[attribute]

                # Evaluate based on operator
                if operator == "eq" and context_value != value:
                    return False
                elif operator == "ne" and context_value == value:
                    return False
                # gt/lt compare two numbers: a stored value that is not a
                # number does not match (comparing it raised TypeError).
                elif operator == "gt" and not (
                    isinstance(context_value, (int, float))
                    and isinstance(value, (int, float))
                    and context_value > value
                ):
                    return False
                elif operator == "lt" and not (
                    isinstance(context_value, (int, float))
                    and isinstance(value, (int, float))
                    and context_value < value
                ):
                    return False
                elif operator == "contains" and not (
                    isinstance(context_value, str)
                    and isinstance(value, str)
                    and value in context_value
                ):
                    return False
                elif operator == "in" and not (
                    isinstance(value, (list, tuple)) and context_value in value
                ):
                    return False
                elif operator not in _LEGACY_OPERATORS:
                    # Any other operator, or none, does not match (#733), as
                    # in the Lambda evaluator's ``evaluate_targeting_rules``
                    # (backend/lambda/feature_flag_evaluation/evaluator.py:181).
                    return False

            # All conditions passed
            return True

        # Unknown rule type
        return False

    def _evaluate_percentage_rollout(
        self, flag: FeatureFlag, user_id: str, percentage: Optional[int] = None
    ) -> bool:
        """
        Evaluate percentage-based rollout for a user.

        Args:
            flag: Feature flag model object
            user_id: ID of the user
            percentage: Rollout percentage (0-100), defaults to flag's percentage

        Returns:
            Boolean indicating if the user is in the rollout
        """
        # Use flag's percentage if not specified
        if percentage is None:
            percentage = flag.rollout_percentage or 0

        # If percentage is 0 or 100, short-circuit
        if percentage <= 0:
            return False
        if percentage >= 100:
            return True

        # The user's bucket (0-99), from their id and the flag's key: the same one
        # every time, in every environment. The flag's split hashes another text.
        bucket = percent_bucket(f"{user_id}:{flag.key}")

        # User is in the rollout if their bucket is less than the percentage
        return bucket < percentage
