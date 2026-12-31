"""What #2599's metric kind columns add to the code, for the tests that copy
this tree and take it out to stand for the release before it.

``t2599_metric_kinds``' file; ``Experiment.activation_event_name``,
``Metric``'s four columns and three checks, and the constants they are built
from (``METRIC_KIND_LENGTH`` and the three conditions), with their comments, in
``models/experiment.py``; ``LibraryMetric``'s four columns and three checks,
their names, the imports and the docstring's lines in
``models/library_metric.py``. Without them the copy names none of the columns
in any statement, as the release before them did. Besides those, only the
assignment and tracking paths' deferrals name one: each loses its
``defer(Experiment.activation_event_name, raiseload=True)`` line, so every
query that spreads it takes the options it took before the column existed
(``test_metric_kind_columns_have_no_reader.py``).

Then what reads and writes the four metric columns (#2599's P1, ``READERS``
in ``test_metric_kind_columns_have_no_reader.py``): the request and response
fields (a metric's, a library metric's and a metric result's
``delay_hours`` and ``lookback_hours``), the library metric's copied fields,
the audit lists' entries, the request schema's ``retention`` type and the
sentence of the type's description that names it, and the refusal of an
event name with the reserved prefix (the release before took one, which is
how its draft save writes back the placeholder it read). And #2599's P2b:
the ratio type and its sentence, a ratio's ``definition`` on the request and
the response (an experiment's metric's and a library metric's), the copied
field, the audit's library value and the request's definition the
experiment service hands to ``metric_definition.store``. #2599's P3 adds the
funnel type and its sentence, taken out with the ratio's; its steps are the
same ``definition``. This release (#2599) also reads and writes the activation event: its
request and response fields and their checks, the field a clone copies and
the answer's, the audit's value, and the experiment routes' refusals, their
calls, its place among the fields fixed after draft and the cached results a
change of it clears. Without them no request
can set a column and no answer carries one. ``services/event_matching.py``
keeps naming the activation event (``LEFT``): it reads it with a default, so
on the copy, whose model has none, every experiment is without one and every
reader counts every assigned user. Two files keep naming the metric columns:
``LEFT``, ``services/metric_definition.py``, which reads and writes them only
with a default (``getattr(row, name, None)``, and assigning attributes on a
new row), and ``services/library_metric_service.py``, which reads a library
metric's windows through it; on the copy, whose models have no such columns,
every read is None (no kind, no definition, no window) and every write sets
a plain attribute that no statement stores, so the copy computes, stores and
answers what the release before did. Its placeholder test
(``metric_definition.is_placeholder``) answers False, for the release before
had no placeholder: it reads a stored one as the plain event name it is,
counts the events of that name (none can carry it) and never reads a metric
as a lost definition.

Each pattern is a whole statement and is found exactly once; if one is not
found, the test that uses this says so rather than testing the wrong tree.
A pattern with a replacement in ``REPLACEMENTS`` is replaced, any other is
removed. Then the copy's ``backend/app`` is read with the no-reader test's
own patterns: no file but ``LEFT`` may name any of the columns. No git: a
copy made by ``scripts/core_build.sh`` has no ``.git``.
"""

from __future__ import annotations

import re
from pathlib import Path

from backend.tests.unit.services.test_metric_kind_columns_have_no_reader import (
    DISTINCT,
    SHARED,
)

REVISION = "t2599_metric_kinds"

#: The files under ``backend/app``: what is removed from each.
ADDED = {
    ("models", "experiment.py"): (
        re.compile(
            r"(?ms)^    # #2599: the event that is to start counting a user.*?"
            r"^    activation_event_name = Column\(String\(100\), nullable=True\)\n\n"
        ),
        re.compile(
            r"(?ms)^#: The longest a metric's kind can be, in characters \(#2599\).*?"
            r"^LOOKBACK_WITHOUT_WINDOW_CHECK_SQL = \(\n[^\n]*\n\)\n\n"
        ),
        re.compile(
            r"(?ms)^    # #2599, storage only: a metric's kind.*?"
            r"^    lookback_hours = Column\(Integer, nullable=True\)\n"
        ),
        re.compile(
            r"(?ms)^            # #2599: the delay and the lookback, each NULL.*?"
            r'^                name="check_metric_lookback_without_conversion_window",\n'
            r"            \),\n"
        ),
    ),
    ("models", "library_metric.py"): (
        re.compile(
            r"(?ms)^  metric is archived, never deleted;\n"
            r"\* #2599's ``kind``.*?three checks\. Nothing reads or writes them yet\.\n"
        ),
        re.compile(
            r"(?m)^these names, and ``t2599_metric_kinds`` adds #2599's four columns and three\n"
            r"checks; each revision spells"
        ),
        re.compile(r"(?m)^from sqlalchemy\.dialects\.postgresql import JSONB\n"),
        re.compile(
            r"(?m)^from backend\.app\.models\.experiment import \(\n"
            r"    DELAY_CHECK_SQL,\n"
            r"    LOOKBACK_CHECK_SQL,\n"
            r"    LOOKBACK_WITHOUT_WINDOW_CHECK_SQL,\n"
            r"    MAX_CONVERSION_WINDOW_HOURS,\n"
            r"    METRIC_KIND_LENGTH,\n"
            r"    MetricType,\n"
            r"\)\n"
        ),
        re.compile(
            r"(?ms)^#: #2599's three checks, a metric's own conditions.*?"
            r'^    "check_library_metric_lookback_without_conversion_window"\n\)\n'
        ),
        re.compile(
            r"(?ms)^    # #2599, storage only: the same four columns.*?"
            r"^    lookback_hours = Column\(Integer, nullable=True\)\n"
        ),
        re.compile(
            r"(?m)^            CheckConstraint\(DELAY_CHECK_SQL, name=DELAY_CHECK\),\n"
            r"            CheckConstraint\(LOOKBACK_CHECK_SQL, name=LOOKBACK_CHECK\),\n"
            r"            CheckConstraint\(\n"
            r"                LOOKBACK_WITHOUT_WINDOW_CHECK_SQL, "
            r"name=LOOKBACK_WITHOUT_WINDOW_CHECK\n"
            r"            \),\n"
        ),
    ),
    # #2599's P1: the request and response fields, the copied fields, the
    # audit lists, the retention type. #2599's P2b: the ratio type and its
    # definition, on the request and the response.
    ("schemas", "experiment.py"): (
        # #2599: the activation event's descriptions and check, its
        # field on the create, the update and the answer, and the two
        # validators.
        re.compile(
            r"(?ms)^#: The same, for the experiment's activation event\.\n.*?"
            r"^        raise PydanticCustomError\("
            r'"value_error", RESERVED_ACTIVATION_EVENT_REFUSED\)\n'
            r"    return value\n\n\n"
        ),
        re.compile(
            r"(?ms)^    # #2599: whom the results count\. The create route.*?"
            r"^    activation_event_name: .*?^    \)\n\n"
        ),
        re.compile(
            r"(?ms)^    # #2599: draft only \(FIXED_AFTER_DRAFT\); null removes it\."
            r".*?^    activation_event_name: .*?^    \)\n\n"
        ),
        re.compile(
            r"(?ms)^    # #2599: echoed as stored, for the same reason\.\n"
            r"    activation_event_name: .*?^    \)\n\n"
        ),
        re.compile(
            r'(?ms)^    @field_validator\("activation_event_name", mode="before"\)\n'
            r"(?:(?!^    @field_validator).)*?"
            r"^        \"\"\"``_checked_activation_event`` \(#2599\)\.\"\"\"\n"
            r"        return _checked_activation_event\(value, info\)\n\n"
        ),
        re.compile(
            r'(?ms)^    @field_validator\("activation_event_name", mode="before"\)\n'
            r"(?:(?!^    @field_validator).)*?"
            r"^        \"\"\"As on a create \(#2599\)\.\"\"\"\n"
            r"        return _checked_activation_event\(value, info\)\n\n"
        ),
        re.compile(
            r'(?m)^    # #2599: stored as a conversion with kind "retention" '
            r"\(metric_definition\)\n"
            r'    RETENTION = "retention"\n'
            r'    # #2599: stored as a count with kind "ratio" and its definition\n'
            r'    RATIO = "ratio"\n'
            r'    # #2599: stored as a conversion with kind "funnel" and its '
            r"definition\n"
            r'    FUNNEL = "funnel"\n'
        ),
        re.compile(
            r'(?m)^    "user with none counts as 0\.  retention \(beta\): the share '
            r'of users who "\n(?:    "[^\n]*"\n){7}'
        ),
        re.compile(
            r"(?m)^    # #2599: a ratio's numerator and denominator, or a funnel's "
            r"steps\. Its\n"
            r"(?:    # [^\n]*\n){2}"
            r"    definition: MetricDefinition = Field\(\n"
            r"        None, description=METRIC_DEFINITION_DESCRIPTION\n    \)\n"
        ),
        re.compile(
            r"(?m)^    definition: MetricDefinition = Field\(\n"
            r"        None, description=METRIC_DEFINITION_DESCRIPTION\n    \)\n"
            r"(?=    guardrail: Optional\[GuardrailResponse\])"
        ),
        re.compile(
            r"(?ms)^    # #2599, strict as the window is\..*?"
            r"^    lookback_hours: Optional\[StrictInt\] = Field\(\n[^\n]*\n    \)\n"
        ),
        re.compile(
            r"(?m)^    delay_hours: Optional\[int\] = Field\(None, "
            r"description=DELAY_DESCRIPTION\)\n"
            r"    lookback_hours: Optional\[int\] = Field\(None, "
            r"description=LOOKBACK_DESCRIPTION\)\n"
        ),
        # The refusal of an event name with the reserved prefix: the release
        # before took one, and its dashboard sends back the placeholder it
        # was answered.
        re.compile(
            r'(?ms)^    @field_validator\("event_name"\)\n    @classmethod\n'
            r"    def refuse_reserved_prefix\(cls, value: str\) -> str:\n.*?"
            r"^        return refuse_reserved_event_name\(value\)\n\n"
        ),
    ),
    ("schemas", "library_metric.py"): (
        # #2599's P2b: a ratio's definition on the create, the change and the
        # answer, each removed before the windows beside it.
        re.compile(
            r"(?m)^    definition: MetricDefinition = Field\(\n"
            r"        None, description=METRIC_DEFINITION_DESCRIPTION\n    \)\n"
            r"(?=\n    @field_validator\()"
        ),
        re.compile(
            r"(?m)^    definition: MetricDefinition = Field\(\n"
            r"        None, description=METRIC_DEFINITION_DESCRIPTION\n    \)\n"
            r"(?=    archived: Optional\[bool\])"
        ),
        re.compile(
            r"(?m)^    definition: MetricDefinition = Field\(\n"
            r"        None, description=METRIC_DEFINITION_DESCRIPTION\n    \)\n"
            r"(?=    archived: bool = Field\()"
        ),
        re.compile(
            r'(?m)^    "delay_hours",\n    "lookback_hours",\n    "definition",\n\)\n'
        ),
        re.compile(
            r"(?ms)^    # #2599: as MetricBase's; their rules are the service's\.\n"
            r"    delay_hours: Optional\[StrictInt\] = Field\(\n.*?"
            r"^    lookback_hours: Optional\[StrictInt\] = Field\(\n[^\n]*\n    \)\n"
        ),
        re.compile(
            r"(?m)^    delay_hours: Optional\[StrictInt\] = Field\(\n[^\n]*\n    \)\n"
            r"    lookback_hours: Optional\[StrictInt\] = Field\(\n[^\n]*\n    \)\n"
            r"(?=    archived: Optional\[bool\])"
        ),
        re.compile(
            r"(?m)^    delay_hours: Optional\[int\] = Field\(None, "
            r"description=DELAY_DESCRIPTION\)\n"
            r"    lookback_hours: Optional\[int\] = Field\(None, "
            r"description=LOOKBACK_DESCRIPTION\)\n"
        ),
        re.compile(
            r'(?m)^            "lower_is_better, conversion_window_hours, delay_hours, "\n'
            r'            "lookback_hours, definition\), in that order; empty when it '
            r'is "\n            "the same\."\n'
        ),
        re.compile(
            r"(?m)^    A field left out is kept; ``null`` clears ``description``,\n"
            r"    ``conversion_window_hours``, ``delay_hours``, ``lookback_hours`` "
            r"and\n    ``definition`` \(which a ratio or a funnel cannot be "
            r"without\) and is\n    refused for the others\. A ratio or a funnel "
            r"changed to another type\n    without ``definition`` drops its "
            r"definition \(#2599\)\.\"\"\"\n"
        ),
        re.compile(
            r'(?ms)^    @field_validator\("event_name"\)\n    @classmethod\n'
            r"    def refuse_reserved_prefix\(cls, value: str\) -> str:\n.*?"
            r"^        return refuse_reserved_event_name\(value\)\n\n"
        ),
        re.compile(
            r'(?ms)^    @field_validator\("event_name"\)\n    @classmethod\n'
            r"    def refuse_reserved_prefix\(cls, value: Optional\[str\]\) -> "
            r"Optional\[str\]:\n.*?"
            r"^        return refuse_reserved_event_name\(value\)\n\n"
        ),
    ),
    ("schemas", "results.py"): (
        re.compile(
            r"(?ms)^    delay_hours: Optional\[int\] = Field\(\n.*?"
            r"^    lookback_hours: Optional\[int\] = Field\(\n.*?^    \)\n"
            r"(?=    variants: List\[VariantResult\])"
        ),
    ),
    ("services", "audit_service.py"): (
        re.compile(
            r"(?m)^        # #2599: a whole number of hours each, as the conversion "
            r"window is\.\n"
            r'        "delay_hours",\n        "lookback_hours",\n'
        ),
        re.compile(
            r"(?m)^                # #2599: the kind, the stored definition and the "
            r"windows; the\n"
            r"                # event and the type above are compared as answered "
            r"\(_read\)\.\n"
            r'                "kind",\n                "definition",\n'
            r'                "delay_hours",\n                "lookback_hours",\n'
        ),
        # #2599's P2b: a library metric's definition as answered.
        re.compile(
            r"(?m)^        # #2599: a ratio's numerator and denominator, or a "
            r"funnel's steps, as\n        # answered, null for every other type "
            r"\(``_PUBLIC_VALUE_FIELDS``\)\.\n"
            r'        "definition",\n'
        ),
        re.compile(
            r'(?m)^    EntityType\.LIBRARY_METRIC: \{"definition": public_definition\},\n'
        ),
        # #2599: the activation event as a value.
        re.compile(
            r"(?m)^        # #2599 \(beta\): the event that decides which users "
            r"the results count, a\n        # name [^\n]*\n"
            r'        "activation_event_name",\n'
        ),
    ),
    # #2599: the experiment routes.
    ("api", "v1", "endpoints", "experiments.py"): (
        re.compile(r'(?m)^    "activation_event_name",\n(?=\)\n)'),
        re.compile(
            r"(?ms)^#: The 422 for an activation event on a bandit experiment "
            r"\(#2599\).*?(?=^def _end_transaction_on_refusal\()"
        ),
        re.compile(
            r"(?m)^    # Nor an activation event on a bandit, or one that a metric "
            r"counts \(#2599\)\.\n"
            r"    _refuse_activation_create\(experiment_in\)\n\n"
        ),
        re.compile(
            r"(?m)^        # Nor an activation event on a bandit, or one that a "
            r"metric counts,\n        # the metrics judged as stored \(#2599\)\.\n"
            r"        _refuse_activation_update"
            r"\(experiment, experiment_in, fields_sent\)\n\n"
        ),
        re.compile(r'(?m), "activation_event_name"(?=\}:$)'),
        re.compile(
            r"(?ms)^    `activation_event_name` \(beta\) makes the results count.*?"
            r"^    same event\.\n\n"
        ),
        re.compile(
            r"(?ms)^    - `activation_event_name` \(beta\): if experiment is in "
            r"DRAFT.*?^      cached results\.\n"
        ),
    ),
    # #2599's P2b: a request's ratio definition, handed to store.
    ("services", "experiment_service.py"): (
        re.compile(r'(?m)^    definition = metric_data\.pop\("definition", None\)\n'),
        re.compile(r"(?m)^        definition=definition,\n"),
        # #2599: the field a clone copies, and the answer's.
        re.compile(
            r"(?m)^    # #2599: a clone counts the same users as its source\.\n"
            r'    "activation_event_name",\n'
        ),
        re.compile(
            r"(?m)^            # #2599: the activation event as stored, or None\.\n"
            r'            "activation_event_name": '
            r"experiment\.activation_event_name,\n"
        ),
    ),
    # The placeholder test: the release before has none, so it reads a
    # stored placeholder as the plain event name it is (REPLACEMENTS).
    ("services", "metric_definition.py"): (
        re.compile(
            r"(?m)^    return isinstance\(name, str\) and "
            r"name\.startswith\(RESERVED_EVENT_NAME_PREFIX\)\n"
        ),
    ),
}
#: What each removal in ``library_metric.py`` leaves in its place, in the
#: order above: the docstring's line as it was, the sentence as it was, and
#: the import as it was. The rest leave nothing. And #2599's P1: the type's
#: description, the copied fields and the change's docstring as they were;
#: and the placeholder test answering that no name is one.
REPLACEMENTS = {
    ("services", "metric_definition.py"): ("    return False\n",),
    ("models", "library_metric.py"): (
        "  metric is archived, never deleted.\n",
        "these names; the revision spells",
        "",
        "from backend.app.models.experiment import MAX_CONVERSION_WINDOW_HOURS, "
        "MetricType\n",
        "",
        "",
        "",
    ),
    ("schemas", "experiment.py"): (
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        '    "user with none counts as 0."\n',
        "",
        "",
        "",
        "",
        "",
    ),
    ("schemas", "library_metric.py"): (
        "",
        "",
        "",
        ")\n",
        "",
        "",
        "",
        '            "lower_is_better, conversion_window_hours), in that order; '
        'empty "\n            "when it is the same."\n',
        "    A field left out is kept; ``null`` clears ``description`` and\n"
        '    ``conversion_window_hours`` and is refused for the others."""\n',
        "",
        "",
    ),
}
#: The files of the copy that may still name a column (see the docstring).
LEFT = {
    "services/metric_definition.py",
    "services/library_metric_service.py",
    "services/event_matching.py",
}
#: The deferral of the activation event, one line of each hot path's tuple.
DEFERRED = re.compile(
    r"(?m)^    defer\(Experiment\.activation_event_name, raiseload=True\),\n"
)
DEFERRING = (
    ("services", "assignment_service.py"),
    ("services", "mutual_exclusion_service.py"),
)


def _naming(app: Path) -> set:
    return {
        path.relative_to(app).as_posix()
        for path in app.rglob("*")
        if path.is_file()
        and path.suffix in (".py", ".json", ".sql")
        and (
            DISTINCT.search(text := path.read_text(encoding="utf-8", errors="replace"))
            or SHARED.search(text)
        )
    }


def without_the_metric_kinds(tree: Path) -> None:
    """Remove the revision, the model columns and checks and the deferral of
    the activation event from the copy at *tree*, then check that nothing
    names any of the columns."""
    app = tree / "backend" / "app"
    (revision_file,) = (app / "db" / "migrations" / "versions").glob(f"{REVISION}_*.py")
    revision_file.unlink()
    for parts, additions in ADDED.items():
        module = app.joinpath(*parts)
        source = module.read_text(encoding="utf-8")
        replacements = REPLACEMENTS.get(parts, ("",) * len(additions))
        # One replacement for each pattern: zip would leave the last patterns
        # unapplied, silently, when a pattern is added without its entry.
        assert len(replacements) == len(additions), (parts, len(replacements))
        for addition, replacement in zip(additions, replacements):
            source, found = addition.subn(lambda _m, r=replacement: r, source)
            assert found == 1, f"{found} matches of {addition.pattern}: update it"
        module.write_text(source, encoding="utf-8")
    for parts in DEFERRING:
        module = app.joinpath(*parts)
        source, found = DEFERRED.subn("", module.read_text(encoding="utf-8"))
        assert found == 1, f"{found} deferrals in {module.name}: update the pattern"
        module.write_text(source, encoding="utf-8")
    left = _naming(app)
    assert left <= LEFT, f"the copy still names a column in {sorted(left - LEFT)}"
