"""What the decision criteria columns add to the code (#2598), for the tests
that copy this tree and take it out to stand for the release before it.

``t2598_decision_criteria``'s file, and ``Experiment.decision_criteria`` and
``Experiment.decision_record`` with their comment. Then what writes the
criteria (#2598, ``WRITERS`` in ``test_decision_columns_have_no_reader.py``):
the request and response fields and their schema module
(``schemas/decision_criteria.py``, removed), the service's stored form, copy
and answer of them, and the routes' refusals, defaults route, cache clearing,
entry in ``FIXED_AFTER_DRAFT`` and the docstrings that name the field. And
what records a decision (``RECORD_WRITERS`` there): ``POST
/api/v1/experiments/{experiment_id}/decision``, its block in the experiments
route module and its imports, and its two modules (``schemas`` and
``services/decision_record.py``, removed). Without
them the copy names neither column in any statement and answers neither, as
the release before them did. Besides those, only the assignment and tracking
paths' deferrals of the two columns name them (``WITHOUT_DECISION_COLUMNS``
in ``assignment_service.py``, and ``_WITHOUT_DECISION_COLUMNS`` in
``mutual_exclusion_service.py``): each is emptied, so every query that spreads
it takes the options it took before the columns existed.

The audit log records the criteria as a value (``AUDIT_VALUE_FIELDS`` in
``services/audit_service.py``, a reader in that test); the release before
did not, so that entry is removed too.

Each pattern is a whole statement (a field, an entry, a function, a
docstring paragraph) and is found exactly once; if one is not found, the test
that uses this says so rather than testing the wrong tree. A pattern given
with its replacement is replaced, any other is removed. Then the copy's
``backend/app`` is read: no file may name either column but ``LEFT``, the
results' verdict, which reads the criteria off the experiment as
``getattr(experiment, "decision_criteria", None)``: on the copy, whose
``Experiment`` has no such attribute, that is None, an experiment without
criteria, and no statement names the column. No git: a copy made by
``scripts/core_build.sh`` has no ``.git``.
"""

from __future__ import annotations

import re
from pathlib import Path

REVISION = "t2598_decision_criteria"

#: The files under ``backend/app`` that the writes added, removed whole.
ADDED_FILES = (
    ("schemas", "decision_criteria.py"),
    ("schemas", "decision_record.py"),
    ("services", "decision_record.py"),
)

#: The files under ``backend/app``: what is removed from each, or replaced
#: where a pattern comes with its replacement.
ADDED = {
    ("models", "experiment.py"): (
        re.compile(
            r"(?ms)^    # #2598: how the experiment is to be judged.*?"
            r"^    decision_criteria = Column\(JSONB\(none_as_null=True\), "
            r"nullable=True\)\n"
            r"    decision_record = Column\(JSONB, nullable=True\)\n\n"
        ),
    ),
    ("schemas", "experiment.py"): (
        re.compile(
            r"(?m)^from backend\.app\.schemas\.decision_criteria import \(\n"
            r"    DECISION_CRITERIA_DESCRIPTION,\n"
            r"    DecisionCriteria,\n"
            r"\)\n"
        ),
        # ExperimentCreate's field.
        re.compile(
            r"(?ms)^    # #2598: how the results judge this experiment\. Left out.*?"
            r"^    decision_criteria: Optional\[DecisionCriteria\] = Field\(\n.*?"
            r"^    \)\n\n"
        ),
        # ExperimentUpdate's field.
        re.compile(
            r"(?ms)^    # #2598: draft only \(FIXED_AFTER_DRAFT\); null removes them\..*?"
            r"^    decision_criteria: Optional\[DecisionCriteria\] = Field\(\n.*?"
            r"^    \)\n\n"
        ),
        # ExperimentResponse's field.
        re.compile(
            r"(?ms)^    # #2598: echoed as stored, so a client can tell.*?"
            r"^    decision_criteria: Optional\[Dict\[str, Any\]\] = Field\(\n.*?"
            r"^    \)\n\n"
        ),
    ),
    ("services", "experiment_service.py"): (
        re.compile(
            r"(?m)^from backend\.app\.schemas\.decision_criteria import "
            r"DecisionCriteria\n"
        ),
        # The stored form.
        re.compile(
            r"(?m)^# #2598's decision criteria among them: .*\n"
            r"# \(its ``model_dump\(exclude_unset=True\)`` drops it\) .*\n"
        ),
        re.compile(r'(?m)^    "decision_criteria": DecisionCriteria,\n'),
        # The clone's copy.
        re.compile(
            r"(?m)^    # #2598: a clone is judged as its source is, with the same\n"
            r"    # optimization_type above; never with the decision recorded "
            r"on it\.\n"
            r'    "decision_criteria",\n'
        ),
        # The answer.
        re.compile(
            r"(?m)^            # #2598: the criteria as stored, or None\.\n"
            r'            "decision_criteria": experiment\.decision_criteria,\n'
        ),
    ),
    # The audit log's value field, with its comment.
    ("services", "audit_service.py"): (
        re.compile(
            r"(?m)^        # #2598 \(beta\): how the experiment is to be judged, .*\n"
            r"(?:        # .*\n)+"
            r'        "decision_criteria",\n'
        ),
    ),
    ("api", "v1", "endpoints", "experiments.py"): (
        re.compile(
            r"(?m)^from backend\.app\.schemas\.decision_criteria import \(\n"
            r"    DecisionCriteriaDefaults,\n"
            r"    default_criteria,\n"
            r"\)\n"
        ),
        (
            re.compile(r'(?m)^(    "optimization_type",\n)    "decision_criteria",\n'),
            r"\1",
        ),
        # The two refusal texts and the four functions that judge criteria.
        re.compile(
            r"(?ms)^#: The 422 for decision criteria on a bandit experiment.*?"
            r'^    raise _criteria_refusal\(\["decision_criteria"\], problem\)\n\n\n'
        ),
        re.compile(
            r"(?ms)^    `decision_criteria` \(beta, #2598\) is stored only when "
            r"sent:.*?\n\n"
        ),
        re.compile(
            r"(?m)^    # Nor decision criteria, and the criteria can be read with "
            r"the lead\n    # metric \(#2598\)\.\n"
            r"    _refuse_criteria_create\(experiment_in\)\n\n"
        ),
        re.compile(
            r"(?ms)^# Declared before GET /\{experiment_id\}: declared after it.*?"
            r"^    return DecisionCriteriaDefaults\(\*\*default_criteria\(\)\)\n\n\n"
        ),
        re.compile(
            r"(?m)^    - `decision_criteria` \(beta\): if experiment is in DRAFT "
            r"status, for every\n(?:      .*\n)+"
        ),
        re.compile(
            r"(?ms)^        # Nor decision criteria, and the criteria can be read "
            r"with the lead\n.*?"
            r"^        _refuse_criteria_update\(experiment, experiment_in, "
            r"fields_sent\)\n\n"
        ),
        (
            re.compile(
                r'(?m)^(        )if fields_sent & \{"metrics", "decision_criteria"\}:\n'
            ),
            r'\1if "metrics" in fields_sent:\n',
        ),
        # Recording a decision: its imports, and its block, from its comment
        # to the clone route.
        (
            re.compile(
                r"(?m)^from backend\.app\.api\.off_loop_route import "
                r"OffLoopRoute, release_request_sessions\n"
            ),
            "from backend.app.api.off_loop_route import OffLoopRoute\n",
        ),
        re.compile(
            r"(?m)^from backend\.app\.schemas\.decision_record import \(\n"
            r"    DECISION_STATUS_REFUSED,\n"
            r"    DecisionRecord,\n"
            r"    DecisionRecordRequest,\n"
            r"\)\n"
        ),
        re.compile(
            r"(?m)^from backend\.app\.services\.decision_record import \(\n"
            r"    audit_value,\n"
            r"    record_from_results,\n"
            r"    ship_target_problem,\n"
            r"    stored_record,\n"
            r"\)\n"
        ),
        re.compile(
            r"(?ms)^# #2598: recording a decision \(beta\)\..*?"
            r'(?=^@router\.post\(\n    "/\{experiment_id\}/clone",\n)'
        ),
    ),
}
#: The deferrals: each tuple of two ``defer(..., raiseload=True)`` options
#: becomes an empty tuple, which a query's ``*`` spreads to nothing.
DEFERRED = re.compile(
    r"(?m)^(_?WITHOUT_DECISION_COLUMNS) = \(\n"
    r"    defer\(Experiment\.decision_criteria, raiseload=True\),\n"
    r"    defer\(Experiment\.decision_record, raiseload=True\),\n"
    r"\)\n"
)
DEFERRING = (
    ("services", "assignment_service.py"),
    ("services", "mutual_exclusion_service.py"),
)

#: What names either column, as the no-reader scan reads it.
NAME = re.compile(r"decision_(?:criteria|record)", re.IGNORECASE)
#: The files under ``backend/app`` of the copy that still name a column: the
#: verdict's (#2598). ``READS`` is how the two that read the experiment do it,
#: and they do it no other way.
LEFT: set = {
    "schemas/results.py",
    "services/analysis_service.py",
    "services/decision.py",
    "services/results_batch.py",
}
READS = 'getattr(experiment, "decision_criteria", None)'
READING = ("services/analysis_service.py", "services/results_batch.py")


def _naming(app: Path) -> set:
    return {
        path.relative_to(app).as_posix()
        for path in app.rglob("*")
        if path.is_file()
        and path.suffix in (".py", ".json", ".sql")
        and NAME.search(path.read_text(encoding="utf-8", errors="replace"))
    }


def without_the_decision_columns(tree: Path) -> None:
    """Remove the revision and the two model columns from the copy at *tree*,
    then check that nothing but ``LEFT`` names either column."""
    app = tree / "backend" / "app"
    (revision_file,) = (app / "db" / "migrations" / "versions").glob(f"{REVISION}_*.py")
    revision_file.unlink()
    for parts in ADDED_FILES:
        app.joinpath(*parts).unlink()
    for parts, additions in ADDED.items():
        module = app.joinpath(*parts)
        source = module.read_text(encoding="utf-8")
        for addition in additions:
            pattern, replacement = (
                addition if isinstance(addition, tuple) else (addition, "")
            )
            source, found = pattern.subn(replacement, source)
            assert found == 1, f"{found} matches of {pattern.pattern}: update it"
        module.write_text(source, encoding="utf-8")
    for parts in DEFERRING:
        module = app.joinpath(*parts)
        source, found = DEFERRED.subn(r"\1 = ()\n", module.read_text(encoding="utf-8"))
        assert found == 1, f"{found} deferrals in {module.name}: update the pattern"
        module.write_text(source, encoding="utf-8")
    left = _naming(app)
    assert left == LEFT, f"the copy still names a column in {sorted(left - LEFT)}"
    for name in READING:
        source = (app / name).read_text(encoding="utf-8")
        assert READS in source, name
        assert not re.search(r"\.decision_(?:criteria|record)\b", source), name
