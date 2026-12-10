"""The modules branch, seventh revision: OIDC client secrets stored encrypted.

Adds the column ``sso_configs.client_secret_ciphertext`` (``text``, NULL) when
it is absent, then, for every row of ``sso_configs`` whose ``client_secret`` is
not NULL: a non-empty value is encrypted into the new column and
``client_secret`` is set to NULL; an empty value is set to NULL. Rows without a
client secret (a SAML configuration, say) are not touched, and no other table
changes. ``client_secret`` itself stays, NULL on every row this release
writes; this revision does not drop it.

**The key is the one the API uses.** Fernet over HKDF-SHA256 of ``SECRET_KEY``
(no salt, 32 bytes, ``info`` :data:`_INFO`), written out here in
:func:`_derive` so that a later change to the application cannot move it.
``modules/backend/app/core/sso_secret.py`` derives the same key, and both are
pinned to one committed value by their unit tests. **Run this revision with
the deployment's ``SECRET_KEY``**: a secret encrypted under another key (an
upgrade run by hand without the deployment's environment, for one) cannot be
opened by the API, that configuration's OIDC sign-ins end with ``sso_failed``,
and its client secret must be entered again.

**One application import, and why.** Every other revision imports nothing from
the application. This one runs ``from backend.app.core.config import
settings`` inside :func:`upgrade` and :func:`downgrade`, and reads
``settings.SECRET_KEY`` and nothing else, for two reasons: ``settings``
resolves ``.env`` and the class default exactly as the API does, so the key
here is the API's in every install; and in the full profile, the only one
that runs this branch, ``env.py`` has already built ``settings`` (through
``require_modules_or_absent``), so the import validates nothing a migration
run did not validate before. It never imports ``sso_secret``.

**While both releases serve.** The previous release reads only
``client_secret``, which this revision empties, so between this upgrade and
the end of the traffic shift an OIDC sign-in served by the previous release
ends with ``sso_failed``; password and SAML sign-in are not affected. A client
secret saved through the previous release in that time lands in
``client_secret``; this release reads such a value in preference to the
encrypted one, and its next save of the configuration encrypts it.

**The one wait is bounded.** The revision takes ``ACCESS EXCLUSIVE`` on
``sso_configs`` explicitly, under ``SET LOCAL lock_timeout = '500ms'``
(``_LOCK_TIMEOUT``; never 0, which PostgreSQL reads as no timeout), so that
adding the column and every row's update wait for nothing more, and ends with
``SET LOCAL lock_timeout TO DEFAULT``. A lock timeout (SQLSTATE 55P03)
refuses the upgrade with ``_lock_refusal()``: nothing was applied, and running
the upgrade again is the whole remedy. The lock is held until the run
commits: ``upgrade heads`` runs every pending revision in one transaction
(``env.py`` sets no ``transaction_per_migration``), and alembic applies this
branch's revisions before the core chain's, so single sign-on waits through
the rest of the run and no SDK request does. The declared bound, 0.5 s, is
this revision's entry in ``backend/tests/unit/db/test_upgrade_lock_budget.py``.

**Each step runs only when it is needed.** The column is added only when
``pg_catalog`` shows it absent: a schema built by ``db/bootstrap.py``'s
``create_all`` already has it, and the transition tests rewind such a
schema's ``alembic_version`` and replay the branch. When ``sso_configs``
itself is absent (a core database opened by a full image, before the
module-table reconcile creates it from the model) the revision logs one line
and does nothing else.

**Offline mode is refused** in both directions: both read rows.

**The downgrade** puts back, into ``client_secret``, the secret of every row
whose ``client_secret`` is NULL and that has an encrypted one, then drops
``client_secret_ciphertext``. A row whose ``client_secret`` is not NULL keeps
that value, and its encrypted one is dropped unopened: the value there is the
newer of the two. It needs the same ``SECRET_KEY`` the secrets were encrypted
under. If any of the secrets it would put back cannot be opened (or is one
``client_secret`` cannot hold: longer than it, or with a U+0000 in it), it
refuses, names the configurations (at most :data:`_NAMED` ids), and changes
nothing: enter those configurations' client secrets again through the API,
then run the downgrade again. A lock it cannot take within the bound refuses
it too, with nothing changed. An error from the database on a write that
carries a client secret is replaced by one that names the configuration and
the SQLSTATE only, so that the statement's parameters are never printed.

Modules branch, extending ``modules_0006_saml_requests`` (written by hand for
``revision --head modules@head``). Nothing here touches a core table, so a
full checkout still has exactly two heads: this revision and the core head.

Revision ID: modules_0007_sso_client_secret
Revises: modules_0006_saml_requests
Create Date: 2026-12-01
"""

import base64
import logging
import os
from typing import List, Sequence, Tuple, Union

import sqlalchemy as sa
from alembic import op
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

# revision identifiers, used by Alembic.
revision: str = "modules_0007_sso_client_secret"
down_revision: Union[str, None] = "modules_0006_saml_requests"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# alembic.ini sets the ``alembic`` logger to INFO, so the line reaches stderr.
logger = logging.getLogger("alembic.runtime.migration")

# The schema name comes from the deployment's own environment, never from a
# request.
_SCHEMA = os.environ.get("POSTGRES_SCHEMA", "experimentation")

_TABLE = "sso_configs"
_COLUMN = "client_secret_ciphertext"
#: The column the previous release reads and writes.
_EARLIER = "client_secret"
#: What ``client_secret`` holds: ``varchar(1024)``.
_EARLIER_LENGTH = 1024

#: ``info`` of the key. Part of the stored data's format: never edited.
_INFO = b"controlvar-sso-client-secret-v1"

#: The bound on the one wait, in both directions. Never "0": PostgreSQL reads
#: 0 as no timeout at all.
_LOCK_TIMEOUT = "500ms"

_LOCK_NOT_AVAILABLE = "55P03"

#: How many configuration ids a downgrade refusal names.
_NAMED = 20

_OFFLINE_REFUSAL = (
    "modules_0007_sso_client_secret reads rows, in both directions, so it "
    "cannot be emitted as SQL; run it online (without --sql)."
)

_TABLE_ABSENT = (
    "modules_0007_sso_client_secret: %s.sso_configs is absent, so there is "
    "nothing to do; the table is created from the model, with the column."
)


def _pgcode(exc: BaseException) -> Union[str, None]:
    return getattr(getattr(exc, "orig", None), "pgcode", None)


def _lock_refusal() -> str:
    return "\n".join(
        [
            f"Refusing to upgrade schema {_SCHEMA}: modules_0007_sso_client_secret "
            f"could not take the lock it needs on {_SCHEMA}.{_TABLE}, because "
            f"another session held it (this step's bound is {_LOCK_TIMEOUT}).",
            "Nothing was applied: every revision of this upgrade was rolled "
            "back, and the database is still at the revisions it had before. "
            "Run the upgrade again.",
        ]
    )


def _downgrade_lock_refusal() -> str:
    return "\n".join(
        [
            f"Refusing to downgrade schema {_SCHEMA}: "
            f"modules_0007_sso_client_secret could not take the lock it needs "
            f"on {_SCHEMA}.{_TABLE}, because another session held it (this "
            f"step's bound is {_LOCK_TIMEOUT}).",
            "Nothing was changed: every revision of this downgrade was rolled "
            "back, and the database is still at the revisions it had before. "
            "Run the downgrade again.",
        ]
    )


def _unreadable_refusal(ids: List[str]) -> str:
    named = ", ".join(ids[:_NAMED])
    more = f", and {len(ids) - _NAMED} more" if len(ids) > _NAMED else ""
    return (
        "modules_0007_sso_client_secret: refusing to downgrade: the client "
        f"secret of {len(ids)} SSO configuration(s) cannot be put back with "
        f"this SECRET_KEY ({named}{more}). Enter the client secret of each of "
        "those configurations again through the API, then run the downgrade "
        "again; or run it with the SECRET_KEY the deployment uses. Nothing "
        "was changed."
    )


def _write_refusal(config_id: str, sqlstate: Union[str, None]) -> str:
    return (
        "modules_0007_sso_client_secret: the downgrade stopped: the database "
        f"refused the write that puts back the client secret of SSO "
        f"configuration {config_id} (SQLSTATE {sqlstate or 'unknown'}). "
        "Nothing was changed: every revision of this downgrade was rolled "
        "back. Run the downgrade again."
    )


def _derive(secret_key: str) -> bytes:
    """The 32-byte key for *secret_key*: HKDF-SHA256, no salt, ``info``
    :data:`_INFO`. Pure: it reads nothing but its argument."""
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=_INFO,
    ).derive(secret_key.encode("utf-8"))


def _fernet(secret_key: str) -> Fernet:
    return Fernet(base64.urlsafe_b64encode(_derive(secret_key)))


def _table_exists() -> bool:
    """Whether ``sso_configs`` is a table of the schema, from the catalog."""
    found = op.get_bind().execute(
        sa.text(
            "SELECT 1 FROM pg_catalog.pg_class c "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = :schema AND c.relname = :table AND c.relkind = 'r'"
        ),
        {"schema": _SCHEMA, "table": _TABLE},
    )
    return found.first() is not None


def _column_exists() -> bool:
    """Whether ``sso_configs`` has the new column, from the catalog."""
    found = op.get_bind().execute(
        sa.text(
            "SELECT 1 FROM pg_catalog.pg_attribute a "
            "JOIN pg_catalog.pg_class c ON c.oid = a.attrelid "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = :schema AND c.relname = :table "
            "AND a.attname = :column AND a.attnum > 0 AND NOT a.attisdropped"
        ),
        {"schema": _SCHEMA, "table": _TABLE, "column": _COLUMN},
    )
    return found.first() is not None


def _lock_table(refusal: str) -> None:
    """Take ``ACCESS EXCLUSIVE`` on ``sso_configs`` within the bound.

    The revision's one wait: with this lock held, nothing after it waits for
    another session. A lock timeout becomes *refusal*; any other error is
    raised as it was. The caller puts ``lock_timeout`` back.
    """
    bind = op.get_bind()
    bind.execute(sa.text(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'"))  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text
    try:
        # _SCHEMA comes from the deployment's environment; the table is a
        # module constant.
        bind.execute(
            sa.text(  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text
                f'LOCK TABLE "{_SCHEMA}"."{_TABLE}" IN ACCESS EXCLUSIVE MODE'
            )
        )
    except sa.exc.OperationalError as exc:
        if _pgcode(exc) == _LOCK_NOT_AVAILABLE:
            raise RuntimeError(refusal) from None
        raise


def _reset_lock_timeout() -> None:
    op.get_bind().execute(sa.text("SET LOCAL lock_timeout TO DEFAULT"))


def _encrypt_rows(fernet: Fernet) -> None:
    """Move every stored ``client_secret`` into the new column, encrypted."""
    bind = op.get_bind()
    rows = bind.execute(
        sa.text(  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text
            f'SELECT id, {_EARLIER} FROM "{_SCHEMA}"."{_TABLE}" '  # nosec B608 - the schema is the deployment's POSTGRES_SCHEMA and the other names are module constants; the statement takes no value
            f"WHERE {_EARLIER} IS NOT NULL ORDER BY id"
        )
    ).all()
    for config_id, secret in rows:
        if secret == "":
            bind.execute(
                sa.text(  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text
                    f'UPDATE "{_SCHEMA}"."{_TABLE}" SET {_EARLIER} = NULL '  # nosec B608 - the schema is the deployment's POSTGRES_SCHEMA and the other names are module constants; the id is bound
                    "WHERE id = :id"
                ),
                {"id": config_id},
            )
            continue
        token = fernet.encrypt(secret.encode("utf-8")).decode("ascii")
        bind.execute(
            sa.text(  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text
                f'UPDATE "{_SCHEMA}"."{_TABLE}" '  # nosec B608 - the schema is the deployment's POSTGRES_SCHEMA and the other names are module constants; the token and the id are bound
                f"SET {_COLUMN} = :token, {_EARLIER} = NULL WHERE id = :id"
            ),
            {"token": token, "id": config_id},
        )


def upgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError(_OFFLINE_REFUSAL)
    if not _table_exists():
        logger.info(_TABLE_ABSENT, _SCHEMA)
        return

    from backend.app.core.config import settings

    fernet = _fernet(settings.SECRET_KEY)
    _lock_table(_lock_refusal())
    if not _column_exists():
        op.add_column(
            _TABLE, sa.Column(_COLUMN, sa.Text(), nullable=True), schema=_SCHEMA
        )
    _encrypt_rows(fernet)
    _reset_lock_timeout()


def _restorable(fernet: Fernet) -> Tuple[List[Tuple[object, str]], List[str]]:
    """The rows the downgrade puts back, as ``(id, secret)``, and the ids of
    those whose secret cannot be put back.

    Only rows whose ``client_secret`` is NULL are read: a row with a value
    there keeps it, and its encrypted value is never opened.
    """
    rows = (
        op.get_bind()
        .execute(
            sa.text(  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text
                f'SELECT id, {_COLUMN} FROM "{_SCHEMA}"."{_TABLE}" '  # nosec B608 - the schema is the deployment's POSTGRES_SCHEMA and the other names are module constants; the statement takes no value
                f"WHERE {_EARLIER} IS NULL AND {_COLUMN} IS NOT NULL ORDER BY id"
            )
        )
        .all()
    )
    restored: List[Tuple[object, str]] = []
    refused: List[str] = []
    for config_id, token in rows:
        try:
            secret = fernet.decrypt(token.encode("ascii")).decode("utf-8")
        except (InvalidToken, UnicodeError, ValueError, TypeError):
            refused.append(str(config_id))
            continue
        if len(secret) > _EARLIER_LENGTH or "\x00" in secret:
            refused.append(str(config_id))
            continue
        restored.append((config_id, secret))
    return restored, refused


def downgrade() -> None:
    """Puts each client secret back into ``sso_configs.client_secret`` and
    drops ``client_secret_ciphertext``. Refuses, with nothing changed, while
    any secret it would put back cannot be opened with this ``SECRET_KEY``:
    it names those configurations. A lock it cannot take refuses it too."""
    if op.get_context().as_sql:
        raise RuntimeError(_OFFLINE_REFUSAL)
    if not _table_exists() or not _column_exists():
        return

    from backend.app.core.config import settings

    fernet = _fernet(settings.SECRET_KEY)
    _lock_table(_downgrade_lock_refusal())
    restored, refused = _restorable(fernet)
    if refused:
        raise RuntimeError(_unreadable_refusal(refused))
    bind = op.get_bind()
    for config_id, secret in restored:
        failed, sqlstate = False, None
        try:
            bind.execute(
                sa.text(  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text
                    f'UPDATE "{_SCHEMA}"."{_TABLE}" SET {_EARLIER} = :secret WHERE id = :id'  # nosec B608 - the schema is the deployment's POSTGRES_SCHEMA and the other names are module constants; the client secret and the id are bound
                ),
                {"secret": secret, "id": config_id},
            )
        except sa.exc.DBAPIError as exc:
            # The database's own error would print the statement's
            # parameters, and one of them is the client secret: keep the
            # SQLSTATE and nothing else of it.
            failed, sqlstate = True, _pgcode(exc)
        if failed:
            # Raised after the handler has ended, so that the error names the
            # configuration and the SQLSTATE and holds no other error: not as
            # its cause and not as its context.
            raise RuntimeError(_write_refusal(str(config_id), sqlstate))
    op.drop_column(_TABLE, _COLUMN, schema=_SCHEMA)
    _reset_lock_timeout()
