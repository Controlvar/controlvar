"""The visitor's country, from the CDN in front of the API.

``POST /api/v1/tracking/visual`` sets ``web_country`` in the context it assigns
and records with (``backend/app/api/v1/endpoints/tracking_visual.py``), from a
header the CDN adds, once the operator has turned it on with two settings:

* ``VISITOR_COUNTRY_HEADER`` names the CDN's country header:
  ``CloudFront-Viewer-Country`` (Amazon CloudFront) or ``CF-IPCountry``
  (Cloudflare), in any mix of capitals and never stripped. Unset or empty is
  off.
* ``VISITOR_COUNTRY_SECRET`` is the value the CDN sends in the
  ``X-Controlvar-CDN-Secret`` header of every request it passes on: at least
  32 characters, each from ``!`` to ``~``. It is required with the header
  setting and refused without it; staging and production also refuse a
  published placeholder.

:func:`setting_problems` is the one rule set: the settings (``config.py``)
raise with its messages and the container's start-up check (``preflight.py``)
prints them. No message holds the secret or its length, and a refused header
value is repeated only when it is shorter than a secret can be, so a secret
set in the wrong setting is never printed.

:func:`country_from_headers` reads the request's raw headers and fails closed
at each step: both settings set; exactly one ``X-Controlvar-CDN-Secret``
header, equal to the secret (compared as bytes, in constant time: Starlette
decodes headers as latin-1, and ``hmac.compare_digest`` raises ``TypeError``
on a non-ASCII ``str``); exactly one country header, holding two capital
letters other than ``XX``. Otherwise there is no country, and the request is
answered as before: none is refused for it. The first request without the
secret, and the first with it but with no country header, are each logged
once per process. It never logs or returns a header value, looks up no
address and makes no call.

The secret shows that a request came through the CDN, not that the CDN wrote
the country header: the operator checks that once, as the self-hosting guide
on proxies says.

Standard library only, plus ``log_once`` and ``settings_rules`` (both
standard library only). It never imports ``backend.app.core.config``: the
start-up check imports this module, and that one builds the settings when it
is imported.
"""

from __future__ import annotations

import hmac
import logging
import re
from typing import Iterable, List, Optional, Tuple

from backend.app.core.log_once import OnceLog
from backend.app.core.settings_rules import secret_is_placeholder

logger = logging.getLogger(__name__)

#: The setting that names the CDN's country header.
HEADER_SETTING = "VISITOR_COUNTRY_HEADER"
#: The setting that holds the value the CDN sends in :data:`SECRET_HEADER`.
SECRET_SETTING = "VISITOR_COUNTRY_SECRET"
#: The request header the CDN adds, holding the secret. Fixed.
SECRET_HEADER = "X-Controlvar-CDN-Secret"
#: The country headers the API reads, as their CDNs write them.
COUNTRY_HEADERS = ("CloudFront-Viewer-Country", "CF-IPCountry")
#: The fewest characters the secret may have.
MIN_SECRET_LENGTH = 32
#: The context key the country is recorded under.
CONTEXT_KEY = "web_country"

#: How to make a secret, given in every message about it.
GENERATE_SECRET = "Generate one: openssl rand -hex 32"

#: Each character from ``!`` to ``~``: printable ASCII, no space.
_SECRET_CHARACTERS = re.compile(r"[!-~]+")
#: Two capital letters, as bytes.
_COUNTRY_VALUE = re.compile(rb"[A-Z]{2}")
#: What both CDNs send when they do not know the country.
_UNKNOWN_COUNTRY = b"XX"
_SECRET_HEADER_NAME = SECRET_HEADER.lower().encode("ascii")

#: The two lines logged once per process (tests clear it).
_NOTES = OnceLog()

NO_SECRET_LINE = (
    "Visitor country is on, but a visual page request came without the CDN's "
    f"secret: no {SECRET_HEADER} header, more than one, or a value other than "
    f"{SECRET_SETTING}. Its country was not recorded. Check that the CDN in "
    "front of the API adds the header to every request and that the two values "
    "match (logged once per process)."
)


def no_country_line(header: str) -> str:
    """The once-per-process line for a request with the secret but no
    *header* (the canonical name)."""
    return (
        "Visitor country is on, and a visual page request carried the CDN's "
        f"secret but no {header} header. Its country was not recorded. Check "
        "that the CDN passes that header on to the API (logged once per process)."
    )


def canonical_header(header: Optional[str]) -> Optional[str]:
    """The country header *header* names, as its CDN writes it; ``None`` when
    it is unset, empty or another name. Compared case-insensitively, never
    stripped."""
    if not header:
        return None
    lowered = header.lower()
    for name in COUNTRY_HEADERS:
        if name.lower() == lowered:
            return name
    return None


def _unknown_header(header: str) -> str:
    """The refusal for a header name the API does not read. The value is
    repeated only when it is shorter than a secret can be."""
    if len(header) < MIN_SECRET_LENGTH:
        named = f"{HEADER_SETTING}={header!r}"
    else:
        named = (
            f"{HEADER_SETTING} (a value of {MIN_SECRET_LENGTH} characters or more "
            "is not repeated)"
        )
    return (
        f"{named} is not a header Controlvar reads the country from. Set it to "
        f"{COUNTRY_HEADERS[0]} (Amazon CloudFront) or {COUNTRY_HEADERS[1]} "
        "(Cloudflare), or unset it."
    )


def setting_problems(
    header: Optional[str], secret: Optional[str], *, hardened: bool
) -> List[str]:
    """Every problem with the two settings, one message each; empty when they
    are usable or both unset. *hardened* is staging or production, which also
    refuse a published placeholder secret."""
    problems: List[str] = []
    if header and canonical_header(header) is None:
        problems.append(_unknown_header(header))
    if header and not secret:
        problems.append(
            f"{HEADER_SETTING} is set but {SECRET_SETTING} is not. Set "
            f"{SECRET_SETTING} to the value your CDN sends in the {SECRET_HEADER} "
            f"header, or unset {HEADER_SETTING}."
        )
    if secret and not header:
        problems.append(
            f"{SECRET_SETTING} is set but {HEADER_SETTING} is not. Set "
            f"{HEADER_SETTING} to {COUNTRY_HEADERS[0]} or {COUNTRY_HEADERS[1]}, or "
            f"unset {SECRET_SETTING}."
        )
    if secret:
        if (
            len(secret) < MIN_SECRET_LENGTH
            or _SECRET_CHARACTERS.fullmatch(secret) is None
        ):
            problems.append(
                f"{SECRET_SETTING} must be at least {MIN_SECRET_LENGTH} characters, "
                "each from ! to ~ (letters, digits and punctuation; no spaces). "
                f"{GENERATE_SECRET}"
            )
        elif hardened and secret_is_placeholder(secret):
            problems.append(
                f"{SECRET_SETTING} is a published placeholder. {GENERATE_SECRET}"
            )
    return problems


def start_up_messages(
    header: Optional[str], secret: Optional[str]
) -> List[Tuple[int, str]]:
    """The ``(level, message)`` lines main.py logs once at start-up: one INFO
    line naming the header when the feature is on, and none when it is off."""
    name = canonical_header(header)
    if name is None or not secret:
        return []
    return [
        (
            logging.INFO,
            "Visitor country is on: POST /api/v1/tracking/visual records "
            f"{CONTEXT_KEY} from the {name} header of each request whose "
            f"{SECRET_HEADER} header holds {SECRET_SETTING}.",
        )
    ]


def country_from_headers(
    raw_headers: Iterable[Tuple[bytes, bytes]],
    header: Optional[str],
    secret: Optional[str],
) -> Optional[str]:
    """The visitor's country from the request's raw headers (ASGI
    ``scope["headers"]``), or ``None``; the steps are the module docstring's."""
    if not header or not secret:
        return None
    name = canonical_header(header)
    if name is None:
        return None
    country_name = name.lower().encode("ascii")
    presented: List[bytes] = []
    countries: List[bytes] = []
    for key, value in raw_headers:
        lowered = key.lower()
        if lowered == _SECRET_HEADER_NAME:
            presented.append(value)
        elif lowered == country_name:
            countries.append(value)
    if len(presented) != 1 or not hmac.compare_digest(
        presented[0], secret.encode("utf-8")
    ):
        if _NOTES.first("visitor_country", "no secret"):
            logger.warning(NO_SECRET_LINE)
        return None
    if not countries:
        if _NOTES.first("visitor_country", "no country header"):
            logger.warning(no_country_line(name))
        return None
    if len(countries) > 1:
        return None
    value = countries[0]
    if _COUNTRY_VALUE.fullmatch(value) is None or value == _UNKNOWN_COUNTRY:
        return None
    return value.decode("ascii")
