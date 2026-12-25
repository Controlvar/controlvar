"""``decision_criteria``: how an experiment's results are to be judged (#2598).

``{"target_effect": null | {"kind": "relative" | "absolute", "value": <number>},
"min_runtime_days": <whole number>}``. ``POST /api/v1/experiments/`` and a
draft's ``PUT /api/v1/experiments/{experiment_id}`` take it, and a clone copies
it; the results decide from it (``backend/app/services/decision.py``). A key
left out takes its default here, ``DEFAULT_MIN_RUNTIME_DAYS`` days and no
target, and the stored object always holds both keys, so a later change to a
default never moves a stored value. ``GET /api/v1/experiments/decision-defaults``
serves the defaults.

What the schema refuses with 422: a key it does not name, at either level; a
``min_runtime_days`` that is not a whole number from 0 to 365 (``true`` and
``7.0`` included); a ``target_effect.value`` that is not a number above 0 and at
most 1e9 (``true``, a string, NaN and the infinities included), and a relative
one above 10. The one rule that needs the experiment, an absolute target of
at most 1 when the lead metric is a conversion metric, and the refusal of
criteria on a bandit, are the routes' (``experiments.py``): the lead metric
and the allocation can be the stored ones.

The bounds are the ones ``decision.parse_criteria`` reads stored criteria
with. They are written out here, not imported: importing ``decision.py``
loads ``backend.app.schemas.experiment``, which imports this module.
``backend/tests/unit/schemas/test_decision_criteria_schema.py`` holds the two
sets equal.
"""

from typing import Annotated, Any, Dict, Literal, Optional

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictFloat,
    StrictInt,
    ValidationInfo,
    field_validator,
)
from pydantic_core import PydanticCustomError

#: What a create or an update stores for a key it leaves out.
DEFAULT_MIN_RUNTIME_DAYS = 7
DEFAULT_TARGET_EFFECT = None

#: The bounds; equal to ``decision.py``'s.
MAX_RUNTIME_DAYS = 365
#: A relative target is a fraction of the control's mean (0.05 is +5%).
MAX_RELATIVE_TARGET = 10.0
#: An absolute target is in the lead metric's unit.
MAX_ABSOLUTE_TARGET = 1e9
#: ... and a share of users when the lead metric is a conversion metric.
MAX_ABSOLUTE_PROPORTION_TARGET = 1.0

RELATIVE_TARGET_ABOVE_MAX = (
    "A relative target_effect.value is a fraction of the control's mean "
    "(0.05 is +5%), at most 10."
)

TARGET_KIND_DESCRIPTION = (
    "`relative`: a fraction of the control's mean (0.05 is +5%). `absolute`: "
    "in the lead metric's unit, a share of users for a conversion metric "
    "(0.02 is 2 percentage points)."
)
TARGET_VALUE_DESCRIPTION = (
    "The smallest improvement worth shipping, in the lead metric's improvement "
    "direction (a metric with lower_is_better improves downward): a number "
    "above 0, at most 10 when relative, and when absolute at most 1 for a "
    "conversion lead metric, else at most 1e9."
)
TARGET_EFFECT_DESCRIPTION = (
    "The smallest improvement worth shipping, or null for none: then any "
    "significant improvement can ship once the other checks are met. "
    "Default null."
)
MIN_RUNTIME_DAYS_DESCRIPTION = (
    "The fewest whole calendar days the experiment runs before it can be "
    "decided, pauses included: 0 to 365. Default 7."
)
DECISION_CRITERIA_DESCRIPTION = (
    "Beta. How the results judge this experiment: a target effect and a "
    "minimum runtime. A key left out takes its default (no target, 7 days), "
    "and both are stored. A bandit experiment cannot have them."
)


class TargetEffect(BaseModel):
    """A target effect: its kind and its size."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["relative", "absolute"] = Field(
        ..., description=TARGET_KIND_DESCRIPTION
    )
    # Strict: true and "0.05" are refused rather than read as 1 and 0.05; a
    # whole number is a number. Not finite is refused as finite_number.
    value: Annotated[StrictFloat, Field(allow_inf_nan=False)] = Field(
        ..., gt=0, le=MAX_ABSOLUTE_TARGET, description=TARGET_VALUE_DESCRIPTION
    )

    @field_validator("value")
    @classmethod
    def relative_at_most_ten(cls, value: float, info: ValidationInfo) -> float:
        """A relative target above 10 (+1,000%) answers 422 at the value.
        ``kind`` is declared first, so it is read here when it was valid."""
        if info.data.get("kind") == "relative" and value > MAX_RELATIVE_TARGET:
            raise PydanticCustomError("less_than_equal", RELATIVE_TARGET_ABOVE_MAX)
        return value


class DecisionCriteria(BaseModel):
    """``decision_criteria`` on a create or a draft's update."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "target_effect": {"kind": "relative", "value": 0.05},
                "min_runtime_days": 7,
            }
        },
    )

    target_effect: Optional[TargetEffect] = Field(
        DEFAULT_TARGET_EFFECT, description=TARGET_EFFECT_DESCRIPTION
    )
    # Strict: true and 7.0 are refused rather than read as 1 and 7.
    min_runtime_days: StrictInt = Field(
        DEFAULT_MIN_RUNTIME_DAYS,
        ge=0,
        le=MAX_RUNTIME_DAYS,
        description=MIN_RUNTIME_DAYS_DESCRIPTION,
    )


class DecisionCriteriaDefaults(BaseModel):
    """What ``GET /api/v1/experiments/decision-defaults`` answers: the
    criteria a create or an update stores for ``decision_criteria: {}``."""

    target_effect: Optional[TargetEffect] = Field(
        None, description="The default target effect: null, none."
    )
    min_runtime_days: int = Field(
        ..., description="The default minimum runtime in days."
    )


def default_criteria() -> Dict[str, Any]:
    """The defaults, as a create stores them for ``decision_criteria: {}``."""
    return DecisionCriteria().model_dump(mode="json")
