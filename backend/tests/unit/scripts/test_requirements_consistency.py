"""The three requirements files must agree, and something must watch them all.

``backend/requirements.txt`` is the superset every CI job and every developer
venv installs.  ``backend/requirements/runtime.txt`` (+ ``.lock``) is the
subset the shipped image installs, and its own header says "Keep the pins
identical to backend/requirements.txt".  Nothing enforced that, and Dependabot
watched only ``/backend`` -- whose pip file fetcher sees ``requirements.txt``
at that directory's root, not ``requirements/runtime.txt`` below it and not
referenced by any ``-r``.  A security bump could therefore land in
``requirements.txt``, go green, and ship an image still running the old
version.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[4]
DEPENDABOT = REPO_ROOT / ".github" / "dependabot.yml"
SCRIPT = REPO_ROOT / "scripts" / "check_requirements_lock.py"

if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))


@pytest.fixture
def checker():
    if not SCRIPT.is_file():
        pytest.skip("this tree has no scripts/check_requirements_lock.py")
    import check_requirements_lock

    return check_requirements_lock


class TestTheSupersetCheck:
    @staticmethod
    def _write(tmp_path: Path, name: str, body: str) -> Path:
        path = tmp_path / name
        path.write_text(body)
        return path

    @pytest.mark.regression
    def test_a_pin_bumped_in_one_file_only_is_reported(self, checker, tmp_path):
        """The Dependabot shape: requirements.txt moves, runtime.txt does not."""
        subset = self._write(tmp_path, "runtime.txt", "fastapi==0.141.1\n")
        superset = self._write(tmp_path, "requirements.txt", "fastapi==0.142.0\n")
        problems = checker.check_superset(subset, superset, every_pin=True)
        assert len(problems) == 1
        assert "fastapi" in problems[0]
        assert "0.141.1" in problems[0] and "0.142.0" in problems[0]

    @pytest.mark.regression
    def test_a_runtime_pin_absent_from_the_superset_is_reported(
        self, checker, tmp_path
    ):
        subset = self._write(tmp_path, "runtime.txt", "watchtower==3.4.0\n")
        superset = self._write(tmp_path, "requirements.txt", "fastapi==0.141.1\n")
        problems = checker.check_superset(subset, superset, every_pin=True)
        assert len(problems) == 1
        assert "watchtower" in problems[0]

    def test_module_only_pins_are_allowed_to_be_module_only(self, checker, tmp_path):
        """python3-saml and authlib belong nowhere but
        modules/requirements.txt, so that pair compares shared pins only."""
        subset = self._write(
            tmp_path, "modules.txt", "python3-saml==1.16.0\nrequests==2.34.2\n"
        )
        superset = self._write(tmp_path, "requirements.txt", "requests==2.34.2\n")
        assert checker.check_superset(subset, superset, every_pin=False) == []
        assert checker.check_superset(subset, superset, every_pin=True) != []

    def test_the_real_tree_is_consistent(self, checker, capsys):
        assert checker.main() == 0, capsys.readouterr().out


LOCKED = "    --hash=sha256:" + "0" * 64 + "\n"


class TestTheLocks:
    """Each lock against its pins, and the locks against each other."""

    @staticmethod
    def _write(tmp_path: Path, name: str, body: str) -> Path:
        path = tmp_path / name
        path.write_text(body)
        return path

    def test_the_relay_image_lock_is_checked_against_its_pins(self, checker):
        """relay/Dockerfile installs relay/requirements.lock."""
        assert (
            REPO_ROOT / "relay" / "requirements.txt",
            REPO_ROOT / "relay" / "requirements.lock",
            True,
        ) in checker.PAIRS

    @pytest.mark.regression
    def test_a_relay_pin_bumped_without_its_lock_is_reported(self, checker, tmp_path):
        pins = self._write(tmp_path, "requirements.txt", "uvicorn==0.55.0\n")
        lock = self._write(
            tmp_path, "requirements.lock", "uvicorn==0.54.0 \\\n" + LOCKED
        )
        _, problems = checker.check_pair(pins, lock)
        assert len(problems) == 1 and "0.55.0" in problems[0], problems

    @pytest.mark.regression
    def test_two_locks_that_name_one_package_at_two_versions_fail(
        self, checker, tmp_path, monkeypatch, capsys
    ):
        """The full image installs the API's two locks one over the other, and
        the relay's lock is held to the API image's versions: a package two
        locks pin differently fails, whichever locks they are."""
        first = self._write(tmp_path, "a.txt", "anyio==4.15.1\n")
        first_lock = self._write(tmp_path, "a.lock", "anyio==4.15.1 \\\n" + LOCKED)
        second = self._write(tmp_path, "b.txt", "")
        second_lock = self._write(tmp_path, "b.lock", "anyio==4.16.0 \\\n" + LOCKED)
        monkeypatch.setattr(checker, "ROOT", tmp_path)
        monkeypatch.setattr(
            checker, "PAIRS", [(first, first_lock, True), (second, second_lock, True)]
        )
        monkeypatch.setattr(checker, "SUPERSETS", [])
        assert checker.main() == 1
        out = capsys.readouterr().out
        assert "anyio: a.lock pins 4.15.1, b.lock pins 4.16.0" in out, out


@pytest.mark.skipif(
    not DEPENDABOT.is_file(), reason="this tree has no .github/dependabot.yml"
)
class TestDependabotCoverage:
    @staticmethod
    def _pip_directories() -> set[str]:
        config = yaml.safe_load(DEPENDABOT.read_text())
        directories: set[str] = set()
        for update in config["updates"]:
            if update["package-ecosystem"] != "pip":
                continue
            if "directory" in update:
                directories.add(update["directory"])
            directories.update(update.get("directories", []))
        return directories

    @pytest.mark.regression
    def test_the_backend_is_watched_once(self):
        """`/backend` covers backend/requirements.txt AND the pin files under
        backend/requirements/: Dependabot's pip fetcher reads a `requirements/`
        subdirectory of the named directory (PR #119, "in /backend", bumped
        pandas in both files). A second entry for `/backend/requirements`
        re-reads the parent's file and opens a duplicate of every pull request
        (#120/#123, #121/#124) -- it must not come back."""
        directories = self._pip_directories()
        assert "/backend" in directories, (
            f"nothing watches backend/requirements.txt; pip entries: {sorted(directories)}"
        )
        assert "/backend/requirements" not in directories, (
            "`/backend/requirements` duplicates the `/backend` entry: Dependabot "
            "reads the requirements/ subdirectory from `/backend` already"
        )

    def test_the_acceptance_pins_move_with_the_backend(self):
        """tests/acceptance/requirements.txt pins pytest, pydantic, PyYAML and
        the numerics at backend/requirements.txt's versions, and the lock check
        fails when they differ. In an entry of its own, a bump to one of them
        would arrive in a pull request of its own and stay red, as a CDK pin
        once did; in the `/backend` entry, a shared pin moves in one pull
        request."""
        config = yaml.safe_load(DEPENDABOT.read_text())
        backend = [
            update
            for update in config["updates"]
            if update["package-ecosystem"] == "pip"
            and "/backend" in update.get("directories", [update.get("directory")])
        ]
        assert len(backend) == 1, backend
        assert "/tests/acceptance" in backend[0].get("directories", []), backend[0]

    def test_the_relay_pins_move_with_the_backend(self, checker):
        """relay/requirements.txt pins uvicorn and httpx at
        backend/requirements.txt's versions, and the lock check holds that
        pair; in the `/backend` entry, a bump moves both files in one pull
        request."""
        relay = REPO_ROOT / "relay" / "requirements.txt"
        backend_pins = REPO_ROOT / "backend" / "requirements.txt"
        assert (relay, backend_pins, True, False) in checker.SUPERSETS
        shared = set(checker.read_pins(relay)) & set(checker.read_pins(backend_pins))
        assert shared == {"uvicorn", "httpx"}, shared
        config = yaml.safe_load(DEPENDABOT.read_text())
        (backend,) = [
            update
            for update in config["updates"]
            if update["package-ecosystem"] == "pip"
            and "/backend" in update.get("directories", [update.get("directory")])
        ]
        assert "/relay" in backend.get("directories", []), backend

    def test_every_pinned_requirements_file_in_the_tree_is_covered(self):
        """A requirements file nobody watches is a dependency nobody updates.

        Files that pin nothing of their own are skipped: the repository root's
        `requirements.txt` is one `-r backend/requirements.txt` line, and
        pointing Dependabot at it would only duplicate the `/backend` entry's
        pull requests.
        """
        import check_requirements_lock as checker

        directories = self._pip_directories()
        uncovered = []
        for path in sorted(REPO_ROOT.glob("**/requirements*.txt")):
            relative = path.relative_to(REPO_ROOT)
            parts = relative.parts
            if any(
                part in {"venv", ".venv", "node_modules", "build", "tests", "dist"}
                for part in parts
            ):
                continue
            if not checker.read_pins(path):
                continue  # a pointer file, nothing of its own to bump
            watched = "/" + "/".join(parts[:-1]) if len(parts) > 1 else "/"
            # A pin file inside a `requirements/` subdirectory is read by the
            # entry for its parent (see test_the_backend_is_watched_once).
            candidates = {watched}
            if len(parts) > 2 and parts[-2] == "requirements":
                candidates.add("/" + "/".join(parts[:-2]))
            if not candidates & directories:
                uncovered.append(str(relative))
        assert not uncovered, f"no Dependabot pip entry covers: {uncovered}"


@pytest.mark.regression
@pytest.mark.skipif(
    not DEPENDABOT.is_file(), reason="this tree has no .github/dependabot.yml"
)
def test_every_dependabot_directory_exists():
    """Every `directory`/`directories` entry, in every ecosystem, names a
    directory that exists. A stale entry is silent: Dependabot reports the
    missing manifest in its own log and opens nothing, so a deleted package
    (`/backend/lambda/assignment`, #480) would stay listed for ever.

    Only modules/ may be absent, and only when modules/ itself is absent (the
    core build), the same rule as `_ROOTS` in test_no_real_aws.py.
    """
    config = yaml.safe_load(DEPENDABOT.read_text())
    modules_present = (REPO_ROOT / "modules").is_dir()
    missing = []
    for update in config["updates"]:
        entries = list(update.get("directories", []))
        if "directory" in update:
            entries.append(update["directory"])
        assert entries, f"{update['package-ecosystem']} entry names no directory"
        for entry in entries:
            relative = entry.strip("/")
            if not modules_present and (
                relative == "modules" or relative.startswith("modules/")
            ):
                continue
            if not (REPO_ROOT / relative).is_dir():
                missing.append(f"{update['package-ecosystem']}: {entry}")
    assert not missing, f"Dependabot watches directories that do not exist: {missing}"
