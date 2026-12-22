"""The founder-run real-account check: configuration, spend caps, evidence.

The tests beside this module (``test_bigquery_live.py``,
``test_databricks_live.py``, ``test_redshift_live.py``,
``test_snowflake_live.py``) call the real connector adapters and the runner
against a real BigQuery project, Databricks SQL warehouse (a workspace
hosted on AWS), Amazon Redshift (a Serverless workgroup and a provisioned
cluster) or Snowflake account.  They are run by hand, never by CI::

    pytest -m warehouse_live modules/backend/tests/live_warehouse/

``modules/backend/tests/unit/warehouse/test_live_check_harness.py``, which CI
runs, exercises what here needs no network -- configuration, caps, the
evidence writer, the recording wrapper, the fixture data and the comparisons
-- but not ``git_state`` or ``package_versions``, which only fill in the
evidence.

Credentials
-----------
Read only from environment variables and from a key file whose path an
environment variable names (:func:`load_config`).  Nothing is read from the
repository and nothing is written back to it.  A missing variable stops the
session before any test runs, naming every variable that is missing.  The
Databricks check also does not start while any ``DATABRICKS_*`` variable is
set, or while its client secret file can be read by anyone but its owner.

Spend caps
----------
* **BigQuery**: every query is dry-run first (the adapter does this), each
  query is capped at the connection's ``maximumBytesBilled``
  (:data:`BQ_DEFAULT_MAX_BYTES`, at most :data:`BQ_HARD_MAX_BYTES`), and the
  whole session at :data:`BQ_SESSION_BUDGET_BYTES` of dry-run estimates
  (:class:`ByteBudget`).
* **Snowflake**: the warehouse must be under a resource monitor, which the
  check reads with ``SHOW WAREHOUSES`` before anything runs on it, and every
  statement is cancelled by Snowflake at :data:`SF_DEFAULT_TIMEOUT_SECONDS`
  (at most :data:`SF_HARD_MAX_TIMEOUT_SECONDS`).
* **Amazon Redshift**: the session does not start unless
  ``WAREHOUSE_LIVE_RS_USAGE_LIMIT`` names the usage limits set on the
  workgroup and the cluster; the check reads them back from AWS before
  anything runs, and every statement is stopped at
  :data:`RS_DEFAULT_TIMEOUT_SECONDS` (at most :data:`RS_HARD_MAX_TIMEOUT_SECONDS`).
* **Databricks**: the check's scope cannot read a SQL warehouse's settings, so
  its size, auto-stop and ``STATEMENT_TIMEOUT`` are read by hand before the
  first statement, and the session does not start unless
  ``WAREHOUSE_LIVE_DBX_WAREHOUSE_TIMEOUT_SECONDS`` declares that timeout
  (:data:`DBX_MIN_WAREHOUSE_TIMEOUT_SECONDS` to
  :data:`DBX_MAX_WAREHOUSE_TIMEOUT_SECONDS` seconds).  A statement's limit is
  :data:`DBX_DEFAULT_TIMEOUT_SECONDS` (at most
  :data:`DBX_HARD_MAX_TIMEOUT_SECONDS`), and the server is asked to wait at
  most 20 s of it and cancel the statement there; the warehouse's own timeout
  is there for a statement the server's wait did not end.  The evidence fails
  on any recorded Databricks exchange but a sign-in and a waited submit
  (:func:`databricks_exchange_problems`).

Evidence
--------
:class:`EvidenceRecorder` collects what each check saw and writes one JSON
file (and the raw responses, as fixtures in the recorded-fixture format) to a
directory outside the repository.  Before anything is written, the whole
document is searched for every credential the session loaded and for the
shapes of a private key, a signed token and an access token; if any is found
nothing is written (:class:`EvidenceRefused`).  A Databricks recording names
no workspace host, and one committed to the repository must pass
:func:`recorded_databricks_problems`.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import platform
import re
import secrets
import stat
import sys
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
)
from urllib.parse import urlsplit

import numpy as np

from modules.backend.app.warehouse.egress import OutboundResponse
from modules.backend.tests.live_warehouse.selection import MARKER

#: Where this file lives; the evidence directory may not be under it.
REPO_ROOT = Path(__file__).resolve().parents[4]

EVIDENCE_SCHEMA = "experimently.warehouse_live_check/1"

# -- environment ------------------------------------------------------------------

ENV_TARGET = "WAREHOUSE_LIVE_TARGET"
ENV_EVIDENCE_DIR = "WAREHOUSE_LIVE_EVIDENCE_DIR"

ENV_BQ_KEY_FILE = "WAREHOUSE_LIVE_BQ_KEY_FILE"
ENV_BQ_PROJECT = "WAREHOUSE_LIVE_BQ_PROJECT"
ENV_BQ_DATASET = "WAREHOUSE_LIVE_BQ_DATASET"
ENV_BQ_LOCATION = "WAREHOUSE_LIVE_BQ_LOCATION"
ENV_BQ_MAX_BYTES = "WAREHOUSE_LIVE_BQ_MAX_BYTES"

ENV_SF_ACCOUNT = "WAREHOUSE_LIVE_SF_ACCOUNT"
ENV_SF_USER = "WAREHOUSE_LIVE_SF_USER"
ENV_SF_ROLE = "WAREHOUSE_LIVE_SF_ROLE"
ENV_SF_WAREHOUSE = "WAREHOUSE_LIVE_SF_WAREHOUSE"
ENV_SF_DATABASE = "WAREHOUSE_LIVE_SF_DATABASE"
ENV_SF_SCHEMA = "WAREHOUSE_LIVE_SF_SCHEMA"
ENV_SF_KEY_FILE = "WAREHOUSE_LIVE_SF_KEY_FILE"
ENV_SF_KEY_PASSPHRASE = "WAREHOUSE_LIVE_SF_KEY_PASSPHRASE"
ENV_SF_RESOURCE_MONITOR = "WAREHOUSE_LIVE_SF_RESOURCE_MONITOR"
ENV_SF_TIMEOUT = "WAREHOUSE_LIVE_SF_TIMEOUT_SECONDS"

ENV_RS_REGION = "WAREHOUSE_LIVE_RS_REGION"
ENV_RS_ROLE_ARN = "WAREHOUSE_LIVE_RS_ROLE_ARN"
ENV_RS_EXTERNAL_ID = "WAREHOUSE_LIVE_RS_EXTERNAL_ID"
ENV_RS_DATABASE = "WAREHOUSE_LIVE_RS_DATABASE"
ENV_RS_SCHEMA = "WAREHOUSE_LIVE_RS_SCHEMA"
ENV_RS_WORKGROUP = "WAREHOUSE_LIVE_RS_WORKGROUP"
ENV_RS_CLUSTER = "WAREHOUSE_LIVE_RS_CLUSTER"
ENV_RS_DB_USER = "WAREHOUSE_LIVE_RS_DB_USER"
#: The usage limits set on the workgroup and the cluster, comma-separated ids.
ENV_RS_USAGE_LIMIT = "WAREHOUSE_LIVE_RS_USAGE_LIMIT"
ENV_RS_TIMEOUT = "WAREHOUSE_LIVE_RS_TIMEOUT_SECONDS"
#: The identity the deployment would have (the role is assumed from it).  The
#: test session replaces every AWS_* credential with a dummy, so it is read
#: from these and nowhere else.
ENV_RS_ACCESS_KEY_ID = "WAREHOUSE_LIVE_RS_AWS_ACCESS_KEY_ID"
ENV_RS_SECRET_ACCESS_KEY = "WAREHOUSE_LIVE_RS_AWS_SECRET_ACCESS_KEY"
ENV_RS_SESSION_TOKEN = "WAREHOUSE_LIVE_RS_AWS_SESSION_TOKEN"

ENV_DBX_HOST = "WAREHOUSE_LIVE_DBX_HOST"
ENV_DBX_WAREHOUSE_ID = "WAREHOUSE_LIVE_DBX_WAREHOUSE_ID"
ENV_DBX_CLIENT_ID = "WAREHOUSE_LIVE_DBX_CLIENT_ID"
#: A file holding the service principal's OAuth secret, readable by its owner only.
ENV_DBX_SECRET_FILE = "WAREHOUSE_LIVE_DBX_SECRET_FILE"
ENV_DBX_CATALOG = "WAREHOUSE_LIVE_DBX_CATALOG"
ENV_DBX_SCHEMA = "WAREHOUSE_LIVE_DBX_SCHEMA"
#: The SQL warehouse's own STATEMENT_TIMEOUT, in seconds, as read by hand.
ENV_DBX_WAREHOUSE_TIMEOUT = "WAREHOUSE_LIVE_DBX_WAREHOUSE_TIMEOUT_SECONDS"
ENV_DBX_TIMEOUT = "WAREHOUSE_LIVE_DBX_TIMEOUT_SECONDS"
#: No variable whose name starts with this may be set when the Databricks
#: check starts; its value is never read.
DBX_REFUSED_VARIABLE_PREFIX = "DATABRICKS_"

TARGETS = ("bigquery", "snowflake", "redshift", "databricks")
#: Each target's check names start with its prefix; a live test is
#: ``test_<prefix><check>``.
CHECK_PREFIXES: Dict[str, str] = {
    "bigquery": "bq_",
    "snowflake": "sf_",
    "redshift": "rs_",
    "databricks": "dbx_",
}

BQ_REQUIRED = (ENV_BQ_KEY_FILE, ENV_BQ_PROJECT, ENV_BQ_DATASET)
SF_REQUIRED = (
    ENV_SF_ACCOUNT,
    ENV_SF_USER,
    ENV_SF_ROLE,
    ENV_SF_WAREHOUSE,
    ENV_SF_DATABASE,
    ENV_SF_SCHEMA,
    ENV_SF_KEY_FILE,
    ENV_SF_RESOURCE_MONITOR,
)
RS_REQUIRED = (
    ENV_RS_REGION,
    ENV_RS_ROLE_ARN,
    ENV_RS_EXTERNAL_ID,
    ENV_RS_DATABASE,
    ENV_RS_SCHEMA,
    ENV_RS_WORKGROUP,
    ENV_RS_CLUSTER,
    ENV_RS_DB_USER,
    ENV_RS_USAGE_LIMIT,
    ENV_RS_ACCESS_KEY_ID,
    ENV_RS_SECRET_ACCESS_KEY,
)
DBX_REQUIRED = (
    ENV_DBX_HOST,
    ENV_DBX_WAREHOUSE_ID,
    ENV_DBX_CLIENT_ID,
    ENV_DBX_SECRET_FILE,
    ENV_DBX_CATALOG,
    ENV_DBX_SCHEMA,
    ENV_DBX_WAREHOUSE_TIMEOUT,
)
_REQUIRED = {
    "bigquery": BQ_REQUIRED,
    "snowflake": SF_REQUIRED,
    "redshift": RS_REQUIRED,
    "databricks": DBX_REQUIRED,
}

# -- spend caps -------------------------------------------------------------------

MIB = 1024 * 1024
#: The per-query byte cap when none is given.  The two fixture CSVs are 22.2 MB
#: and 23.5 MB (``write_fixture_csvs``); what BigQuery bills for reading the
#: loaded tables is not measured here -- the check records it.
BQ_DEFAULT_MAX_BYTES = 100 * MIB
#: No per-query cap above this is accepted.
BQ_HARD_MAX_BYTES = 1024 * MIB
#: The most the whole session's dry-run estimates may add up to.
BQ_SESSION_BUDGET_BYTES = 2048 * MIB
#: The cap the refusal checks run under (QA v1: 10 MB).
BQ_TAMPER_MAX_BYTES = 10 * MIB
#: A US public table expected to read far more than :data:`BQ_TAMPER_MAX_BYTES`
#: (not measured here: the check asserts it from the dry-run estimate first).
BQ_LARGE_PUBLIC_TABLE = "bigquery-public-data.usa_names.usa_1910_current"
BQ_LARGE_PUBLIC_SQL = f"SELECT COUNT(DISTINCT name) AS n FROM `{BQ_LARGE_PUBLIC_TABLE}`"

SF_DEFAULT_TIMEOUT_SECONDS = 60
SF_HARD_MAX_TIMEOUT_SECONDS = 120
#: The statement limit the time-limit check runs under (QA v1: 10 s).
SF_TAMPER_TIMEOUT_SECONDS = 10
SF_LONG_RUNNING_SQL = (
    "SELECT COUNT(*) AS n FROM TABLE(GENERATOR(ROWCOUNT => 1000000000000))"
)

RS_DEFAULT_TIMEOUT_SECONDS = 60
RS_HARD_MAX_TIMEOUT_SECONDS = 120
#: The statement limit the time-limit check runs under.
RS_TAMPER_TIMEOUT_SECONDS = 10

DBX_DEFAULT_TIMEOUT_SECONDS = 60
DBX_HARD_MAX_TIMEOUT_SECONDS = 120
#: The statement limit the time-limit check runs under.
DBX_TAMPER_TIMEOUT_SECONDS = 10
#: The warehouse's own STATEMENT_TIMEOUT must be declared within these: it is
#: what stops a statement the server's wait did not end.
DBX_MIN_WAREHOUSE_TIMEOUT_SECONDS = 120
DBX_MAX_WAREHOUSE_TIMEOUT_SECONDS = 600
#: What a SQL warehouse's settings are read by hand for, before the first
#: statement: the check's scope cannot read them.
DBX_READ_BY_HAND = ("size", "auto_stop", "statement_timeout")
#: The total for the cold-start check's one statement when the warehouse test
#: did not finish within its own wait: the server's 20 s wait, the connector's
#: 10 s margin and 5 s for a sign-in, so the statement gets the full wait.
DBX_COLD_START_FALLBACK_SECONDS = 35

#: Fixed names of the fixture tables the founder loads (Snowflake folds them to
#: upper case; the check resolves case through the table's own metadata).
EXPOSURES_TABLE = "exposures"
EVENTS_TABLE = "events"
EXPERIMENT_KEY = "live-check"
#: A table name no role in the check should be able to create.
PROBE_TABLE = "experimently_live_check_probe"
#: A Databricks table made beside the fixture tables with no grant to the
#: service principal: reading it must be refused.
DBX_UNGRANTED_TABLE = "live_check_ungranted"

#: The wire probe: 0.1 + 0.2 in binary64 must come back as exactly this.
WIRE_PROBE_TEXT = "0.30000000000000004"
WIRE_PROBE_VALUE = 0.1 + 0.2


class LiveConfigError(Exception):
    """The live check cannot start; the message says exactly what to set."""


@dataclass(frozen=True, repr=False)
class BigQueryLiveConfig:
    key_json: str
    key_file: str
    project: str
    dataset: str
    location: str
    max_bytes_per_query: int

    target = "bigquery"

    def __repr__(self) -> str:  # never the key
        return f"BigQueryLiveConfig(project={self.project!r}, dataset={self.dataset!r})"

    def public(self) -> Dict[str, Any]:
        """What the evidence records about the connection: nothing secret."""
        return {
            "billing_project": self.project,
            "dataset": self.dataset,
            "location": self.location,
            "max_bytes_per_query": self.max_bytes_per_query,
        }


@dataclass(frozen=True, repr=False)
class SnowflakeLiveConfig:
    account: str
    user: str
    role: str
    warehouse: str
    database: str
    schema: str
    key_pem: bytes
    key_file: str
    key_passphrase: Optional[str]
    resource_monitor: str
    query_timeout_seconds: int

    target = "snowflake"

    def __repr__(self) -> str:  # never the key
        return f"SnowflakeLiveConfig(account={self.account!r}, user={self.user!r})"

    def public(self) -> Dict[str, Any]:
        return {
            "account": self.account,
            "user": self.user,
            "role": self.role,
            "warehouse": self.warehouse,
            "database": self.database,
            "schema": self.schema,
            "resource_monitor": self.resource_monitor,
            "query_timeout_seconds": self.query_timeout_seconds,
        }


@dataclass(frozen=True, repr=False)
class RedshiftLiveConfig:
    region: str
    role_arn: str
    external_id: str
    database: str
    schema: str
    workgroup: str
    cluster: str
    db_user: str
    usage_limits: Tuple[str, ...]
    query_timeout_seconds: int
    access_key_id: str
    secret_access_key: str
    session_token: Optional[str]

    target = "redshift"

    def __repr__(self) -> str:  # never the keys
        return (
            f"RedshiftLiveConfig(region={self.region!r}, workgroup={self.workgroup!r})"
        )

    def public(self) -> Dict[str, Any]:
        """What the evidence records about the connection: nothing secret."""
        return {
            "region": self.region,
            "role_arn": self.role_arn,
            "database": self.database,
            "schema": self.schema,
            "workgroup": self.workgroup,
            "cluster": self.cluster,
            "db_user": self.db_user,
            "usage_limits": list(self.usage_limits),
            "query_timeout_seconds": self.query_timeout_seconds,
        }

    def platform_session(self) -> Any:
        """A boto3 session holding the identity the role is assumed from."""
        import boto3

        return boto3.session.Session(
            aws_access_key_id=self.access_key_id,
            aws_secret_access_key=self.secret_access_key,
            aws_session_token=self.session_token,
            region_name=self.region,
        )


@dataclass(frozen=True, repr=False)
class DatabricksLiveConfig:
    host: str
    warehouse_id: str
    client_id: str
    client_secret: str
    catalog: str
    schema: str
    query_timeout_seconds: int
    warehouse_timeout_seconds: int

    target = "databricks"

    def __repr__(self) -> str:  # never the secret
        return f"DatabricksLiveConfig(catalog={self.catalog!r}, schema={self.schema!r})"

    def public(self) -> Dict[str, Any]:
        """What the evidence records about the warehouse: nothing secret."""
        return {
            "workspace_host": self.host,
            "warehouse_id": self.warehouse_id,
            "client_id": self.client_id,
            "catalog": self.catalog,
            "schema": self.schema,
            "query_timeout_seconds": self.query_timeout_seconds,
            "warehouse_timeout_seconds": self.warehouse_timeout_seconds,
        }


LiveConfig = Any  # BigQuery-, Snowflake-, Redshift- or DatabricksLiveConfig


def _missing(environ: Mapping[str, str], names: Iterable[str]) -> List[str]:
    return [name for name in names if not (environ.get(name) or "").strip()]


def _read_key_file(name: str, path_text: str) -> bytes:
    path = Path(path_text).expanduser()
    if not path.is_file():
        raise LiveConfigError(f"{name} names {path}, which is not a file.")
    if is_inside(path, REPO_ROOT):
        raise LiveConfigError(
            f"{name} names a file inside the repository ({REPO_ROOT}). Keep the key "
            "outside it, so it cannot be committed."
        )
    data = path.read_bytes()
    if not data.strip():
        raise LiveConfigError(f"{name} names an empty file.")
    return data


def _int_setting(
    environ: Mapping[str, str], name: str, default: int, ceiling: int
) -> int:
    text = (environ.get(name) or "").strip()
    if not text:
        return default
    if not text.isdigit() or int(text) <= 0:
        raise LiveConfigError(f"{name} must be a positive whole number, got {text!r}.")
    value = int(text)
    if value > ceiling:
        raise LiveConfigError(
            f"{name}={value} is above this check's hard cap of {ceiling}. "
            "The cap is in the code on purpose; do not raise it for a check."
        )
    return value


def load_config(environ: Optional[Mapping[str, str]] = None) -> LiveConfig:
    """Read the target and its settings from the environment, or refuse clearly."""
    env = os.environ if environ is None else environ
    target = (env.get(ENV_TARGET) or "").strip().lower()
    if target not in TARGETS:
        raise LiveConfigError(
            f"Set {ENV_TARGET} to one of {', '.join(TARGETS)} (got "
            f"{target or 'nothing'}). The live check runs against one real "
            "warehouse at a time; see the runbook for the other variables."
        )
    if target == "databricks":
        _refuse_databricks_variables(env)
    required = _REQUIRED[target]
    missing = _missing(env, required)
    if missing:
        raise LiveConfigError(
            f"The {target} live check needs these environment variables, which "
            f"are not set: {', '.join(missing)}. No test has run."
        )
    if target == "bigquery":
        key_bytes = _read_key_file(ENV_BQ_KEY_FILE, env[ENV_BQ_KEY_FILE])
        try:
            key_json = key_bytes.decode("utf-8")
        except UnicodeDecodeError:
            raise LiveConfigError(
                f"{ENV_BQ_KEY_FILE} is not a UTF-8 JSON key file."
            ) from None
        return BigQueryLiveConfig(
            key_json=key_json,
            key_file=str(Path(env[ENV_BQ_KEY_FILE]).expanduser()),
            project=env[ENV_BQ_PROJECT].strip(),
            dataset=env[ENV_BQ_DATASET].strip(),
            location=(env.get(ENV_BQ_LOCATION) or "US").strip(),
            max_bytes_per_query=_int_setting(
                env, ENV_BQ_MAX_BYTES, BQ_DEFAULT_MAX_BYTES, BQ_HARD_MAX_BYTES
            ),
        )
    if target == "redshift":
        return _redshift_config(env)
    if target == "databricks":
        return _databricks_config(env)
    key_pem = _read_key_file(ENV_SF_KEY_FILE, env[ENV_SF_KEY_FILE])
    passphrase = env.get(ENV_SF_KEY_PASSPHRASE) or None
    return SnowflakeLiveConfig(
        account=env[ENV_SF_ACCOUNT].strip(),
        user=env[ENV_SF_USER].strip(),
        role=env[ENV_SF_ROLE].strip(),
        warehouse=env[ENV_SF_WAREHOUSE].strip(),
        database=env[ENV_SF_DATABASE].strip(),
        schema=env[ENV_SF_SCHEMA].strip(),
        key_pem=key_pem,
        key_file=str(Path(env[ENV_SF_KEY_FILE]).expanduser()),
        key_passphrase=passphrase,
        resource_monitor=env[ENV_SF_RESOURCE_MONITOR].strip(),
        query_timeout_seconds=_int_setting(
            env, ENV_SF_TIMEOUT, SF_DEFAULT_TIMEOUT_SECONDS, SF_HARD_MAX_TIMEOUT_SECONDS
        ),
    )


_USAGE_LIMIT_ID = re.compile(r"[A-Za-z0-9._:/-]{1,256}")


def _redshift_config(env: Mapping[str, str]) -> RedshiftLiveConfig:
    limits = tuple(
        part.strip() for part in env[ENV_RS_USAGE_LIMIT].split(",") if part.strip()
    )
    if not limits or not all(_USAGE_LIMIT_ID.fullmatch(limit) for limit in limits):
        raise LiveConfigError(
            f"{ENV_RS_USAGE_LIMIT} must name the usage limits set on the workgroup "
            "and the cluster (their ids, comma-separated), read back with the AWS "
            "CLI before the check starts. No test has run."
        )
    return RedshiftLiveConfig(
        region=env[ENV_RS_REGION].strip(),
        role_arn=env[ENV_RS_ROLE_ARN].strip(),
        external_id=env[ENV_RS_EXTERNAL_ID].strip(),
        database=env[ENV_RS_DATABASE].strip(),
        schema=env[ENV_RS_SCHEMA].strip(),
        workgroup=env[ENV_RS_WORKGROUP].strip(),
        cluster=env[ENV_RS_CLUSTER].strip(),
        db_user=env[ENV_RS_DB_USER].strip(),
        usage_limits=limits,
        query_timeout_seconds=_int_setting(
            env, ENV_RS_TIMEOUT, RS_DEFAULT_TIMEOUT_SECONDS, RS_HARD_MAX_TIMEOUT_SECONDS
        ),
        access_key_id=env[ENV_RS_ACCESS_KEY_ID].strip(),
        secret_access_key=env[ENV_RS_SECRET_ACCESS_KEY].strip(),
        session_token=(env.get(ENV_RS_SESSION_TOKEN) or "").strip() or None,
    )


_SECONDS_TEXT = re.compile(r"[0-9]{1,6}")


def _refuse_databricks_variables(env: Mapping[str, str]) -> None:
    """Refuse while any ``DATABRICKS_*`` variable is set: names only, never values."""
    names = sorted(
        str(name)
        for name in env
        if str(name).upper().startswith(DBX_REFUSED_VARIABLE_PREFIX)
    )
    if names:
        raise LiveConfigError(
            f"Unset {', '.join(names)} first: the Databricks check does not start "
            f"while any {DBX_REFUSED_VARIABLE_PREFIX}* variable is set. No test has run."
        )


def _databricks_config(env: Mapping[str, str]) -> DatabricksLiveConfig:
    """Each value checked with the connector's own rules; no message holds a value."""
    from modules.backend.app.core.warehouse_identifiers import (
        DATABRICKS,
        WarehouseQueryRefused,
        render_table,
    )
    from modules.backend.app.warehouse import databricks
    from modules.backend.app.warehouse.errors import WarehouseError

    host = env[ENV_DBX_HOST].strip()
    refused_host = False
    try:
        databricks.workspace_host(host)
    except WarehouseError:
        refused_host = True
    if refused_host:
        raise LiveConfigError(
            f"{ENV_DBX_HOST} is not a Databricks workspace host on AWS (one label, "
            "then .cloud.databricks.com, in lower case). No test has run."
        )
    warehouse_id = env[ENV_DBX_WAREHOUSE_ID].strip()
    if databricks.WAREHOUSE_ID.fullmatch(warehouse_id) is None:
        raise LiveConfigError(
            f"{ENV_DBX_WAREHOUSE_ID} is not a SQL warehouse id (16 lower-case hex "
            "digits). No test has run."
        )
    client_id = env[ENV_DBX_CLIENT_ID].strip()
    if databricks.CLIENT_ID.fullmatch(client_id) is None:
        raise LiveConfigError(
            f"{ENV_DBX_CLIENT_ID} is not a service principal's client id (a "
            "lower-case UUID). No test has run."
        )
    secret_bytes = _read_key_file(ENV_DBX_SECRET_FILE, env[ENV_DBX_SECRET_FILE])
    secret_path = Path(env[ENV_DBX_SECRET_FILE]).expanduser()
    if stat.S_IMODE(secret_path.stat().st_mode) & 0o077:
        raise LiveConfigError(
            f"{ENV_DBX_SECRET_FILE} names a file others can read: run chmod 600 on "
            "it. No test has run."
        )
    try:
        client_secret = secret_bytes.decode("utf-8").strip()
    except UnicodeDecodeError:
        client_secret = ""
    if databricks.CLIENT_SECRET.fullmatch(client_secret) is None:
        raise LiveConfigError(
            f"{ENV_DBX_SECRET_FILE} does not hold an OAuth secret (16 to 512 "
            "printable characters, no space). No test has run."
        )
    catalog = env[ENV_DBX_CATALOG].strip()
    schema = env[ENV_DBX_SCHEMA].strip()
    for name, parts, refusal in (
        (
            ENV_DBX_CATALOG,
            (catalog, "live_check", EXPOSURES_TABLE),
            "names a catalog the check may not read",
        ),
        (
            ENV_DBX_SCHEMA,
            (catalog, schema, EXPOSURES_TABLE),
            "is not a schema name the check can use",
        ),
    ):
        refused_name = False
        try:
            render_table(DATABRICKS, parts)
        except WarehouseQueryRefused:
            refused_name = True
        if refused_name:
            raise LiveConfigError(f"{name} {refusal}. No test has run.")
    declared = env[ENV_DBX_WAREHOUSE_TIMEOUT].strip()
    if not (
        _SECONDS_TEXT.fullmatch(declared)
        and DBX_MIN_WAREHOUSE_TIMEOUT_SECONDS
        <= int(declared)
        <= DBX_MAX_WAREHOUSE_TIMEOUT_SECONDS
    ):
        raise LiveConfigError(
            f"{ENV_DBX_WAREHOUSE_TIMEOUT} must be the SQL warehouse's own "
            "STATEMENT_TIMEOUT in seconds, read by hand: an integer from "
            f"{DBX_MIN_WAREHOUSE_TIMEOUT_SECONDS} to "
            f"{DBX_MAX_WAREHOUSE_TIMEOUT_SECONDS}. Set the warehouse's timeout "
            "within those first. No test has run."
        )
    return DatabricksLiveConfig(
        host=host,
        warehouse_id=warehouse_id,
        client_id=client_id,
        client_secret=client_secret,
        catalog=catalog,
        schema=schema,
        query_timeout_seconds=_int_setting(
            env,
            ENV_DBX_TIMEOUT,
            DBX_DEFAULT_TIMEOUT_SECONDS,
            DBX_HARD_MAX_TIMEOUT_SECONDS,
        ),
        warehouse_timeout_seconds=int(declared),
    )


def config_secrets(config: LiveConfig) -> List[str]:
    """Every secret string the session holds, for the evidence search."""
    found: List[str] = []
    if isinstance(config, BigQueryLiveConfig):
        found.append(config.key_json)
        try:
            data = json.loads(config.key_json)
        except ValueError:
            data = {}
        if isinstance(data, dict):
            for name in ("private_key", "private_key_id"):
                value = data.get(name)
                if isinstance(value, str) and value:
                    found.append(value)
    elif isinstance(config, SnowflakeLiveConfig):
        found.append(config.key_pem.decode("utf-8", errors="replace"))
        if config.key_passphrase:
            found.append(config.key_passphrase)
    elif isinstance(config, RedshiftLiveConfig):
        found.extend([config.access_key_id, config.secret_access_key])
        if config.session_token:
            found.append(config.session_token)
    elif isinstance(config, DatabricksLiveConfig):
        found.append(config.client_secret)
    return found


# -- where evidence goes ----------------------------------------------------------


def is_inside(path: Path, root: Path) -> bool:
    resolved = Path(path).expanduser().resolve()
    root = Path(root).resolve()
    return resolved == root or root in resolved.parents


def evidence_root(environ: Optional[Mapping[str, str]] = None) -> Path:
    """The evidence directory: outside the repository, always."""
    env = os.environ if environ is None else environ
    text = (env.get(ENV_EVIDENCE_DIR) or "").strip()
    root = (
        Path(text).expanduser()
        if text
        else Path.home() / "experimently-warehouse-evidence"
    )
    if is_inside(root, REPO_ROOT):
        raise LiveConfigError(
            f"{ENV_EVIDENCE_DIR} ({root}) is inside the repository. Evidence holds "
            "account identifiers; write it outside the checkout."
        )
    return root


def new_run_id(target: str, now: Optional[datetime] = None) -> str:
    """``wl-<target>-<UTC time>-<8 hex>``: what a real recording's provenance names."""
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    return f"wl-{target}-{stamp}-{secrets.token_hex(4)}"


# -- the search for secrets -------------------------------------------------------

#: Shapes no evidence may contain, whatever the session loaded.
SECRET_SHAPES: Tuple[Tuple[str, "re.Pattern[str]"], ...] = (
    ("a PEM private key", re.compile(r"PRIVATE KEY-----")),
    (
        "a signed token (JWT)",
        re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    ),
    ("a Google access token", re.compile(r"ya29\.[A-Za-z0-9._-]{8,}")),
    ("a bearer credential", re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]{8,}")),
    ("a service-account private key field", re.compile(r'"private_key"\s*:')),
)

#: Shorter fragments are not searched for: too many false alarms, and no
#: secret this check holds is that short.
MIN_SECRET_FRAGMENT = 16


def _forms(secret: str) -> List[str]:
    """A secret and the encoded forms it could appear in."""
    forms = [secret]
    raw = secret.encode("utf-8")
    forms.append(base64.b64encode(raw).decode("ascii"))
    forms.append(base64.urlsafe_b64encode(raw).decode("ascii").rstrip("="))
    forms.append(json.dumps(secret)[1:-1])  # as it appears inside a JSON string
    forms.append(repr(secret)[1:-1])
    # A PEM's body lines (and the whole body joined) stand on their own.
    lines = [
        line.strip()
        for line in secret.splitlines()
        if line.strip() and not line.startswith("-----")
    ]
    if len(lines) > 1:
        forms.append("".join(lines))
    forms.extend(lines)
    return [f for f in forms if len(f) >= MIN_SECRET_FRAGMENT]


def find_secrets(text: str, known: Sequence[str]) -> List[str]:
    """What in ``text`` looks like a credential: descriptions, never the value."""
    problems: List[str] = []
    for index, secret in enumerate(known):
        if not secret:
            continue
        for form in _forms(secret):
            if form in text:
                problems.append(
                    f"loaded credential #{index + 1} (or an encoding of it)"
                )
                break
    for description, pattern in SECRET_SHAPES:
        if pattern.search(text):
            problems.append(description)
    return problems


class EvidenceRefused(Exception):
    """The evidence contains something that looks like a credential; nothing was written."""


# -- the evidence -----------------------------------------------------------------

#: The plan's NOT VERIFIED rows each check settles (plan v2, NOT VERIFIED).
NOT_VERIFIED_ROWS: Dict[str, Dict[str, Any]] = {
    "1": {
        "item": "Service-account key creation in the founder's sandbox project",
        "warehouse": "bigquery",
        "checks": ["bq_sign_in"],
    },
    "2": {
        "item": "Snowflake trial supports SQL-API key-pair auth",
        "warehouse": "snowflake",
        "checks": ["sf_spend_cap", "sf_sign_in"],
    },
    "3": {
        "item": "FLOAT digits over the Snowflake JSON wire (DECFLOAT to VARCHAR)",
        "warehouse": "snowflake",
        "checks": ["sf_wire_probe", "sf_mean_parity"],
    },
    "4": {
        "item": "BigQuery jobs.insert dry-run statementType for our statement",
        "warehouse": "bigquery",
        "checks": ["bq_dry_run_statement_type"],
    },
    "5": {
        "item": "Athena cutoff without Enforce",
        "warehouse": "athena",
        "checks": [],
        "note": "Athena is post-launch; its own check settles this row.",
    },
    "6": {
        "item": "Staging CDK bootstrap DenyExternalId",
        "warehouse": "athena",
        "checks": [],
        "note": "Read before the post-launch Athena check; not part of this one.",
    },
    "7": {
        "item": "BigQuery FORMAT('%.17g') round-trip",
        "warehouse": "bigquery",
        "checks": ["bq_wire_probe", "bq_mean_parity"],
    },
    "8": {
        "item": "Snowflake host built from the account identifier",
        "warehouse": "snowflake",
        "checks": ["sf_sign_in"],
    },
    "11": {
        "item": "The connection's read-only role refuses writes",
        "warehouse": "both",
        "checks": ["bq_create_refused", "sf_create_refused"],
    },
    "snowflake_time_zone": {
        "item": "Snowflake session time zone and TIMESTAMP_NTZ reading",
        "warehouse": "snowflake",
        "checks": ["sf_timezone"],
    },
    "redshift_wire_format": {
        "item": "Redshift DOUBLE PRECISION digits over the Data API with "
        "extra_float_digits set in the batch: a table read round-trips exactly",
        "warehouse": "redshift",
        "checks": ["rs_wire_probe", "rs_load_fidelity", "rs_mean_parity"],
    },
    "redshift_time_zone": {
        "item": "Redshift session time zone set in the batch, its name, and a "
        "TIMESTAMP read as UTC",
        "warehouse": "redshift",
        "checks": ["rs_timezone"],
    },
    "redshift_transaction": {
        "item": "A SET that fails stops the whole batch (one transaction)",
        "warehouse": "redshift",
        "checks": ["rs_invalid_set_fails_batch"],
    },
    "redshift_shapes": {
        "item": "A Serverless workgroup and a provisioned cluster, through the Data API",
        "warehouse": "redshift",
        "checks": ["rs_sign_in", "rs_sign_in_cluster", "rs_runner_parity_cluster"],
    },
    "redshift_metadata": {
        "item": "DescribeTable's type names, and how a name in upper case is matched",
        "warehouse": "redshift",
        "checks": ["rs_table_columns", "rs_upper_case_column"],
    },
    "redshift_codes": {
        "item": "What the Data API answers for a missing table, grant, workgroup "
        "and cluster (Codes recorded)",
        "warehouse": "redshift",
        "checks": [
            "rs_missing_table",
            "rs_missing_grant",
            "rs_missing_workgroup",
            "rs_missing_cluster",
        ],
    },
    "redshift_preview": {
        "item": "Both source previews through the connector on a table read "
        "(SUBSTRING, EXTRACT(EPOCH) of a TIMESTAMPTZ), against counts and bounds "
        "computed from the fixture",
        "warehouse": "redshift",
        "checks": ["rs_preview"],
    },
    "databricks_scope": {
        "item": "A token for a secret scoped to sql:restricted-query runs a "
        "statement the server waits for and reads its answer, and the server "
        "cancels one still running at its wait",
        "warehouse": "databricks",
        "checks": ["dbx_scope_wait_and_server_cancel"],
    },
    "databricks_wire_format": {
        "item": "DOUBLE digits over the Statement Execution API: a table read "
        "round-trips exactly",
        "warehouse": "databricks",
        "checks": ["dbx_wire_probe", "dbx_load_fidelity", "dbx_mean_parity"],
    },
    "databricks_time_zone": {
        "item": "The session time zone's name, and a TIMESTAMP_NTZ value read as UTC",
        "warehouse": "databricks",
        "checks": ["dbx_timezone", "dbx_ntz_column"],
    },
    "databricks_metadata": {
        "item": "DESCRIBE TABLE ... AS JSON's type names are ones the product accepts",
        "warehouse": "databricks",
        "checks": ["dbx_table_columns"],
    },
    "databricks_codes": {
        "item": "What the API answers for a table without a grant, a missing "
        "table, a wrong warehouse id and a wrong secret (codes recorded)",
        "warehouse": "databricks",
        "checks": [
            "dbx_missing_grant",
            "dbx_missing_table",
            "dbx_wrong_warehouse_id",
            "dbx_bad_secret",
        ],
    },
    "databricks_empty_window": {
        "item": "Both source previews over a window with no rows report 0 rows",
        "warehouse": "databricks",
        "checks": ["dbx_preview"],
    },
    "databricks_time_limit": {
        "item": "At the statement limit the server's wait ends the statement, "
        "answered CANCELED in the submit's own answer",
        "warehouse": "databricks",
        "checks": ["dbx_time_limit_server_cancel"],
    },
    "databricks_engine": {
        "item": "Engine facts and start-up time (recorded, never asserted)",
        "warehouse": "databricks",
        "checks": ["dbx_cold_start", "dbx_engine_facts"],
    },
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_jsonable(v) for v in value]
    if isinstance(value, float):
        return value if np.isfinite(value) else repr(value)
    if isinstance(value, (str, int, bool)) or value is None:
        return value
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        return float(value)
    if isinstance(value, uuid.UUID):
        return str(value)
    return repr(value)


@dataclass
class EvidenceRecorder:
    """Collects what the checks saw; :meth:`write` puts it outside the repository."""

    target: str
    run_id: str
    root: Path
    connection: Mapping[str, Any] = field(default_factory=dict)
    secrets: List[str] = field(default_factory=list)
    started_at: str = field(default_factory=_utc_now)
    checks: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    outcomes: Dict[str, str] = field(default_factory=dict)
    exchanges: List[Dict[str, Any]] = field(default_factory=list)
    code: Dict[str, Any] = field(default_factory=dict)

    @property
    def directory(self) -> Path:
        return self.root / self.run_id

    def register_secret(self, value: Optional[str]) -> None:
        if value and value not in self.secrets:
            self.secrets.append(value)

    def record(self, check: str, **data: Any) -> Dict[str, Any]:
        entry = self.checks.setdefault(check, {})
        entry.update(_jsonable(data))
        return entry

    def outcome(self, check: str, outcome: str) -> None:
        self.outcomes[check] = outcome

    def add_exchange(self, exchange: Dict[str, Any]) -> None:
        self.exchanges.append(exchange)

    def document(self) -> Dict[str, Any]:
        expected = list(EXPECTED_CHECKS.get(self.target, ()))
        rows: Dict[str, Any] = {}
        prefix = CHECK_PREFIXES[self.target]
        for key, row in NOT_VERIFIED_ROWS.items():
            names = [n for n in row["checks"] if n.startswith(prefix)]
            if not names:
                rows[key] = {**row, "settled_by_this_run": None}
                continue
            rows[key] = {
                **row,
                "checks": names,
                "settled_by_this_run": all(
                    self.outcomes.get(n) == "passed" for n in names
                ),
                "outcomes": {n: self.outcomes.get(n, "not run") for n in names},
            }
        all_passed = bool(self.outcomes) and all(
            outcome == "passed" for outcome in self.outcomes.values()
        )
        missing = sorted(set(expected) - set(self.outcomes))
        exchange_problems = (
            databricks_exchange_problems(self.exchanges)
            if self.target == "databricks"
            else []
        )
        passed = all_passed and not missing and not exchange_problems
        return {
            "schema": EVIDENCE_SCHEMA,
            "run_id": self.run_id,
            "warehouse": self.target,
            "marker": MARKER,
            "started_at": self.started_at,
            "finished_at": _utc_now(),
            "outcome": "passed" if passed else "failed",
            "expected_checks_not_run": missing,
            "exchange_problems": exchange_problems,
            "code": _jsonable(self.code),
            "environment": {
                "python": sys.version.split()[0],
                "platform": platform.platform(terse=True),
            },
            "connection": _jsonable(dict(self.connection)),
            "spend_caps": _jsonable(spend_caps(self.target)),
            "tests": dict(sorted(self.outcomes.items())),
            "checks": self.checks,
            "not_verified_rows": rows,
            "exchanges": self.exchanges,
        }

    def write(self) -> Path:
        """Write ``evidence.json`` (and the recordings); refuse if a secret is in them."""
        document = self.document()
        text = json.dumps(document, indent=2, sort_keys=False)
        recordings = self._recordings()
        problems = find_secrets(text, self.secrets)
        for name, payload in recordings:
            problems.extend(f"{name}: {p}" for p in find_secrets(payload, self.secrets))
        if problems:
            raise EvidenceRefused(
                "The evidence was NOT written: it contains "
                + "; ".join(sorted(set(problems)))
                + ". Report this; do not work around it."
            )
        directory = self.directory
        (directory / "recordings" / self.target).mkdir(parents=True, exist_ok=True)
        path = directory / "evidence.json"
        path.write_text(text + "\n", encoding="utf-8")
        for name, payload in recordings:
            (directory / "recordings" / self.target / name).write_text(
                payload + "\n", encoding="utf-8"
            )
        return path

    def _recordings(self) -> List[Tuple[str, str]]:
        """Each recorded answer as a fixture in the recorded-fixture format."""
        out: List[Tuple[str, str]] = []
        for index, exchange in enumerate(self.exchanges, start=1):
            if "body" not in exchange:
                continue
            request = exchange.get("request")
            if self.target == "databricks" and isinstance(request, Mapping):
                # A recording names no workspace: the host is the customer's own.
                request = {k: v for k, v in request.items() if k != "host"}
            fixture = {
                "_provenance": {
                    "source": "real account",
                    "real_run_id": self.run_id,
                    "check": exchange.get("check"),
                    "request": request,
                    "note": "Recorded by the warehouse_live check; see evidence.json.",
                },
                "status": exchange["status"],
                "body": exchange["body"],
            }
            name = f"{index:03d}_{exchange.get('label', 'exchange')}.json"
            out.append((name, json.dumps(fixture, indent=2)))
        return out


def spend_caps(target: str) -> Dict[str, Any]:
    if target == "bigquery":
        return {
            "default_max_bytes_per_query": BQ_DEFAULT_MAX_BYTES,
            "hard_max_bytes_per_query": BQ_HARD_MAX_BYTES,
            "session_budget_bytes": BQ_SESSION_BUDGET_BYTES,
            "refusal_check_max_bytes": BQ_TAMPER_MAX_BYTES,
            "dry_run_first": True,
        }
    if target == "redshift":
        return {
            "default_query_timeout_seconds": RS_DEFAULT_TIMEOUT_SECONDS,
            "hard_max_query_timeout_seconds": RS_HARD_MAX_TIMEOUT_SECONDS,
            "refusal_check_timeout_seconds": RS_TAMPER_TIMEOUT_SECONDS,
            "usage_limits_required": True,
        }
    if target == "snowflake":
        return {
            "default_query_timeout_seconds": SF_DEFAULT_TIMEOUT_SECONDS,
            "hard_max_query_timeout_seconds": SF_HARD_MAX_TIMEOUT_SECONDS,
            "refusal_check_timeout_seconds": SF_TAMPER_TIMEOUT_SECONDS,
            "resource_monitor_required": True,
        }
    if target == "databricks":
        return {
            "default_query_timeout_seconds": DBX_DEFAULT_TIMEOUT_SECONDS,
            "hard_max_query_timeout_seconds": DBX_HARD_MAX_TIMEOUT_SECONDS,
            "refusal_check_timeout_seconds": DBX_TAMPER_TIMEOUT_SECONDS,
            "warehouse_timeout_declared": True,
            "read_by_hand_before_first_statement": list(DBX_READ_BY_HAND),
        }
    # A target with no caps of its own gets none: never another target's.
    raise ValueError(f"no spend caps are defined for {target!r}")


# -- the session byte budget (BigQuery) -------------------------------------------


class BudgetExceeded(Exception):
    """The session's dry-run estimates would pass :data:`BQ_SESSION_BUDGET_BYTES`."""


class ByteBudget:
    def __init__(self, limit: int = BQ_SESSION_BUDGET_BYTES) -> None:
        self.limit = limit
        self.spent = 0

    def charge(self, estimate: int) -> None:
        if estimate < 0:
            raise ValueError("a byte estimate cannot be negative")
        if self.spent + estimate > self.limit:
            raise BudgetExceeded(
                f"this query's dry-run estimate ({estimate} bytes) would take the "
                f"session past its {self.limit}-byte budget ({self.spent} used); "
                "it was not run"
            )
        self.spent += estimate


def capped_bigquery_adapter(*args: Any, budget: ByteBudget, **kwargs: Any) -> Any:
    """A :class:`~modules.backend.app.warehouse.bigquery.BigQueryAdapter` whose
    dry runs are charged to ``budget``.

    Every query the adapter runs is dry-run first (``run_query`` does that);
    this adds the session total.  An estimate within the connection's own cap
    is charged, and :class:`BudgetExceeded` is raised before the query runs if
    the session would pass its budget.  An estimate above the connection's cap
    is not charged: the adapter refuses that query itself (``bytes_limit``).
    """
    from modules.backend.app.warehouse.bigquery import BigQueryAdapter

    class CappedBigQueryAdapter(BigQueryAdapter):
        dry_runs: List[Any]

        def dry_run(self, client: Any, sql: str) -> Any:
            dry = super().dry_run(client, sql)
            self.dry_runs.append(dry)
            if dry.total_bytes_processed <= self.connection.max_bytes_per_query:
                budget.charge(dry.total_bytes_processed)
            return dry

    adapter = CappedBigQueryAdapter(*args, **kwargs)
    adapter.dry_runs = []
    adapter.budget = budget
    return adapter


class CurrentCheck:
    """The check now running, so each recorded exchange names it."""

    def __init__(self) -> None:
        self.name: Optional[str] = None

    def __call__(self) -> Optional[str]:
        return self.name


#: The checks each warehouse's run must report, in the order they run.  A
#: test in the live directory is named ``test_<check>``;
#: ``test_live_check_harness.py`` pins this list against the files.
EXPECTED_CHECKS: Dict[str, Tuple[str, ...]] = {
    "bigquery": (
        "bq_sign_in",
        "bq_wire_probe",
        "bq_table_columns",
        "bq_load_fidelity",
        "bq_dry_run_statement_type",
        "bq_mean_parity",
        "bq_runner_parity",
        "bq_create_refused",
        "bq_dry_run_refuses_over_cap",
        "bq_bytes_billed_cap_enforced",
    ),
    "snowflake": (
        "sf_spend_cap",
        "sf_sign_in",
        "sf_timezone",
        "sf_wire_probe",
        "sf_table_columns",
        "sf_load_fidelity",
        "sf_mean_parity",
        "sf_runner_parity",
        "sf_multi_statement_refused",
        "sf_create_refused",
        "sf_time_limit",
    ),
    "redshift": (
        "rs_spend_cap",
        "rs_trust_requires_external_id",
        "rs_sign_in",
        "rs_sign_in_cluster",
        "rs_wire_probe",
        "rs_timezone",
        "rs_invalid_set_fails_batch",
        "rs_table_columns",
        "rs_upper_case_column",
        "rs_load_fidelity",
        "rs_preview",
        "rs_mean_parity",
        "rs_runner_parity",
        "rs_runner_parity_cluster",
        "rs_missing_table",
        "rs_missing_grant",
        "rs_missing_workgroup",
        "rs_missing_cluster",
        "rs_create_refused",
        "rs_time_limit",
    ),
    "databricks": (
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
    ),
}

#: What each Databricks check holds the warehouse to.  "asserted": a product
#: property, which fails the check; "asserted in part": the product property
#: is asserted and the engine's answer beside it is recorded; "recorded": an
#: engine fact, which never fails the check (its test has no assert).
DBX_CHECK_CLASSES: Dict[str, str] = {
    "dbx_sign_in_oauth": "asserted",
    "dbx_cold_start": "recorded",
    "dbx_scope_wait_and_server_cancel": "asserted",
    "dbx_timezone": "asserted",
    "dbx_wire_probe": "asserted in part",
    "dbx_table_columns": "asserted",
    "dbx_ntz_column": "asserted",
    "dbx_ansi_cast": "asserted in part",
    "dbx_load_fidelity": "asserted",
    "dbx_preview": "asserted",
    "dbx_mean_parity": "asserted",
    "dbx_runner_parity": "asserted",
    "dbx_missing_grant": "asserted",
    "dbx_missing_table": "asserted",
    "dbx_wrong_warehouse_id": "asserted",
    "dbx_bad_secret": "asserted",
    "dbx_create_refused": "asserted",
    "dbx_time_limit_server_cancel": "asserted",
    "dbx_engine_facts": "recorded",
}


# -- recording the wire -----------------------------------------------------------

#: Response bodies from these hosts are never kept: they carry access tokens.
UNRECORDED_HOSTS = frozenset({"oauth2.googleapis.com"})
#: Nor from these paths, on any host: Databricks' token endpoint is on the
#: workspace host, whose statement answers are kept.
UNRECORDED_PATHS = frozenset({"/oidc/v1/token"})


def _describe_request(method: str, url: str, json_body: Any) -> Dict[str, Any]:
    parts = urlsplit(url)
    described: Dict[str, Any] = {
        "method": method,
        "host": parts.hostname,
        "path": parts.path,
    }
    if isinstance(json_body, dict):
        configuration = json_body.get("configuration")
        if isinstance(configuration, dict) and "dryRun" in configuration:
            described["dry_run"] = bool(configuration.get("dryRun"))
        if isinstance(configuration, dict):
            query = configuration.get("query")
            if isinstance(query, dict) and "maximumBytesBilled" in query:
                described["maximum_bytes_billed"] = query["maximumBytesBilled"]
        if "timeout" in json_body:
            described["timeout"] = json_body["timeout"]
        # A Databricks submit's wait; never its statement or warehouse id.
        for name in ("wait_timeout", "on_wait_timeout"):
            if isinstance(json_body.get(name), str):
                described[name] = json_body[name]
    return described


class RecordingClient:
    """Wraps an :class:`~modules.backend.app.warehouse.egress.OutboundClient`.

    It records each exchange -- the request's method, host and path (never its
    headers or body), and the answer's status and JSON body -- into the
    evidence.  Token-endpoint answers (:data:`UNRECORDED_HOSTS`,
    :data:`UNRECORDED_PATHS`) are recorded without their body, and the token
    in them is registered as a secret so the evidence search looks for it.
    """

    def __init__(
        self,
        inner: Any,
        recorder: EvidenceRecorder,
        check: Callable[[], Optional[str]],
    ) -> None:
        self._inner = inner
        self._recorder = recorder
        self._check = check

    def __enter__(self) -> "RecordingClient":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._inner.close()

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Optional[Mapping[str, str]] = None,
        params: Optional[Mapping[str, str]] = None,
        content: Optional[bytes] = None,
        json_body: Any = None,
    ) -> OutboundResponse:
        response = self._inner.request(
            method,
            url,
            headers=headers,
            params=params,
            content=content,
            json_body=json_body,
        )
        request = _describe_request(method, url, json_body)
        exchange: Dict[str, Any] = {
            "check": self._check(),
            "request": request,
            "status": response.status_code,
            "label": _label(request),
        }
        body: Any = None
        try:
            body = json.loads(response.content)
        except (ValueError, UnicodeDecodeError):
            body = None
        if (
            request.get("host") in UNRECORDED_HOSTS
            or request.get("path") in UNRECORDED_PATHS
        ):
            if isinstance(body, dict):
                self._recorder.register_secret(
                    body.get("access_token")
                    if isinstance(body.get("access_token"), str)
                    else None
                )
                exchange["body_keys"] = sorted(str(k) for k in body)
                if isinstance(body.get("error"), str):
                    exchange["error"] = body["error"]
        elif body is not None:
            exchange["body"] = body
        self._recorder.add_exchange(exchange)
        return response


def _label(request: Mapping[str, Any]) -> str:
    path = str(request.get("path") or "")
    tail = [p for p in path.split("/") if p][-2:]
    words = [str(request.get("method", "")).lower(), *tail]
    if request.get("dry_run"):
        words.append("dry_run")
    text = "_".join(words)
    return re.sub(r"[^A-Za-z0-9_]+", "_", text)[:80] or "exchange"


def recording_factory(
    recorder: EvidenceRecorder,
    warehouse: str,
    check: Callable[[], Optional[str]],
    inner_factory: Optional[Callable[..., Any]] = None,
) -> Callable[[Any], RecordingClient]:
    """A connector ``client_factory`` whose clients record into ``recorder``."""
    if inner_factory is None:
        from modules.backend.app.warehouse.egress import OutboundClient

        def inner_factory(deadline: Any) -> Any:
            return OutboundClient(deadline, warehouse=warehouse)

    def factory(deadline: Any) -> RecordingClient:
        return RecordingClient(inner_factory(deadline), recorder, check)

    return factory


# -- Databricks: the client, what it records, and what counts as a refusal ---------


def databricks_client(
    config: DatabricksLiveConfig,
    *,
    warehouse_id: Optional[str] = None,
    client_secret: Optional[str] = None,
    query_timeout_seconds: Optional[int] = None,
) -> Any:
    """The live client, built as a saved warehouse is: from its credential blob.

    ``warehouse_clients.build_client`` is looked up when this is called, so a
    test can watch it; nothing here builds an adapter itself.  The keywords
    replace one value each, for the checks that must be refused.
    """
    from modules.backend.app.services import warehouse_clients
    from modules.backend.app.warehouse.databricks import DatabricksSecret

    if warehouse_id is None:
        warehouse_id = config.warehouse_id
    if client_secret is None:
        client_secret = config.client_secret
    if query_timeout_seconds is None:
        query_timeout_seconds = config.query_timeout_seconds
    secret = DatabricksSecret(
        host=config.host, client_id=config.client_id, client_secret=client_secret
    )
    spec = warehouse_clients.ConnectionSpec(
        warehouse_type="databricks",
        parameters={
            "workspace_host": config.host,
            "warehouse_id": warehouse_id,
            "client_id": config.client_id,
        },
        query_timeout_seconds=query_timeout_seconds,
        max_bytes_per_query=None,
        credential=secret.to_blob(),
    )
    return warehouse_clients.build_client(spec)


def record_databricks(
    adapter: Any, recorder: EvidenceRecorder, check: Callable[[], Optional[str]]
) -> Any:
    """Record every request ``adapter`` sends, on that one instance.

    The adapter builds a new guarded HTTP client for each call (``_client``,
    which admits exactly its workspace host).  This replaces ``_client`` on
    this instance only, so each client it builds is the same guarded one,
    wrapped in a :class:`RecordingClient`.  No product code changes, and no
    other instance records.
    """
    from modules.backend.app.warehouse.databricks import DatabricksAdapter

    if not isinstance(adapter, DatabricksAdapter):
        raise TypeError("record_databricks records a DatabricksAdapter only")
    if "_client" in vars(adapter):
        raise ValueError("this adapter is recorded already")
    guarded = adapter._client

    def recorded(deadline: Any) -> RecordingClient:
        return RecordingClient(guarded(deadline), recorder, check)

    adapter._client = recorded
    return adapter


def is_refusal_status(status: Any) -> bool:
    """A 4xx answer other than 429: the warehouse said no, not "busy" or "failed"."""
    return type(status) is int and 400 <= status < 500 and status != 429


def refusal_problems(
    error: Any, codes: Iterable[Any], *, statement_only: bool = False
) -> List[str]:
    """What keeps ``error`` from being the warehouse's refusal, or nothing.

    A refusal is a :class:`~modules.backend.app.warehouse.errors.WarehouseError`
    whose code is one of ``codes`` and whose HTTP status is none (a statement
    that ran and failed) or a 4xx other than 429.  A submit answered 429, 500
    or 503 is mapped to a code in the usual set too, so the status is what
    tells them apart.  With ``statement_only`` no HTTP status is accepted.
    """
    from modules.backend.app.warehouse.errors import WarehouseError

    if error is None:
        return ["nothing was refused"]
    if not isinstance(error, WarehouseError):
        return [f"{type(error).__name__} is not a warehouse refusal"]
    problems: List[str] = []
    allowed = sorted({str(getattr(code, "value", code)) for code in codes})
    if error.code.value not in allowed:
        problems.append(f"refused as {error.code.value}, not one of {allowed}")
    status = error.http_status
    if status is not None and (statement_only or not is_refusal_status(status)):
        problems.append(f"answered HTTP {status}, not refused by the warehouse")
    return problems


#: A submit's ``wait_timeout`` as the connector writes it: whole seconds.
_DBX_WAIT = re.compile(r"([0-9]{1,2})s")
#: The waits a Databricks submit may ask for: the API's shortest wait other
#: than none, and the connector's ``WAIT_SECONDS``.
DBX_SUBMIT_WAIT_SECONDS = (5, 20)


def databricks_exchange_problems(exchanges: Iterable[Mapping[str, Any]]) -> List[str]:
    """Each recorded Databricks exchange that is not one the connector may send.

    An allow-list: a ``POST`` to the token path, or a ``POST`` to the
    statements path that asks the server to wait 5 to 20 s and cancel there
    (``on_wait_timeout`` ``CANCEL``).  A statement's status, a cancel, any
    other path or method, and a submit that does not wait are problems.  Only
    exchanges that were answered are recorded, so this shows that no other
    request was answered, not that none was sent.
    """
    from modules.backend.app.warehouse.databricks import STATEMENTS_PATH, TOKEN_PATH

    shortest, longest = DBX_SUBMIT_WAIT_SECONDS
    problems: List[str] = []
    for index, exchange in enumerate(exchanges, start=1):
        request = exchange.get("request")
        request = request if isinstance(request, Mapping) else {}
        method, path = request.get("method"), request.get("path")
        where = f"exchange {index} ({exchange.get('check')})"
        if method == "POST" and path == TOKEN_PATH:
            continue
        if method == "POST" and path == STATEMENTS_PATH:
            wait, on_wait = request.get("wait_timeout"), request.get("on_wait_timeout")
            match = _DBX_WAIT.fullmatch(wait) if isinstance(wait, str) else None
            if (
                on_wait == "CANCEL"
                and match is not None
                and shortest <= int(match.group(1)) <= longest
            ):
                continue
            problems.append(
                f"{where}: a submit with wait_timeout {wait!r} and on_wait_timeout "
                f"{on_wait!r}, not CANCEL after {shortest} to {longest} s"
            )
            continue
        problems.append(f"{where}: {method} {path}, not a sign-in or a submit")
    return problems


# -- what a committed Databricks recording may hold ----------------------------------

#: A UUID, its groups joined by ``-`` or ``_`` (a recording's file name writes
#: one with ``_``), found at every position.
_UUID = re.compile(
    r"(?=([0-9A-Fa-f]{8}[-_][0-9A-Fa-f]{4}[-_][0-9A-Fa-f]{4}[-_][0-9A-Fa-f]{4}"
    r"[-_][0-9A-Fa-f]{12}))"
)
_HEX_RUN = re.compile(r"[0-9A-Fa-f]{16,}")
#: A decimal number as a float is printed (a fraction, or an exponent with its
#: sign), removed before the hex rule: a float's digits are not an id.  An
#: integer is not removed.
_DECIMAL = re.compile(
    r"(?<![0-9A-Za-z_.])-?[0-9]+"
    r"(?:\.[0-9]+(?:[eE][-+]?[0-9]{1,3})?|[eE][-+][0-9]{1,3})"
    r"(?![0-9A-Za-z_.])"
)
#: Every real run id of the Databricks check starts with this.
DBX_RUN_ID_PREFIX = "wl-databricks-"


def _other_uuid(text: str, allowed: set[str]) -> bool:
    """Whether a UUID in ``text`` is not an allowed id.  One with a letter, a
    digit or a dash beside it is part of a longer run, and not that id."""
    for match in _UUID.finditer(text):
        start, end = match.span(1)
        beside = text[start - 1 : start] + text[end : end + 1]
        if any(c.isalnum() or c == "-" for c in beside):
            return True
        if match.group(1).lower().replace("_", "-") not in allowed:
            return True
    return False


def recording_problems(text: str, allowed_ids: Iterable[str]) -> List[str]:
    """What in a recording could name a workspace, a person, a URL or an id.

    Descriptions only, never the text found.  ``allowed_ids`` are the ids a
    committed recording may hold (the test fake's), compared in lower case.
    """
    allowed = {str(value).lower() for value in allowed_ids}
    lowered = text.lower()
    problems: List[str] = []
    if "databricks.com" in lowered:
        problems.append("a databricks.com name")
    if "dbc-" in lowered:
        problems.append("a workspace label (dbc-)")
    if "@" in text:
        problems.append("an @ (an e-mail address or a user)")
    if "://" in text:
        problems.append("a URL (://)")
    if _other_uuid(text, allowed):
        problems.append("a UUID other than an allowed id")
    if any(
        run.lower() not in allowed for run in _HEX_RUN.findall(_DECIMAL.sub(" ", text))
    ):
        problems.append("16 or more hex digits other than an allowed id")
    problems.extend(find_secrets(text, []))
    return problems


class _RepeatedKey(ValueError):
    """A JSON object names one key twice; a reader would see only one value."""


def _unique_keys(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    found: Dict[str, Any] = {}
    for key, value in pairs:
        if key in found:
            raise _RepeatedKey("repeated key")
        found[key] = value
    return found


def recording_file_problems(
    path: Path, allowed_ids: Iterable[str], doc_roots: Sequence[str]
) -> List[str]:
    """:func:`recording_problems` for one recorded file, read as JSON.

    A file that is not UTF-8 JSON, or that names a key twice in one object, is
    a problem in itself.  Otherwise the parsed document is written out again
    and searched, so an escape (``\\/``, ``\\u0040``) hides nothing.  The one
    text removed first: the documentation root a ``_provenance.url`` starts
    with (one of ``doc_roots``), from that field alone.
    """
    try:
        raw = Path(path).read_bytes()
    except OSError:
        return ["cannot be read"]
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return ["is not UTF-8 text"]
    data: Any = None
    repeated = False
    try:
        data = json.loads(text, object_pairs_hook=_unique_keys)
    except _RepeatedKey:
        repeated = True
    except (ValueError, RecursionError):
        return ["is not JSON"]
    if repeated:
        return ["names one key twice in an object"]
    provenance = data.get("_provenance") if isinstance(data, dict) else None
    url = provenance.get("url") if isinstance(provenance, dict) else None
    if isinstance(provenance, dict) and isinstance(url, str):
        for root in doc_roots:
            if root and url.startswith(root):
                provenance["url"] = url[len(root) :]
                break
    return recording_problems(
        json.dumps(data, ensure_ascii=False, sort_keys=True), allowed_ids
    )


def _holds_a_databricks_run(path: Path) -> bool:
    """Whether a file names a Databricks run id anywhere (an unreadable one does)."""
    try:
        text = path.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return True
    if DBX_RUN_ID_PREFIX in text.lower():
        return True
    run_ids: List[str] = []

    def every_run_id(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
        run_ids.extend(v for k, v in pairs if k == "real_run_id" and isinstance(v, str))
        return dict(pairs)

    try:
        json.loads(text, object_pairs_hook=every_run_id)
    except (ValueError, RecursionError):
        return False
    return any(r.lower().startswith(DBX_RUN_ID_PREFIX) for r in run_ids)


def recorded_databricks_problems(
    root: Path, allowed_ids: Iterable[str], doc_roots: Sequence[str]
) -> List[str]:
    """Every problem in the Databricks recordings under ``root``, by file.

    Read: every file under ``root/databricks``, whatever its name, and any
    other file under ``root`` that names a Databricks run id.  Each file's
    path is searched as well as its contents.  A symbolic link anywhere under
    ``root`` is a problem in itself: the search does not follow one.
    """
    root = Path(root)
    allowed = list(allowed_ids)
    problems: List[str] = [
        f"{path.relative_to(root).as_posix()}: is a symbolic link"
        for path in sorted([root, *root.rglob("*")])
        if path.is_symlink()
    ]
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        relative = path.relative_to(root).as_posix()
        if relative.split("/", 1)[0].lower() != "databricks" and not (
            _holds_a_databricks_run(path)
        ):
            continue
        found = recording_problems(relative, allowed)
        found += recording_file_problems(path, allowed, doc_roots)
        problems.extend(f"{relative}: {problem}" for problem in found)
    return problems


#: AWS services whose answers are recorded without a body: they carry credentials.
UNRECORDED_AWS_SERVICES = frozenset({"sts"})


class AwsRecording:
    """Records every AWS call a connector makes, for the evidence.

    :meth:`install` wraps :func:`modules.backend.app.warehouse.aws.make_client`
    so each client it builds -- the guard installed as before -- also reports,
    through botocore's ``after-call`` event, the service, the operation, the
    HTTP status and the parsed answer.  An STS answer is recorded without its
    body, and the credentials in it are registered as secrets, so the evidence
    search looks for them.  :meth:`uninstall` puts the function back.
    """

    def __init__(
        self, recorder: EvidenceRecorder, check: Callable[[], Optional[str]]
    ) -> None:
        self._recorder = recorder
        self._check = check
        self._real: Optional[Callable[..., Any]] = None

    def install(self) -> None:
        from modules.backend.app.warehouse import aws

        real = aws.make_client
        self._real = real

        def build(*args: Any, **kwargs: Any) -> Any:
            client = real(*args, **kwargs)
            client.meta.events.register("after-call", self.after_call)
            return client

        aws.make_client = build

    def uninstall(self) -> None:
        from modules.backend.app.warehouse import aws

        if self._real is not None:
            aws.make_client = self._real
            self._real = None

    def after_call(
        self,
        http_response: Any = None,
        parsed: Any = None,
        model: Any = None,
        **kwargs: Any,
    ) -> None:
        service = getattr(getattr(model, "service_model", None), "service_name", "")
        operation = getattr(model, "name", "")
        exchange: Dict[str, Any] = {
            "check": self._check(),
            "request": {"service": service, "operation": operation},
            "status": getattr(http_response, "status_code", None),
            "label": re.sub(r"[^A-Za-z0-9_]+", "_", f"{service}_{operation}")[:80],
        }
        body = dict(parsed) if isinstance(parsed, dict) else {}
        body.pop("ResponseMetadata", None)
        if service in UNRECORDED_AWS_SERVICES:
            credentials = body.get("Credentials")
            if isinstance(credentials, dict):
                for name in ("AccessKeyId", "SecretAccessKey", "SessionToken"):
                    value = credentials.get(name)
                    self._recorder.register_secret(
                        value if isinstance(value, str) else None
                    )
            exchange["body_keys"] = sorted(str(k) for k in body)
            error = body.get("Error")
            if isinstance(error, dict) and isinstance(error.get("Code"), str):
                exchange["error_code"] = error["Code"]
        else:
            exchange["body"] = _jsonable(body)
        self._recorder.add_exchange(exchange)


# -- the fixture data ---------------------------------------------------------------

EXPOSED_AT = "2026-09-02 00:00:00"
EVENT_AT = "2026-09-02 01:00:00"
WINDOW_START = datetime(2026, 9, 1, tzinfo=timezone.utc)
WINDOW_END = datetime(2026, 9, 10, tzinfo=timezone.utc)
#: The proportion metric counts an event whose ``kind`` is this.
CONVERTING_KIND = "paid"


def live_fixture(n_per_arm: Optional[int] = None) -> Tuple[np.ndarray, np.ndarray]:
    """F-MEAN-1 (plan SPEC 5), with a smaller ``n`` only for the offline tests."""
    from modules.backend.tests.unit.warehouse import numeric_fixtures as nf

    n = nf.N_PER_ARM if n_per_arm is None else int(n_per_arm)
    rng = np.random.default_rng(20260927)
    control = 1e4 + rng.normal(0.0, 1.0, n)
    treatment = 1e4 + rng.normal(0.005, 1.0, n)
    return control, treatment


def fixture_rows(
    control: np.ndarray, treatment: np.ndarray
) -> Tuple[List[Tuple[str, ...]], List[Tuple[str, ...]]]:
    """(exposure rows, event rows) as the CSV text each column is loaded from.

    Every amount is written with ``repr``, the shortest text that reads back as
    the same binary64 value, so a correctly rounding loader stores exactly the
    fixture's values.
    """
    exposures: List[Tuple[str, ...]] = []
    events: List[Tuple[str, ...]] = []
    for arm, values in (("control", control), ("treatment", treatment)):
        for i, value in enumerate(values.tolist()):
            unit = f"{arm}-{i}"
            exposures.append((unit, EXPERIMENT_KEY, arm, EXPOSED_AT))
            kind = CONVERTING_KIND if value > 1e4 else "view"
            events.append((unit, EVENT_AT, repr(float(value)), kind))
    return exposures, events


EXPOSURE_COLUMNS = ("user_id", "experiment_key", "variant", "exposed_at")
EVENT_COLUMNS = ("user_id", "event_at", "amount", "kind")


def write_fixture_csvs(
    out_dir: Path, n_per_arm: Optional[int] = None
) -> Dict[str, Any]:
    """Write ``exposures.csv`` and ``events.csv`` and return their manifest."""
    import csv

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    control, treatment = live_fixture(n_per_arm)
    exposures, events = fixture_rows(control, treatment)
    manifest: Dict[str, Any] = {"fixture": "F-MEAN-1", "n_per_arm": len(control)}
    for name, header, rows in (
        ("exposures.csv", EXPOSURE_COLUMNS, exposures),
        ("events.csv", EVENT_COLUMNS, events),
    ):
        path = out_dir / name
        with path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow(header)
            writer.writerows(rows)
        manifest[name] = {
            "rows": len(rows),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def main(argv: Optional[Sequence[str]] = None) -> int:
    """``python -m modules.backend.tests.live_warehouse.harness --out DIR``."""
    import argparse

    parser = argparse.ArgumentParser(description="Write the live check's fixture CSVs.")
    parser.add_argument(
        "--out", required=True, help="a directory outside the repository"
    )
    args = parser.parse_args(argv)
    out = Path(args.out).expanduser()
    if is_inside(out, REPO_ROOT):
        print(f"refusing: {out} is inside the repository", file=sys.stderr)
        return 2
    manifest = write_fixture_csvs(out)
    print(json.dumps(manifest, indent=2))
    return 0


# -- helpers the live tests share ---------------------------------------------------


def exact_reference(control: np.ndarray, treatment: np.ndarray) -> Dict[str, Any]:
    from modules.backend.tests.unit.warehouse import numeric_fixtures as nf

    return {"control": nf.exact_arm(control), "treatment": nf.exact_arm(treatment)}


def mean_parity_errors(stats: Any, reference: Mapping[str, Any]) -> Dict[str, float]:
    """Relative errors of what a metric statement returned against the exact reference.

    The same quantities, the same way, as
    ``unit/warehouse/test_mean_sums_duckdb.py``.
    """
    from modules.backend.tests.unit.warehouse import numeric_fixtures as nf

    arms = {v.variant: v for v in stats.variants}
    c, t = arms["control"], arms["treatment"]
    exact_c, exact_t = reference["control"], reference["treatment"]
    if (c.n, t.n) != (exact_c.n, exact_t.n):
        raise AssertionError(
            f"unit counts differ: warehouse {(c.n, t.n)}, fixture "
            f"{(exact_c.n, exact_t.n)}"
        )

    def mean(arm: Any) -> float:
        return stats.k + arm.sum_d / arm.n

    def variance(arm: Any) -> float:
        return (arm.sum_d2 - arm.sum_d * arm.sum_d / arm.n) / (arm.n - 1)

    return {
        "mean_control": nf.relative_error(mean(c), exact_c.mean),
        "mean_treatment": nf.relative_error(mean(t), exact_t.mean),
        "variance_control": nf.relative_error(variance(c), exact_c.variance),
        "variance_treatment": nf.relative_error(variance(t), exact_t.variance),
        "difference": nf.relative_error(
            t.sum_d / t.n - c.sum_d / c.n, exact_t.mean - exact_c.mean
        ),
    }


#: F-MEAN-1's tolerance (plan errata 1).
F_MEAN_1_TOLERANCE = 1e-12


def wire_probe_sql(dialect: Any) -> str:
    """``SELECT <serialise>(CAST(0.1 AS DOUBLE) + CAST(0.2 AS DOUBLE))`` in ``dialect``."""
    d = dialect.double_type
    sql = f"SELECT {dialect.serialise(f'CAST(0.1 AS {d}) + CAST(0.2 AS {d})')} AS v"
    if dialect.session_offset:
        sql += f", {dialect.session_offset} AS session_offset"
    return sql


# -- the Redshift verdicts (each planted in test_live_check_harness.py) -------------


def wire_probe_verdict(probe: Any, time_zone: Any) -> List[str]:
    """What is wrong with the connector's own probe reading, or nothing.

    The probe must parse to binary64's ``0.1 + 0.2`` exactly and the session's
    time zone must read ``UTC``: what the connector itself refuses otherwise.
    """
    from modules.backend.app.services.warehouse_sufficient_stats import (
        WarehouseResultRefused,
        parse_float,
    )

    problems: List[str] = []
    try:
        value, _ = parse_float(probe, "probe")
    except WarehouseResultRefused:
        problems.append(f"the probe {probe!r} is not a number")
    else:
        if value != WIRE_PROBE_VALUE:
            problems.append(f"the probe {probe!r} is not {WIRE_PROBE_TEXT}")
    if time_zone != "UTC":
        problems.append(f"the session's time zone is {time_zone!r}, not UTC")
    return problems


def failed_statement_verdict(
    refusal: Mapping[str, Any], seen: Mapping[str, Any]
) -> List[str]:
    """What is wrong with a FAILED batch's refusal, or nothing.

    ``refusal`` is what the connector raised (code, vendor code, request id);
    ``seen`` is an independent DescribeStatement of the same batch, as
    :func:`~modules.backend.app.warehouse.redshift.described` returns it.  The
    request id must be the Data API ``Id`` of the first sub-statement that
    reading shows ``FAILED``.
    """
    problems: List[str] = []
    if refusal.get("refused") != "unrecognised_warehouse_error":
        problems.append(f"refused as {refusal.get('refused')!r}")
    if refusal.get("vendor_code") != "FAILED":
        problems.append(f"vendor code {refusal.get('vendor_code')!r}")
    subs = seen.get("SubStatements") or []
    failed = [s.get("Id") for s in subs if s.get("Status") == "FAILED"]
    if seen.get("Status") != "FAILED" or not failed:
        problems.append("the independent reading shows no FAILED sub-statement")
    elif refusal.get("request_id") != failed[0]:
        problems.append(
            f"request id {refusal.get('request_id')!r} is not the FAILED "
            f"sub-statement's Id {failed[0]!r}"
        )
    return problems


def _utc_datetime(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)


def expected_previews(
    control: np.ndarray, treatment: np.ndarray
) -> Dict[str, Dict[str, Any]]:
    """What the two source previews must report for the fixture.

    Worked out here, in Python, from the rows the tables are loaded with
    (:func:`fixture_rows`), with no SQL engine and no query builder: the
    assignment preview of :data:`EXPERIMENT_KEY` and the mean metric preview
    of ``amount``, both over ``[WINDOW_START, WINDOW_END)``, in the shape
    ``warehouse_runner.execute_preview`` returns.
    """
    from modules.backend.app.services.warehouse_query_builder import (
        LABEL_MAX_CHARS,
        VARIANT_ROW_LIMIT,
    )

    exposure_rows, event_rows = fixture_rows(control, treatment)
    exposed = [
        (unit or None, variant or None, _utc_datetime(at))
        for unit, key, variant, at in exposure_rows
        if key == EXPERIMENT_KEY and WINDOW_START <= _utc_datetime(at) < WINDOW_END
    ]
    units: Dict[str, set] = {}
    for unit, variant, _ in exposed:
        if variant is not None:
            units.setdefault(variant, set()).update([unit] if unit else [])
    labels = sorted(units, key=lambda v: (-len(units[v]), v))[:VARIANT_ROW_LIMIT]
    exposed_at = [at for _, _, at in exposed]
    events = [
        (unit or None, amount or None, _utc_datetime(at))
        for unit, at, amount, _ in event_rows
        if WINDOW_START <= _utc_datetime(at) < WINDOW_END
    ]
    event_at = [at for _, _, at in events]
    return {
        "assignment": {
            "total_rows": len(exposed),
            "null_unit_rows": sum(1 for unit, _, _ in exposed if unit is None),
            "null_variant_rows": sum(1 for _, v, _ in exposed if v is None),
            "earliest": min(exposed_at, default=None),
            "latest": max(exposed_at, default=None),
            "variants": [
                {"label": v[:LABEL_MAX_CHARS], "units": len(units[v])} for v in labels
            ],
        },
        "metric": {
            "total_rows": len(events),
            "null_unit_rows": sum(1 for unit, _, _ in events if unit is None),
            "null_value_rows": sum(1 for _, amount, _ in events if amount is None),
            "earliest": min(event_at, default=None),
            "latest": max(event_at, default=None),
        },
    }


def preview_verdict(
    summaries: Mapping[str, Mapping[str, Any]],
    expected: Mapping[str, Mapping[str, Any]],
) -> List[str]:
    """Every difference between what the previews returned and what they must."""
    problems: List[str] = []
    if set(summaries) != set(expected):
        problems.append(f"previews {sorted(summaries)} != {sorted(expected)}")
    for kind, want in expected.items():
        got = summaries.get(kind)
        if not isinstance(got, Mapping):
            continue
        if set(got) != set(want):
            problems.append(f"{kind}: keys {sorted(got)} != {sorted(want)}")
            continue
        for key, value in want.items():
            if got[key] != value:
                problems.append(f"{kind}.{key}: {got[key]!r} != {value!r}")
    return problems


class NullSession:
    """What the runner's heartbeat opens: a session that stores nothing."""

    def __enter__(self) -> "NullSession":
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None

    def execute(self, *args: Any, **kwargs: Any) -> None:
        return None

    def commit(self) -> None:
        return None


def run_plan(
    client: Any,
    exposures: Tuple[str, ...],
    events: Tuple[str, ...],
    columns: Mapping[str, Mapping[str, str]],
) -> Any:
    """The runner's plan for one proportion metric over the fixture tables."""
    from modules.backend.app.core.warehouse_identifiers import SourceFilter
    from modules.backend.app.services import warehouse_runner as runner
    from modules.backend.app.services.warehouse_query_builder import (
        AnalysisWindow,
        AssignmentMapping,
        MetricMapping,
        build_diagnostics_query,
        build_metric_query,
    )

    a, e = columns["exposures"], columns["events"]
    assignment = AssignmentMapping(
        exposures, a["user_id"], a["experiment_key"], a["variant"], a["exposed_at"]
    )
    metric = MetricMapping(
        events,
        e["user_id"],
        e["event_at"],
        "proportion",
        filters=(SourceFilter(e["kind"], "eq", CONVERTING_KIND),),
    )
    window = AnalysisWindow(WINDOW_START, WINDOW_END)
    namespace = uuid.UUID("6f1c9a53-3f5e-4d0e-9a57-5b8f3c1d2e40")
    control = runner.VariantInfo(uuid.uuid5(namespace, "control"), "control", True, 0.5)
    treatment = runner.VariantInfo(
        uuid.uuid5(namespace, "treatment"), "treatment", False, 0.5
    )
    return runner.RunPlan(
        client=client,
        diagnostics=build_diagnostics_query(
            client.dialect, assignment, EXPERIMENT_KEY, window
        ),
        metrics=(
            runner.MetricPlan(
                source_id=uuid.uuid5(namespace, "paid"),
                name="Paid",
                metric_type="proportion",
                is_primary=True,
                lower_is_better=False,
                query=build_metric_query(
                    client.dialect, assignment, metric, EXPERIMENT_KEY, window
                ),
            ),
        ),
        variants=(control, treatment),
        variant_map={"control": control.id, "treatment": treatment.id},
        fixed_allocation=True,
        alpha=0.05,
        correction_method="none",
        session_factory=NullSession,
    )


def execute_plan(plan: Any, deadline: Any) -> Dict[str, Any]:
    """The runner's execution step, without a database row to write to."""
    from modules.backend.app.services import warehouse_runner as runner

    return runner._execute(plan, deadline, uuid.UUID(int=0))


def compare_results(
    warehouse: Mapping[str, Any], oracle: Mapping[str, Any], rel: float = 1e-9
) -> List[str]:
    """Differences between two runner ``results``: counts exact, floats within ``rel``.

    ``results.diagnostics.session_offset`` is left out: only a dialect with a
    session time zone (Snowflake, Databricks) reports it, and the connector has
    already refused any value but a UTC spelling (``Z`` or ``+00:00``).
    """
    problems: List[str] = []
    skip = {"results.diagnostics.session_offset"}

    def walk(a: Any, b: Any, path: str) -> None:
        if path in skip:
            return
        if isinstance(a, dict) and isinstance(b, dict):
            a = {k: v for k, v in a.items() if f"{path}.{k}" not in skip}
            b = {k: v for k, v in b.items() if f"{path}.{k}" not in skip}
            if set(a) != set(b):
                problems.append(f"{path}: keys {sorted(a)} != {sorted(b)}")
                return
            for key in a:
                walk(a[key], b[key], f"{path}.{key}")
        elif isinstance(a, list) and isinstance(b, list):
            if len(a) != len(b):
                problems.append(f"{path}: length {len(a)} != {len(b)}")
                return
            for i, (x, y) in enumerate(zip(a, b)):
                walk(x, y, f"{path}[{i}]")
        elif isinstance(a, float) or isinstance(b, float):
            if isinstance(a, bool) or isinstance(b, bool) or a is None or b is None:
                if a != b:
                    problems.append(f"{path}: {a!r} != {b!r}")
                return
            x, y = float(a), float(b)
            scale = max(abs(x), abs(y))
            if scale and abs(x - y) / scale > rel:
                problems.append(f"{path}: {x!r} != {y!r}")
        elif a != b:
            problems.append(f"{path}: {a!r} != {b!r}")

    walk(dict(warehouse), dict(oracle), "results")
    return problems


def duckdb_oracle(
    control: np.ndarray, treatment: np.ndarray
) -> Tuple[Any, Tuple[str, ...], Tuple[str, ...], Dict[str, Dict[str, str]]]:
    """A local DuckDB warehouse holding the same fixture, as a runner client."""
    import pandas as pd

    from modules.backend.app.services.warehouse_clients import WarehouseClient
    from modules.backend.tests.unit.warehouse.duckdb_adapter import (
        DUCKDB_SQL,
        DuckDBWarehouse,
    )

    exposures, events = fixture_rows(control, treatment)
    wh = DuckDBWarehouse()
    wh.create_from_frame(
        "exposures",
        pd.DataFrame(
            {
                "user_id": [r[0] for r in exposures],
                "experiment_key": [r[1] for r in exposures],
                "variant": [r[2] for r in exposures],
                "exposed_at": pd.Timestamp(EXPOSED_AT, tz="UTC"),
            }
        ),
    )
    wh.create_from_frame(
        "events",
        pd.DataFrame(
            {
                "user_id": [r[0] for r in events],
                "event_at": pd.Timestamp(EVENT_AT, tz="UTC"),
                "amount": [float(r[2]) for r in events],
                "kind": [r[3] for r in events],
            }
        ),
    )

    class _Adapter:
        def run_query(self, built: Any, deadline: Any) -> Any:
            from types import SimpleNamespace

            return SimpleNamespace(rows=tuple(wh.fetch(built)))

    client = WarehouseClient("duckdb", _Adapter(), DUCKDB_SQL)
    identity = {name: name for name in EXPOSURE_COLUMNS + EVENT_COLUMNS}
    columns = {
        "exposures": {n: identity[n] for n in EXPOSURE_COLUMNS},
        "events": {n: identity[n] for n in EVENT_COLUMNS},
    }
    return client, ("main", "exposures"), ("main", "events"), columns


def resolve_fixture_columns(
    client: Any, reported: Sequence[Tuple[str, str]], names: Sequence[str]
) -> Dict[str, str]:
    """Each fixture column's name as the warehouse reports it (case resolved).

    Uses the product's own resolution, so a type the product would refuse
    (a DATETIME time column, say) fails here as it would in a real source.
    """
    from types import SimpleNamespace

    from modules.backend.app.services import warehouse_source_service as sources

    source = SimpleNamespace(
        column_mapping={name: {"name": name, "type": None} for name in names},
        filters=[],
    )
    mapping, _ = sources.resolve_columns(source, client, list(reported))
    return {name: mapping[name]["name"] for name in names}


def git_state(root: Path = REPO_ROOT) -> Dict[str, Any]:
    """The commit the check ran from (best effort; the check runs in a checkout)."""
    import subprocess  # nosec B404 - fixed argv, no shell

    state: Dict[str, Any] = {}
    try:
        state["commit"] = subprocess.run(  # nosec B603 B607
            ["git", "rev-parse", "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        ).stdout.strip()
        status = subprocess.run(  # nosec B603 B607
            ["git", "status", "--porcelain", "--untracked-files=no"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        ).stdout
        state["tree_clean"] = not status.strip()
    except Exception as exc:  # the evidence says it could not tell
        state["unavailable"] = type(exc).__name__
    return state


def package_versions() -> Dict[str, Optional[str]]:
    from importlib import metadata

    found: Dict[str, Optional[str]] = {}
    for name in (
        "httpx",
        "httpcore",
        "PyJWT",
        "cryptography",
        "sqlglot",
        "numpy",
        "duckdb",
        "boto3",
        "botocore",
    ):
        try:
            found[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            found[name] = None
    return found


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
