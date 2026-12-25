"""A cloned experiment keeps its analysis settings (#255).

``ExperimentService.clone_experiment`` copied the name, rules, variants and
metrics, but not the analysis settings: a clone of an experiment with Bayesian
analysis, sequential testing or CUPED came back with all three off. Now every
setting in ``CLONED_ANALYSIS_FIELDS`` is copied, each JSON value deep-copied so
the clone and its source never share a dict.

The last test classifies every column of ``Experiment``: a new column fails it
until it is named as one a clone copies or one it deliberately does not.

The same clone against a database, through the API, is in
``backend/tests/integration/api/test_clone_keeps_analysis_settings.py``.
"""

from __future__ import annotations

import uuid
from unittest.mock import MagicMock, patch

import pytest

from backend.app.models.experiment import (
    Experiment,
    ExperimentStatus,
    ExperimentType,
)
from backend.app.services.experiment_service import (
    CLONED_ANALYSIS_FIELDS,
    ExperimentService,
)

pytestmark = pytest.mark.unit


def _settings() -> dict:
    """A value for every analysis setting, none of them the column default."""
    return {
        "optimization_type": "thompson_sampling",
        "sequential_testing_enabled": True,
        "sequential_testing_method": "always_valid",
        "sequential_testing_config": {
            "method": "always_valid",
            "alpha": 0.1,
            "tau_squared": 0.002,
            "spending_function": "pocock",
        },
        "variance_reduction_config": {
            "method": "cuped",
            "covariate_metric_id": "pre_revenue",
            "covariate_lookback_days": 14,
            "winsorization_percentile": 95.0,
        },
        "bayesian_enabled": True,
        "bayesian_config": {
            "prior_family": "beta",
            "alpha": 2.0,
            "beta": 3.0,
            "loss_threshold": 0.01,
            "rope": [-0.01, 0.01],
            "credible_level": 0.9,
        },
        # #580: neither is the default (benjamini_hochberg, 0.95).
        "correction_method": "none",
        "confidence_level": 0.90,
        # #448 (the API refuses it beside a bandit; this test only copies).
        "balance_within": {"attribute": "tier", "values": ["gold", "silver"]},
    }


def _source(**values) -> Experiment:
    experiment = Experiment(
        id=uuid.uuid4(),
        name="Checkout button",
        description="d",
        hypothesis="h",
        experiment_type=ExperimentType.A_B,
        status=ExperimentStatus.COMPLETED,
        owner_id=uuid.uuid4(),
        tags=["checkout"],
        **values,
    )
    experiment.variants = []
    experiment.metric_definitions = []
    return experiment


def _clone(source: Experiment) -> Experiment:
    """The ``Experiment`` the clone adds to the session."""
    db = MagicMock()
    service = ExperimentService(db)
    with patch.object(service, "_experiment_to_dict", return_value={}):
        service.clone_experiment(source, uuid.uuid4())
    added = [c.args[0] for c in db.add.call_args_list]
    clones = [obj for obj in added if isinstance(obj, Experiment)]
    assert len(clones) == 1
    return clones[0]


@pytest.mark.regression
def test_a_clone_keeps_every_analysis_setting():
    settings = _settings()
    clone = _clone(_source(**settings))

    assert {name: getattr(clone, name) for name in settings} == settings
    assert clone.status == ExperimentStatus.DRAFT
    # The fixture covers every setting the clone copies, so none is untested.
    assert set(settings) == set(CLONED_ANALYSIS_FIELDS)


@pytest.mark.regression
def test_a_clone_of_an_active_experiment_is_a_draft_with_its_correction_settings():
    """#580: the settings lock once an experiment leaves draft, but a clone is a
    draft, so it starts with the source's choices and can still change them."""
    source = _source(correction_method="none", confidence_level=0.90)
    source.status = ExperimentStatus.ACTIVE
    clone = _clone(source)

    assert clone.status == ExperimentStatus.DRAFT
    assert (clone.correction_method, clone.confidence_level) == ("none", 0.90)


@pytest.mark.regression
def test_changing_the_clones_settings_leaves_the_source_alone():
    source = _source(**_settings())
    clone = _clone(source)

    for name in ("sequential_testing_config", "variance_reduction_config"):
        assert getattr(clone, name) is not getattr(source, name)
        getattr(clone, name)["method"] = "changed"
    clone.bayesian_config["rope"].append(0.5)
    clone.bayesian_config["alpha"] = 9.0

    assert source.sequential_testing_config == _settings()["sequential_testing_config"]
    assert source.variance_reduction_config == _settings()["variance_reduction_config"]
    assert source.bayesian_config == _settings()["bayesian_config"]


def test_a_clone_of_an_experiment_with_no_analysis_settings_has_none():
    clone = _clone(
        _source(
            optimization_type="fixed",
            sequential_testing_enabled=False,
            bayesian_enabled=False,
        )
    )

    assert clone.optimization_type == "fixed"
    assert clone.sequential_testing_enabled is False
    assert clone.bayesian_enabled is False
    for name in (
        "sequential_testing_method",
        "sequential_testing_config",
        "variance_reduction_config",
        "bayesian_config",
    ):
        assert getattr(clone, name) is None, name


@pytest.mark.regression
def test_a_clone_gets_a_generated_key_of_its_own():
    """The tracking API finds an experiment by key; a clone had none (#609)."""
    source = _source(key="checkout-button-abc123")
    clone = _clone(source)

    assert clone.key
    assert clone.key != source.key
    assert clone.key.startswith("copy-of-checkout-button-")


@pytest.mark.regression
def test_a_clone_carries_the_split_url_config_as_its_own_copy():
    """A clone of a split URL experiment had no split_url_config, so its start
    answered 400 (#1781). It carries the source's, deep-copied: changing the
    clone's leaves the source's alone."""
    config = {
        "variants": [
            {"name": "Control", "url": "https://h.example/a", "traffic_allocation": 50},
            {
                "name": "Treatment",
                "url": "https://h.example/b",
                "traffic_allocation": 50,
            },
        ],
        "cookie_ttl_days": 30,
    }
    source = _source(split_url_config=config)
    source.experiment_type = ExperimentType.SPLIT_URL
    clone = _clone(source)

    assert clone.split_url_config == config
    assert clone.split_url_config is not source.split_url_config
    assert clone.split_url_config["variants"] is not config["variants"]
    clone.split_url_config["variants"][0]["url"] = "https://h.example/changed"
    assert source.split_url_config["variants"][0]["url"] == "https://h.example/a"


@pytest.mark.regression
@pytest.mark.parametrize("percentage", [37, 100])
def test_a_clone_keeps_the_traffic_coverage(percentage):
    """#1932: a clone enrols the same share of its eligible users as its
    source, below 100 as at it."""
    clone = _clone(_source(coverage_percentage=percentage))

    assert clone.coverage_percentage == percentage
    assert clone.status == ExperimentStatus.DRAFT


# Copied by ``clone_experiment`` outside ``CLONED_ANALYSIS_FIELDS``.
COPIED_ELSEWHERE = {
    "name",  # as "Copy of <name>"
    "description",
    "hypothesis",
    "experiment_type",
    "targeting_rules",  # rules_for_clone (#533)
    "split_url_config",  # deep-copied, so a split URL clone can start (#1781)
    "tags",
    # A clone of a visual experiment is a visual draft with the same pages
    # and goals (#1545); the route checks them first (clone_visual_problem).
    "visual_config",
    # A clone enrols the same share of its eligible users (#1932).
    "coverage_percentage",
}

# Not copied, each for a reason.
NOT_COPIED = {
    "id": "the clone's own",
    "key": "unique; the clone gets a generated key of its own (#609)",
    "status": "a clone starts in DRAFT",
    "owner_id": "the user who cloned it",
    "created_at": "the clone's own",
    "updated_at": "the clone's own",
    "start_date": "the source's schedule, not the clone's",
    "end_date": "the source's schedule, not the clone's",
    "resume_at": "the source's schedule, not the clone's",
    "bayesian_decision": "the source's result, not a setting",
    "experiment_metadata": "notes on the source's results",
    "metrics": "legacy list; the metric definitions are cloned as rows",
    "mutual_exclusion_group_id": "group membership is chosen per experiment",
    "workspace_id": "set by the workspaces module, not by core create",
    "balance_seed": "the clone's own, made when it is inserted (#448)",
    "decision_record": "the source's recorded decision, not a setting (#2598)",
}

# Copied by nothing yet, because nothing can set them yet; each is to be copied
# once a request can set it. #2598's decision criteria: a clone is judged as
# its source is. ``test_a_column_no_request_sets_yet_is_no_create_or_update_field``
# fails the day ``ExperimentCreate`` or ``ExperimentUpdate`` takes one; that
# change copies it, and moves it to ``CLONED_ANALYSIS_FIELDS``, where an
# analysis setting is deep-copied.
# ``test_the_decision_criteria_are_only_ever_copied`` holds that it can go
# nowhere else: never ``NOT_COPIED``, and never ``COPIED_ELSEWHERE``. #2599's
# activation event likewise: a clone counts the same users as its source
# (``test_the_activation_event_is_only_ever_copied``).
NOT_SET_YET = {
    "decision_criteria": "no request sets it yet; a clone is to copy it (#2598)",
    "activation_event_name": "no request sets it yet; a clone is to copy it (#2599)",
}


def test_every_experiment_column_is_classified_for_clone():
    """A new ``Experiment`` column fails here until it is classified.

    An analysis setting belongs in ``CLONED_ANALYSIS_FIELDS``, so a clone
    keeps it; anything else goes in ``NOT_COPIED`` with the reason, or, while
    no request can set it, in ``NOT_SET_YET``.
    """
    columns = {column.name for column in Experiment.__table__.columns}
    classified = (
        set(CLONED_ANALYSIS_FIELDS)
        | COPIED_ELSEWHERE
        | set(NOT_COPIED)
        | set(NOT_SET_YET)
    )

    assert columns - classified == set(), "classify these columns for clone"
    assert classified - columns == set(), "these are not Experiment columns"
    overlap = set(CLONED_ANALYSIS_FIELDS) & (COPIED_ELSEWHERE | set(NOT_COPIED))
    assert overlap == set()
    assert (
        set(NOT_SET_YET)
        & (set(CLONED_ANALYSIS_FIELDS) | COPIED_ELSEWHERE | set(NOT_COPIED))
        == set()
    )


@pytest.mark.regression
def test_a_column_no_request_sets_yet_is_no_create_or_update_field():
    """A column stays in ``NOT_SET_YET`` only while no request can set it. Once
    ``ExperimentCreate`` or ``ExperimentUpdate`` has the field, a clone must
    copy it: take it out of ``NOT_SET_YET`` and classify it as copied."""
    from backend.app.schemas.experiment import ExperimentCreate, ExperimentUpdate

    columns = {column.name for column in Experiment.__table__.columns}
    assert set(NOT_SET_YET) <= columns, sorted(set(NOT_SET_YET) - columns)
    sent = sorted(
        set(NOT_SET_YET)
        & (set(ExperimentCreate.model_fields) | set(ExperimentUpdate.model_fields))
    )
    assert sent == [], f"a request sets it now, so a clone must copy it: {sent}"


@pytest.mark.regression
def test_the_decision_criteria_are_only_ever_copied():
    """#2598: a clone is judged as its source is. The criteria are in
    ``NOT_SET_YET`` while no request can set them, and then in the service's
    own ``CLONED_ANALYSIS_FIELDS``, so the clone copies them (deep-copied,
    and ``test_a_clone_keeps_every_analysis_setting`` then gives them a value
    to copy). They are never classified as not copied, nor as copied outside
    that list: the classification guard can only be met by copying them."""
    assert "decision_criteria" not in NOT_COPIED
    assert "decision_criteria" not in COPIED_ELSEWHERE
    homes = [
        name
        for name, home in (
            ("NOT_SET_YET", NOT_SET_YET),
            ("CLONED_ANALYSIS_FIELDS", CLONED_ANALYSIS_FIELDS),
        )
        if "decision_criteria" in home
    ]
    assert len(homes) == 1, homes


@pytest.mark.regression
def test_the_activation_event_is_only_ever_copied():
    """#2599: a clone counts the same users as its source, so its activation
    event is copied. It is in ``NOT_SET_YET`` while no request can set it,
    and then in ``CLONED_ANALYSIS_FIELDS``; never not copied, nor copied
    outside that list."""
    assert "activation_event_name" not in NOT_COPIED
    assert "activation_event_name" not in COPIED_ELSEWHERE
    homes = [
        name
        for name, home in (
            ("NOT_SET_YET", NOT_SET_YET),
            ("CLONED_ANALYSIS_FIELDS", CLONED_ANALYSIS_FIELDS),
        )
        if "activation_event_name" in home
    ]
    assert len(homes) == 1, homes


@pytest.mark.regression
def test_a_clone_never_carries_the_recorded_decision():
    """#2598: the decision recorded on the source is the source's, so a clone
    is built without it, whatever the source holds."""
    source = _source()
    source.decision_record = {"choice": "keep_control"}
    clone = _clone(source)

    assert "decision_record" in NOT_COPIED
    assert clone.decision_record is None


@pytest.mark.regression
def test_a_balanced_clone_keeps_the_setting_and_not_the_block_order_key():
    """#448: ``balance_within`` is copied; ``balance_seed`` is classified NOT
    COPIED and the clone is built without it, so the insert makes its own."""
    source = _source(balance_within={"attribute": "tier", "values": ["gold"]})
    source.balance_seed = "a" * 64
    clone = _clone(source)

    assert "balance_seed" in NOT_COPIED
    assert "balance_seed" not in CLONED_ANALYSIS_FIELDS
    assert clone.balance_within == {"attribute": "tier", "values": ["gold"]}
    assert clone.balance_within is not source.balance_within
    assert clone.balance_seed is None, "the clone was built with the source's key"


def test_every_analysis_column_is_copied():
    """The columns named like an analysis setting are all in the copied set."""
    analysis_prefixes = ("sequential_testing_", "bayesian_", "variance_reduction_")
    analysis = {
        column.name
        for column in Experiment.__table__.columns
        if column.name.startswith(analysis_prefixes)
        or column.name in ("optimization_type", "correction_method", "confidence_level")
    } - {"bayesian_decision"}

    assert analysis - set(CLONED_ANALYSIS_FIELDS) == set()
