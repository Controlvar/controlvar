"""The metric library over the wire (#2213): a metric defined once, picked
into an experiment, then changed and archived, against a running Controlvar
(``_platform.yml``'s ``usecases-flags`` suite, nightly).

A library metric is made (``POST /metric-library``): a conversion metric on
``purchase`` with a 2-hour window. It is picked as the dashboard picks it: read
back (``GET /metric-library/{id}``) and sent with an experiment's create, its
fields and its id. The experiment is started, 6 users are assigned through
``POST /tracking/assign`` and 4 of them send a purchase.

* **L1, picked is copied.** The experiment's metric carries the library
  metric's fields and its ``library_metric_id``.
* **L2, a change reaches no experiment.** Every copied field of the library
  metric is changed, then it is archived. The experiment's metric, as GET
  answers it, and its results (each variant's ``sample_size`` and
  ``conversions``, the window the numbers were counted with) are what they
  were before.
* **L3, the use says what differs.** ``GET /metric-library/uses`` with the
  library metric's id names the experiment and its metric, and
  ``differing_fields`` every field changed.

Wall clock is never gated. The signed-in run is ``conftest.py``'s.
"""

from __future__ import annotations

from typing import Any

from conftest import Live, _fail_on

LIBRARY = "/api/v1/metric-library"
LIBRARY_ITEM = "/api/v1/metric-library/{id}"
USES = "/api/v1/metric-library/uses"
EXPERIMENT = "/api/v1/experiments/{experiment_id}"
COPIED = (
    "name",
    "description",
    "event_name",
    "metric_type",
    "lower_is_better",
    "conversion_window_hours",
)
USERS = 6
BUYERS = 4


def _send(live: Live, method: str, route: str, path: str, **kwargs: Any) -> Any:
    return live.admin._send(
        method,
        path,
        route=route,
        kind="admin",
        headers=live.admin._bearer(),
        **kwargs,
    )


def _counts(results: dict[str, Any], name: str) -> dict[str, Any]:
    found = [m for m in results.get("metrics", []) if m.get("metric_name") == name]
    if len(found) != 1:
        return {}
    metric = found[0]
    return {
        "conversion_window_hours": metric.get("conversion_window_hours"),
        "variants": sorted(
            (v.get("variant_name"), v.get("sample_size"), v.get("conversions"))
            for v in metric.get("variants", [])
        ),
    }


def test_a_library_metric_is_copied_and_its_changes_reach_no_experiment(
    live: Live,
) -> None:
    key = f"library-{live.run}"
    made = _send(
        live,
        "POST",
        LIBRARY,
        LIBRARY,
        json={
            "name": f"Purchase in two hours {live.run}",
            "description": "a purchase within two hours of assignment",
            "event_name": "purchase",
            "metric_type": "conversion",
            "lower_is_better": False,
            "conversion_window_hours": 2,
        },
    )
    library_id = str(made["id"])
    picked = _send(live, "GET", LIBRARY_ITEM, LIBRARY_ITEM.format(id=library_id))
    metric = {field: picked[field] for field in COPIED}
    experiment = live.admin.create_experiment(
        key, [{**metric, "is_primary": True, "library_metric_id": library_id}]
    )
    experiment_id = str(experiment["id"])
    findings: list[str] = []
    (stored,) = experiment["metrics"]
    for field in (*COPIED, "library_metric_id"):
        want = library_id if field == "library_metric_id" else picked[field]
        if stored.get(field) != want:
            findings.append(f"L1: {field} is {stored.get(field)!r}, expected {want!r}")

    live.admin.start_experiment(experiment_id)
    for number in range(USERS):
        user = f"{key}-u{number}"
        live.admin.assign(key, user, {})
        if number < BUYERS:
            live.admin.track(key, user, "purchase")
    before_metric = _send(
        live, "GET", EXPERIMENT, EXPERIMENT.format(experiment_id=experiment_id)
    )["metrics"]
    before = _counts(live.admin.results(experiment_id), metric["name"])
    if not before:
        findings.append("L2: the results carry no one metric of the picked name")

    changes = {
        "name": f"Order within a day {live.run}",
        "description": "changed",
        "event_name": "order_completed",
        "metric_type": "count",
        "lower_is_better": True,
        "conversion_window_hours": 24,
    }
    _send(live, "PATCH", LIBRARY_ITEM, LIBRARY_ITEM.format(id=library_id), json=changes)
    _send(
        live,
        "PATCH",
        LIBRARY_ITEM,
        LIBRARY_ITEM.format(id=library_id),
        json={"archived": True},
    )
    after_metric = _send(
        live, "GET", EXPERIMENT, EXPERIMENT.format(experiment_id=experiment_id)
    )["metrics"]
    after = _counts(live.admin.results(experiment_id), metric["name"])
    if after_metric != before_metric:
        findings.append("L2: the experiment's metric changed with the library metric")
    if after != before:
        findings.append(f"L2: the results moved: {before!r} -> {after!r}")

    uses = _send(live, "GET", USES, USES, params={"library_metric_id": library_id})
    mine = [u for u in uses.get("items", []) if u.get("experiment_id") == experiment_id]
    if len(mine) != 1:
        findings.append(f"L3: {len(mine)} uses name the experiment, expected 1")
    elif mine[0].get("differing_fields") != list(COPIED):
        findings.append(
            f"L3: differing_fields is {mine[0].get('differing_fields')!r},"
            f" expected {list(COPIED)!r}"
        )
    live.summary.append(
        f"Metric library: {USERS} users, {BUYERS} buyers, {len(findings)} findings"
    )
    _fail_on(findings, "the metric library use case")
