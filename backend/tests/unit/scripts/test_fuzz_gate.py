"""`scripts/fuzz_gate.py` and `.github/workflows/fuzz-gate.yml`: the Fuzz Gate check.

A pull request that changes the API fuzzer needs a green ``fuzz.yml`` run on
its exact head commit, at the lists' seed; every other pull request passes at
once, under the same check name. The dangerous failure is a quiet one: a
change read as "not a fuzz change", or a run counted that proves something
else. So:

* what qualifies is pinned on recorded diffs (the pull request that changed
  the fuzz command, two real action bumps) and on one planted diff per way
  the path rule and the paired-pin rule can be dodged;
* the diff itself is taken with real git, in a repository built in
  ``tmp_path``: a file moved out of ``tests/fuzz/``, a base that moved on, no
  merge base;
* which run decides is pinned on recorded API responses (``fuzz_gate_fixtures``:
  runs and jobs of real ``fuzz.yml`` runs, fetched by GET and cut down to the
  fields the gate reads). Every recorded run predates the run title that
  carries the seed, so each is refused as recorded, and the cases that need
  the new title are the recorded response with only its title changed;
* the reading is driven through a fake API: which addresses are asked for,
  that a diff which does not qualify asks for none, every error;
* the workflow's shape is pinned key by key, with one plant per way a
  required check can report green without deciding;
* what CONTRIBUTING.md tells a contributor is held to the script's own texts.

Nothing here reaches the network, and nothing reads the repository through
git, so the same holds in core_build.sh's copy, which has no ``.git``.
"""

from __future__ import annotations

import copy
import http.client
import json
import re
import shutil
import subprocess
import sys
import urllib.error
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import pytest

from backend.tests.unit.infrastructure import _workflow_graph as wg
from backend.tests.unit.scripts.test_privileged_triggers import _shape_problems

pytestmark = [pytest.mark.unit, pytest.mark.regression]

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPTS = REPO_ROOT / "scripts"
FIXTURES = Path(__file__).with_name("fuzz_gate_fixtures")
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "fuzz-gate.yml"
RERUN_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "fuzz-gate-rerun.yml"
FUZZ_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "fuzz.yml"
CONTRIBUTING = REPO_ROOT / "CONTRIBUTING.md"
DEPENDABOT = REPO_ROOT / ".github" / "dependabot.yml"

if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import fuzz_check
import fuzz_gate as fg

REPO = "Controlvar/controlvar"
BASE = "b" * 40
NEW_HEAD = "0123456789abcdef0123456789abcdef01234567"
PLATFORM = ".github/workflows/_platform.yml"
FUZZ_YML = ".github/workflows/fuzz.yml"
PATHS = ["tests/fuzz/requirements.txt"]

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git is not here")


# --------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------


def recorded_diff(name: str) -> str:
    return (FIXTURES / f"{name}.diff").read_text(encoding="utf-8")


def recorded(name: str) -> Dict[str, Any]:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def raw_runs(name: str, title: Optional[str] = None) -> List[Dict[str, Any]]:
    """The recorded runs; with `title`, the same runs under that title."""
    runs = recorded(name)["workflow_runs"]
    assert runs, name
    for run in runs:
        assert run["display_title"] == fg.TITLE_BEFORE_THE_GATE, "recorded title"
        if title is not None:
            run["display_title"] = title
    return runs


def runs_of(raw: List[Dict[str, Any]]) -> List[fg.Run]:
    return [fg.read_run(run) for run in raw]


def event(head: str, branch: str = "fix/a-branch", fork: bool = False) -> fg.Event:
    return fg.Event(repository=REPO, base=BASE, head=head, branch=branch, fork=fork)


def decide(
    raw: List[Dict[str, Any]],
    jobs: Any = None,
    head: Optional[str] = None,
    branch_runs: Optional[List[Dict[str, Any]]] = None,
    fork: bool = False,
) -> fg.Result:
    head = head or raw[0]["head_sha"]
    return fg.verdict(
        event(head, fork=fork),
        PATHS,
        runs_of(raw),
        jobs,
        None if branch_runs is None else runs_of(branch_runs),
    )


def text_of(result: fg.Result) -> str:
    return "\n".join(result.lines)


def file_diff(path: str, *hunks: Tuple[List[str], List[str]], mode: str = "") -> str:
    """One file of a `git diff -U0` text: each hunk is (removed, added)."""
    lines = [f"diff --git a/{path} b/{path}"]
    if mode:
        lines += ["old mode 100644", f"new mode {mode}"]
    if hunks:
        lines += ["index 1111111..2222222 100644", f"--- a/{path}", f"+++ b/{path}"]
    for number, (removed, added) in enumerate(hunks, start=1):
        lines.append(f"@@ -{number}0,{len(removed)} +{number}0,{len(added)} @@ jobs:")
        lines += [f"-{line}" for line in removed] + [f"+{line}" for line in added]
    return "\n".join(lines) + "\n"


CHANGE = (["old"], ["new"])
DOCS_ONLY = file_diff("docs/guides/user-guide.md", CHANGE)
BUMP = (
    ["      - uses: actions/checkout@v4"],
    ["      - uses: actions/checkout@v7"],
)


# --------------------------------------------------------------------------
# What qualifies: recorded diffs
# --------------------------------------------------------------------------


def test_the_pull_request_that_changed_the_fuzz_command_qualifies():
    """#2477 without its tests/fuzz files: the flag alone, in the workflow and
    in the local script, is enough."""
    assert fg.qualifies(recorded_diff("pr-2477-outside-tests-fuzz")) == [
        PLATFORM,
        FUZZ_YML,
        "scripts/fuzz_check.py",
        "scripts/fuzz_local.sh",
    ]


@pytest.mark.parametrize(
    "name, files", [("pin-bump-d4e26531", 20), ("pin-bump-33246b7b", 2)]
)
def test_a_real_action_bump_does_not_qualify(name, files):
    """Both commits change `uses:` pins in _platform.yml and in other
    workflows, and nothing else. d4e26531 is recorded without one of its 21
    files, a workflow that no longer exists and whose name is retired
    (test_retired_names.py)."""
    changed = fg.changed_files(recorded_diff(name))
    assert len(changed) == files and PLATFORM in changed
    assert fg.qualifying(changed) == []


# --------------------------------------------------------------------------
# What qualifies: the paths
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "tests/fuzz/known-5xx.toml",
        "tests/fuzz/unreached.toml",
        "tests/fuzz/requirements.txt",
        "tests/fuzz/a/new/file.py",
        "tests/fuzz",
        "scripts/fuzz_check.py",
        "scripts/fuzz_local.sh",
        "scripts/check_fuzz_install.sh",
        FUZZ_YML,
        PLATFORM,
    ],
)
def test_a_change_to_a_fuzz_path_qualifies(path):
    assert fg.qualifies(DOCS_ONLY + file_diff(path, CHANGE)) == [path]


def test_every_path_the_gate_names_exists():
    """A path that was renamed away would qualify nothing, silently."""
    assert (REPO_ROOT / fg.FUZZ_TREE).is_dir()
    for path in (*fg.FUZZ_SCRIPTS, *fg.FUZZ_WORKFLOWS):
        assert (REPO_ROOT / path).is_file(), path


@pytest.mark.parametrize(
    "path",
    [
        "docs/guides/user-guide.md",
        "frontend/src/app/page.tsx",
        "tests/fuzzy/x.toml",
        "tests/fuzz.py",
        "docs/tests/fuzz/x.toml",
        "scripts/fuzz_check.py.orig",
        "scripts/fuzz_report.py",
        ".github/workflows/lint.yml",
        ".github/dependabot.yml",
    ],
)
def test_another_path_does_not_qualify(path):
    assert fg.qualifies(file_diff(path, CHANGE)) == []


def test_a_deleted_list_qualifies():
    deleted = (
        "diff --git a/tests/fuzz/known-5xx.toml b/tests/fuzz/known-5xx.toml\n"
        "deleted file mode 100644\n"
        "index 1111111..0000000\n"
        "--- a/tests/fuzz/known-5xx.toml\n"
        "+++ /dev/null\n"
        "@@ -1,2 +0,0 @@\n"
        "-[[entry]]\n"
        "-status = 500\n"
    )
    assert fg.qualifies(deleted) == ["tests/fuzz/known-5xx.toml"]


def test_one_api_env_line_of_one_pass_qualifies():
    """A variable whose name has a digit in it, on one pass only."""
    line = "        AWS_EC2_METADATA_DISABLED="
    diff = file_diff(FUZZ_YML, ([line + "true"], [line + "false"]))
    assert fg.qualifies(diff) == [FUZZ_YML]


def test_a_comment_in_the_platform_workflow_qualifies():
    """Whole files: no reader of "the fuzz region" decides what matters."""
    diff = file_diff(PLATFORM, (["      # one word"], ["      # another word"]))
    assert fg.qualifies(diff) == [PLATFORM]


def test_the_fuzz_file_may_be_the_last_of_many():
    """The list is the diff, which has no pages (the API's file list has)."""
    many = "".join(file_diff(f"docs/page-{n:03d}.md", CHANGE) for n in range(80))
    diff = many + file_diff("tests/fuzz/unreached.toml", CHANGE)
    assert len(fg.changed_files(diff)) == 81
    assert fg.qualifies(diff) == ["tests/fuzz/unreached.toml"]


# --------------------------------------------------------------------------
# What qualifies: the paired-pin rule
# --------------------------------------------------------------------------

SHA_A = "3d3c42e5aac5ba805825da76410c181273ba90b1"
PIN_BUMPS = {
    "a tag": BUMP,
    "a step's uses under a name": (
        ["        uses: actions/setup-java@v4"],
        ["        uses: actions/setup-java@v6"],
    ),
    "a tag to a commit, with a comment": (
        ["      - uses: actions/checkout@v7"],
        [f"      - uses: actions/checkout@{SHA_A} # v7.0.1"],
    ),
    "only the comment": (
        [f"      - uses: actions/checkout@{SHA_A} # v7.0.0"],
        [f"      - uses: actions/checkout@{SHA_A} # v7.0.1"],
    ),
    "a sub-path, kept": (
        ["        uses: actions/cache/restore@v4"],
        ["        uses: actions/cache/restore@v5"],
    ),
    "two pins in one hunk, in order": (
        ["      - uses: actions/checkout@v4", "        uses: actions/setup-go@v5"],
        ["      - uses: actions/checkout@v7", "        uses: actions/setup-go@v6"],
    ),
}


@pytest.mark.parametrize("shape", sorted(PIN_BUMPS))
def test_a_paired_pin_bump_does_not_qualify(shape):
    for path in fg.FUZZ_WORKFLOWS:
        assert fg.qualifies(file_diff(path, PIN_BUMPS[shape])) == [], path


NOT_PIN_BUMPS = {
    "another action at the same position": (
        ["        uses: actions/setup-python@v7"],
        ["        uses: other/setup-python@v7"],
    ),
    "an added-only step": ([], ["      - uses: owner/repo@v1"]),
    "a removed-only step": (["      - uses: owner/repo@v1"], []),
    "another sub-path of the same repository": (
        ["        uses: actions/cache/restore@v4"],
        ["        uses: actions/cache/save@v4"],
    ),
    "a sub-path added": (
        ["        uses: actions/cache@v4"],
        ["        uses: actions/cache/save@v4"],
    ),
    "two uses lines swapped": (
        ["      - uses: actions/checkout@v7", "      - uses: actions/setup-go@v6"],
        ["      - uses: actions/setup-go@v6", "      - uses: actions/checkout@v7"],
    ),
    "one pin for two": (
        ["      - uses: actions/checkout@v4"],
        ["      - uses: actions/checkout@v7", "      - uses: owner/repo@v1"],
    ),
    "a local workflow": (
        ["    uses: ./.github/workflows/_platform.yml"],
        ["    uses: ./.github/workflows/other.yml"],
    ),
    "a local action with a ref-like name": (
        ["      - uses: ./actions/a@v1"],
        ["      - uses: ./actions/a@v2"],
    ),
    "a container image": (
        ["      - uses: docker://alpine:3.19"],
        ["      - uses: docker://alpine:3.20"],
    ),
    "a pin and another line in the hunk": (
        ["      - uses: actions/checkout@v4", "          fetch-depth: 1"],
        ["      - uses: actions/checkout@v7", "          fetch-depth: 0"],
    ),
    "the step moved under another indentation": (
        ["      - uses: actions/checkout@v4"],
        ["          - uses: actions/checkout@v7"],
    ),
    "a list item made a key": (
        ["      - uses: actions/checkout@v4"],
        ["        uses: actions/checkout@v7"],
    ),
    "a quoted value": (
        ["      - uses: actions/checkout@v4"],
        ['      - uses: "actions/checkout@v7"'],
    ),
    "a key after the pin": (
        ["      - uses: actions/checkout@v4"],
        ["      - uses: actions/checkout@v7 if: false"],
    ),
    "a line over 300 characters": (
        ["      - uses: actions/checkout@v4"],
        ["      - uses: actions/checkout@v7 # " + "x" * 300],
    ),
    "a commented-out step": (
        ["      - uses: actions/checkout@v4"],
        ["      # - uses: actions/checkout@v4"],
    ),
    # A pin line's comment holds printable ASCII and tab only; any other
    # character, on the removed or the added line, makes the file qualify.
    "a carriage return in the comment": (
        ["      - uses: actions/checkout@v4"],
        ["      - uses: actions/checkout@v7 # v7\r      more"],
    ),
    "a next-line character in the comment": (
        ["      - uses: actions/checkout@v4"],
        ["      - uses: actions/checkout@v7 # v7\u0085      more"],
    ),
    "a line separator in the comment": (
        ["      - uses: actions/checkout@v4"],
        ["      - uses: actions/checkout@v7 # v7       more"],
    ),
    "a paragraph separator in the comment": (
        ["      - uses: actions/checkout@v4"],
        ["      - uses: actions/checkout@v7 # v7       more"],
    ),
    "a form feed in the comment": (
        ["      - uses: actions/checkout@v4"],
        ["      - uses: actions/checkout@v7 # v7\x0c      more"],
    ),
    "a delete character in the comment": (
        ["      - uses: actions/checkout@v4"],
        ["      - uses: actions/checkout@v7 # v7\x7f"],
    ),
    "a letter outside ASCII in the comment": (
        ["      - uses: actions/checkout@v4"],
        ["      - uses: actions/checkout@v7 # v7 café"],
    ),
    "a character outside ASCII in the removed line's comment": (
        ["      - uses: actions/checkout@v4 # v4 "],
        ["      - uses: actions/checkout@v7 # v7"],
    ),
    "a carriage return at the end of the line": (
        ["      - uses: actions/checkout@v4"],
        ["      - uses: actions/checkout@v7\r"],
    ),
}


def test_a_pin_line_s_comment_may_hold_a_tab_and_any_printable_ascii():
    """The control for the character rule: such a comment is still a pin."""
    printable = "".join(chr(code) for code in range(0x20, 0x7F))
    bump = (
        ["      - uses: actions/checkout@v4 # v4\t(old)"],
        [f"      - uses: actions/checkout@v7 # \t{printable}"],
    )
    assert fg.qualifies(file_diff(PLATFORM, bump)) == []


@pytest.mark.parametrize("shape", sorted(NOT_PIN_BUMPS))
def test_anything_but_a_paired_pin_bump_qualifies(shape):
    for path in fg.FUZZ_WORKFLOWS:
        assert fg.qualifies(file_diff(path, NOT_PIN_BUMPS[shape])) == [path], path


def test_a_pin_bump_beside_another_change_in_the_file_qualifies():
    diff = file_diff(PLATFORM, BUMP, (["      timeout: 5"], ["      timeout: 50"]))
    assert fg.qualifies(diff) == [PLATFORM]


def test_a_change_with_no_hunk_qualifies():
    """A mode change has no lines: it is not a pin bump."""
    assert fg.qualifies(file_diff(PLATFORM, mode="100755")) == [PLATFORM]


def test_a_missing_final_newline_qualifies():
    diff = file_diff(FUZZ_YML, BUMP) + "\\ No newline at end of file\n"
    assert fg.qualifies(diff) == [FUZZ_YML]


def test_a_pin_bump_elsewhere_does_not_matter():
    """Only the two workflows are read for pins; any other file is judged by
    its path alone."""
    assert fg.qualifies(file_diff(".github/workflows/lint.yml", CHANGE, BUMP)) == []
    assert fg.qualifies(file_diff("tests/fuzz/x.yml", BUMP)) == ["tests/fuzz/x.yml"]


# --------------------------------------------------------------------------
# A diff that cannot be read stops the check
# --------------------------------------------------------------------------

UNREADABLE = {
    "empty": ("", "empty"),
    "only a newline": ("\n", "empty"),
    "text before the first file": ("warning: x\n" + DOCS_ONLY, "does not begin"),
    "a quoted name": (
        'diff --git "a/tests/fuzz/a\\tb" "b/tests/fuzz/a\\tb"\n',
        "file header",
    ),
    "a rename, were renames detected": (
        "diff --git a/tests/fuzz/a.toml b/docs/a.toml\n"
        "similarity index 100%\nrename from tests/fuzz/a.toml\nrename to docs/a.toml\n",
        "file header",
    ),
    "a rename of the same length": (
        "diff --git a/tests/fuzz/a.toml b/tests/fuzz/b.toml\n",
        "file header",
    ),
    "no prefixes": ("diff --git docs/a.md docs/a.md\n", "file header"),
    "a header with no name": ("diff --git a/ b/\n", "file header"),
    "a file twice": (DOCS_ONLY + DOCS_ONLY, "twice"),
    "an unknown header line": (
        "diff --git a/docs/a.md b/docs/a.md\ncopy from docs/b.md\n",
        "header line",
    ),
    "a hunk header that is not one": (
        "diff --git a/docs/a.md b/docs/a.md\n@@ here @@\n",
        "hunk header",
    ),
    "a line with no prefix inside a hunk": (DOCS_ONLY + "stray\n", "line of the diff"),
    "an empty line inside a hunk": (DOCS_ONLY + "\n+x\n", "line of the diff"),
}


@pytest.mark.parametrize("shape", sorted(UNREADABLE))
def test_a_diff_that_cannot_be_read_stops(shape):
    diff, reason = UNREADABLE[shape]
    with pytest.raises(fg.Stop) as stop:
        fg.qualifies(diff)
    assert reason in stop.value.reason


def test_content_that_looks_like_a_header_is_content():
    """Every line of a hunk carries a prefix, so text git wrote for a file's
    content is never read as a file or a hunk header."""
    hunk = (["-- a/tests/fuzz/x", "diff --git a/tests/fuzz/x b/tests/fuzz/x"], ["@@"])
    assert fg.qualifies(file_diff("docs/a.md", hunk)) == []


# --------------------------------------------------------------------------
# The diff, taken with real git in a repository of its own
# --------------------------------------------------------------------------


class Repository:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "t")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "commit.gpgsign", "false")

    def git(self, *args: str) -> str:
        done = subprocess.run(
            ["git", "-C", str(self.root), *args],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert done.returncode == 0, (args, done.stderr)
        return done.stdout.strip()

    def write(self, path: str, text: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def commit(self, message: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")


LIST = "".join(f'[[entry]]\nline = "{n}"\n' for n in range(30))


@pytest.fixture
def repository(tmp_path, monkeypatch) -> Repository:
    # No configuration of the machine's: a signing key, a hook path or
    # diff.renames would change what git does here.
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    (tmp_path / "repo").mkdir()
    repo = Repository(tmp_path / "repo")
    repo.write("tests/fuzz/a.toml", LIST)
    repo.write("docs/page.md", "one\n")
    repo.commit("base")
    monkeypatch.chdir(repo.root)
    return repo


@needs_git
def test_the_diff_command_is_the_three_dot_diff_without_renames():
    assert "--no-renames" in fg.DIFF_COMMAND and "-U0" in fg.DIFF_COMMAND
    assert fg.DIFF_COMMAND[:2] == ("git", "-c") and "diff" in fg.DIFF_COMMAND


@needs_git
def test_a_file_moved_out_of_tests_fuzz_qualifies(repository, monkeypatch):
    base = repository.git("rev-parse", "HEAD")
    repository.git("mv", "tests/fuzz/a.toml", "docs/a.toml")
    head = repository.commit("move")
    assert fg.qualifies(fg.git_diff(base, head)) == ["tests/fuzz/a.toml"]
    # Why the flag: with renames detected the old path is not a file of its
    # own, and this reader stops rather than read the header one way.
    monkeypatch.setattr(
        fg,
        "DIFF_COMMAND",
        tuple("-M" if a == "--no-renames" else a for a in fg.DIFF_COMMAND),
    )
    with pytest.raises(fg.Stop, match="file header"):
        fg.qualifies(fg.git_diff(base, head))


@needs_git
def test_the_diff_is_from_the_merge_base_not_from_the_base(repository):
    """Main moved on and changed a list; the branch changed a page. The pull
    request did not change the fuzzer, and a pull request that did is still
    seen after it merges main."""
    fork_point = repository.git("rev-parse", "HEAD")
    repository.write("tests/fuzz/a.toml", LIST + "more = 1\n")
    base = repository.commit("main moves")
    repository.git("checkout", "-q", "-b", "topic", fork_point)
    repository.write("docs/page.md", "two\n")
    head = repository.commit("a page")
    assert fg.qualifies(fg.git_diff(base, head)) == []
    repository.write("scripts/fuzz_local.sh", "true\n")
    repository.commit("the script")
    repository.git("merge", "-q", "--no-edit", "main")
    merged = repository.git("rev-parse", "HEAD")
    assert fg.qualifies(fg.git_diff(base, merged)) == ["scripts/fuzz_local.sh"]


@needs_git
def test_a_name_with_a_space_is_read(repository):
    base = repository.git("rev-parse", "HEAD")
    repository.write("tests/fuzz/a b.toml", "x\n")
    repository.write("docs/ü b/c d.md", "x\n")
    head = repository.commit("names")
    assert set(fg.changed_files(fg.git_diff(base, head))) == {
        "tests/fuzz/a b.toml",
        "docs/ü b/c d.md",
    }


@needs_git
def test_no_merge_base_and_an_unknown_commit_stop(repository):
    base = repository.git("rev-parse", "HEAD")
    repository.git("checkout", "-q", "--orphan", "other")
    repository.write("docs/page.md", "three\n")
    unrelated = repository.commit("unrelated")
    for head in (unrelated, "f" * 40):
        with pytest.raises(fg.Stop, match="could not compare"):
            fg.git_diff(base, head)


@needs_git
def test_an_identical_head_stops_as_an_empty_diff(repository):
    base = repository.git("rev-parse", "HEAD")
    with pytest.raises(fg.Stop, match="empty"):
        fg.qualifies(fg.git_diff(base, base))


# --------------------------------------------------------------------------
# Which run decides: recorded runs
# --------------------------------------------------------------------------


def test_every_recorded_run_has_the_title_from_before_the_gate():
    """What the gate is built against: no recorded run says its seed, so none
    is a candidate as recorded."""
    for name in ("green", "red", "old-title", "attempts", "older-head"):
        for run in runs_of(raw_runs(f"{name}-runs")):
            assert run.title == fg.TITLE_BEFORE_THE_GATE == "API fuzzing"
            assert run.path == fg.FUZZ_WORKFLOW
            assert fg.candidates([run], run.head_sha) == []


def test_the_title_is_the_lists_seed():
    assert fg.TITLE == f"API fuzzing, seed {fuzz_check.LISTS_SEED}"
    assert fg.TITLE == "API fuzzing, seed 20261006"


def test_a_green_run_on_the_head_at_the_lists_seed_passes():
    raw = raw_runs("green-runs", fg.TITLE)
    result = decide(raw, recorded("green-jobs-latest"))
    assert result.outcome == "passed" and fg.EXIT[result.outcome] == 0
    assert result.lines[0] == (
        "Fuzz Gate: passed. run 47530703468, head "
        "1f0c4ce82d4a917606694951a1623b7349b605b3, attempt 1, seed 20261006: "
        "superuser, viewer and sdk each ran their suite green; no red run at "
        "this seed on the same head."
    )
    assert result.lines[1] == f"https://github.com/{REPO}/actions/runs/47530703468"


@pytest.mark.parametrize("name", ["green-runs", "old-title-runs"])
def test_a_run_titled_before_the_gate_is_refused_and_says_why(name):
    """Green, on the head, and still refused: its title does not say its
    seed. old-title-runs is #2477's own proof run."""
    raw = raw_runs(name)
    result = decide(raw, recorded("green-jobs-latest"))
    assert result.outcome == "refused" and fg.EXIT[result.outcome] == 1
    text = text_of(result)
    assert f"Run {raw[0]['id']} on head {raw[0]['head_sha'][:7]}" in text
    assert f"https://github.com/{REPO}/actions/runs/{raw[0]['id']}" in text
    assert "is titled only 'API fuzzing'" in text
    assert "fuzz.yml predates the gate" in text
    assert "Merge main into the branch, then dispatch again." in text
    assert "  gh workflow run fuzz.yml --ref fix/a-branch" in text


def test_no_run_on_the_head_is_refused():
    result = decide([], head=NEW_HEAD)
    assert result.outcome == "refused"
    assert result.lines == [
        "Fuzz Gate: refused. This pull request changes what the API fuzzing "
        "run sends or expects:",
        '  "tests/fuzz/requirements.txt"',
        f"Head: 0123456 ({NEW_HEAD}).",
        "No fuzz.yml run at seed 20261006 exists on head 0123456.",
        "A maintainer dispatches the run on the head commit:\n"
        "  gh workflow run fuzz.yml --ref fix/a-branch\n"
        "It takes about 75 minutes. This check re-runs itself when the run "
        "finishes.",
    ]


def test_a_red_run_is_refused_and_names_each_pass():
    raw = raw_runs("red-runs", fg.TITLE)
    result = decide(raw, recorded("red-jobs-latest"))
    assert result.outcome == "refused"
    text = text_of(result)
    assert "Run 47874837736 on head cb226be is red (failure)" in text
    assert "superuser: FAILED, viewer: FAILED, sdk: green." in text
    assert "Fix what the run found and push" in text


def test_a_green_run_on_an_older_head_does_not_count():
    """The branch's head fe78c0ee is red; a newer run on the same branch,
    on another commit, is green."""
    on_head = raw_runs("older-head-runs", fg.TITLE)
    on_branch = raw_runs("older-head-branch-runs", fg.TITLE)
    head = on_head[0]["head_sha"]
    newest = max(on_branch, key=lambda run: run["run_started_at"])
    assert newest["conclusion"] == "success" and newest["head_sha"] != head
    assert decide(on_head, {"jobs": [], "total_count": 0}).outcome == "refused"
    # Looked up by branch instead of by commit, the green run is in the list:
    # it is still not a run on the head.
    result = decide(on_branch, {"jobs": [], "total_count": 0}, head=head)
    assert result.outcome == "refused"
    assert "Run 46139440737 on head fe78c0e is red" in text_of(result)


def test_a_push_after_a_green_run_names_both_commits():
    on_branch = raw_runs("older-head-branch-runs", fg.TITLE)
    result = decide([], head=NEW_HEAD, branch_runs=on_branch)
    assert result.outcome == "refused"
    text = text_of(result)
    assert "The latest green run on this branch, 46152992491 (" in text
    assert "is on 1477cab; this pull request's head is 0123456." in text
    assert "A push after a green run needs a new run." in text
    assert "  gh workflow run fuzz.yml --ref fix/a-branch" in text


def test_the_branch_s_runs_never_decide():
    """They word a refusal. A green run on the head handed over as a run "on
    the branch" passes nothing."""
    green = raw_runs("green-runs", fg.TITLE)
    result = decide([], head=green[0]["head_sha"], branch_runs=green)
    assert result.outcome == "refused"
    assert "No fuzz.yml run at seed 20261006 exists" in text_of(result)


# --------------------------------------------------------------------------
# The seed
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "title",
    [
        "API fuzzing, seed 1",
        "API fuzzing, seed 202610060",
        "API fuzzing, seed 20261006 ",
        "API fuzzing, seed 020261006",
        "API fuzzing, seed abc",
        "API fuzzing, seed ",
    ],
)
def test_a_green_run_at_another_seed_is_refused(title):
    raw = raw_runs("green-runs", title)
    result = decide(raw, recorded("green-jobs-latest"))
    assert result.outcome == "refused"
    text = text_of(result)
    assert "is at another seed; the gate needs 20261006" in text
    assert f"  {json.dumps(title)}" in text
    assert "Dispatch again with the fuzz_seed input left empty." in text


@pytest.mark.parametrize(
    "title",
    ["api fuzzing, seed 20261006", "API fuzzing,  seed 20261006", "", "anything"],
)
def test_a_green_run_under_any_other_title_is_no_run(title):
    raw = raw_runs("green-runs", title)
    result = decide(raw, recorded("green-jobs-latest"))
    assert result.outcome == "refused"
    assert "No fuzz.yml run at seed 20261006 exists" in text_of(result)


# --------------------------------------------------------------------------
# Only a finished, successful run
# --------------------------------------------------------------------------


@pytest.mark.parametrize("status", ["queued", "in_progress", "waiting", "requested"])
def test_a_run_that_is_not_finished_is_refused(status):
    raw = raw_runs("green-runs", fg.TITLE)
    raw[0].update(status=status, conclusion=None)
    result = decide(raw)
    assert result.outcome == "refused"
    text = text_of(result)
    assert f"Run 47530703468 on head 1f0c4ce is not finished ({status})" in text
    assert "The viewer pass takes about 71 minutes." in text


@pytest.mark.parametrize(
    "conclusion",
    [
        "failure",
        "cancelled",
        "skipped",
        "neutral",
        "timed_out",
        "action_required",
        "stale",
        "startup_failure",
        None,
    ],
)
def test_any_conclusion_but_success_is_refused(conclusion):
    raw = raw_runs("green-runs", fg.TITLE)
    raw[0]["conclusion"] = conclusion
    result = decide(raw, recorded("green-jobs-latest"))
    assert result.outcome == "refused"
    assert "on head 1f0c4ce is red" in text_of(result)


# --------------------------------------------------------------------------
# Every pass really ran
# --------------------------------------------------------------------------


def _pass_job(jobs: Dict[str, Any], name: str = "viewer") -> Dict[str, Any]:
    (job,) = [j for j in jobs["jobs"] if j["name"] == f"{name} / fuzz (full)"]
    return job


def _suite_step(job: Dict[str, Any]) -> Dict[str, Any]:
    (step,) = [s for s in job["steps"] if s["name"] == "Run suite"]
    return step


def _skip_the_suite(jobs):
    _suite_step(_pass_job(jobs)).update(conclusion="skipped")


def _drop_the_suite_step(jobs):
    job = _pass_job(jobs, "sdk")
    job["steps"] = [s for s in job["steps"] if s["name"] != "Run suite"]


def _two_suite_steps(jobs):
    job = _pass_job(jobs, "superuser")
    job["steps"].append(dict(_suite_step(job)))


def _drop_a_pass(jobs):
    jobs["jobs"] = [j for j in jobs["jobs"] if j is not _pass_job(jobs)]
    jobs["total_count"] = 4


def _add_a_job(jobs):
    jobs["jobs"].append({**_pass_job(jobs), "name": "extra / fuzz (full)"})
    jobs["total_count"] = 6


def _a_pass_twice_for_the_issue_job(jobs):
    jobs["jobs"] = [j for j in jobs["jobs"] if j["name"] != "API fuzzing issue"]
    jobs["jobs"].append(dict(_pass_job(jobs)))


def _a_pass_on_core(jobs):
    _pass_job(jobs)["name"] = "viewer / fuzz (core)"


def _a_pass_skipped(jobs):
    _pass_job(jobs).update(conclusion="skipped")


def _the_seed_job_failed(jobs):
    (seed,) = [j for j in jobs["jobs"] if j["name"] == "seed"]
    seed["conclusion"] = "failure"


def _a_job_of_another_commit(jobs):
    _pass_job(jobs)["head_sha"] = NEW_HEAD


def _a_job_of_another_run(jobs):
    _pass_job(jobs)["run_id"] = 1


def _a_job_still_running(jobs):
    _pass_job(jobs).update(status="in_progress")


def _a_job_of_another_attempt(jobs):
    _pass_job(jobs, "sdk")["run_attempt"] = 2


def _a_job_that_names_no_attempt(jobs):
    del _pass_job(jobs, "superuser")["run_attempt"]


JOB_PLANTS: Dict[str, Tuple[Callable[[Dict[str, Any]], None], str]] = {
    "a pass skipped its suite": (_skip_the_suite, "viewer: its 'Run suite' step is"),
    "a pass has no suite step": (_drop_the_suite_step, "sdk: 0 'Run suite' steps"),
    "a pass has two suite steps": (_two_suite_steps, "superuser: 2 'Run suite'"),
    "a pass is missing": (_drop_a_pass, "it has 4 jobs, not 5"),
    "a job was added": (_add_a_job, "it has 6 jobs, not 5"),
    "a pass twice, no issue job": (_a_pass_twice_for_the_issue_job, "its jobs are not"),
    "a pass on the core profile": (_a_pass_on_core, "its jobs are not"),
    "a pass concluded skipped": (_a_pass_skipped, "viewer: skipped"),
    "the seed job failed": (_the_seed_job_failed, "seed: failure"),
    "a job of another commit": (_a_job_of_another_commit, "another run or commit"),
    "a job of another run": (_a_job_of_another_run, "another run or commit"),
    "a job still running": (_a_job_still_running, "viewer: not finished"),
    "a job of another attempt": (_a_job_of_another_attempt, "sdk: a job of another"),
    "a job that names no attempt": (
        _a_job_that_names_no_attempt,
        "superuser: a job of another attempt",
    ),
}


def test_jobs_of_an_earlier_attempt_than_the_run_s_are_refused():
    """The run says attempt 3; every job says attempt 1. Each job must be of
    the attempt that decides."""
    raw = raw_runs("green-runs", fg.TITLE)
    raw[0]["run_attempt"] = 3
    jobs = recorded("green-jobs-latest")
    assert {job["run_attempt"] for job in jobs["jobs"]} == {1}
    result = decide(raw, jobs)
    assert result.outcome == "refused"
    text = text_of(result)
    assert "concluded success, but not every pass ran its suite" in text
    for name in ("seed", "superuser", "viewer", "sdk", "API fuzzing issue"):
        assert f"{name}: a job of another attempt" in text


@pytest.mark.parametrize("plant", sorted(JOB_PLANTS))
def test_a_green_run_whose_passes_did_not_all_run_is_refused(plant):
    mutate, expected = JOB_PLANTS[plant]
    jobs = recorded("green-jobs-latest")
    mutate(jobs)
    result = decide(raw_runs("green-runs", fg.TITLE), jobs)
    assert result.outcome == "refused"
    text = text_of(result)
    assert "concluded success, but not every pass ran its suite" in text
    assert expected in text


def test_the_recorded_passes_each_have_one_suite_step_that_ran():
    """What the rule reads, on the recorded green run: five jobs, and on each
    pass one `Run suite` step, success."""
    jobs = recorded("green-jobs-latest")
    assert sorted(job["name"] for job in jobs["jobs"]) == list(fg.JOB_NAMES)
    for name in fg.PASSES:
        assert _suite_step(_pass_job(jobs, name))["conclusion"] == "success"
    assert fg.SUITE_STEP == "Run suite"
    platform = (REPO_ROOT / PLATFORM).read_text(encoding="utf-8")
    assert platform.count("      - name: Run suite\n") == 1


def test_the_jobs_of_every_attempt_are_not_the_latest_jobs():
    """`filter=all` lists both attempts' jobs: ten, and refused."""
    raw = raw_runs("attempts-runs", fg.TITLE)
    assert len(recorded("attempts-jobs-all")["jobs"]) == 10
    result = decide(raw, recorded("attempts-jobs-all"))
    assert result.outcome == "refused"
    assert "it has 10 jobs, not 5" in text_of(result)


def test_a_green_run_whose_jobs_were_not_read_stops():
    with pytest.raises(fg.Stop, match="jobs were not read"):
        decide(raw_runs("green-runs", fg.TITLE), None)


@pytest.mark.parametrize(
    "jobs",
    [
        {},
        [],
        {"jobs": [], "total_count": 5},
        {"jobs": {}, "total_count": 0},
        {"jobs": [{}] * 5, "total_count": 5},
        {"jobs": [{"name": 1}] * 5, "total_count": 5},
        {"jobs": [], "total_count": "0"},
    ],
)
def test_jobs_of_an_unexpected_shape_stop(jobs):
    with pytest.raises(fg.Stop, match="unexpected shape"):
        decide(raw_runs("green-runs", fg.TITLE), jobs)


# --------------------------------------------------------------------------
# Re-runs: the latest execution on the head decides
# --------------------------------------------------------------------------


def test_a_re_run_keeps_created_at_and_moves_run_started_at():
    """Recorded on run 41349510973: why `created_at` cannot order runs."""
    first = recorded("attempts-attempt-1")
    (latest,) = raw_runs("attempts-runs")
    assert (first["run_attempt"], latest["run_attempt"]) == (1, 2)
    assert first["created_at"] == latest["created_at"] == "2026-11-01T20:57:53Z"
    assert first["run_started_at"] == "2026-11-01T20:57:53Z"
    assert latest["run_started_at"] == "2026-11-01T21:56:25Z"
    assert (first["conclusion"], latest["conclusion"]) == ("failure", "success")


def test_a_green_second_attempt_over_a_red_first_passes_and_says_so():
    raw = raw_runs("attempts-runs", fg.TITLE)
    result = decide(raw, recorded("attempts-jobs-latest"))
    assert result.outcome == "passed"
    assert (
        "run 41349510973, head ab7d75f083443a377f6c7730a27e237fd1446cf3"
        in (result.lines[0])
    )
    assert ", attempt 2, " in result.lines[0]


def _older_run_re_run_after_a_newer_one() -> List[Dict[str, Any]]:
    """Two runs on one head, from the recorded one: `older` was created
    first and re-run last; `newer` was created later and ran in between."""
    (older,) = raw_runs("attempts-runs", fg.TITLE)
    newer = copy.deepcopy(older)
    newer.update(
        id=older["id"] + 1000,
        run_attempt=1,
        created_at="2026-11-01T21:10:00Z",
        run_started_at="2026-11-01T21:10:00Z",
    )
    assert older["created_at"] < newer["created_at"]
    assert older["id"] < newer["id"]
    assert older["run_started_at"] > newer["run_started_at"]
    return [newer, older]


def test_an_older_run_re_run_red_after_a_newer_green_run_is_refused():
    newer, older = _older_run_re_run_after_a_newer_one()
    older["conclusion"] = "failure"
    for order in ([newer, older], [older, newer]):
        result = decide(order, recorded("attempts-jobs-latest"))
        assert result.outcome == "refused"
        assert f"Run {older['id']} on head ab7d75f is red" in text_of(result)


def test_an_older_run_re_run_green_after_a_newer_red_run_passes_and_names_it():
    newer, older = _older_run_re_run_after_a_newer_one()
    newer["conclusion"] = "failure"
    result = decide([newer, older], recorded("attempts-jobs-latest"))
    assert result.outcome == "passed"
    assert result.lines[0].endswith(
        f"; red at this seed on the same head: run {newer['id']} (attempt 1, failure)."
    )


def test_the_newest_execution_still_in_progress_is_refused():
    """An older green run on the same head does not carry it."""
    newer, older = _older_run_re_run_after_a_newer_one()
    older.update(status="in_progress", conclusion=None)
    result = decide([newer, older], recorded("attempts-jobs-latest"))
    assert result.outcome == "refused"
    assert f"Run {older['id']} on head ab7d75f is not finished" in text_of(result)


def test_two_runs_started_in_the_same_second_are_ordered_by_id():
    newer, older = _older_run_re_run_after_a_newer_one()
    newer["run_started_at"] = older["run_started_at"]
    found = fg.candidates(runs_of([older, newer]), older["head_sha"])
    assert [run.id for run in found] == [newer["id"], older["id"]]


# --------------------------------------------------------------------------
# Only fuzz.yml's own dispatched or scheduled runs
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"path": ".github/workflows/other.yml"},
        {"path": ".github/workflows/fuzz.yml@refs/heads/x"},
        {"event": "push"},
        {"event": "pull_request"},
        {"event": "workflow_run"},
        {"head_sha": NEW_HEAD},
    ],
)
def test_a_green_run_that_is_not_fuzz_yml_s_own_on_the_head_is_no_run(change):
    raw = raw_runs("green-runs", fg.TITLE)
    head = raw[0]["head_sha"]
    raw[0].update(change)
    result = decide(raw, recorded("green-jobs-latest"), head=head)
    assert result.outcome == "refused"
    assert "No fuzz.yml run at seed 20261006 exists" in text_of(result)


def test_a_scheduled_run_on_the_head_counts():
    raw = raw_runs("green-runs", fg.TITLE)
    raw[0]["event"] = "schedule"
    assert decide(raw, recorded("green-jobs-latest")).outcome == "passed"


@pytest.mark.parametrize(
    "change",
    [
        {"id": "47530703468"},
        {"id": True},
        {"head_sha": "1f0c4ce8"},
        {"head_sha": None},
        {"run_started_at": "yesterday"},
        {"run_started_at": None},
        {"run_attempt": "1"},
        {"display_title": None},
        {"status": None},
        {"conclusion": 1},
        {"event": None},
        {"path": None},
    ],
)
def test_a_run_of_an_unexpected_shape_stops(change):
    raw = raw_runs("green-runs", fg.TITLE)
    raw[0].update(change)
    with pytest.raises(fg.Stop, match="unexpected shape"):
        runs_of(raw)


def test_a_run_that_is_not_a_mapping_stops():
    for raw in (None, [], "run", 1):
        with pytest.raises(fg.Stop, match="unexpected shape"):
            fg.read_run(raw)


# --------------------------------------------------------------------------
# The texts
# --------------------------------------------------------------------------


def test_a_fork_is_told_to_do_nothing_and_given_no_command():
    result = decide([], head=NEW_HEAD, fork=True)
    assert result.outcome == "refused"
    text = text_of(result)
    assert (
        "This pull request comes from a fork, which cannot start this run. A "
        "maintainer dispatches it on your head commit; you need do nothing."
    ) in text
    assert "Maintainers: CONTRIBUTING.md, 'Changing the API fuzzer'." in text
    assert "gh workflow run" not in text


@pytest.mark.parametrize(
    "branch, printed",
    [
        ("dependabot/pip/tests/fuzz/schemathesis-4.35.0", None),
        ("fix/a-branch", None),
        ("a;b", "'a;b'"),
        ("$(x)", "'$(x)'"),
        ("it's", "'it'\"'\"'s'"),
        ("", "<branch>"),
    ],
)
def test_the_command_names_the_branch_quoted_for_a_shell(branch, printed):
    result = fg.verdict(event(NEW_HEAD, branch=branch), PATHS, [])
    line = f"  gh workflow run fuzz.yml --ref {printed or branch}"
    assert line in text_of(result).split("\n")


@pytest.mark.parametrize("branch", ["a b", "a\nb", "ü", "x" * 256, "a\x7fb"])
def test_a_branch_that_cannot_be_printed_is_left_out(branch):
    env = {**ENV, "PR_BRANCH": branch}
    assert fg.event_from_env(env).branch == ""


def test_every_refusal_names_the_files_the_head_and_the_next_step():
    cases = [
        decide([], head=NEW_HEAD),
        decide(raw_runs("red-runs", fg.TITLE), recorded("red-jobs-latest")),
        decide(raw_runs("green-runs"), recorded("green-jobs-latest")),
        decide(raw_runs("green-runs", "API fuzzing, seed 7")),
        decide([], head=NEW_HEAD, branch_runs=raw_runs("green-runs", fg.TITLE)),
    ]
    for result in cases:
        assert result.outcome == "refused"
        assert result.lines[0] == fg.REFUSED_HEAD
        assert result.lines[1] == '  "tests/fuzz/requirements.txt"'
        assert re.fullmatch(r"Head: [0-9a-f]{7} \([0-9a-f]{40}\)\.", result.lines[2])
        assert "  gh workflow run fuzz.yml --ref fix/a-branch" in text_of(result)
        assert "This check re-runs itself when the run finishes." in result.lines[-1]


def test_a_name_from_the_pull_request_is_printed_as_a_json_string():
    name = "tests/fuzz/::error::x ##[y]  .toml"
    result = fg.verdict(event(NEW_HEAD), [name], [])
    assert result.lines[1] == "  " + json.dumps(name, ensure_ascii=True)
    assert " " not in text_of(result)


def test_everything_printed_is_between_stop_commands_and_its_resume_line():
    result = decide([], head=NEW_HEAD)
    printed = fg.render(result, "token0123").split("\n")
    assert printed[0] == "::stop-commands::token0123"
    assert printed[-1] == "::token0123::"
    assert "\n".join(printed[1:-1]) == text_of(result)


# --------------------------------------------------------------------------
# The reading, through a fake API
# --------------------------------------------------------------------------

ENV = {
    "GH_TOKEN": "t",
    "REPOSITORY": REPO,
    "BASE_SHA": BASE,
    "PR_SHA": NEW_HEAD,
    "PR_BRANCH": "fix/a-branch",
    "PR_REPOSITORY": REPO,
}
QUALIFYING = DOCS_ONLY + file_diff("tests/fuzz/requirements.txt", CHANGE)


class FakeApi:
    """Answers by the start of the address; records every address asked."""

    def __init__(self, answers: Dict[str, Any]) -> None:
        self.answers = answers
        self.asked: List[str] = []

    def __call__(self, path: str) -> Any:
        self.asked.append(path)
        for start, answer in self.answers.items():
            if path.startswith(start):
                if isinstance(answer, Exception):
                    raise answer
                return answer(path) if callable(answer) else answer
        raise AssertionError(f"an address the gate should not ask for: {path}")


RUNS = f"/repos/{REPO}/actions/workflows/fuzz.yml/runs?head_sha="
BRANCH_RUNS = f"/repos/{REPO}/actions/workflows/fuzz.yml/runs?branch="
JOBS = f"/repos/{REPO}/actions/runs/"


def listing(raw: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {"total_count": len(raw), "workflow_runs": raw}


def check_with(
    api: Optional[FakeApi], diff: str = QUALIFYING, env: Optional[Dict[str, str]] = None
) -> fg.Result:
    env = ENV if env is None else env
    return fg.run_check(lambda: fg.event_from_env(env), lambda base, head: diff, api)


def _green_on(head: str) -> List[Dict[str, Any]]:
    raw = raw_runs("green-runs", fg.TITLE)
    raw[0]["head_sha"] = head
    return raw


def _green_jobs_on(head: str) -> Dict[str, Any]:
    jobs = recorded("green-jobs-latest")
    for job in jobs["jobs"]:
        job["head_sha"] = head
    return jobs


def _no_call(path: str) -> Any:
    raise AssertionError(f"an API call for a change that does not qualify: {path}")


@pytest.mark.parametrize(
    "diff, files",
    [
        (DOCS_ONLY, 1),
        (recorded_diff("pin-bump-d4e26531"), 20),
        (recorded_diff("pin-bump-33246b7b"), 2),
    ],
    ids=["docs only", "a checkout bump", "a setup-java bump"],
)
def test_a_change_that_does_not_qualify_makes_no_api_call(diff, files):
    for api in (_no_call, None):
        result = fg.run_check(
            lambda: fg.event_from_env(ENV), lambda base, head: diff, api
        )
        assert result.outcome == "not-needed" and fg.EXIT[result.outcome] == 0
        assert result.lines == [
            f"Fuzz Gate: passed, not a fuzz change. None of the {files} files this "
            "pull request changes is one the API fuzzing run depends on."
        ]


def test_the_call_counting_stub_does_count():
    """The control for the test above: a qualifying diff reaches the stub."""
    with pytest.raises(AssertionError, match="does not qualify"):
        check_with(_no_call)  # type: ignore[arg-type]


def test_the_diff_is_asked_for_the_event_s_base_and_head():
    asked = []

    def diff(base: str, head: str) -> str:
        asked.append((base, head))
        return DOCS_ONLY

    fg.run_check(lambda: fg.event_from_env(ENV), diff, None)
    assert asked == [(BASE, NEW_HEAD)]


def test_a_qualifying_change_reads_the_head_s_runs_then_the_deciding_run_s_jobs():
    api = FakeApi({RUNS: listing(_green_on(NEW_HEAD)), JOBS: _green_jobs_on(NEW_HEAD)})
    result = check_with(api)
    assert result.outcome == "passed", result.lines
    assert f"run 47530703468, head {NEW_HEAD}, attempt 1" in result.lines[0]
    assert api.asked == [
        f"{RUNS}{NEW_HEAD}&per_page=100&page=1",
        f"{JOBS}47530703468/jobs?filter=latest&per_page=100",
    ]


def test_the_file_list_never_comes_from_the_api():
    """Its pages are 30 files long; the diff has none."""
    api = FakeApi({RUNS: listing([]), BRANCH_RUNS: listing([])})
    assert check_with(api).outcome == "refused"
    assert not [path for path in api.asked if "/pulls" in path or "/files" in path]


def test_with_no_run_on_the_head_the_branch_is_read_to_word_the_refusal():
    older = raw_runs("older-head-branch-runs", fg.TITLE)
    api = FakeApi({RUNS: listing([]), BRANCH_RUNS: listing(older)})
    result = check_with(api)
    assert result.outcome == "refused"
    assert "The latest green run on this branch, 46152992491" in text_of(result)
    assert api.asked[1] == f"{BRANCH_RUNS}fix%2Fa-branch&per_page=100&page=1"


def test_a_branch_that_cannot_be_read_still_refuses():
    api = FakeApi({RUNS: listing([]), BRANCH_RUNS: fg.Stop("API error (HTTP 500)")})
    result = check_with(api)
    assert result.outcome == "refused"
    assert "No fuzz.yml run at seed 20261006 exists" in text_of(result)


def test_a_fork_s_branch_is_not_looked_up():
    api = FakeApi({RUNS: listing([])})
    result = check_with(api, env={**ENV, "PR_REPOSITORY": "someone/controlvar"})
    assert result.outcome == "refused" and len(api.asked) == 1
    assert "comes from a fork" in text_of(result)


@pytest.mark.parametrize("head_repository", ["", "someone/controlvar", "x"])
def test_any_head_repository_but_this_one_is_a_fork(head_repository):
    assert fg.event_from_env({**ENV, "PR_REPOSITORY": head_repository}).fork
    assert not fg.event_from_env({**ENV, "PR_REPOSITORY": REPO.upper()}).fork


def test_every_page_of_the_head_s_runs_is_read():
    red = raw_runs("red-runs", fg.TITLE)[0]
    red["head_sha"] = NEW_HEAD
    older = [{**red, "id": 1000 + n} for n in range(100)]
    green = _green_on(NEW_HEAD)
    green[0]["run_started_at"] = "2026-12-08T00:00:00Z"
    pages = {1: older, 2: green}

    def runs(path: str) -> Dict[str, Any]:
        page = int(path.rsplit("page=", 1)[1])
        return {"total_count": 101, "workflow_runs": pages.get(page, [])}

    api = FakeApi({RUNS: runs, JOBS: _green_jobs_on(NEW_HEAD)})
    result = check_with(api)
    assert result.outcome == "passed", result.lines
    assert [p for p in api.asked if p.startswith(RUNS)] == [
        f"{RUNS}{NEW_HEAD}&per_page=100&page=1",
        f"{RUNS}{NEW_HEAD}&per_page=100&page=2",
    ]
    assert "red at this seed on the same head: run 1099" in result.lines[0]


STOPS = {
    "an API error on the runs": (
        {RUNS: fg.Stop("API error (HTTP 403)")},
        "API error (HTTP 403)",
    ),
    "an API error on the jobs": (
        {RUNS: listing(_green_on(NEW_HEAD)), JOBS: fg.Stop("API error (HTTP 502)")},
        "API error (HTTP 502)",
    ),
    "fewer runs than the count": (
        {RUNS: {"total_count": 2, "workflow_runs": _green_on(NEW_HEAD)}},
        "not complete",
    ),
    "more runs than the count": (
        {RUNS: {"total_count": 0, "workflow_runs": _green_on(NEW_HEAD)}},
        "not complete",
    ),
    "a run listed twice": (
        {RUNS: {"total_count": 2, "workflow_runs": _green_on(NEW_HEAD) * 2}},
        "not complete",
    ),
    "runs that are not a list": (
        {RUNS: {"total_count": 0, "workflow_runs": None}},
        "unexpected shape",
    ),
    "an answer that is not a mapping": ({RUNS: []}, "unexpected shape"),
    "an error message for an answer": (
        {RUNS: {"message": "Not Found"}},
        "unexpected shape",
    ),
    "jobs of an unexpected shape": (
        {RUNS: listing(_green_on(NEW_HEAD)), JOBS: {"message": "Not Found"}},
        "unexpected shape",
    ),
}


@pytest.mark.parametrize("shape", sorted(STOPS))
def test_an_error_or_an_unexpected_answer_stops_the_check(shape):
    answers, reason = STOPS[shape]
    result = check_with(FakeApi(copy.deepcopy(answers)))
    assert result.outcome == "stopped" and fg.EXIT[result.outcome] == 2
    assert result.lines[0].startswith("Fuzz Gate: stopped, nothing was decided: ")
    assert reason in result.lines[0]


def test_a_list_of_too_many_pages_stops():
    def runs(path: str) -> Dict[str, Any]:
        page = int(path.rsplit("page=", 1)[1])
        raw = _green_on(NEW_HEAD)
        raw[0]["id"] = page
        return {"total_count": 5000, "workflow_runs": raw}

    result = check_with(FakeApi({RUNS: runs}))
    assert result.outcome == "stopped" and "too many pages" in result.lines[0]


def test_no_token_stops_a_qualifying_change():
    result = check_with(None)
    assert result.outcome == "stopped" and "GH_TOKEN" in result.lines[0]


@pytest.mark.parametrize(
    "name, value",
    [
        ("REPOSITORY", ""),
        ("REPOSITORY", "one/two/three"),
        ("BASE_SHA", ""),
        ("BASE_SHA", "main"),
        ("PR_SHA", ""),
        ("PR_SHA", NEW_HEAD[:39]),
        ("PR_SHA", NEW_HEAD.upper()),
        ("PR_SHA", NEW_HEAD + "\n"),
    ],
)
def test_a_missing_or_malformed_input_stops_before_anything_is_read(name, value):
    result = fg.run_check(
        lambda: fg.event_from_env({**ENV, name: value}), _no_call, _no_call
    )
    assert result.outcome == "stopped" and f"input {name}" in result.lines[0]


def test_a_diff_git_cannot_produce_stops():
    def diff(base: str, head: str) -> str:
        raise fg.Stop("git could not compare the base and the head")

    result = fg.run_check(lambda: fg.event_from_env(ENV), diff, _no_call)
    assert result.outcome == "stopped" and "git could not compare" in result.lines[0]


def test_a_stop_prints_what_it_could_not_read_as_a_json_string():
    result = check_with(_no_call, diff='diff --git "a/x" "b/x"\n')  # type: ignore[arg-type]
    assert result.outcome == "stopped"
    assert result.lines[1] == "  " + json.dumps('diff --git "a/x" "b/x"')


# --------------------------------------------------------------------------
# The command line, and the HTTP reader
# --------------------------------------------------------------------------


def test_main_prints_the_verdict_and_exits_with_it(monkeypatch, capsys, tmp_path):
    summary = tmp_path / "summary.md"
    env = {**ENV, "GITHUB_STEP_SUMMARY": str(summary)}
    monkeypatch.setattr(fg, "git_diff", lambda base, head: QUALIFYING)
    api = FakeApi({RUNS: listing([]), BRANCH_RUNS: listing([])})
    monkeypatch.setattr(fg, "http_get", lambda token: api)
    assert fg.main(["check"], env) == 1
    printed = capsys.readouterr().out.strip().split("\n")
    assert re.fullmatch(r"::stop-commands::[0-9a-f]{32}", printed[0])
    assert printed[-1] == f"::{printed[0].rsplit('::', 1)[1]}::"
    assert printed[1] == fg.REFUSED_HEAD
    assert summary.read_text().startswith("````text\n" + fg.REFUSED_HEAD)

    monkeypatch.setattr(fg, "git_diff", lambda base, head: DOCS_ONLY)
    assert fg.main(["check"], {**ENV, "GH_TOKEN": ""}) == 0
    assert "not a fuzz change" in capsys.readouterr().out

    assert fg.main(["check"], {**ENV, "PR_SHA": "x"}) == 2
    assert "stopped, nothing was decided" in capsys.readouterr().out


def test_main_needs_a_command():
    with pytest.raises(SystemExit) as stopped:
        fg.main([], ENV)
    assert stopped.value.code == 2


class _Opener:
    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome
        self.requests: List[Any] = []

    def open(self, request: Any, timeout: int = 0) -> Any:
        self.requests.append(request)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


class _Response:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def read(self) -> bytes:
        return self.body

    def __enter__(self) -> "_Response":
        return self

    def __exit__(self, *args: Any) -> None:
        return None


class _CutShort(_Response):
    """An answer that ends before its body does."""

    def read(self) -> bytes:
        raise http.client.IncompleteRead(self.body)


@pytest.mark.parametrize(
    "outcome, reason",
    [
        (urllib.error.HTTPError("u", 403, "Forbidden", None, None), "HTTP 403"),  # type: ignore[arg-type]
        (urllib.error.HTTPError("u", 302, "Found", None, None), "HTTP 302"),  # type: ignore[arg-type]
        (urllib.error.URLError("down"), "no response"),
        (TimeoutError(), "no response"),
        (http.client.RemoteDisconnected("closed"), "no response"),
        (http.client.BadStatusLine("x"), "no response"),
        (_CutShort(b'{"total_'), "no response"),
        (_Response(b"<html>"), "unreadable response"),
    ],
)
def test_the_http_reader_turns_every_failure_into_a_stop(monkeypatch, outcome, reason):
    opener = _Opener(outcome)
    monkeypatch.setattr(fg.urllib.request, "build_opener", lambda *handlers: opener)
    with pytest.raises(fg.Stop, match=reason):
        fg.http_get("t")("/repos/x/y")


def test_the_http_reader_sends_the_token_to_the_api_and_follows_no_redirect(
    monkeypatch,
):
    opener = _Opener(_Response(b'{"total_count": 0}'))
    handlers: List[Any] = []

    def build(*given: Any) -> _Opener:
        handlers.extend(given)
        return opener

    monkeypatch.setattr(fg.urllib.request, "build_opener", build)
    assert fg.http_get("t")("/repos/x/y") == {"total_count": 0}
    (request,) = opener.requests
    assert request.full_url == "https://api.github.com/repos/x/y"
    assert request.get_method() == "GET"
    assert request.get_header("Authorization") == "Bearer t"
    assert handlers == [fg._NoRedirect]
    assert fg._NoRedirect().redirect_request() is None


def test_the_script_runs_as_a_program_with_the_standard_library_alone(tmp_path):
    """As the workflow runs it: `python3 scripts/fuzz_gate.py check`, in a
    directory that is not a repository, with no input. It stops, exit 2."""
    done = subprocess.run(
        [sys.executable, "-S", str(SCRIPTS / "fuzz_gate.py"), "check"],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin"},
        timeout=60,
    )
    assert done.returncode == 2, done
    assert "Fuzz Gate: stopped, nothing was decided: input REPOSITORY" in done.stdout


# --------------------------------------------------------------------------
# The workflow's shape
# --------------------------------------------------------------------------

needs_workflows = pytest.mark.skipif(
    not WORKFLOW.is_file(), reason="this tree has no .github/workflows"
)

_CHECKOUT = re.compile(r"actions/checkout@(?:v[0-9]+|[0-9a-f]{40})")
GATE = "fuzz-gate.yml"
GATE_SHAPE: Dict[Any, Any] = {
    "name": "Fuzz Gate",
    True: {
        "pull_request": {
            "types": ["opened", "synchronize", "reopened", "ready_for_review"],
            "branches": ["main"],
        }
    },
    "permissions": {"contents": "read", "actions": "read"},
    "jobs": {
        "fuzz-gate": {
            "name": "Fuzz Gate",
            "runs-on": "ubuntu-latest",
            "timeout-minutes": 5,
            "steps": [
                {
                    "name": "Check out, with the history the diff needs",
                    "uses": _CHECKOUT,
                    "with": {"fetch-depth": 0, "persist-credentials": False},
                },
                {
                    "name": "Decide",
                    "env": {
                        "GH_TOKEN": "${{ github.token }}",
                        "REPOSITORY": "${{ github.repository }}",
                        "BASE_SHA": "${{ github.event.pull_request.base.sha }}",
                        "PR_SHA": "${{ github.event.pull_request.head.sha }}",
                        "PR_BRANCH": "${{ github.event.pull_request.head.ref }}",
                        "PR_REPOSITORY": (
                            "${{ github.event.pull_request.head.repo.full_name }}"
                        ),
                    },
                    "run": "python3 scripts/fuzz_gate.py check",
                },
            ],
        }
    },
}


def gate_problems(workflow: Dict[Any, Any]) -> List[str]:
    return _shape_problems(GATE, GATE_SHAPE, workflow)


@pytest.fixture(scope="module")
def gate() -> Dict[Any, Any]:
    return wg.load(WORKFLOW)


@needs_workflows
def test_the_gate_workflow_is_exactly_its_shape(gate):
    assert gate_problems(gate) == []


@needs_workflows
def test_the_check_name_has_one_producer_a_pull_request_job():
    by_name, _ = wg.head_commit_producers()
    assert by_name.get("Fuzz Gate") == [("pull_request", GATE, "fuzz-gate")]


@needs_workflows
def test_the_check_is_required_once_under_the_name_the_job_reports(gate):
    """Branch protection matches a required check by the name the job
    reports, so the list configure-repo.sh writes carries the job's own
    `name:`, once, and no other name twice."""
    required = wg.required_checks()
    name = gate["jobs"]["fuzz-gate"]["name"]
    assert name == "Fuzz Gate"
    assert required.count(name) == 1, required
    assert len(required) == len(set(required)), required


@needs_workflows
def test_the_inputs_the_workflow_passes_are_the_ones_the_script_reads():
    passed = set(GATE_SHAPE["jobs"]["fuzz-gate"]["steps"][1]["env"])
    source = (SCRIPTS / "fuzz_gate.py").read_text(encoding="utf-8")
    read = set(re.findall(r'env\.get\(\s*"([A-Z_]+)"', source))
    for pair in re.findall(r'for name in \("([A-Z_]+)", "([A-Z_]+)"\)', source):
        read |= set(pair)
    read -= {"GITHUB_STEP_SUMMARY"}
    # The re-run's inputs, which fuzz-gate-rerun.yml passes, all begin RUN_.
    assert {name for name in read if not name.startswith("RUN_")} == passed
    rerun_passed = set(RERUN_SHAPE["jobs"]["rerun"]["steps"][1]["env"])
    assert {n for n in read if n.startswith("RUN_")} | {"GH_TOKEN", "REPOSITORY"} == (
        rerun_passed
    )


def _job(workflow: Dict[Any, Any]) -> Dict[str, Any]:
    return workflow["jobs"]["fuzz-gate"]


def _on_job(key: str, value: Any) -> Callable[[Dict[Any, Any]], None]:
    return lambda workflow: _job(workflow).__setitem__(key, value)


def _on_step(index: int, key: str, value: Any) -> Callable[[Dict[Any, Any]], None]:
    return lambda workflow: _job(workflow)["steps"][index].__setitem__(key, value)


def _on_trigger(key: str, value: Any) -> Callable[[Dict[Any, Any]], None]:
    return lambda workflow: workflow[True]["pull_request"].__setitem__(key, value)


def _on_top(key: Any, value: Any) -> Callable[[Dict[Any, Any]], None]:
    return lambda workflow: workflow.__setitem__(key, value)


def _on_env(key: str, value: str) -> Callable[[Dict[Any, Any]], None]:
    return lambda workflow: _job(workflow)["steps"][1]["env"].__setitem__(key, value)


_RUN = "python3 scripts/fuzz_gate.py check"
_JOB = f"{GATE}.jobs.fuzz-gate"
_TYPES = ["opened", "synchronize", "reopened", "ready_for_review"]

GATE_PLANTS: Dict[str, Tuple[Callable[[Dict[Any, Any]], None], str]] = {
    "an if: on the job": (_on_job("if", False), f"{_JOB}: a key it may not have: 'if'"),
    "an if: on the deciding step": (
        _on_step(1, "if", "github.event.pull_request.draft == false"),
        f"{_JOB}.steps[1]: a key it may not have: 'if'",
    ),
    "continue-on-error on the job": (
        _on_job("continue-on-error", True),
        f"{_JOB}: a key it may not have: 'continue-on-error'",
    ),
    "continue-on-error on the step": (
        _on_step(1, "continue-on-error", True),
        f"{_JOB}.steps[1]: a key it may not have: 'continue-on-error'",
    ),
    "a needs: on the job": (
        _on_job("needs", "changes"),
        f"{_JOB}: a key it may not have: 'needs'",
    ),
    "a paths filter": (
        _on_trigger("paths", ["tests/fuzz/**"]),
        f"{GATE}.on.pull_request: a key it may not have: 'paths'",
    ),
    "a paths-ignore filter": (
        _on_trigger("paths-ignore", ["docs/**"]),
        f"{GATE}.on.pull_request: a key it may not have: 'paths-ignore'",
    ),
    "a concurrency block": (
        _on_top("concurrency", {"group": "x", "cancel-in-progress": True}),
        f"{GATE}: a key it may not have: 'concurrency'",
    ),
    "a concurrency block on the job": (
        _on_job("concurrency", "x"),
        f"{_JOB}: a key it may not have: 'concurrency'",
    ),
    "the default types": (
        _on_trigger("types", _TYPES[:3]),
        f"{GATE}.on.pull_request.types",
    ),
    "a type that starts a second run on one commit": (
        _on_trigger("types", [*_TYPES, "edited"]),
        f"{GATE}.on.pull_request.types",
    ),
    "another branch": (
        _on_trigger("branches", ["main", "release"]),
        f"{GATE}.on.pull_request.branches",
    ),
    "a second trigger": (
        lambda workflow: workflow[True].__setitem__("push", None),
        f"{GATE}.on: a key it may not have: 'push'",
    ),
    "a privileged trigger": (
        _on_top(True, {"pull_request_target": {"types": _TYPES, "branches": ["main"]}}),
        f"{GATE}.on: a key it may not have: 'pull_request_target'",
    ),
    "a write permission": (
        lambda workflow: workflow["permissions"].__setitem__("actions", "write"),
        f"{GATE}.permissions.actions",
    ),
    "a permission the script does not use": (
        lambda workflow: workflow["permissions"].__setitem__("pull-requests", "read"),
        f"{GATE}.permissions: a key it may not have: 'pull-requests'",
    ),
    "another name for the check": (_on_job("name", "fuzz-gate"), f"{_JOB}.name"),
    "|| true after the script": (
        _on_step(1, "run", f"{_RUN} || true"),
        f"{_JOB}.steps[1].run",
    ),
    "; exit 0 after the script": (
        _on_step(1, "run", f"{_RUN}; exit 0"),
        f"{_JOB}.steps[1].run",
    ),
    "a shallow checkout": (
        _on_step(0, "with", {"persist-credentials": False}),
        f"{_JOB}.steps[0].with: no 'fetch-depth'",
    ),
    "credentials kept by the checkout": (
        _on_step(0, "with", {"fetch-depth": 0}),
        f"{_JOB}.steps[0].with: no 'persist-credentials'",
    ),
    "the merge commit for the head": (
        _on_env("PR_SHA", "${{ github.sha }}"),
        f"{_JOB}.steps[1].env.PR_SHA",
    ),
    "the base for the head": (
        _on_env("PR_SHA", "${{ github.event.pull_request.base.sha }}"),
        f"{_JOB}.steps[1].env.PR_SHA",
    ),
    "the base branch's name for the base": (
        _on_env("BASE_SHA", "${{ github.base_ref }}"),
        f"{_JOB}.steps[1].env.BASE_SHA",
    ),
    "a value in the run line": (
        _on_step(1, "run", _RUN + ' "${{ github.head_ref }}"'),
        f"{_JOB}.steps[1].run",
    ),
    "a second job": (
        lambda workflow: workflow["jobs"].__setitem__(
            "second", {"name": "Fuzz Gate", "runs-on": "ubuntu-latest", "steps": []}
        ),
        f"{GATE}.jobs: a key it may not have: 'second'",
    ),
    "a step before the script": (
        lambda workflow: _job(workflow)["steps"].insert(1, {"run": "exit 0"}),
        f"{_JOB}.steps: is not exactly 2 items",
    ),
}


@needs_workflows
@pytest.mark.parametrize("plant", sorted(GATE_PLANTS))
def test_each_part_of_the_gate_workflow_is_pinned(plant, gate):
    mutate, expected = GATE_PLANTS[plant]
    workflow = copy.deepcopy(gate)
    mutate(workflow)
    problems = gate_problems(workflow)
    assert any(expected in problem for problem in problems), (plant, problems)


# --------------------------------------------------------------------------
# fuzz.yml's title is the title the gate reads
# --------------------------------------------------------------------------


@needs_workflows
@pytest.mark.parametrize(
    "inputs, title",
    [
        ({}, fg.TITLE),
        ({"fuzz_seed": ""}, fg.TITLE),
        ({"fuzz_seed": "20261006"}, fg.TITLE),
        ({"fuzz_seed": "7"}, "API fuzzing, seed 7"),
        ({"fuzz_seed": "abc"}, "API fuzzing, seed abc"),
    ],
)
def test_fuzz_yml_titles_a_run_with_the_seed_the_gate_reads(inputs, title):
    workflow = wg.load(FUZZ_WORKFLOW)
    rendered = wg.render(
        workflow["run-name"], {"inputs": inputs}, null_under=("inputs.",)
    )
    assert rendered == title
    assert title.startswith(fg.TITLE_AT_A_SEED)
    assert workflow["name"] == fg.TITLE_BEFORE_THE_GATE


@needs_workflows
def test_the_passes_and_the_issue_job_are_named_as_the_gate_reads_them():
    """The job names the gate matches are the ones fuzz.yml and _platform.yml
    produce for the three passes, the seed job and the issue job."""
    names = sorted(name for _, name in wg.check_names(FUZZ_WORKFLOW, "schedule"))
    assert tuple(names) == fg.JOB_NAMES
    assert set(fg.PASSES) == set(fuzz_check.PASSES)


# --------------------------------------------------------------------------
# What a contributor is told
# --------------------------------------------------------------------------


def _section() -> str:
    text = CONTRIBUTING.read_text(encoding="utf-8")
    match = re.search(r"^### Changing the API fuzzer\n(.*?)(?=^##)", text, re.S | re.M)
    assert match, "CONTRIBUTING.md has no 'Changing the API fuzzer' section"
    return match.group(1)


def _said(text: str) -> str:
    return " ".join(text.split())


def test_contributing_lists_exactly_the_paths_the_gate_reads():
    bullets = re.findall(r"^- (.*(?:\n  .*)*)", _section(), re.M)
    assert len(bullets) == 3, bullets
    listed = [re.findall(r"`([^`]+)`", bullet) for bullet in bullets]
    assert listed[0] == [fg.FUZZ_TREE]
    assert tuple(listed[1]) == fg.FUZZ_SCRIPTS
    assert tuple(listed[2]) == fg.FUZZ_WORKFLOWS
    assert "only moves an action to another version" in _said(bullets[2])


def test_contributing_says_what_the_check_says():
    said = _said(_section())
    assert "The `Fuzz Gate` check" in said
    assert "gh workflow run fuzz.yml --ref <branch>" in _section()
    assert "  gh workflow run fuzz.yml --ref {branch}\n" in fg.DISPATCH
    for words in ("about 75 minutes", "A maintainer"):
        assert words in said and words in fg.DISPATCH
    assert "The `Fuzz Gate` check re-runs itself when the run finishes." in said
    assert fg.AFTER_THE_RUN == "This check re-runs itself when the run finishes."
    assert RERUN_WORKFLOW.is_file(), "nothing re-runs the check"
    assert "on the pull request's current head commit" in said
    assert "Every push after a green run needs a new run" in said
    assert "A push after a green run needs a new run." in fg.OLDER_HEAD
    assert "from a fork, you need do nothing" in said
    assert "you need do nothing" in fg.FORK
    assert "'Changing the API fuzzer'" in fg.FORK


def test_the_dependabot_entry_names_the_check():
    text = _said(DEPENDABOT.read_text(encoding="utf-8").replace("\n  # ", " "))
    assert "The Fuzz Gate check (fuzz-gate.yml) is red on one until" in text
    assert "gh workflow run fuzz.yml --ref <branch>" in text
    assert "the check re-runs itself then" in text


# --------------------------------------------------------------------------
# The re-run, after a fuzz run finishes
# --------------------------------------------------------------------------

GATE_RUNS = f"/repos/{REPO}/actions/workflows/fuzz-gate.yml/runs?head_sha="


def finished(name: str = "green-runs") -> Dict[str, str]:
    """The inputs fuzz-gate-rerun.yml hands over, from a recorded fuzz.yml
    run: the fields of the run that finished."""
    (run,) = raw_runs(name)
    return {
        "GH_TOKEN": "t",
        "REPOSITORY": REPO,
        "RUN_PATH": run["path"],
        "RUN_EVENT": run["event"],
        "RUN_REPOSITORY": run["repository"]["full_name"],
        "RUN_SOURCE_REPOSITORY": run["head_repository"]["full_name"],
        "RUN_SHA": run["head_sha"],
    }


def gate_run(sha: str, **change: Any) -> Dict[str, Any]:
    """A Fuzz Gate run on the commit. No such run is recorded yet (the
    workflow is new), so it is a recorded run with the fields that say whose
    it is replaced."""
    (run,) = raw_runs("green-runs")
    run.update(
        id=5001,
        path=".github/workflows/fuzz-gate.yml",
        event="pull_request",
        display_title="a pull request",
        head_sha=sha,
        conclusion="failure",
    )
    run.update(change)
    return run


class Posts:
    def __init__(self, error: Optional[Exception] = None) -> None:
        self.asked: List[str] = []
        self.error = error

    def __call__(self, path: str) -> None:
        self.asked.append(path)
        if self.error is not None:
            raise self.error


def _no_post(path: str) -> None:
    raise AssertionError(f"a re-run was asked for: {path}")


def test_the_recorded_run_that_finished_is_fuzz_yml_s_own_in_this_repository():
    """What the re-run reads of the finished run, as GitHub records it."""
    for name in ("green-runs", "red-runs", "attempts-runs"):
        env = finished(name)
        assert env["RUN_PATH"] == fg.FUZZ_WORKFLOW == ".github/workflows/fuzz.yml"
        assert env["RUN_EVENT"] in fg.EVENTS
        assert env["RUN_REPOSITORY"] == env["RUN_SOURCE_REPOSITORY"] == REPO
        assert re.fullmatch(r"[0-9a-f]{40}", env["RUN_SHA"])


def test_a_finished_fuzz_run_re_runs_the_gate_run_on_its_commit():
    env = finished()
    sha = env["RUN_SHA"]
    api = FakeApi({GATE_RUNS: listing([gate_run(sha)])})
    posts = Posts()
    result = fg.run_rerun(env, api, posts)
    assert result.outcome == "passed" and fg.EXIT[result.outcome] == 0
    assert result.lines == [
        "Fuzz Gate re-run: asked for a re-run of Fuzz Gate run 5001 (attempt 1, "
        "failure) on commit 1f0c4ce."
    ]
    assert api.asked == [f"{GATE_RUNS}{sha}&per_page=100&page=1"]
    assert posts.asked == [f"/repos/{REPO}/actions/runs/5001/rerun"]


@pytest.mark.parametrize("conclusion", ["success", "failure", "cancelled"])
def test_the_gate_run_is_re_run_whatever_it_concluded(conclusion):
    """A red fuzz run after a green check turns the check red too."""
    env = finished("red-runs")
    api = FakeApi(
        {GATE_RUNS: listing([gate_run(env["RUN_SHA"], conclusion=conclusion)])}
    )
    posts = Posts()
    assert fg.run_rerun(env, api, posts).outcome == "passed"
    assert posts.asked == [f"/repos/{REPO}/actions/runs/5001/rerun"]


def test_the_latest_gate_run_on_the_commit_is_the_one_re_run():
    env = finished()
    sha = env["RUN_SHA"]
    runs = [
        gate_run(sha, id=5001, run_started_at="2026-12-05T10:00:00Z"),
        gate_run(sha, id=5003, run_started_at="2026-12-05T12:00:00Z"),
        gate_run(sha, id=5002, run_started_at="2026-12-05T12:00:00Z"),
        gate_run(sha, id=5009, run_started_at="2026-12-05T11:00:00Z"),
    ]
    posts = Posts()
    fg.run_rerun(env, FakeApi({GATE_RUNS: listing(runs)}), posts)
    assert posts.asked == [f"/repos/{REPO}/actions/runs/5003/rerun"]


def test_a_night_s_run_with_no_gate_run_on_its_commit_does_nothing():
    """Every scheduled run on main: exit 0, nothing asked for."""
    env = finished("red-runs")
    assert env["RUN_EVENT"] == "schedule"
    result = fg.run_rerun(env, FakeApi({GATE_RUNS: listing([])}), _no_post)
    assert result.outcome == "not-needed" and fg.EXIT[result.outcome] == 0
    assert result.lines == [
        "Fuzz Gate re-run: nothing to do. No Fuzz Gate run exists on commit cb226be."
    ]


NOT_FUZZ_YML = {
    "another file named like the workflow": {"RUN_PATH": ".github/workflows/x.yml"},
    # The path is the whole of fuzz.yml's, not a path that ends like it.
    "a file whose name ends like fuzz.yml": {
        "RUN_PATH": ".github/workflows/not-fuzz.yml"
    },
    "fuzz.yml under another directory": {"RUN_PATH": "x/.github/workflows/fuzz.yml"},
    # Compared character for character: another case is another file, and a
    # blank is part of a path.
    "fuzz.yml in another case": {"RUN_PATH": ".github/workflows/FUZZ.yml"},
    "fuzz.yml and a trailing blank": {"RUN_PATH": ".github/workflows/fuzz.yml "},
    "the gate's own file": {"RUN_PATH": ".github/workflows/fuzz-gate.yml"},
    "this file": {"RUN_PATH": ".github/workflows/fuzz-gate-rerun.yml"},
    "fuzz.yml at a ref": {"RUN_PATH": ".github/workflows/fuzz.yml@refs/heads/x"},
    "no path": {"RUN_PATH": ""},
    "fuzz.yml started by a pull request": {"RUN_EVENT": "pull_request"},
    "fuzz.yml started by a push": {"RUN_EVENT": "push"},
    "fuzz.yml started by another run": {"RUN_EVENT": "workflow_run"},
    "no event": {"RUN_EVENT": ""},
}


@pytest.mark.parametrize("shape", sorted(NOT_FUZZ_YML))
def test_a_run_that_is_not_fuzz_yml_s_own_asks_for_nothing(shape):
    """A workflow of any file can be named "API fuzzing"; so can one a pull
    request starts. Neither reaches the API."""
    env = {**finished(), **NOT_FUZZ_YML[shape]}
    result = fg.run_rerun(env, _no_call, _no_post)
    assert result.outcome == "not-needed" and fg.EXIT[result.outcome] == 0
    assert result.lines == [fg.NOT_A_FUZZ_RUN]


REFUSED_RERUNS = {
    "a short commit": ({"RUN_SHA": "1f0c4ce8"}, "input RUN_SHA"),
    "no commit": ({"RUN_SHA": ""}, "input RUN_SHA"),
    "a branch for a commit": ({"RUN_SHA": "main"}, "input RUN_SHA"),
    "an upper-case commit": ({"RUN_SHA": "A" * 40}, "input RUN_SHA"),
    "a commit and more": ({"RUN_SHA": "a" * 40 + "/rerun"}, "input RUN_SHA"),
    "a commit and a newline": ({"RUN_SHA": "a" * 40 + "\n"}, "input RUN_SHA"),
    "a head repository that is a fork": (
        {"RUN_SOURCE_REPOSITORY": "someone/controlvar"},
        "input RUN_SOURCE_REPOSITORY is not this repository",
    ),
    "no head repository": (
        {"RUN_SOURCE_REPOSITORY": ""},
        "input RUN_SOURCE_REPOSITORY is not this repository",
    ),
    "another repository": (
        {"RUN_REPOSITORY": "someone/controlvar"},
        "input RUN_REPOSITORY is not this repository",
    ),
    "a repository that is not one": ({"REPOSITORY": "x"}, "input REPOSITORY"),
}


@pytest.mark.parametrize("shape", sorted(REFUSED_RERUNS))
def test_a_run_the_re_run_cannot_tie_to_this_repository_stops(shape):
    change, reason = REFUSED_RERUNS[shape]
    result = fg.run_rerun({**finished(), **change}, _no_call, _no_post)
    assert result.outcome == "stopped" and fg.EXIT[result.outcome] == 2
    assert result.lines == [
        f"Fuzz Gate re-run: stopped, nothing was re-run: {reason}"
        + ("" if reason.endswith("repository") else " missing or malformed")
        + "."
    ]


NOT_GATE_RUNS = {
    "a run of another file": {"path": ".github/workflows/other.yml"},
    "a run a push started": {"event": "push"},
    "a run a dispatch started": {"event": "workflow_dispatch"},
    "a run on another commit": {"head_sha": NEW_HEAD},
}


@pytest.mark.parametrize("shape", sorted(NOT_GATE_RUNS))
def test_only_the_gate_s_own_pull_request_run_on_the_commit_is_re_run(shape):
    """Found by file and event on the commit, whatever the API hands back."""
    env = finished()
    run = gate_run(env["RUN_SHA"], **NOT_GATE_RUNS[shape])
    result = fg.run_rerun(env, FakeApi({GATE_RUNS: listing([run])}), _no_post)
    assert result.outcome == "not-needed"
    assert "No Fuzz Gate run exists on commit 1f0c4ce" in result.lines[0]


def test_a_gate_run_that_is_still_running_is_left_to_finish():
    env = finished()
    run = gate_run(env["RUN_SHA"], status="in_progress", conclusion=None)
    result = fg.run_rerun(env, FakeApi({GATE_RUNS: listing([run])}), _no_post)
    assert result.outcome == "not-needed"
    assert "Fuzz Gate run 5001 on commit 1f0c4ce is still running" in result.lines[0]


RERUN_STOPS = {
    "the runs cannot be read": (
        {GATE_RUNS: fg.Stop("API error (HTTP 403)")},
        None,
        "API error (HTTP 403)",
    ),
    "an answer of an unexpected shape": (
        {GATE_RUNS: {"message": "Not Found"}},
        None,
        "unexpected shape",
    ),
    "the re-run is not accepted": (
        None,
        fg.Stop("API error (HTTP 403)"),
        "API error (HTTP 403)",
    ),
}


@pytest.mark.parametrize("shape", sorted(RERUN_STOPS))
def test_an_error_stops_the_re_run_with_a_failing_status(shape):
    answers, post_error, reason = RERUN_STOPS[shape]
    env = finished()
    if answers is None:
        answers = {GATE_RUNS: listing([gate_run(env["RUN_SHA"])])}
    result = fg.run_rerun(env, FakeApi(answers), Posts(post_error))
    assert result.outcome == "stopped" and fg.EXIT[result.outcome] == 2
    assert reason in result.lines[0]


def test_no_token_stops_the_re_run():
    result = fg.run_rerun(finished(), None, None)
    assert result.outcome == "stopped" and "GH_TOKEN" in result.lines[0]


def test_main_runs_the_re_run_and_exits_with_it(monkeypatch, capsys):
    env = finished()
    api = FakeApi({GATE_RUNS: listing([gate_run(env["RUN_SHA"])])})
    posts = Posts()
    monkeypatch.setattr(fg, "http_get", lambda token: api)
    monkeypatch.setattr(fg, "http_post", lambda token: posts)
    assert fg.main(["rerun"], env) == 0
    printed = capsys.readouterr().out.strip().split("\n")
    assert re.fullmatch(r"::stop-commands::[0-9a-f]{32}", printed[0])
    assert printed[1].startswith("Fuzz Gate re-run: asked for a re-run")
    assert len(posts.asked) == 1
    assert fg.main(["rerun"], {**env, "RUN_SHA": "x"}) == 2
    assert fg.main(["rerun"], {**env, "RUN_PATH": "x"}) == 0
    assert len(posts.asked) == 1


@pytest.mark.parametrize(
    "outcome, reason",
    [
        (urllib.error.HTTPError("u", 403, "Forbidden", None, None), "HTTP 403"),  # type: ignore[arg-type]
        (urllib.error.HTTPError("u", 409, "Conflict", None, None), "HTTP 409"),  # type: ignore[arg-type]
        (urllib.error.URLError("down"), "no response"),
        (http.client.RemoteDisconnected("closed"), "no response"),
        (http.client.BadStatusLine("x"), "no response"),
    ],
)
def test_the_http_writer_turns_every_failure_into_a_stop(monkeypatch, outcome, reason):
    opener = _Opener(outcome)
    monkeypatch.setattr(fg.urllib.request, "build_opener", lambda *handlers: opener)
    with pytest.raises(fg.Stop, match=reason):
        fg.http_post("t")("/repos/x/y/actions/runs/1/rerun")


def test_the_http_writer_posts_once_to_the_api_and_follows_no_redirect(monkeypatch):
    response = _Response(b"{}")
    response.status = 201  # type: ignore[attr-defined]
    opener = _Opener(response)
    handlers: List[Any] = []

    def build(*given: Any) -> _Opener:
        handlers.extend(given)
        return opener

    monkeypatch.setattr(fg.urllib.request, "build_opener", build)
    assert fg.http_post("t")("/repos/x/y/actions/runs/1/rerun") is None
    (request,) = opener.requests
    assert request.full_url == "https://api.github.com/repos/x/y/actions/runs/1/rerun"
    assert request.get_method() == "POST" and request.data == b""
    assert request.get_header("Authorization") == "Bearer t"
    assert handlers == [fg._NoRedirect]


# --------------------------------------------------------------------------
# The re-run workflow's shape
# --------------------------------------------------------------------------

needs_rerun_workflow = pytest.mark.skipif(
    not RERUN_WORKFLOW.is_file(),
    reason="this tree has no .github/workflows/fuzz-gate-rerun.yml",
)

RERUN = "fuzz-gate-rerun.yml"
_PINNED_CHECKOUT = re.compile(r"actions/checkout@[0-9a-f]{40}")
RERUN_SHAPE: Dict[Any, Any] = {
    "name": "Fuzz Gate re-run",
    True: {"workflow_run": {"workflows": ["API fuzzing"], "types": ["completed"]}},
    "permissions": {"contents": "read", "actions": "write"},
    "jobs": {
        "rerun": {
            "name": "Re-run the Fuzz Gate check",
            "runs-on": "ubuntu-latest",
            "timeout-minutes": 5,
            "steps": [
                {
                    "name": "Check out main",
                    "uses": _PINNED_CHECKOUT,
                    "with": {"persist-credentials": False},
                },
                {
                    "name": "Re-run the latest Fuzz Gate run on the fuzz run's commit",
                    "env": {
                        "GH_TOKEN": "${{ github.token }}",
                        "REPOSITORY": "${{ github.repository }}",
                        "RUN_PATH": "${{ github.event.workflow_run.path }}",
                        "RUN_EVENT": "${{ github.event.workflow_run.event }}",
                        "RUN_REPOSITORY": (
                            "${{ github.event.workflow_run.repository.full_name }}"
                        ),
                        "RUN_SOURCE_REPOSITORY": (
                            "${{ github.event.workflow_run.head_repository.full_name }}"
                        ),
                        "RUN_SHA": "${{ github.event.workflow_run.head_sha }}",
                    },
                    "run": "python3 scripts/fuzz_gate.py rerun",
                },
            ],
        }
    },
}


def rerun_problems(workflow: Dict[Any, Any]) -> List[str]:
    return _shape_problems(RERUN, RERUN_SHAPE, workflow)


@pytest.fixture(scope="module")
def rerun_workflow() -> Dict[Any, Any]:
    return wg.load(RERUN_WORKFLOW)


@needs_rerun_workflow
def test_the_re_run_workflow_is_exactly_its_shape(rerun_workflow):
    assert rerun_problems(rerun_workflow) == []


@needs_rerun_workflow
def test_the_re_run_follows_fuzz_yml_by_its_name_and_reads_what_the_script_reads():
    """`workflow_run` names a workflow by its `name:`; fuzz.yml's is pinned in
    test_fuzz_workflow.py, and the script ties the run to the file."""
    assert RERUN_SHAPE[True]["workflow_run"]["workflows"] == [
        wg.load(FUZZ_WORKFLOW)["name"]
    ]
    passed = set(RERUN_SHAPE["jobs"]["rerun"]["steps"][1]["env"])
    assert passed == set(finished())
    assert wg.load(WORKFLOW)["name"] != wg.load(FUZZ_WORKFLOW)["name"]
    assert RERUN_SHAPE["name"] != wg.load(FUZZ_WORKFLOW)["name"]


@needs_rerun_workflow
def test_the_re_run_reports_no_check_on_a_pull_request_s_head():
    by_name, _ = wg.head_commit_producers()
    assert "Re-run the Fuzz Gate check" not in by_name
    assert by_name.get("Fuzz Gate") == [("pull_request", GATE, "fuzz-gate")]


def _rerun_job(workflow: Dict[Any, Any]) -> Dict[str, Any]:
    return workflow["jobs"]["rerun"]


def _rerun_step(index: int, key: str, value: Any) -> Callable[[Dict[Any, Any]], None]:
    return lambda workflow: _rerun_job(workflow)["steps"][index].__setitem__(key, value)


def _rerun_env(key: str, value: str) -> Callable[[Dict[Any, Any]], None]:
    return lambda workflow: _rerun_job(workflow)["steps"][1]["env"].__setitem__(
        key, value
    )


def _rerun_trigger(key: str, value: Any) -> Callable[[Dict[Any, Any]], None]:
    return lambda workflow: workflow[True]["workflow_run"].__setitem__(key, value)


_RERUN_RUN = "python3 scripts/fuzz_gate.py rerun"
_RERUN_JOB = f"{RERUN}.jobs.rerun"

RERUN_PLANTS: Dict[str, Tuple[Callable[[Dict[Any, Any]], None], str]] = {
    "another workflow followed too": (
        _rerun_trigger("workflows", ["API fuzzing", "Fuzz Gate"]),
        f"{RERUN}.on.workflow_run.workflows",
    ),
    "the gate followed, a loop": (
        _rerun_trigger("workflows", ["Fuzz Gate"]),
        f"{RERUN}.on.workflow_run.workflows",
    ),
    "a requested run followed": (
        _rerun_trigger("types", ["completed", "requested"]),
        f"{RERUN}.on.workflow_run.types",
    ),
    "a branch filter": (
        _rerun_trigger("branches", ["main"]),
        f"{RERUN}.on.workflow_run: a key it may not have: 'branches'",
    ),
    "a pull request trigger": (
        lambda workflow: workflow[True].__setitem__("pull_request_target", None),
        f"{RERUN}.on: a key it may not have: 'pull_request_target'",
    ),
    "contents: write": (
        lambda workflow: workflow["permissions"].__setitem__("contents", "write"),
        f"{RERUN}.permissions.contents",
    ),
    "another write permission": (
        lambda workflow: workflow["permissions"].__setitem__("pull-requests", "write"),
        f"{RERUN}.permissions: a key it may not have: 'pull-requests'",
    ),
    "an if: on the job": (
        lambda workflow: _rerun_job(workflow).__setitem__("if", "always()"),
        f"{_RERUN_JOB}: a key it may not have: 'if'",
    ),
    "a concurrency block": (
        lambda workflow: workflow.__setitem__("concurrency", "x"),
        f"{RERUN}: a key it may not have: 'concurrency'",
    ),
    "a checkout of the run's commit": (
        _rerun_step(0, "with", {"persist-credentials": False, "ref": "x"}),
        f"{_RERUN_JOB}.steps[0].with: a key it may not have: 'ref'",
    ),
    "credentials kept by the checkout": (
        _rerun_step(0, "with", {"persist-credentials": True}),
        f"{_RERUN_JOB}.steps[0].with.persist-credentials",
    ),
    "a checkout pinned to a tag": (
        _rerun_step(0, "uses", "actions/checkout@v7"),
        f"{_RERUN_JOB}.steps[0].uses",
    ),
    "the commit in the run line": (
        _rerun_step(1, "run", _RERUN_RUN + ' "$RUN_SHA"'),
        f"{_RERUN_JOB}.steps[1].run",
    ),
    "|| true after the script": (
        _rerun_step(1, "run", f"{_RERUN_RUN} || true"),
        f"{_RERUN_JOB}.steps[1].run",
    ),
    "the path taken from the workflow's name": (
        _rerun_env("RUN_PATH", "${{ github.event.workflow_run.name }}"),
        f"{_RERUN_JOB}.steps[1].env.RUN_PATH",
    ),
    "the head repository read from the base": (
        _rerun_env(
            "RUN_SOURCE_REPOSITORY",
            "${{ github.event.workflow_run.repository.full_name }}",
        ),
        f"{_RERUN_JOB}.steps[1].env.RUN_SOURCE_REPOSITORY",
    ),
    "the commit read from the branch": (
        _rerun_env("RUN_SHA", "${{ github.event.workflow_run.head_branch }}"),
        f"{_RERUN_JOB}.steps[1].env.RUN_SHA",
    ),
    "a secret for the token": (
        _rerun_env("GH_TOKEN", "${{ secrets.A_TOKEN }}"),
        f"{_RERUN_JOB}.steps[1].env.GH_TOKEN",
    ),
    "a second job": (
        lambda workflow: workflow["jobs"].__setitem__(
            "second", {"runs-on": "ubuntu-latest", "steps": []}
        ),
        f"{RERUN}.jobs: a key it may not have: 'second'",
    ),
    "a step before the script": (
        lambda workflow: _rerun_job(workflow)["steps"].insert(1, {"run": "exit 0"}),
        f"{_RERUN_JOB}.steps: is not exactly 2 items",
    ),
}


@needs_rerun_workflow
@pytest.mark.parametrize("plant", sorted(RERUN_PLANTS))
def test_each_part_of_the_re_run_workflow_is_pinned(plant, rerun_workflow):
    mutate, expected = RERUN_PLANTS[plant]
    workflow = copy.deepcopy(rerun_workflow)
    mutate(workflow)
    problems = rerun_problems(workflow)
    assert any(expected in problem for problem in problems), (plant, problems)
