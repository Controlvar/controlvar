"""Browser E2E and Docker Smoke run with the SAML library the full image ships.

Pinned in ``pr-qa-gate.yml``:

* Browser E2E installs ``modules/requirements.txt`` after
  ``backend/requirements.txt`` and before it starts an API, its pip cache keys
  on that file too, and one step between the install and the first API asserts
  that the SSO service has python3-saml and authlib;
* Docker Smoke's "Full image boots with production settings" step, after the
  modules register, asserts the same python3-saml flag in the full image, signs
  one document there and verifies it, and refuses a changed copy. The key and
  certificate are made in the step; no key is written in the file.

Each rule is also planted against the real workflow below, so a rule that stops
firing fails here. :func:`step_python` reads the Python each step passes to
``python -c``, so that it can be run as the job runs it, without retyping it.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Callable, Dict, List

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
PR_QA_GATE = REPO_ROOT / ".github" / "workflows" / "pr-qa-gate.yml"

if not PR_QA_GATE.is_file():
    pytest.skip("this tree has no .github/workflows", allow_module_level=True)

BACKEND_INSTALL = "pip install -r backend/requirements.txt"
MODULE_INSTALL = "pip install -r modules/requirements.txt"
CHECK_STEP = "The SSO libraries import"
CHECK_LINES = (
    'assert sso_service._SAML_AVAILABLE is True, "python3-saml does not import"',
    'assert sso_service._AUTHLIB_AVAILABLE is True, "authlib does not import"',
)
BOOT_STEP = "Full image boots with production settings"
#: Where the full image's production start begins in that step's script: the
#: one ``docker run`` that also passes the audit key.
BOOT_RUN = '-e AUDIT_HMAC_KEY="$KEY"'
#: The SAML lines of that start, in order: the flag, a signature made, the
#: signature verified, a changed copy refused.
BOOT_SAML_LINES = (
    'assert sso_service._SAML_AVAILABLE is True, "full image cannot read a SAML response"',
    "signed = saml_utils.add_sign(document, key_pem, cert_pem)",
    "assert saml_utils.validate_sign(signed, cert_pem, raise_exceptions=True) is True",
    "saml_utils.validate_sign(changed, cert_pem) is False",
)
#: Built, so that this file holds no PEM header either.
PEM_HEADER = "-" * 5 + "BEGIN"


def step_python(run: str, after: str) -> str:
    """The Python that the first ``-c '...'`` after ``after`` in a step's script
    passes, exactly as the shell passes it: a single-quoted shell word ends at
    the next quote and holds no other."""
    start = run.index("-c '", run.index(after)) + len("-c '")
    return run[start : run.index("'", start)]


def workflow_jobs() -> Dict[str, Any]:
    return yaml.safe_load(PR_QA_GATE.read_text(encoding="utf-8"))["jobs"]


def check_step_python() -> str:
    """Browser E2E's library check, as the job runs it."""
    (step,) = [
        s
        for s in workflow_jobs()["browser-e2e"]["steps"]
        if s.get("name") == CHECK_STEP
    ]
    return step_python(step["run"], "python")


def boot_step(job: Dict[str, Any]) -> Dict[str, Any]:
    (step,) = [s for s in job["steps"] if s.get("name") == BOOT_STEP]
    return step


def boot_step_python() -> str:
    """The full image's production start in Docker Smoke, as the job runs it."""
    return step_python(boot_step(workflow_jobs()["docker-smoke"])["run"], BOOT_RUN)


def browser_e2e_problems(job: Dict[str, Any]) -> List[str]:
    """Every way Browser E2E falls short of installing and checking the
    module libraries before its first API starts."""
    problems = []
    steps = job["steps"]
    runs = [str(s.get("run", "")).strip() for s in steps]
    names = [s.get("name") for s in steps]

    def only(indexes: List[int], what: str) -> int | None:
        if len(indexes) != 1:
            problems.append(f"{len(indexes)} steps {what}")
            return None
        return indexes[0]

    backend = only(
        [i for i, r in enumerate(runs) if r == BACKEND_INSTALL],
        "install backend/requirements.txt",
    )
    modules = only(
        [i for i, r in enumerate(runs) if r == MODULE_INSTALL],
        "install modules/requirements.txt",
    )
    check = only(
        [i for i, n in enumerate(names) if n == CHECK_STEP], f"are named {CHECK_STEP!r}"
    )
    api = min((i for i, r in enumerate(runs) if "uvicorn" in r), default=None)
    if api is None:
        problems.append("no step starts an API")
    if (
        None not in (backend, modules, check, api)
        and not backend < modules < check < api
    ):
        problems.append(
            f"the backend install, module install, check and first API are steps "
            f"{backend}, {modules}, {check} and {api}, not in that order"
        )
    if check is not None:
        python = step_python(runs[check], "python")
        for line in CHECK_LINES:
            if line not in python.splitlines():
                problems.append(f"the check does not run {line!r}")
    setups = [
        s for s in steps if str(s.get("uses", "")).startswith("actions/setup-python")
    ]
    keys = (
        str(setups[0].get("with", {}).get("cache-dependency-path", "")).split()
        if setups
        else []
    )
    if "modules/requirements.txt" not in keys:
        problems.append(f"the pip cache keys on {keys}, not modules/requirements.txt")
    return problems


def boot_step_problems(job: Dict[str, Any]) -> List[str]:
    """Every way Docker Smoke's production start falls short of checking
    that the full image can sign and verify a SAML document."""
    run = boot_step(job)["run"]
    problems = []
    if PEM_HEADER in run:
        problems.append("the step holds a PEM block; it must make its key")
    lines = [line.strip() for line in step_python(run, BOOT_RUN).splitlines()]

    def at(text: str) -> int:
        hits = [i for i, line in enumerate(lines) if text in line]
        if len(hits) != 1:
            problems.append(f"{len(hits)} lines run {text!r}")
            return -1
        return hits[0]

    order = [at("import backend.app.main"), at("assert modules_failure() is None")]
    order += [at(line) for line in BOOT_SAML_LINES]
    order += [at("signer = type(hooks.audit_signer).__name__")]
    if -1 not in order and order != sorted(order):
        problems.append(f"the start runs its lines in another order: {order}")
    if not any(line.startswith("key = rsa.generate_private_key(") for line in lines):
        problems.append("the step does not make its key")
    return problems


def test_browser_e2e_installs_and_checks_the_module_libraries():
    assert browser_e2e_problems(workflow_jobs()["browser-e2e"]) == []


def test_docker_smoke_signs_and_verifies_a_saml_document_in_the_full_image():
    assert boot_step_problems(workflow_jobs()["docker-smoke"]) == []


def test_the_python_read_from_the_steps_is_what_the_shell_runs():
    check, boot = check_step_python(), boot_step_python()
    assert check.lstrip().startswith("from importlib import metadata"), check
    assert check.rstrip().endswith('metadata.version("authlib"))'), check
    assert boot.lstrip().startswith("import backend.app.main"), boot
    assert boot.rstrip().endswith('audit signer is", signer)'), boot


def _steps(job: Dict[str, Any]) -> List[Dict[str, Any]]:
    return job["steps"]


def _by_name(job: Dict[str, Any], name: str) -> Dict[str, Any]:
    return next(s for s in _steps(job) if s.get("name") == name)


def _no_module_install(job):
    job["steps"] = [
        s for s in _steps(job) if str(s.get("run", "")).strip() != MODULE_INSTALL
    ]


def _module_install_after_the_api(job):
    names = [s.get("name") for s in _steps(job)]
    step = _steps(job).pop(names.index("Install module dependencies"))
    _steps(job).insert(names.index("Start the API"), step)


def _no_module_cache_key(job):
    setup = next(
        s
        for s in _steps(job)
        if str(s.get("uses", "")).startswith("actions/setup-python")
    )
    setup["with"]["cache-dependency-path"] = "backend/requirements.txt"


def _no_check(job):
    job["steps"] = [s for s in _steps(job) if s.get("name") != CHECK_STEP]


def _check_without_saml(job):
    step = _by_name(job, CHECK_STEP)
    step["run"] = step["run"].replace(CHECK_LINES[0] + "\n", "")


def _check_without_authlib(job):
    step = _by_name(job, CHECK_STEP)
    step["run"] = step["run"].replace(CHECK_LINES[1] + "\n", "")


def _check_before_the_install(job):
    names = [s.get("name") for s in _steps(job)]
    step = _steps(job).pop(names.index(CHECK_STEP))
    _steps(job).insert(names.index("Install module dependencies"), step)


@pytest.mark.parametrize(
    "plant",
    [
        _no_module_install,
        _module_install_after_the_api,
        _no_module_cache_key,
        _no_check,
        _check_without_saml,
        _check_without_authlib,
        _check_before_the_install,
    ],
)
def test_each_browser_e2e_plant_is_found(plant: Callable[[Dict[str, Any]], None]):
    job = copy.deepcopy(workflow_jobs()["browser-e2e"])
    plant(job)
    assert browser_e2e_problems(job)


def _boot_replace(old: str, new: str) -> Callable[[Dict[str, Any]], None]:
    def plant(job):
        step = boot_step(job)
        assert old in step["run"], old
        step["run"] = step["run"].replace(old, new, 1)

    plant.__name__ = f"replace {old[:40]!r}"
    return plant


def _flag_after_the_signer(job):
    step = boot_step(job)
    signer = "signer = type(hooks.audit_signer).__name__\n"
    flag = BOOT_SAML_LINES[0] + "\n"
    assert flag in step["run"] and signer in step["run"]
    step["run"] = step["run"].replace(flag, "", 1).replace(signer, signer + flag, 1)


BOOT_PLANTS = [_boot_replace(line, "pass") for line in BOOT_SAML_LINES] + [
    _boot_replace("key = rsa.generate_private_key(", "key = load_key("),
    _boot_replace(
        "import datetime\n", f'KEY = """{PEM_HEADER} RSA ..."""\nimport datetime\n'
    ),
    _flag_after_the_signer,
]


@pytest.mark.parametrize("plant", BOOT_PLANTS, ids=[p.__name__ for p in BOOT_PLANTS])
def test_each_docker_smoke_plant_is_found(plant: Callable[[Dict[str, Any]], None]):
    job = copy.deepcopy(workflow_jobs()["docker-smoke"])
    plant(job)
    assert boot_step_problems(job)
