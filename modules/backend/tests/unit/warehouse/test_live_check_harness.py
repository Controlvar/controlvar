"""The founder-run real-account check, checked offline.

``modules/backend/tests/live_warehouse/`` calls BigQuery and Snowflake and is
never collected by CI.  What it depends on that needs no network is checked
here, and this file IS collected (Module Tests, full-build):

* the directory is not collected by the commands CI runs, and is collected
  under ``-m warehouse_live``;
* without credentials it refuses to start, naming what to set, and runs nothing;
* the spend caps cannot be raised from the environment, and the session byte
  budget stops a query before it is sent;
* the evidence writer writes nothing when a credential -- or an encoding or
  shape of one -- is anywhere in what it would write (sentinels generated at
  runtime; none is committed);
* the parity and runner comparisons it makes fail when a number is wrong;
* the Redshift verdicts fail on the readings they exist to refuse, and the
  preview check runs the previews the way the endpoint does.
"""

from __future__ import annotations

import ast
import base64
import dataclasses
import json
import os
import re
import secrets
import subprocess  # nosec B404 - fixed argv, no shell
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import jwt
import numpy as np
import pytest
import sqlglot
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlglot import exp

from modules.backend.app.services import warehouse_clients, warehouse_runner
from modules.backend.app.services.warehouse_query_builder import (
    REDSHIFT_SQL,
    AnalysisWindow,
    AssignmentMapping,
    BuiltQuery,
    MetricMapping,
    build_metric_query,
)
from modules.backend.app.services.warehouse_sufficient_stats import (
    parse_float,
    parse_metric_rows,
)
from modules.backend.app.warehouse.bigquery import (
    AccessTokenCache,
    BigQueryAdapter,
    BigQueryConnection,
    parse_service_account_json,
)
from modules.backend.app.warehouse.databricks import (
    STATEMENTS_PATH,
    TOKEN_PATH,
    DatabricksAdapter,
    DatabricksSecret,
    error_for_http,
)
from modules.backend.app.warehouse.deadlines import Deadline
from modules.backend.app.warehouse.egress import (
    GuardedTransport,
    OutboundClient,
    OutboundResponse,
)
from modules.backend.app.warehouse.errors import WarehouseError, WarehouseErrorCode
from modules.backend.app.warehouse.redshift import RedshiftAdapter
from modules.backend.app.warehouse.snowflake import SnowflakeAdapter
from modules.backend.tests.live_warehouse import harness, selection
from modules.backend.tests.unit.warehouse import databricks_fake as dbx_fake
from modules.backend.tests.unit.warehouse import numeric_fixtures as nf
from modules.backend.tests.unit.warehouse import redshift_fake as fake
from modules.backend.tests.unit.warehouse.conftest import FakeClock
from modules.backend.tests.unit.warehouse.duckdb_adapter import DUCKDB_SQL
from modules.backend.tests.unit.warehouse.test_databricks import World
from modules.backend.tests.unit.warehouse.test_databricks import (
    connection as dbx_connection,
)

pytestmark = pytest.mark.unit

REPO = harness.REPO_ROOT
LIVE = "modules/backend/tests/live_warehouse"
LIVE_ENV = re.compile(r"^WAREHOUSE_LIVE_")


# -- collection --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("markexpr", "collected"),
    [
        (None, False),
        ("", False),
        ("unit", False),
        ("not unit", False),
        ("integration or not slow", False),
        ("not warehouse_live", False),
        ("warehouse_live or not unit", False),
        ("warehouse_live and (", False),  # unparsable: fails closed
        ("warehouse_live", True),
        ("warehouse_live and not slow", True),
        ("warehouse_live or unit", True),
    ],
)
def test_the_live_directory_is_collected_only_on_purpose(markexpr, collected):
    assert selection.selects_live_marker(markexpr) is collected


def test_the_ignore_hook_never_forces_collection():
    """``False`` from pytest_ignore_collect would override ``--ignore``; it returns None."""
    live = selection.LIVE_DIRECTORY / "test_bigquery_live.py"
    other = Path(__file__)
    assert selection.ignore_live_directory(live, None) is True
    assert selection.ignore_live_directory(selection.LIVE_DIRECTORY, "unit") is True
    assert selection.ignore_live_directory(live, "warehouse_live") is None
    assert selection.ignore_live_directory(other, None) is None
    assert selection.ignore_live_directory(other, "warehouse_live") is None


def _pytest(*args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    clean = {k: v for k, v in os.environ.items() if not LIVE_ENV.match(k)}
    clean.update(env or {})
    return subprocess.run(  # nosec B603 - our own interpreter and fixed arguments
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cov",
            "-p",
            "no:cacheprovider",
            *args,
        ],
        cwd=REPO,
        env=clean,
        capture_output=True,
        text=True,
        timeout=600,
    )


def _node_ids(output: str) -> list[str]:
    return [line.strip() for line in output.splitlines() if "::" in line]


def test_the_module_tests_command_does_not_collect_the_live_check():
    """What Module Tests and full-build run (``pytest modules/backend/tests``)."""
    run = _pytest("--collect-only", "-q", "modules/backend/tests")
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-3000:]
    ids = _node_ids(run.stdout)
    assert any("unit/warehouse/" in i for i in ids), "collected nothing to compare with"
    assert [i for i in ids if "live_warehouse" in i] == []


def test_naming_the_directory_without_the_marker_collects_nothing():
    run = _pytest("--collect-only", "-q", LIVE)
    assert run.returncode == 5, run.stdout[-3000:] + run.stderr[-3000:]  # no tests
    assert _node_ids(run.stdout) == []


def test_the_marker_collects_every_check():
    run = _pytest("--collect-only", "-q", "-m", selection.MARKER, LIVE)
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-3000:]
    names = [i.rsplit("::", 1)[-1] for i in _node_ids(run.stdout)]
    # The files in name order: test_bigquery_live, test_databricks_live,
    # test_redshift_live, test_snowflake_live.
    expected = [
        "test_" + c
        for target in ("bigquery", "databricks", "redshift", "snowflake")
        for c in harness.EXPECTED_CHECKS[target]
    ]
    assert names == expected


def _pytest_commands(text: str) -> list[str]:
    """The text after ``pytest`` on each line that runs it."""
    found = []
    for line in text.splitlines():
        match = re.search(r"\bpytest\b(.*)$", line)
        if match and not line.lstrip().startswith("#"):
            found.append(match.group(1))
    return found


def test_no_ci_command_selects_the_live_marker():
    """No workflow, Makefile target or build script passes ``-m`` that selects it."""
    sources = sorted((REPO / ".github" / "workflows").glob("*.yml"))
    assert sources, "no workflows found: this check would pass having read nothing"
    sources += [REPO / "Makefile", REPO / "scripts" / "core_build.sh"]
    selecting = []
    for path in sources:
        for rest in _pytest_commands(path.read_text(encoding="utf-8")):
            for expr in re.findall(r"(?:^|\s)-m\s+(\"[^\"]*\"|'[^']*'|\S+)", rest):
                if selection.selects_live_marker(expr.strip("'\"")):
                    selecting.append(f"{path.name}: -m {expr}")
    assert selecting == []
    pyproject = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    addopts = re.search(r'^addopts\s*=\s*"([^"]*)"', pyproject, re.M)
    assert addopts is not None and selection.MARKER not in addopts.group(1)
    assert f'"{selection.MARKER}:' in pyproject  # the marker is declared


# -- refusing to start --------------------------------------------------------------


def test_without_credentials_the_check_refuses_and_runs_nothing():
    run = _pytest("-q", "-m", selection.MARKER, LIVE)
    out = run.stdout + run.stderr
    assert run.returncode == 4, out[-3000:]
    assert "refused to start" in out and harness.ENV_TARGET in out
    assert not re.search(r"\d+ (passed|failed|skipped|error)", out), out[-3000:]


def test_a_target_without_its_variables_names_every_one_missing(tmp_path):
    run = _pytest(
        "-q",
        "-m",
        selection.MARKER,
        LIVE,
        env={harness.ENV_TARGET: "bigquery", harness.ENV_EVIDENCE_DIR: str(tmp_path)},
    )
    out = run.stdout + run.stderr
    assert run.returncode == 4, out[-3000:]
    for name in harness.BQ_REQUIRED:
        assert name in out
    assert list(tmp_path.iterdir()) == []  # no evidence for a run that never started


@pytest.mark.parametrize(
    "target",
    [
        f"{LIVE}/test_bigquery_live.py",
        f"{LIVE}/test_bigquery_live.py::test_bq_sign_in",
    ],
    ids=["file", "node-id"],
)
@pytest.mark.parametrize("markexpr", [None, "unit", "not warehouse_live"])
def test_a_named_live_file_without_the_marker_refuses_even_with_credentials(
    tmp_path, target, markexpr
):
    """pytest_ignore_collect does not see named paths; the second gate must.

    Complete (fake) credentials are exported, as they are mid-check: without
    the gate this would reach the adapters.
    """
    key_file = tmp_path / "sa.json"
    key_file.write_text(_sa_json())
    evidence = tmp_path / "evidence"
    env = {
        **_bq_env(key_file),
        harness.ENV_EVIDENCE_DIR: str(evidence),
        harness.ENV_BQ_LOCATION: "US",
        # A billing project BigQueryConnection refuses before any request is
        # built: if this gate ever regresses, the session fails offline
        # instead of sending the fake key to Google.
        harness.ENV_BQ_PROJECT: "NOT_A_PROJECT",
    }
    args = ["-q", target] if markexpr is None else ["-q", "-m", markexpr, target]
    run = _pytest(*args, env=env)
    out = run.stdout + run.stderr
    assert run.returncode == 4, out[-3000:]
    assert f"without -m {selection.MARKER}" in out, out[-3000:]
    assert not re.search(r"\d+ (passed|failed|error)", out), out[-3000:]
    assert not evidence.exists()  # no session was started


def test_a_named_live_file_with_the_marker_passes_the_second_gate(tmp_path):
    """The gate is not a blanket refusal: with -m it goes on to read credentials."""
    run = _pytest(
        "-q",
        "-m",
        selection.MARKER,
        f"{LIVE}/test_bigquery_live.py::test_bq_sign_in",
        env={harness.ENV_EVIDENCE_DIR: str(tmp_path)},
    )
    out = run.stdout + run.stderr
    assert run.returncode == 4, out[-3000:]
    assert harness.ENV_TARGET in out and "without -m" not in out, out[-3000:]


#: A request that fails below the connector, its header made from a variable.
_FAILS_BELOW_THE_CONNECTOR = """
import os
from modules.backend.app.warehouse.deadlines import Deadline
from modules.backend.app.warehouse.egress import GuardedTransport, OutboundClient
from modules.backend.app.warehouse.egress import exact_host_destination as only

def unreachable(host, port):
    raise OSError("no route")

def test_sign_in():
    deadline = Deadline(30)
    transport = GuardedTransport(deadline, resolver=unreachable, destination_check=only("h.invalid"))
    header = "Basic " + os.environ["LIVE_TB_VALUE"]
    with OutboundClient(deadline, warehouse="databricks", transport=transport) as client:
        client.request("POST", "https://h.invalid/t", headers={"Authorization": header})
"""
_LONG = ("--tb=long", "--showlocals", "--full-trace")


@pytest.mark.parametrize("flags", [(), _LONG], ids=["default", "long"])
def test_a_live_session_prints_no_frame_arguments_or_locals(tmp_path, flags):
    """The live conftest prints every failure short, whatever the command asks."""
    value = secrets.token_hex(16)
    test_file = tmp_path / "test_fails_below.py"
    test_file.write_text(_FAILS_BELOW_THE_CONNECTOR, encoding="utf-8")
    conftest = "modules.backend.tests.live_warehouse.conftest"
    run = _pytest(
        "-q", "-p", conftest, *flags, str(test_file), env={"LIVE_TB_VALUE": value}
    )
    out = run.stdout + run.stderr
    assert run.returncode == 1 and "WarehouseError: unreachable" in out, out[-3000:]
    assert value not in out
    assert "in request" in out  # the frame is printed, without its arguments


def test_load_config_refusals(tmp_path):
    with pytest.raises(harness.LiveConfigError, match=harness.ENV_TARGET):
        harness.load_config({})
    with pytest.raises(harness.LiveConfigError, match="athena"):
        harness.load_config({harness.ENV_TARGET: "athena"})
    with pytest.raises(harness.LiveConfigError) as missing:
        harness.load_config({harness.ENV_TARGET: "snowflake"})
    for name in harness.SF_REQUIRED:
        assert name in str(missing.value)
    assert harness.ENV_SF_KEY_PASSPHRASE not in str(missing.value)  # optional
    with pytest.raises(harness.LiveConfigError) as missing:
        harness.load_config({harness.ENV_TARGET: "redshift"})
    for name in harness.RS_REQUIRED:
        assert name in str(missing.value)
    assert harness.ENV_RS_SESSION_TOKEN not in str(missing.value)  # optional
    assert harness.ENV_RS_TIMEOUT not in str(missing.value)  # has a default


#: A complete (fake) Redshift configuration; the identity is a dummy.
def _rs_env(**extra: str) -> dict:
    env = {
        harness.ENV_TARGET: "redshift",
        harness.ENV_RS_REGION: "eu-west-1",
        harness.ENV_RS_ROLE_ARN: (
            "arn:aws:iam::123456789012:role/controlvar-warehouse/live-check"
        ),
        harness.ENV_RS_EXTERNAL_ID: "exp-" + "0" * 32,
        harness.ENV_RS_DATABASE: "dev",
        harness.ENV_RS_SCHEMA: "live_check",
        harness.ENV_RS_WORKGROUP: "live-check",
        harness.ENV_RS_CLUSTER: "live-check-cluster",
        harness.ENV_RS_DB_USER: "live_reader",
        harness.ENV_RS_USAGE_LIMIT: "wg-limit-1, lmt-cluster-1",
        harness.ENV_RS_ACCESS_KEY_ID: "AKIDUMMYDUMMYDUMMY00",
        harness.ENV_RS_SECRET_ACCESS_KEY: "dummy-secret-" + secrets.token_hex(8),
    }
    env.update(extra)
    return env


def test_the_redshift_check_requires_a_usage_limit_and_caps_its_time():
    config = harness.load_config(_rs_env())
    assert config.usage_limits == ("wg-limit-1", "lmt-cluster-1")
    assert config.query_timeout_seconds == harness.RS_DEFAULT_TIMEOUT_SECONDS
    assert harness.ENV_RS_USAGE_LIMIT in harness.RS_REQUIRED
    env = _rs_env()
    del env[harness.ENV_RS_USAGE_LIMIT]
    with pytest.raises(harness.LiveConfigError) as missing:
        harness.load_config(env)
    assert harness.ENV_RS_USAGE_LIMIT in str(missing.value)
    for bad in (",", " , ", "limit one", "lmt;1"):
        with pytest.raises(harness.LiveConfigError, match=harness.ENV_RS_USAGE_LIMIT):
            harness.load_config(_rs_env(**{harness.ENV_RS_USAGE_LIMIT: bad}))
    with pytest.raises(harness.LiveConfigError, match="hard cap"):
        harness.load_config(
            _rs_env(
                **{harness.ENV_RS_TIMEOUT: str(harness.RS_HARD_MAX_TIMEOUT_SECONDS + 1)}
            )
        )
    # The identity's keys are searched for in the evidence; none is in public().
    assert config.secret_access_key in harness.config_secrets(config)
    assert config.access_key_id in harness.config_secrets(config)
    assert config.secret_access_key not in json.dumps(config.public())
    assert config.secret_access_key not in repr(config)


def test_a_redshift_session_without_a_usage_limit_stops_before_any_test(tmp_path):
    """With every other variable set, as mid-check: no usage limit, no session.

    Every AWS client the session could build is pointed at a closed local
    port, so if the refusal ever broke, the session would fail here without
    a request leaving the machine (the connector's own clients refuse an
    endpoint override outright).
    """
    env = _rs_env(
        **{
            harness.ENV_EVIDENCE_DIR: str(tmp_path / "evidence"),
            "AWS_ENDPOINT_URL": "https://127.0.0.1:1",
        }
    )
    del env[harness.ENV_RS_USAGE_LIMIT]
    run = _pytest("-q", "-m", selection.MARKER, LIVE, env=env)
    out = run.stdout + run.stderr
    assert run.returncode == 4, out[-3000:]
    assert "refused to start" in out and harness.ENV_RS_USAGE_LIMIT in out, out[-3000:]
    assert not re.search(r"\d+ (passed|failed|skipped|error)", out), out[-3000:]
    assert not (tmp_path / "evidence").exists()


def _sa_json(key: rsa.RSAPrivateKey | None = None) -> str:
    key = key or rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")
    return json.dumps(
        {
            "type": "service_account",
            "project_id": "experimently-bq-sandbox",
            "private_key_id": secrets.token_hex(20),
            "private_key": pem,
            "client_email": "experimently-ci@experimently-bq-sandbox.iam.gserviceaccount.com",
            "token_uri": "https://oauth2.googleapis.com/token",
        }
    )


def _bq_env(key_file: Path, **extra: str) -> dict:
    return {
        harness.ENV_TARGET: "bigquery",
        harness.ENV_BQ_KEY_FILE: str(key_file),
        harness.ENV_BQ_PROJECT: "experimently-bq-sandbox",
        harness.ENV_BQ_DATASET: "experimently_live_check",
        **extra,
    }


def test_spend_caps_cannot_be_raised_from_the_environment(tmp_path):
    key_file = tmp_path / "sa.json"
    key_file.write_text(_sa_json())
    config = harness.load_config(_bq_env(key_file))
    assert config.max_bytes_per_query == harness.BQ_DEFAULT_MAX_BYTES
    assert (
        harness.load_config(
            _bq_env(
                key_file, **{harness.ENV_BQ_MAX_BYTES: str(harness.BQ_HARD_MAX_BYTES)}
            )
        ).max_bytes_per_query
        == harness.BQ_HARD_MAX_BYTES
    )
    for bad in (str(harness.BQ_HARD_MAX_BYTES + 1), "0", "-5", "1e9", "lots"):
        with pytest.raises(harness.LiveConfigError):
            harness.load_config(_bq_env(key_file, **{harness.ENV_BQ_MAX_BYTES: bad}))
    with pytest.raises(harness.LiveConfigError, match="hard cap"):
        harness._int_setting(
            {harness.ENV_SF_TIMEOUT: str(harness.SF_HARD_MAX_TIMEOUT_SECONDS + 1)},
            harness.ENV_SF_TIMEOUT,
            harness.SF_DEFAULT_TIMEOUT_SECONDS,
            harness.SF_HARD_MAX_TIMEOUT_SECONDS,
        )


def test_keys_and_evidence_stay_outside_the_repository(tmp_path):
    inside = REPO / "modules" / "backend" / "tests" / "live_warehouse" / "__init__.py"
    with pytest.raises(harness.LiveConfigError, match="inside the repository"):
        harness.load_config(_bq_env(inside))
    with pytest.raises(harness.LiveConfigError, match="not a file"):
        harness.load_config(_bq_env(tmp_path / "absent.json"))
    with pytest.raises(harness.LiveConfigError, match="inside the repository"):
        harness.evidence_root({harness.ENV_EVIDENCE_DIR: str(REPO / "evidence")})
    assert harness.evidence_root({harness.ENV_EVIDENCE_DIR: str(tmp_path)}) == tmp_path
    assert not harness.is_inside(harness.evidence_root({}), REPO)
    assert harness.main(["--out", str(REPO / "fixture-out")]) == 2
    assert not (REPO / "fixture-out").exists()


# -- the evidence writer never writes a credential ----------------------------------


@pytest.fixture(scope="module")
def sentinels():
    """Credentials made at runtime: a key, its SA JSON, a signed token, an access token."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    sa_json = _sa_json(key)
    data = json.loads(sa_json)
    token = jwt.encode(
        {"iss": data["client_email"], "n": secrets.token_hex(8)}, key, algorithm="RS256"
    )
    access = "ya29." + secrets.token_urlsafe(48)
    return SimpleNamespace(
        sa_json=sa_json,
        pem=data["private_key"],
        key_id=data["private_key_id"],
        jwt=token,
        access=access,
    )


def _recorder(tmp_path, known) -> harness.EvidenceRecorder:
    return harness.EvidenceRecorder(
        target="bigquery",
        run_id="wl-bigquery-test",
        root=tmp_path,
        connection={"billing_project": "experimently-bq-sandbox"},
        secrets=list(known),
    )


def _written(tmp_path) -> list[Path]:
    return [p for p in tmp_path.rglob("*") if p.is_file()]


@pytest.mark.parametrize(
    "plant",
    [
        "the key id in a check",
        "the key id base64-encoded",
        "the key id urlsafe-base64-encoded",
        "the whole SA JSON in a failure",
        "one PEM body line in an answer body",
        "the PEM body joined",
        "a signed token in a recorded answer",
        "an access token in a nested list",
        "a PEM block, unregistered",
        "a signed token, unregistered",
        "an access token, unregistered",
    ],
)
def test_the_evidence_refuses_every_form_of_a_credential(tmp_path, sentinels, plant):
    registered = [sentinels.sa_json, sentinels.pem, sentinels.key_id]
    body_lines = [
        line
        for line in sentinels.pem.splitlines()
        if line and not line.startswith("-----")
    ]
    recorder = _recorder(tmp_path, registered)
    recorder.record("bq_sign_in", signed_in=True)
    planted = {
        "the key id in a check": lambda: recorder.record(
            "bq_sign_in", note=sentinels.key_id
        ),
        "the key id base64-encoded": lambda: recorder.record(
            "bq_sign_in", note=base64.b64encode(sentinels.key_id.encode()).decode()
        ),
        "the key id urlsafe-base64-encoded": lambda: recorder.record(
            "bq_sign_in",
            note=base64.urlsafe_b64encode(sentinels.key_id.encode())
            .decode()
            .rstrip("="),
        ),
        "the whole SA JSON in a failure": lambda: recorder.record(
            "bq_wire_probe", failure="AssertionError: " + sentinels.sa_json
        ),
        "one PEM body line in an answer body": lambda: recorder.add_exchange(
            {"check": "x", "request": {}, "status": 200, "body": {"v": body_lines[3]}}
        ),
        "the PEM body joined": lambda: recorder.record("x", v="".join(body_lines)),
        "a signed token in a recorded answer": lambda: (
            recorder.register_secret(sentinels.jwt),
            recorder.add_exchange(
                {
                    "check": "x",
                    "request": {},
                    "status": 200,
                    "body": {"t": sentinels.jwt},
                }
            ),
        ),
        "an access token in a nested list": lambda: (
            recorder.register_secret(sentinels.access),
            recorder.record("x", deep=[{"a": [sentinels.access]}]),
        ),
        "a PEM block, unregistered": lambda: recorder.record(
            "x",
            v=serialization.load_pem_private_key(sentinels.pem.encode(), None)
            .private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.TraditionalOpenSSL,
                serialization.NoEncryption(),
            )
            .decode(),
        ),
        "a signed token, unregistered": lambda: recorder.record("x", v=sentinels.jwt),
        "an access token, unregistered": lambda: recorder.record(
            "x", v=sentinels.access
        ),
    }
    if plant.endswith("unregistered"):
        recorder.secrets = []
    planted[plant]()
    with pytest.raises(harness.EvidenceRefused) as refused:
        recorder.write()
    assert _written(tmp_path) == []
    message = str(refused.value)
    for secret in (sentinels.key_id, sentinels.jwt, sentinels.access, *body_lines):
        assert secret not in message


def test_clean_evidence_is_written_in_the_recorded_fixture_format(tmp_path, sentinels):
    recorder = _recorder(tmp_path, [sentinels.sa_json, sentinels.pem, sentinels.key_id])
    recorder.record(
        "bq_wire_probe", text="0.30000000000000004", job_id="experimently_abc"
    )
    recorder.outcome("bq_wire_probe", "passed")
    recorder.add_exchange(
        {
            "check": "bq_wire_probe",
            "request": {
                "method": "GET",
                "host": "bigquery.googleapis.com",
                "path": "/x",
            },
            "status": 200,
            "label": "get_queries_x",
            "body": {"jobComplete": True},
        }
    )
    path = recorder.write()
    document = json.loads(path.read_text())
    assert document["run_id"] == "wl-bigquery-test"
    assert document["outcome"] == "failed"  # most expected checks did not run
    assert "bq_sign_in" in document["expected_checks_not_run"]
    assert document["not_verified_rows"]["7"]["outcomes"]["bq_wire_probe"] == "passed"
    assert document["not_verified_rows"]["5"]["settled_by_this_run"] is None  # Athena
    recordings = list((path.parent / "recordings" / "bigquery").glob("*.json"))
    assert len(recordings) == 1
    fixture = json.loads(recordings[0].read_text())
    # What test_recorded_fixtures_declare_provenance accepts for a real recording.
    assert set(fixture) == {"_provenance", "status", "body"}
    assert fixture["_provenance"]["real_run_id"] == "wl-bigquery-test"
    for written in _written(tmp_path):
        text = written.read_text()
        assert sentinels.key_id not in text and "PRIVATE KEY" not in text


class _StubClient:
    """Answers each request from a list, as an OutboundClient would."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.requests = []

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return None

    def request(
        self, method, url, *, headers=None, params=None, content=None, json_body=None
    ):
        self.requests.append({"method": method, "url": url, "json_body": json_body})
        status, body = self.answers.pop(0)
        return OutboundResponse(status, {}, json.dumps(body).encode())

    def close(self):
        return None


def test_recording_keeps_no_token_and_no_request_headers(tmp_path, sentinels):
    recorder = _recorder(tmp_path, [])
    inner = _StubClient(
        [
            (
                200,
                {
                    "access_token": sentinels.access,
                    "token_type": "Bearer",
                    "expires_in": 3599,
                },
            ),
            (200, {"kind": "bigquery#job", "jobReference": {"jobId": "j1"}}),
        ]
    )
    client = harness.RecordingClient(inner, recorder, lambda: "bq_sign_in")
    client.request(
        "POST",
        "https://oauth2.googleapis.com/token",
        content=b"assertion=" + sentinels.jwt.encode(),
    )
    client.request(
        "POST",
        "https://bigquery.googleapis.com/bigquery/v2/projects/p/jobs",
        headers={"Authorization": "Bearer " + sentinels.access},
        json_body={
            "configuration": {"dryRun": True, "query": {"maximumBytesBilled": "10"}}
        },
    )
    token_exchange, job_exchange = recorder.exchanges
    assert "body" not in token_exchange
    assert token_exchange["body_keys"] == ["access_token", "expires_in", "token_type"]
    assert sentinels.access in recorder.secrets  # the search will look for it
    assert job_exchange["request"]["dry_run"] is True
    assert job_exchange["request"]["maximum_bytes_billed"] == "10"
    path = recorder.write()
    for written in _written(tmp_path):
        text = written.read_text()
        assert sentinels.access not in text and sentinels.jwt not in text
    assert (
        json.loads(path.read_text())["exchanges"][1]["body"]["kind"] == "bigquery#job"
    )


# -- the BigQuery session budget -----------------------------------------------------


def _dry_run_answer(nbytes: int):
    return (
        200,
        {
            "statistics": {
                "query": {"statementType": "SELECT", "totalBytesProcessed": str(nbytes)}
            }
        },
    )


def _capped(sentinels, answers, budget):
    key = parse_service_account_json(sentinels.sa_json)
    tokens = AccessTokenCache()
    tokens.put(key.cache_key, "stub-token", 3600)
    stub = _StubClient(answers)
    adapter = harness.capped_bigquery_adapter(
        BigQueryConnection("experimently-bq-sandbox", "US", 100 * harness.MIB, 60),
        key,
        client_factory=lambda deadline: stub,
        token_cache=tokens,
        budget=budget,
    )
    return adapter, stub


def test_the_session_budget_stops_a_query_before_it_is_sent(sentinels):
    budget = harness.ByteBudget(limit=5 * harness.MIB)
    adapter, stub = _capped(sentinels, [_dry_run_answer(6 * harness.MIB)], budget)
    built = BuiltQuery(kind="preview", dialect="bigquery", sql="SELECT 1 AS v")
    with pytest.raises(harness.BudgetExceeded):
        adapter.run_query(built, Deadline(60))
    assert len(stub.requests) == 1  # the dry run; no job was inserted
    assert stub.requests[0]["json_body"]["configuration"]["dryRun"] is True
    assert budget.spent == 0


def test_the_session_budget_is_charged_by_every_dry_run(sentinels):
    budget = harness.ByteBudget(limit=10 * harness.MIB)
    adapter, stub = _capped(
        sentinels,
        [_dry_run_answer(4 * harness.MIB), _dry_run_answer(4 * harness.MIB)],
        budget,
    )
    adapter.dry_run(stub, "SELECT 1")
    adapter.dry_run(stub, "SELECT 1")
    assert budget.spent == 8 * harness.MIB
    assert [d.total_bytes_processed for d in adapter.dry_runs] == [4 * harness.MIB] * 2
    with pytest.raises(harness.BudgetExceeded):
        budget.charge(3 * harness.MIB)


# -- what the live checks compare, against DuckDB --------------------------------------


def test_the_comparison_ignores_only_the_session_offset():
    base = {"diagnostics": {"units": 10, "session_offset": None}, "p": 0.25}
    snowflake = {"diagnostics": {"units": 10, "session_offset": "+00:00"}, "p": 0.25}
    assert harness.compare_results(snowflake, base) == []
    assert harness.compare_results({**snowflake, "p": 0.26}, base) != []
    wrong_units = {"diagnostics": {"units": 11, "session_offset": "+00:00"}, "p": 0.25}
    assert harness.compare_results(wrong_units, base) != []


def test_the_live_data_is_f_mean_1():
    control, treatment = harness.live_fixture()
    expected_c, expected_t = nf.f_mean_1()
    assert np.array_equal(control, expected_c) and np.array_equal(treatment, expected_t)


def test_the_fixture_csvs_hold_exact_values(tmp_path):
    manifest = harness.write_fixture_csvs(tmp_path, n_per_arm=50)
    control, treatment = harness.live_fixture(50)
    assert manifest["events.csv"]["rows"] == manifest["exposures.csv"]["rows"] == 100
    lines = (tmp_path / "events.csv").read_text().splitlines()
    assert lines[0] == ",".join(harness.EVENT_COLUMNS)
    amounts = [float(line.split(",")[2]) for line in lines[1:]]
    assert amounts == control.tolist() + treatment.tolist()  # exact, not approximate


def test_the_wire_probe_statement_reads_back_exactly():
    from modules.backend.tests.unit.warehouse.duckdb_adapter import DuckDBWarehouse

    text = (
        DuckDBWarehouse().con.execute(harness.wire_probe_sql(DUCKDB_SQL)).fetchone()[0]
    )
    assert text == harness.WIRE_PROBE_TEXT
    assert parse_float(text, "v")[0] == harness.WIRE_PROBE_VALUE


def _small():
    return harness.live_fixture(400)


def test_mean_parity_passes_on_the_oracle_and_fails_on_a_wrong_sum():
    control, treatment = _small()
    client, exposures, events, columns = harness.duckdb_oracle(control, treatment)
    a, e = columns["exposures"], columns["events"]
    built = build_metric_query(
        DUCKDB_SQL,
        AssignmentMapping(
            exposures, a["user_id"], a["experiment_key"], a["variant"], a["exposed_at"]
        ),
        MetricMapping(events, e["user_id"], e["event_at"], "mean", e["amount"]),
        harness.EXPERIMENT_KEY,
        AnalysisWindow(harness.WINDOW_START, harness.WINDOW_END),
    )
    rows = list(client.adapter.run_query(built, None).rows)
    reference = harness.exact_reference(control, treatment)
    errors = harness.mean_parity_errors(parse_metric_rows(rows), reference)
    assert max(errors.values()) <= harness.F_MEAN_1_TOLERANCE, errors
    # One ulp-scale slip in one sum is caught.
    rows[0] = {**rows[0], "sum_d": repr(float(rows[0]["sum_d"]) * (1 + 1e-9))}
    errors = harness.mean_parity_errors(parse_metric_rows(rows), reference)
    assert max(errors.values()) > harness.F_MEAN_1_TOLERANCE


def test_runner_parity_passes_on_the_oracle_and_fails_on_a_wrong_count():
    control, treatment = _small()
    first = harness.duckdb_oracle(control, treatment)
    second = harness.duckdb_oracle(control, treatment)
    results = [
        harness.execute_plan(harness.run_plan(c, x, v, cols), Deadline(60))["results"]
        for c, x, v, cols in (first, second)
    ]
    assert results[0]["metrics"][0]["computed"] is True
    assert harness.compare_results(*results) == []

    class OffByOne:
        def __init__(self, inner):
            self.inner = inner

        def run_query(self, built, deadline):
            answer = self.inner.run_query(built, deadline)
            rows = [dict(r) for r in answer.rows]
            if built.kind == "metric":
                rows[0]["n_converted"] = str(int(rows[0]["n_converted"]) - 1)
            return SimpleNamespace(rows=tuple(rows))

    client, exposures, events, cols = harness.duckdb_oracle(control, treatment)
    wrong = dataclasses.replace(client, adapter=OffByOne(client.adapter))
    shifted = harness.execute_plan(
        harness.run_plan(wrong, exposures, events, cols), Deadline(60)
    )
    assert harness.compare_results(shifted["results"], results[0]) != []


# -- the Redshift verdicts, each shown to fail ---------------------------------------


@pytest.mark.parametrize(
    ("probe", "zone", "passes"),
    [
        ("0.30000000000000004", "UTC", True),
        # 15 significant digits: what a SET that did not hold would give.
        ("0.3", "UTC", False),
        ("0.30000000000000004", "America/New_York", False),
        (None, "UTC", False),
        ("NaN", "UTC", False),
    ],
)
def test_the_wire_probe_verdict_refuses_what_the_connector_refuses(probe, zone, passes):
    assert (harness.wire_probe_verdict(probe, zone) == []) is passes


def _failed_reading(statuses=("FINISHED",) * 4 + ("FAILED",)):
    return {"Status": "FAILED", "SubStatements": fake.sub_statements(statuses)}


def _failed_refusal(request_id):
    return {
        "refused": "unrecognised_warehouse_error",
        "vendor_code": "FAILED",
        "request_id": request_id,
    }


@pytest.mark.regression
@pytest.mark.parametrize(
    ("request_id", "passes"),
    [
        (f"{fake.STATEMENT_ID}:5", True),
        # The RedshiftQueryIds a real Redshift reported for failed statements.
        ("0", False),
        ("-1", False),
        # The probe's Id, the batch's own, none.
        (f"{fake.STATEMENT_ID}:4", False),
        (fake.STATEMENT_ID, False),
        (None, False),
    ],
)
def test_the_failed_statement_verdict_wants_the_failed_sub_statements_id(
    request_id, passes
):
    verdict = harness.failed_statement_verdict(
        _failed_refusal(request_id), _failed_reading()
    )
    assert (verdict == []) is passes, verdict


def test_the_failed_statement_verdict_wants_the_refusal_and_a_failed_reading():
    right = _failed_refusal(f"{fake.STATEMENT_ID}:5")
    assert harness.failed_statement_verdict(right, _failed_reading()) == []
    for wrong in (
        {**right, "refused": "permission_denied"},
        {**right, "vendor_code": "ABORTED"},
        {"read": True},
    ):
        assert harness.failed_statement_verdict(wrong, _failed_reading()) != []
    finished = {"Status": "FINISHED", "SubStatements": fake.sub_statements()}
    assert harness.failed_statement_verdict(right, finished) != []
    assert harness.failed_statement_verdict(right, {}) != []
    # The first FAILED sub-statement, not the last that did not finish.
    refused_set = _failed_reading(("FINISHED", "FAILED", "ABORTED", "ABORTED"))
    first = _failed_refusal(f"{fake.STATEMENT_ID}:2")
    assert harness.failed_statement_verdict(first, refused_set) == []
    assert harness.failed_statement_verdict(right, refused_set) != []


def test_a_recorded_engine_fact_never_fails_its_check():
    from modules.backend.tests.live_warehouse.test_redshift_live import _record_only

    def refused():
        raise WarehouseError(
            WarehouseErrorCode.PERMISSION_DENIED,
            warehouse="redshift",
            vendor_code="AccessDeniedException",
        )

    def broken():
        raise KeyError("UPSTREAM-SENTINEL text")

    assert _record_only(lambda: {"rows": [1]}) == {"rows": [1]}
    assert _record_only(refused) == {
        "refused": "permission_denied",
        "vendor_code": "AccessDeniedException",
        "request_id": None,
    }
    assert _record_only(broken) == {"error": "KeyError"}


def _previewing(client):
    """The oracle's client with an epoch function, so it can build a preview."""
    return dataclasses.replace(
        client,
        dialect=dataclasses.replace(
            DUCKDB_SQL, epoch_seconds=lambda e: f"CAST(floor(epoch({e})) AS BIGINT)"
        ),
    )


def test_the_preview_check_passes_on_the_oracle_and_fails_on_a_wrong_count():
    """rs_preview's own steps over a real SQL engine holding the same fixture:
    what the previews return equals what expected_previews works out in
    Python, and a count off by one, a missing preview or a wrong bound fails."""
    from modules.backend.tests.live_warehouse.test_redshift_live import _previews

    control, treatment = _small()
    expected = harness.expected_previews(control, treatment)
    assert expected["assignment"]["total_rows"] == len(control) + len(treatment)
    assert [v["units"] for v in expected["assignment"]["variants"]] == [
        len(control),
        len(treatment),
    ]
    client, exposures, events, columns = harness.duckdb_oracle(control, treatment)
    summaries = _previews(
        _previewing(client), exposures, events, columns, lambda: Deadline(60)
    )
    assert harness.preview_verdict(summaries, expected) == []

    class OffByOne:
        def __init__(self, inner):
            self.inner = inner

        def run_query(self, built, deadline):
            answer = self.inner.run_query(built, deadline)
            rows = [dict(r) for r in answer.rows]
            rows[0]["total_rows"] = str(int(rows[0]["total_rows"]) - 1)
            return SimpleNamespace(rows=tuple(rows))

    wrong = dataclasses.replace(_previewing(client), adapter=OffByOne(client.adapter))
    shifted = _previews(wrong, exposures, events, columns, lambda: Deadline(60))
    assert harness.preview_verdict(shifted, expected) != []
    assert harness.preview_verdict({"assignment": summaries["assignment"]}, expected)
    later = {
        **expected,
        "metric": {
            **expected["metric"],
            "latest": expected["metric"]["latest"].replace(second=1),
        },
    }
    assert harness.preview_verdict(summaries, later) != []


@pytest.fixture
def aws_isolated(monkeypatch):
    for name in (
        "AWS_PROFILE",
        "AWS_SESSION_TOKEN",
        "AWS_ENDPOINT_URL",
        "AWS_ENDPOINT_URL_REDSHIFT_DATA",
        "AWS_ENDPOINT_URL_STS",
        "AWS_USE_FIPS_ENDPOINT",
        "AWS_USE_DUALSTACK_ENDPOINT",
        "HTTPS_PROXY",
        "https_proxy",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", "/dev/null")
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", "/dev/null")
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")


def test_the_preview_check_reads_the_redshift_connectors_answers(
    aws_isolated, monkeypatch
):
    """rs_preview's own steps through the Redshift connector, against the
    scripted Data API: each preview is one batch of the builder's statement,
    read as longValue counts and epoch seconds and a stringValue label."""
    from modules.backend.tests.live_warehouse.test_redshift_live import (
        _client,
        _preview_queries,
        _previews,
    )

    clock = FakeClock()
    control, treatment = harness.live_fixture(3)
    expected = harness.expected_previews(control, treatment)
    exposures, events = ("live_check", "exposures"), ("live_check", "events")
    columns = {
        "exposures": {n: n for n in harness.EXPOSURE_COLUMNS},
        "events": {n: n for n in harness.EVENT_COLUMNS},
    }
    queries = _preview_queries(REDSHIFT_SQL, exposures, events, columns)
    a, m = expected["assignment"], expected["metric"]

    def epoch(when):
        return fake.long(int(when.timestamp()))

    head = [fake.long(a["total_rows"]), fake.long(0), fake.long(0)]
    assignment_rows = [
        head
        + [epoch(a["earliest"]), epoch(a["latest"])]
        + [fake.string(v["label"]), fake.long(v["units"])]
        for v in a["variants"]
    ]
    metric_rows = [
        [fake.long(m["total_rows"]), fake.long(0), fake.long(0)]
        + [epoch(m["earliest"]), epoch(m["latest"])]
    ]
    script = fake.AwsScript(
        monkeypatch,
        fake.assume_steps()
        + fake.happy_batch(
            queries["assignment"][0].sql,
            [
                "total_rows",
                "null_unit_rows",
                "null_variant_rows",
                "earliest",
                "latest",
                "variant",
                "units",
            ],
            assignment_rows,
        )
        + fake.happy_batch(
            queries["metric"][0].sql,
            ["total_rows", "null_unit_rows", "null_value_rows", "earliest", "latest"],
            metric_rows,
        ),
        clock,
    )
    summaries = _previews(
        _client(fake.adapter(clock=clock)),
        exposures,
        events,
        columns,
        lambda: fake.deadline(clock),
    )
    script.assert_played()
    assert harness.preview_verdict(summaries, expected) == []


# -- what the live files rely on -------------------------------------------------------


LIVE_FILES = {
    "bigquery": "test_bigquery_live.py",
    "databricks": "test_databricks_live.py",
    "redshift": "test_redshift_live.py",
    "snowflake": "test_snowflake_live.py",
}


def test_every_expected_check_is_a_live_test_in_order():
    assert set(LIVE_FILES) == set(harness.TARGETS) == set(harness.EXPECTED_CHECKS)
    assert sorted(p.name for p in selection.LIVE_DIRECTORY.glob("test_*.py")) == sorted(
        LIVE_FILES.values()
    )
    rows = {c for row in harness.NOT_VERIFIED_ROWS.values() for c in row["checks"]}
    for target, filename in LIVE_FILES.items():
        tree = ast.parse(
            (selection.LIVE_DIRECTORY / filename).read_text(encoding="utf-8")
        )
        tests = [
            node.name[len("test_") :]
            for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")
        ]
        assert tuple(tests) == harness.EXPECTED_CHECKS[target]
        prefix = harness.CHECK_PREFIXES[target]
        assert all(t.startswith(prefix) for t in tests), tests
        assert {c for c in rows if c.startswith(prefix)} <= set(tests)
    assert all(
        any(c.startswith(p) for p in harness.CHECK_PREFIXES.values()) for c in rows
    )


def test_one_prefix_table_decides_which_checks_a_target_runs():
    """The session's deselection (conftest) and the evidence's settled rows
    (EvidenceRecorder.document) both read CHECK_PREFIXES; neither spells a
    prefix of its own."""
    prefixes = harness.CHECK_PREFIXES
    assert set(prefixes) == set(harness.TARGETS)
    assert len(set(prefixes.values())) == len(prefixes)
    conftest = (selection.LIVE_DIRECTORY / "conftest.py").read_text(encoding="utf-8")
    source = Path(harness.__file__).read_text(encoding="utf-8")
    for prefix in prefixes.values():
        assert f'"{prefix}"' not in conftest
        assert source.count(f'"{prefix}"') == 1, prefix  # the table's own entry
    assert "harness.CHECK_PREFIXES[" in conftest


def test_the_private_calls_the_live_check_makes_still_exist():
    """The live check calls a few non-public steps; a rename must fail here, not there."""
    for owner, names in (
        (
            BigQueryAdapter,
            (
                "dry_run",
                "_insert",
                "_wait",
                "_new_job_id",
                "run_query",
                "table_columns",
                "check_connection",
            ),
        ),
        (
            SnowflakeAdapter,
            ("_execute", "run_query", "table_columns", "check_connection"),
        ),
        (
            RedshiftAdapter,
            (
                "_execute",
                "_role_session",
                "_submit",
                "_wait",
                "_result",
                "run_query",
                "table_columns",
                "check_connection",
            ),
        ),
        (
            DatabricksAdapter,
            (
                "_client",
                "_execute",
                "_submit",
                "_statement_id",
                "_url",
                "_basic",
                "_bearer",
                "access_token",
                "submit_body",
                "run_query",
                "table_columns",
                "check_connection",
            ),
        ),
        (warehouse_runner, ("_execute", "RunPlan", "MetricPlan", "VariantInfo")),
    ):
        for name in names:
            assert callable(getattr(owner, name, None)), f"{owner.__name__}.{name}"


@pytest.mark.regression
def test_a_warehouse_without_a_visible_monitor_names_the_monitor_grant():
    """The refusal names the grant that makes the monitor visible to the role.

    On the first real run MONITOR on the warehouse was granted and the role
    still saw ``resource_monitor`` as null; MONITOR on the resource monitor
    itself is what shows it.
    """
    from modules.backend.tests.live_warehouse.test_snowflake_live import (
        _verify_spend_cap,
    )

    seen = []

    class Adapter:
        def _execute(self, sql, deadline):
            seen.append(sql)
            return "h", [{"name": "WH_A", "resource_monitor": None}], 0

    class Recorder:
        def record(self, *args, **kwargs):
            pass

    config = SimpleNamespace(warehouse="WH_A", role="ROLE_A", resource_monitor="MON_A")
    with pytest.raises(AssertionError) as refused:
        _verify_spend_cap(Adapter(), config, Recorder())
    message = str(refused.value)
    assert "GRANT MONITOR ON RESOURCE MONITOR MON_A TO ROLE ROLE_A;" in message
    assert "Nothing else has run." in message
    assert seen == ["SHOW WAREHOUSES LIKE 'WH_A'"]


class _StubbedPlatform:
    """A boto3 session whose clients answer from a Stubber (nothing is sent)."""

    def __init__(self, answers):
        self.answers = answers
        self.stubbers = []

    def client(self, service, region_name=None):
        import boto3
        from botocore.stub import Stubber

        client = boto3.session.Session(
            aws_access_key_id="AKIDUMMYDUMMYDUMMY00",
            aws_secret_access_key="dummy-secret",
        ).client(service, region_name=region_name)
        stubber = Stubber(client)
        for operation, expected, answer in self.answers[service]:
            stubber.add_response(operation, answer, expected)
        stubber.activate()
        self.stubbers.append(stubber)
        return client


def _usage_limit_answers(on_workgroup, on_cluster):
    arn = "arn:aws:redshift-serverless:eu-west-1:123456789012:workgroup/abc"
    return {
        "redshift-serverless": [
            (
                "get_workgroup",
                {"workgroupName": "live-check"},
                {"workgroup": {"workgroupArn": arn, "workgroupName": "live-check"}},
            ),
            (
                "list_usage_limits",
                {"resourceArn": arn},
                # The model's list has at least one entry: none is no key.
                (
                    {"usageLimits": [{"usageLimitId": i} for i in on_workgroup]}
                    if on_workgroup
                    else {}
                ),
            ),
        ],
        "redshift": [
            (
                "describe_usage_limits",
                {"ClusterIdentifier": "live-check-cluster"},
                {"UsageLimits": [{"UsageLimitId": i} for i in on_cluster]},
            )
        ],
    }


@pytest.mark.parametrize(
    ("on_workgroup", "on_cluster", "refused"),
    [
        (["wg-limit-1"], ["lmt-cluster-1"], None),
        ([], ["lmt-cluster-1"], "workgroup"),
        (["wg-limit-1"], ["someone-elses"], "cluster"),
    ],
    ids=["both-set", "no-workgroup-limit", "cluster-limit-not-named"],
)
def test_the_redshift_check_reads_the_usage_limits_back_before_anything_runs(
    on_workgroup, on_cluster, refused
):
    from modules.backend.tests.live_warehouse.test_redshift_live import (
        _verify_usage_limits,
    )

    config = harness.load_config(_rs_env())
    platform = _StubbedPlatform(_usage_limit_answers(on_workgroup, on_cluster))
    recorded = {}

    class Recorder:
        def record(self, check, **data):
            recorded[check] = data

    if refused is None:
        _verify_usage_limits(platform, config, Recorder())
    else:
        with pytest.raises(AssertionError) as stopped:
            _verify_usage_limits(platform, config, Recorder())
        message = str(stopped.value)
        assert f"on the {refused}" in message and "Nothing else has run." in message
        assert harness.ENV_RS_USAGE_LIMIT in message
    for stubber in platform.stubbers:
        stubber.assert_no_pending_responses()
    assert recorded["rs_spend_cap"] == {
        "declared": ["wg-limit-1", "lmt-cluster-1"],
        "workgroup": on_workgroup,
        "cluster": on_cluster,
    }


def test_aws_calls_are_recorded_and_sts_credentials_are_kept_out(tmp_path):
    """Through a real client: a Data API answer is recorded with its body; an
    STS answer only by its keys, its credentials registered for the search."""
    import boto3
    from botocore.stub import Stubber

    from modules.backend.app.warehouse import aws

    sentinel = "LIVETEMPCRED" + secrets.token_hex(8).upper()
    recorder = harness.EvidenceRecorder(
        target="redshift", run_id="wl-redshift-test", root=tmp_path
    )
    recording = harness.AwsRecording(recorder, lambda: "rs_sign_in")
    session = boto3.session.Session(
        aws_access_key_id="AKIDUMMYDUMMYDUMMY00", aws_secret_access_key="dummy-secret"
    )
    recording.install()
    try:
        sts = aws.make_client(session, "sts", "eu-west-1", warehouse="redshift")
        data = aws.make_client(
            session, "redshift-data", "eu-west-1", warehouse="redshift"
        )
    finally:
        recording.uninstall()
    assert aws.make_client.__name__ == "make_client"  # put back
    with Stubber(sts) as sts_stub, Stubber(data) as data_stub:
        sts_stub.add_response(
            "assume_role",
            {
                "Credentials": {
                    "AccessKeyId": "ASIA" + sentinel,
                    "SecretAccessKey": "secret-" + sentinel,
                    "SessionToken": "token-" + sentinel,
                    "Expiration": "2026-11-13T19:00:00Z",
                }
            },
        )
        data_stub.add_response("batch_execute_statement", {"Id": "abc"})
        sts.assume_role(
            RoleArn="arn:aws:iam::123456789012:role/x", RoleSessionName="s1"
        )
        data.batch_execute_statement(Sqls=["SELECT 1"], Database="dev")
    by_operation = {x["request"]["operation"]: x for x in recorder.exchanges}
    assert "body" not in by_operation["AssumeRole"]
    assert by_operation["AssumeRole"]["body_keys"] == ["Credentials"]
    assert by_operation["BatchExecuteStatement"]["body"] == {"Id": "abc"}
    assert by_operation["BatchExecuteStatement"]["check"] == "rs_sign_in"
    assert "secret-" + sentinel in recorder.secrets
    recorder.record("rs_sign_in", note="token-" + sentinel)
    with pytest.raises(harness.EvidenceRefused):
        recorder.write()
    assert _written(tmp_path) == []


def test_new_run_ids_are_distinct_and_name_the_target():
    ids = {harness.new_run_id("snowflake") for _ in range(20)}
    assert len(ids) == 20
    assert all(re.fullmatch(r"wl-snowflake-\d{8}T\d{6}Z-[0-9a-f]{8}", i) for i in ids)
    assert uuid.UUID(int=0)  # the runner's run id placeholder is a valid UUID


# -- Databricks ------------------------------------------------------------------------

#: The ids a committed Databricks recording may hold: the test fake's.
FAKE_IDS = (dbx_fake.WAREHOUSE_ID, dbx_fake.CLIENT_ID, dbx_fake.STATEMENT_ID)

DBX_CHECKS = (
    "dbx_sign_in_oauth",
    "dbx_cold_start",
    "dbx_scope_wait_and_server_cancel",
    "dbx_timezone",
    "dbx_wire_probe",
    "dbx_table_columns",
    "dbx_ntz_column",
    "dbx_ansi_cast",
    "dbx_load_fidelity",
    "dbx_preview",
    "dbx_mean_parity",
    "dbx_runner_parity",
    "dbx_missing_grant",
    "dbx_missing_table",
    "dbx_wrong_warehouse_id",
    "dbx_bad_secret",
    "dbx_create_refused",
    "dbx_time_limit_server_cancel",
    "dbx_engine_facts",
)


def test_the_databricks_checks_are_these_in_this_order_with_these_classes():
    assert harness.EXPECTED_CHECKS["databricks"] == DBX_CHECKS
    assert len(harness.EXPECTED_CHECKS["databricks"]) == 19
    assert list(harness.DBX_CHECK_CLASSES) == list(DBX_CHECKS)
    by_class: dict = {}
    for name, kind in harness.DBX_CHECK_CLASSES.items():
        by_class.setdefault(kind, set()).add(name)
    assert by_class == {
        "asserted": {
            "dbx_sign_in_oauth",
            "dbx_scope_wait_and_server_cancel",
            "dbx_timezone",
            "dbx_table_columns",
            "dbx_load_fidelity",
            "dbx_preview",
            "dbx_mean_parity",
            "dbx_runner_parity",
            "dbx_ntz_column",
            "dbx_missing_grant",
            "dbx_missing_table",
            "dbx_wrong_warehouse_id",
            "dbx_bad_secret",
            "dbx_create_refused",
            "dbx_time_limit_server_cancel",
        },
        "asserted in part": {"dbx_wire_probe", "dbx_ansi_cast"},
        "recorded": {"dbx_cold_start", "dbx_engine_facts"},
    }
    assert [len(by_class[k]) for k in sorted(by_class)] == [15, 2, 2]


def test_a_recorded_databricks_check_has_no_assert_and_every_other_one_has_one():
    tree = ast.parse(
        (selection.LIVE_DIRECTORY / LIVE_FILES["databricks"]).read_text(
            encoding="utf-8"
        )
    )
    tests = {
        node.name[len("test_") :]: node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")
    }
    assert set(tests) == set(harness.DBX_CHECK_CLASSES)
    for name, node in tests.items():
        asserts = sum(isinstance(n, ast.Assert) for n in ast.walk(node))
        if harness.DBX_CHECK_CLASSES[name] == "recorded":
            assert asserts == 0, name
        else:
            assert asserts > 0, name


def _dbx_secret_file(tmp_path: Path, text: str | None = None, mode: int = 0o600):
    path = tmp_path / "dbx-client-secret"
    path.write_text((dbx_fake.CLIENT_SECRET if text is None else text) + "\n")
    os.chmod(path, mode)
    return path


def _dbx_env(tmp_path: Path, **extra: str) -> dict:
    """A complete (fake) Databricks configuration; the secret is made at run time."""
    env = {
        harness.ENV_TARGET: "databricks",
        harness.ENV_DBX_HOST: dbx_fake.HOST,
        harness.ENV_DBX_WAREHOUSE_ID: dbx_fake.WAREHOUSE_ID,
        harness.ENV_DBX_CLIENT_ID: dbx_fake.CLIENT_ID,
        harness.ENV_DBX_SECRET_FILE: str(_dbx_secret_file(tmp_path)),
        harness.ENV_DBX_CATALOG: "live",
        harness.ENV_DBX_SCHEMA: "live_check",
        harness.ENV_DBX_WAREHOUSE_TIMEOUT: "300",
    }
    env.update(extra)
    return env


def test_a_databricks_configuration_loads_and_keeps_its_secret_out_of_sight(
    tmp_path,
):
    config = harness.load_config(_dbx_env(tmp_path))
    assert isinstance(config, harness.DatabricksLiveConfig)
    assert config.target == "databricks"
    assert (config.host, config.warehouse_id, config.client_id) == (
        dbx_fake.HOST,
        dbx_fake.WAREHOUSE_ID,
        dbx_fake.CLIENT_ID,
    )
    assert config.client_secret == dbx_fake.CLIENT_SECRET  # the newline is dropped
    assert (config.catalog, config.schema) == ("live", "live_check")
    assert config.query_timeout_seconds == harness.DBX_DEFAULT_TIMEOUT_SECONDS
    assert config.warehouse_timeout_seconds == 300
    assert harness.config_secrets(config) == [dbx_fake.CLIENT_SECRET]
    assert set(config.public()) == {
        "workspace_host",
        "warehouse_id",
        "client_id",
        "catalog",
        "schema",
        "query_timeout_seconds",
        "warehouse_timeout_seconds",
    }
    assert dbx_fake.CLIENT_SECRET not in json.dumps(config.public())
    assert dbx_fake.CLIENT_SECRET not in repr(config)
    for declared in ("120", "600"):
        env = _dbx_env(tmp_path, **{harness.ENV_DBX_WAREHOUSE_TIMEOUT: declared})
        assert harness.load_config(env).warehouse_timeout_seconds == int(declared)
    env = _dbx_env(tmp_path, **{harness.ENV_DBX_TIMEOUT: "120"})
    assert harness.load_config(env).query_timeout_seconds == 120


def test_a_databricks_session_names_every_missing_variable(tmp_path):
    with pytest.raises(harness.LiveConfigError) as missing:
        harness.load_config({harness.ENV_TARGET: "databricks"})
    for name in harness.DBX_REQUIRED:
        assert name in str(missing.value)
    assert harness.ENV_DBX_TIMEOUT not in str(missing.value)  # has a default
    assert harness.ENV_DBX_WAREHOUSE_TIMEOUT in harness.DBX_REQUIRED
    for name in harness.DBX_REQUIRED:
        env = _dbx_env(tmp_path)
        del env[name]
        with pytest.raises(harness.LiveConfigError, match="are not set") as one:
            harness.load_config(env)
        assert name in str(one.value)


#: Each refusal, the setting that causes it, and the words of its own message.
DBX_REFUSALS = {
    "an Azure host": (
        {harness.ENV_DBX_HOST: "adb-1234567890123456.7.azuredatabricks.net"},
        "is not a Databricks workspace host on AWS",
    ),
    "an upper-case host": (
        {harness.ENV_DBX_HOST: dbx_fake.HOST.upper()},
        "is not a Databricks workspace host on AWS",
    ),
    "the account console's host": (
        {harness.ENV_DBX_HOST: "accounts.cloud.databricks.com"},
        "is not a Databricks workspace host on AWS",
    ),
    "a warehouse id in upper case": (
        {harness.ENV_DBX_WAREHOUSE_ID: dbx_fake.WAREHOUSE_ID.upper()},
        "is not a SQL warehouse id",
    ),
    "a client id that is not a UUID": (
        {harness.ENV_DBX_CLIENT_ID: "live-check-principal"},
        "is not a service principal's client id",
    ),
    "a secret file inside the repository": (
        {harness.ENV_DBX_SECRET_FILE: str(selection.LIVE_DIRECTORY / "__init__.py")},
        "names a file inside the repository",
    ),
    "a secret file that is not there": (
        {harness.ENV_DBX_SECRET_FILE: "/nonexistent/dbx-client-secret"},
        "which is not a file",
    ),
    "a secret file others can read": ("mode 0o644", "names a file others can read"),
    "a secret file its group can read": ("mode 0o640", "names a file others can read"),
    "an empty secret file": ("text ", "names an empty file"),
    "a secret too short": ("text short", "does not hold an OAuth secret"),
    "a secret with a space": (
        "text two words in a secret",
        "does not hold an OAuth secret",
    ),
    "the system catalog": (
        {harness.ENV_DBX_CATALOG: "system"},
        "names a catalog the check may not read",
    ),
    "SPARK_CATALOG": (
        {harness.ENV_DBX_CATALOG: "SPARK_CATALOG"},
        "names a catalog the check may not read",
    ),
    "a schema with a dollar sign": (
        {harness.ENV_DBX_SCHEMA: "live$check"},
        "is not a schema name the check can use",
    ),
    "a warehouse timeout of 119": (
        {harness.ENV_DBX_WAREHOUSE_TIMEOUT: "119"},
        "must be the SQL warehouse's own STATEMENT_TIMEOUT",
    ),
    "a warehouse timeout of 601": (
        {harness.ENV_DBX_WAREHOUSE_TIMEOUT: "601"},
        "must be the SQL warehouse's own STATEMENT_TIMEOUT",
    ),
    "a warehouse timeout that is not a number": (
        {harness.ENV_DBX_WAREHOUSE_TIMEOUT: "x"},
        "must be the SQL warehouse's own STATEMENT_TIMEOUT",
    ),
    "a statement limit of 121": (
        {harness.ENV_DBX_TIMEOUT: "121"},
        "above this check's hard cap of 120",
    ),
    "DATABRICKS_TOKEN set": (
        {"DATABRICKS_TOKEN": "value-" + secrets.token_hex(8)},
        "Unset DATABRICKS_TOKEN first",
    ),
    "DATABRICKS_HOST set": (
        {"DATABRICKS_HOST": "value-" + secrets.token_hex(8)},
        "Unset DATABRICKS_HOST first",
    ),
}


@pytest.mark.parametrize("case", sorted(DBX_REFUSALS))
def test_each_databricks_refusal_says_what_to_set_and_no_value(tmp_path, case):
    change, words = DBX_REFUSALS[case]
    env = _dbx_env(tmp_path)
    if isinstance(change, dict):
        env.update(change)
        planted = list(change.values())
    elif change.startswith("mode "):
        _dbx_secret_file(tmp_path, mode=int(change.split()[1], 8))
        planted = []
    else:
        planted = [change[len("text ") :]]
        _dbx_secret_file(tmp_path, text=planted[0])
    with pytest.raises(harness.LiveConfigError, match=re.escape(words)) as refused:
        harness.load_config(env)
    message = str(refused.value)
    assert dbx_fake.CLIENT_SECRET not in message
    assert dbx_fake.HOST not in message
    for value in planted:
        if len(value) > 3 and not value.startswith("/"):
            assert value not in message, case
    if case.startswith("DATABRICKS_"):
        assert "does not start while any DATABRICKS_* variable is set" in message


@pytest.mark.parametrize(
    ("status", "refusal"),
    [
        (400, True),
        (401, True),
        (403, True),
        (404, True),
        (499, True),
        (429, False),
        (200, False),
        (399, False),
        (500, False),
        (503, False),
        (None, False),
        (True, False),
        ("400", False),
    ],
)
def test_a_refusal_status_is_a_4xx_other_than_429(status, refusal):
    assert harness.is_refusal_status(status) is refusal


REFUSED_SET = (
    WarehouseErrorCode.PERMISSION_DENIED,
    WarehouseErrorCode.OBJECT_NOT_FOUND,
    WarehouseErrorCode.UNRECOGNISED_WAREHOUSE_ERROR,
)


def _dbx_error(code, status=None) -> WarehouseError:
    return WarehouseError(code, warehouse="databricks", http_status=status)


@pytest.mark.parametrize(
    ("error", "statement_only", "refusal"),
    [
        (_dbx_error(WarehouseErrorCode.PERMISSION_DENIED), False, True),
        (_dbx_error(WarehouseErrorCode.PERMISSION_DENIED, 403), False, True),
        (_dbx_error(WarehouseErrorCode.OBJECT_NOT_FOUND, 404), False, True),
        (_dbx_error(WarehouseErrorCode.UNRECOGNISED_WAREHOUSE_ERROR, 400), False, True),
        (_dbx_error(WarehouseErrorCode.UNRECOGNISED_WAREHOUSE_ERROR), True, True),
        (_dbx_error(WarehouseErrorCode.UNRECOGNISED_WAREHOUSE_ERROR, 400), True, False),
        (
            _dbx_error(WarehouseErrorCode.UNRECOGNISED_WAREHOUSE_ERROR, 429),
            False,
            False,
        ),
        (
            _dbx_error(WarehouseErrorCode.UNRECOGNISED_WAREHOUSE_ERROR, 500),
            False,
            False,
        ),
        (
            _dbx_error(WarehouseErrorCode.UNRECOGNISED_WAREHOUSE_ERROR, 503),
            False,
            False,
        ),
        (_dbx_error(WarehouseErrorCode.TIME_LIMIT), False, False),
        (_dbx_error(WarehouseErrorCode.UNREACHABLE), False, False),
        (_dbx_error(WarehouseErrorCode.AUTH_FAILED, 401), False, False),
        (None, False, False),
        (ValueError("x"), False, False),
    ],
    ids=lambda v: getattr(getattr(v, "code", None), "value", repr(v)),
)
def test_a_refusal_is_a_fixed_code_answered_by_the_warehouse(
    error, statement_only, refusal
):
    problems = harness.refusal_problems(
        error, REFUSED_SET, statement_only=statement_only
    )
    assert (problems == []) is refusal, problems


@pytest.mark.parametrize("status", [429, 500, 503])
def test_a_busy_or_failed_submit_lands_in_the_code_set_but_is_no_refusal(status):
    """Why the status is part of a refusal: the connector maps these to a code
    the missing-table and wrong-id checks accept."""
    error = error_for_http(OutboundResponse(status, {}, b"{}"))
    assert error.code in REFUSED_SET
    assert harness.refusal_problems(error, REFUSED_SET) != []


def test_databricks_has_its_own_spend_caps_and_an_unknown_target_none():
    assert harness.spend_caps("databricks") == {
        "default_query_timeout_seconds": harness.DBX_DEFAULT_TIMEOUT_SECONDS,
        "hard_max_query_timeout_seconds": harness.DBX_HARD_MAX_TIMEOUT_SECONDS,
        "refusal_check_timeout_seconds": harness.DBX_TAMPER_TIMEOUT_SECONDS,
        "warehouse_timeout_declared": True,
        "read_by_hand_before_first_statement": [
            "size",
            "auto_stop",
            "statement_timeout",
        ],
    }
    assert (
        harness.DBX_DEFAULT_TIMEOUT_SECONDS,
        harness.DBX_HARD_MAX_TIMEOUT_SECONDS,
        harness.DBX_TAMPER_TIMEOUT_SECONDS,
    ) == (60, 120, 10)
    assert (
        harness.DBX_MIN_WAREHOUSE_TIMEOUT_SECONDS,
        harness.DBX_MAX_WAREHOUSE_TIMEOUT_SECONDS,
    ) == (120, 600)
    # The server's 20 s wait, the 10 s margin and 5 s for a sign-in.
    assert harness.DBX_COLD_START_FALLBACK_SECONDS == 35
    assert harness.spend_caps("snowflake")["resource_monitor_required"] is True
    for target in ("athena", "", "DATABRICKS", "postgres"):
        with pytest.raises(ValueError, match="no spend caps are defined"):
            harness.spend_caps(target)


def _dbx_recorder(tmp_path: Path, **kwargs) -> harness.EvidenceRecorder:
    return harness.EvidenceRecorder(
        target="databricks",
        run_id=harness.new_run_id("databricks"),
        root=tmp_path,
        **kwargs,
    )


def test_databricks_recording_keeps_no_token_and_names_no_workspace(tmp_path):
    """The real connector against the fake, wrapped as the live check wraps it:
    the sign-in answer is kept without its body and its token is searched for,
    the submit is kept with its wait, and no written recording names the
    workspace or holds an id other than the fake's."""
    dbx_fake.reset()
    world = World(dbx_fake.happy(submit=[dbx_fake.offset()]))
    recorder = _dbx_recorder(tmp_path, secrets=[dbx_fake.CLIENT_SECRET])
    harness.record_databricks(world.adapter, recorder, lambda: "dbx_timezone")
    assert world.adapter.check_connection(world.deadline()).session_offset == "+00:00"
    signed_in = [x for x in recorder.exchanges if x["request"]["path"] == TOKEN_PATH]
    submits = [x for x in recorder.exchanges if x["request"]["path"] == STATEMENTS_PATH]
    assert len(signed_in) == 1 and len(submits) == 1
    assert "body" not in signed_in[0]
    assert signed_in[0]["body_keys"] == [
        "access_token",
        "expires_in",
        "scope",
        "token_type",
    ]
    assert dbx_fake.ACCESS_TOKEN in recorder.secrets
    assert submits[0]["request"] == {
        "method": "POST",
        "host": dbx_fake.HOST,
        "path": STATEMENTS_PATH,
        "wait_timeout": "20s",
        "on_wait_timeout": "CANCEL",
    }
    assert submits[0]["body"]["statement_id"] == dbx_fake.STATEMENT_ID
    path = recorder.write()
    for written in _written(tmp_path):
        text = written.read_text()
        assert dbx_fake.ACCESS_TOKEN not in text
        assert dbx_fake.CLIENT_SECRET not in text
    recordings = sorted((path.parent / "recordings" / "databricks").glob("*.json"))
    assert len(recordings) == 1  # the submit; the sign-in has no body
    for recording in recordings:
        assert harness.recording_file_problems(recording, FAKE_IDS, ()) == []
        assert "host" not in json.loads(recording.read_text())["_provenance"]["request"]
    # Named by the submit's path: no statement id is in a path any more.
    assert [r.name for r in recordings] == ["002_post_sql_statements.json"]
    recorded_root = path.parent / "recordings"
    assert harness.recorded_databricks_problems(recorded_root, FAKE_IDS, ()) == []
    assert dbx_fake.unexpected_requests() == []
    # An analysis statement's submit is recorded with its own wait.
    world = World(dbx_fake.happy())
    harness.record_databricks(world.adapter, recorder, lambda: "dbx_mean_parity")
    world.adapter.run_query(
        BuiltQuery(kind="preview", dialect="databricks", sql="SELECT 1 AS v"),
        world.deadline(),
    )
    last = [x for x in recorder.exchanges if x["request"]["path"] == STATEMENTS_PATH]
    assert last[-1]["request"]["wait_timeout"] == "20s"
    assert last[-1]["request"]["on_wait_timeout"] == "CANCEL"
    assert recorder.document()["exchange_problems"] == []
    assert dbx_fake.unexpected_requests() == []


def test_the_recorded_databricks_client_reaches_its_workspace_and_no_other(tmp_path):
    dbx_fake.reset()
    world = World(dbx_fake.happy())
    recorder = _dbx_recorder(tmp_path)
    assert harness.record_databricks(world.adapter, recorder, lambda: None) is (
        world.adapter
    )
    client = world.adapter._client(world.deadline())
    assert isinstance(client, harness.RecordingClient)
    assert isinstance(client._inner.transport, GuardedTransport)
    form = b"grant_type=client_credentials"
    with client:
        answer = client.request(
            "POST", f"https://{dbx_fake.HOST}{TOKEN_PATH}", content=form
        )
        assert answer.status_code == 200
        assert len(world.fake.requests) == 1
        with pytest.raises(WarehouseError) as refused:
            client.request(
                "POST", f"https://{dbx_fake.OTHER_HOST}{TOKEN_PATH}", content=form
            )
    assert refused.value.code is WarehouseErrorCode.DESTINATION_NOT_ALLOWED
    assert len(world.fake.requests) == 1  # nothing was sent to the other host
    assert dbx_fake.unexpected_requests() == []
    with pytest.raises(ValueError):
        harness.record_databricks(world.adapter, recorder, lambda: None)
    for other in (object(), None, SimpleNamespace(_client=lambda deadline: None)):
        with pytest.raises(TypeError):
            harness.record_databricks(other, recorder, lambda: None)
    assert "_client" not in vars(World(dbx_fake.happy()).adapter)  # one instance only


def _dbx_config(**changes) -> harness.DatabricksLiveConfig:
    values = {
        "host": dbx_fake.HOST,
        "warehouse_id": dbx_fake.WAREHOUSE_ID,
        "client_id": dbx_fake.CLIENT_ID,
        "client_secret": dbx_fake.CLIENT_SECRET,
        "catalog": "live",
        "schema": "live_check",
        "query_timeout_seconds": 60,
        "warehouse_timeout_seconds": 300,
    }
    values.update(changes)
    return harness.DatabricksLiveConfig(**values)


def test_the_live_databricks_client_is_built_from_its_stored_form(monkeypatch):
    specs = []
    real = warehouse_clients.build_client

    def watched(spec):
        specs.append(spec)
        return real(spec)

    monkeypatch.setattr(warehouse_clients, "build_client", watched)
    config = _dbx_config()
    client = harness.databricks_client(config)
    assert len(specs) == 1
    spec = specs[0]
    assert spec.warehouse_type == "databricks"
    assert dict(spec.parameters) == {
        "workspace_host": dbx_fake.HOST,
        "warehouse_id": dbx_fake.WAREHOUSE_ID,
        "client_id": dbx_fake.CLIENT_ID,
    }
    assert spec.query_timeout_seconds == 60
    assert spec.max_bytes_per_query is None
    stored = DatabricksSecret.from_blob(spec.credential)
    assert (stored.host, stored.client_id, stored.client_secret) == (
        config.host,
        config.client_id,
        config.client_secret,
    )
    assert isinstance(client.adapter, DatabricksAdapter)
    assert client.warehouse_type == "databricks"
    other_id = secrets.token_hex(8)
    other_secret = "wrong-" + secrets.token_hex(16)
    for changes in (
        {"warehouse_id": other_id},
        {"client_secret": other_secret},
        {"query_timeout_seconds": harness.DBX_TAMPER_TIMEOUT_SECONDS},
    ):
        harness.databricks_client(config, **changes)
        changed = specs[-1]
        assert changed.parameters["warehouse_id"] == changes.get(
            "warehouse_id", dbx_fake.WAREHOUSE_ID
        )
        assert DatabricksSecret.from_blob(changed.credential).client_secret == (
            changes.get("client_secret", dbx_fake.CLIENT_SECRET)
        )
        assert changed.query_timeout_seconds == changes.get("query_timeout_seconds", 60)
        assert changed.parameters["workspace_host"] == dbx_fake.HOST
        assert changed.parameters["client_id"] == dbx_fake.CLIENT_ID
    assert len(specs) == 4


def test_a_databricks_run_without_one_expected_check_fails(tmp_path):
    recorder = _dbx_recorder(tmp_path)
    left_out = "dbx_missing_grant"
    for check in harness.EXPECTED_CHECKS["databricks"]:
        if check != left_out:
            recorder.outcome(check, "passed")
    assert len(recorder.outcomes) == 18
    document = recorder.document()
    assert document["outcome"] == "failed"
    assert document["expected_checks_not_run"] == [left_out]
    assert document["not_verified_rows"]["databricks_codes"]["settled_by_this_run"] is (
        False
    )
    recorder.outcome(left_out, "passed")
    document = recorder.document()
    assert document["outcome"] == "passed"
    assert document["expected_checks_not_run"] == []
    rows = [
        row
        for row in document["not_verified_rows"].values()
        if row["warehouse"] == "databricks"
    ]
    assert len(rows) == 8 and all(row["settled_by_this_run"] for row in rows)
    assert document["spend_caps"] == harness.spend_caps("databricks")


def _a_jwt_shape() -> str:
    return ".".join(
        "eyJ" + secrets.token_urlsafe(12) if i < 2 else secrets.token_urlsafe(12)
        for i in range(3)
    )


def test_what_a_committed_databricks_recording_may_not_hold():
    """Each rule, planted with a value made here; the description names the
    rule, never the value."""
    sixteen_digits = str(10**15 + secrets.randbelow(9 * 10**15))
    planted = {
        "a UUID other than an allowed id": [
            str(uuid.uuid4()),
            str(uuid.uuid4()).replace("-", "_"),
        ],
        "16 or more hex digits other than an allowed id": [
            secrets.token_hex(16),
            "f" + secrets.token_hex(8)[1:],
            sixteen_digits,
        ],
        "a databricks.com name": ["DATABRICKS.COM"],
        "a workspace label (dbc-)": [
            "DBC-" + secrets.token_hex(2),
            dbx_fake.HOST.split(".", 1)[0],
        ],
        "an @ (an e-mail address or a user)": ["a@b"],
        "a URL (://)": ["https://x"],
        "a signed token (JWT)": [_a_jwt_shape()],
    }
    for description, values in planted.items():
        for value in values:
            problems = harness.recording_problems(f'{{"v": "{value}"}}', FAKE_IDS)
            assert description in problems, (description, problems)
            assert value not in " ".join(problems)
    for accepted in (
        *FAKE_IDS,
        dbx_fake.CLIENT_ID.upper(),
        dbx_fake.WAREHOUSE_ID.upper(),
        "0.30000000000000004",
        "-2.5000000000000004e-07",
        "1.2345678901234567E8",
        "1e+16",
        "1796920548538",
        harness.new_run_id("databricks"),
        "/api/2.0/sql/statements/" + dbx_fake.STATEMENT_ID + "/cancel",
        "002_post_" + dbx_fake.STATEMENT_ID.replace("-", "_") + "_cancel.json",
    ):
        assert harness.recording_problems(f'{{"v": "{accepted}"}}', FAKE_IDS) == [], (
            accepted
        )
    # An allowed id inside a longer run is not that id.
    for joined in (
        "x" + dbx_fake.STATEMENT_ID,
        dbx_fake.STATEMENT_ID + "-x",
        dbx_fake.WAREHOUSE_ID + "ab",
        dbx_fake.STATEMENT_ID.replace("-", "_") + "9",
    ):
        assert harness.recording_problems(joined, FAKE_IDS) != []


# -- a Databricks run fails on any exchange but a sign-in and a waited submit ---------


def _exchange(method, path, check="dbx_mean_parity", **wait) -> dict:
    request = {"method": method, "host": dbx_fake.HOST, "path": path, **wait}
    return {"check": check, "request": request, "status": 200, "label": "x"}


def _waited(wait="20s", on_wait="CANCEL") -> dict:
    return _exchange(
        "POST", STATEMENTS_PATH, wait_timeout=wait, on_wait_timeout=on_wait
    )


_CLEAN_EXCHANGES = (
    _exchange("POST", TOKEN_PATH),
    _waited("20s"),
    _waited("5s"),
    _waited("10s"),
    _exchange("POST", TOKEN_PATH, check="dbx_create_refused"),
)


def _all_passed(recorder: harness.EvidenceRecorder) -> harness.EvidenceRecorder:
    for check in harness.EXPECTED_CHECKS[recorder.target]:
        recorder.outcome(check, "passed")
    return recorder


def test_a_databricks_run_of_sign_ins_and_waited_submits_passes(tmp_path):
    recorder = _all_passed(_dbx_recorder(tmp_path))
    for exchange in _CLEAN_EXCHANGES:
        recorder.add_exchange(exchange)
    document = recorder.document()
    assert document["exchange_problems"] == []
    assert document["outcome"] == "passed"


_STATEMENT = f"{STATEMENTS_PATH}/{dbx_fake.STATEMENT_ID}"


@pytest.mark.parametrize(
    "planted",
    [
        pytest.param(_exchange("GET", _STATEMENT), id="status-read"),
        pytest.param(_exchange("POST", _STATEMENT + "/cancel"), id="cancel"),
        pytest.param(
            _exchange(
                "POST",
                STATEMENTS_PATH + "/x",
                wait_timeout="20s",
                on_wait_timeout="CANCEL",
            ),
            id="statements-x",
        ),
        pytest.param(_waited("0s", "CONTINUE"), id="0s-continue"),
        pytest.param(_waited("20s", "CONTINUE"), id="continue"),
        pytest.param(_waited("4s"), id="4s"),
        pytest.param(_waited("21s"), id="21s"),
        pytest.param(_waited("20"), id="no-unit"),
        pytest.param(_exchange("POST", STATEMENTS_PATH), id="no-wait"),
        pytest.param(_exchange("GET", TOKEN_PATH), id="get-to-the-token-path"),
        pytest.param({"check": None, "status": 200}, id="no-request"),
    ],
)
def test_a_databricks_run_with_any_other_exchange_fails(tmp_path, planted):
    recorder = _all_passed(_dbx_recorder(tmp_path))
    for exchange in (*_CLEAN_EXCHANGES[:2], planted, *_CLEAN_EXCHANGES[2:]):
        recorder.add_exchange(exchange)
    document = recorder.document()
    (problem,) = document["exchange_problems"]
    assert problem.startswith("exchange 3 ("), problem
    assert document["outcome"] == "failed"


def test_another_targets_exchanges_are_not_held_to_the_databricks_list(tmp_path):
    recorder = harness.EvidenceRecorder(
        target="bigquery", run_id=harness.new_run_id("bigquery"), root=tmp_path
    )
    _all_passed(recorder)
    recorder.add_exchange(_exchange("GET", _STATEMENT, check="bq_sign_in"))
    document = recorder.document()
    assert document["exchange_problems"] == []
    assert document["outcome"] == "passed"


# -- the Databricks live checks, driven against the fake -------------------------------


class _LiveDatabricks:
    """Runs a Databricks live check against the fake, recorded as the live run
    records.  ``_recorded_client`` (replaced on the live module) builds a
    fake client only after checking the one change it was asked for."""

    def __init__(self, live, tmp_path: Path, monkeypatch) -> None:
        self.live = live
        self.recorder = _dbx_recorder(tmp_path)
        self.check = harness.CurrentCheck()
        self.worlds: list = []
        self.refused: list = []
        self._allowed = None
        self._client_routes: dict = {}
        monkeypatch.setattr(live, "_recorded_client", self._recorded_client)

    def _world(self, routes: dict, **changes) -> World:
        world = World(dbx_fake.happy(**routes), connection=dbx_connection(**changes))
        harness.record_databricks(world.adapter, self.recorder, self.check)
        self.worlds.append(world)
        return world

    def session(self, **routes):
        world = self._world(routes)
        config = _dbx_config()
        return self.live.DatabricksSession(
            config=config,
            recorder=self.recorder,
            check=self.check,
            client=SimpleNamespace(adapter=world.adapter),
            exposures=(config.catalog, config.schema, harness.EXPOSURES_TABLE),
            events=(config.catalog, config.schema, harness.EVENTS_TABLE),
            columns={},
        )

    def allow_client(self, allowed, **routes) -> None:
        """``_recorded_client`` may be asked once, for a change ``allowed`` accepts."""
        self._allowed = allowed
        self._client_routes = routes

    def _recorded_client(self, dbx, **changes):
        if self._allowed is None or not self._allowed(changes):
            self.refused.append(changes)
            raise RealWorkspaceRefused(f"_recorded_client was asked for {changes}")
        self._allowed = None
        return SimpleNamespace(
            adapter=self._world(self._client_routes, **changes).adapter
        )

    def run(self, check: str, dbx) -> None:
        self.check.name = check
        getattr(self.live, f"test_{check}")(dbx, self.recorder)

    def submits(self) -> list:
        return [
            x["request"]
            for x in self.recorder.exchanges
            if x["request"]["path"] == STATEMENTS_PATH
        ]


class RealWorkspaceRefused(Exception):
    """Raised where a live check would reach a real workspace, or build a
    client it was not expected to.  Not an AssertionError, so no check's own
    ``pytest.raises`` can take it."""


@pytest.fixture
def live_dbx(monkeypatch, tmp_path):
    """Every way to a real workspace is shut: the system resolver and
    ``harness.databricks_client`` raise, neither may have been reached, and
    every recorded exchange must have been answered by the fake."""
    from modules.backend.app.warehouse import egress
    from modules.backend.tests.live_warehouse import test_databricks_live as live

    reached: list = []

    def no_lookup(host, port):
        reached.append("a name lookup")
        raise RealWorkspaceRefused("a real name lookup")

    def no_real_client(*args, **kwargs):
        reached.append("harness.databricks_client")
        raise RealWorkspaceRefused("harness.databricks_client builds a real adapter")

    monkeypatch.setattr(egress, "system_resolver", no_lookup)
    monkeypatch.setattr(harness, "databricks_client", no_real_client)
    dbx_fake.reset()
    runner = _LiveDatabricks(live, tmp_path, monkeypatch)
    yield runner
    assert reached == []
    assert runner.refused == []
    answered = sum(len(world.fake.requests) for world in runner.worlds)
    assert answered == len(runner.recorder.exchanges)
    assert dbx_fake.unexpected_requests() == []


_GRANT_REFUSED = dbx_fake.failed("42501", "PERMISSION_DENIED")
_NO_SUCH_TABLE = dbx_fake.failed("42P01", "TABLE_OR_VIEW_NOT_FOUND")
#: The sign-in, then the create check's token request for every API, refused.
_TOKENS = [dbx_fake.token(), dbx_fake.token_refused(400, "invalid_scope")]


@pytest.mark.regression
@pytest.mark.parametrize(
    ("check", "submits", "refused_at"),
    [
        ("dbx_missing_grant", [_GRANT_REFUSED], None),
        ("dbx_missing_grant", [dbx_fake.api_error(403, "PERMISSION_DENIED")], 403),
        ("dbx_missing_grant", [dbx_fake.api_error(404, "NOT_FOUND")], 404),
        ("dbx_missing_grant", [dbx_fake.api_error(400, "BAD_REQUEST")], 400),
        ("dbx_missing_table", [_NO_SUCH_TABLE], None),
        ("dbx_missing_table", [dbx_fake.api_error(403, "PERMISSION_DENIED")], 403),
        ("dbx_missing_table", [dbx_fake.api_error(404, "NOT_FOUND")], 404),
        ("dbx_missing_table", [dbx_fake.api_error(400, "BAD_REQUEST")], 400),
        ("dbx_create_refused", [_GRANT_REFUSED, _NO_SUCH_TABLE], None),
        (
            "dbx_create_refused",
            [dbx_fake.api_error(403, "PERMISSION_DENIED"), _NO_SUCH_TABLE],
            403,
        ),
        (
            "dbx_create_refused",
            [dbx_fake.api_error(400, "BAD_REQUEST"), _NO_SUCH_TABLE],
            400,
        ),
        (
            "dbx_create_refused",
            [_GRANT_REFUSED, dbx_fake.api_error(404, "NOT_FOUND")],
            404,
        ),
    ],
)
def test_a_statement_refusal_must_come_in_the_statements_own_answer(
    live_dbx, check, submits, refused_at
):
    """A read without a grant, a missing table and a CREATE are refused by the
    statement, never by the submit's HTTP status, which a scope or a
    malformed body would also give."""
    dbx = live_dbx.session(token=_TOKENS, submit=submits)
    if refused_at is None:
        live_dbx.run(check, dbx)
        assert live_dbx.recorder.checks[check]
        return
    with pytest.raises(AssertionError) as failed:
        live_dbx.run(check, dbx)
    assert f"answered HTTP {refused_at}, not refused by the warehouse" in str(
        failed.value
    )
    if check == "dbx_create_refused" and submits[0][0] != 200:
        assert "CREATE was refused at the submit" in str(failed.value)


def _another_warehouse_id(changes: dict) -> bool:
    asked = changes.get("warehouse_id")
    return (
        set(changes) == {"warehouse_id"}
        and isinstance(asked, str)
        and re.fullmatch(r"[0-9a-f]{16}", asked) is not None
        and asked != dbx_fake.WAREHOUSE_ID
    )


@pytest.mark.parametrize(
    ("submit", "passes"),
    [
        (dbx_fake.api_error(400, "INVALID_PARAMETER_VALUE"), True),
        (dbx_fake.api_error(403, "PERMISSION_DENIED"), True),
        (dbx_fake.api_error(404, "RESOURCE_DOES_NOT_EXIST"), True),
        (_GRANT_REFUSED, True),
        (dbx_fake.api_error(429, "TOO_MANY_REQUESTS"), False),
        (dbx_fake.api_error(500, "INTERNAL_ERROR"), False),
        (dbx_fake.api_error(503, "TEMPORARILY_UNAVAILABLE"), False),
        (dbx_fake.offset(), False),
    ],
)
def test_a_wrong_warehouse_id_is_refused_by_the_submit_or_the_statement(
    live_dbx, submit, passes
):
    """Either source is the warehouse refusing; busy, failed or run is not."""
    dbx = live_dbx.session()
    live_dbx.allow_client(_another_warehouse_id, submit=[submit])
    if passes:
        live_dbx.run("dbx_wrong_warehouse_id", dbx)
    else:
        with pytest.raises(AssertionError):
            live_dbx.run("dbx_wrong_warehouse_id", dbx)
    problems = live_dbx.recorder.checks["dbx_wrong_warehouse_id"]["problems"]
    assert (problems == []) is passes, problems
    assert [r["wait_timeout"] for r in live_dbx.submits()] == ["20s"]


@pytest.mark.parametrize(
    ("submit", "passes"),
    [
        ((200, dbx_fake.statement("CANCELED")), True),
        (dbx_fake.succeeded(["n"], [["1"]]), False),
        (dbx_fake.failed("57KD0", "TIMEOUT"), False),
        (dbx_fake.pending("RUNNING"), False),
    ],
)
def test_the_time_limit_check_wants_the_servers_cancel_in_the_submits_answer(
    live_dbx, submit, passes
):
    dbx = live_dbx.session()
    live_dbx.allow_client(
        lambda changes: (
            changes == {"query_timeout_seconds": harness.DBX_TAMPER_TIMEOUT_SECONDS}
        ),
        submit=[submit],
    )
    if passes:
        live_dbx.run("dbx_time_limit_server_cancel", dbx)
    else:
        with pytest.raises(AssertionError):
            live_dbx.run("dbx_time_limit_server_cancel", dbx)
    (request,) = live_dbx.submits()
    assert (request["wait_timeout"], request["on_wait_timeout"]) == ("10s", "CANCEL")
    assert live_dbx.recorder.document()["exchange_problems"] == []


_ONE = dbx_fake.succeeded(["1"], [["1"]])
_STOPPED = (200, dbx_fake.statement("CANCELED"))


@pytest.mark.parametrize(
    ("submits", "fails_with"),
    [
        pytest.param([_ONE, _STOPPED], None, id="answered-then-cancelled"),
        pytest.param(
            [dbx_fake.api_error(403, "PERMISSION_DENIED")], "SCOPE_STOP", id="403"
        ),
        pytest.param([_STOPPED], "NOT_READY", id="select-1-cancelled"),
        pytest.param(
            [dbx_fake.succeeded(["1"], [["2"]]), _STOPPED], "NOT_READY", id="wrong-row"
        ),
        pytest.param([_ONE, _ONE], "SUCCEEDED", id="long-statement-not-cancelled"),
    ],
)
def test_the_scope_check_tells_a_scope_stop_from_a_slow_warehouse(
    live_dbx, submits, fails_with
):
    dbx = live_dbx.session(submit=submits)
    if fails_with is None:
        live_dbx.run("dbx_scope_wait_and_server_cancel", dbx)
        waits = [(r["wait_timeout"], r["on_wait_timeout"]) for r in live_dbx.submits()]
        assert waits == [("20s", "CANCEL"), ("5s", "CANCEL")]
        return
    with pytest.raises(AssertionError) as failed:
        live_dbx.run("dbx_scope_wait_and_server_cancel", dbx)
    message = str(failed.value)
    expected = getattr(live_dbx.live, fails_with, fails_with)
    assert expected in message
    if fails_with != "SCOPE_STOP":
        assert live_dbx.live.SCOPE_STOP not in message


#: What both cancel checks send, byte for byte.
_LONG_STATEMENT = (
    "SELECT COUNT(*) AS n FROM range(0, 1000000) AS a "
    "CROSS JOIN range(0, 1000000) AS b WHERE pmod(a.id + b.id, 7) = 3"
)


def _submitted_statements(live_dbx, wait: str) -> list:
    """The ``statement`` of every submit the fake answered with this wait."""
    return [
        body["statement"]
        for world in live_dbx.worlds
        for body in (request.json() for request in world.of_kind("submit"))
        if body.get("wait_timeout") == wait
    ]


@pytest.mark.regression
def test_both_cancel_checks_send_a_statement_with_a_predicate_over_both_sides(
    live_dbx,
):
    """The scope check's 5 s submit and the time-limit check's 10 s submit
    carry one read-only SELECT whose WHERE names both sides of its cross join.
    A COUNT over a cross join alone came back SUCCEEDED inside both waits on a
    real warehouse, so neither check saw the server cancel anything."""
    dbx = live_dbx.session(submit=[_ONE, _STOPPED])
    live_dbx.run("dbx_scope_wait_and_server_cancel", dbx)
    live_dbx.allow_client(
        lambda changes: (
            changes == {"query_timeout_seconds": harness.DBX_TAMPER_TIMEOUT_SECONDS}
        ),
        submit=[_STOPPED],
    )
    live_dbx.run("dbx_time_limit_server_cancel", dbx)
    for wait in ("5s", "10s"):
        statements = _submitted_statements(live_dbx, wait)
        assert len(statements) == 1, (wait, statements)
        (statement,) = statements
        trees = sqlglot.parse(statement, read="databricks")
        assert len(trees) == 1 and isinstance(trees[0], exp.Select), statement
        (root,) = trees
        changing = [n.sql() for n in root.find_all(exp.DML, exp.DDL, exp.Command)]
        assert changing == [], changing
        sources = {root.find(exp.From).this.alias_or_name} | {
            join.this.alias_or_name for join in root.args.get("joins") or []
        }
        where = root.args.get("where")
        columns = [] if where is None else where.find_all(exp.Column)
        named = {column.table for column in columns}
        assert len(named & sources) >= 2, f"{wait}: no predicate over both sides"
        assert statement == _LONG_STATEMENT, wait


@pytest.mark.parametrize(
    "cold",
    [(200, dbx_fake.statement("CANCELED")), dbx_fake.pending("PENDING")],
    ids=["cancelled", "pending"],
)
def test_the_cold_start_fallback_statement_gets_the_full_wait(live_dbx, cold):
    """Driven with the live check's own deadline, on the real clock."""
    dbx = live_dbx.session(submit=[cold, dbx_fake.succeeded(["v"], [["1"]])])
    live_dbx.run("dbx_cold_start", dbx)
    recorded = live_dbx.recorder.checks["dbx_cold_start"]
    assert recorded["fallback"]["rows"] == [{"v": "1"}]
    warehouse_test, fallback = live_dbx.submits()
    assert warehouse_test["wait_timeout"] == "20s"
    assert fallback["wait_timeout"] == "20s"
    assert fallback["on_wait_timeout"] == "CANCEL"


@pytest.mark.regression
def test_the_engine_facts_read_a_failed_answers_sql_state_from_its_status(tmp_path):
    """A FAILED answer carries its SQL state at ``status.sql_state``, and
    ``status.error`` holds only the API code and a message.  The answer is
    written out here in that shape, not built by the fake."""
    from modules.backend.tests.live_warehouse import test_databricks_live as live

    recorder = _dbx_recorder(tmp_path)
    recorder.add_exchange(
        {
            "check": "dbx_missing_grant",
            "request": {
                "method": "POST",
                "host": dbx_fake.HOST,
                "path": STATEMENTS_PATH,
                "wait_timeout": "20s",
                "on_wait_timeout": "CANCEL",
            },
            "status": 200,
            "label": "x",
            "body": {
                "statement_id": dbx_fake.STATEMENT_ID,
                "status": {
                    "state": "FAILED",
                    "sql_state": "42501",
                    "error": {"error_code": "BAD_REQUEST", "message": "refused"},
                },
            },
        }
    )
    facts = live._failed_answers(recorder)
    assert facts["failed"] == 1
    assert facts["with_sql_state"] == 1, facts
    (answer,) = facts["answers"]
    assert answer["sql_state"] == "42501"
    assert answer["error_has_sql_state"] is False
    assert answer["error_code"] == "BAD_REQUEST"
