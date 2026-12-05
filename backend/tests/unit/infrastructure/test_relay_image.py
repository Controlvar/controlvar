"""The flag relay's image (relay/Dockerfile), and how CI and a release treat it.

The Docker Smoke job builds the image on every pull request and checks it with
tests/relay/smoke.sh, the server stopped included. release.yml's
``relay-image`` job builds, scans and checks it on every release and
rehearsal, and ``relay-publish`` pushes, signs and attests it only while
release.yml's RELAY_PUBLISH is 'true'.

These read the files and run small pieces of them: no Docker, no registry, no
git (scripts/core_build.sh runs them in a copy with no .git).

No test here pins RELAY_PUBLISH's value. Each asserts what must hold whichever
value the file holds, and
test_the_release_tests_pass_with_publishing_turned_the_other_way runs the
release tests again over a copy with that one line flipped.
"""

from __future__ import annotations

import difflib
import http.server
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import tomllib
from pathlib import Path
from types import ModuleType
from typing import Any, Dict, Iterator, List, Optional, Set

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[4]
WORKFLOWS = ROOT / ".github" / "workflows"
RELEASE = WORKFLOWS / "release.yml"
PR_GATE = WORKFLOWS / "pr-qa-gate.yml"
LINT = WORKFLOWS / "lint.yml"
DEPENDABOT_LOCK = WORKFLOWS / "dependabot-lock.yml"
DEPENDABOT = ROOT / ".github" / "dependabot.yml"
MAKEFILE = ROOT / "Makefile"
DOCKERFILE = ROOT / "relay" / "Dockerfile"
IGNORE = ROOT / "relay" / "Dockerfile.dockerignore"
LOCK = ROOT / "relay" / "requirements.lock"
RUNTIME_LOCK = ROOT / "backend" / "requirements" / "runtime.lock"
SMOKE = ROOT / "tests" / "relay" / "smoke.sh"
OVERRIDE = ROOT / "tests" / "relay" / "docker-compose.relay.yml"
REUSE = ROOT / "REUSE.toml"

pytestmark = pytest.mark.unit

RELAY_JOBS = ("relay-image", "relay-publish", "relay-notes")
#: The line that turns publishing on or off, and nothing else.
PUBLISH_LINE = re.compile(r"^  RELAY_PUBLISH: '(true|false)'$", re.M)
#: The image's own user and group.
RELAY_UID = "10001"
DATA_DIR = "/var/lib/controlvar-relay"


def load(path: Path, text: Optional[str] = None) -> Dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8") if text is None else text)


def script(name: str) -> ModuleType:
    """scripts/<name>.py of this tree, loaded by path."""
    path = ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"relay_image_{name}", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def runs(job: Dict[str, Any]) -> str:
    return "\n".join(str(step.get("run", "")) for step in job.get("steps", []))


def joined(text: str) -> str:
    """*text* with shell and Dockerfile line continuations joined."""
    return re.sub(r"\\\n\s*", " ", text)


def instructions(text: str) -> List[str]:
    """A Dockerfile's instructions, continuations joined, comments dropped."""
    return [
        line.strip()
        for line in joined(text).splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


def copy_sources(text: str) -> List[str]:
    """The build-context sources of a Dockerfile's COPY lines (no --from)."""
    sources: List[str] = []
    for line in instructions(text):
        if not line.upper().startswith("COPY "):
            continue
        words = shlex.split(line)[1:]
        if any(w.startswith("--from=") for w in words):
            continue
        words = [w for w in words if not w.startswith("--")]
        sources.extend(words[:-1])
    return sources


def dockerfiles() -> List[str]:
    """Every Dockerfile in the tree, repository-relative, without git.
    Installed packages, build output and hidden directories (.git, a
    worktree under .claude) are not the tree's own."""
    skipped = {"node_modules", "venv", "__pycache__", "build", "dist", "site"}
    found = []
    for here, dirs, files in os.walk(ROOT):
        dirs[:] = sorted(d for d in dirs if d not in skipped and not d.startswith("."))
        if "Dockerfile" in files:
            found.append(Path(here, "Dockerfile").relative_to(ROOT).as_posix())
    return sorted(found)


# --------------------------------------------------------------------------
# release.yml: publishing is off until one literal says otherwise.
# --------------------------------------------------------------------------


def test_relay_publish_is_one_literal_set_only_in_the_workflow_env():
    """RELAY_PUBLISH is 'true' or 'false', written once as a literal in the
    workflow's env, and never set or read from anything a commit does not
    change: no input, no repository variable, no secret, no expression."""
    text = RELEASE.read_text(encoding="utf-8")
    assert len(PUBLISH_LINE.findall(text)) == 1, PUBLISH_LINE.findall(text)
    workflow = load(RELEASE)
    assert workflow["env"]["RELAY_PUBLISH"] in ("true", "false")
    assert not re.search(r"\$\{\{[^}]*RELAY_PUBLISH", text)
    assert not re.search(r"\b(vars|inputs|secrets|github)\.\w*RELAY", text)
    for name, job in workflow["jobs"].items():
        assert "RELAY_PUBLISH" not in (job.get("env") or {}), name
        for step in job.get("steps", []):
            assert "RELAY_PUBLISH" not in (step.get("env") or {}), (name, step)
    on = workflow.get("on", workflow.get(True))
    for trigger in ("workflow_call", "workflow_dispatch"):
        assert set(on[trigger]["inputs"]) == {"tag"}, trigger


def _relay_step(workflow: Dict[str, Any]) -> Dict[str, Any]:
    (step,) = [
        s for s in workflow["jobs"]["relay-image"]["steps"] if s.get("id") == "relay"
    ]
    return step


@pytest.mark.parametrize("has_relay", [True, False], ids=["relay", "no relay"])
def test_the_publish_output_is_the_literal_and_present_is_the_tree(tmp_path, has_relay):
    """`relay-image`'s outputs, from running its first step: `publish` is
    'true' exactly when RELAY_PUBLISH is, and `present` says whether the tag's
    tree has relay/Dockerfile. A job's `if` cannot read `env`, so this output
    is how the literal reaches `relay-publish`."""
    workflow = load(RELEASE)
    job = workflow["jobs"]["relay-image"]
    assert job["outputs"] == {
        "present": "${{ steps.relay.outputs.present }}",
        "publish": "${{ steps.relay.outputs.publish }}",
    }
    if has_relay:
        (tmp_path / "relay").mkdir()
        (tmp_path / "relay" / "Dockerfile").write_text("FROM scratch\n")
    for value in (workflow["env"]["RELAY_PUBLISH"], "true", "false", "yes", ""):
        output = tmp_path / "output"
        output.write_text("")
        result = subprocess.run(
            [shutil.which("bash") or "bash", "-c", _relay_step(workflow)["run"]],
            cwd=tmp_path,
            env={
                "PATH": "/usr/bin:/bin",
                "RELAY_PUBLISH": value,
                "GITHUB_OUTPUT": str(output),
            },
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr
        outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
        assert outputs == {
            "present": "true" if has_relay else "false",
            "publish": "true" if value == "true" else "false",
        }, (value, outputs)


def test_relay_publish_runs_only_when_published_and_the_tree_has_the_relay():
    job = load(RELEASE)["jobs"]["relay-publish"]
    assert job["needs"] == ["verify", "relay-image"]
    assert job["if"] == (
        "needs.relay-image.outputs.present == 'true' "
        "&& needs.relay-image.outputs.publish == 'true'"
    )


def test_relay_image_skips_every_step_after_the_first_without_the_relay():
    """A dispatch for a tag from before the relay checks out a tree with no
    relay/Dockerfile: the job then succeeds having done nothing, and
    `relay-publish` is skipped."""
    steps = load(RELEASE)["jobs"]["relay-image"]["steps"]
    assert str(steps[0].get("uses", "")).startswith("actions/checkout@")
    assert steps[1].get("id") == "relay"
    for step in steps[2:]:
        assert step.get("if") == "steps.relay.outputs.present == 'true'", step


def test_only_the_publishing_job_can_push_or_sign_the_relay():
    """The exact jobs that can write packages, and that can sign. The relay's
    build-and-check job holds neither, logs in nowhere and reads no secret."""
    workflow = load(RELEASE)
    assert workflow["permissions"] == {"contents": "read"}
    jobs = workflow["jobs"]
    writes = {
        n
        for n, j in jobs.items()
        if (j.get("permissions") or {}).get("packages") == "write"
    }
    signs = {
        n
        for n, j in jobs.items()
        if (j.get("permissions") or {}).get("id-token") == "write"
    }
    assert writes == {"api-images", "web-images", "floating-tags", "relay-publish"}
    assert signs == {"api-images", "web-images", "relay-publish"}
    relay = jobs["relay-image"]
    assert relay["permissions"] == {"contents": "read"}
    assert "secrets." not in yaml.safe_dump(relay)
    for step in relay["steps"]:
        assert not str(step.get("uses", "")).startswith("docker/login-action"), step


def needs_of(job: Dict[str, Any]) -> List[str]:
    needs = job.get("needs") or []
    return [needs] if isinstance(needs, str) else list(needs)


def test_no_api_or_dashboard_job_waits_for_a_relay_job():
    """A failing relay job leaves the rest of the release as it would be
    without it: only the relay's own jobs need one, nothing needs the job that
    adds the relay to the notes, and the floating tags never name it."""
    jobs = load(RELEASE)["jobs"]
    for name, job in jobs.items():
        if name in ("relay-publish", "relay-notes"):
            continue
        assert not set(needs_of(job)) & set(RELAY_JOBS), (name, needs_of(job))
    assert needs_of(jobs["relay-publish"]) == ["verify", "relay-image"]
    assert "relay" not in yaml.safe_dump(jobs["floating-tags"]).lower()


def test_relay_publish_follows_the_api_images_sequence():
    """The API images' steps, in their order, less the emulator (one
    platform) and the SBOM upload (the relay's SBOM is attested only)."""
    jobs = load(RELEASE)["jobs"]

    def names(job: Dict[str, Any]) -> List[str]:
        return [
            str(s.get("name") or s.get("uses", "").split("@")[0]) for s in job["steps"]
        ]

    api = [
        n
        for n in names(jobs["api-images"])
        if n not in ("docker/setup-qemu-action", "Upload the SBOM for the release")
    ]
    assert names(jobs["relay-publish"]) == api


def test_relay_publish_uploads_nothing_the_release_would_attach():
    """`publish` attaches every `sbom-*` artifact it finds and does not wait
    for the relay's jobs, so an upload from them would land on a release
    whatever RELAY_PUBLISH said. No SBOM step anywhere uploads an artifact of
    its own either."""
    jobs = load(RELEASE)["jobs"]
    for name in RELAY_JOBS:
        for step in jobs[name]["steps"]:
            uses = str(step.get("uses", ""))
            assert not uses.startswith("actions/upload-artifact"), (name, step)
    sboms = [
        (name, step)
        for name, job in jobs.items()
        for step in job.get("steps", [])
        if str(step.get("uses", "")).startswith("anchore/sbom-action")
    ]
    assert {name for name, _ in sboms} >= {"api-images", "web-images", "relay-publish"}
    for name, step in sboms:
        settings = step.get("with") or {}
        assert settings.get("upload-artifact") is False, (name, settings)
        assert "artifact-name" not in settings, (name, settings)
    publish = jobs["publish"]
    assert not set(needs_of(publish)) & set(RELAY_JOBS)
    (download,) = [
        s for s in publish["steps"] if "download-artifact" in str(s.get("uses"))
    ]
    assert download["with"]["pattern"] == "sbom-*"


def render_publish_notes(tmp_path: Path, workflow: Dict[str, Any], publish: str) -> str:
    """The publish job's "Release notes" step, run with RELAY_PUBLISH set to
    *publish* and the workflow's other env."""
    (step,) = [
        s
        for s in workflow["jobs"]["publish"]["steps"]
        if s.get("name") == "Release notes"
    ]
    env = {k: str(v) for k, v in (workflow.get("env") or {}).items()}
    env.update(
        {
            "PATH": "/usr/bin:/bin:/usr/local/bin",
            "IMAGE": "ghcr.io/o/r",
            "WEB_IMAGE": "ghcr.io/o/r-web",
            "VERSION": "1.2.3",
            "REPOSITORY": "o/r",
            "RELAY_PUBLISH": publish,
        }
    )
    result = subprocess.run(
        [shutil.which("bash") or "bash", "-c", step["run"]],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    return (tmp_path / "notes.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("publish", ["true", "false"])
def test_the_release_job_never_names_the_relay_itself(tmp_path, publish):
    """`publish` does not wait for the relay, so it cannot know the image
    was pushed: its notes never name it, whatever RELAY_PUBLISH says."""
    notes = render_publish_notes(tmp_path, load(RELEASE), publish)
    assert "relay" not in notes.lower(), notes


def test_the_relay_is_added_to_the_notes_only_once_it_is_pushed_and_present():
    """`relay-notes` runs only when `relay-publish` succeeded (so publishing is
    on and the image is pushed and signed) and the tag's tree has the relay,
    after `publish` wrote the notes; nothing needs it, and it can only edit
    the release."""
    jobs = load(RELEASE)["jobs"]
    notes = jobs["relay-notes"]
    assert needs_of(notes) == ["verify", "publish", "relay-image", "relay-publish"]
    assert notes["if"] == (
        "needs.relay-publish.result == 'success' "
        "&& needs.relay-image.outputs.present == 'true'"
    )
    assert notes["permissions"] == {"contents": "write"}
    for name, job in jobs.items():
        assert "relay-notes" not in needs_of(job), name
    for step in notes["steps"]:
        assert "uses" not in step, step


FAKE_GH = """#!/bin/bash
case "$1 $2" in
  "release view") cat "$FAKE_BODY" ;;
  "release edit") [ "$4" = "--notes-file" ] && cp "$5" "$FAKE_BODY" ;;
  *) exit 9 ;;
esac
"""


def test_the_relay_notes_are_one_section_after_the_release_notes(tmp_path):
    """Run with a stand-in `gh`: the section names the image and the version,
    goes after what is there, and a second run replaces it."""
    workflow = load(RELEASE)
    (step,) = workflow["jobs"]["relay-notes"]["steps"]
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(FAKE_GH)
    (bin_dir / "gh").chmod(0o755)
    body = tmp_path / "body.md"
    body.write_text("The changelog.\n\n## Images\n\nthe release's own notes\n")
    env = {
        **{k: str(v) for k, v in (workflow.get("env") or {}).items()},
        "PATH": f"{bin_dir}:/usr/bin:/bin:/usr/local/bin",
        "FAKE_BODY": str(body),
        "TAG": "v1.2.3",
        "RELAY_IMAGE": "ghcr.io/o/r-relayimage",
        "VERSION": "1.2.3",
    }
    work = tmp_path / "work"
    work.mkdir()
    for _ in range(2):
        result = subprocess.run(
            [shutil.which("bash") or "bash", "-c", step["run"]],
            cwd=work,
            env=env,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr
    text = body.read_text()
    assert text.startswith("The changelog.\n\n## Images\n\nthe release's own notes"), (
        text
    )
    assert text.count("## Flag relay image") == 1, text
    assert text.count("docker pull ghcr.io/o/r-relayimage:1.2.3") == 1, text
    assert "naming `ghcr.io/o/r-relayimage:1.2.3`" in " ".join(text.split()), text
    assert "`linux/amd64`" in text, text


def test_the_relay_image_name_is_spelled_once():
    """`-relay` after a name is written once, in `verify`, and every job
    reaches the image through that output: a rename is one line."""
    text = RELEASE.read_text(encoding="utf-8")
    spelled = re.findall(r"(?<=[}\w])-relay\b", text)
    assert len(spelled) == 1, spelled
    resolve = load(RELEASE)["jobs"]["verify"]["steps"][0]["run"]
    assert 'echo "relay_image=${image}-relay"' in resolve
    jobs = load(RELEASE)["jobs"]
    for name in RELAY_JOBS:
        assert "${{ needs.verify.outputs.relay_image }}" in json.dumps(jobs[name]), name


#: The release tests the flipped copy runs.
RELEASE_TESTS = (
    "test_release_credential_scan.py",
    "test_release_publishes.py",
    "test_release_image_labels.py",
    "test_relay_image.py",
)
#: What those tests read, copied into the flipped tree.
COPIED = (
    ".github",
    "scripts",
    "relay",
    "sdk/python/controlvar",
    "sdk/python/LICENSE",
    "sdk/python/pyproject.toml",
    "tests/relay",
    "tests/sdk-contract/ruleset-vectors.json",
    "backend/Dockerfile",
    "backend/requirements",
    "backend/requirements.txt",
    "frontend/Dockerfile",
    "demo/shoplab/Dockerfile",
    "demo/streampulse/Dockerfile",
    "Makefile",
    "VERSION",
    "REUSE.toml",
    "pyproject.toml",
)


def flipped(text: str) -> str:
    match = PUBLISH_LINE.search(text)
    assert match, "no RELAY_PUBLISH line"
    other = "false" if match.group(1) == "true" else "true"
    return text[: match.start()] + f"  RELAY_PUBLISH: '{other}'" + text[match.end() :]


@pytest.mark.regression
def test_the_release_tests_pass_with_publishing_turned_the_other_way(tmp_path):
    """Turning publishing on (or off) is the RELAY_PUBLISH line alone: in a
    copy of the files the release tests read, with only that line flipped,
    the release tests all pass. So no test pins the value, and the change
    that turns publishing on needs no other edit. In a subprocess, over a
    plain copy: no git."""
    tree = tmp_path / "tree"
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", "node_modules")
    for relative in COPIED:
        source = ROOT / relative
        target = tree / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, target, ignore=ignore)
        else:
            shutil.copy2(source, target)
    tests = tree / "backend" / "tests" / "unit" / "infrastructure"
    tests.mkdir(parents=True)
    for name in RELEASE_TESTS:
        shutil.copy2(Path(__file__).with_name(name), tests / name)

    release = tree / ".github" / "workflows" / "release.yml"
    before = release.read_text(encoding="utf-8")
    after = flipped(before)
    changed = [
        line
        for line in difflib.ndiff(before.splitlines(), after.splitlines())
        if line[:2] in ("- ", "+ ")
    ]
    assert len(changed) == 2 and all("RELAY_PUBLISH:" in line for line in changed), (
        changed
    )
    release.write_text(after, encoding="utf-8")

    # The copied tests import backend.app (the version test) from this tree.
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(
            filter(None, [str(ROOT), os.environ.get("PYTHONPATH")])
        ),
    }
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-o",
            "addopts=",
            "-o",
            "log_cli=false",
            "--rootdir",
            str(tree),
            "-k",
            "not test_the_release_tests_pass_with_publishing_turned_the_other_way",
            *(str(tests / name) for name in RELEASE_TESTS),
        ],
        cwd=tree,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
    )
    tail = (result.stdout + result.stderr)[-6000:]
    assert result.returncode == 0, tail
    passed = re.search(r"(\d+) passed", result.stdout)
    assert passed and int(passed.group(1)) >= 100, tail


# --------------------------------------------------------------------------
# The Dockerfile and what it is built from.
# --------------------------------------------------------------------------


def hadolint_args(text: str) -> Set[str]:
    commands = re.findall(r"\bhadolint\s+([^;\n]+)", joined(text))
    return {
        word
        for command in commands
        for word in command.split()
        if word.endswith("Dockerfile")
    }


@pytest.mark.regression
def test_every_dockerfile_is_on_both_hadolint_lines():
    """lint.yml and `make lint` lint exactly the tree's Dockerfiles."""
    files = set(dockerfiles())
    assert {"backend/Dockerfile", "relay/Dockerfile"} <= files, files
    lint = load(LINT)["jobs"]["lint"]["steps"]
    (step,) = [s for s in lint if s.get("name") == "hadolint"]
    assert hadolint_args(step["run"]) == files
    recipe = (
        MAKEFILE.read_text(encoding="utf-8").split("\nlint: ", 1)[1].split("\n\n", 1)[0]
    )
    assert hadolint_args(recipe) == files


def build_steps(file: str) -> Iterator[Dict[str, Any]]:
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for job in (load(path).get("jobs") or {}).values():
            for step in job.get("steps") or []:
                if "docker/build-push-action" in str(step.get("uses", "")) and (
                    (step.get("with") or {}).get("file") == file
                ):
                    yield step


def test_every_relay_build_has_the_repository_root_as_its_context():
    """BuildKit takes relay/Dockerfile.dockerignore, beside the Dockerfile, in
    place of the context's .dockerignore; its paths are the context root's,
    which is the repository root in every build."""
    steps = list(build_steps("relay/Dockerfile"))
    assert len(steps) >= 4, steps
    assert {s["with"]["context"] for s in steps} == {"."}


def ignore_file_for(dockerfile: str) -> Path:
    """The ignore file BuildKit reads for *dockerfile* built from the
    repository root: `<Dockerfile>.dockerignore` beside it when there is one,
    otherwise the context's own `.dockerignore`."""
    beside = ROOT / f"{dockerfile}.dockerignore"
    return beside if beside.is_file() else ROOT / ".dockerignore"


@pytest.mark.regression
def test_the_relay_ignore_file_allows_exactly_what_the_dockerfile_copies():
    """An allow-list: everything out (`*`), then back in exactly the COPY
    sources, then only exclusions. Matching is BuildKit's to do (Docker Smoke
    builds the image); this holds the two lists equal."""
    path = ignore_file_for("relay/Dockerfile")
    assert path == IGNORE
    lines = [
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert lines[0] == "*", lines
    allowed = [line[1:] for line in lines if line.startswith("!")]
    assert sorted(allowed) == sorted(
        copy_sources(DOCKERFILE.read_text(encoding="utf-8"))
    )
    assert len(allowed) == len(set(allowed)), allowed
    first_exclusion = len(allowed) + 1
    assert all(line.startswith("!") for line in lines[1:first_exclusion]), lines
    assert not any(line.startswith("!") for line in lines[first_exclusion:]), lines


def test_the_relay_image_runs_as_its_own_user_with_a_private_data_directory():
    text = DOCKERFILE.read_text(encoding="utf-8")
    steps = instructions(text)
    users = [
        line.split(None, 1)[1] for line in steps if line.upper().startswith("USER ")
    ]
    assert users == [f"{RELAY_UID}:{RELAY_UID}"], users
    assert f"install -d -o {RELAY_UID} -g {RELAY_UID} -m 0700 {DATA_DIR}" in joined(
        text
    )
    assert f"useradd --uid {RELAY_UID} --gid {RELAY_UID}" in joined(text)
    # The code is root's: no COPY hands it to the relay's user.
    assert not [line for line in steps if line.startswith("COPY") and "--chown" in line]
    env = setting_names_and_values(steps, "ENV")
    assert env["RELAY_LISTEN"] == "0.0.0.0:8081" and env["RELAY_DATA_DIR"] == DATA_DIR
    assert "EXPOSE 8081" in steps


def setting_names_and_values(steps: List[str], instruction: str) -> Dict[str, str]:
    """Every ``NAME=value`` (or legacy ``NAME value``) of a Dockerfile's
    ENV, ARG or LABEL instructions, continuations joined."""
    found: Dict[str, str] = {}
    for line in steps:
        if not line.startswith(instruction + " "):
            continue
        words = shlex.split(line)[1:]
        if words and "=" not in words[0]:
            found[words[0]] = " ".join(words[1:])
            continue
        for word in words:
            name, _, value = word.partition("=")
            found[name] = value
    return found


def test_the_image_runs_python_without_the_working_directory_on_its_path():
    env = setting_names_and_values(
        instructions(DOCKERFILE.read_text(encoding="utf-8")), "ENV"
    )
    assert env["PYTHONSAFEPATH"] == "1", env
    assert env["PYTHONPATH"] == "/app", env


def test_the_relay_image_holds_no_key_and_starts_the_relay_with_no_flags():
    steps = instructions(DOCKERFILE.read_text(encoding="utf-8"))
    names = [
        name
        for instruction in ("ENV", "ARG", "LABEL")
        for name in setting_names_and_values(steps, instruction)
    ]
    assert "RELAY_LISTEN" in names and "VERSION" in names, names
    held = [n for n in names if re.search(r"KEY|TOKEN|SECRET|PASSWORD", n, re.I)]
    assert held == [], held
    (entry,) = [line for line in steps if line.startswith("ENTRYPOINT")]
    assert json.loads(entry.split(None, 1)[1]) == ["python", "-m", "controlvar_relay"]
    assert not [line for line in steps if line.startswith("CMD ")]
    assert "RUN pip install --require-hashes -r /tmp/requirements.lock" in steps


def reuse_licence(path: str) -> str:
    """The licence REUSE.toml gives *path*: the last table that matches."""
    found = ""
    for annotation in tomllib.loads(REUSE.read_text(encoding="utf-8"))["annotations"]:
        for pattern in annotation["path"]:
            assert (
                pattern == "**" or not pattern.count("*") or pattern.endswith("/**")
            ), pattern
            if (
                pattern == "**"
                or path == pattern
                or (pattern.endswith("/**") and path.startswith(pattern[:-2]))
            ):
                found = annotation["SPDX-License-Identifier"]
    return found


def test_the_relay_image_licence_label_names_everything_it_ships():
    """The label is the SPDX expression for the licences of the first-party
    code the image ships: each COPY source's licence by REUSE.toml, and the
    Python SDK's by its own pyproject.toml. scripts/check_image_labels.py
    holds the image to the same expression."""
    text = DOCKERFILE.read_text(encoding="utf-8")
    shipped = [s for s in copy_sources(text) if not s.endswith(".lock")]
    assert "relay/controlvar_relay" in shipped and "sdk/python/controlvar" in shipped
    licences = {reuse_licence(source) for source in shipped}
    sdk = tomllib.loads(
        (ROOT / "sdk/python/pyproject.toml").read_text(encoding="utf-8")
    )
    assert sdk["project"]["license"] == reuse_licence("sdk/python/controlvar") == "MIT"
    expression = " AND ".join(sorted(licences))
    assert f'org.opencontainers.image.licenses="{expression}"' in text
    assert script("check_image_labels").RELAY_LICENSES == expression
    # Every label is an OCI one: no profile label (the relay has none).
    labels = " ".join(line for line in instructions(text) if line.startswith("LABEL "))
    keys = re.findall(r"(\S+)=\"", labels)
    assert keys and all(k.startswith("org.opencontainers.image.") for k in keys), keys


class _Health(http.server.BaseHTTPRequestHandler):
    seen: List[str] = []

    def do_GET(self) -> None:
        type(self).seen.append(self.path)
        self.send_response(200 if self.path == "/health/live" else 503)
        self.end_headers()

    def log_message(self, *args: Any) -> None:
        pass


def health_check() -> List[str]:
    match = re.search(
        r"^HEALTHCHECK [^\n]*\\\n\s+CMD (\[[^\n]*\])$", DOCKERFILE.read_text(), re.M
    )
    assert match, "no exec-form HEALTHCHECK"
    argv = json.loads(match.group(1))
    assert argv[:2] == ["python", "-c"], argv
    return [sys.executable, *argv[1:]]


@pytest.mark.regression
def test_the_health_check_reads_live_on_the_port_relay_listen_names():
    """Run against a local server on a port of its own: the check reads
    RELAY_LISTEN, maps a wildcard host to loopback, uses no proxy, asks for
    /health/live only and fails once nothing answers. Never readiness, which
    would take the relay out of service while the server is down."""
    command = health_check()
    assert "ready" not in command[-1] and "api-key" not in command[-1].lower()
    _Health.seen = []
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Health)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = {"PATH": "/usr/bin:/bin"}
    try:
        for listen, extra in (
            (f"127.0.0.1:{port}", {}),
            (f"0.0.0.0:{port}", {}),
            (
                f"0.0.0.0:{port}",
                {
                    "HTTP_PROXY": "http://127.0.0.1:9",
                    "http_proxy": "http://127.0.0.1:9",
                },
            ),
        ):
            result = subprocess.run(
                command,
                env={**base, **extra, "RELAY_LISTEN": listen},
                capture_output=True,
                timeout=30,
            )
            assert result.returncode == 0, (listen, extra, result.stderr)
    finally:
        server.shutdown()
        server.server_close()
    assert set(_Health.seen) == {"/health/live"}, _Health.seen
    stopped = subprocess.run(
        command,
        env={**base, "RELAY_LISTEN": f"127.0.0.1:{port}"},
        capture_output=True,
        timeout=30,
    )
    assert stopped.returncode != 0


# --------------------------------------------------------------------------
# The lock: checked, audited, licensed, and refreshed with the API's.
# --------------------------------------------------------------------------


def lock_pins(path: Path) -> Dict[str, str]:
    pins, problems = script("check_requirements_lock").lock_entries(path)
    assert not problems, problems
    return pins


def image_locks() -> Set[str]:
    """Every hashed lock a Dockerfile copies in to install, by its path in
    the tree (backend/Dockerfile's `modules*` glob is modules/)."""
    found = set()
    for dockerfile in dockerfiles():
        for source in copy_sources((ROOT / dockerfile).read_text(encoding="utf-8")):
            if source.endswith(".lock"):
                found.add(source.replace("modules*", "modules"))
    return found


@pytest.mark.regression
def test_every_lock_an_image_installs_is_checked_audited_and_licensed():
    """Each is a pair the lock check holds to its pins, a shipped closure the
    advisory audit covers, and either an input of the licence record or
    (the relay's) a subset of runtime.lock, which is one, at its versions."""
    locks = image_locks()
    assert {"backend/requirements/runtime.lock", "relay/requirements.lock"} <= locks, (
        locks
    )
    pairs = {
        lock.relative_to(ROOT).as_posix()
        for _, lock, _ in script("check_requirements_lock").PAIRS
    }
    shipped = {p.as_posix() for p in script("audit_dependencies").SHIPPED_FILES}
    licensed = {
        p.relative_to(ROOT).as_posix()
        for p in script("generate_third_party_licenses").REQUIREMENTS
    }
    runtime = lock_pins(RUNTIME_LOCK)
    for lock in sorted(locks):
        if not (ROOT / lock).is_file():
            assert lock.startswith("modules/"), lock  # a core checkout
            continue
        assert lock in pairs, f"{lock} is not checked against its pins"
        assert lock in shipped, f"{lock} is not audited as shipped"
        if lock not in licensed:
            pins = lock_pins(ROOT / lock)
            stray = {n: v for n, v in pins.items() if runtime.get(n) != v}
            assert not stray, (
                f"{lock} pins {stray}, which runtime.lock's licence record does not cover"
            )


@pytest.mark.regression
def test_the_relay_lock_names_only_what_the_api_image_ships():
    """relay/requirements.lock is resolved under runtime.lock: every package
    in it is in runtime.lock at the same version."""
    relay, runtime = lock_pins(LOCK), lock_pins(RUNTIME_LOCK)
    assert {"starlette", "uvicorn", "httpx"} <= set(relay), relay
    assert {n: v for n, v in relay.items() if runtime.get(n) != v} == {}


def uv_compile(text: str, output: str) -> List[str]:
    """The words of the one `uv pip compile ... -o <output>` in *text*."""
    commands = [
        shlex.split(line.split("uv pip compile", 1)[1].split(";", 1)[0])
        for line in joined(text).splitlines()
        if "uv pip compile" in line and f"-o {output}" in line
    ]
    assert len(commands) == 1, commands
    return commands[0]


@pytest.mark.regression
def test_lock_relay_and_the_dependabot_refresh_compile_the_relay_lock_alike():
    """dependabot-lock.yml spells the uv command out rather than running the
    branch's Makefile, so the two must say the same: the constraint above
    all."""
    makefile = MAKEFILE.read_text(encoding="utf-8")
    recipe = makefile.split("\nlock-relay: ", 1)[1].split("\n\n", 1)[0]
    refresh = runs(load(DEPENDABOT_LOCK)["jobs"]["refresh"])
    made = uv_compile(recipe, "relay/requirements.lock")
    assert made == uv_compile(refresh, "relay/requirements.lock")
    assert made[made.index("--constraint") + 1] == "backend/requirements/runtime.lock"
    lock_target = re.search(r"^lock: (.*?) ##", makefile, re.M)
    assert lock_target, "no `lock:` target"
    order = lock_target.group(1).split()
    assert order.index("lock-runtime") < order.index("lock-relay"), order


def test_the_dependabot_refresh_takes_relay_bumps_and_commits_the_relay_lock():
    """A pull request that bumps only relay/requirements.txt is picked up, the
    relay lock is regenerated after runtime.lock (its constraint), and it is
    the one other file the refresh may change and commits."""
    refresh = load(DEPENDABOT_LOCK)["jobs"]["refresh"]
    (find,) = [s for s in refresh["steps"] if s.get("id") == "find"]
    assert '. == "relay/requirements.txt"' in find["run"]
    text = runs(refresh)
    runtime_at = text.index("-o backend/requirements/runtime.lock")
    relay_at = text.index("-o relay/requirements.lock")
    assert runtime_at < relay_at
    assert (
        "relay/requirements\\.lock" in text
        and "git add relay/requirements.lock" in text
    )


@pytest.mark.regression
def test_every_dockerfile_directory_is_watched_by_dependabot():
    """Dependabot's docker entry watches each image's base image."""
    (docker,) = [
        u for u in load(DEPENDABOT)["updates"] if u["package-ecosystem"] == "docker"
    ]
    watched = set(docker["directories"])
    wanted = {"/" + str(Path(f).parent.as_posix()) for f in dockerfiles()}
    assert watched == wanted, (sorted(watched), sorted(wanted))


# --------------------------------------------------------------------------
# Docker Smoke and the release check the image with tests/relay/smoke.sh.
# --------------------------------------------------------------------------


def docker_smoke() -> List[Dict[str, Any]]:
    return load(PR_GATE)["jobs"]["docker-smoke"]["steps"]


def test_docker_smoke_builds_the_relay_image_with_a_cache_of_its_own():
    steps = docker_smoke()
    builds = [s for s in steps if "docker/build-push-action" in str(s.get("uses", ""))]
    (relay,) = [s for s in builds if s["with"]["file"] == "relay/Dockerfile"]
    assert (
        relay["with"]["load"] is True and relay["with"]["tags"] == "controlvar-relay:ci"
    )
    assert relay["with"]["cache-to"] == "type=gha,scope=relay,mode=max"
    others = " ".join(
        str(s["with"].get("cache-to", "")) + str(s["with"].get("cache-from", ""))
        for s in builds
        if s is not relay
    )
    assert "scope=relay" not in others


@pytest.mark.regression
def test_docker_smoke_runs_the_relay_smoke_once_after_the_key_and_before_the_rest():
    """The relay's step: once, after the API key step and before the steps that
    re-create the api (LLM, ALB), on the image the job built."""
    steps = docker_smoke()
    names = [str(s.get("name", "")) for s in steps]
    smoke = [
        i
        for i, s in enumerate(steps)
        if "tests/relay/smoke.sh" in str(s.get("run", ""))
    ]
    assert len(smoke) == 1, smoke
    script = steps[smoke[0]]["run"].strip().splitlines()
    assert script[-1] == "bash tests/relay/smoke.sh all controlvar-relay:ci", script
    key = next(i for i, n in enumerate(names) if "create an API key" in n)
    llm = next(i for i, n in enumerate(names) if n.startswith("LLM proxy"))
    alb = next(i for i, n in enumerate(names) if n.startswith("ALB topology"))
    assert key < smoke[0] < llm < alb


def test_the_logs_and_teardown_name_every_compose_override():
    text = runs({"steps": docker_smoke()}) + SMOKE.read_text(encoding="utf-8")
    overrides = set(re.findall(r"-f (tests/\S+\.yml)", text))
    assert "tests/relay/docker-compose.relay.yml" in overrides, overrides
    for name in ("Container logs (on failure)", "Tear down"):
        (step,) = [s for s in docker_smoke() if s.get("name") == name]
        for override in overrides:
            assert f"-f {override}" in step["run"], (name, override)


def test_the_smoke_restores_the_api_and_keeps_its_keys_out_of_the_log():
    """The step makes the relay's key (sdk:ruleset) and a client's, and masks
    both before it runs anything else; the script restores the api."""
    text = SMOKE.read_text(encoding="utf-8")
    cleanup = text.split("cleanup() {", 1)[1].split("\n}\n", 1)[0]
    assert "docker compose -f docker-compose.yml up -d --wait --no-build api" in cleanup
    assert "trap cleanup EXIT" in text
    (step,) = [
        s for s in docker_smoke() if "tests/relay/smoke.sh" in str(s.get("run", ""))
    ]
    lines = [line.strip() for line in step["run"].splitlines()]
    named = [line for line in lines if "RELAY_SMOKE_" in line]
    assert [line.split("=")[0] for line in named[:2]] == [
        "RELAY_SMOKE_SERVER_KEY",
        "RELAY_SMOKE_CLIENT_KEY",
    ], named
    assert named[2:] == [
        'echo "::add-mask::$RELAY_SMOKE_SERVER_KEY"',
        'echo "::add-mask::$RELAY_SMOKE_CLIENT_KEY"',
        "export RELAY_SMOKE_SERVER_KEY RELAY_SMOKE_CLIENT_KEY",
    ], named
    first = lines.index(named[0])
    assert lines[first : first + 5] == named, lines
    assert lines[first + 5] == "bash tests/relay/smoke.sh all controlvar-relay:ci"
    # Command tracing would print both keys before their masks: the step
    # sets its shell options once, on its first line, and names no shell; the
    # script never turns tracing on.
    assert lines[0] == "set -euo pipefail", lines[0]
    assert [line for line in lines if re.match(r"set\s", line)] == [lines[0]], lines
    assert "shell" not in step, step.get("shell")
    assert "xtrace" not in step["run"]
    tracing = re.compile(r"^\s*(?:set|bash|sh)(?=\s)[^#\n]*(?:\s-\w*x|xtrace)", re.M)
    assert tracing.search(step["run"]) is None, tracing.search(step["run"])
    assert tracing.search(text) is None, tracing.search(text)
    assert '"scopes":["sdk:ruleset"]' in step["run"]
    assert "--network none" in text
    assert f"RELAY_UID={RELAY_UID}" in text
    vectors = re.search(r"^VECTORS=(\S+)$", text, re.M)
    assert vectors and (ROOT / vectors.group(1)).is_file()
    result = subprocess.run(["bash", "-n", str(SMOKE)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_the_compose_override_takes_the_relays_key_from_the_environment():
    relay = load(OVERRIDE)["services"]["relay"]
    assert (
        relay["environment"]["CONTROLVAR_SERVER_KEY"] == "${RELAY_SMOKE_SERVER_KEY:-}"
    )
    assert relay["environment"]["CONTROLVAR_API_URL"] == "http://api:8000"
    assert "controlvar-relay:" in relay["image"]


def test_the_release_checks_the_image_it_scanned_with_the_same_script():
    steps = load(RELEASE)["jobs"]["relay-image"]["steps"]
    (load_build,) = [
        s for s in steps if "docker/build-push-action" in str(s.get("uses", ""))
    ]
    (check,) = [s for s in steps if "tests/relay/smoke.sh" in str(s.get("run", ""))]
    assert check["run"].strip() == 'bash tests/relay/smoke.sh image "$SCAN_IMAGE"'
    assert check["env"]["SCAN_IMAGE"] == load_build["with"]["tags"]
    (labels,) = [s for s in steps if "check_image_labels.py" in str(s.get("run", ""))]
    assert (
        "--relay" in labels["run"]
        and labels["env"]["SCAN_IMAGE"] == load_build["with"]["tags"]
    )


# --------------------------------------------------------------------------
# The smoke's check of the image's settings, run here on written inspect
# documents: no Docker. The Python base image sets GPG_KEY itself; the check
# is of what the relay's build adds to the base image's settings or changes.
# --------------------------------------------------------------------------

BASE_LAYERS = ["sha256:" + c * 64 for c in "abcd"]
BASE_ENV = [
    "PATH=/usr/local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
    "LANG=C.UTF-8",
    "GPG_KEY=" + "A0" * 20,
    "PYTHON_VERSION=3.11.14",
    "PYTHON_SHA256=" + "0" * 64,
]
RELAY_ENV = [
    "PATH=/opt/venv/bin:" + BASE_ENV[0].split("=", 1)[1],
    *BASE_ENV[1:],
    "PYTHONUNBUFFERED=1",
    "PYTHONDONTWRITEBYTECODE=1",
    "PYTHONSAFEPATH=1",
    "PYTHONPATH=/app",
    "RELAY_LISTEN=0.0.0.0:8081",
    f"RELAY_DATA_DIR={DATA_DIR}",
]


def smoke_python(tag: str) -> str:
    """The Python the smoke script runs between ``<<'tag'`` and ``tag``."""
    (found,) = re.findall(
        rf"<<'{tag}'\n(.*?)\n{tag}\n", SMOKE.read_text(encoding="utf-8"), re.S
    )
    return found


def base_inspect(env: Optional[List[str]] = None) -> Dict[str, Any]:
    return {
        "Os": "linux",
        "Architecture": "amd64",
        "Config": {"Env": BASE_ENV if env is None else env, "Cmd": ["python3"]},
        "RootFS": {"Type": "layers", "Layers": list(BASE_LAYERS)},
    }


def relay_inspect(env: Optional[List[str]] = None) -> Dict[str, Any]:
    return {
        "Os": "linux",
        "Architecture": "amd64",
        "Config": {
            "User": f"{RELAY_UID}:{RELAY_UID}",
            "Entrypoint": ["python", "-m", "controlvar_relay"],
            "Cmd": None,
            "ExposedPorts": {"8081/tcp": {}},
            "Env": RELAY_ENV if env is None else env,
            "Healthcheck": {"Test": ["CMD", "python", "-c", "open('/health/live')"]},
        },
        "RootFS": {
            "Type": "layers",
            "Layers": [*BASE_LAYERS, "sha256:" + "e" * 64, "sha256:" + "f" * 64],
        },
    }


def config_check(
    tmp_path: Path, image: Dict[str, Any], base: Dict[str, Any]
) -> "subprocess.CompletedProcess[str]":
    (tmp_path / "inspect.json").write_text(json.dumps([image]), encoding="utf-8")
    (tmp_path / "base.json").write_text(json.dumps([base]), encoding="utf-8")
    return subprocess.run(
        [
            sys.executable,
            "-",
            str(tmp_path / "inspect.json"),
            RELAY_UID,
            str(tmp_path / "base.json"),
            "python:3.11-slim",
        ],
        input=smoke_python("CONFIG_PY"),
        capture_output=True,
        text=True,
    )


@pytest.mark.regression
def test_the_settings_check_passes_the_base_images_own_gpg_key(tmp_path):
    """Docker Smoke's first run of the check refused the image for GPG_KEY,
    which the Python base image sets and relay/Dockerfile does not."""
    result = config_check(tmp_path, relay_inspect(), base_inspect())
    assert result.returncode == 0, result.stdout + result.stderr
    assert "none names a key" in result.stdout, result.stdout
    assert "the base image's own: ['GPG_KEY']" in result.stdout, result.stdout
    assert "RELAY_LISTEN" in result.stdout and "LANG" not in result.stdout


@pytest.mark.parametrize(
    "setting",
    [
        "RELAY_API_KEY=x",
        "RELAY_TOKEN=x",
        "CONTROLVAR_SERVER_KEY=x",
        "client_secret=x",
        "DbPassword=x",
        "RELAY_API_KEY=",
        # The base image's own name, with another value: the build's now.
        "GPG_KEY=0000",
    ],
)
def test_the_settings_check_refuses_a_key_the_relays_build_sets(tmp_path, setting):
    name = setting.split("=", 1)[0]
    env = [item for item in RELAY_ENV if item.split("=", 1)[0] != name] + [setting]
    result = config_check(tmp_path, relay_inspect(env), base_inspect())
    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stdout.splitlines() == [
        f"::error::the relay's build sets ['{name}']: a key arrives only at run time"
    ]


def test_the_settings_check_takes_no_key_name_on_trust(tmp_path):
    """GPG_KEY passes only because the base image inspected sets the same
    value: against a base image without it, it is the build's and refused."""
    without = [item for item in BASE_ENV if not item.startswith("GPG_KEY=")]
    result = config_check(tmp_path, relay_inspect(), base_inspect(without))
    assert result.returncode == 1, result.stdout + result.stderr
    assert "the relay's build sets ['GPG_KEY']" in result.stdout, result.stdout
    # And the script names it in its header only: no list of names let through.
    lines = SMOKE.read_text(encoding="utf-8").splitlines()
    assert [n for n in lines if "GPG_KEY" in n and not n.startswith("#")] == []


@pytest.mark.parametrize(
    "layers",
    [
        # Another image altogether, the same image under the base's name, the
        # base with a layer of its own changed, and one with no layers read.
        ["sha256:" + "9" * 64],
        [*BASE_LAYERS, "sha256:" + "e" * 64, "sha256:" + "f" * 64],
        [*BASE_LAYERS[:3], "sha256:" + "9" * 64],
        [],
    ],
)
def test_the_settings_check_fails_when_the_image_is_not_built_on_the_base(
    tmp_path, layers
):
    """Without this the comparison would pass whatever it was handed as the
    base image: the image itself has every setting the image has."""
    base = base_inspect(RELAY_ENV + ["RELAY_API_KEY=x"])
    base["RootFS"]["Layers"] = layers
    image = relay_inspect(RELAY_ENV + ["RELAY_API_KEY=x"])
    result = config_check(tmp_path, image, base)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "is not built on python:3.11-slim as pulled now" in result.stdout


def base_name(
    tmp_path: Path, dockerfile: str, image: Optional[Dict[str, Any]] = None
) -> "subprocess.CompletedProcess[str]":
    (tmp_path / "Dockerfile").write_text(dockerfile, encoding="utf-8")
    (tmp_path / "inspect.json").write_text(
        json.dumps([relay_inspect() if image is None else image]), encoding="utf-8"
    )
    return subprocess.run(
        [
            sys.executable,
            "-",
            str(tmp_path / "Dockerfile"),
            str(tmp_path / "inspect.json"),
        ],
        input=smoke_python("BASE_PY"),
        capture_output=True,
        text=True,
    )


def from_lines(steps: List[str]) -> List[str]:
    return [line for line in steps if line.upper().startswith("FROM ")]


def test_the_smoke_reads_the_base_image_from_the_dockerfile_and_pulls_it(tmp_path):
    text = DOCKERFILE.read_text(encoding="utf-8")
    result = base_name(tmp_path, text)
    assert result.returncode == 0, result.stderr
    steps = instructions(text)
    version = setting_names_and_values(
        steps[: steps.index(from_lines(steps)[0])], "ARG"
    )
    last = from_lines(steps)[-1].split()[1]
    assert last == "python:${PYTHON_VERSION}-slim", last
    wanted = last.replace("${PYTHON_VERSION}", version["PYTHON_VERSION"])
    assert result.stdout == f"{wanted} linux/amd64\n", result.stdout
    arm = dict(relay_inspect(), Architecture="arm64", Variant="v8")
    assert base_name(tmp_path, text, arm).stdout == f"{wanted} linux/arm64/v8\n"
    # The script takes the name from that output and from nowhere else, pulls
    # it for the image's platform, and hands the check what it pulled.
    smoke = SMOKE.read_text(encoding="utf-8")
    before, after = smoke.split("\nBASE_PY\n", 1)
    assert 'python3 - relay/Dockerfile "$work/inspect.json" >"$work/base.txt"' in before
    assert after.splitlines()[:3] == [
        'read -r BASE PLATFORM <"$work/base.txt"',
        'docker pull --quiet --platform "$PLATFORM" "$BASE" >/dev/null',
        'docker image inspect "$BASE" >"$work/base.json"',
    ], after.splitlines()[:3]
    assert smoke.count("read -r BASE PLATFORM") == 1
    assert re.findall(r"^\s*(?:export\s+)?(?:BASE|PLATFORM)=", smoke, re.M) == []
    assert "${BASE:" not in smoke and "${BASE-" not in smoke
    # No workflow builds the relay on another Python than the Dockerfile's
    # default: the name read here is the one every build used.
    for workflow in (PR_GATE, RELEASE):
        for job in load(workflow)["jobs"].values():
            for step in job.get("steps", []):
                if step.get("with", {}).get("file") == "relay/Dockerfile":
                    assert "PYTHON_VERSION" not in str(step["with"].get("build-args"))


@pytest.mark.parametrize(
    "dockerfile, why",
    [
        ("ARG V=3\nFROM python:${V} AS builder\nFROM builder\n", "'builder'"),
        ("FROM python:3 AS a\nFROM a AS runtime\n", "'a'"),
        ("FROM python:${PYTHON_VERSION}-slim AS runtime\n", "['PYTHON_VERSION']"),
        ("FROM a AS b\nARG V=3\nFROM python:$V\n", "['V']"),
        ("FROM --platform=linux/amd64 python:3 AS runtime\n", "--platform"),
        ("FROM scratch\n", "'scratch'"),
        ("RUN true\n", "no FROM line"),
    ],
)
def test_the_smoke_stops_on_a_base_image_it_cannot_name(tmp_path, dockerfile, why):
    result = base_name(tmp_path, dockerfile)
    assert result.returncode == 1 and result.stdout == "", result.stdout
    assert result.stderr.startswith(
        "::error::relay/Dockerfile's base image cannot be read: "
    )
    assert why in result.stderr, result.stderr
