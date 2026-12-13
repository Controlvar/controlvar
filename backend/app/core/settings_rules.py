"""The rules the settings enforce, with no settings object behind them.

``backend.app.core.config`` builds its settings when it is imported, so
importing it in a deployment with a bad secret raises before the importer can
do anything else.  The container's start-up check
(``backend.app.core.preflight``) has to apply the *same* rules to an
environment that may be that deployment, so the rules live here, in a module
whose import does nothing but define them.  ``config.py`` and
``modules/backend/app/settings.py`` use these definitions, so the start-up
check and the settings cannot disagree about what a placeholder is.

Standard library only: this is imported by a process that has not yet
decided whether the environment is fit to start.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

#: Minimum length of SECRET_KEY and AUDIT_HMAC_KEY in staging/production.
MIN_SECRET_KEY_LENGTH = 32

#: Minimum length of FIRST_SUPERUSER_PASSWORD in staging/production.
MIN_SUPERUSER_PASSWORD_LENGTH = 8

#: Environments that must not run with placeholder secrets or demo passwords.
HARDENED_ENVIRONMENTS: tuple = ("staging", "production")

#: The canonical environment names.
CANONICAL_ENVIRONMENTS: tuple = ("development", "test", "staging", "production")

#: Environments in which a weak first-administrator password is accepted, and
#: then only when ENVIRONMENT was set rather than defaulted.
WEAK_SUPERUSER_PASSWORD_ENVIRONMENTS: tuple = ("development", "test")

#: What the API says, and then stops, when ENVIRONMENT was never set.
ENVIRONMENT_NOT_SET_MESSAGE = (
    "ENVIRONMENT is not set: set it to development, test, staging or "
    "production before starting the API."
)

#: What the bootstrap says when it will not create the first administrator.
WEAK_FIRST_SUPERUSER_PASSWORD_MESSAGE = (
    "FIRST_SUPERUSER_PASSWORD is a well-known default or shorter than "
    f"{MIN_SUPERUSER_PASSWORD_LENGTH} characters, which is accepted only with "
    "ENVIRONMENT=development or ENVIRONMENT=test. Set a stronger "
    "FIRST_SUPERUSER_PASSWORD, or set ENVIRONMENT."
)

#: The most bcrypt will hash: it refuses a longer password outright.
MAX_PASSWORD_BYTES = 72

#: What the bootstrap says when the first administrator's password is too long
#: to hash. Checked only where that administrator is created, never on the
#: settings: a running deployment whose users table is populated ignores the
#: setting and must keep starting whatever it holds.
LONG_FIRST_SUPERUSER_PASSWORD_MESSAGE = (
    "FIRST_SUPERUSER_PASSWORD is too long: it must be at most "
    f"{MAX_PASSWORD_BYTES} bytes when encoded as UTF-8 (a character outside "
    "ASCII takes two to four). Set a shorter FIRST_SUPERUSER_PASSWORD."
)

#: The same, for a value that has no UTF-8 encoding at all. Fixed text: the
#: value itself is never repeated.
UNENCODABLE_FIRST_SUPERUSER_PASSWORD_MESSAGE = (
    "FIRST_SUPERUSER_PASSWORD cannot be encoded as UTF-8. Set a "
    "FIRST_SUPERUSER_PASSWORD of at most "
    f"{MAX_PASSWORD_BYTES} bytes when encoded as UTF-8."
)

#: Legacy spelling -> canonical spelling.
LEGACY_ENVIRONMENT_ALIASES: Dict[str, str] = {
    "dev": "development",
    "prod": "production",
    # The AWS demo stack (`ENVIRONMENT=demo cdk deploy`, infrastructure/cdk/
    # app.py) runs with APP_ENV=demo: a public, seeded development-grade
    # deployment.
    "demo": "development",
}

#: The dotenv file each environment's settings class reads.
ENV_FILES: Dict[str, str] = {
    "development": ".env.dev",
    "test": ".env.test",
    "staging": ".env.prod",
    "production": ".env.prod",
}

# Placeholder secrets that ship in the repository (class defaults,
# docker-compose.yml, .env.example) or are otherwise well known.  Any secret
# equal to one of these, or starting with one of the prefixes, is refused in
# HARDENED_ENVIRONMENTS regardless of its length.
PLACEHOLDER_SECRETS: frozenset = frozenset(
    {
        "",
        "secret",
        "changeme",
        "change-me",
        "password",
        "supersecret",
        "default-secret-key-for-testing",
        "development_secret_key_change_in_production",
        "dev-audit-key-change-in-production",
    }
)
PLACEHOLDER_SECRET_PREFIXES: tuple = (
    "dev-only-",
    "dev-audit-",
    "development_secret",
    "default-secret",
    "ci-only-",
    "test-",
)

#: First-administrator passwords refused in staging/production whatever their
#: length.  ``Demo1234!`` is the seeded demo password and appears in the
#: public docs and docker-compose.yml.  Compared lower-cased.
WEAK_SUPERUSER_PASSWORDS: frozenset = frozenset(
    {"admin", "password", "changeme", "admin123", "", "demo1234!"}
)

#: The example PUBLIC_BASE_URL every message gives: the dashboard's URL, which
#: is also where the API is served (under /api).  Never an ``api.`` host.
PUBLIC_BASE_URL_EXAMPLE = "https://controlvar.example.com"


#: The strings pydantic's ``bool`` reads as False (case-insensitive, exact).
#: backend/tests/unit/core/test_settings_rules_testing_flag.py pins this
#: against pydantic itself.
_FALSE_WORDS: frozenset = frozenset({"0", "off", "f", "false", "n", "no"})


def testing_flag_is_set(value: Optional[str]) -> bool:
    """Whether a raw ``TESTING`` value turns the test runner's flag on.

    Unset or empty is off, and so is anything pydantic's ``bool`` reads as
    False (``0``, ``off``, ``f``, ``false``, ``n``, ``no``, in any case).
    Everything else is on: what pydantic reads as True (``1``, ``true``,
    ``on``, ``t``, ``y``, ``yes``, in any case) and, failing closed, any other
    non-empty value, such as ``" true"`` or ``enabled``.
    """
    if value is None or value == "":
        return False
    return value.lower() not in _FALSE_WORDS


def testing_refusal(environment: Any, testing: Optional[str]) -> Optional[str]:
    """The refusal for ``TESTING`` with a staging/production environment, or None.

    *environment* is the canonical name; *testing* the raw ``TESTING`` value
    from the process environment. The settings (``config.Settings``) raise
    with this message and the container's start-up check prints it, so the
    two cannot disagree.
    """
    if environment not in HARDENED_ENVIRONMENTS or not testing_flag_is_set(testing):
        return None
    return (
        f"TESTING is for the test runner and cannot be combined with "
        f"ENVIRONMENT={environment}. Remove TESTING from this deployment's "
        "configuration."
    )


def secret_is_placeholder(value: Optional[str]) -> bool:
    """True when *value* is a committed/well-known placeholder secret."""
    normalised = (value or "").strip().lower()
    if normalised in PLACEHOLDER_SECRETS:
        return True
    return any(normalised.startswith(prefix) for prefix in PLACEHOLDER_SECRET_PREFIXES)


#: The setting that holds the keys stored credentials are encrypted with.
CREDENTIAL_KEYS_SETTING = "WAREHOUSE_CREDENTIALS_KEYS"

#: How to make one key, given in every message about the setting.
GENERATE_FERNET_KEY = (
    "Generate one with: python -c "
    '"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"'
)


def split_key_list(value: Optional[str]) -> List[str]:
    """The entries of a comma-separated key list, stripped; ``[]`` when blank."""
    if value is None or not value.strip():
        return []
    return [entry.strip() for entry in value.split(",")]


def fernet_key_is_well_formed(key: str) -> bool:
    """Whether *key* is 32 bytes in URL-safe base64, as Fernet requires.

    Stricter than ``Fernet()`` itself, which discards characters outside the
    alphabet before decoding: anything this accepts, ``Fernet()`` accepts.
    """
    try:
        decoded = base64.b64decode(key.encode("ascii"), altchars=b"-_", validate=True)
    except (binascii.Error, UnicodeEncodeError, ValueError):
        return False
    return len(decoded) == 32


def credential_keys_error(value: Optional[str]) -> Optional[str]:
    """Why *value* is not a usable ``WAREHOUSE_CREDENTIALS_KEYS``, or ``None``.

    Blank or absent is not an error here: the setting is optional, and a
    feature that needs it refuses at use.  A value that is set must be a
    comma-separated list of Fernet keys with no empty entry and no published
    placeholder.  The message names the setting and the position of the bad
    entry, never a key.
    """
    entries = split_key_list(value)
    if not entries:
        return None
    for position, entry in enumerate(entries, start=1):
        if not entry:
            return (
                f"{CREDENTIAL_KEYS_SETTING} has an empty entry (key {position}). "
                "It is a comma-separated list of Fernet keys, newest first."
            )
        if secret_is_placeholder(entry):
            return (
                f"{CREDENTIAL_KEYS_SETTING} key {position} is a published placeholder. "
                f"{GENERATE_FERNET_KEY}"
            )
        if not fernet_key_is_well_formed(entry):
            return (
                f"{CREDENTIAL_KEYS_SETTING} key {position} is not a Fernet key "
                f"(32 bytes, URL-safe base64). {GENERATE_FERNET_KEY}"
            )
    return None


#: The setting that names the roles whose local accounts must use two-step
#: sign-in (#1812).
TWO_FACTOR_ROLES_SETTING = "LOCAL_AUTH_2FA_REQUIRED_ROLES"

#: The role names it takes, exactly as the API writes them (``UserRole``'s
#: names; ``backend/tests/unit/core/test_two_factor_required_roles.py`` holds
#: the two equal).
TWO_FACTOR_ROLE_NAMES: tuple = ("ADMIN", "DEVELOPER", "ANALYST", "VIEWER")

_TWO_FACTOR_ROLES_HOW = (
    "Write one or more of the role names ADMIN, DEVELOPER, ANALYST, VIEWER, in "
    "capitals and comma-separated (ADMIN,DEVELOPER), or leave it empty to "
    "require two-step sign-in for no role."
)


def parse_two_factor_roles(value: Any) -> List[str]:
    """``LOCAL_AUTH_2FA_REQUIRED_ROLES`` as a list of role names.

    Unset (``None``), empty and blank all mean no role: Compose passes an
    unset ``${LOCAL_AUTH_2FA_REQUIRED_ROLES:-}`` as ``""``. Otherwise the value
    is split on commas, each entry is trimmed, and every entry must be one of
    ``TWO_FACTOR_ROLE_NAMES`` exactly: an empty entry (``ADMIN,``,
    ``,ADMIN``), lower case (``admin``) or a misspelling (``ADMNI``) raises
    ``ValueError`` naming the entry and the four names, so a typo stops the
    API starting instead of meaning "no role". Empty entries are never
    dropped. A list (not the environment's form) is checked entry by entry.
    A name given twice counts once.
    """
    if value is None:
        return []
    if isinstance(value, str):
        if not value.strip():
            return []
        entries: List[Any] = value.split(",")
    elif isinstance(value, (list, tuple)):
        entries = list(value)
    else:
        raise ValueError(
            f"{TWO_FACTOR_ROLES_SETTING} must be a comma-separated list of role "
            f"names. {_TWO_FACTOR_ROLES_HOW}"
        )
    shown = value if isinstance(value, str) else ",".join(str(e) for e in entries)
    roles: List[str] = []
    for raw in entries:
        entry = raw.strip() if isinstance(raw, str) else raw
        if entry == "":
            raise ValueError(
                f"{TWO_FACTOR_ROLES_SETTING}={shown[:200]!r} has an empty entry. "
                f"{_TWO_FACTOR_ROLES_HOW}"
            )
        if entry not in TWO_FACTOR_ROLE_NAMES:
            raise ValueError(
                f"{TWO_FACTOR_ROLES_SETTING} entry {str(entry)[:100]!r} is not a role. "
                f"{_TWO_FACTOR_ROLES_HOW}"
            )
        if entry not in roles:
            roles.append(entry)
    return roles


def two_factor_roles_error(value: Optional[str]) -> Optional[str]:
    """Why *value* is not a usable ``LOCAL_AUTH_2FA_REQUIRED_ROLES``, or
    ``None`` (the start-up check's form of :func:`parse_two_factor_roles`)."""
    try:
        parse_two_factor_roles(value)
    except ValueError as exc:
        return str(exc)
    return None


#: The setting that turns on deleting ended experiments' assignments and
#: events by age (#2042, beta): a number of days, off by default.
RETENTION_DAYS_SETTING = "EVENT_AND_ASSIGNMENT_RETENTION_DAYS"

#: The fewest and the most days it accepts. 0 is off.
RETENTION_MIN_DAYS = 90
RETENTION_MAX_DAYS = 3650

#: Two to four ASCII digits, the first not 0, matched whole (``fullmatch``):
#: ``int()`` would also take a sign, spaces, underscores, leading zeros and
#: other scripts' digits, and ``$`` a trailing newline.
_RETENTION_DAYS_VALUE = re.compile(r"[1-9][0-9]{1,3}")


def retention_days_refusal(value: Any) -> str:
    """The one sentence a refused ``EVENT_AND_ASSIGNMENT_RETENTION_DAYS`` gets,
    from the start-up check and from the settings alike: the value as typed,
    cut at 200 characters."""
    shown = value if isinstance(value, str) else str(value)
    return (
        f"{RETENTION_DAYS_SETTING}={shown[:200]!r} is not accepted. Write a whole "
        f"number of days from {RETENTION_MIN_DAYS} to {RETENTION_MAX_DAYS}, in "
        "digits 0-9, or leave it empty (or 0) to delete nothing by age. What it "
        "deletes cannot be restored without a backup."
    )


def parse_retention_days(value: Any) -> int:
    """``EVENT_AND_ASSIGNMENT_RETENTION_DAYS`` as a number of days; 0 is off.

    Off: unset (``None``), empty, only ASCII spaces, or ``0``. Compose passes
    an unset ``${EVENT_AND_ASSIGNMENT_RETENTION_DAYS:-}`` as ``""``. On: two
    to four digits 0-9 with no leading zero, from 90 to 3650, and nothing
    else around them. Anything else raises ``ValueError`` with
    :func:`retention_days_refusal`: ``' 90 '``, ``+90``, ``9_0``, ``90.0``,
    ``0090``, other scripts' digits, ``89`` and ``3651`` among them. An
    integer (not the environment's form) is read as its digits.
    """
    if value is None:
        return 0
    if isinstance(value, int) and not isinstance(value, bool):
        text = str(value)
    elif isinstance(value, str):
        text = value
    else:
        raise ValueError(retention_days_refusal(value))
    if text.strip(" ") == "" or text == "0":
        return 0
    if _RETENTION_DAYS_VALUE.fullmatch(text):
        days = int(text)
        if RETENTION_MIN_DAYS <= days <= RETENTION_MAX_DAYS:
            return days
    raise ValueError(retention_days_refusal(value))


def retention_days_error(value: Optional[str]) -> Optional[str]:
    """Why *value* is not a usable ``EVENT_AND_ASSIGNMENT_RETENTION_DAYS``, or
    ``None`` (the start-up check's form of :func:`parse_retention_days`)."""
    try:
        parse_retention_days(value)
    except ValueError as exc:
        return str(exc)
    return None


def secret_is_weak(value: Optional[str]) -> bool:
    """A SECRET_KEY or AUDIT_HMAC_KEY that staging/production refuse."""
    return secret_is_placeholder(value) or len(value or "") < MIN_SECRET_KEY_LENGTH


def superuser_password_is_weak(value: Optional[str]) -> bool:
    """A FIRST_SUPERUSER_PASSWORD that staging/production refuse."""
    value = value or ""
    return (
        value.lower() in WEAK_SUPERUSER_PASSWORDS
        or len(value) < MIN_SUPERUSER_PASSWORD_LENGTH
    )


def first_superuser_password_length_refusal(value: Optional[str]) -> Optional[str]:
    """Why ``value`` cannot be hashed as the first administrator's password, or None.

    Length is measured in UTF-8 bytes, which is what bcrypt counts. Call this
    only where the first administrator is about to be created; see
    :data:`LONG_FIRST_SUPERUSER_PASSWORD_MESSAGE` for why it is not a setting
    rule.
    """
    try:
        encoded = (value or "").encode("utf-8")
    except UnicodeEncodeError:
        return UNENCODABLE_FIRST_SUPERUSER_PASSWORD_MESSAGE
    if len(encoded) > MAX_PASSWORD_BYTES:
        return LONG_FIRST_SUPERUSER_PASSWORD_MESSAGE
    return None


def canonical_environment_quiet(value: str) -> str:
    """The canonical spelling of an environment name, without a warning."""
    normalised = value.strip().lower()
    return LEGACY_ENVIRONMENT_ALIASES.get(normalised, normalised)


def public_base_url_error(value: str) -> Optional[str]:
    """Why *value* is not a usable PUBLIC_BASE_URL, or ``None`` if it is.

    A scheme and a host, no path.  *value* is non-empty; the caller decides
    what an empty one means.
    """
    candidate = value.strip().rstrip("/")
    parsed = urlparse(candidate)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return (
            "PUBLIC_BASE_URL must be an absolute http(s) URL with a host, "
            f"e.g. {PUBLIC_BASE_URL_EXAMPLE} (the dashboard's URL) -- got {value!r}"
        )
    if parsed.path:
        return (
            "PUBLIC_BASE_URL must not carry a path; it is the origin the "
            f"service is reached at -- got {value!r}"
        )
    return None


#: What a COGNITO_DOMAIN looks like: a Cognito prefix domain (a custom domain
#: is a domain name too).
COGNITO_DOMAIN_EXAMPLE = "<prefix>.auth.<region>.amazoncognito.com"

_COGNITO_DOMAIN_CHARACTERS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789.-")


def cognito_domain_error(value: str) -> Optional[str]:
    """Why *value* is not a usable COGNITO_DOMAIN, or ``None`` if it is.

    The Cognito Hosted UI's domain name and nothing else: 3 to 253 lower-case
    letters, digits, dots and hyphens, with at least one dot and no empty
    label. The dot is what refuses a bare domain prefix (``controlvar-prod``),
    with which every sign-in would go to ``https://controlvar-prod/...`` and
    fail in the browser with nothing reported anywhere else. *value* is
    non-empty; the caller decides what an empty one means. The message never
    repeats the value. Set membership and ``split``, no pattern, so the check
    is linear in the length it has already bounded.
    """
    if (
        3 <= len(value) <= 253
        and set(value) <= _COGNITO_DOMAIN_CHARACTERS
        and "." in value
        and all(value.split("."))
    ):
        return None
    return (
        "COGNITO_DOMAIN must be the Cognito Hosted UI's domain name and nothing "
        f"else, e.g. {COGNITO_DOMAIN_EXAMPLE}: lower-case letters, digits, dots "
        "and hyphens, with at least one dot, and no scheme, path, port or spaces"
    )


def parse_allowed_hosts(value: Any) -> List[str]:
    """ALLOWED_HOSTS as a list: comma-separated or a JSON array.

    The spelling CORS_ORIGINS also takes. Blank entries are dropped. Raises
    ``ValueError`` (``json.JSONDecodeError``) on a value that starts like a
    JSON array but is not one.
    """
    if isinstance(value, str) and value.strip().startswith("["):
        value = json.loads(value)
    if isinstance(value, str) and value:
        return [i.strip() for i in value.split(",") if i.strip()]
    if isinstance(value, list):
        return [str(i).strip() for i in value if str(i).strip()]
    return []


def allowed_host_pattern_error(pattern: str) -> Optional[str]:
    """Why an ALLOWED_HOSTS entry can never match, or ``None`` if it can.

    A wildcard written `*example.com` (no dot) is not a wildcard: it is a
    literal hostname containing an asterisk, it matches nothing, and a
    deployment configured with it refuses every request while every health
    check stays green -- because the probes are exempt.

    Accepted: `example.com`, `*.example.com`, and `*` (meaningful, "allow
    anything"; staging and production refuse it separately). Refused in every
    environment: any other `*`, and a leading dot.
    """
    if pattern == "*":
        return None
    if pattern.startswith("*."):
        rest = pattern[2:]
        if rest and "*" not in rest:
            return None
    elif "*" not in pattern and not pattern.startswith("."):
        return None
    return (
        f"ALLOWED_HOSTS entry {pattern[:200]!r} is not a hostname or a `*.` "
        "wildcard and would match nothing, refusing every request while "
        "the health probes -- which are exempt -- stayed green. Write "
        "`example.com` or `*.example.com`."
    )
