"""Checks one moment of a journey answer key against a running Controlvar, or
against the history plan the journey loaded (#2381).

    python tests/ground_truth/journey_check.py KEY --moment NAME \\
        --api-url URL --profile core|full [--plan FILE] [--ledger FILE] \\
        [--tail-started ISO --tail-ended ISO]

* **No default URL**: ``--api-url`` is required, and refused with a user, a
  path, a query or a fragment in it.
* **Credentials from the environment only**: the admin token from
  ``CONTROLVAR_JOURNEY_TOKEN`` (every read but evaluations) and the app's API
  key from ``CONTROLVAR_JOURNEY_API_KEY`` (flag evaluations), never from argv
  or a file. A moment read from the server needs the token, and the app key
  only when it has an ``evaluate`` row; one it needs that is missing, or
  either not printable ASCII, exits 2 before any connection. Each goes only
  into its request header; no output, URL or message carries either. No proxy
  or other setting is taken from the environment (``trust_env=False``).
* **GET only**: ``/api/v1/feature-flags/?search=``, ``/feature-flags/{id}``,
  ``/rollout-schedules/?feature_flag_id=``,
  ``/safety/feature-flags/{id}/config``,
  ``/audit-logs/entity/feature_flag/{id}``,
  ``/feature-flags/evaluate/{key}``, ``/experiments/?search=``,
  ``/results/{id}?use_cache=false``, ``/results/{id}/cuped``,
  ``/segments?limit=200`` and ``/results/{id}/segments/{segment_id}``. Each
  evaluation is recorded by the server as a flag evaluation (with its
  latency, and a rule match when one matched), as an app's are.
* **The experiment is found by name, then by key**: the experiments list
  searches names and descriptions, never keys, so the key's ``search``
  fragment is sent and exactly one listed item must have the key's ``key``.
  None, two or more, or a search that matched more than the page holds,
  exits 2 naming the count; the search alone is never trusted.
* **A segment is found by name, then by kind**: in one page of the segments
  list (``SEGMENT_PAGE``, the route's largest), exactly one item must have the
  row's name, and it must be an ``id_list`` segment. None, two or more, a
  rules segment, or a full page (the name may be on the next) exits 2 naming
  the count; an answer that is not a list exits 2 saying so.
* **Results are read uncached**: ``use_cache=false``, because the server
  keeps a computed answer for 5 minutes while the experiment runs and a day
  once it is paused, so a cached answer can predate the data. The sample
  ratio check is read from that answer. The CUPED and segment routes keep
  none.
* **Expected numbers come from the plan**: a moment with a ``results``,
  ``cuped``, ``srm`` or ``segment`` row needs ``--plan``, the history plan
  the journey loaded; what
  the server must answer is computed from it (``journey.expected``) before
  any connection, so a refused plan exits 2 having read nothing.
* **Paced** under 200 requests a minute (``MIN_INTERVAL``): the checker shares
  the dashboard's 300-a-minute counter.
* **Settling**: a moment with ``settle_seconds`` has its schedule re-read every
  ``SETTLE_INTERVAL`` seconds until its schedule rows pass or that time is
  up, then every row is read and judged once.
* An answer other than 200 (a 429 included) fails its row, naming the route
  and the status; no answer at all exits 4.
* ``--plan`` is required for a moment read from the history plan; ``--ledger``
  is read and refused as ``ground_truth.ledger`` refuses one. A ``daily``
  moment needs ``--tail-started`` and ``--tail-ended``.

Exit status: 0 every row passed (or the journey is not applicable on the
profile, for a stated reason), 1 a row failed, 2 refused (the key, the
arguments, the ledger, the plan, no single experiment with the key, or no
single ID-list segment with a row's name), 4 unreachable.

Imports the library, httpx and the standard library; nothing from ``backend``.
It puts its own directory on ``sys.path``, so ``python -I`` runs it.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import IO, Any
from urllib.parse import urlsplit

import httpx

# Its own directory first, so the library resolves under ``python -I``.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ground_truth import journey, ledger

TOKEN_VARIABLE = "CONTROLVAR_JOURNEY_TOKEN"
API_KEY_VARIABLE = "CONTROLVAR_JOURNEY_API_KEY"
EXIT_PASS = 0
EXIT_FAILED = 1
EXIT_REFUSED = 2
EXIT_UNREACHABLE = 4
#: The least time between two requests: 180 a minute, under 200.
MIN_INTERVAL = 60 / 180
#: Between two reads of a schedule that has not settled.
SETTLE_INTERVAL = 10.0
TIMEOUT = httpx.Timeout(30.0, connect=10.0)

FLAGS = "/api/v1/feature-flags/"
FLAG = "/api/v1/feature-flags/{id}"
SCHEDULES = "/api/v1/rollout-schedules/"
SAFETY = "/api/v1/safety/feature-flags/{id}/config"
AUDIT = "/api/v1/audit-logs/entity/feature_flag/{id}"
EVALUATE = "/api/v1/feature-flags/evaluate/{key}"
EXPERIMENTS = "/api/v1/experiments/"
RESULTS = "/api/v1/results/{id}"
CUPED = "/api/v1/results/{id}/cuped"
SEGMENTS = "/api/v1/segments"
SEGMENT_RESULTS = "/api/v1/results/{id}/segments/{segment_id}"
#: The segments one page of the list holds: the route's largest ``limit``.
SEGMENT_PAGE = 200
#: An id the checker puts in a path: what the server's UUIDs look like.
_ID = re.compile(r"[0-9A-Fa-f-]{1,64}")
#: What a credential may hold: a header value httpx can send as it is.
_CREDENTIAL = re.compile(r"[\x21-\x7e]{1,4096}")


class Unreachable(Exception):
    """A request got no answer; the message names the route only."""


class NotFound(Exception):
    """No single experiment has the key's key, or no single ID-list segment a
    row's name; the message gives the count."""


class Reader:
    """The reads one moment needs, each made once, paced, GET only."""

    def __init__(
        self,
        client: httpx.Client,
        flag_key: str | None,
        *,
        token: str,
        api_key: str,
        experiment: journey.Experiment | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._client = client
        self._flag_key = flag_key
        self._experiment = experiment
        self._token = token
        self._api_key = api_key
        self._clock = clock
        self._sleep = sleep
        self._last: float | None = None
        self._cache: dict[str, Any] = {}

    def _pace(self) -> None:
        if self._last is not None:
            wait = self._last + MIN_INTERVAL - self._clock()
            if wait > 0:
                self._sleep(wait)
        self._last = self._clock()

    def _get(
        self,
        route: str,
        path: str,
        *,
        headers: Mapping[str, str],
        params: Mapping[str, str] | None = None,
    ) -> Any:
        self._pace()
        try:
            response = self._client.get(path, params=params, headers=dict(headers))
        except httpx.TransportError as exc:
            raise Unreachable(
                f"GET {route} got no answer ({type(exc).__name__})"
            ) from None
        if response.status_code != 200:
            return journey.Unread(f"GET {route} answered {response.status_code}")
        try:
            return response.json()
        except ValueError:
            return journey.Unread(f"GET {route} answered no JSON")

    def _admin(
        self, route: str, path: str, params: Mapping[str, str] | None = None
    ) -> Any:
        return self._get(
            route,
            path,
            headers={"Authorization": f"Bearer {self._token}"},
            params=params,
        )

    def _once(self, name: str, read: Callable[[], Any]) -> Any:
        if name not in self._cache:
            self._cache[name] = read()
        return self._cache[name]

    def flag(self) -> Any:
        """The flag's own answer (``GET /feature-flags/{id}``), found by key."""
        return self._once("flag", self._read_flag)

    def _read_flag(self) -> Any:
        page = self._admin(FLAGS, FLAGS, {"search": self._flag_key})
        if isinstance(page, journey.Unread):
            return page
        items = page.get("items") if isinstance(page, dict) else None
        found = [
            item
            for item in (items if isinstance(items, list) else [])
            if isinstance(item, dict) and item.get("key") == self._flag_key
        ]
        if len(found) != 1:
            return journey.Unread(
                f"GET {FLAGS} lists {len(found)} flags with key {self._flag_key}"
            )
        flag_id = found[0].get("id")
        if not isinstance(flag_id, str) or not _ID.fullmatch(flag_id):
            return journey.Unread(f"GET {FLAGS} answered no flag id")
        body = self._admin(FLAG, FLAG.format(id=flag_id))
        if isinstance(body, dict):
            body = {**body, "id": flag_id}
        return body

    def _flag_id(self) -> str | journey.Unread:
        flag = self.flag()
        if isinstance(flag, journey.Unread):
            return flag
        if not isinstance(flag, dict):
            return journey.Unread(f"GET {FLAG} answered no object")
        return flag["id"]

    def schedule(self) -> Any:
        return self._once("schedule", self._read_schedule)

    def _read_schedule(self) -> Any:
        flag_id = self._flag_id()
        if isinstance(flag_id, journey.Unread):
            return flag_id
        page = self._admin(SCHEDULES, SCHEDULES, {"feature_flag_id": flag_id})
        if isinstance(page, journey.Unread):
            return page
        return journey.observe_schedule(
            page.get("items") if isinstance(page, dict) else None
        )

    def safety(self) -> Any:
        return self._once("safety", self._read_safety)

    def _read_safety(self) -> Any:
        flag_id = self._flag_id()
        if isinstance(flag_id, journey.Unread):
            return flag_id
        body = self._admin(SAFETY, SAFETY.format(id=flag_id))
        return (
            body if isinstance(body, journey.Unread) else journey.observe_safety(body)
        )

    def audit(self) -> Any:
        return self._once("audit", self._read_audit)

    def _read_audit(self) -> Any:
        schedule = self.schedule()
        if isinstance(schedule, journey.Unread):
            return schedule
        flag_id = self._flag_id()
        if isinstance(flag_id, journey.Unread):
            return flag_id
        entries = self._admin(AUDIT, AUDIT.format(id=flag_id))
        if isinstance(entries, journey.Unread):
            return entries
        return journey.observe_audit(entries, schedule.get("id"))

    def experiment_id(self) -> str | journey.Unread:
        """The id of the one experiment whose ``key`` is the key's, among
        those the name search lists; ``NotFound`` when there is not exactly
        one, or the search matched more than the page holds."""
        return self._once("experiment", self._read_experiment)

    def _read_experiment(self) -> str | journey.Unread:
        wanted = self._experiment
        page = self._admin(EXPERIMENTS, EXPERIMENTS, {"search": wanted.search})
        if isinstance(page, journey.Unread):
            return page
        items = page.get("items") if isinstance(page, dict) else None
        items = items if isinstance(items, list) else []
        found = [i for i in items if isinstance(i, dict) and i.get("key") == wanted.key]
        total = page.get("total") if isinstance(page, dict) else None
        if isinstance(total, int) and total > len(items):
            raise NotFound(
                f"GET {EXPERIMENTS} matched {total} experiments for search"
                f" {wanted.search!r}, more than its page of {len(items)}: the key's"
                " search must narrow it"
            )
        if len(found) != 1:
            raise NotFound(
                f"GET {EXPERIMENTS} lists {len(found)} experiments with key"
                f" {wanted.key} (search {wanted.search!r}); exactly one is needed"
            )
        experiment_id = found[0].get("id")
        if not isinstance(experiment_id, str) or not _ID.fullmatch(experiment_id):
            return journey.Unread(f"GET {EXPERIMENTS} answered no experiment id")
        return experiment_id

    def results(self) -> Any:
        return self._once("results", self._read_results)

    def _read_results(self) -> Any:
        experiment_id = self.experiment_id()
        if isinstance(experiment_id, journey.Unread):
            return experiment_id
        return self._admin(
            RESULTS, RESULTS.format(id=experiment_id), {"use_cache": "false"}
        )

    def cuped(self) -> Any:
        return self._once("cuped", self._read_cuped)

    def _read_cuped(self) -> Any:
        experiment_id = self.experiment_id()
        if isinstance(experiment_id, journey.Unread):
            return experiment_id
        return self._admin(CUPED, CUPED.format(id=experiment_id))

    def segment_id(self, name: str) -> str | journey.Unread:
        """The id of the one ID-list segment named *name*; ``NotFound`` when
        the list answers something other than a list, its page holds none or
        two with that name, the one it holds is a rules segment, or the page
        is full."""
        return self._once(f"segment {name}", lambda: self._read_segment(name))

    def _read_segment(self, name: str) -> str | journey.Unread:
        page = self._admin(SEGMENTS, SEGMENTS, {"limit": str(SEGMENT_PAGE)})
        if isinstance(page, journey.Unread):
            return page
        if not isinstance(page, list):
            raise NotFound(f"GET {SEGMENTS} answered no list")
        items = page
        if len(items) >= SEGMENT_PAGE:
            raise NotFound(
                f"GET {SEGMENTS} lists {len(items)} segments, a full page: the one"
                f" named {name!r} may be on the next"
            )
        named = [i for i in items if isinstance(i, dict) and i.get("name") == name]
        if len(named) != 1:
            raise NotFound(
                f"GET {SEGMENTS} lists {len(named)} segments named {name!r};"
                " exactly one is needed"
            )
        (found,) = named
        if found.get("kind") != "id_list":
            raise NotFound(
                f"GET {SEGMENTS} lists 1 segment named {name!r}, of kind"
                f" {found.get('kind')!r}: results are read for an id_list segment"
            )
        segment_id = found.get("id")
        if not isinstance(segment_id, str) or not _ID.fullmatch(segment_id):
            return journey.Unread(f"GET {SEGMENTS} answered no segment id")
        return segment_id

    def segment_results(self, name: str) -> Any:
        return self._once(
            f"segment results {name}", lambda: self._read_segment_results(name)
        )

    def _read_segment_results(self, name: str) -> Any:
        experiment_id = self.experiment_id()
        if isinstance(experiment_id, journey.Unread):
            return experiment_id
        segment_id = self.segment_id(name)
        if isinstance(segment_id, journey.Unread):
            return segment_id
        return self._admin(
            SEGMENT_RESULTS,
            SEGMENT_RESULTS.format(id=experiment_id, segment_id=segment_id),
        )

    def evaluate(self, user: str, context: Mapping[str, Any]) -> Any:
        params = {
            "user_id": user,
            "context": json.dumps(context, sort_keys=True, separators=(",", ":")),
        }
        body = self._get(
            EVALUATE,
            EVALUATE.format(key=self._flag_key),
            headers={"X-API-Key": self._api_key},
            params=params,
        )
        if isinstance(body, journey.Unread):
            return body
        return journey.observe_evaluate(body)

    def settle(self, moment: journey.Moment) -> None:
        """Re-read the schedule until the moment's schedule rows pass or its
        ``settle_seconds`` have passed: a background scheduler (the rollout
        scheduler's tick) may still be moving it. Bounded by the deadline;
        whatever the schedule says then is what is judged."""
        rows = [r for r in moment.rows if r.kind == "schedule"]
        if not moment.settle_seconds or not rows:
            return
        deadline = self._clock() + moment.settle_seconds
        while True:
            schedule = self.schedule()
            if isinstance(schedule, journey.Unread) or self._clock() >= deadline:
                return
            if all(journey.judge_row(r, schedule).passed for r in rows):
                return
            self._sleep(min(SETTLE_INTERVAL, max(deadline - self._clock(), 0.0)))
            self._cache.pop("schedule", None)

    def observe(self, moment: journey.Moment) -> dict[str, Any]:
        """Row id -> what the server answered, for every row of *moment*:
        the schedule first, settled when the moment says so, then the rest."""
        self.settle(moment)
        observations: dict[str, Any] = {}
        for row in moment.rows:
            if row.kind == "flag":
                flag = self.flag()
                observations[row.id] = (
                    flag
                    if isinstance(flag, journey.Unread)
                    else journey.observe_flag(flag)
                )
            elif row.kind == "schedule":
                observations[row.id] = self.schedule()
            elif row.kind == "safety_config":
                observations[row.id] = self.safety()
            elif row.kind == "audit":
                observations[row.id] = self.audit()
            elif row.kind == "evaluate":
                observations[row.id] = self.evaluate(
                    row.fields["user"], row.fields["context"]
                )
            elif row.kind == "results":
                body = self.results()
                observations[row.id] = (
                    body
                    if isinstance(body, journey.Unread)
                    else journey.observe_results(body, row)
                )
            elif row.kind == "cuped":
                body = self.cuped()
                observations[row.id] = (
                    body
                    if isinstance(body, journey.Unread)
                    else journey.observe_cuped(body, row)
                )
            elif row.kind == "srm":
                body = self.results()
                observations[row.id] = (
                    body
                    if isinstance(body, journey.Unread)
                    else journey.observe_srm(body, row)
                )
            elif row.kind == "segment":
                body = self.segment_results(row.fields["segment"])
                observations[row.id] = (
                    body
                    if isinstance(body, journey.Unread)
                    else journey.observe_segment(body, row)
                )
            else:
                observations[row.id] = journey.Unread(
                    f"a {row.kind} row is not read from the server"
                )
        return observations


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="journey_check.py",
        description="Check one moment of a journey answer key.",
    )
    parser.add_argument("key", help="the answer key (a TOML file)")
    parser.add_argument("--moment", required=True, help="the moment to check")
    parser.add_argument(
        "--api-url", required=True, help="the server's base URL (there is no default)"
    )
    parser.add_argument("--profile", required=True, choices=journey.PROFILES)
    parser.add_argument("--plan", help="the history plan, for a plan moment")
    parser.add_argument("--ledger", help="the live tail's ledger")
    parser.add_argument("--tail-started", help="when the live tail started (ISO 8601)")
    parser.add_argument("--tail-ended", help="when the live tail ended (ISO 8601)")
    return parser


def _url_ok(url: str) -> bool:
    try:
        parts = urlsplit(url)
        port_ok = parts.port is None or parts.port > 0
    except ValueError:
        return False
    return (
        parts.scheme in ("http", "https")
        and bool(parts.hostname)
        and parts.username is None
        and parts.password is None
        and parts.path in ("", "/")
        and not parts.query
        and not parts.fragment
        and port_ok
    )


def _moment_at(text: str) -> datetime | None:
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    transport: httpx.BaseTransport | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    out: IO[str] | None = None,
    err: IO[str] | None = None,
) -> int:
    out = sys.stdout if out is None else out
    err = sys.stderr if err is None else err
    environ = os.environ if environ is None else environ
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return EXIT_PASS if exc.code in (0, None) else EXIT_REFUSED

    def refuse(message: str) -> int:
        err.write(f"refused: {message}\n")
        return EXIT_REFUSED

    try:
        key = journey.load(args.key)
        moment = key.moment(args.moment)
    except journey.JourneyRefused as exc:
        return refuse(str(exc))
    if not _url_ok(args.api_url):
        return refuse(
            "--api-url is http(s)://host[:port], with no user, path, query or fragment"
        )
    if args.profile not in key.applies_to:
        report = journey.judge(key, moment, {}, profile=args.profile)
        out.writelines(line + "\n" for line in report.lines)
        return report.exit_code

    tail = None
    if (args.tail_started is None) != (args.tail_ended is None):
        return refuse("--tail-started and --tail-ended come together")
    if args.tail_started is not None:
        started, ended = _moment_at(args.tail_started), _moment_at(args.tail_ended)
        if started is None or ended is None or ended < started:
            return refuse(
                "--tail-started and --tail-ended are ISO 8601 times with a zone,"
                " the end not before the start"
            )
        tail = (started, ended)
    if moment.daily and tail is None:
        return refuse(
            f"moment {moment.name} is daily: give --tail-started and --tail-ended"
        )

    token = api_key = ""
    if moment.source == "api":
        token = environ.get(TOKEN_VARIABLE, "")
        needed = [(TOKEN_VARIABLE, token)]
        if any(row.kind == "evaluate" for row in moment.rows):
            api_key = environ.get(API_KEY_VARIABLE, "")
            needed.append((API_KEY_VARIABLE, api_key))
        missing = [name for name, value in needed if not value]
        if missing:
            return refuse(
                f"set {' and '.join(missing)}: the checker takes its credentials"
                " from the environment only"
            )
        unusable = [name for name, value in needed if not _CREDENTIAL.fullmatch(value)]
        if unusable:
            return refuse(
                f"{' and '.join(unusable)} must be printable ASCII with no spaces"
                " (the value is not shown)"
            )

    if args.ledger is not None:
        secrets = tuple(s for s in (token, api_key) if s)
        try:
            ledger.read_path(args.ledger, secrets=secrets)
        except ledger.LedgerRefused as exc:
            return refuse(f"the ledger is refused: {exc}")
        except (OSError, UnicodeDecodeError) as exc:
            return refuse(f"the ledger cannot be read ({type(exc).__name__})")

    expected_values: Mapping[str, Any] = {}
    if moment.source == "api" and moment.computed:
        if args.plan is None:
            return refuse(
                f"moment {moment.name} is checked against the history plan: give --plan"
            )
        try:
            with open(args.plan, encoding="utf-8") as stream:
                expected_values = journey.expected(key, moment, stream)
        except journey.JourneyRefused as exc:
            return refuse(f"the plan is refused: {exc}")
        except (OSError, UnicodeDecodeError) as exc:
            return refuse(f"the plan cannot be read ({type(exc).__name__})")

    if moment.source == "plan":
        if args.plan is None:
            return refuse(f"moment {moment.name} reads the history plan: give --plan")
        try:
            with open(args.plan, encoding="utf-8") as stream:
                shares = journey.plan_adoption(
                    stream, key.planted.version, expect=key.plan_start()
                )
        except journey.JourneyRefused as exc:
            return refuse(f"the plan is refused: {exc}")
        except (OSError, UnicodeDecodeError) as exc:
            return refuse(f"the plan cannot be read ({type(exc).__name__})")
        observations: Mapping[str, Any] = journey.observe_plan(moment, shares)
    elif moment.daily and tail is not None and journey.spans_two_dates(tail):
        observations = {}  # nothing is judged, so nothing is read
    else:
        with httpx.Client(
            base_url=args.api_url,
            transport=transport,
            timeout=TIMEOUT,
            follow_redirects=False,
            trust_env=False,
        ) as client:
            reader = Reader(
                client,
                key.flag,
                token=token,
                api_key=api_key,
                experiment=key.experiment,
                clock=clock,
                sleep=sleep,
            )
            try:
                observations = reader.observe(moment)
            except Unreachable as exc:
                err.write(f"unreachable: {exc}\n")
                return EXIT_UNREACHABLE
            except NotFound as exc:
                return refuse(str(exc))

    report = journey.judge(
        key,
        moment,
        observations,
        profile=args.profile,
        tail=tail,
        expected_values=expected_values,
    )
    out.writelines(line + "\n" for line in report.lines)
    return report.exit_code


if __name__ == "__main__":
    sys.exit(main())
