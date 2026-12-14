"""The visitor's country from the CDN in front of the API: its settings.

``backend/app/core/visitor_country.py`` holds the rules; the settings
(``config.py``) and the container's start-up check (``preflight.py``) both
apply them, and ``main.py`` logs one line when the feature is on. Held here:

* every refusal stops ``python -m backend.app.core.preflight`` (exit 78, in a
  process whose environment is built from nothing) and the settings classes,
  each naming the setting; the accepted values pass both;
* no refusal, log line or exception holds the secret or its length, and a
  refused header value is repeated only when it is shorter than a secret can
  be, so a secret set in the wrong setting is never printed;
* ``import backend.app.main`` logs one line naming the header when the
  feature is on, and nothing about it when it is off;
* the request header the CDN adds is masked by both header maskers;
* Docker Compose and the AWS (CDK) stacks pass neither setting to the API;
* behind a CDN whose addresses the API does not believe, every visitor
  resolves to the CDN's address.

The requests themselves are held on the real route, on Postgres, in
``backend/tests/integration/api/test_visual_visitor_country.py``.
"""

from __future__ import annotations

import logging
import os
import secrets
import subprocess
import sys
from pathlib import Path
from typing import Dict, Optional

import pytest
import yaml
from pydantic import ValidationError

from backend.app.core import visitor_country
from backend.app.core.config import DevSettings, ProdSettings

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
COMPOSE = REPO_ROOT / "deploy" / "compose" / "compose.yml"
CDK = REPO_ROOT / "infrastructure" / "cdk"

HEADER = visitor_country.HEADER_SETTING
SECRET = visitor_country.SECRET_SETTING
EX_CONFIG = 78

#: The secret every accepted row uses, made at run time.
GOOD_SECRET = secrets.token_hex(32)
#: One character short.
SHORT_SECRET = "a" * 31


def _production() -> Dict[str, str]:
    """A production environment the image starts with (full profile), every
    value made at run time."""
    return {
        "ENVIRONMENT": "production",
        "SECRET_KEY": secrets.token_hex(32),
        "FIRST_SUPERUSER_PASSWORD": secrets.token_urlsafe(18),
        "PUBLIC_BASE_URL": "https://controlvar.example.com",
        "AUDIT_HMAC_KEY": secrets.token_hex(32),
        "POSTGRES_SERVER": "db.internal",
    }


def _base(environment: str) -> Dict[str, str]:
    if environment == "production":
        return _production()
    return {"ENVIRONMENT": environment}


#: (id, settings, the start of the line that names the problem).
REFUSED = [
    (
        "an-unknown-header",
        {HEADER: "X-Country", SECRET: GOOD_SECRET},
        f"{HEADER}='X-Country' is not a header Controlvar reads the country from.",
    ),
    (
        "the-header-without-the-secret",
        {HEADER: "CF-IPCountry"},
        f"{HEADER} is set but {SECRET} is not.",
    ),
    (
        "the-secret-without-the-header",
        {SECRET: GOOD_SECRET},
        f"{SECRET} is set but {HEADER} is not.",
    ),
    (
        "a-31-character-secret",
        {HEADER: "CF-IPCountry", SECRET: SHORT_SECRET},
        f"{SECRET} must be at least 32 characters",
    ),
    (
        "a-secret-with-a-space",
        {HEADER: "CF-IPCountry", SECRET: GOOD_SECRET[:20] + " " + GOOD_SECRET[20:]},
        f"{SECRET} must be at least 32 characters",
    ),
    (
        "a-secret-with-a-non-ascii-letter",
        {HEADER: "CF-IPCountry", SECRET: GOOD_SECRET[:-1] + "é"},
        f"{SECRET} must be at least 32 characters",
    ),
]

#: (id, settings) every environment accepts.
ACCEPTED = [
    ("both-set", {HEADER: "CF-IPCountry", SECRET: GOOD_SECRET}),
    ("cloudfront", {HEADER: "CloudFront-Viewer-Country", SECRET: GOOD_SECRET}),
    ("lower-case", {HEADER: "cf-ipcountry", SECRET: GOOD_SECRET}),
    ("both-empty", {HEADER: "", SECRET: ""}),
]


# ---------------------------------------------------------------------------
# The rules
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("hardened", [False, True])
@pytest.mark.parametrize("name, values, line", REFUSED, ids=[row[0] for row in REFUSED])
def test_each_refusal_is_one_line_naming_the_setting(name, values, line, hardened):
    problems = visitor_country.setting_problems(
        values.get(HEADER), values.get(SECRET), hardened=hardened
    )
    assert any(p.startswith(line) for p in problems), problems
    for problem in problems:
        assert problem.startswith((HEADER, SECRET)), problem


@pytest.mark.parametrize("hardened", [False, True])
@pytest.mark.parametrize("name, values", ACCEPTED, ids=[row[0] for row in ACCEPTED])
def test_the_accepted_values_have_no_problem(name, values, hardened):
    assert (
        visitor_country.setting_problems(
            values[HEADER], values[SECRET], hardened=hardened
        )
        == []
    )


def test_unset_is_off_and_has_no_problem():
    assert visitor_country.setting_problems(None, None, hardened=True) == []
    assert visitor_country.start_up_messages(None, None) == []
    assert visitor_country.start_up_messages("", "") == []


def test_a_header_name_is_matched_in_any_capitals_and_never_stripped():
    assert visitor_country.canonical_header("cF-iPcOUNTRY") == "CF-IPCountry"
    assert (
        visitor_country.canonical_header("CLOUDFRONT-VIEWER-COUNTRY")
        == "CloudFront-Viewer-Country"
    )
    for value in (" CF-IPCountry", "CF-IPCountry ", "CF-IPCountry\n", "CF_IPCountry"):
        assert visitor_country.canonical_header(value) is None, repr(value)


def test_a_placeholder_secret_is_refused_in_staging_and_production_only():
    placeholder = "test-" + secrets.token_hex(16)
    assert len(placeholder) >= 32
    (problem,) = visitor_country.setting_problems(
        "CF-IPCountry", placeholder, hardened=True
    )
    assert problem.startswith(f"{SECRET} is a published placeholder.")
    assert (
        visitor_country.setting_problems("CF-IPCountry", placeholder, hardened=False)
        == []
    )


def test_a_short_refused_header_is_repeated_whole_and_a_long_one_not_at_all():
    (short,) = visitor_country.setting_problems(
        "X-Country", GOOD_SECRET, hardened=False
    )
    assert short.startswith(f"{HEADER}='X-Country' is not a header")
    long_value = "h" * 100
    (long,) = visitor_country.setting_problems(long_value, GOOD_SECRET, hardened=False)
    assert long.startswith(f"{HEADER} (a value of 32 characters or more")
    assert "hhhh" not in long, long


def test_no_refusal_holds_the_secret_or_its_length():
    for secret in (SHORT_SECRET, GOOD_SECRET + " ", "test-" + secrets.token_hex(16)):
        for header in (None, "CF-IPCountry", "X-Country"):
            for problem in visitor_country.setting_problems(
                header, secret, hardened=True
            ):
                assert secret not in problem and secret.strip() not in problem
                assert str(len(secret)) not in problem, problem


# ---------------------------------------------------------------------------
# The start-up check, as the image runs it, and the settings classes
# ---------------------------------------------------------------------------


def _preflight(environ: Dict[str, str], cwd: Path) -> subprocess.CompletedProcess:
    """``python -m backend.app.core.preflight`` with an environment built from
    nothing (the test runner's TESTING would refuse production on its own),
    in a directory with no dotenv file."""
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(REPO_ROOT), **environ}
    return subprocess.run(
        [sys.executable, "-m", "backend.app.core.preflight"],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def _build(environment: str, values: Dict[str, str], monkeypatch):
    """The settings class for *environment*, built in this process."""
    monkeypatch.delenv("TESTING", raising=False)
    monkeypatch.delenv(HEADER, raising=False)
    monkeypatch.delenv(SECRET, raising=False)
    if environment == "production":
        required = {
            k: v
            for k, v in _production().items()
            if k in ("SECRET_KEY", "FIRST_SUPERUSER_PASSWORD", "PUBLIC_BASE_URL")
        }
        return ProdSettings(_env_file=None, **required, **values)
    return DevSettings(_env_file=None, **values)


@pytest.mark.parametrize("environment", ["development", "production"])
@pytest.mark.parametrize("name, values, line", REFUSED, ids=[row[0] for row in REFUSED])
def test_the_start_up_check_refuses_it(name, values, line, environment, tmp_path):
    result = _preflight({**_base(environment), **values}, tmp_path)
    assert result.returncode == EX_CONFIG, result.stdout + result.stderr
    assert f"  - {line}" in result.stderr, result.stderr


@pytest.mark.parametrize("environment", ["development", "production"])
@pytest.mark.parametrize("name, values, line", REFUSED, ids=[row[0] for row in REFUSED])
def test_the_settings_refuse_it(name, values, line, environment, monkeypatch):
    with pytest.raises(ValidationError) as refused:
        _build(environment, values, monkeypatch)
    assert line in str(refused.value), str(refused.value)


@pytest.mark.parametrize("environment", ["development", "production"])
@pytest.mark.parametrize("name, values", ACCEPTED, ids=[row[0] for row in ACCEPTED])
def test_the_start_up_check_and_the_settings_accept_it(
    name, values, environment, tmp_path, monkeypatch
):
    result = _preflight({**_base(environment), **values}, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stderr == ""
    built = _build(environment, values, monkeypatch)
    assert built.VISITOR_COUNTRY_HEADER == values[HEADER]


@pytest.mark.parametrize(
    "environment, refused", [("production", True), ("development", False)]
)
def test_a_placeholder_secret_stops_production_only(
    environment, refused, tmp_path, monkeypatch
):
    values = {HEADER: "CF-IPCountry", SECRET: "test-" + secrets.token_hex(16)}
    result = _preflight({**_base(environment), **values}, tmp_path)
    assert (result.returncode == EX_CONFIG) is refused, result.stderr
    assert result.returncode in (0, EX_CONFIG)
    if refused:
        assert f"  - {SECRET} is a published placeholder." in result.stderr
        with pytest.raises(ValidationError, match="published placeholder"):
            _build(environment, values, monkeypatch)
    else:
        _build(environment, values, monkeypatch)


_BUILD_SETTINGS = "import backend.app.core.config as config\n"


@pytest.mark.parametrize("environment", ["development", "production"])
@pytest.mark.parametrize(
    "values, secret_value",
    [
        ({HEADER: "CF-IPCountry", SECRET: SHORT_SECRET}, SHORT_SECRET),
        # The two values swapped: the secret in the header setting.
        ({HEADER: GOOD_SECRET, SECRET: "CF-IPCountry"}, GOOD_SECRET),
    ],
    ids=["a-31-character-secret", "the-two-values-swapped"],
)
def test_no_output_of_a_refusal_holds_the_secret(
    values, secret_value, environment, tmp_path, monkeypatch, caplog
):
    """The start-up check's output, the settings' exception, and the output of
    building the settings at import, each for a refused value."""
    environ = {**_base(environment), **values}
    checked = _preflight(environ, tmp_path)
    assert checked.returncode == EX_CONFIG, checked.stderr
    assert HEADER in checked.stderr or SECRET in checked.stderr
    assert secret_value not in checked.stdout + checked.stderr

    imported = subprocess.run(
        [sys.executable, "-c", _BUILD_SETTINGS],
        cwd=tmp_path,
        env={
            "PATH": os.environ.get("PATH", ""),
            "PYTHONPATH": str(REPO_ROOT),
            **environ,
        },
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert imported.returncode != 0, imported.stdout
    assert HEADER in imported.stderr or SECRET in imported.stderr, imported.stderr
    assert secret_value not in imported.stdout + imported.stderr

    caplog.set_level(logging.DEBUG)
    with pytest.raises(ValidationError) as refused:
        _build(environment, values, monkeypatch)
    for text in (str(refused.value), repr(refused.value), caplog.text):
        assert secret_value not in text


# ---------------------------------------------------------------------------
# The start-up line
# ---------------------------------------------------------------------------

_IMPORT_MAIN = "import backend.app.main\n"


def _import_main(values: Dict[str, str], cwd: Path) -> subprocess.CompletedProcess:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(REPO_ROOT),
        "HOME": os.environ.get("HOME", str(cwd)),
        "ENVIRONMENT": "test",
        "APP_ENV": "test",
        "TESTING": "true",
        "LOG_LEVEL": "INFO",
        "POSTGRES_PORT": "1",
        "REDIS_HOST": "127.0.0.1",
        "REDIS_PORT": "1",
        "AWS_CONFIG_FILE": "/nonexistent",
        "AWS_SHARED_CREDENTIALS_FILE": "/nonexistent",
        "PYTHONDONTWRITEBYTECODE": "1",
        **values,
    }
    return subprocess.run(
        [sys.executable, "-B", "-c", _IMPORT_MAIN],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )


def _lines_about_it(result: subprocess.CompletedProcess) -> list:
    return [
        line
        for line in (result.stdout + result.stderr).splitlines()
        if "Visitor country" in line
    ]


def test_the_api_logs_one_line_when_it_is_on_and_none_when_it_is_off(tmp_path):
    """``import backend.app.main``, as the server does, with both settings
    unset and with both set: the second run is the first's positive control."""
    off = _import_main({}, tmp_path)
    assert off.returncode == 0, off.stderr[-2000:]
    assert _lines_about_it(off) == []

    secret = secrets.token_hex(32)
    on = _import_main({HEADER: "cf-ipcountry", SECRET: secret}, tmp_path)
    assert on.returncode == 0, on.stderr[-2000:]
    (line,) = _lines_about_it(on)
    assert "Visitor country is on: POST /api/v1/tracking/visual records" in line
    assert "from the CF-IPCountry header" in line
    assert visitor_country.SECRET_HEADER in line
    assert secret not in on.stdout + on.stderr


def test_the_start_up_line_names_the_header_as_its_cdn_writes_it():
    secret = secrets.token_hex(32)
    ((level, message),) = visitor_country.start_up_messages(
        "CLOUDFRONT-viewer-country", secret
    )
    assert level == logging.INFO
    assert message == (
        "Visitor country is on: POST /api/v1/tracking/visual records web_country "
        "from the CloudFront-Viewer-Country header of each request whose "
        "X-Controlvar-CDN-Secret header holds VISITOR_COUNTRY_SECRET."
    )


# ---------------------------------------------------------------------------
# The header the CDN adds is masked wherever headers are logged
# ---------------------------------------------------------------------------


def test_the_cdns_header_is_masked_by_both_header_maskers():
    from backend.app.middleware.error_middleware import ErrorMiddleware
    from backend.app.utils.masking import mask_request_data

    value = secrets.token_hex(32)
    name = visitor_country.SECRET_HEADER

    async def app(scope, receive, send):  # pragma: no cover - never called
        return None

    middleware = ErrorMiddleware(app, track_errors=False)
    # As written, and lower-cased, as Starlette hands headers over.
    for spelling in (name, name.lower()):
        masked = middleware._mask_headers({spelling: value})
        assert masked[spelling] == "***REDACTED***", spelling
        request = mask_request_data({"headers": {spelling: value, "X-Other": "kept"}})
        assert request["headers"][spelling] == "***MASKED***", spelling
        assert request["headers"]["X-Other"] == "kept"


# ---------------------------------------------------------------------------
# Where the settings reach the API
# ---------------------------------------------------------------------------


def _compose_api() -> dict:
    services = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]
    return services["api"]


def test_compose_passes_neither_setting_to_the_api():
    api = _compose_api()
    environment = api.get("environment") or {}
    names = (
        set(environment)
        if isinstance(environment, dict)
        else {str(entry).split("=", 1)[0] for entry in environment}
    )
    # The positive control: the list is read, and holds the proxy setting.
    assert "FORWARDED_ALLOW_IPS" in names, sorted(names)
    assert "env_file" not in api
    assert HEADER not in names and SECRET not in names
    text = COMPOSE.read_text(encoding="utf-8")
    assert HEADER not in text and SECRET not in text


def test_the_aws_stacks_pass_neither_setting_to_the_api():
    skipped = {"cdk.out", "node_modules", "__pycache__", ".venv", "venv"}
    read = 0
    for root, dirs, files in os.walk(CDK):
        dirs[:] = [d for d in dirs if d not in skipped]
        for name in files:
            text = (Path(root) / name).read_text(encoding="utf-8", errors="replace")
            read += 1
            assert HEADER not in text and SECRET not in text, Path(root) / name
    # The positive control: the stacks were read.
    assert read > 10, read


# ---------------------------------------------------------------------------
# Behind a CDN the API does not believe
# ---------------------------------------------------------------------------

#: The proxies the API believes behind a load balancer in a 10.0.0.0/16 VPC.
_BELIEVED = "127.0.0.1,::1,10.0.0.0/16"
_EDGE = "130.176.0.5"


def _resolve(trusted: str, forwarded: str) -> Optional[str]:
    from uvicorn.middleware.proxy_headers import _TrustedHosts

    host, _port = _TrustedHosts(trusted).get_trusted_client_address(forwarded)
    return host


def test_without_the_cdns_ranges_every_visitor_resolves_to_the_cdns_address():
    """The load balancer appends the CDN's address; the walk from the right
    stops at the first address the API does not believe."""
    visitors = ("203.0.113.9", "198.51.100.4")
    resolved = {_resolve(_BELIEVED, f"{v}, {_EDGE}, 10.0.3.10") for v in visitors}
    assert resolved == {_EDGE}
    # With the CDN's range believed, each visitor resolves to its own address.
    with_cdn = _BELIEVED + ",130.176.0.0/16"
    assert {_resolve(with_cdn, f"{v}, {_EDGE}, 10.0.3.10") for v in visitors} == set(
        visitors
    )
