"""Request bodies for warehouse connections.

A connection names a warehouse and the read-only identity the platform uses
there, plus the limits every query is held to.  The body is the only place a
credential can arrive: no route takes one as a query or path parameter, and
the secrets a body can carry (a BigQuery service-account key, a Databricks
service principal's OAuth secret) are write-only -- each is encrypted before
it is stored and no response returns it.  Snowflake connections carry no
secret at all: the platform generates the key pair and shows only the public
half.

Every string field has a maximum length and a pattern; the pattern is applied
by Pydantic as a match of the whole value.  The per-warehouse checks that need
more than a pattern (the BigQuery key's contents, the Athena region list, the
Snowflake role list) run in the connection service.  Every model forbids
fields it does not list, so ``output_location``, ``external_id``, a password
or anything else unlisted is refused with 422.

A role-based connection (Amazon Athena, Amazon Redshift) names an IAM role
under the path ``/controlvar-warehouse/`` in the customer's account
(:data:`ROLE_ARN_PATTERN`); a role anywhere else is refused with 422.  An
Amazon Redshift connection names exactly one of a Serverless workgroup
(``workgroup_name``) or a provisioned cluster (``cluster_identifier``), and a
database user (``db_user``) with a cluster and only then.  It has no test
before it is saved: its role's trust policy names the external ID generated
when it is saved.

A Databricks connection names a workspace hosted on AWS (``workspace_host``),
a SQL warehouse (``warehouse_id``) and the service principal it signs in as
(``client_id`` and ``client_secret``).  Each field's pattern is the Databricks
connector's own (:mod:`modules.backend.app.warehouse.databricks`), anchored
at both ends, so the two cannot disagree; the workspace host is also checked
by the connector's own function before its pattern is.  A workspace hosted
outside AWS is refused with a message that says so, and a personal access
token pasted as the secret is refused with 422 ``personal_access_token``.
The host, client ID and secret are saved together.  Its
``query_timeout_seconds`` is 10 to the connector's wait
(``databricks.WAIT_SECONDS``), and a larger limit is refused here with 422,
never shortened.

The operator ceilings (``WAREHOUSE_MAX_QUERY_TIMEOUT_SECONDS``,
``WAREHOUSE_MAX_BYTES_PER_QUERY``, ``WAREHOUSE_MAX_RUNS_PER_DAY``) are checked
by the service, where the settings are read; the bounds here are the fixed
lower limits and an outer upper bound.
"""

from __future__ import annotations

import re
from typing import Annotated, Literal, Optional, Union

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StringConstraints,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from modules.backend.app.schemas.warehouse_sources import NAME_PATTERN
from modules.backend.app.warehouse import databricks
from modules.backend.app.warehouse.errors import WarehouseError

#: ``MYORG-MYACCOUNT``: the organisation-account identifier only.
SNOWFLAKE_ACCOUNT_PATTERN = r"^[A-Za-z][A-Za-z0-9]*-[A-Za-z0-9_]{1,255}$"
SNOWFLAKE_OBJECT_PATTERN = r"^[A-Za-z_][A-Za-z0-9_$]{0,254}$"
BIGQUERY_PROJECT_PATTERN = r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$"
BIGQUERY_LOCATION_PATTERN = r"^[A-Za-z]+(-[a-z]+[0-9]*)*$"
#: The characters of a JSON key file: printable ASCII and the three whitespace
#: characters a pasted file has between its fields.
SERVICE_ACCOUNT_JSON_PATTERN = r"^[\t\n\r\x20-\x7e]+$"
AWS_REGION_PATTERN = r"^[a-z]{2}(-[a-z]+)+-[0-9]{1,2}$"
#: A role under the IAM path ``/controlvar-warehouse/``, which every role-based
#: connection's role is under, by IAM's role-name characters (1-64).
ROLE_ARN_PATTERN = (
    r"^arn:aws:iam::[0-9]{12}:role/controlvar-warehouse/[A-Za-z0-9+=,.@_-]{1,64}$"
)
#: ``ROLE_ARN_PATTERN`` compiled, for code that checks an ARN outside a request
#: body (``aws.assume_role_session``).
ROLE_ARN_RE = re.compile(ROLE_ARN_PATTERN)
ATHENA_WORKGROUP_PATTERN = r"^[A-Za-z0-9._-]{1,128}$"
ATHENA_DATABASE_PATTERN = r"^[a-z0-9_]{1,255}$"
#: A Redshift Serverless workgroup name: 3-64 lower-case letters, digits and
#: hyphens.
REDSHIFT_WORKGROUP_PATTERN = r"^[a-z0-9-]{3,64}$"
#: A provisioned cluster identifier: a lower-case letter, then up to 62
#: lower-case letters, digits and hyphens.
REDSHIFT_CLUSTER_PATTERN = r"^[a-z][a-z0-9-]{0,62}$"
#: A database name as an unquoted Redshift identifier, which Redshift folds to
#: lower case: a letter or _, then letters, digits, _ and $ (1-127).
REDSHIFT_DATABASE_PATTERN = r"^[a-z_][a-z0-9_$]{0,126}$"
#: The database user a cluster connection signs in as (the Data API's
#: ``DbUser``): a lower-case letter, then lower-case letters, digits and
#: _ + . @ - (1-64).
REDSHIFT_DB_USER_PATTERN = r"^[a-z][a-z0-9_+.@-]{0,63}$"


def _anchored(pattern: "re.Pattern[str]") -> str:
    """*pattern*'s text as a field pattern: Pydantic searches a pattern in the
    value, so it is anchored at both ends, to match all of the value as the
    connector's ``fullmatch`` does."""
    return "^(?:" + pattern.pattern + ")$"


#: A Databricks workspace hosted on AWS: one label, then
#: ``.cloud.databricks.com``, in lower case.
DATABRICKS_WORKSPACE_HOST_PATTERN = _anchored(databricks.WORKSPACE_HOST)
#: A SQL warehouse's id: 16 lower-case hex digits.
DATABRICKS_WAREHOUSE_ID_PATTERN = _anchored(databricks.WAREHOUSE_ID)
#: A service principal's client id (its application id): a UUID in lower case.
DATABRICKS_CLIENT_ID_PATTERN = _anchored(databricks.CLIENT_ID)
#: A service principal's OAuth secret: 16 to 512 printable characters, no
#: space.
DATABRICKS_CLIENT_SECRET_PATTERN = _anchored(databricks.CLIENT_SECRET)
#: The longest workspace host the pattern accepts: a 63-character label and
#: ``.cloud.databricks.com``.
MAX_DATABRICKS_WORKSPACE_HOST_CHARS = 63 + len(".cloud.databricks.com")
#: An outer bound on a pasted warehouse id or client id; the pattern is the
#: exact one, so a pasted path or a longer value is refused by the pattern.
MAX_DATABRICKS_ID_CHARS = 64
MAX_DATABRICKS_CLIENT_SECRET_CHARS = 512

#: The host endings of Databricks workspaces outside AWS: Azure (and Azure's
#: government and China clouds), Google Cloud, and the AWS government cloud.
#: Only the message depends on these: every host the pattern does not accept
#: is refused either way.
_OTHER_CLOUD_HOST_ENDINGS = (
    ".azuredatabricks.net",
    ".databricks.azure.us",
    ".databricks.azure.cn",
    ".gcp.databricks.com",
    ".cloud.databricks.us",
)
#: The refusal of a workspace hosted outside AWS.
DATABRICKS_AWS_ONLY_MESSAGE = (
    "Only Databricks workspaces hosted on AWS can be connected: "
    "workspace_host ends in .cloud.databricks.com."
)
#: The refusal of any other host the connector does not accept.
DATABRICKS_HOST_MESSAGE = (
    "workspace_host is the workspace's own host: one label, then "
    ".cloud.databricks.com, in lower case, with no scheme, port or path."
)
#: The refusal of a personal access token given as ``client_secret``.
DATABRICKS_PERSONAL_ACCESS_TOKEN_MESSAGE = (
    "client_secret is a personal access token. Enter the OAuth secret of the "
    "service principal the connection signs in as."
)
#: How a personal access token starts.
_PERSONAL_ACCESS_TOKEN_START = "dapi"

#: The largest pasted service-account key, in characters (16 KiB).
MAX_SERVICE_ACCOUNT_JSON_CHARS = 16 * 1024

ConnectionName = Annotated[
    str, StringConstraints(min_length=1, max_length=200, pattern=NAME_PATTERN)
]
SnowflakeAccount = Annotated[
    str, StringConstraints(max_length=300, pattern=SNOWFLAKE_ACCOUNT_PATTERN)
]
SnowflakeObject = Annotated[
    str, StringConstraints(max_length=255, pattern=SNOWFLAKE_OBJECT_PATTERN)
]
BigQueryProject = Annotated[
    str, StringConstraints(max_length=30, pattern=BIGQUERY_PROJECT_PATTERN)
]
BigQueryLocation = Annotated[
    str, StringConstraints(max_length=64, pattern=BIGQUERY_LOCATION_PATTERN)
]
ServiceAccountJson = Annotated[
    str,
    StringConstraints(
        min_length=2,
        max_length=MAX_SERVICE_ACCOUNT_JSON_CHARS,
        pattern=SERVICE_ACCOUNT_JSON_PATTERN,
    ),
]
AwsRegion = Annotated[str, StringConstraints(max_length=32, pattern=AWS_REGION_PATTERN)]
RoleArn = Annotated[str, StringConstraints(max_length=600, pattern=ROLE_ARN_PATTERN)]
AthenaWorkgroup = Annotated[
    str, StringConstraints(max_length=128, pattern=ATHENA_WORKGROUP_PATTERN)
]
AthenaDatabase = Annotated[
    str, StringConstraints(max_length=255, pattern=ATHENA_DATABASE_PATTERN)
]
RedshiftWorkgroup = Annotated[
    str, StringConstraints(max_length=64, pattern=REDSHIFT_WORKGROUP_PATTERN)
]
RedshiftCluster = Annotated[
    str, StringConstraints(max_length=63, pattern=REDSHIFT_CLUSTER_PATTERN)
]
RedshiftDatabase = Annotated[
    str, StringConstraints(max_length=127, pattern=REDSHIFT_DATABASE_PATTERN)
]
RedshiftDbUser = Annotated[
    str, StringConstraints(max_length=64, pattern=REDSHIFT_DB_USER_PATTERN)
]
DatabricksWorkspaceHost = Annotated[
    str,
    StringConstraints(
        max_length=MAX_DATABRICKS_WORKSPACE_HOST_CHARS,
        pattern=DATABRICKS_WORKSPACE_HOST_PATTERN,
    ),
]
DatabricksWarehouseId = Annotated[
    str,
    StringConstraints(
        max_length=MAX_DATABRICKS_ID_CHARS, pattern=DATABRICKS_WAREHOUSE_ID_PATTERN
    ),
]
DatabricksClientId = Annotated[
    str,
    StringConstraints(
        max_length=MAX_DATABRICKS_ID_CHARS, pattern=DATABRICKS_CLIENT_ID_PATTERN
    ),
]
DatabricksClientSecret = Annotated[
    str,
    StringConstraints(
        max_length=MAX_DATABRICKS_CLIENT_SECRET_CHARS,
        pattern=DATABRICKS_CLIENT_SECRET_PATTERN,
    ),
]

#: Seconds; the operator ceiling is checked by the service.
QueryTimeout = Annotated[StrictInt, Field(ge=10, le=86400)]
DATABRICKS_TIME_LIMIT_DESCRIPTION = (
    f"Seconds each statement may run, 10 to {databricks.WAIT_SECONDS}. "
    "Databricks is asked to cancel a statement still running at this limit, "
    f"so every statement must finish within {databricks.WAIT_SECONDS} seconds: "
    "use a serverless or already-running SQL warehouse, because time spent "
    "starting the warehouse counts."
)
DatabricksQueryTimeout = Annotated[
    StrictInt,
    Field(
        ge=10,
        le=databricks.WAIT_SECONDS,
        description=DATABRICKS_TIME_LIMIT_DESCRIPTION,
    ),
]
#: Bytes; Athena's workgroup cutoff cannot be lower than 10 MB.
BytesPerQuery = Annotated[StrictInt, Field(ge=10_000_000, le=10**15)]
RunsPerDay = Annotated[StrictInt, Field(ge=1, le=10_000)]

_FORBID = ConfigDict(extra="forbid")


class _Limits(BaseModel):
    model_config = _FORBID

    name: ConnectionName
    query_timeout_seconds: QueryTimeout = 300
    max_runs_per_day: RunsPerDay = 20


class _SnowflakeFields(_Limits):
    warehouse_type: Literal["snowflake"]
    account: SnowflakeAccount
    user: SnowflakeObject
    role: SnowflakeObject
    warehouse: SnowflakeObject


class _BigQueryFields(_Limits):
    warehouse_type: Literal["bigquery"]
    billing_project: BigQueryProject
    location: BigQueryLocation
    max_bytes_per_query: BytesPerQuery


class _AthenaFields(_Limits):
    warehouse_type: Literal["athena"]
    region: AwsRegion
    role_arn: RoleArn
    workgroup: AthenaWorkgroup
    database: AthenaDatabase
    max_bytes_per_query: BytesPerQuery


class _RedshiftFields(_Limits):
    """Serverless (``workgroup_name``) or provisioned (``cluster_identifier``
    and ``db_user``), never both.  A Redshift query is capped in time only,
    so there is no ``max_bytes_per_query``."""

    warehouse_type: Literal["redshift"]
    region: AwsRegion
    role_arn: RoleArn
    workgroup_name: Optional[RedshiftWorkgroup] = None
    cluster_identifier: Optional[RedshiftCluster] = None
    db_user: Optional[RedshiftDbUser] = None
    database: RedshiftDatabase

    @model_validator(mode="after")
    def _one_shape(self) -> "_RedshiftFields":
        if (self.workgroup_name is None) == (self.cluster_identifier is None):
            raise ValueError(
                "Name exactly one of workgroup_name (Serverless) and "
                "cluster_identifier (a provisioned cluster)."
            )
        if (self.cluster_identifier is None) != (self.db_user is None):
            raise ValueError(
                "db_user goes with cluster_identifier: a provisioned cluster "
                "needs it, and a Serverless workgroup takes none."
            )
        return self


class _DatabricksFields(_Limits):
    """A workspace hosted on AWS, its SQL warehouse, and the service principal
    the connection signs in as.  A Databricks query is capped in time only, so
    there is no ``max_bytes_per_query``."""

    model_config = _FORBID

    warehouse_type: Literal["databricks"]
    workspace_host: DatabricksWorkspaceHost
    warehouse_id: DatabricksWarehouseId
    client_id: DatabricksClientId
    query_timeout_seconds: DatabricksQueryTimeout = databricks.WAIT_SECONDS

    @field_validator("workspace_host", mode="before")
    @classmethod
    def _a_workspace_on_aws(cls, value: object) -> object:
        """Refuses a workspace hosted outside AWS, and any host the connector
        refuses, before the pattern is checked.  Returns *value* unchanged;
        the message never repeats it."""
        if not isinstance(value, str) or len(value) > (
            MAX_DATABRICKS_WORKSPACE_HOST_CHARS
        ):
            return value
        if value.strip().lower().rstrip(".").endswith(_OTHER_CLOUD_HOST_ENDINGS):
            raise ValueError(DATABRICKS_AWS_ONLY_MESSAGE)
        try:
            databricks.workspace_host(value)
        except WarehouseError:
            raise ValueError(DATABRICKS_HOST_MESSAGE) from None
        return value

    @field_validator("client_secret", check_fields=False)
    @classmethod
    def _not_a_personal_access_token(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and value.startswith(_PERSONAL_ACCESS_TOKEN_START):
            raise PydanticCustomError(
                "personal_access_token", DATABRICKS_PERSONAL_ACCESS_TOKEN_MESSAGE
            )
        return value


class SnowflakeConnectionCreate(_SnowflakeFields):
    """A Snowflake connection.  The platform generates the key pair."""


class BigQueryConnectionCreate(_BigQueryFields):
    """A BigQuery connection, with the service account's JSON key (write-only)."""

    service_account_json: ServiceAccountJson


class AthenaConnectionCreate(_AthenaFields):
    """An Amazon Athena connection.  It stores no secret."""


class RedshiftConnectionCreate(_RedshiftFields):
    """An Amazon Redshift connection.  It stores no secret."""


class DatabricksConnectionCreate(_DatabricksFields):
    """A Databricks connection, with the service principal's OAuth secret
    (write-only)."""

    client_secret: DatabricksClientSecret


ConnectionCreate = Annotated[
    Union[
        SnowflakeConnectionCreate,
        BigQueryConnectionCreate,
        AthenaConnectionCreate,
        RedshiftConnectionCreate,
        DatabricksConnectionCreate,
    ],
    Field(discriminator="warehouse_type"),
]


class SnowflakeConnectionUpdate(_SnowflakeFields):
    """``PUT /connections/{id}``: every non-secret field, as on create."""


class BigQueryConnectionUpdate(_BigQueryFields):
    """``PUT /connections/{id}``; a new key replaces the stored one, and
    leaving ``service_account_json`` out keeps it."""

    service_account_json: Optional[ServiceAccountJson] = None


class AthenaConnectionUpdate(_AthenaFields):
    """``PUT /connections/{id}`` for an Athena connection."""


class RedshiftConnectionUpdate(_RedshiftFields):
    """``PUT /connections/{id}`` for an Amazon Redshift connection."""


class DatabricksConnectionUpdate(_DatabricksFields):
    """``PUT /connections/{id}`` for a Databricks connection; a new
    ``client_secret`` replaces the stored one, and leaving it out keeps it.
    The host, client ID and secret are saved together: a body that changes
    ``workspace_host`` or ``client_id`` carries ``client_secret`` too."""

    client_secret: Optional[DatabricksClientSecret] = None


ConnectionUpdate = Annotated[
    Union[
        SnowflakeConnectionUpdate,
        BigQueryConnectionUpdate,
        AthenaConnectionUpdate,
        RedshiftConnectionUpdate,
        DatabricksConnectionUpdate,
    ],
    Field(discriminator="warehouse_type"),
]


class BigQueryConnectionTest(_BigQueryFields):
    """``POST /connections/test``: a BigQuery connection checked before it is
    saved.  The key is held in memory for the check and never stored."""

    service_account_json: ServiceAccountJson


class AthenaConnectionTest(_AthenaFields):
    """``POST /connections/test`` for an Athena connection."""


class DatabricksConnectionTest(_DatabricksFields):
    """``POST /connections/test``: a Databricks connection checked before it
    is saved.  The secret is held in memory for the check and never stored."""

    client_secret: DatabricksClientSecret


#: Snowflake has no test-before-save: its key pair is generated when the
#: connection is created, so there is nothing to sign in with before that.
#: Nor has Amazon Redshift: its role's trust policy names the external ID
#: generated when the connection is created, so a ``redshift`` body here is
#: refused with 422.
ConnectionTest = Annotated[
    Union[BigQueryConnectionTest, AthenaConnectionTest, DatabricksConnectionTest],
    Field(discriminator="warehouse_type"),
]
