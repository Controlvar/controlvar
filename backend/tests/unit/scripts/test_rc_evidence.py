"""``scripts/rc_evidence.py`` reads a release candidate's runs back and says
PASS only when every one of them is there and passed (#1142).

Every GitHub and registry answer here is a fixture, made up: a fake ``gh``
that answers the GETs the verifier makes from a dict, and writes artifact files
for ``gh run download``, and a fake fetch for PyPI's and npm's JSON and
tarballs. A good world passes; each FAIL path changes one thing in it and the
verdict must turn to FAIL with the problem named. Nothing here reaches GitHub
or a registry, and no test asserts a time.
"""

from __future__ import annotations

import base64
import contextlib
import copy
import functools
import hashlib
import http.client
import importlib.util
import io
import json
import os
import pathlib
import subprocess
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import urllib.response
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]
SCRIPT = REPO_ROOT / "scripts" / "rc_evidence.py"


def _load():
    spec = importlib.util.spec_from_file_location("rc_evidence_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


rc = _load()

TAG = "v0.30.0"
#: GITHUB_REPOSITORY, as conftest.py sets it for every test here.
REPO = "Controlvar/controlvar"
RC = "a1" * 20
OLD = "b2" * 20
COMMIT_TIME = "2026-11-01T10:00:00Z"
LATER = "2026-11-01T11:00:00Z"
TARGET_FN = "test:backend/tests/unit/x/test_alpha.py::test_one"
TARGET_PARAM = "test:backend/tests/unit/x/test_alpha.py::test_many"
TARGET_METHOD = "test:backend/tests/unit/x/test_alpha.py::TestK::test_two"
TARGET_FILE = "test:backend/tests/unit/x/test_beta.py"
JEST_FN = "test:frontend/src/tests/alpha.test.tsx::renders the card"
JEST_FILE = "test:frontend/src/tests/beta.test.tsx"
SDK_PY = "test:sdk/python/tests/test_client.py::TestFlags::test_maps_the_flag"
SDK_JS = "test:sdk/js/__tests__/client.test.ts::maps the flag"
DEMO_JEST = "test:demo/shoplab/src/__tests__/search.test.tsx::flag on: fuzzy engine"
DEMO_SIM = "test:demo/streampulse/simulator/test_story.py::test_the_story_runs"
SDK_GO = "test:sdk/go/client_test.go::TestClient_Flags"
SDK_JAVA = "test:sdk/java/core/src/test/java/ClientTest.java"
JS_NAME, PY_NAME = "@controlvar/js-sdk", "controlvar"
#: The commits the SDK tags name: older than the RC, as a release that
#: publishes no new SDK version finds them.
TAG_COMMITS = {"js": "d4" * 20, "python": "e5" * 20}
#: Made-up git tree ids of sdk/js and sdk/python.
TREES = {"js": "f6" * 20, "python": "a7" * 20}
JS_VERSION = PY_VERSION = "0.1.1"
WHEEL = f"controlvar-{PY_VERSION}-py3-none-any.whl"
SDIST = f"controlvar-{PY_VERSION}.tar.gz"
TGZ = f"controlvar-js-sdk-{JS_VERSION}.tgz"
#: Made-up package files: what sdk-release.yml built and recorded.
FILES = {
    WHEEL: b"a made-up wheel",
    SDIST: b"a made-up sdist",
    TGZ: b"a made-up npm tarball",
}
PYPI_URL = "https://pypi.org/pypi/controlvar/json"
NPM_URL = "https://registry.npmjs.org/@controlvar%2fjs-sdk"
TARBALL_URL = f"https://registry.npmjs.org/{JS_NAME}/-/js-sdk-{JS_VERSION}.tgz"
#: Token-shaped, made up at run time: gitleaks scans every pushed commit, so
#: no token-shaped literal is in this file. WORLD_TOKEN is the run's GH_TOKEN.
WORLD_TOKEN = "gh" + "s_" + "W0r" * 12
FAKE_TOKEN = "gh" + "s_" + "Q7x" * 12
OTHER_TOKEN = "github" + "_pat_" + "Zz9" * 20
#: Where GitHub's API sends a log read, and the signature its URL carries.
LOG_API = f"https://api.github.com/repos/{REPO}/actions/jobs/"
STORAGE_HOST = "productionresultssa3.blob.core.windows.net"
SIGNATURE = "Ab3" * 15


def signed_url(job_id: int) -> str:
    return (
        f"https://{STORAGE_HOST}/actions-results/x/{job_id}"
        "?sv=2025-11-05&se=2026-11-05T05%3A30%3A00Z&sp=r&sig=" + SIGNATURE
    )


GOOD_DESCRIPTION = {
    "PyPI": (
        "# controlvar\n\nThe Python client. See the"
        " [guide](https://docs.controlvar.com/sdk/python/).\n\n"
        f"```bash\npip install controlvar=={PY_VERSION}\n```\n\n"
        "```bash\n# from a clone\npip install -e sdk/python\n```\n"
    ),
    "npm": (
        "# @controlvar/js-sdk\n\nSee the"
        " [guide](https://docs.controlvar.com/sdk/javascript/).\n\n"
        f"```bash\nnpm install @controlvar/js-sdk@{JS_VERSION}\n```\n"
    ),
}
TAG_OBJECT = "c3" * 20
JOURNEYS = ("alpha-guide", "beta-guide")
DEMO_JOURNEYS = ("demo-tour",)


def _run(
    run_id: int,
    workflow: str,
    *,
    event: str = "workflow_dispatch",
    ref: str = TAG,
    sha: str = RC,
    status: str = "completed",
    conclusion: str = "success",
    attempt: int = 1,
    created: str = LATER,
    updated: Optional[str] = None,
    title: str = "",
) -> Dict[str, Any]:
    return {
        "id": run_id,
        "event": event,
        "head_branch": ref,
        "head_sha": sha,
        "status": status,
        "conclusion": conclusion if status == "completed" else None,
        "run_attempt": attempt,
        "created_at": created,
        "updated_at": updated or created,
        "html_url": f"https://github.com/Controlvar/controlvar/actions/runs/{run_id}",
        "display_title": title or workflow,
    }


def _job(name: str, conclusion: str = "success", status: str = "completed"):
    return {"name": name, "status": status, "conclusion": conclusion, "html_url": ""}


#: A JUnit outcome as a shard report's ``ran`` record gives it.
SHARD_OUTCOME = {
    "passed": "passed",
    "failed": "failed",
    "errored": "error",
    "skipped": "skipped",
}


def _node(case: Tuple[str, ...]) -> str:
    """A made-up node id for a case: a shard report's ids need only be the
    same in every shard."""
    return f"{case[0]}::{case[1]}"


def _junit(cases: List[Tuple[str, ...]]) -> str:
    """A JUnit report of (classname, name, outcome[, jest's own title])."""
    body = []
    for classname, name, outcome, *title in cases:
        inner = {
            "passed": "",
            "failed": '<failure message="assert 1 == 2">boom</failure>',
            "errored": '<error message="fixture failed">trace</error>',
            "skipped": '<skipped type="pytest.skip" message="no reason"/>',
        }[outcome]
        own = f' title="{title[0]}"' if title else ""
        body.append(
            f'<testcase classname="{classname}" name="{name}"{own}>{inner}</testcase>'
        )
    return (
        '<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite name="pytest">'
        + "".join(body)
        + "</testsuite></testsuites>"
    )


#: (file, full name, outcome, own title), as jest_junit writes them.
JEST_CASES = [
    (
        "frontend/src/tests/alpha.test.tsx",
        "Alpha renders the card",
        "passed",
        "renders the card",
    ),
    (
        "frontend/src/tests/alpha.test.tsx",
        "Alpha renders the cards list",
        "passed",
        "renders the cards list",
    ),
    ("frontend/src/tests/beta.test.tsx", "Beta loads", "passed", "loads"),
]
#: The cases the new suites report, holding the SDK and demo targets.
SUITE_CASES = {
    "sdk-python.xml": [
        ("sdk.python.tests.test_client.TestFlags", "test_maps_the_flag", "passed"),
        ("sdk.python.tests.test_client.TestFlags", "test_other", "passed"),
    ],
    "sdk-js.xml": [
        (
            "sdk/js/__tests__/client.test.ts",
            "Client maps the flag",
            "passed",
            "maps the flag",
        ),
    ],
    "demo-shoplab.xml": [
        (
            "demo/shoplab/src/__tests__/search.test.tsx",
            "Search flag on: fuzzy engine",
            "passed",
            "flag on: fuzzy engine",
        ),
    ],
    "demo-streampulse-simulator.xml": [
        ("demo.streampulse.simulator.test_story", "test_the_story_runs", "passed"),
    ],
    # The browser suite's two Playwright projects, as playwright_junit writes
    # them: the spec's repository path, the full name and the own title.
    "journeys.xml": [
        (
            "frontend/tests/e2e/sign-in.journey.spec.ts",
            "signing in › an analyst signs in",
            "passed",
            "an analyst signs in",
        ),
    ],
    "page-runtime.xml": [
        (
            "frontend/tests/e2e/runtime/apply.runtime.spec.ts",
            "applying › every operation applies",
            "passed",
            "every operation applies",
        ),
    ],
}
#: The Playwright JSON reports regenerate.py wrote, and the JUnit golden of
#: the real one; the probe's reports are of a copy at PROBE_ROOT, the real
#: one of GitHub's runner's checkout.
REPORTS = pathlib.Path(__file__).resolve().parent / "playwright_reports"
PROBE_ROOT = pathlib.Path("/work/controlvar")
RUNNER_ROOT = pathlib.Path("/home/runner/work/controlvar/controlvar")
#: The probe's spec, which every outcome in outcomes.json is a test of.
OUTCOMES = "frontend/tests/e2e/runtime/outcomes.runtime.spec.ts"
GOOD_CASES = [
    ("backend.tests.unit.x.test_alpha", "test_one", "passed"),
    ("backend.tests.unit.x.test_alpha", "test_many[a]", "passed"),
    ("backend.tests.unit.x.test_alpha", "test_many[b]", "passed"),
    ("backend.tests.unit.x.test_alpha.TestK", "test_two", "passed"),
    ("backend.tests.unit.x.test_beta", "test_first", "passed"),
    ("backend.tests.unit.x.test_beta.TestB", "test_second", "passed"),
]


class World:
    """A made-up release: every run the verifier reads, at the tag, green."""

    def __init__(self, tmp: pathlib.Path):
        self.tmp = tmp
        self.api: Dict[str, Any] = {}
        self.artifacts: Dict[Tuple[int, str], Dict[str, str]] = {}
        self.calls: List[List[str]] = []
        self.ids: Dict[str, int] = {}
        self.api[f"git/ref/tags/{TAG}"] = {"object": {"type": "commit", "sha": RC}}
        self.api[f"commits/{RC}"] = {"commit": {"committer": {"date": COMMIT_TIME}}}
        self.api[f"git/matching-refs/heads/{TAG}"] = []
        self.runs_db: Dict[str, List[Dict[str, Any]]] = {}
        for number, workflow in zip(range(len(rc.WORKFLOWS)), rc.WORKFLOWS):
            run_id = 1000 + number
            self.ids[workflow.file] = run_id
            event = workflow.event
            ref = TAG if workflow.at_tag else "main"
            self.set_runs(
                workflow.file, [_run(run_id, workflow.file, event=event, ref=ref)]
            )
            names = list(rc.REQUIRED_JOBS.get(workflow.file, ("build", "test")))
            jobs = [_job(n) for n in names]
            jobs += [
                _job(n, "skipped") for (w, n) in rc.ALLOWED_SKIPS if w == workflow.file
            ]
            self.set_jobs(run_id, jobs)
        journeys = self.ids["docs-journeys.yml"]
        self.verdicts = {
            rc.JOURNEY_VERDICTS: {
                "date": "2026-11-01",
                "sha": RC,
                "run_link": "",
                "published": {"ref": TAG, "sha": RC},
                "journeys": {j: {"word": "PASS", "step": 0} for j in JOURNEYS},
            },
            rc.DEMO_VERDICTS: {
                "date": "2026-11-01",
                "sha": RC,
                "run_link": "",
                "published": {"ref": "", "sha": ""},
                "journeys": {j: {"word": "PASS", "step": 0} for j in DEMO_JOURNEYS},
            },
        }
        #: The docs-journeys run's artifact list as a test sets it; None lists
        #: each verdicts artifact the world holds (one whose download fails
        #: included) and the run directory, as a run does.
        self.listing: Optional[Dict[str, Any]] = None
        self.listing_fails = False
        self.cases = list(GOOD_CASES)
        self.jest_cases = list(JEST_CASES)
        self.report_cases = copy.deepcopy(SUITE_CASES)
        self.suite_reports: Dict[str, Optional[str]] = {}
        #: A shard report's text in place of the good one, by its file name;
        #: None leaves it out.
        self.shard_reports: Dict[str, Optional[str]] = {}
        self.root = tmp / "tree"
        (self.root / rc.JOURNEYS).mkdir(parents=True)
        for name in JOURNEYS + DEMO_JOURNEYS:
            (self.root / rc.JOURNEYS / f"{name}.yaml").write_text("guide: x\n")
        self.registry = rc.Registry(
            [],
            pending=0,
            deferred=24,
            untested=0,
            targets=[
                (TARGET_FN, "docs/a.md"),
                (TARGET_PARAM, "docs/a.md"),
                (TARGET_METHOD, "docs/a.md"),
                (TARGET_FILE, "docs/b.md"),
                (JEST_FN, "docs/c.md"),
                (JEST_FILE, "docs/c.md"),
                (SDK_PY, "docs/sdk/python.md"),
                (SDK_JS, "docs/sdk/javascript.md"),
                (DEMO_JEST, "demo/shoplab/README.md"),
                (DEMO_SIM, "demo/streampulse/README.md"),
                (SDK_GO, "docs/sdk/go.md"),
                (SDK_JAVA, "docs/sdk/java.md"),
            ],
            report=["documents in scope: 2"],
        )
        self.head = RC
        self.staging: Optional[pathlib.Path] = None
        self.logs: Dict[str, str] = {}
        self.web: Dict[str, bytes] = {}
        self.fetched: List[str] = []
        #: Each GET of a job's log, hop by hop: (url, headers).
        self.sent: List[Tuple[str, Dict[str, str]]] = []
        #: Answers that replace the good ones, by job id: hop 1 (GitHub's API)
        #: and hop 2 (the storage), each (status, headers, body).
        self.hop1: Dict[int, Tuple[int, Dict[str, str], bytes]] = {}
        self.hop2: Dict[int, Tuple[int, Dict[str, str], bytes]] = {}
        self.release_ids = {"js": 3000, "python": 3001}
        self.build_ids = {"js": 4000, "python": 4001}
        self.manifests = {"js": (JS_NAME, JS_VERSION), "python": (PY_NAME, PY_VERSION)}
        self.recorded = dict(FILES)
        self.published = dict(FILES)
        self.descriptions = dict(GOOD_DESCRIPTION)
        self.latest = {"js": JS_VERSION, "python": PY_VERSION}
        self.integrity: Optional[str] = None
        #: sdk/<name>'s tree id at each commit: the RC's equals each tag's.
        self.trees = {commit: dict(TREES) for commit in (RC, *TAG_COMMITS.values())}
        for sdk, commit in TAG_COMMITS.items():
            self.api[f"git/ref/tags/sdk/{sdk}/v{self.manifests[sdk][1]}"] = {
                "object": {"type": "commit", "sha": commit}
            }
        self.set_runs(
            rc.SDK_RELEASE,
            [
                _run(
                    self.release_ids[sdk],
                    rc.SDK_RELEASE,
                    event="push",
                    ref=f"sdk/{sdk}/v{self.manifests[sdk][1]}",
                    sha=TAG_COMMITS[sdk],
                )
                for sdk in ("js", "python")
            ],
        )
        for sdk, package in rc.PACKAGES.items():
            other = rc.PACKAGES["python" if sdk == "js" else "js"]
            jobs = [_job(rc.RESOLVE_JOB), _job(package.build_job)]
            jobs[1]["id"] = self.build_ids[sdk]
            jobs += [
                _job(package.publish_job),
                _job(other.build_job, "skipped"),
                _job(other.publish_job, "skipped"),
                _job("verify the Go module", "skipped"),
            ]
            self.set_jobs(self.release_ids[sdk], jobs)

    # -- editing the world ------------------------------------------------------
    def set_runs(self, workflow: str, runs: List[Dict[str, Any]]) -> None:
        self.runs_db[workflow] = runs

    def runs(self, workflow: str) -> List[Dict[str, Any]]:
        return self.runs_db[workflow]

    def add_run(self, workflow: str, run: Dict[str, Any]) -> None:
        self.runs_db.setdefault(workflow, []).append(run)

    def list_runs(self, path: str) -> Dict[str, Any]:
        """A workflow's runs as GitHub lists them: filtered by head_sha, event
        and created (>=), newest first, per_page to a page. A run marked
        "stray" is listed whatever head_sha asks: what the check of each run's
        commit is there for."""
        workflow = path.split("/")[2]
        query = urllib.parse.parse_qs(path.split("?", 1)[1])
        found = list(self.runs_db.get(workflow, []))
        if "head_sha" in query:
            found = [
                r
                for r in found
                if r["head_sha"] == query["head_sha"][0] or r.get("stray")
            ]
        if "branch" in query:
            found = [r for r in found if r["head_branch"] == query["branch"][0]]
        if "event" in query:
            found = [r for r in found if r["event"] == query["event"][0]]
        if "created" in query:
            assert query["created"][0].startswith(">=")
            moment = rc._time(query["created"][0][2:])
            found = [r for r in found if rc._time(r["created_at"]) >= moment]
        found.sort(key=lambda r: (r["created_at"], r["id"]), reverse=True)
        size = int(query["per_page"][0])
        page = int(query.get("page", ["1"])[0])
        return {
            "total_count": len(found),
            "workflow_runs": found[(page - 1) * size : page * size],
        }

    def set_jobs(self, run_id: int, jobs: List[Dict[str, Any]]) -> None:
        self.api[f"actions/runs/{run_id}/jobs?filter=latest&per_page=100"] = {
            "total_count": len(jobs),
            "jobs": jobs,
        }

    def jobs(self, workflow: str) -> List[Dict[str, Any]]:
        return self.api[
            f"actions/runs/{self.ids[workflow]}/jobs?filter=latest&per_page=100"
        ]["jobs"]

    def counted(self, workflow: str) -> Dict[str, Any]:
        return next(r for r in self.runs(workflow) if r["id"] == self.ids[workflow])

    def with_staging(self) -> pathlib.Path:
        """A green staging deploy of the tag and its private checks."""
        deploy = _run(
            7000,
            "deploy.yml",
            ref="main",
            sha=OLD,
            created="2026-11-02T09:00:00Z",
            updated="2026-11-02T09:30:00Z",
            title=f"Deploy {TAG} (full) to staging",
        )
        older = _run(
            6999,
            "deploy.yml",
            ref="main",
            sha=OLD,
            created="2026-10-20T09:00:00Z",
            title="Deploy v0.29.0 (full) to staging",
        )
        self.set_runs("deploy.yml", [deploy, older])
        synthetic = [
            _run(
                7100 + n,
                "synthetic.yml",
                event="schedule",
                ref="main",
                sha=OLD,
                created=f"2026-11-02T1{n}:17:00Z",
            )
            for n in range(3)
        ]
        synthetic.append(
            _run(
                7090,
                "synthetic.yml",
                event="schedule",
                ref="main",
                sha=OLD,
                conclusion="failure",
                created="2026-11-02T08:47:00Z",
            )
        )
        self.set_runs("synthetic.yml", synthetic)
        staging = self.tmp / "staging-private"
        staging.mkdir()
        (staging / "live-target-group.txt").write_text(
            "ok: green is live; deploy with -c api_live_target_group=green\n"
        )
        (staging / "live-image-version.txt").write_text("0.30.0\n")
        (staging / "read-only-checks.md").write_text("- the listed read-only checks\n")
        self.staging = staging
        return staging

    def release_run(self, sdk: str) -> Dict[str, Any]:
        return next(
            r for r in self.runs(rc.SDK_RELEASE) if r["id"] == self.release_ids[sdk]
        )

    def release_jobs(self, sdk: str) -> List[Dict[str, Any]]:
        return self.api[
            f"actions/runs/{self.release_ids[sdk]}/jobs?filter=latest&per_page=100"
        ]["jobs"]

    def build_log(self, sdk: str) -> str:
        """The build job's log: what its record step printed, among the rest."""
        stamp = "2026-11-01T10:20:{:02d}.1234567Z "
        lines = ["Current runner version: '2.0'", "Run set -euo pipefail"]
        if sdk == "python":
            listed = [
                f"{hashlib.sha256(self.recorded[n]).hexdigest()}  {n}"
                for n in (WHEEL, SDIST)
            ]
            listing = "".join(line + "\n" for line in listed)
            lines += listed
            lines.append(f"digest {hashlib.sha256(listing.encode()).hexdigest()}")
        else:
            lines.append(f"{hashlib.sha256(self.recorded[TGZ]).hexdigest()}  {TGZ}")
        lines.append("SHA256 digest of uploaded artifact is " + "e" * 64)
        return "\ufeff" + "".join(
            stamp.format(n) + line + "\n" for n, line in zip(range(len(lines)), lines)
        )

    def registry_answer(self, url: str) -> Optional[bytes]:
        if url in self.web:
            return self.web[url]
        if url == PYPI_URL:
            return json.dumps(
                {
                    "info": {
                        "name": PY_NAME,
                        "version": self.latest["python"],
                        "description": self.descriptions["PyPI"],
                    },
                    "urls": [
                        {
                            "filename": n,
                            "digests": {
                                "sha256": hashlib.sha256(self.published[n]).hexdigest()
                            },
                        }
                        for n in (WHEEL, SDIST)
                        if n in self.published
                    ],
                }
            ).encode()
        if url == NPM_URL:
            tarball = self.published[TGZ]
            integrity = (
                self.integrity
                or "sha512-"
                + base64.b64encode(hashlib.sha512(tarball).digest()).decode()
            )
            return json.dumps(
                {
                    "name": JS_NAME,
                    "dist-tags": {"latest": self.latest["js"]},
                    "readme": self.descriptions["npm"],
                    "versions": {
                        JS_VERSION: {
                            "dist": {"integrity": integrity, "tarball": TARBALL_URL}
                        }
                    },
                }
            ).encode()
        if url == TARBALL_URL:
            return self.published[TGZ]
        return None

    def fetch(self, url: str) -> bytes:
        self.fetched.append(url)
        answer = self.registry_answer(url)
        if answer is None:
            raise rc.FetchError(f"GET {url}: HTTPError 404")
        return answer

    # -- a job's log, over HTTP (read_job_log) ------------------------------------
    def log_text(self, job_id: int) -> Optional[str]:
        """The log the world holds for a job: world.logs, else a build job's."""
        if f"actions/jobs/{job_id}/logs" in self.logs:
            return self.logs[f"actions/jobs/{job_id}/logs"]
        for sdk, build_id in self.build_ids.items():
            if job_id == build_id:
                return self.build_log(sdk)
        return None

    def send(
        self, url: str, headers: Mapping[str, str]
    ) -> Tuple[int, Dict[str, str], bytes]:
        """GitHub's API answers 302 to a signed storage URL; the storage
        answers the log. Every request is kept, headers and all."""
        self.sent.append((url, dict(headers)))
        if url.startswith(LOG_API) and url.endswith("/logs"):
            job_id = int(url[len(LOG_API) : -len("/logs")])
            if job_id in self.hop1:
                return self.hop1[job_id]
            if self.log_text(job_id) is None:
                return 404, {}, b'{"message":"Not Found","status":"404"}'
            return 302, {"Location": signed_url(job_id)}, b""
        assert url.startswith(f"https://{STORAGE_HOST}/"), url
        job_id = int(url.split("/")[-1].split("?")[0])
        if job_id in self.hop2:
            return self.hop2[job_id]
        text = self.log_text(job_id)
        assert text is not None, url
        return 200, {"Content-Type": "text/plain"}, text.encode("utf-8")

    # -- the fake gh -------------------------------------------------------------
    def gh(self, args: List[str]) -> str:
        self.calls.append(list(args))
        if args[0] == "api":
            assert len(args) == 2, f"only a plain GET is made: {args}"
            prefix = f"repos/{REPO}/"
            assert args[1].startswith(prefix)
            path = args[1][len(prefix) :]
            # T174: gh exits 1 on a log read under a workflow's token.
            assert not path.endswith("/logs"), f"a log is never read through gh: {args}"
            if path.startswith("actions/workflows/") and "/runs?" in path:
                return json.dumps(self.list_runs(path))
            journeys_run = self.ids["docs-journeys.yml"]
            if path == f"actions/runs/{journeys_run}/artifacts?per_page=100":
                if self.artifact_listing is None:
                    raise rc.GhError(f"gh api {path} failed (exit 1)")
                return json.dumps(self.artifact_listing)
            if path.startswith("contents/sdk?ref="):
                trees = self.trees.get(path.split("=", 1)[1])
                if trees is None:
                    raise rc.GhError(f"gh api {path} failed (exit 1)")
                return json.dumps(
                    [{"name": n, "type": "dir", "sha": t} for n, t in trees.items()]
                    + [{"name": "README.md", "type": "file", "sha": "0" * 40}]
                )
            for sdk, package in rc.PACKAGES.items():
                if path == f"contents/{package.manifest}?ref={RC}":
                    name, version = self.manifests[sdk]
                    if sdk == "js":
                        text = json.dumps({"name": name, "version": version})
                    else:
                        text = f'[project]\nname = "{name}"\nversion = "{version}"\n'
                    encoded = base64.encodebytes(text.encode()).decode()
                    return json.dumps({"encoding": "base64", "content": encoded})
            if path not in self.api:
                raise rc.GhError(f"gh api {path} failed (exit 1)")
            return json.dumps(self.api[path])
        if args[:2] == ["run", "download"]:
            run_id = int(args[2])
            name = args[args.index("-n") + 1]
            dest = pathlib.Path(args[args.index("-D") + 1])
            files = self.artifact(run_id, name)
            if files is None:
                raise rc.GhError("gh run download failed (exit 1)")
            for file_name, text in files.items():
                (dest / file_name).write_text(text)
            return ""
        raise AssertionError(f"not a read: gh {args}")

    @property
    def artifact_listing(self) -> Optional[Dict[str, Any]]:
        if self.listing_fails:
            return None
        if self.listing is not None:
            return self.listing
        run_id = self.ids["docs-journeys.yml"]
        names = list(self.verdicts) + [f"docs-journeys-{run_id}"]
        return {
            "total_count": len(names),
            "artifacts": [{"name": n, "expired": False} for n in names],
        }

    def artifact(self, run_id: int, name: str) -> Optional[Dict[str, str]]:
        if (run_id, name) in self.artifacts:
            return self.artifacts[(run_id, name)]
        if run_id == self.ids["docs-journeys.yml"] and name in self.verdicts:
            data = self.verdicts[name]
            return None if data is None else {"verdicts.json": json.dumps(data)}
        if run_id == self.ids["rc-evidence.yml"]:
            for leg in rc.LEGS:
                if name == rc.JUNIT_ARTIFACT.format(leg):
                    return self.leg_files(leg)
        return None

    def sharded_cases(self, leg: Any) -> List[Tuple[str, ...]]:
        """The cases of a shard's sharded session: unit's are ``self.cases``
        and integration's eight made-up ones, dealt out over the shards."""
        (session,) = [i for i in leg.sessions if i.shard]
        if session.report in self.report_cases:
            return self.report_cases[session.report]
        if leg.suite == "unit":
            every = self.cases
        else:
            every = [
                (f"backend.tests.{leg.suite}.test_w", f"test_{k}", "passed")
                for k in range(2 * leg.of)
            ]
        return [c for k, c in enumerate(every) if k % leg.of == leg.shard - 1]

    def shard_doc(self, name: str) -> Dict[str, Any]:
        """A shard's report as backend/tests/shard.py writes it, over the
        cases its JUnit holds: every shard of the suite collected them all."""
        leg = rc.LEGS[name]
        (session,) = [i for i in leg.sessions if i.shard]
        siblings = [g for g in rc.LEGS.values() if g.suite == leg.suite]
        collected = sorted(_node(c) for g in siblings for c in self.sharded_cases(g))
        mine = self.sharded_cases(leg)
        return {
            "version": 1,
            "suite": " ".join(sorted(session.roots)),
            "shard": leg.shard,
            "of": leg.of,
            "collected": collected,
            "selected": sorted(_node(c) for c in mine),
            "markexpr": "",
            "keyword": "",
            "deselect": [],
            # As pytest records --ignore: the argument as given.
            "ignore": [
                a[len("--ignore=") :] for a in session.args if a.startswith("--ignore=")
            ],
            "ignore_glob": [],
            "last_failed": False,
            "pre_deselected": 0,
            "unannounced": [],
            "fabricated": [],
            "disabled_plugins": ["cov"],
            "autoload_disabled": False,
            "collect_errors": [],
            "ran": [
                {
                    "nodeid": _node(c),
                    "outcome": SHARD_OUTCOME[c[2]],
                    "skip_reason": "no reason" if c[2] == "skipped" else None,
                }
                for c in mine
            ],
        }

    def leg_files(self, name: str) -> Dict[str, str]:
        """What one leg's job uploads: its JUnit reports, and a shard's report."""
        leg = rc.LEGS[name]
        files = {}
        for number, invocation in zip(range(len(leg.sessions)), leg.sessions):
            if invocation.report in self.suite_reports:
                text = self.suite_reports[invocation.report]
                if text is not None:
                    files[invocation.report] = text
                continue
            if leg.suite == "frontend":
                cases = self.jest_cases
            elif invocation.shard:
                cases = self.sharded_cases(leg)
            elif invocation.report in self.report_cases:
                cases = self.report_cases[invocation.report]
            elif invocation.runner == "jest":
                cases = [(f"{invocation.cwd}/x.test.ts", "it works", "passed")]
            else:
                cases = [(f"backend.tests.{name}.test_{number}", "test_ok", "passed")]
            files[invocation.report] = _junit(cases)
        if leg.shard:
            if leg.shard_report in self.shard_reports:
                text = self.shard_reports[leg.shard_report]
                if text is not None:
                    files[leg.shard_report] = text
            else:
                files[leg.shard_report] = json.dumps(self.shard_doc(name))
        return files

    def junit_dir(self) -> pathlib.Path:
        """The reports as rc-evidence.yml's verify job has them, merged."""
        directory = self.tmp / "junit-here"
        directory.mkdir(exist_ok=True)
        for leg in rc.LEGS:
            for name, text in self.leg_files(leg).items():
                (directory / name).write_text(text)
        return directory

    # -- running the verifier ---------------------------------------------------
    def main(
        self,
        *extra: str,
        out: Optional[pathlib.Path] = None,
        gh: Optional[Callable[[List[str]], str]] = None,
        send: Optional[rc.Send] = None,
    ) -> Tuple[int, str]:
        out = out or self.tmp / "out"
        argv = [TAG, "--root", str(self.root), "--out", str(out), *extra]
        if self.staging is not None:
            argv += ["--staging", str(self.staging)]

        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = rc.main(
                argv,
                gh=gh or self.gh,
                head_of=lambda root: self.head,
                registry=lambda root: copy.deepcopy(self.registry),
                fetch=self.fetch,
                environ={**os.environ, "GH_TOKEN": WORLD_TOKEN},
                send=send or self.send,
            )
        return code, buffer.getvalue()

    def in_workflow(self, *extra: str) -> Tuple[int, str]:
        """As the verify job runs it: this run, its own reports."""
        this = self.ids["rc-evidence.yml"]
        counted = self.counted("rc-evidence.yml")
        counted["status"], counted["conclusion"] = "in_progress", None
        jobs = [j for j in self.jobs("rc-evidence.yml") if j["name"] != rc.VERIFY_JOB]
        self.set_jobs(this, jobs + [_job(rc.VERIFY_JOB, None, "in_progress")])
        return self.main(
            "--junit", str(self.junit_dir()), "--this-run", str(this), *extra
        )


@pytest.fixture
def world(tmp_path) -> World:
    return World(tmp_path)


def _fails(world: World, *needles: str, extra: Tuple[str, ...] = ()) -> str:
    code, text = world.main(*extra)
    assert code == 1, text
    assert text.rstrip().endswith("RC EVIDENCE: FAIL"), text
    for needle in needles:
        assert needle in text, f"{needle!r} not in:\n{text}"
    return text


# ---------------------------------------------------------------------------
# PASS, and what a PASS leaves behind
# ---------------------------------------------------------------------------
def test_a_green_release_passes_and_archives_what_it_read(world):
    out = world.tmp / "record"
    code, text = world.main(out=out)
    assert code == 0, text
    assert text.splitlines()[-1] == "RC EVIDENCE: PASS"
    assert "| docs-journeys.yml |" in text and "counted" in text
    # PE 15: the verdicts and reports it judged, in its own (90-day) record.
    assert (out / "rc-evidence.md").read_text() == text
    record = json.loads((out / "runs.json").read_text())
    assert record["sha"] == RC and all(c["ok"] for c in record["checks"])
    for artifact in (rc.JOURNEY_VERDICTS, rc.DEMO_VERDICTS):
        assert json.loads((out / "verdicts" / artifact / "verdicts.json").read_text())
    for name, leg in rc.LEGS.items():
        for session in leg.sessions:
            assert (out / "junit" / session.report).is_file(), name
        if leg.shard:
            assert (out / "junit" / leg.shard_report).is_file(), name
    assert "each ran exactly once" in text


def test_the_verify_job_passes_on_its_own_run_and_reports(world):
    code, text = world.in_workflow()
    assert code == 0, text
    assert "this run" in text


def test_it_only_reads(world):
    """Every gh call is a plain GET of the API or an artifact download."""
    world.main()
    assert world.calls
    for call in world.calls:
        assert call[0] == "api" and len(call) == 2 or call[:2] == ["run", "download"], (
            call
        )
    assert set(world.fetched) == {PYPI_URL, NPM_URL, TARBALL_URL}
    assert all(url.startswith(rc.REGISTRY_URLS) for url in world.fetched)


def test_the_registry_get_refuses_any_other_url():
    """http_get reads the two registries only; nothing here reaches them."""
    for url in ("https://example.com/x", "http://pypi.org/pypi/x/json", "file:///etc"):
        with pytest.raises(rc.FetchError, match="not a registry URL"):
            rc.http_get(url)


def test_plan_prints_one_dispatch_per_workflow_at_the_tag_and_runs_nothing(capsys):
    def refuse(args):
        raise AssertionError("--plan called gh")

    assert rc.main(["--plan", TAG], gh=refuse) == 0
    printed = capsys.readouterr().out.splitlines()
    commands = [line for line in printed if line.startswith("gh workflow run")]
    dispatched = [w.file for w in rc.WORKFLOWS if w.at_tag]
    assert [c.split()[3] for c in commands] == dispatched
    assert all(f' --ref {TAG} -R "$REPO"' in c for c in commands)
    assert printed.index(
        'REPO="$(gh api repositories/1367480368 --jq .full_name)"'
    ) < printed.index(commands[0])
    assert dispatched[-1] == "rc-evidence.yml" and dispatched[0] == "docs.yml"
    assert dispatched.index("docs.yml") < dispatched.index("docs-journeys.yml")
    checks = [line for line in printed if "--registry" in line]
    assert checks == [
        f"python3 scripts/rc_evidence.py {TAG} --registry js --out <dir>",
        f"python3 scripts/rc_evidence.py {TAG} --registry python --out <dir>",
    ]
    assert printed.index(checks[-1]) < printed.index(commands[0])


def test_plan_dispatches_compose_production_only_after_release_yml_published(capsys):
    """EM1807-3: the tag's compose-upgrade pulls core-N, which release.yml
    publishes after the tag; dispatched before that, it is red."""

    def refuse(args):
        raise AssertionError("--plan called gh")

    assert rc.main(["--plan", TAG], gh=refuse) == 0
    printed = capsys.readouterr().out.splitlines()
    (command,) = [
        number
        for number, line in enumerate(printed)
        if line.startswith("gh workflow run compose-production.yml ")
    ]
    before = printed[command - 1]
    assert before.startswith("# "), before
    assert "only after the tag's release.yml run has published" in before, before


#: The repository by another name: what a rename or a transfer makes it.
RENAMED = "example-org/example-repo"


@pytest.mark.regression
def test_the_repository_is_the_run_s_or_the_current_name_of_its_id():
    """The name used to be written into the script, so after a rename every
    read went to the old name. A run names its repository; on a machine the
    API answers the name of the repository's id."""
    calls = []

    def gh(args):
        calls.append(args)
        assert args == ["api", "repositories/1367480368"], args
        return json.dumps({"id": 1367480368, "full_name": RENAMED})

    assert rc.repository({"GITHUB_REPOSITORY": RENAMED}, gh) == RENAMED
    assert calls == []
    assert rc.repository({}, gh) == RENAMED
    assert len(calls) == 1
    assert rc.REPOSITORY_ID == "1367480368"


@pytest.mark.parametrize(
    "environ, answer",
    [
        ({"GITHUB_REPOSITORY": "a/b/c"}, None),
        ({"GITHUB_REPOSITORY": "owner/repo\n"}, None),
        ({}, "{}"),
        ({}, '{"full_name": "../x"}'),
        ({}, "not json"),
        ({}, rc.GhError("gh api failed (exit 1)")),
    ],
)
def test_no_owner_name_for_the_repository_is_a_usage_error(environ, answer):
    def gh(args):
        if isinstance(answer, Exception):
            raise answer
        assert answer is not None, "a run's own name needs no lookup"
        return answer

    with pytest.raises(rc.UsageError):
        rc.repository(environ, gh)


def test_main_reads_the_repository_the_id_names(world, monkeypatch):
    """With no GITHUB_REPOSITORY, every read goes to the id's current name."""
    monkeypatch.delenv("GITHUB_REPOSITORY")
    answered = world.gh

    def gh(args):
        if args == ["api", "repositories/1367480368"]:
            return json.dumps({"full_name": REPO})
        return answered(args)

    world.gh = gh
    code, text = world.main()
    assert code == 0, text
    assert world.calls[0] == ["api", f"repos/{REPO}/git/ref/tags/{TAG}"]


@pytest.mark.parametrize("tag", ["v0.30", "0.30.0", "v0.30.0-rc.1", "v0.30.0 ", "main"])
def test_a_tag_that_is_not_a_final_release_is_refused(world, tag, capsys):
    assert rc.main([tag, "--out", str(world.tmp / "o")], gh=world.gh) == 2
    assert rc.main(["--plan", tag]) == 2
    assert world.calls == []


def test_the_staging_directory_is_never_read_in_a_run(world):
    staging = world.with_staging()
    code = rc.main(
        [
            TAG,
            "--out",
            str(world.tmp / "o"),
            "--junit",
            str(world.tmp),
            "--this-run",
            "1",
            "--staging",
            str(staging),
        ],
        gh=world.gh,
    )
    assert code == 2


# ---------------------------------------------------------------------------
# E1: the runs at the RC commit
# ---------------------------------------------------------------------------
def test_a_tag_github_cannot_resolve_fails(world):
    del world.api[f"git/ref/tags/{TAG}"]
    _fails(world, f"cannot resolve {TAG}")


def test_a_workflow_with_no_dispatch_at_the_tag_fails(world):
    world.set_runs(
        "sdk-unit-tests.yml",
        [_run(1500, "sdk-unit-tests.yml", event="schedule", ref="main")],
    )
    _fails(world, f"no workflow_dispatch run at {TAG}")


def test_a_dispatch_at_the_wrong_ref_is_not_the_evidence(world):
    """main at the same commit is not the tag: the docs journeys of a dispatch
    at main record and compare differently."""
    run = world.counted("chart-kind.yml")
    run["head_branch"] = "main"
    _fails(world, f"no workflow_dispatch run at {TAG}")


def test_a_counted_run_that_failed_fails(world):
    world.counted("compose-production.yml")["conclusion"] = "failure"
    _fails(world, "concluded failure")


def test_a_run_created_before_the_rc_commit_fails(world):
    world.counted("infrastructure-tests.yml")["created_at"] = "2026-11-01T09:00:00Z"
    _fails(world, "was created before the RC commit")


def test_a_run_still_going_at_the_commit_fails(world):
    world.add_run(
        "doc-examples.yml",
        _run(
            1600, "doc-examples.yml", event="schedule", ref="main", status="in_progress"
        ),
    )
    _fails(world, "run 1600 is still in_progress")


def test_a_failed_job_fails(world):
    world.jobs("doc-examples.yml")[0]["conclusion"] = "failure"
    _fails(world, "job 'Doc Examples (render)' failure")


def test_an_allowed_skip_may_only_be_skipped(world):
    job = next(
        j
        for j in world.jobs("chart-kind.yml")
        if j["name"] == "File an issue on failure"
    )
    job["conclusion"] = "failure"
    _fails(world, "job 'File an issue on failure' failure")


def test_the_compose_production_failure_issue_may_only_be_skipped(world):
    """C2 (#1807): compose-production gained a failure-issue job, skipped at
    the tag on a green run; it may be skipped, and only skipped."""
    assert rc.ALLOWED_SKIPS[("compose-production.yml", "File an issue on failure")]
    job = next(
        j
        for j in world.jobs("compose-production.yml")
        if j["name"] == "File an issue on failure"
    )
    assert job["conclusion"] == "skipped"
    job["conclusion"] = "failure"
    _fails(world, "job 'File an issue on failure' failure")


def test_the_compose_upgrade_must_have_run_at_the_tag(world):
    """The tag's dispatch runs compose-upgrade too (N-1 is the tag itself):
    a run without it is not the evidence."""
    run_id = world.ids["compose-production.yml"]
    jobs = list(world.jobs("compose-production.yml"))
    assert "Compose Upgrade" in [j["name"] for j in jobs]
    world.set_jobs(run_id, [j for j in jobs if j["name"] != "Compose Upgrade"])
    _fails(world, "job 'Compose Upgrade' did not run")


def test_a_skip_outside_the_allow_list_fails(world):
    world.jobs("release-gate.yml")[0]["conclusion"] = "skipped"
    _fails(world, "job 'build' skipped")


def test_docs_yml_must_have_deployed_the_tag(world):
    job = next(
        j for j in world.jobs("docs.yml") if j["name"] == "deploy to GitHub Pages"
    )
    job["conclusion"] = "skipped"
    _fails(world, "job 'deploy to GitHub Pages' skipped")


def test_all_16_sdk_jobs_must_have_run(world):
    jobs = [j for j in world.jobs("sdk-unit-tests.yml") if j["name"] != "ios"]
    world.set_jobs(world.ids["sdk-unit-tests.yml"], jobs)
    _fails(world, "job 'ios' did not run")


def test_a_run_with_no_jobs_fails(world):
    world.set_jobs(world.ids["release-gate.yml"], [])
    _fails(world, "has no jobs")


def test_a_run_listed_at_another_commit_is_refused(world):
    """QA E1's plant: the list is filtered by commit on GitHub's side, and each
    run's own commit is checked here anyway."""
    world.add_run(
        "chart-kind.yml", dict(_run(950, "chart-kind.yml", sha=OLD), stray=True)
    )
    _fails(world, f"run 950 is at {OLD[:12]}, not the RC {RC[:12]}")


def _annotated(world: World) -> None:
    world.api[f"git/ref/tags/{TAG}"] = {"object": {"type": "tag", "sha": TAG_OBJECT}}
    world.api[f"git/tags/{TAG_OBJECT}"] = {"object": {"type": "commit", "sha": RC}}


def test_an_annotated_tag_is_followed_to_its_commit(world):
    _annotated(world)
    code, text = world.main()
    assert code == 0, text
    assert text.splitlines()[0] == f"# RC evidence: {TAG} ({RC[:12]})"


def test_a_run_at_the_tag_object_and_not_its_commit_is_refused(world):
    _annotated(world)
    run = world.counted("docs.yml")
    run["head_sha"], run["stray"] = TAG_OBJECT, True
    _fails(
        world,
        f"is at {TAG_OBJECT[:12]}, not the RC",
        f"no workflow_dispatch run at {TAG}",
    )


def test_a_tag_that_is_also_a_branch_name_is_refused(world):
    world.api[f"git/matching-refs/heads/{TAG}"] = [{"ref": f"refs/heads/{TAG}"}]
    _fails(world, f"{TAG} is also the name of a branch")


def test_a_branch_that_only_starts_with_the_tag_is_another_name(world):
    world.api[f"git/matching-refs/heads/{TAG}"] = [{"ref": f"refs/heads/{TAG}-notes"}]
    code, text = world.main()
    assert code == 0, text


def test_an_unreadable_branch_list_fails(world):
    del world.api[f"git/matching-refs/heads/{TAG}"]
    _fails(world, f"cannot resolve {TAG}")


# ---------------------------------------------------------------------------
# PE 12: every run at the commit is listed; a FAIL then a PASS needs a reason
# ---------------------------------------------------------------------------
def _fail_then_pass(world: World, workflow: str = "docs-journeys.yml") -> int:
    world.add_run(
        workflow,
        _run(900, workflow, conclusion="failure", created="2026-11-01T10:30:00Z"),
    )
    return 900


def test_a_fail_then_a_pass_without_a_disposition_fails(world):
    run_id = _fail_then_pass(world)
    text = _fails(
        world,
        f"run {run_id} (workflow_dispatch, failure) did not succeed and has no disposition",
    )
    assert f"[{run_id}]" in text  # listed in the table


def test_a_fail_then_a_pass_with_a_disposition_passes_and_says_why(world):
    run_id = _fail_then_pass(world)
    code, text = world.main(
        "--dispositions", f"{run_id}: the npm registry answered 503 at step 4"
    )
    assert code == 0, text
    assert "disposition: the npm registry answered 503 at step 4" in text


def test_the_earlier_failed_evidence_run_is_listed_not_counted(world):
    """The first rc-evidence run at the commit failed; the newer one counts,
    and the failed one needs its disposition."""
    run_id = _fail_then_pass(world, "rc-evidence.yml")
    _fails(world, f"run {run_id} (workflow_dispatch, failure)")
    code, text = world.in_workflow(
        "--dispositions", f"{run_id}: run before docs.yml deployed"
    )
    assert code == 0, text


def test_a_failed_run_of_another_event_at_the_commit_needs_a_disposition_too(world):
    world.add_run(
        "chart-kind.yml",
        _run(
            901, "chart-kind.yml", event="schedule", ref="main", conclusion="cancelled"
        ),
    )
    _fails(world, "run 901 (schedule, cancelled) did not succeed")


def test_a_rerun_after_a_failed_attempt_needs_a_disposition(world):
    run = world.counted("infrastructure-tests.yml")
    run["run_attempt"] = 2
    world.api[f"actions/runs/{run['id']}/attempts/1"] = _run(
        run["id"], "infrastructure-tests.yml", conclusion="failure", attempt=1
    )
    _fails(world, f"run {run['id']} (attempt 1, failure) did not succeed")
    code, text = world.main("--dispositions", f"{run['id']}: pip index timed out")
    assert code == 0, text


def test_a_disposition_that_names_no_failed_run_fails(world):
    _fails(
        world,
        "the disposition of run 4242 names no run",
        extra=("--dispositions", "4242: typo"),
    )


@pytest.mark.parametrize(
    "text",
    ["4242", "4242:", "x: reason", "4242: 1234", "4242: a" + "b" * 200, "1: a; 1: b"],
)
def test_a_malformed_disposition_is_a_usage_error(world, text):
    code, _ = world.main("--dispositions", text)
    assert code == 2


# ---------------------------------------------------------------------------
# E2: the docs journeys
# ---------------------------------------------------------------------------
def test_journeys_that_read_a_site_built_from_another_tag_fail(world):
    world.verdicts[rc.JOURNEY_VERDICTS]["published"] = {"ref": "v0.29.0", "sha": OLD}
    _fails(world, "built from v0.29.0", "deploy the tag with docs.yml first")


def test_journeys_that_recorded_no_published_site_fail(world):
    del world.verdicts[rc.JOURNEY_VERDICTS]["published"]
    _fails(world, "an unrecorded ref")


@pytest.mark.parametrize("word", ["PARTIAL", "FAIL"])
def test_a_journey_that_is_not_pass_fails(world, word):
    world.verdicts[rc.JOURNEY_VERDICTS]["journeys"]["beta-guide"] = {
        "word": word,
        "step": 3,
    }
    _fails(world, f"journey beta-guide is {word} at step 3")


def test_a_journey_with_a_file_and_no_verdict_fails(world):
    (world.root / rc.JOURNEYS / "gamma-guide.yaml").write_text("guide: y\n")
    _fails(world, "journey gamma-guide did not run")


def test_a_verdict_for_a_journey_the_tag_does_not_have_fails(world):
    world.verdicts[rc.DEMO_VERDICTS]["journeys"]["ghost"] = {"word": "PASS", "step": 0}
    _fails(world, "journey ghost ran but has no file")


def test_a_journey_reported_by_both_jobs_fails(world):
    world.verdicts[rc.DEMO_VERDICTS]["journeys"]["alpha-guide"] = {
        "word": "PASS",
        "step": 0,
    }
    _fails(world, "journey alpha-guide is reported twice")


def test_verdicts_at_another_commit_fail(world):
    world.verdicts[rc.DEMO_VERDICTS]["sha"] = OLD
    _fails(world, f"{rc.DEMO_VERDICTS} is at {OLD[:12]}, not the RC")


def test_missing_demo_verdicts_fail(world):
    world.verdicts[rc.DEMO_VERDICTS] = None
    _fails(world, f"{rc.DEMO_VERDICTS} of run")


# The quiet job (Quiet demo journeys) uploads docs-journeys-quiet-verdicts only
# when tests/ground_truth/journeys/quiet-demo.txt lists a journey; with none
# listed it walks nothing and uploads nothing.
QUIET_JOURNEY = "quiet-tour"


def _quiet_world(world: World) -> None:
    """A run whose quiet job walked one journey, which has its file."""
    (world.root / rc.JOURNEYS / f"{QUIET_JOURNEY}.yaml").write_text("guide: q\n")
    world.verdicts[rc.QUIET_VERDICTS] = {
        "date": "2026-11-01",
        "sha": RC,
        "run_link": "",
        "published": {"ref": "", "sha": ""},
        "journeys": {QUIET_JOURNEY: {"word": "PASS", "step": 0}},
    }


def _downloaded(world: World) -> List[str]:
    return [c[c.index("-n") + 1] for c in world.calls if c[:2] == ["run", "download"]]


def test_a_run_whose_quiet_job_walked_nothing_passes_e2_without_its_artifact(world):
    """The list is empty: the run lists no quiet artifact, and E2 neither asks
    for one nor misses one."""
    code, text = world.main()
    assert code == 0, text
    assert rc.QUIET_VERDICTS not in _downloaded(world)
    walked = len(JOURNEYS) + len(DEMO_JOURNEYS)
    assert f"{walked}/{walked} PASS" in text


def test_the_quiet_jobs_journeys_join_the_others(world):
    _quiet_world(world)
    out = world.tmp / "record"
    code, text = world.main(out=out)
    assert code == 0, text
    assert _downloaded(world).count(rc.QUIET_VERDICTS) == 1
    walked = len(JOURNEYS) + len(DEMO_JOURNEYS) + 1
    assert f"{walked}/{walked} PASS" in text
    assert json.loads(
        (out / "verdicts" / rc.QUIET_VERDICTS / "verdicts.json").read_text()
    )


def test_a_listed_journey_with_no_quiet_verdict_did_not_run(world):
    """Its file is there; the quiet job's artifact does not have it (and the
    demo job, which deselects it, does not either)."""
    _quiet_world(world)
    world.verdicts[rc.QUIET_VERDICTS]["journeys"] = {}
    _fails(world, f"journey {QUIET_JOURNEY} did not run")


def test_a_quiet_journey_with_no_quiet_artifact_did_not_run(world):
    _quiet_world(world)
    del world.verdicts[rc.QUIET_VERDICTS]
    _fails(world, f"journey {QUIET_JOURNEY} did not run")


def test_a_journey_in_the_demo_and_quiet_verdicts_is_reported_twice(world):
    _quiet_world(world)
    world.verdicts[rc.QUIET_VERDICTS]["journeys"]["demo-tour"] = {
        "word": "PASS",
        "step": 0,
    }
    _fails(world, "journey demo-tour is reported twice")


@pytest.mark.parametrize("word", ["PARTIAL", "FAIL"])
def test_a_quiet_journey_that_is_not_pass_fails(world, word):
    _quiet_world(world)
    world.verdicts[rc.QUIET_VERDICTS]["journeys"][QUIET_JOURNEY] = {
        "word": word,
        "step": 2,
    }
    _fails(world, f"journey {QUIET_JOURNEY} is {word} at step 2")


def test_a_listed_quiet_artifact_that_cannot_be_read_fails(world):
    """Listed, it must be read: one that cannot be downloaded is not taken for
    a run that walked nothing."""
    _quiet_world(world)
    world.verdicts[rc.QUIET_VERDICTS] = None
    _fails(world, f"{rc.QUIET_VERDICTS} of run")


def test_an_expired_quiet_artifact_is_listed_and_fails(world):
    _quiet_world(world)
    names = [rc.JOURNEY_VERDICTS, rc.DEMO_VERDICTS, rc.QUIET_VERDICTS]
    world.listing = {
        "total_count": 3,
        "artifacts": [
            {"name": name, "expired": name == rc.QUIET_VERDICTS} for name in names
        ],
    }
    world.verdicts[rc.QUIET_VERDICTS] = None
    _fails(world, f"{rc.QUIET_VERDICTS} of run")


def test_quiet_verdicts_at_another_commit_fail(world):
    _quiet_world(world)
    world.verdicts[rc.QUIET_VERDICTS]["sha"] = OLD
    _fails(world, f"{rc.QUIET_VERDICTS} is at {OLD[:12]}, not the RC")


def test_a_run_whose_artifacts_cannot_be_listed_fails_e2(world):
    world.listing_fails = True
    _fails(world, "cannot be listed (GhError)")


@pytest.mark.parametrize(
    "listing",
    [{"artifacts": "x"}, {"total_count": 200, "artifacts": []}, []],
    ids=["malformed", "more-than-a-page", "not-an-object"],
)
def test_an_artifact_list_it_cannot_trust_fails_e2(world, listing):
    world.listing = listing
    _fails(world, "cannot be listed (EvidenceError)")


def test_the_quiet_job_must_have_run(world):
    """Its job is required whatever the list holds: a run without it fails,
    and so does one in which it was skipped."""
    run = world.ids["docs-journeys.yml"]
    names = [
        n for n in rc.REQUIRED_JOBS["docs-journeys.yml"] if n != "Quiet demo journeys"
    ]
    world.set_jobs(run, [_job(n) for n in names])
    _fails(world, "job 'Quiet demo journeys' did not run")


def test_a_skipped_quiet_job_fails(world):
    run = world.ids["docs-journeys.yml"]
    names = list(rc.REQUIRED_JOBS["docs-journeys.yml"])
    world.set_jobs(
        run,
        [
            _job(n, "skipped" if n == "Quiet demo journeys" else "success")
            for n in names
        ],
    )
    _fails(world, "job 'Quiet demo journeys' skipped")
    assert not [key for key in rc.ALLOWED_SKIPS if key[0] == "docs-journeys.yml"]


# ---------------------------------------------------------------------------
# E4: every registry test target passed at the RC, and was not skipped
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "case, needle",
    [
        (
            ("backend.tests.unit.x.test_alpha", "test_one", "skipped"),
            f"{TARGET_FN}: skipped at {RC[:12]}",
        ),
        (
            ("backend.tests.unit.x.test_alpha", "test_one", "failed"),
            f"{TARGET_FN}: failed at {RC[:12]}",
        ),
        (
            ("backend.tests.unit.x.test_alpha", "test_many[b]", "failed"),
            f"{TARGET_PARAM}: failed",
        ),
        (
            ("backend.tests.unit.x.test_alpha.TestK", "test_two", "skipped"),
            f"{TARGET_METHOD}: skipped",
        ),
        (
            ("backend.tests.unit.x.test_beta.TestB", "test_second", "skipped"),
            f"{TARGET_FILE}: skipped",
        ),
    ],
)
def test_a_target_that_did_not_pass_fails(world, case, needle):
    world.cases = [c for c in world.cases if c[:2] != case[:2]] + [case]
    _fails(world, needle)


def test_a_target_missing_from_the_reports_fails(world):
    world.cases = [c for c in world.cases if c[1] != "test_one"]
    _fails(world, f"{TARGET_FN}: not in the suites' JUnit at {RC[:12]}")


def test_a_target_whose_module_skipped_at_collection_fails(world):
    world.cases = [
        c for c in world.cases if not c[0].startswith("backend.tests.unit.x.test_alpha")
    ]
    world.cases.append(("", "backend.tests.unit.x.test_alpha", "skipped"))
    _fails(
        world, f"{TARGET_FN}: skipped at {RC[:12]} (its module skipped while collected)"
    )


@pytest.mark.parametrize(
    "target",
    [
        "test:infrastructure/cdk/test/stack.test.ts::synthesises",
        "test:charts/experimently/tests/test_values.py::test_defaults",
        "test:tests/acceptance/docs/test_runner.py::test_x",
    ],
)
def test_a_target_outside_every_suite_fails_by_name(world, target):
    """A target whose file no suite in SUITES runs: refused by name, not left
    to read as missing from the reports."""
    world.registry.targets.append((target, "docs/c.md"))
    text = _fails(world, f"{target}: no suite in SUITES runs it")
    assert "not in the suites' JUnit" not in text


def test_a_target_outside_every_suite_is_named_even_when_the_suites_did_not_run(world):
    world.set_runs("rc-evidence.yml", [])
    target = "test:charts/experimently/tests/test_values.py::test_defaults"
    world.registry.targets.append((target, "docs/c.md"))
    _fails(
        world,
        "the suites did not run at the RC",
        f"{target}: no suite in SUITES runs it",
    )


def test_the_new_suites_cover_the_targets_they_were_added_for():
    for target, suite in (
        ("test:infrastructure/tests/test_aurora_engine.py::test_x", "infrastructure"),
        ("test:tests/sdk-contract/test_hash_contract.py::test_x", "sdk-contract"),
        ("test:sdk/python/tests/test_client.py::test_x", "sdk-python"),
        ("test:demo/shoplab/simulator/test_traffic.py::test_x", "demo-simulators"),
        ("test:demo/streampulse/src/__tests__/a.test.tsx::x", "demo-streampulse"),
        ("test:sdk/js/__tests__/client.test.ts::x", "sdk-js"),
        ("test:frontend/src/tests/a.test.tsx::x", "frontend"),
        ("test:backend/tests/unit/x/test_a.py::test_x", "unit"),
        ("test:backend/tests/unit/chart/test_chart_render.py::test_x", "chart"),
    ):
        assert rc.suite_of(target) == suite, target
    # The frontend session's other tree, read from SUITES (a core file does
    # not spell a module path).
    (extra,) = rc.SUITES["frontend"][0].also
    module_file = f"{extra}/tests/sso.test.ts"
    assert rc.suite_of(f"test:{module_file}") == "frontend"
    cases = [rc.Case(module_file, "SSO signs in", "passed", "signs in")]
    assert rc.target_problem(f"test:{module_file}::signs in", cases, "x") is None
    assert rc.suite_of("test:infrastructure/cdk/x.test.ts") is None
    assert rc.suite_of("test:backend/tests/unitx/test_a.py") is None  # a prefix only


def test_a_tree_a_session_ignores_is_not_its_own():
    """unit leaves backend/tests/unit/chart to the chart suite (there it would
    skip, and a skipped case fails a target whatever another report says)."""
    unit, chart = rc.SUITES["unit"][0], rc.SUITES["chart"][0]
    path = "backend/tests/unit/chart/test_chart_render.py"
    assert not unit.runs(path) and chart.runs(path)
    assert unit.runs("backend/tests/unit/chartx/test_a.py")  # a prefix only
    assert rc.session_of(f"test:{path}::test_x") == ("chart", chart)
    assert rc.session_of("test:backend/tests/unit/x/test_a.py") == ("unit", unit)
    assert rc.session_of("not a target") is None
    plain = rc.Invocation("x.xml", ("backend/tests/unit/",))
    assert plain.ignored == () and plain.runs(path)


@pytest.mark.parametrize("outcome", ["skipped", "failed"])
def test_a_jest_target_that_did_not_pass_fails(world, outcome):
    path, name, _, title = world.jest_cases[0]
    world.jest_cases[0] = (path, name, outcome, title)
    _fails(world, f"{JEST_FN}: {outcome} at {RC[:12]}")


def test_a_jest_name_is_matched_only_as_a_whole_word(world):
    """'renders the card' is not held by 'renders the cards list' alone."""
    world.jest_cases = [c for c in world.jest_cases if c[1] != "Alpha renders the card"]
    _fails(world, f"{JEST_FN}: not in the suites' JUnit at {RC[:12]}")


def test_a_longer_named_sibling_does_not_stand_in_for_a_removed_jest_test(world):
    """The target's test is gone; a sibling whose title holds its name as whole
    words passes. Only the exact full name or title is the target."""
    world.jest_cases = [
        c for c in world.jest_cases if c[1] != "Alpha renders the card"
    ] + [
        (
            "frontend/src/tests/alpha.test.tsx",
            "Alpha renders the card on mobile",
            "passed",
            "renders the card on mobile",
        )
    ]
    _fails(world, f"{JEST_FN}: not in the suites' JUnit at {RC[:12]}")


def test_a_jest_target_matches_its_full_name_or_its_own_title_exactly():
    case = rc.Case(
        "frontend/src/tests/a.test.tsx", "Card renders it", "passed", "renders it"
    )
    for name in ("Card renders it", "renders it"):
        assert (
            rc.target_problem(
                f"test:frontend/src/tests/a.test.tsx::{name}", [case], "x"
            )
            is None
        )
    for name in ("renders", "Card", "Card renders", "it"):
        assert rc.target_problem(
            f"test:frontend/src/tests/a.test.tsx::{name}", [case], "x"
        )


def test_a_jest_each_title_matches_every_test_that_fills_it_in():
    """``it.each([...])('judges a %s metric')``: the registry quotes the title
    as written; jest reports one test per value. All of them must pass."""
    path = "frontend/src/tests/a.test.tsx"
    target = f"test:{path}::judges a %s metric, 100%% of the time"
    cases = [
        rc.Case(
            path,
            f"Banner judges a {v} metric, 100% of the time",
            "passed",
            f"judges a {v} metric, 100% of the time",
        )
        for v in ("count", "revenue")
    ]
    assert rc.target_problem(target, cases, "x") is None
    one_skipped = cases + [
        rc.Case(
            path,
            "Banner judges a ratio metric, 100% of the time",
            "skipped",
            "judges a ratio metric, 100% of the time",
        )
    ]
    assert rc.target_problem(target, one_skipped, "x") == f"{target}: skipped at x"
    longer = [
        rc.Case(
            path, "x", "passed", "judges a count metric, 100% of the time on mobile"
        )
    ]
    assert (
        rc.target_problem(target, longer, "x")
        == f"{target}: not in the suites' JUnit at x"
    )
    assert rc.target_problem(f"test:{path}::judges a metric", cases, "x")


@pytest.mark.parametrize("outcome", ["failed", "errored"])
def test_a_failing_test_no_target_names_fails_the_rc(world, outcome):
    """Any failure or error in a suite's report, registry target or not: the
    seventh unit case, dealt to shard 3 of 4, fails that shard's report."""
    world.cases.append(("backend.tests.unit.x.test_gamma", "test_unrelated", outcome))
    _fails(
        world,
        "suite unit (shard 3 of 4): 1 tests failed or errored in unit-3.xml (first:"
        " backend.tests.unit.x.test_gamma::test_unrelated)",
    )


def test_a_failing_jest_test_no_target_names_fails_the_rc(world):
    world.report_cases["sdk-js.xml"].append(
        ("sdk/js/__tests__/other.test.ts", "Other breaks", "failed", "breaks")
    )
    _fails(world, "suite sdk-js: 1 tests failed or errored in sdk-js.xml")


def test_a_jest_file_target_with_a_skipped_test_fails(world):
    world.jest_cases.append(
        ("frontend/src/tests/beta.test.tsx", "Beta later", "skipped")
    )
    _fails(world, f"{JEST_FILE}: skipped at {RC[:12]}")


def test_a_missing_frontend_report_fails(world):
    world.suite_reports["frontend.xml"] = None
    _fails(world, "suite frontend: no readable JUnit report frontend.xml")


def test_jest_json_is_written_as_junit(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    report = tmp_path / "jest.json"
    alpha = str(root / "frontend/src/tests/alpha.test.tsx")
    report.write_text(
        json.dumps(
            {
                "testResults": [
                    {
                        "name": alpha,
                        "status": "failed",
                        "assertionResults": [
                            {
                                "fullName": "Alpha renders the card",
                                "title": "renders the card",
                                "status": "passed",
                            },
                            {
                                "fullName": "Alpha later",
                                "title": "later",
                                "status": "todo",
                            },
                            {
                                "fullName": "Alpha broken",
                                "title": "broken",
                                "status": "failed",
                            },
                        ],
                    },
                    {
                        "name": str(root / "frontend/src/tests/gone.test.tsx"),
                        "status": "failed",
                        "assertionResults": [],
                    },
                ]
            }
        )
    )
    out = tmp_path / "frontend.xml"
    assert rc.jest_junit(report, out, root) == 4
    cases = rc.read_junit(out)
    assert [(c.classname, c.name, c.outcome) for c in cases] == [
        ("frontend/src/tests/alpha.test.tsx", "Alpha renders the card", "passed"),
        ("frontend/src/tests/alpha.test.tsx", "Alpha later", "skipped"),
        ("frontend/src/tests/alpha.test.tsx", "Alpha broken", "failed"),
        ("frontend/src/tests/gone.test.tsx", "(the file did not run)", "failed"),
    ]
    assert [c.title for c in cases] == ["renders the card", "later", "broken", ""]
    assert rc.target_problem(JEST_FN, cases, "x") is None
    assert rc.target_problem("test:frontend/src/tests/alpha.test.tsx", cases, "x")


def test_a_suite_without_its_report_fails(world):
    world.suite_reports["smoke.xml"] = None
    _fails(world, "suite smoke: no readable JUnit report smoke.xml")


def test_a_suite_report_with_no_test_fails(world):
    world.suite_reports["modules.xml"] = _junit([])
    _fails(world, "suite modules: modules.xml holds no test")


def test_no_evidence_run_means_the_suites_did_not_run_at_the_rc(world):
    """The dry run at a tag cut before this workflow existed: E4 fails."""
    world.set_runs("rc-evidence.yml", [])
    _fails(world, f"no rc-evidence.yml run at {TAG}: the suites did not run at the RC")


def test_the_verify_job_reads_its_own_reports(world):
    world.cases = [c for c in world.cases if c[1] != "test_one"]
    code, text = world.in_workflow()
    assert code == 1 and "not in the suites' JUnit" in text


# ---------------------------------------------------------------------------
# E4 (#2124): the Playwright tests claims cite, judged by project, file and
# title, from the browser suite's reports
# ---------------------------------------------------------------------------
APPLY = "frontend/tests/e2e/runtime/apply.runtime.spec.ts"
CITED = f"test:{APPLY}::at most five reports per page view"


@pytest.mark.regression
def test_a_cited_page_runtime_test_is_found_in_its_project_report(world):
    """Every frontend/tests/e2e target went to the frontend's jest, whose
    report holds no Playwright test, so a test that ran and passed read as
    missing. The golden is the real page-runtime run of Browser E2E (run
    45525986412), written as JUnit."""
    world.registry.targets.append((CITED, "docs/sdk/visual.md"))
    world.suite_reports["page-runtime.xml"] = (REPORTS / "page-runtime.xml").read_text()
    out = world.tmp / "record"
    code, text = world.main(out=out)
    checks = json.loads((out / "runs.json").read_text())["checks"]
    said = [p for c in checks for p in c["problems"] if p.startswith(CITED)]
    assert said == [], said
    assert code == 0, text
    assert rc.suite_of(CITED) != "frontend"


def test_the_converter_turns_the_real_report_into_the_golden(tmp_path):
    """regenerate.py's `real`: the trimmed run report of Browser E2E, as the
    golden the regression test judges, one passed case per test."""
    out = tmp_path / "page-runtime.xml"
    report = REPORTS / "page-runtime-run.json"
    assert rc.playwright_junit(report, out, "page-runtime", RUNNER_ROOT) == 106
    assert out.read_bytes() == (REPORTS / "page-runtime.xml").read_bytes()
    cases = rc.read_junit(out)
    assert {c.outcome for c in cases} == {"passed"}
    assert json.loads(report.read_text())["stats"]["expected"] == len(cases)


def test_the_six_titles_as_written_match_the_tests_that_fill_them_in():
    """The six citations re-spelled as their titles are written: each
    ``${...}`` matches every test its template made, in the real run."""
    cases = rc.read_junit(REPORTS / "page-runtime.xml")
    runtime = "frontend/tests/e2e/runtime"
    for target, count in (
        (
            f"{runtime}/consent.runtime.spec.ts::revokeConsent() on a tag that"
            " ${mode}: the cookie and every key go, nothing more is sent, and the"
            " next page follows the tag",
            2,
        ),
        (
            f"{runtime}/csp.runtime.spec.ts::every change and the hide apply under"
            " ${name}, with no violation",
            2,
        ),
        (
            f"{runtime}/hide.runtime.spec.ts::shows the page at ${{timeout}} ms when"
            ' the API never answers (data-timeout-ms ${attribute ?? "absent"})',
            2,
        ),
        (
            f"{runtime}/hydration.runtime.spec.ts::${{fixture}}: ${{op}} on 25"
            " targets is kept through hydration",
            20,
        ),
        (
            f"{runtime}/preview.runtime.spec.ts::a variant that hides ${{target}} in"
            " seven ways leaves [Exit preview] visible, on top and in view",
            4,
        ),
        (
            f"{runtime}/real-api-preview.runtime.spec.ts::a preview link shows its"
            " variant 50 times and records nothing; a changed or revoked link gets"
            " 404, and a visitor still gets their own variant",
            1,
        ),
    ):
        path, name = target.split("::", 1)
        pattern = rc.playwright_title_pattern(name)
        hits = [c for c in cases if c.classname == path and pattern.fullmatch(c.title)]
        assert len(hits) == count, (target, len(hits))
        assert rc.target_problem(f"test:{target}", cases, "x") is None


def _converted(tmp_path: pathlib.Path, name: str, project: str = "page-runtime"):
    """regenerate.py's probe report *name*, written as JUnit; its cases."""
    out = tmp_path / f"{name}.xml"
    rc.playwright_junit(REPORTS / f"{name}.json", out, project, PROBE_ROOT)
    return out, rc.read_junit(out)


#: outcomes.json's tests, as the converter reads them: (full name, outcome,
#: kind, message). Playwright exits 0 on the retry and reads it, and both
#: test.fail() ones, as passed in its own JUnit.
OUTCOMES_READ = [
    ("a top-level test passes", "passed", "", ""),
    ("a test fails", "failed", "failed", "Error: VISUAL_PACKAGE_DIR is not set"),
    (
        "a test fails on its first attempt and passes on its retry",
        "failed",
        "flaky",
        "passed only on retry 1",
    ),
    (
        "a test marked test.fail() fails as expected",
        "failed",
        "test.fail",
        "marked test.fail()",
    ),
    ("a test marked test.fail() passes", "failed", "test.fail", "marked test.fail()"),
    ("a test skipped with test.skip", "skipped", "skip", ""),
    ("a test marked fixme", "skipped", "fixme", ""),
    (
        "a test that skips itself on a condition",
        "skipped",
        "skip",
        "the condition holds",
    ),
    ("every change applies under count, with no violation", "passed", "", ""),
    ("every change applies under revenue, with no violation", "passed", "", ""),
    ("outer › a nested test passes", "passed", "", ""),
    ("outer › mid › b", "passed", "", ""),
]


def test_the_converter_reads_each_outcome_of_a_real_run(tmp_path):
    _, cases = _converted(tmp_path, "outcomes")
    assert [(c.name, c.outcome, c.kind, c.message) for c in cases] == OUTCOMES_READ
    assert {c.classname for c in cases} == {OUTCOMES}
    titles = [c.title for c in cases]
    assert titles[-2:] == ["a nested test passes", "b"]


def test_a_case_of_another_project_in_the_report_fails(tmp_path):
    """The session ran --project=page-runtime: a test of any other project in
    its report is not one it ran, and fails."""
    _, cases = _converted(tmp_path, "two-projects")
    ours = [c for c in cases if c.kind != "project"]
    theirs = [c for c in cases if c.kind == "project"]
    assert [(c.name, c.outcome, c.kind, c.message) for c in ours] == OUTCOMES_READ
    assert len(theirs) == len(OUTCOMES_READ)
    assert {(c.outcome, c.message) for c in theirs} == {
        ("failed", "a test of project extended, not page-runtime")
    }


def test_a_listing_passed_off_as_a_run_reads_as_skipped(tmp_path):
    _, cases = _converted(tmp_path, "listing")
    assert {c.outcome for c in cases} == {"skipped"}
    assert [c.kind for c in cases].count("did not run") == 10


@pytest.mark.parametrize(
    "name, where, message",
    [
        (
            "load-error",
            [
                "frontend/tests/e2e/runtime/load-error.runtime.spec.ts",
                "frontend/tests/e2e",
            ],
            ["Error: this spec does not load", "Error: No tests found"],
        ),
        (
            "duplicate-title",
            ["frontend/tests/e2e/runtime/duplicate.runtime.spec.ts"],
            [
                'Error: duplicate test title "one title twice", first declared in'
                " runtime/duplicate.runtime.spec.ts:4"
            ],
        ),
        (
            "server-down",
            ["frontend/tests/e2e"],
            [
                "Error: Process from config.webServer was not able to start. Exit"
                " code: 3"
            ],
        ),
        ("no-tests", ["frontend/tests/e2e"], ["Error: No tests found"]),
    ],
)
def test_each_error_the_run_reported_is_a_failed_case(tmp_path, name, where, message):
    """Playwright's own JUnit holds no test and no error for these."""
    _, cases = _converted(tmp_path, name)
    assert [c.classname for c in cases] == where
    assert [c.message for c in cases] == message
    assert {(c.name, c.outcome, c.kind) for c in cases} == {
        ("(the run reported an error)", "failed", "error")
    }


@pytest.mark.parametrize(
    "text, error",
    [
        (None, FileNotFoundError),
        ("", ValueError),
        ("[]", ValueError),
        ('{"suites": [], "errors": []}', ValueError),  # no rootDir
        ("cut", ValueError),
    ],
    ids=["missing", "empty", "not-a-report", "no-root", "cut-short"],
)
def test_a_report_that_cannot_be_read_whole_is_refused(tmp_path, text, error):
    report = tmp_path / "run.json"
    if text == "cut":
        whole = (REPORTS / "outcomes.json").read_text()
        text = whole[: len(whole) // 2]
    if text is not None:
        report.write_text(text)
    with pytest.raises(error):
        rc.playwright_junit(report, tmp_path / "out.xml", "page-runtime", PROBE_ROOT)


def test_a_report_from_outside_the_repository_is_refused(tmp_path):
    with pytest.raises(ValueError, match="rootDir is not in the repository"):
        rc.playwright_junit(
            REPORTS / "outcomes.json", tmp_path / "x.xml", "page-runtime", RUNNER_ROOT
        )


def _claim_problems(world: World) -> List[str]:
    """The E4 claim-tests check's problems, as runs.json lists each one."""
    out = world.tmp / "record"
    world.main(out=out)
    checks = json.loads((out / "runs.json").read_text())["checks"]
    (claims,) = [c for c in checks if c["subject"] == "claim tests"]
    return claims["problems"]


@pytest.fixture
def outcomes_world(world, tmp_path):
    """A world whose page-runtime report is outcomes.json, written as JUnit."""
    out, _ = _converted(tmp_path, "outcomes")
    world.suite_reports["page-runtime.xml"] = out.read_text()
    return world


def _cite(world: World, name: Optional[str], path: str = OUTCOMES) -> str:
    target = f"test:{path}" + ("" if name is None else f"::{name}")
    world.registry.targets.append((target, "docs/sdk/visual.md"))
    return target


@pytest.mark.parametrize(
    "name, line",
    [
        ("a test fails", "failed in page-runtime at {short}"),
        (
            "a test fails on its first attempt and passes on its retry",
            "passed in page-runtime only on retry 1 at {short}",
        ),
        (
            "a test marked test.fail() fails as expected",
            "marked test.fail() in page-runtime: an expected failure holds no claim",
        ),
        (
            "a test marked test.fail() passes",
            "marked test.fail() in page-runtime: an expected failure holds no claim",
        ),
        (
            "a test that skips itself on a condition",
            "skipped in page-runtime at {short} (skip: the condition holds)",
        ),
        ("a test marked fixme", "skipped in page-runtime at {short} (fixme)"),
        (
            "with no violation",
            f"no test in {OUTCOMES} has this title at {{short}}; it is part of 2"
            " titles there: cite one as written",
        ),
        (
            "a test that was renamed",
            f"no test in {OUTCOMES} has this title at {{short}}",
        ),
        # A placeholder takes no describe title (` › `): `${x}` cannot be
        # "outer › mid", and `b`'s own title is not the target.
        ("${x} › b", f"no test in {OUTCOMES} has this title at {{short}}"),
        (
            "${x}",
            "a title made only of placeholders (${...}) names every test of its file",
        ),
        (
            "${a} ${b} ${c} ${d}",
            "4 placeholders (${...}) in one title; cite a title with at most 3",
        ),
        (None, "failed in page-runtime at {short}"),
    ],
)
def test_each_playwright_target_line_says_what_happened(outcomes_world, name, line):
    target = _cite(outcomes_world, name)
    problems = _claim_problems(outcomes_world)
    said = line.replace("{short}", RC[:12])
    assert f"{target}: {said}" in problems, problems
    assert [p for p in problems if p.startswith(f"{target}: ")] == [f"{target}: {said}"]
    assert not [p for p in problems if "not in the suites' JUnit" in p]


@pytest.mark.parametrize(
    "name",
    [
        "a top-level test passes",
        "a nested test passes",
        "outer › a nested test passes",
        "b",
        "outer › mid › b",
        "every change applies under ${kind}, with no violation",
    ],
)
def test_a_playwright_target_that_passed_first_time_holds(outcomes_world, name):
    target = _cite(outcomes_world, name)
    assert not [p for p in _claim_problems(outcomes_world) if p.startswith(target)]


def test_a_failing_playwright_test_names_its_project_and_first_error(outcomes_world):
    assert (
        "suite page-runtime: 4 tests failed or errored in page-runtime.xml (first:"
        f" {OUTCOMES}::a test fails; Error: VISUAL_PACKAGE_DIR is not set)"
    ) in _claim_problems(outcomes_world)


@pytest.mark.parametrize(
    "target, line",
    [
        (
            "test:frontend/tests/e2e/accessibility.spec.ts::has no violation",
            "Playwright project extended runs it, and no rc-evidence leg runs extended",
        ),
        (
            "test:frontend/tests/e2e/marketing.site.spec.ts::fits a phone",
            "Playwright project site runs it, and no rc-evidence leg runs site",
        ),
        (
            "test:frontend/tests/e2e/fixtures/launch.fixture.ts",
            "no Playwright project runs frontend/tests/e2e/fixtures/launch.fixture.ts",
        ),
    ],
)
def test_a_playwright_target_no_leg_runs_is_named_with_its_project(world, target, line):
    """In place of ``no suite in SUITES runs it`` (and never read as missing
    from a report): the project that runs it, or that none does."""
    world.registry.targets.append((target, "docs/c.md"))
    problems = _claim_problems(world)
    assert f"{target}: {line}" in problems, problems
    assert not [
        p for p in problems if p.startswith(target) and p != f"{target}: {line}"
    ]
    assert rc.suite_of(target) is None


def test_a_project_no_leg_runs_is_named_even_when_the_suites_did_not_run(world):
    world.set_runs("rc-evidence.yml", [])
    target = "test:frontend/tests/e2e/accessibility.spec.ts::has no violation"
    world.registry.targets.append((target, "docs/c.md"))
    _fails(
        world,
        "the suites did not run at the RC",
        f"{target}: Playwright project extended runs it, and no rc-evidence leg"
        " runs extended",
    )


def test_a_target_of_a_project_with_no_report_is_named_as_not_judged(world):
    world.suite_reports["page-runtime.xml"] = None
    _cite(world, "a top-level test passes")
    problems = _claim_problems(world)
    assert "suite page-runtime: no readable JUnit report page-runtime.xml" in problems
    assert (
        f"test:{OUTCOMES}::a top-level test passes: not judged: page-runtime left no"
        f" report at {RC[:12]}"
    ) in problems


def test_an_empty_playwright_report_is_named_by_its_project(world):
    world.suite_reports["journeys.xml"] = _junit([])
    assert "suite journeys: journeys.xml holds no test" in _claim_problems(world)


def test_a_spec_that_did_not_load_is_its_error_and_its_targets_are_not_found(
    world, tmp_path
):
    """No test of the project ran; the converter's error case names why."""
    out, _ = _converted(tmp_path, "load-error")
    world.suite_reports["page-runtime.xml"] = out.read_text()
    path = "frontend/tests/e2e/runtime/load-error.runtime.spec.ts"
    target = _cite(world, "never declared", path)
    problems = _claim_problems(world)
    assert f"{target}: no test in {path} has this title at {RC[:12]}" in problems
    assert (
        "suite page-runtime: 2 tests failed or errored in page-runtime.xml (first:"
        f" {path}::(the run reported an error); Error: this spec does not load)"
    ) in problems


def test_playwright_tests_are_routed_to_their_project_before_jest():
    """jest's root holds frontend/tests/e2e, but its testMatch is
    ``*.test.ts(x)``: only the browser suite's session of the file's project
    runs a Playwright spec."""
    assert rc.suite_of(CITED) == "browser"
    assert rc.session_of(CITED)[1].project == "page-runtime"
    journey = "test:frontend/tests/e2e/dialog-focus.journey.spec.ts::x"
    assert rc.session_of(journey)[1].project == "journeys"
    assert rc.suite_of("test:frontend/src/tests/a.test.tsx::x") == "frontend"
    (frontend,) = rc.SUITES["frontend"]
    assert not frontend.runs(APPLY) and frontend.runs("frontend/src/tests/a.test.tsx")
    assert rc.playwright_projects_of(APPLY) == ["page-runtime"]
    assert rc.playwright_projects_of(
        "frontend/tests/e2e/visual-regression.spec.ts"
    ) == ["visual"]
    assert rc.playwright_projects_of("frontend/src/tests/a.spec.ts") == []
    # The jest rules, unchanged (scripts/doc_claims.py loads them).
    assert rc.JEST_FILE.fullmatch("tests/e2e/runtime/apply.runtime.spec.ts")
    assert rc.jest_title_pattern("judges a %s metric").fullmatch(
        "judges a count metric"
    )


def test_the_browser_suite_runs_its_projects_in_the_pull_request_jobs_order():
    sessions = rc.SUITES["browser"]
    assert [(s.report, s.args, s.check) for s in sessions] == [
        ("journeys.xml", ("--project=journeys",), ""),
        (
            "page-runtime.xml",
            ("--project=page-runtime",),
            "scripts/check_page_runtime_run.py",
        ),
    ]
    assert {s.runner for s in sessions} == {"playwright"}
    assert rc.suite_job("browser") == "browser suites (browser)"
    assert rc.suite_job("browser") in rc.REQUIRED_JOBS["rc-evidence.yml"]
    assert (REPO_ROOT / sessions[1].check).is_file()


@pytest.mark.parametrize(
    "session",
    [
        rc.Invocation("x.xml", ("--project=extended", "--grep=x"), runner="playwright"),
        rc.Invocation("x.xml", ("--project=nightly",), runner="playwright"),
        rc.Invocation("x.xml", (), runner="playwright"),
    ],
    ids=["more-than-the-project", "no-such-project", "no-project"],
)
def test_a_playwright_session_runs_one_project_of_the_config(monkeypatch, session):
    monkeypatch.setattr(rc, "SUITES", {"browser": (session,)})
    with pytest.raises(ValueError, match="runs one project"):
        rc._legs()


# ---------------------------------------------------------------------------
# The sharded suites (#1895): every shard reports, and every shard's report
# is read
# ---------------------------------------------------------------------------
NOBODY = "backend/tests/integration/test_new.py::test_no_shard_runs"
BENCHMARK = "absolute-timing benchmark; set RUN_BENCHMARKS=1 to run it"


def _shard_row(text: str) -> str:
    (row,) = [
        line
        for line in text.splitlines()
        if line.startswith("| E4 | every test ran in exactly one shard |")
    ]
    return row


def _plant_docs(world: World, suite: str, change: Callable[[Dict[str, Any]], None]):
    """Every shard report of *suite*, changed by *change*."""
    for name, leg in rc.LEGS.items():
        if leg.suite == suite and leg.shard:
            doc = world.shard_doc(name)
            change(doc)
            world.shard_reports[leg.shard_report] = json.dumps(doc)


@pytest.mark.regression
def test_unit_and_integration_run_in_four_shards_and_the_rest_whole():
    sharded = {
        name: (leg.suite, leg.shard, leg.of)
        for name, leg in rc.LEGS.items()
        if leg.shard
    }
    assert sharded == {
        **{f"unit-{i}": ("unit", i, 4) for i in range(1, 5)},
        **{f"integration-{i}": ("integration", i, 4) for i in range(1, 5)},
    }
    # The sessions run whole are in the first shard only: e2e and contract
    # as integration-tests.yml's shard 1 runs them, performance with unit.
    reports = {name: [i.report for i in leg.sessions] for name, leg in rc.LEGS.items()}
    assert reports["integration-1"] == ["integration-1.xml", "e2e.xml", "contract.xml"]
    assert reports["unit-1"] == ["unit-1.xml", "performance.xml"]
    for index in (2, 3, 4):
        assert reports[f"integration-{index}"] == [f"integration-{index}.xml"]
        assert reports[f"unit-{index}"] == [f"unit-{index}.xml"]
    # Every other suite is one leg under its own name, as before.
    whole = [name for name, leg in rc.LEGS.items() if not leg.shard]
    assert whole == [s for s in rc.SUITES if s not in ("unit", "integration")]
    for name in whole:
        assert rc.LEGS[name].sessions == rc.SUITES[name]


def test_the_shard_variables_and_report_names_are_the_plugins_and_checkers():
    import fnmatch

    from backend.tests import shard

    assert (rc.SHARD_SPEC, rc.SHARD_REPORT) == (shard.ENV_SHARD, shard.ENV_REPORT)
    for leg in rc.LEGS.values():
        if leg.shard:
            assert fnmatch.fnmatch(leg.shard_report, rc.SHARD_CHECK.REPORT_GLOB)


def test_a_green_release_proves_each_sharded_suite_ran_every_test_once(world):
    code, text = world.main()
    assert code == 0, text
    row = _shard_row(text)
    assert "| PASS |" in row
    assert (
        "backend/tests/integration: 8 tests in 4 shards, each ran exactly once" in row
    )
    assert (
        "backend/tests/installer_sweeps backend/tests/realistic backend/tests/unit:"
        " 6 tests in 4 shards, each ran exactly once"
    ) in row


def test_a_test_no_shard_runs_fails(world):
    """PEK13-4's plant: a test every shard collected and none selected."""
    _plant_docs(
        world,
        "integration",
        lambda doc: doc.update(collected=sorted(doc["collected"] + [NOBODY])),
    )
    text = _fails(
        world,
        f"backend/tests/integration: 1 collected but selected by no shard ['{NOBODY}']",
    )
    assert "| FAIL |" in _shard_row(text)


def test_a_test_whose_id_differs_between_shards_fails(world):
    """The way a test lands in no shard, or two: a node id built from an
    address or uuid4() is another id in each shard's process."""

    def unstable(doc: Dict[str, Any]) -> None:
        mine = (
            f"backend/tests/integration/test_x.py::test_x[<object at 0x{doc['shard']}>]"
        )
        doc["collected"] = sorted(doc["collected"] + [mine])
        if doc["shard"] == 2:
            doc["selected"] = sorted(doc["selected"] + [mine])
            doc["ran"].append(
                {"nodeid": mine, "outcome": "passed", "skip_reason": None}
            )

    _plant_docs(world, "integration", unstable)
    _fails(
        world,
        "backend/tests/integration: shard 2 collected a different list from shard 1"
        " (node ids differ between processes?)",
    )
    # The table cell is cut at 400 characters; the record keeps every line.
    record = json.loads((world.tmp / "out" / "runs.json").read_text())
    (check,) = [
        c
        for c in record["checks"]
        if c["subject"] == "every test ran in exactly one shard"
    ]
    assert (
        "backend/tests/integration: 1 collected but selected by no shard"
        " ['backend/tests/integration/test_x.py::test_x[<object at 0x1>]']"
    ) in check["problems"]


@pytest.mark.parametrize("mode", ["download", "in the workflow"])
def test_a_shard_without_its_junit_fails_naming_the_shard(world, mode):
    world.suite_reports["integration-3.xml"] = None
    code, text = world.main() if mode == "download" else world.in_workflow()
    assert code == 1 and text.rstrip().endswith("RC EVIDENCE: FAIL"), text
    assert (
        "suite integration (shard 3 of 4): no readable JUnit report integration-3.xml"
        in text
    )


def test_a_shard_whose_artifact_is_missing_fails_naming_the_shard(world):
    run = world.ids["rc-evidence.yml"]
    world.artifacts[(run, "rc-evidence-junit-unit-2")] = None
    _fails(
        world,
        f"suite unit (shard 2 of 4): no rc-evidence-junit-unit-2 artifact in run {run}",
        "suite unit (shard 2 of 4): no readable JUnit report unit-2.xml",
    )
    _fails(world, "suite unit (shard 2 of 4): no shard report shard-unit-2.json")


@pytest.mark.parametrize("mode", ["download", "in the workflow"])
def test_a_shard_without_its_shard_report_fails_naming_the_shard(world, mode):
    world.shard_reports["shard-integration-4.json"] = None
    code, text = world.main() if mode == "download" else world.in_workflow()
    assert code == 1 and text.rstrip().endswith("RC EVIDENCE: FAIL"), text
    row = _shard_row(text)
    assert (
        "suite integration (shard 4 of 4): no shard report shard-integration-4.json"
        in row
    )
    assert "backend/tests/integration: shard(s) [4] of 4 have no report" in row


def test_a_shard_killed_before_its_report_was_written_fails(world):
    """shard.py claims the file when the session starts; a session cancelled
    at the job's limit leaves it empty."""
    world.shard_reports["shard-integration-2.json"] = ""
    _fails(
        world,
        "suite integration (shard 2 of 4): shard-integration-2.json: empty (the"
        " session did not finish writing it)",
    )


@pytest.mark.parametrize("outcome", ["failed", "errored"])
def test_a_failure_in_one_shard_fails(world, outcome):
    world.report_cases["integration-2.xml"] = [
        ("backend.tests.integration.test_w", "test_1", "passed"),
        ("backend.tests.integration.test_w", "test_5", outcome),
    ]
    text = _fails(
        world,
        "suite integration (shard 2 of 4): 1 tests failed or errored in"
        " integration-2.xml (first: backend.tests.integration.test_w::test_5)",
    )
    word = "failed" if outcome == "failed" else "error"
    assert (
        f"backend/tests/integration: shard 2: backend.tests.integration.test_w::test_5"
        f" {word}" in _shard_row(text)
    )


def test_a_skip_in_unit_passes_as_before_and_in_integration_only_the_benchmark(world):
    # unit: any skip, as before it was sharded (E4 judges a target's skip).
    world.cases.append(("backend.tests.unit.x.test_zeta", "test_skips", "skipped"))
    code, text = world.main()
    assert code == 0, text
    # integration: integration-tests.yml's one reason, and no other.
    world.report_cases["integration-1.xml"] = [
        ("backend.tests.integration.test_w", "test_0", "passed"),
        ("backend.tests.integration.test_w", "test_4", "skipped"),
    ]
    text = _fails(world, "was skipped, and its reason is not allowed: 'no reason'")
    assert "| FAIL |" in _shard_row(text)

    def benchmark(doc: Dict[str, Any]) -> None:
        for record in doc["ran"]:
            if record["outcome"] == "skipped":
                record["skip_reason"] = BENCHMARK

    _plant_docs(world, "integration", benchmark)
    code, text = world.main()
    assert code == 0, text


@pytest.mark.parametrize(
    "change, needle",
    [
        (
            lambda doc: doc.update(ignore=doc["ignore"] + ["backend/tests/unit/core"]),
            "narrowed by ignore=['backend/tests/unit/chart', 'backend/tests/unit/core']",
        ),
        (lambda doc: doc.update(ignore=[]), None),
        (
            lambda doc: doc.update(markexpr="not slow"),
            "narrowed by markexpr='not slow'",
        ),
        (
            lambda doc: doc.update(disabled_plugins=["cov", "xdist"]),
            "narrowed by disabled_plugins=['xdist']",
        ),
        (lambda doc: doc.update(of=5), "shard-unit-1.json is shard 1 of 5"),
        (
            lambda doc: doc.update(suite="backend/tests/unit"),
            "shard-unit-1.json is a report of 'backend/tests/unit', not",
        ),
    ],
    ids=[
        "another-ignore",
        "unit-without-its-own-ignore",
        "a-marker",
        "another-plugin-off",
        "another-count",
        "another-tree",
    ],
)
def test_a_shard_that_ran_something_else_fails(world, change, needle):
    """Only the session's own --ignore is not a narrowing; a report of another
    count or tree is not this suite's."""
    doc = world.shard_doc("unit-1")
    change(doc)
    world.shard_reports["shard-unit-1.json"] = json.dumps(doc)
    code, text = world.main()
    if needle is None:
        # unit's own --ignore missing from the report is not narrowing.
        assert code == 0, text
        return
    assert code == 1, text
    assert needle in _shard_row(text), _shard_row(text)


# ---------------------------------------------------------------------------
# The registry at the tag
# ---------------------------------------------------------------------------
def test_one_untested_unit_fails(world):
    world.registry.untested = 1
    _fails(world, "1 units are untested")


def test_pending_documents_fail(world):
    world.registry.pending = 3
    _fails(world, "CLAIMS_PENDING lists 3 documents")


def test_a_registry_problem_fails(world):
    world.registry.problems = ["docs/a.md:3: unregistered unit 'x'"]
    _fails(world, "registry: docs/a.md:3: unregistered unit")


def test_a_tree_that_is_not_the_tag_fails(world):
    world.head = OLD
    _fails(world, f"is {OLD}, not the RC")


def test_the_real_registry_is_read_as_doc_claims_counts_it():
    """read_registry on this tree agrees with scripts/doc_claims.py itself: its
    problems, the pending and deferred lists, the untested units, and every
    test: target of the registries (plus each mechanism's test)."""
    registry = rc.read_registry(REPO_ROOT)
    spec = importlib.util.spec_from_file_location(
        "doc_claims_for_rc_test", REPO_ROOT / "scripts" / "doc_claims.py"
    )
    claims = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = claims
    spec.loader.exec_module(claims)
    result = claims.check(REPO_ROOT)
    assert registry.problems == result.problems
    assert registry.pending == len(claims.CLAIMS_PENDING)
    assert registry.deferred == len(claims.CLAIMS_DEFERRED)
    untested = sum(
        v for k, v in result.counts["dispositions"].items() if k.startswith("untested:")
    )
    assert registry.untested == untested
    named = set()
    for path in (REPO_ROOT / rc.CLAIMS).rglob("*.toml"):
        for entry in tomllib.loads(path.read_text(encoding="utf-8")).get("unit", []):
            for target in entry["by"]:
                if target.startswith("test:"):
                    named.add(target)
                elif target.startswith("mechanism:"):
                    named.add(
                        "test:" + claims.MECHANISMS[target[len("mechanism:") :]].test
                    )
    assert {t for t, _ in registry.targets} == named
    assert named, "the registries name no test: the comparison checked nothing"


# ---------------------------------------------------------------------------
# E7: staging, with --staging
# ---------------------------------------------------------------------------
def test_a_green_staging_deploy_passes(world):
    world.with_staging()
    code, text = world.main()
    assert code == 0, text
    assert "green after the deploy" in text
    assert "api_live_target_group" not in text  # the private files are read, not copied


def _synthetic(run_id: int, created: str) -> Dict[str, Any]:
    return _run(
        run_id, "synthetic.yml", event="schedule", ref="main", sha=OLD, created=created
    )


def test_a_synthetic_history_of_more_than_100_runs_passes(world):
    """The lists start at the RC commit's time, so the runs before it are not
    read: a workflow's whole history passing 100 runs does not fail E7."""
    world.with_staging()
    for n in range(150):
        created = f"2026-10-{1 + n % 28:02d}T0{n % 10}:17:00Z"
        world.add_run("synthetic.yml", _synthetic(5000 + n, created))
    assert len(world.runs("synthetic.yml")) > 100
    code, text = world.main()
    assert code == 0, text
    bound = "created=" + urllib.parse.quote(">=" + COMMIT_TIME, safe="")
    lists = [
        c[1]
        for c in world.calls
        if c[0] == "api"
        and ("deploy.yml/runs?" in c[1] or "synthetic.yml/runs?" in c[1])
    ]
    assert lists and all(bound in path for path in lists), lists


def test_more_than_a_page_after_the_commit_is_read_page_by_page(world):
    world.with_staging()
    for n in range(120):
        created = f"2026-11-03T{n // 6:02d}:{(n % 6) * 10:02d}:00Z"
        world.add_run("synthetic.yml", _synthetic(8000 + n, created))
    code, text = world.main()
    assert code == 0, text
    pages = [c for c in world.calls if c[0] == "api" and "synthetic.yml/runs" in c[1]]
    assert [c[1].rsplit("&page=", 1)[1] for c in pages] == ["1", "2"]


def test_a_list_longer_than_the_pages_read_is_refused(world, monkeypatch):
    monkeypatch.setattr(rc, "MAX_PAGES", 1)
    world.with_staging()
    for n in range(120):
        created = f"2026-11-03T{n // 6:02d}:{(n % 6) * 10:02d}:00Z"
        world.add_run("synthetic.yml", _synthetic(8000 + n, created))
    _fails(world, "synthetic.yml: more than 100 runs; none is read")


def test_a_live_image_of_the_previous_release_fails(world):
    world.with_staging()
    (world.staging / "live-image-version.txt").write_text("0.29.0\n")
    _fails(world, f"live image v0.29.0, not {TAG}")


def test_no_deploy_of_the_tag_fails(world):
    world.with_staging()
    world.set_runs("deploy.yml", world.runs("deploy.yml")[1:])
    _fails(world, f"no Deploy run of {TAG} to staging")


def test_a_failed_deploy_fails(world):
    world.with_staging()
    world.runs("deploy.yml")[0]["conclusion"] = "failure"
    _fails(world, "Deploy run 7000 concluded failure")


def test_too_few_green_synthetic_runs_fail(world):
    world.with_staging()
    world.runs("synthetic.yml")[2]["conclusion"] = "skipped"
    _fails(world, "2 green Synthetic check runs after the deploy; at least 3")


def test_a_failed_synthetic_run_after_the_deploy_needs_a_disposition(world):
    world.with_staging()
    world.runs("synthetic.yml").append(
        _run(
            7200,
            "synthetic.yml",
            event="schedule",
            ref="main",
            sha=OLD,
            conclusion="failure",
            created="2026-11-02T13:47:00Z",
        )
    )
    _fails(world, "run 7200 (Synthetic check, failure)")


def test_a_target_group_that_is_not_reported_live_fails(world):
    world.with_staging()
    (world.staging / "live-target-group.txt").write_text(
        "REFUSED: the rules disagree\n"
    )
    _fails(world, "has no 'ok: <colour> is live' line")


@pytest.mark.parametrize("name", rc.STAGING_FILES)
def test_a_missing_staging_check_fails(world, name):
    world.with_staging()
    (world.staging / name).unlink()
    _fails(world, f"{name} is not in the staging directory")


def test_an_empty_list_of_read_only_checks_fails(world):
    world.with_staging()
    (world.staging / "read-only-checks.md").write_text("\n")
    _fails(world, "read-only-checks.md is empty")


# ---------------------------------------------------------------------------
# --suite: what rc-evidence.yml's suites jobs run
# ---------------------------------------------------------------------------
def test_a_suite_runs_every_session_and_fails_if_any_did(tmp_path, monkeypatch):
    calls: List[Tuple[List[str], Dict[str, str]]] = []

    class Done:
        def __init__(self, code):
            self.returncode = code

    def runner(command, cwd, env, check):
        calls.append((command, env))
        assert cwd == str(rc.ROOT) and check is False
        return Done(1 if "e2e.xml" in command[-1] else 0)

    # The first shard runs its slice of integration, then e2e and contract
    # whole: a spec the job's environment held slices none of them but the
    # first, which gets its own.
    monkeypatch.setenv(rc.SHARD_SPEC, "3/4")
    monkeypatch.setenv(rc.SHARD_REPORT, str(tmp_path / "shard-leaked.json"))
    first = rc.LEGS["integration-1"]
    assert rc.run_suite("integration-1", tmp_path, runner=runner) == 1
    assert len(calls) == len(rc.SUITES["integration"]) == 3  # it ran them all
    assert [i.report for i in first.sessions] == [
        "integration-1.xml",
        "e2e.xml",
        "contract.xml",
    ]
    for (command, env), invocation in zip(calls, first.sessions):
        assert command[-1] == f"--junitxml={tmp_path / invocation.report}"
        assert "-x" not in command and "--exitfirst" not in command
        for key, value in invocation.env:
            assert env[key] == value
    (_, sliced), *whole = calls
    assert sliced[rc.SHARD_SPEC] == "1/4"
    assert sliced[rc.SHARD_REPORT] == str(tmp_path / "shard-integration-1.json")
    for _, env in whole:
        assert rc.SHARD_SPEC not in env and rc.SHARD_REPORT not in env
    # Every other shard runs its slice of integration alone.
    for index in (2, 3, 4):
        calls.clear()
        assert rc.run_suite(f"integration-{index}", tmp_path, runner=runner) == 0
        ((command, env),) = calls
        assert "backend/tests/integration/" in command
        assert command[-1] == f"--junitxml={tmp_path / f'integration-{index}.xml'}"
        assert env[rc.SHARD_SPEC] == f"{index}/4"
        assert env[rc.SHARD_REPORT] == str(tmp_path / f"shard-integration-{index}.json")
    # A suite run whole is sliced by nothing.
    calls.clear()
    assert rc.run_suite("smoke", tmp_path, runner=runner) == 0
    ((command, env),) = calls
    assert rc.SHARD_SPEC not in env and rc.SHARD_REPORT not in env
    # The chart suite: its tree, with the variable its module skips without.
    calls.clear()
    assert rc.run_suite("chart", tmp_path, runner=runner) == 0
    ((command, env),) = calls
    assert "backend/tests/unit/chart" in command
    assert env["EXPERIMENTLY_CHART_TESTS"] == "1"


def test_the_frontend_suite_runs_jest_and_writes_its_report_as_junit(tmp_path):
    seen: Dict[str, Any] = {}

    class Done:
        returncode = 0

    def runner(command, cwd, env, check):
        seen["command"], seen["cwd"] = command, cwd
        out = next(a for a in command if a.startswith("--outputFile=")).split("=", 1)[1]
        beta = str(rc.ROOT / "frontend/src/tests/beta.test.tsx")
        pathlib.Path(out).write_text(
            json.dumps(
                {
                    "testResults": [
                        {
                            "name": beta,
                            "status": "passed",
                            "assertionResults": [
                                {"fullName": "Beta loads", "status": "passed"}
                            ],
                        }
                    ]
                }
            )
        )
        return Done()

    assert rc.run_suite("frontend", tmp_path, runner=runner) == 0
    assert seen["cwd"] == str(rc.ROOT / "frontend")
    assert seen["command"][:3] == ["npx", "jest", "--watchAll=false"]
    assert "--passWithNoTests" not in seen["command"]
    cases = rc.read_junit(tmp_path / "frontend.xml")
    assert [(c.classname, c.outcome) for c in cases] == [
        ("frontend/src/tests/beta.test.tsx", "passed")
    ]


def test_a_frontend_suite_that_wrote_no_report_fails(tmp_path):
    class Done:
        returncode = 0

    assert rc.run_suite("frontend", tmp_path, runner=lambda c, **k: Done()) == 1


def test_the_suites_report_names_are_unique():
    """The verify job merges every leg's artifact into one directory."""
    names = [i.report for invocations in rc.SUITES.values() for i in invocations]
    assert len(names) == len(set(names))
    files = [i.report for leg in rc.LEGS.values() for i in leg.sessions] + [
        leg.shard_report for leg in rc.LEGS.values() if leg.shard
    ]
    assert len(files) == len(set(files))


def test_the_demo_simulators_run_as_a_session_each(tmp_path):
    """Both simulators import a module named ``traffic``: one session each."""
    calls: List[List[str]] = []

    class Done:
        returncode = 0

    def runner(command, cwd, env, check):
        calls.append(command)
        return Done()

    assert rc.run_suite("demo-simulators", tmp_path, runner=runner) == 0
    assert [c[3] for c in calls] == [
        "demo/shoplab/simulator",
        "demo/streampulse/simulator",
    ]
    calls.clear()
    assert rc.run_suite("sdk-python", tmp_path, runner=runner) == 0
    (command,) = calls
    assert command[3:7] == ["sdk/python/tests", "--rootdir=.", "-o", "addopts="]


def test_the_sdk_js_suite_runs_jest_in_its_own_tree(tmp_path):
    seen: Dict[str, Any] = {}

    class Done:
        returncode = 0

    def runner(command, cwd, env, check):
        seen["command"], seen["cwd"] = command, cwd
        out = next(a for a in command if a.startswith("--outputFile=")).split("=", 1)[1]
        test = str(rc.ROOT / "sdk/js/__tests__/client.test.ts")
        result = {
            "fullName": "Client maps the flag",
            "title": "maps the flag",
            "status": "passed",
        }
        pathlib.Path(out).write_text(
            json.dumps(
                {
                    "testResults": [
                        {"name": test, "status": "passed", "assertionResults": [result]}
                    ]
                }
            )
        )
        return Done()

    assert rc.run_suite("sdk-js", tmp_path, runner=runner) == 0
    assert seen["cwd"] == str(rc.ROOT / "sdk" / "js")
    assert "--ci" in seen["command"]
    cases = rc.read_junit(tmp_path / "sdk-js.xml")
    assert rc.target_problem(SDK_JS, cases, "x") is None


def _as_project(node: Dict[str, Any], project: str) -> None:
    """Every test of a report's suite tree, as one of *project*."""
    for spec in node.get("specs", []):
        for test in spec["tests"]:
            test["projectName"] = project
    for child in node.get("suites", []):
        _as_project(child, project)


def _browser_runner(calls: List[Tuple[List[str], str, Dict[str, str]]], run: str):
    """A runner for the browser suite: each Playwright run writes regenerate.py's
    report *run* (the listing writes listing.json) where the session asks, as
    a run of the project it names in this tree's frontend/tests/e2e; the check
    exits 0."""

    class Done:
        returncode = 0

    def runner(command, cwd, env, check):
        calls.append((command, cwd, env))
        assert check is False
        if command[:3] == ["npx", "playwright", "test"]:
            name = "listing" if "--list" in command else run
            data = json.loads((REPORTS / f"{name}.json").read_text())
            data["config"]["rootDir"] = str(rc.ROOT / rc.PLAYWRIGHT_ROOT)
            (project,) = [
                a.split("=", 1)[1] for a in command if a.startswith("--project=")
            ]
            for suite in data["suites"]:
                _as_project(suite, project)
            out = env["PLAYWRIGHT_JSON_OUTPUT_FILE"]
            pathlib.Path(out).write_text(json.dumps(data))
        return Done()

    return runner


def test_the_browser_suite_runs_each_project_as_browser_e2e_does(tmp_path, monkeypatch):
    """Each project whole, journeys first; page-runtime listed before its run
    and checked after it, as the pull request job's steps do; each JSON report
    where the session says, whatever the job's environment names."""
    for name in rc.PLAYWRIGHT_JSON_VARIABLES:
        monkeypatch.setenv(name, str(tmp_path / "elsewhere.json"))
    calls: List[Tuple[List[str], str, Dict[str, str]]] = []
    assert (
        rc.run_suite(
            "browser", tmp_path, runner=_browser_runner(calls, "page-runtime-run")
        )
        == 0
    )
    frontend = str(rc.ROOT / "frontend")
    assert [(c[0], c[1]) for c in calls] == [
        (
            ["npx", "playwright", "test", "--project=journeys", "--reporter=list,json"],
            frontend,
        ),
        (
            [
                "npx",
                "playwright",
                "test",
                "--project=page-runtime",
                "--list",
                "--reporter=json",
            ],
            frontend,
        ),
        (
            [
                "npx",
                "playwright",
                "test",
                "--project=page-runtime",
                "--reporter=list,json",
            ],
            frontend,
        ),
        (
            [
                sys.executable,
                "scripts/check_page_runtime_run.py",
                str(tmp_path / "page-runtime.list.json"),
                str(tmp_path / "page-runtime.playwright.json"),
                "frontend/tests/e2e",
            ],
            str(rc.ROOT),
        ),
    ]
    written = [c[2].get("PLAYWRIGHT_JSON_OUTPUT_FILE") for c in calls[:3]]
    assert written == [
        str(tmp_path / "journeys.playwright.json"),
        str(tmp_path / "page-runtime.list.json"),
        str(tmp_path / "page-runtime.playwright.json"),
    ]
    for _, _, env in calls:
        assert "PLAYWRIGHT_JSON_OUTPUT_NAME" not in env
        assert "PLAYWRIGHT_JSON_OUTPUT_DIR" not in env
    assert len(rc.read_junit(tmp_path / "page-runtime.xml")) == 106


def test_a_browser_suite_whose_test_passed_only_on_its_retry_fails(tmp_path, capsys):
    """Playwright exits 0 then; the leg does not."""
    calls: List[Tuple[List[str], str, Dict[str, str]]] = []
    assert (
        rc.run_suite("browser", tmp_path, runner=_browser_runner(calls, "outcomes"))
        == 1
    )
    said = capsys.readouterr().out
    assert "rc-evidence: suite browser: journeys.xml: 4 tests did not pass" in said
    assert "rc-evidence: suite browser: page-runtime.xml: 4 tests did not pass" in said


def test_a_browser_suite_that_wrote_no_report_fails_and_reads_no_old_one(tmp_path):
    (tmp_path / "page-runtime.playwright.json").write_text(
        (REPORTS / "page-runtime-run.json").read_text()
    )

    class Done:
        returncode = 0

    assert rc.run_suite("browser", tmp_path, runner=lambda c, **k: Done()) == 1
    assert not (tmp_path / "page-runtime.playwright.json").exists()
    assert not (tmp_path / "page-runtime.xml").exists()


# ---------------------------------------------------------------------------
# E4 (PE 13): the published SDKs and the demo apps, test by test; the other
# SDKs at job level, named as the residual
# ---------------------------------------------------------------------------
def test_the_sdk_and_demo_targets_pass_test_by_test_and_the_residual_is_named(world):
    code, text = world.main()
    assert code == 0, text
    row = next(line for line in text.splitlines() if "(residual)" in line)
    assert "| E4 | other SDKs' targets (residual) | PASS |" in row
    assert "test level: sdk/js, sdk/python" in row
    assert "job level only (sdk-unit-tests.yml, no test-level report):" in row
    assert "go (1)" in row and "java (1)" in row and "ios (0)" in row
    claim = next(line for line in text.splitlines() if "| claim tests |" in line)
    assert "10/10 targets passed" in claim


@pytest.mark.parametrize(
    "report, case, needle",
    [
        (
            "sdk-python.xml",
            ("sdk.python.tests.test_client.TestFlags", "test_maps_the_flag", "skipped"),
            f"{SDK_PY}: skipped at {RC[:12]}",
        ),
        (
            "sdk-js.xml",
            (
                "sdk/js/__tests__/client.test.ts",
                "Client maps the flag",
                "failed",
                "maps the flag",
            ),
            f"{SDK_JS}: failed at {RC[:12]}",
        ),
        (
            "demo-shoplab.xml",
            (
                "demo/shoplab/src/__tests__/search.test.tsx",
                "Search flag on: fuzzy engine",
                "skipped",
                "flag on: fuzzy engine",
            ),
            f"{DEMO_JEST}: skipped at {RC[:12]}",
        ),
        (
            "demo-streampulse-simulator.xml",
            ("demo.streampulse.simulator.test_story", "test_the_story_runs", "failed"),
            f"{DEMO_SIM}: failed at {RC[:12]}",
        ),
    ],
)
def test_an_sdk_or_demo_target_that_did_not_pass_fails(world, report, case, needle):
    world.report_cases[report] = [case]
    _fails(world, needle)


def test_an_sdk_target_missing_from_its_report_fails(world):
    world.report_cases["sdk-python.xml"] = [
        ("sdk.python.tests.test_client.TestFlags", "test_other", "passed")
    ]
    _fails(world, f"{SDK_PY}: not in the suites' JUnit at {RC[:12]}")


@pytest.mark.parametrize(
    "report", ["sdk-python.xml", "sdk-js.xml", "demo-streampulse.xml"]
)
def test_a_missing_sdk_or_demo_report_fails(world, report):
    world.suite_reports[report] = None
    _fails(world, f"no readable JUnit report {report}")


def test_a_held_target_fails_when_its_sdk_job_did_not_succeed(world):
    job = next(j for j in world.jobs("sdk-unit-tests.yml") if j["name"] == "go")
    job["conclusion"] = "failure"
    run_id = world.ids["sdk-unit-tests.yml"]
    _fails(
        world,
        f"1 targets in sdk/go: its job in sdk-unit-tests.yml run {run_id} is failure",
    )


def test_a_published_sdks_target_is_never_held_at_job_level():
    assert rc.sdk_job_of(SDK_GO) == "go"
    assert rc.sdk_job_of("test:sdk/openfeature-python/tests/test_provider.py") == (
        "openfeature-python"
    )
    for target in (
        SDK_PY,
        SDK_JS,
        DEMO_JEST,
        DEMO_SIM,
        TARGET_FN,
        "test:sdk/README.md",
    ):
        assert rc.sdk_job_of(target) is None, target


@pytest.mark.regression
def test_a_relay_target_is_held_by_the_relay_job():
    assert rc.sdk_job_of("test:relay/tests/test_import_boundary.py") == "relay"
    assert rc.sdk_job_of("test:relay/tests/test_import_boundary.py::test_x") == "relay"
    assert rc.sdk_job_of("test:relay/README.md") is None
    assert "relay" in rc.SDK_JOBS


def test_the_real_registrys_sdk_and_demo_targets_are_each_judged_by_a_suite():
    """Every target of this tree's registries in sdk/python, sdk/js or a demo
    app is matched against a suite's report, and every other SDK's is held by
    its job: none of them falls to 'no suite reports this test'."""
    targets = [t for t, _ in rc.read_registry(REPO_ROOT).targets]
    ours = [
        t
        for t in targets
        if t.startswith(("test:sdk/python/", "test:sdk/js/", "test:demo/"))
    ]
    assert {t.split("/")[1] for t in ours} >= {"python", "js", "shoplab", "streampulse"}
    for target in ours:
        assert rc.sdk_job_of(target) is None, target
        problem = rc.target_problem(target, [], "x")
        assert problem and "not in the suites' JUnit" in problem, problem
    for target in targets:
        if target.startswith("test:sdk/") and target not in ours:
            assert rc.sdk_job_of(target) in rc.SDK_JOBS, target


# ---------------------------------------------------------------------------
# P (PE 14): the published packages against what sdk-release.yml recorded
# ---------------------------------------------------------------------------
def test_both_packages_pass_against_their_record(world):
    code, text = world.main()
    assert code == 0, text
    js = next(line for line in text.splitlines() if f"| P | npm {JS_NAME}" in line)
    py = next(line for line in text.splitlines() if f"| P | PyPI {PY_NAME}" in line)
    assert "| PASS |" in js and "unchanged at the RC; 1 published files" in js
    assert "| PASS |" in py and "unchanged at the RC; 2 published files" in py
    assert "counted (published)" in text


def test_a_pypi_file_whose_sha256_is_not_the_recorded_one_fails(world):
    world.published[WHEEL] = b"another wheel"
    _fails(world, f"{WHEEL}: PyPI's sha256 is", "run 3001 recorded")


def test_a_pypi_file_the_run_did_not_record_fails(world):
    world.web[PYPI_URL] = json.dumps(
        {
            "info": {"version": PY_VERSION, "description": GOOD_DESCRIPTION["PyPI"]},
            "urls": [
                {
                    "filename": n,
                    "digests": {"sha256": hashlib.sha256(FILES[n]).hexdigest()},
                }
                for n in (WHEEL, SDIST)
            ]
            + [
                {
                    "filename": "controlvar-0.1.1-py2-none-any.whl",
                    "digests": {"sha256": "0" * 64},
                }
            ],
        }
    ).encode()
    _fails(
        world,
        "controlvar-0.1.1-py2-none-any.whl: on PyPI; run 3001 did not record it",
    )


def test_an_npm_integrity_that_is_not_the_recorded_tarballs_fails(world):
    world.integrity = (
        "sha512-" + base64.b64encode(hashlib.sha512(b"other").digest()).decode()
    )
    _fails(
        world, f"npm's dist.integrity of {JS_VERSION}", "is not the recorded tarball's"
    )


def test_an_npm_tarball_that_is_not_the_recorded_one_fails(world):
    """The registry is consistent with itself (its integrity is the tarball's),
    but the tarball is not the one the run tested and recorded."""
    world.published[TGZ] = b"a tarball nobody tested"
    _fails(world, f"npm's tarball of {JS_VERSION} has sha256", "run 3000 recorded")


@pytest.mark.parametrize(
    "registry, install",
    [
        ("PyPI", "pip install controlvar==0.1.0"),
        ("npm", "npm install @controlvar/js-sdk@0.1.0"),
    ],
)
def test_a_description_quoting_the_previous_version_fails(world, registry, install):
    """The manifest says 0.1.1; the description the registry shows says 0.1.0."""
    current = install.replace("0.1.0", "0.1.1")
    world.descriptions[registry] = GOOD_DESCRIPTION[registry].replace(current, install)
    assert install in world.descriptions[registry]
    _fails(
        world,
        f"the {registry} description's install line quotes 0.1.0, not the manifest's 0.1.1",
    )


@pytest.mark.parametrize("registry", ["PyPI", "npm"])
def test_a_description_with_no_pinned_install_line_fails(world, registry):
    world.descriptions[registry] = (
        "# A package\n\n```bash\npip install controlvar\n```\n"
    )
    _fails(world, f"the {registry} description has no install line with a version")


@pytest.mark.parametrize("registry", ["PyPI", "npm"])
def test_a_description_with_a_relative_link_fails(world, registry):
    world.descriptions[registry] += (
        "\nSee [local evaluation](../../docs/sdk/local-evaluation.md).\n"
    )
    _fails(
        world,
        f"the {registry} description has 1 relative links (../../docs/sdk/local-evaluation.md)",
    )


@pytest.mark.parametrize("registry", ["PyPI", "npm"])
def test_a_description_that_says_unpublished_fails(world, registry):
    world.descriptions[registry] = (
        "**Not yet** published.\n\n" + world.descriptions[registry]
    )
    _fails(world, f"the {registry} description says it is not yet published")


@pytest.mark.parametrize("sdk, registry", [("js", "npm"), ("python", "PyPI")])
def test_a_registry_whose_latest_is_another_version_fails(world, sdk, registry):
    world.latest[sdk] = "0.1.0"
    name = JS_NAME if sdk == "js" else PY_NAME
    _fails(world, f"{registry}'s latest {name} is 0.1.0, not the manifest's 0.1.1")


def test_no_release_run_of_the_tag_fails(world):
    world.set_runs(rc.SDK_RELEASE, [world.release_run("python")])
    _fails(world, "no sdk-release.yml run of sdk/js/v0.1.1 succeeded")


def test_a_release_run_at_another_commit_than_its_tags_is_refused(world):
    world.release_run("js")["head_sha"] = OLD
    _fails(
        world,
        f"run 3000 is at {OLD[:12]}, not sdk/js/v0.1.1's commit {TAG_COMMITS['js'][:12]}",
    )


def test_a_release_at_an_older_commit_passes_when_the_rc_leaves_the_sdk_alone(world):
    """The tag's commit is not the RC: a platform release that publishes no
    new SDK. The RC's sdk/js and sdk/python trees are the tags', so it passes."""
    assert all(world.release_run(sdk)["head_sha"] != RC for sdk in ("js", "python"))
    code, text = world.main()
    assert code == 0, text
    assert "run 3000 of sdk/js/v0.1.1: sdk/js unchanged at the RC" in text
    assert "run 3001 of sdk/python/v0.1.1: sdk/python unchanged at the RC" in text


@pytest.mark.parametrize("sdk", ["js", "python"])
def test_an_rc_that_changes_the_sdk_since_its_published_version_fails(world, sdk):
    world.trees[RC][sdk] = "0b" * 20
    _fails(
        world,
        f"the RC changes sdk/{sdk} since the published v0.1.1"
        f" (sdk/{sdk}/v0.1.1 at {TAG_COMMITS[sdk][:12]})",
    )


def test_a_published_version_with_no_tag_fails(world):
    del world.api["git/ref/tags/sdk/js/v0.1.1"]
    _fails(
        world,
        "sdk/js/v0.1.1 is not a tag: the published v0.1.1 was not released by"
        " sdk-release.yml",
    )


def test_an_annotated_sdk_tag_is_followed_to_its_commit(world):
    world.api["git/ref/tags/sdk/js/v0.1.1"] = {
        "object": {"type": "tag", "sha": "c4" * 20}
    }
    world.api[f"git/tags/{'c4' * 20}"] = {
        "object": {"type": "commit", "sha": TAG_COMMITS["js"]}
    }
    code, text = world.main()
    assert code == 0, text


def test_a_release_of_the_previous_version_is_not_this_ones(world):
    world.release_run("js")["head_branch"] = "sdk/js/v0.1.0"
    _fails(world, "no sdk-release.yml run of sdk/js/v0.1.1")


def test_a_failed_release_run_before_the_good_one_needs_a_disposition(world):
    world.add_run(
        rc.SDK_RELEASE,
        _run(
            2999,
            rc.SDK_RELEASE,
            event="push",
            ref="sdk/js/v0.1.1",
            sha=TAG_COMMITS["js"],
            conclusion="failure",
            created="2026-11-01T10:30:00Z",
        ),
    )
    _fails(
        world,
        "run 2999 (sdk/js/v0.1.1, failure) did not succeed and has no disposition",
    )
    code, text = world.main("--dispositions", "2999: the trusted publisher was not set")
    assert code == 0, text


def test_two_successful_release_runs_of_one_version_fail(world):
    world.add_run(
        rc.SDK_RELEASE,
        _run(
            2998,
            rc.SDK_RELEASE,
            event="push",
            ref="sdk/js/v0.1.1",
            sha=TAG_COMMITS["js"],
            created="2026-11-01T10:30:00Z",
        ),
    )
    _fails(world, "2 sdk-release.yml runs of sdk/js/v0.1.1 succeeded")


@pytest.mark.parametrize("conclusion", ["skipped", "failure"])
def test_a_release_run_whose_publish_did_not_succeed_fails(world, conclusion):
    job = next(j for j in world.release_jobs("js") if j["name"] == "publish to npm")
    job["conclusion"] = conclusion
    _fails(world, f"run 3000: job 'publish to npm' {conclusion}")


def test_a_record_that_does_not_hash_to_its_digest_fails(world):
    """A listing line lost between the build job and the log the verifier
    read: the digest no longer matches, so the record is refused."""
    log = world.build_log("python")
    lines = log.splitlines(keepends=True)
    world.logs[f"actions/jobs/{world.build_ids['python']}/logs"] = "".join(
        line for line in lines if not line.rstrip().endswith(SDIST)
    )
    _fails(world, "run 3001: the recorded files do not hash to the recorded digest")


def test_a_log_with_no_record_fails(world):
    world.logs[f"actions/jobs/{world.build_ids['js']}/logs"] = (
        "2026-11-01T10:20:00.1234567Z npm notice Tarball Contents\n"
    )
    _fails(world, "run 3000: the build job's log records 0 files, not one tarball")


def test_a_build_job_listed_without_an_id_fails(world):
    """No id, no log, no record: refused, never compared with nothing."""
    job = next(
        j for j in world.release_jobs("js") if j["name"] == "test and build for npm"
    )
    del job["id"]
    _fails(world, "run 3000: job 'test and build for npm' has no id")


def test_an_unreadable_build_log_fails(world):
    world.build_ids["python"] = 4999  # the fake answers no log for job 4001
    _fails(world, "cannot read the log of 'test and build for PyPI'")


# ---------------------------------------------------------------------------
# A job's log, in two GETs (T174). v0.34.1, v0.34.3 and v0.36.0's verifier
# runs failed P with "gh api .../logs failed (exit 1)" and nothing else; the
# diagnostic run 41978116497 (PR #1764) showed GitHub's API answering 302 to
# the workflow token and gh exiting 1 after the redirected read ended 200 OK.
# The verifier now makes both hops itself (read_job_log).
# ---------------------------------------------------------------------------
SIGNED_URL = signed_url(4001)
#: Azure blob storage's answer for a log that is not there (measured
#: 2026-11-05 on a skipped job's log; the leading BOM is Azure's).
BLOB_GONE = (
    "\N{ZERO WIDTH NO-BREAK SPACE}"
    '<?xml version="1.0" encoding="utf-8"?><Error><Code>BlobNotFound</Code>'
    "<Message>The specified blob does not exist.\nRequestId:0</Message></Error>"
).encode()
AUTH_FAILED = b'<?xml version="1.0"?><Error><Code>AuthenticationFailed</Code></Error>'
ADMIN_403 = b'{"message":"Must have admin rights to Repository.","status":"403"}'
NOT_FOUND = b'{"message":"Not Found","status":"404"}'
GONE = (
    "the log is not in GitHub's log storage (past the repository's log"
    " retention, deleted, or never written), so its record cannot be read back"
)
HOP_1 = "hop 1 (GitHub's API)"
HOP_2 = f"hop 2 (log storage at {STORAGE_HOST})"


def _p_row(text: str, registry: str) -> str:
    return next(
        line for line in text.splitlines() if line.startswith(f"| P | {registry} ")
    )


def _authorization(headers: Mapping[str, str]) -> Optional[str]:
    return next((v for k, v in headers.items() if k.lower() == "authorization"), None)


@pytest.mark.regression
def test_the_log_is_read_in_two_hops_and_only_the_first_carries_the_token(world):
    """A 302 then a 200: PASS on the record. The storage, which gets a signed
    URL, never gets the token."""
    code, text = world.main()
    assert code == 0, text
    assert "| PASS |" in _p_row(text, "PyPI") and "| PASS |" in _p_row(text, "npm")
    hops = sorted((url, _authorization(headers)) for url, headers in world.sent)
    assert hops == [
        (f"{LOG_API}4000/logs", f"Bearer {WORLD_TOKEN}"),
        (f"{LOG_API}4001/logs", f"Bearer {WORLD_TOKEN}"),
        (signed_url(4000), None),
        (signed_url(4001), None),
    ]


@pytest.mark.regression
@pytest.mark.parametrize(
    "hop1, hop2, says",
    [
        (
            (403, {}, ADMIN_403),
            None,
            f"{HOP_1} answered HTTP 403, not a redirect: Must have admin rights to"
            " Repository.",
        ),
        (
            (404, {}, NOT_FOUND),
            None,
            f"{HOP_1} answered HTTP 404, not a redirect: Not Found",
        ),
        ((200, {}, b"a log"), None, f"{HOP_1} answered HTTP 200, not a redirect"),
        ((302, {}, b""), None, f"{HOP_1} answered HTTP 302 with no https Location"),
        (
            (302, {"Location": f"http://{STORAGE_HOST}/4001"}, b""),
            None,
            f"{HOP_1} answered HTTP 302 with no https Location",
        ),
        (
            None,
            (403, {}, AUTH_FAILED),
            f"{HOP_2} answered HTTP 403, storage AuthenticationFailed",
        ),
        (None, (404, {}, b""), f"(job 4001): {HOP_2} answered HTTP 404"),
        (
            None,
            (404, {}, BLOB_GONE),
            f"{GONE}: {HOP_2} answered HTTP 404, storage BlobNotFound",
        ),
        (None, (200, {}, b""), "GitHub answered with an empty log"),
    ],
    ids=[
        "hop1-403",
        "hop1-404",
        "hop1-no-redirect",
        "hop1-no-location",
        "hop1-http-location",
        "hop2-403",
        "hop2-404",
        "hop2-blob-gone",
        "hop2-empty",
    ],
)
def test_an_unreadable_log_fails_p_naming_the_hop(world, hop1, hop2, says):
    """Each way a hop fails: P FAILs, and the reason names the hop and its
    HTTP status (and the storage's code). The other package's P is untouched."""
    if hop1 is not None:
        world.hop1[4001] = hop1
    if hop2 is not None:
        world.hop2[4001] = hop2
    code, text = world.main()
    assert code == 1, text
    assert text.rstrip().endswith("RC EVIDENCE: FAIL"), text
    row = _p_row(text, "PyPI")
    assert "| FAIL |" in row, row
    assert "cannot read the log of 'test and build for PyPI' (job 4001)" in row, row
    assert says in row, row
    assert "| PASS |" in _p_row(text, "npm")


@pytest.mark.parametrize("hop", [1, 2])
def test_a_hop_that_does_not_answer_fails_p_naming_it(world, hop):
    def send(url: str, headers: Mapping[str, str]):
        if url.startswith(LOG_API if hop == 1 else f"https://{STORAGE_HOST}/"):
            raise urllib.error.URLError(f"no route to {SIGNED_URL} for {WORLD_TOKEN}")
        return world.send(url, headers)

    code, text = world.main(send=send)
    assert code == 1, text
    assert f"{HOP_1 if hop == 1 else HOP_2}: URLError" in _p_row(text, "PyPI")
    record = (world.tmp / "out" / "runs.json").read_text()
    for written in (text, record):
        for secret in (WORLD_TOKEN, SIGNATURE, "sig="):
            assert secret not in written


def test_a_log_longer_than_the_bound_fails_p_and_is_never_cut(world, monkeypatch):
    monkeypatch.setattr(rc, "LOG_MAX", 64)
    code, text = world.main()
    assert code == 1, text
    assert f"{HOP_2}: the log is longer than 64 bytes" in _p_row(text, "PyPI")


@pytest.mark.regression
def test_no_reason_holds_the_token_or_a_signed_query(world):
    """GitHub's message, and the storage's body, carrying the token, another
    token-shaped word and a signed URL: none of it is printed or recorded."""
    leaky = f"Bad credentials {WORLD_TOKEN} {OTHER_TOKEN} at {SIGNED_URL}"
    world.hop1[4001] = (
        401,
        {"Location": SIGNED_URL},
        json.dumps({"message": leaky}).encode(),
    )
    world.hop2[4000] = (
        403,
        {},
        f"<Error><Code>AuthenticationFailed</Code><Url>{signed_url(4000)}</Url>"
        f"<T>{WORLD_TOKEN}</T></Error>".encode(),
    )
    code, text = world.main()
    assert code == 1, text
    record = (world.tmp / "out" / "runs.json").read_text()
    for written in (text, record):
        for secret in (
            WORLD_TOKEN,
            OTHER_TOKEN,
            SIGNATURE,
            "sig=",
            "sv=",
            "actions-results",
        ):
            assert secret not in written
    assert (
        f"{HOP_1} answered HTTP 401, not a redirect: Bad credentials <token> <token> at"
        " <url>"
    ) in _p_row(text, "PyPI")
    assert f"{HOP_2} answered HTTP 403, storage AuthenticationFailed" in _p_row(
        text, "npm"
    )


class FakeHTTPS(urllib.request.HTTPSHandler):
    """HTTPS in process, no socket: GitHub's API answers 302 to the signed
    storage URL, the storage answers the log. Every request is kept, with the
    headers it carried, as urllib built it."""

    def __init__(self, log: bytes):
        super().__init__()
        self.log = log
        self.received: List[Tuple[str, Dict[str, str]]] = []

    def https_open(self, req):
        self.received.append((req.full_url, dict(req.header_items())))
        if urllib.parse.urlsplit(req.full_url).hostname == "api.github.com":
            status, reason, answer, body = 302, "Found", {"Location": SIGNED_URL}, b""
        else:
            status, reason, answer, body = 200, "OK", {}, self.log
        message = http.client.HTTPMessage()
        for key, value in answer.items():
            message[key] = value
        response = urllib.response.addinfourl(
            io.BytesIO(body), message, req.full_url, status
        )
        response.msg = reason
        return response


@pytest.mark.regression
def test_http_send_never_follows_the_redirect_so_the_token_stays_with_github():
    """The real ``http_send`` through urllib: GitHub's 302 is an answer, so the
    storage request is the verifier's own, without the token. urllib, left to
    follow it, copies the Authorization header onto the storage request."""
    https = FakeHTTPS(b"the log")
    try:
        text = rc.read_job_log(
            REPO, 4001, WORLD_TOKEN, functools.partial(rc.http_send, handlers=[https])
        )
    except rc.LogError as error:
        text = f"LogError: {error}"
    storage = [headers for url, headers in https.received if STORAGE_HOST in url]
    assert storage and all(_authorization(h) is None for h in storage), (
        "the token reached the storage"
    )
    assert text == "the log"
    assert [(url, _authorization(h)) for url, h in https.received] == [
        (f"{LOG_API}4001/logs", f"Bearer {WORLD_TOKEN}"),
        (SIGNED_URL, None),
    ]


def test_without_gh_token_the_token_is_gh_s_own_login():
    calls: List[List[str]] = []

    def gh(args: List[str]) -> str:
        calls.append(args)
        return WORLD_TOKEN + "\n"

    assert rc.GitHub(gh, REPO, environ={}).token() == WORLD_TOKEN
    assert calls == [["auth", "token"]]


def test_no_usable_token_fails_the_read():
    def gh(args: List[str]) -> str:
        raise rc.GhError("gh auth token failed (exit 1)")

    with pytest.raises(rc.LogError, match="no GitHub token to read it with"):
        rc.GitHub(gh, REPO, environ={}).token()
    with pytest.raises(rc.LogError, match="no usable GitHub token"):
        rc.GitHub(gh, REPO, environ={"GH_TOKEN": "two words"}).token()


def test_the_verifier_passes_through_the_real_run_gh(world, monkeypatch):
    """The control for run_gh: every gh call through it, answered by the world."""

    def gh_process(argv: List[str], **kwargs: Any) -> subprocess.CompletedProcess:
        try:
            answer = world.gh(argv[1:])
        except rc.GhError:
            return subprocess.CompletedProcess(
                argv, 1, "", "gh: Not Found (HTTP 404)\n"
            )
        return subprocess.CompletedProcess(argv, 0, answer, "")

    monkeypatch.setattr(rc.subprocess, "run", gh_process)
    code, text = world.main(gh=rc.run_gh)
    assert code == 0, text


@pytest.mark.regression
def test_a_failed_gh_call_says_its_http_status_and_never_the_token(monkeypatch):
    """Every other gh call: run_gh keeps what gh said, cleaned by ``said``."""
    monkeypatch.setenv("GH_TOKEN", FAKE_TOKEN)

    def gh_process(argv: List[str], **kwargs: Any) -> subprocess.CompletedProcess:
        said = f"gh: Bad credentials {FAKE_TOKEN} {OTHER_TOKEN} (HTTP 401) via {SIGNED_URL}\n"
        return subprocess.CompletedProcess(
            argv, 1, '{"message":"Bad credentials"}', said
        )

    monkeypatch.setattr(rc.subprocess, "run", gh_process)
    with pytest.raises(rc.GhError) as raised:
        rc.run_gh(["api", f"repos/{REPO}/actions/runs/1/jobs"])
    assert str(raised.value) == (
        f"gh api repos/{REPO}/actions/runs/1/jobs failed (exit 1, HTTP 401): gh: Bad"
        " credentials <token> <token> (HTTP 401) via <url>"
    )
    assert raised.value.status == 401


@pytest.mark.parametrize(
    "stderr",
    [
        f"{FAKE_TOKEN}",
        f"token {OTHER_TOKEN} refused",
        "x" * 40 + "eyJhbGciOiJIUzI1NiJ9" * 3,
        f"see {SIGNED_URL} and http://example.com/?q={SIGNATURE}",
        "\x1b[31mgh:\N{LINE SEPARATOR} HTTP 500\x00\N{ZERO WIDTH NO-BREAK SPACE}",
        " " * 5000 + FAKE_TOKEN,
    ],
    ids=["ghs", "pat", "long-run", "urls", "control-chars", "past-the-read"],
)
def test_said_takes_out_tokens_urls_and_controls(monkeypatch, stderr):
    monkeypatch.setenv("GH_TOKEN", FAKE_TOKEN)
    quoted = rc.said(stderr)
    assert len(quoted) <= rc.GH_SAID_MAX
    assert all(" " <= c <= "~" for c in quoted)
    for secret in (FAKE_TOKEN, OTHER_TOKEN, SIGNATURE, "eyJhbGciOiJIUzI1NiJ9"):
        assert secret not in quoted


def test_said_takes_out_the_token_s_value_whatever_its_shape(monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "short-but-secret")
    assert rc.said("gh: refused short-but-secret (HTTP 403)") == (
        "gh: refused <token> (HTTP 403)"
    )


@pytest.mark.regression
def test_p_never_passes_without_a_record(world, monkeypatch):
    """Any path that reads no record and says nothing still fails P: without a
    record the registry comparisons compare nothing."""
    monkeypatch.setattr(rc.Verifier, "release_record", lambda self, *a: None)
    _fails(
        world,
        "no record of 'test and build for PyPI' was read",
        "no record of 'test and build for npm' was read",
    )


def test_a_registry_that_does_not_answer_fails(world):
    world.web[NPM_URL] = b"<html>not json</html>"
    _fails(world, f"cannot read {NPM_URL}")


def test_an_npm_tarball_off_the_registry_is_not_fetched(world):
    world.web[NPM_URL] = json.dumps(
        {
            "dist-tags": {"latest": JS_VERSION},
            "readme": GOOD_DESCRIPTION["npm"],
            "versions": {
                JS_VERSION: {
                    "dist": {
                        "integrity": "sha512-x",
                        "tarball": "https://example.com/x.tgz",
                    }
                }
            },
        }
    ).encode()
    _fails(
        world, f"npm's tarball of {JS_VERSION} is not on https://registry.npmjs.org/"
    )
    assert "https://example.com/x.tgz" not in world.fetched


# ---------------------------------------------------------------------------
# --registry: one package, after its publish in the sitting
# ---------------------------------------------------------------------------
def test_registry_mode_checks_one_package_and_says_so(world):
    code, text = world.main("--registry", "js")
    assert code == 0, text
    assert text.splitlines()[0] == f"# Registry check of sdk/js: {TAG} ({RC[:12]})"
    assert text.splitlines()[-1] == "REGISTRY CHECK (js): PASS"
    assert "RC EVIDENCE" not in text
    lines = text.splitlines()
    table = lines[lines.index("| Item | Subject | Result | Detail |") + 2 :]
    items = [line.split("|")[1].strip() for line in table[: table.index("")]]
    assert items == ["P", "D"]
    assert all("docs-journeys" not in " ".join(call) for call in world.calls)
    assert set(world.fetched) == {NPM_URL, TARBALL_URL}


def test_registry_mode_fails_on_its_package(world):
    world.published[WHEEL] = b"another wheel"
    code, text = world.main("--registry", "python")
    assert code == 1, text
    assert text.splitlines()[-1] == "REGISTRY CHECK (python): FAIL"


def test_registry_mode_is_never_run_in_a_workflow_run(world):
    code, _ = world.main("--registry", "js", "--this-run", "1", "--junit", ".")
    assert code == 2


def test_registry_mode_names_a_published_package_only(world):
    with pytest.raises(SystemExit) as stopped:
        world.main("--registry", "go")
    assert stopped.value.code == 2


def test_registry_mode_refuses_staging(world):
    world.with_staging()
    code, _ = world.main("--registry", "js")
    assert code == 2


# ---------------------------------------------------------------------------
# The parsers P uses
# ---------------------------------------------------------------------------
def test_the_record_is_read_from_a_log_as_github_writes_it():
    sha = hashlib.sha256(b"x").hexdigest()
    listing = f"{sha}  controlvar-1.0.0.tar.gz\n"
    digest = hashlib.sha256(listing.encode()).hexdigest()
    log = (
        "﻿2026-11-01T10:20:00.0000000Z Run set -euo pipefail\n"
        f"2026-11-01T10:20:01.1234567Z {sha}  controlvar-1.0.0.tar.gz\r\n"
        f"2026-11-01T10:20:01.2234567Z digest {digest}\n"
        f"not a log line {sha}  controlvar-9.tar.gz\n"
    )
    files, problems = rc.read_record(rc.PACKAGES["python"], log)
    assert problems == [] and files == {"controlvar-1.0.0.tar.gz": sha}


@pytest.mark.parametrize(
    "text, expected",
    [
        ("See [the guide](../../docs/sdk/go.md).", ["../../docs/sdk/go.md"]),
        ("See [Development](#development).", ["#development"]),
        ("![logo](img/logo.png)", ["img/logo.png"]),
        ("[guide]: docs/guide.md", ["docs/guide.md"]),
        ('<a href="../python">SDK</a>', ["../python"]),
        ("<a href=../python>SDK</a>", ["../python"]),
        ("<img src='img/logo.png'>", ["img/logo.png"]),
        ("See [the guide](https://example.com/docs/x.md).", []),
        ("```md\n[x](../in-a-fence.md)\n```", []),
        (
            "~~~~\n[x](../in.md)\n~~~\nstill fenced [y](../in.md)\n~~~~\n[z](../out.md)",
            ["../out.md"],
        ),
    ],
)
def test_a_relative_link_is_found_in_each_form(text, expected):
    assert rc.relative_links(text) == expected


@pytest.mark.parametrize(
    "text", ["**Not yet published.**", "**Not yet** published", "_Not yet_\npublished"]
)
def test_unpublished_is_found_in_any_markup(text):
    assert rc.says_unpublished(text)


def test_a_huge_description_is_truncated_before_it_is_read():
    """Only DESCRIPTION_MAX characters are read, whatever follows; every
    pattern on it is bounded. A planted pin past the cut is not seen."""
    head = "](x" * 20_000 + ("href=" + "a" * 3_000 + " ") * 10 + "```\n" * 1_000
    head += " " * (rc.DESCRIPTION_MAX - len(head))
    text = head + "pip install controlvar==0.1.1\n"
    problems = rc.description_problems(rc.PACKAGES["python"], PY_NAME, PY_VERSION, text)
    assert "the PyPI description has no install line with a version" in problems[0]


def test_a_whole_class_target_needs_every_case_of_its_class_to_pass():
    """doc_claims.py accepts ``path::TestClass``: one pass, no failure or skip."""
    target = "test:sdk/python/tests/test_client.py::TestTrackNeverRaises"
    owner = "sdk.python.tests.test_client.TestTrackNeverRaises"
    passed = [
        rc.Case(owner, "test_a", "passed"),
        rc.Case(owner + ".TestInner", "test_b", "passed"),
        rc.Case("sdk.python.tests.test_client.TestTrackNeverRaisesNot", "t", "failed"),
    ]
    assert rc.target_problem(target, passed, "x") is None
    skipped = passed + [rc.Case(owner, "test_c", "skipped")]
    assert rc.target_problem(target, skipped, "x") == f"{target}: skipped at x"
    assert rc.target_problem(target, passed[2:], "x") == (
        f"{target}: not in the suites' JUnit at x"
    )


def test_a_title_is_looked_up_in_its_own_file_only(outcomes_world):
    """A test of another file with the cited title holds nothing."""
    other = "frontend/tests/e2e/runtime/apply.runtime.spec.ts"
    target = _cite(outcomes_world, "a top-level test passes", other)
    assert (
        f"{target}: no test in {other} has this title at {RC[:12]}"
        in _claim_problems(outcomes_world)
    )
