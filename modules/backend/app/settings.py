"""The modules' settings, kept out of the core ``Settings`` (issue #91).

A core deployment that set ``ENVIRONMENT=production`` used to refuse to start
unless it also supplied ``AUDIT_HMAC_KEY`` and ``SSO_STATE_SECRET`` -- two
secrets only the modules read, one of which nothing read.  The fields that
only module code reads live here instead, on :class:`ModulesSettings`, which
``modules.register(hooks)`` builds and validates as its first step: a
placeholder audit key in staging or production is still refused, but by the
modules' registration, so it can only ever stop a full-profile deployment.

What lives here, by manifest group:

* group 3, signed audit: ``AUDIT_HMAC_KEY`` and its hardening validator.  The
  retention windows (``AUDIT_RETENTION_DAYS_*``) stay core -- the core
  ``AuditLogService`` reads them.
* group 2, HIPAA: ``PHI_ENCRYPTION_KEY`` and ``HIPAA_*``.
* group 4, SSO: ``OIDC_*``.  ``SSO_ENABLED`` and ``SSO_STATE_SECRET`` are
  gone: nothing read either.  ``SAML_SP_ENTITY_ID`` and ``SAML_SP_ACS_URL``
  are gone too: each SAML configuration's entity ID and ACS URL are built
  from the core ``PUBLIC_BASE_URL``.  A deployment that still sets either
  starts, and logs one warning per name (:data:`REMOVED_SETTINGS`).
* group 8, real-time counters: ``DYNAMODB_COUNTERS_TABLE``, read by
  ``DynamoDBCounterService`` when no table name is passed to it.
* group 9, ETL: ``GLUE_*``.
* stored credentials: ``WAREHOUSE_CREDENTIALS_KEYS``, the Fernet keys
  ``modules.backend.app.core.credential_crypto`` encrypts stored credentials
  with.  Optional; when set in staging or production it must be well formed.
* warehouse calls: ``WAREHOUSE_MAX_CONCURRENT_JOBS`` and
  ``WAREHOUSE_MAX_CONCURRENT_RUNS``, the size of the warehouse executor
  (``modules.backend.app.warehouse.executor``) and its per-organisation cap;
  ``WAREHOUSE_MAX_QUERY_TIMEOUT_SECONDS``, ``WAREHOUSE_MAX_BYTES_PER_QUERY``
  and ``WAREHOUSE_MAX_RUNS_PER_DAY``, the ceilings a connection's own limits
  may not exceed.

Module code reads them as ``from modules.backend.app.settings import
settings`` -- the same shape as the core singleton, so a test patches
``<module>.settings`` exactly as before.  Core fields (``AWS_REGION``,
``SECRET_KEY``, ...) are still read from ``backend.app.core.config.settings``.

``ENVIRONMENT`` is mirrored from the core singleton rather than resolved again
from the process environment, so the two can never disagree on whether
hardening applies (the core resolver also honours the legacy ``APP_ENV``).
The dotenv file is taken from the same place
(:func:`backend.app.core.config.env_file_for_environment`), so these settings
are read from ``.env.dev``/``.env.test``/``.env.prod`` exactly as they were
while they lived on the core class.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from pydantic import Field, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from backend.app.core.config import (
    _MIN_SECRET_KEY_LENGTH,
    EnvironmentName,
    _hardening_required,
    _secret_is_placeholder,
    canonical_environment,
    env_file_for_environment,
)
from backend.app.core.settings_rules import credential_keys_error

logger = logging.getLogger(__name__)

#: Settings this class had and no longer reads, each with what replaced it.
#: ``extra="ignore"`` keeps a deployment that still sets one starting;
#: :func:`warn_about_removed_settings` logs one WARNING per name it finds,
#: never the value.
REMOVED_SETTINGS: Dict[str, str] = {
    name: (
        f"{name} is set but no longer read, and is ignored: each SAML "
        "configuration's entity ID and ACS URL now come from PUBLIC_BASE_URL. "
        "See 'What to Register with the Identity Provider' in docs/auth/sso.md."
    )
    for name in ("SAML_SP_ENTITY_ID", "SAML_SP_ACS_URL")
}


def removed_settings_present(env_file: Optional[str]) -> List[str]:
    """The :data:`REMOVED_SETTINGS` names set in the environment or in *env_file*.

    The two places these settings were read from: the process environment,
    and the dotenv file, read relative to the working directory as
    pydantic-settings reads it. Set means present, even empty.
    """
    in_file: Dict[str, Any] = {}
    if env_file and Path(env_file).is_file():
        try:
            from dotenv import dotenv_values
        except ImportError:  # pragma: no cover - a pydantic-settings dependency
            dotenv_values = None
        if dotenv_values is not None:
            in_file = dict(dotenv_values(env_file))
    return [name for name in REMOVED_SETTINGS if name in os.environ or name in in_file]


def warn_about_removed_settings(env_file: Optional[str]) -> None:
    """One WARNING per removed setting that is still set; it names, never shows."""
    for name in removed_settings_present(env_file):
        logger.warning(REMOVED_SETTINGS[name])


class ModulesSettings(BaseSettings):
    """Settings only module code reads.  See the module docstring."""

    #: Mirrors the core ``settings.ENVIRONMENT``; declared first so the
    #: hardening validators below can read it from ``info.data``.
    ENVIRONMENT: EnvironmentName = "development"

    # Compliance audit signing (EP-033)
    AUDIT_HMAC_KEY: str = "dev-audit-key-change-in-production"

    # EP-050: HIPAA Compliance settings
    PHI_ENCRYPTION_KEY: Optional[str] = None
    HIPAA_ENABLED: bool = False
    HIPAA_ALLOWED_REGIONS: List[str] = ["us-east-1", "us-west-2"]
    HIPAA_AUDIT_LOG_RETENTION_YEARS: int = 6

    # P2-B: real-time DynamoDB counters
    DYNAMODB_COUNTERS_TABLE: str = "experiment-counters"

    # Glue / ETL settings (P3-A)
    GLUE_ETL_JOB_NAME: str = "experimentation-events-etl"
    GLUE_METRICS_JOB_NAME: str = "experimentation-metrics-etl"
    GLUE_DATABASE: str = "experimentation"
    GLUE_EVENTS_TABLE: str = "raw_events"
    GLUE_CRAWLER_NAME: str = "experimentation-crawler"

    # SSO / OIDC settings (EP-037). SAML has none: see REMOVED_SETTINGS.
    OIDC_GOOGLE_CLIENT_ID: str = ""
    OIDC_GOOGLE_CLIENT_SECRET: str = ""
    OIDC_GITHUB_CLIENT_ID: str = ""
    OIDC_GITHUB_CLIENT_SECRET: str = ""
    OIDC_MICROSOFT_CLIENT_ID: str = ""
    OIDC_MICROSOFT_CLIENT_SECRET: str = ""

    #: Operator-provided Fernet keys for encrypting stored credentials, as a
    #: comma-separated list, newest first: the first key encrypts, every key
    #: decrypts, so a new key is added in front and an old one removed once
    #: nothing is encrypted under it.  Optional at boot; a feature that needs
    #: it refuses at use while it is unset
    #: (``credential_crypto.CredentialKeysUnavailable``).
    WAREHOUSE_CREDENTIALS_KEYS: Optional[str] = None

    #: Threads in the warehouse executor, per process: how many warehouse
    #: calls may run at once.  A call that finds every thread taken is refused
    #: at once (429 ``warehouse_busy``); it never waits for one.
    WAREHOUSE_MAX_CONCURRENT_JOBS: int = Field(default=4, ge=1, le=32)
    #: Of those, how many analyses and previews one organisation (today: this
    #: deployment) may have running at once.  Connection tests are not counted.
    WAREHOUSE_MAX_CONCURRENT_RUNS: int = Field(default=2, ge=1, le=32)
    #: The highest ``query_timeout_seconds`` a warehouse connection may set.
    WAREHOUSE_MAX_QUERY_TIMEOUT_SECONDS: int = Field(default=1800, ge=10, le=86400)
    #: The highest ``max_bytes_per_query`` a BigQuery or Athena connection may
    #: set (default 200 GiB).
    WAREHOUSE_MAX_BYTES_PER_QUERY: int = Field(
        default=214_748_364_800, ge=10_000_000, le=10**15
    )
    #: The highest ``max_runs_per_day`` a warehouse connection may set.
    WAREHOUSE_MAX_RUNS_PER_DAY: int = Field(default=200, ge=1, le=10_000)

    model_config = SettingsConfigDict(
        case_sensitive=True,
        # A setting that is not a field, a removed one included, is ignored
        # rather than refused, so the API still starts.
        extra="ignore",
        # A refused configuration names the setting, never its value.
        hide_input_in_errors=True,
    )

    @field_validator("ENVIRONMENT", mode="before")
    @classmethod
    def canonicalise_environment(cls, v: Any) -> Any:
        """Accept the legacy ``dev``/``prod`` spellings, as the core class does."""
        return canonical_environment(v)

    @field_validator("AUDIT_HMAC_KEY")
    @classmethod
    def validate_audit_hmac_key(cls, v: str, info: ValidationInfo) -> str:
        """
        Reject the dev default AUDIT_HMAC_KEY in staging/production.

        This key signs SOC 2 / ISO 27001 compliance audit log integrity proofs
        (HMAC-SHA256). Shipping the default in prod makes all audit signatures
        forgeable and breaks compliance attestations.
        """
        if _hardening_required(info):
            if _secret_is_placeholder(v) or len(v) < _MIN_SECRET_KEY_LENGTH:
                raise ValueError(
                    f"AUDIT_HMAC_KEY must be at least {_MIN_SECRET_KEY_LENGTH} characters "
                    "and must not be the dev default in staging/production. "
                    'Generate one with: python -c "import secrets; print(secrets.token_hex(32))"'
                )
        return v

    @field_validator("WAREHOUSE_CREDENTIALS_KEYS")
    @classmethod
    def validate_credentials_keys(
        cls, v: Optional[str], info: ValidationInfo
    ) -> Optional[str]:
        """Refuse a malformed or placeholder key list in staging/production.

        Absent is allowed everywhere.  In development and test a malformed
        value is not refused here; ``credential_crypto`` refuses it at use.
        The message names the setting and the entry's position, never a key.
        """
        if _hardening_required(info):
            error = credential_keys_error(v)
            if error:
                raise ValueError(error)
        return v


def build_modules_settings() -> ModulesSettings:
    """A fresh, validated :class:`ModulesSettings` for this process.

    ``ENVIRONMENT`` comes from the core singleton (see the module docstring),
    and so does the dotenv file: ``env_file_for_environment()`` answers with
    the very file the core settings class for that environment reads
    (``.env.dev`` / ``.env.test`` / ``.env.prod``), which is the mechanism
    ``docs/getting-started/environment-setup.md`` documents for production.
    Without it every setting that moved off the core class -- AUDIT_HMAC_KEY,
    PHI_ENCRYPTION_KEY, the OIDC/SAML/HIPAA ones -- would quietly
    stop being read from those files and fall back to its dev default.

    Raises ``pydantic.ValidationError`` when a hardened environment carries a
    placeholder secret.  Logs one WARNING per removed setting still set
    (:func:`warn_about_removed_settings`): the registration builds this once
    per process, at start-up.
    """
    from backend.app.core.config import settings as core_settings

    env_file = env_file_for_environment(core_settings.ENVIRONMENT)
    built = ModulesSettings(
        ENVIRONMENT=core_settings.ENVIRONMENT,
        _env_file=env_file,
    )
    warn_about_removed_settings(env_file)
    return built


_instance: Optional[ModulesSettings] = None


def load_modules_settings(force: bool = False) -> ModulesSettings:
    """Build the process-wide instance once (``force`` rebuilds it) and return it.

    ``modules.register(hooks)`` calls this first, so that a validation failure is
    the registration's failure -- caught and logged by ``modules_loader``, and a
    reason for the schema builders to refuse -- rather than an import-time
    crash of whichever module happened to be imported first.
    """
    global _instance
    if _instance is None or force:
        _instance = build_modules_settings()
    return _instance


def __getattr__(name: str) -> Any:
    """``from modules.backend.app.settings import settings`` -- the process-wide instance.

    Resolved lazily (PEP 562) so importing this module never builds the
    settings behind the registration's back; the modules bind the name at
    their own import, which ``register(hooks)`` triggers after it has
    validated the settings itself.
    """
    if name == "settings":
        return load_modules_settings()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "ModulesSettings",
    "build_modules_settings",
    "load_modules_settings",
]
