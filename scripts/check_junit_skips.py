#!/usr/bin/env python3
"""Fail when a test under a directory was skipped, or when none ran at all.

    python3 scripts/check_junit_skips.py <junit.xml> <tests directory> [...]
    python3 scripts/check_junit_skips.py --reports N <directory> <tests directory> [...]

The workflow tests (`backend/tests/unit/infrastructure`) and the CDK suite
(`infrastructure/tests`) mostly `skipif` their subject file is absent, so that
a distribution which does not ship `.github/workflows` has nothing to check.
The same guard makes a RENAME silent: renaming the deploy workflow without
updating the constants that name it skipped 19 tests, and both jobs stayed
green (QA SILENT 1). Nothing in either suite skips on a full checkout, so the
jobs that run one assert exactly that: zero skipped, and at least one test
found under each directory (a scope that matches nothing is a vacuous pass).

A directory is matched through the JUnit ``classname``, which pytest writes as
the dotted module path (``backend.tests.unit.infrastructure.test_x.TestY``, or
``infrastructure.tests.test_x`` under ``--import-mode=importlib``). A module
that skips itself while it is collected (``pytest.skip(...,
allow_module_level=True)``) is written with an empty ``classname`` and the
dotted module path as its ``name``, so a case with no classname is matched
through its name: before #1142 such a skip was not seen at all.

``--reports N`` is for a suite that ran in N parts (#2771): every ``*.xml``
anywhere under ``<directory>`` is read and they are judged as one report. One
part alone can hold no test of a small directory, which the rule above
refuses, so the parts cannot be checked one by one. There must be exactly N
files: a part whose report is missing may be the one with the skip. A module
that skips itself at collection is in every part's report and is listed once.

Exit status: 0 no skips; 1 skips, or nothing found; 2 unreadable report, not
N reports, or a usage error.
"""

from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def _prefix(directory: str) -> str:
    return directory.strip("/").replace("/", ".") + "."


def _dotted(case: ET.Element) -> str:
    """Where the case lives, as a dotted path: its classname, or for a module
    skipped while it was collected (no classname) its name."""
    return case.get("classname") or case.get("name", "")


def _label(case: ET.Element) -> str:
    classname, name = case.get("classname"), case.get("name", "")
    return f"{classname}::{name}" if classname else name


def check(
    source: Path, directories: list[str], reports: list[Path] | None = None
) -> list[str]:
    """Return one message per problem; empty means the reports are clean.

    *reports* are the files found under *source*, or None when *source* is the
    one report."""
    problems: list[str] = []
    cases: list[ET.Element] = []
    for report in reports if reports is not None else [source]:
        try:
            cases.extend(ET.parse(report).getroot().iter("testcase"))
        except ET.ParseError as exc:
            if reports is None:
                raise
            raise ET.ParseError(f"{report.name}: {exc}") from exc
    for directory in directories:
        prefix = _prefix(directory)
        # Under --junit-prefix pytest writes a file skipped at collection with
        # classname == the prefix itself (no trailing dot), so compare with the
        # dot appended.
        scoped = [c for c in cases if (_dotted(c) + ".").startswith(prefix)]
        if not scoped:
            problems.append(
                f"no test under {directory} is in {source}, so its zero-skip "
                "assertion would pass having checked nothing"
            )
            continue
        for case in scoped:
            skipped = case.find("skipped")
            if skipped is not None:
                reason = skipped.get("message") or (skipped.text or "").strip()
                problems.append(f"{_label(case)} was skipped: {reason}")
    return list(dict.fromkeys(problems))


def main(argv: list[str]) -> int:
    expected = None
    if argv[:1] == ["--reports"]:
        count, argv = "".join(argv[1:2]), argv[2:]
        # isascii: str.isdigit accepts characters int() refuses.
        if not (count.isascii() and count.isdigit() and int(count) > 0):
            print("--reports needs a number, 1 or more", file=sys.stderr)
            return 2
        expected = int(count)
    if len(argv) < 2:
        usage = __doc__.strip().splitlines()[2:4]
        print("\n".join(line.strip() for line in usage), file=sys.stderr)
        return 2
    report, directories = Path(argv[0]), argv[1:]
    reports = None
    if expected is not None:
        reports = sorted(p for p in report.rglob("*.xml") if p.is_file())
        if len(reports) != expected:
            names = ", ".join(str(p) for p in reports) or "none"
            print(
                f"::error::{len(reports)} JUnit report(s) under {report}, "
                f"not {expected}: {names}"
            )
            return 2
    try:
        problems = check(report, directories, reports)
    except (OSError, ET.ParseError) as exc:
        print(f"::error::cannot read JUnit report {report}: {exc}")
        return 2
    if problems:
        print(
            f"::error::{len(problems)} problem(s) under {', '.join(directories)}. "
            "These suites skip nothing on a full checkout; a skip here usually "
            "means a file they read was renamed or moved without updating the "
            "test that names it."
        )
        for problem in problems:
            print(f"  {problem}")
        return 1
    print(f"no skipped tests under {', '.join(directories)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
