"""What a release publishes, read from ``.github/workflows/release.yml`` (#1142).

A release starts from a tag. It pushes four images, the API and the dashboard
in the core and full profiles, each tagged ``<profile>-<version>`` and built
for ``linux/amd64`` only; it signs each one and attests its SPDX SBOM, and
attaches the same SBOM files to the GitHub release. While publishing it is on
(RELAY_PUBLISH), it also pushes the flag relay's image, tagged ``<version>``,
signed, with its SBOM attested on the image only. A pre-release (a version
with a ``-``) never moves the floating ``:core`` / ``:full`` tags. And the
version the API reports is the repository's ``VERSION`` file.

The jobs that push are read from the workflow, not typed: every job with a
build step whose ``push`` is true.

YAML and text reads, plus one in-process request: no Docker, no registry.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import pytest
import yaml
from fastapi.testclient import TestClient

from backend.app.core.config import settings
from backend.app.main import app

pytestmark = [pytest.mark.unit]

REPO_ROOT = Path(__file__).resolve().parents[4]
RELEASE = REPO_ROOT / ".github" / "workflows" / "release.yml"

#: The platform setting each Dockerfile's builds read, and whether its job
#: builds one image per profile. A pushing job that builds any other
#: Dockerfile fails test_every_pushing_job_builds_a_known_image.
FAMILIES = {
    "backend/Dockerfile": ("API_PLATFORMS", True),
    "frontend/Dockerfile": ("WEB_PLATFORMS", True),
    "relay/Dockerfile": ("RELAY_PLATFORMS", False),
}


def built_file(job: Dict[str, Any]) -> str:
    (file,) = {
        str(step["with"]["file"])
        for step in job["steps"]
        if str(step.get("uses", "")).startswith("docker/build-push-action@")
    }
    return file


def _pushing_jobs() -> Dict[str, Dict[str, Any]]:
    """Every job with a build-push step that pushes (`push: true`)."""
    if not RELEASE.is_file():
        return {}
    jobs = yaml.safe_load(RELEASE.read_text(encoding="utf-8"))["jobs"]
    return {
        name: job
        for name, job in sorted(jobs.items())
        if any(
            str(step.get("uses", "")).startswith("docker/build-push-action@")
            and (step.get("with") or {}).get("push") is True
            for step in job.get("steps", [])
        )
    }


IMAGE_JOBS = tuple(_pushing_jobs())
#: The pushing jobs that build one image per profile, and the others.
PROFILE_JOBS = tuple(
    name
    for name, job in _pushing_jobs().items()
    if FAMILIES.get(built_file(job), ("", True))[1]
)
SINGLE_JOBS = tuple(name for name in IMAGE_JOBS if name not in PROFILE_JOBS)

needs_workflows = pytest.mark.skipif(
    not RELEASE.is_file(), reason="this tree has no .github/workflows"
)


@pytest.fixture(scope="module")
def workflow() -> Dict[str, Any]:
    return yaml.safe_load(RELEASE.read_text(encoding="utf-8"))


def triggers(workflow: Dict[str, Any]) -> Dict[str, Any]:
    # PyYAML reads the bare key `on` as True.
    return workflow.get("on", workflow.get(True))


def runs(job: Dict[str, Any]) -> str:
    return "\n".join(str(step.get("run", "")) for step in job["steps"])


@needs_workflows
def test_a_release_starts_from_a_tag(workflow):
    on = triggers(workflow)
    assert set(on) == {"workflow_call", "push", "workflow_dispatch"}
    assert on["push"] == {"tags": ["v*"]}
    assert on["workflow_call"]["inputs"]["tag"]["required"] is True
    assert on["workflow_dispatch"]["inputs"]["tag"]["required"] is True
    verify = workflow["jobs"]["verify"]
    checkout = next(
        s for s in verify["steps"] if s.get("uses", "").startswith("actions/checkout")
    )
    assert checkout["with"]["ref"] == "${{ steps.resolve.outputs.tag }}"


@needs_workflows
def test_every_pushing_job_builds_a_known_image(workflow):
    """The pushing jobs are read from the workflow; each must build an image
    the tests here describe, and the reader must still find the two that
    always push (a positive control: the tests below are not vacuous)."""
    assert {"api-images", "web-images"} <= set(PROFILE_JOBS), PROFILE_JOBS
    for job in IMAGE_JOBS:
        assert built_file(workflow["jobs"][job]) in FAMILIES, job


@needs_workflows
@pytest.mark.parametrize("job", PROFILE_JOBS)
def test_each_image_is_both_profiles_tagged_with_the_version_and_amd64_only(
    workflow, job
):
    spec = workflow["jobs"][job]
    setting, _ = FAMILIES[built_file(spec)]
    assert workflow["env"]["API_PLATFORMS"] == "linux/amd64"
    assert workflow["env"]["WEB_PLATFORMS"] == "linux/amd64"
    assert spec["strategy"]["matrix"]["profile"] == ["core", "full"]
    assert 'tags="${IMAGE}:${PROFILE}-${VERSION}"' in runs(spec)
    platforms = {
        step["with"]["platforms"]
        for step in spec["steps"]
        if "platforms" in (step.get("with") or {})
    }
    assert platforms == {"${{ env.%s }}" % setting}


@needs_workflows
@pytest.mark.parametrize("job", SINGLE_JOBS)
def test_the_relay_image_is_tagged_with_the_version_and_amd64_only(workflow, job):
    """The flag relay's image: one image, `<version>`, no profile."""
    spec = workflow["jobs"][job]
    setting, _ = FAMILIES[built_file(spec)]
    assert workflow["env"][setting] == "linux/amd64"
    assert "strategy" not in spec
    assert 'tags="${IMAGE}:${VERSION}"' in runs(spec)
    platforms = {
        step["with"]["platforms"]
        for step in spec["steps"]
        if "platforms" in (step.get("with") or {})
    }
    assert platforms == {"${{ env.%s }}" % setting}


@needs_workflows
def test_the_web_image_is_the_api_image_name_with_web(workflow):
    resolve = workflow["jobs"]["verify"]["steps"][0]["run"]
    assert '"web_image=${image}-web"' in resolve


@needs_workflows
def test_the_relay_image_is_the_api_image_name_with_relay(workflow):
    resolve = workflow["jobs"]["verify"]["steps"][0]["run"]
    assert '"relay_image=${image}-relay"' in resolve
    assert workflow["jobs"]["verify"]["outputs"]["relay_image"] == (
        "${{ steps.resolve.outputs.relay_image }}"
    )


@needs_workflows
def test_the_image_path_and_signing_identity_follow_the_repository(workflow):
    """Nothing names the repository: the image path and the identity the notes
    give come from github.repository, so a rename or a transfer moves both."""
    resolve = workflow["jobs"]["verify"]["steps"][0]
    assert resolve["env"]["REPOSITORY"] == "${{ github.repository }}"
    assert (
        "image=\"${REGISTRY}/$(echo \"$REPOSITORY\" | tr '[:upper:]' '[:lower:]')\""
        in resolve["run"]
    )
    notes = "\n".join(runs(job) for job in workflow["jobs"].values())
    assert (
        'identity="^https://github\\\\.com/${REPOSITORY}/\\\\.github/workflows/'
        in notes
    )


@needs_workflows
@pytest.mark.parametrize("job", IMAGE_JOBS)
def test_each_image_is_signed_and_carries_its_sbom_as_an_attestation(workflow, job):
    text = runs(workflow["jobs"][job])
    assert 'cosign sign --yes "${IMAGE}@${DIGEST}"' in text
    assert "cosign attest --yes --type spdxjson" in text


@needs_workflows
def test_the_github_release_carries_the_same_sbom_files(workflow):
    publish = workflow["jobs"]["publish"]
    download = next(
        s
        for s in publish["steps"]
        if s.get("uses", "").startswith("actions/download-artifact")
    )
    assert download["with"]["pattern"] == "sbom-*"
    assert 'gh release upload "$TAG" sboms/* --clobber' in runs(publish)
    for job in IMAGE_JOBS:
        spec = workflow["jobs"][job]
        uploads = [
            s["with"]["path"]
            for s in spec["steps"]
            if s.get("uses", "").startswith("actions/upload-artifact")
        ]
        if FAMILIES[built_file(spec)][1]:
            assert uploads and all(p.endswith(".spdx.json") for p in uploads), job
        else:
            # The flag relay's SBOM is attested on the image only: `publish`
            # does not wait for its job, and would attach whatever `sbom-*`
            # it found when it ran.
            assert uploads == [], job


@needs_workflows
def test_a_pre_release_never_moves_the_floating_tags(workflow):
    resolve = workflow["jobs"]["verify"]["steps"][0]["run"]
    assert "*-*) prerelease=true ;;" in resolve
    assert workflow["jobs"]["floating-tags"]["if"] == (
        "needs.verify.outputs.prerelease == 'false'"
    )


def test_the_api_reports_the_version_file():
    version = (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()
    assert settings.VERSION == version
    assert TestClient(app).get("/api/v1/modules").json()["version"] == version
