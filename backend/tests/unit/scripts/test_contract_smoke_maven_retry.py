"""The Java and Android contract smokes retry the Maven download (#2438).

``sdk/android/examples/contract_smoke.sh`` and ``sdk/java/examples/contract_smoke.sh``
build with ``./mvnw``, the Maven wrapper, which downloads Maven from Maven Central
with a single ``wget`` (or ``curl``) and no retry. One failed download failed the
android leg of the SDK Live Contract, a required check, on three pull requests in
a few hours, and a re-run passed each time. Each script now fetches Maven first
with ``./mvnw --version``, up to three times, 10 s apart, before it builds.

Each script is copied into a temporary directory in its real layout and run with
stand-ins: an ``mvnw`` that fails its first N calls, whatever their arguments, as
the real wrapper does until its download has once succeeded; a ``sleep`` that
returns at once; and a ``java`` that prints one JSON line. Nothing here downloads,
builds or needs git.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import textwrap
from pathlib import Path
from typing import List

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.regression]

REPO_ROOT = Path(__file__).resolve().parents[4]

#: The SDK, and the directory under the SDK that holds its ``mvnw``.
SDKS = {"android": "jvm", "java": "."}

#: What the wrapper prints when its download fails (#2438 quotes it).
WRAPPER_FAILURE = (
    "wget: Failed to fetch https://repo.maven.apache.org/maven2/org/apache/maven/"
    "apache-maven/3.9.9/apache-maven-3.9.9-bin.zip"
)

#: The one line the stand-in ``java`` prints: the smoke's result.
SMOKE_LINE = '{"sdk": "stand-in", "passed": true}'

FAKE_MVNW = textwrap.dedent(
    """\
    #!/usr/bin/env bash
    printf 'mvnw %s\\n' "$*" >> "$STUB_LOG"
    calls=$(( $(cat "$STUB_COUNT" 2>/dev/null || echo 0) + 1 ))
    echo "$calls" > "$STUB_COUNT"
    if [ "$calls" -le "$STUB_FAILS" ]; then
        echo "$WRAPPER_FAILURE" >&2
        exit 1
    fi
    echo "Apache Maven (stand-in) $*"
    """
)

FAKE_SLEEP = textwrap.dedent(
    """\
    #!/usr/bin/env bash
    printf 'sleep %s\\n' "$*" >> "$STUB_LOG"
    """
)

FAKE_JAVA = textwrap.dedent(
    """\
    #!/usr/bin/env bash
    echo java >> "$STUB_LOG"
    echo "$SMOKE_LINE"
    """
)

needs_bash = pytest.mark.skipif(
    shutil.which("bash") is None, reason="bash is not installed"
)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)


def _kind(line: str) -> str:
    """One call from the log, without the arguments the property is not about."""
    words = line.split()
    if words[0] == "mvnw" and "--version" in words:
        return "mvnw --version"
    if words[0] == "mvnw" and "package" in words:
        return "mvnw package"
    return line


def _run(tmp_path: Path, sdk: str, fails: int):
    sdk_dir = tmp_path / "sdk"
    script = sdk_dir / "examples" / "contract_smoke.sh"
    script.parent.mkdir(parents=True)
    shutil.copy2(REPO_ROOT / "sdk" / sdk / "examples" / "contract_smoke.sh", script)
    _write(sdk_dir / SDKS[sdk] / "mvnw", FAKE_MVNW)

    stubs = tmp_path / "stubs"
    _write(stubs / "sleep", FAKE_SLEEP)
    _write(stubs / "java", FAKE_JAVA)

    log = tmp_path / "calls.log"
    env = dict(os.environ)
    env.pop("FORCE_BUILD", None)
    env.update(
        PATH=f"{stubs}{os.pathsep}{env.get('PATH', '')}",
        STUB_LOG=str(log),
        STUB_COUNT=str(tmp_path / "mvnw.count"),
        STUB_FAILS=str(fails),
        WRAPPER_FAILURE=WRAPPER_FAILURE,
        SMOKE_LINE=SMOKE_LINE,
    )
    proc = subprocess.run(
        ["bash", str(script)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    calls: List[str] = (
        [_kind(line) for line in log.read_text().splitlines()] if log.exists() else []
    )
    return proc, calls


@needs_bash
@pytest.mark.parametrize("sdk", sorted(SDKS))
def test_two_failed_downloads_are_retried_and_the_smoke_runs(tmp_path, sdk):
    proc, calls = _run(tmp_path, sdk, fails=2)
    assert (proc.returncode, calls) == (
        0,
        [
            "mvnw --version",
            "sleep 10",
            "mvnw --version",
            "sleep 10",
            "mvnw --version",
            "mvnw package",
            "java",
        ],
    ), proc.stderr
    # The wrapper's reason reaches the log; stdout is the smoke's line alone,
    # which is what the live-contract runner reads.
    assert proc.stderr.count(WRAPPER_FAILURE) == 2
    assert proc.stdout == SMOKE_LINE + "\n"


@needs_bash
@pytest.mark.parametrize("sdk", sorted(SDKS))
def test_three_failed_downloads_fail_the_smoke_before_the_build(tmp_path, sdk):
    proc, calls = _run(tmp_path, sdk, fails=3)
    assert (proc.returncode, calls) == (
        1,
        [
            "mvnw --version",
            "sleep 10",
            "mvnw --version",
            "sleep 10",
            "mvnw --version",
        ],
    ), proc.stderr
    assert proc.stderr.count(WRAPPER_FAILURE) == 3
    assert proc.stdout == ""


@needs_bash
@pytest.mark.parametrize("sdk", sorted(SDKS))
def test_a_download_that_works_first_time_does_not_wait(tmp_path, sdk):
    proc, calls = _run(tmp_path, sdk, fails=0)
    assert (proc.returncode, calls) == (
        0,
        ["mvnw --version", "mvnw package", "java"],
    ), proc.stderr
    assert proc.stdout == SMOKE_LINE + "\n"
