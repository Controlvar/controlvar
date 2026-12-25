"""The candidate lint: what a candidate test may say, checked before the gate runs it.

A candidate is one Playwright test, written to decide one oracle through the
helpers in frontend/tests/e2e/oracles/oracle.ts (``checkApiState`` and its
siblings), signed in through the persona fixture. The lint refuses it with
one line for each thing it finds, ``LINT: <what> refused``:

* a file name that is not ``<name>.candidate.ts``, or that any project of the
  default Playwright config (frontend/playwright.config.ts) would collect;
  each project's ``testMatch`` is read from that file and matched against the
  file's name and its absolute path (Playwright matches the path), and while
  any project there cannot be read (see ``default_projects``) every candidate
  is refused;
* an import of anything but ``@personas/fixture`` (``test``, ``expect``),
  ``@personas/oracles`` (the ``check*`` helpers, the ``ApiRequest`` type) and
  ``@playwright/test`` (``expect`` and types);
* a way around the helpers or the gate: ``require``, a dynamic ``import(``,
  ``process``, ``fs``, ``child_process``, ``eval``, ``Function(``,
  ``globalThis``, ``page.route`` and its siblings, ``waitForTimeout`` and the
  other timers, ``.skip``/``.fixme``/``test.fail`` and every ``test.*`` but
  ``test.step``, ``force: true``, a CSS or XPath locator (``.locator(``,
  ``$(``, ``page.click(<selector>)`` and the like: a candidate finds an
  element by role, text, label or test id), ``try``/``catch``/``finally``,
  ``throw``, ``OracleError``, ``StackError`` and ``export``;
* an absolute URL: ``http:``, ``https:``, ``ws:``, ``wss:``, ``localhost``,
  ``127.0.0.1``, ``[::1]``, ``0.0.0.0`` or a ``//host`` string. A candidate is
  meant to address only the stack it is given, by relative paths.

The lint is review honesty, not a boundary: it keeps candidates in the shape
a reviewer expects to read, and a REPRODUCED verdict is evidence for that
review, not a substitute for it. Comments are not exempt; a candidate has no
need of these words.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent.parent
DEFAULT_CONFIG = ROOT / "frontend" / "playwright.config.ts"

#: A candidate is small; a bigger file is refused before any pattern runs.
MAX_BYTES = 64 * 1024
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,60}\.candidate\.ts")

ALLOWED = {
    "@personas/fixture": frozenset({"test", "expect"}),
    "@personas/oracles": frozenset(
        {
            "checkApiState",
            "checkApiRefused",
            "checkCountDelta",
            "checkTextExact",
            "checkUiMatchesApi",
            "ApiRequest",
        }
    ),
    "@playwright/test": frozenset({"expect"}),
}

#: (shown as, pattern): each pattern that matches refuses the candidate.
FORBIDDEN = [
    ("require", re.compile(r"\brequire\s*\(")),
    ("import()", re.compile(r"\bimport\s*\(")),
    ("process", re.compile(r"\bprocess\s*(?:\.\s*[A-Za-z_$]|\[)")),
    ("fs", re.compile(r"\bfs\b")),
    ("child_process", re.compile(r"\bchild_process\b")),
    ("eval", re.compile(r"\beval\s*\(")),
    ("Function", re.compile(r"\bFunction\s*\(|\bnew\s+Function\b")),
    ("globalThis", re.compile(r"\bglobalThis\b|\bglobal\s*(?:\.\s*[A-Za-z_$]|\[)")),
    (
        "page.route",
        re.compile(r"\b(?:route|routeFromHAR|routeWebSocket|unroute|unrouteAll)\s*\("),
    ),
    ("waitForTimeout", re.compile(r"\bwaitForTimeout\b")),
    ("timers", re.compile(r"\b(?:setTimeout|setInterval|setImmediate)\b")),
    (
        ".skip/.fixme/test.fail",
        re.compile(r"\.\s*(?:skip|fixme)\b|\btest\s*\.\s*fail\b"),
    ),
    ("test.<modifier>", re.compile(r"\btest\s*\.\s*(?!step\b)[A-Za-z_$]\w*")),
    ("force: true", re.compile(r"\bforce\s*:\s*true\b")),
    (
        "CSS/XPath locator",
        re.compile(
            r"\.\s*(?:locator|\$|\$\$|\$eval|\$\$eval|waitForSelector)\s*\("
            r"|\b(?:xpath|css)\s*="
            r"|\bpage\s*\.\s*(?:click|dblclick|fill|type|press|check|uncheck|setChecked"
            r"|hover|tap|focus|selectOption|setInputFiles|dragAndDrop|dispatchEvent"
            r"|textContent|innerText|innerHTML|getAttribute|inputValue|isVisible"
            r"|isHidden|isEnabled|isDisabled|isEditable|isChecked)\s*\("
        ),
    ),
    ("try", re.compile(r"\btry\s*\{")),
    ("catch", re.compile(r"\bcatch\s*[({]|\.\s*catch\b")),
    ("finally", re.compile(r"\bfinally\s*\{")),
    ("throw", re.compile(r"\bthrow\b")),
    ("OracleError", re.compile(r"\bOracleError\b")),
    ("StackError", re.compile(r"\bStackError\b")),
    ("export", re.compile(r"^[ \t]*export\b", re.M)),
    (
        "page set-up",
        re.compile(
            r"\b(?:addInitScript|exposeFunction|exposeBinding|setExtraHTTPHeaders"
            r"|newContext|storageState|setDefaultTimeout|setDefaultNavigationTimeout)\b"
        ),
    ),
    (
        "oracle log",
        re.compile(
            r"\b(?:writeLogLine|ORACLE_LOG|PERSONAS_ORACLE_LOG)\b|\bdecide\s*\("
        ),
    ),
]

ABSOLUTE_URL = re.compile(
    r"(?i)\b(?:https?|wss?):|\blocalhost\b|127\.0\.0\.1|\[::1\]|0\.0\.0\.0|[\"'`]\s*//"
)

_IMPORT = re.compile(
    r"^[ \t]*import\b(?P<rest>[^;]{0,600}?)\bfrom[ \t]*[\"'](?P<spec>[^\"'\n]{1,200})[\"'][ \t]*;?",
    re.M,
)
_BARE_IMPORT = re.compile(r"^[ \t]*import[ \t]*[\"']", re.M)
_ANY_IMPORT = re.compile(r"^[ \t]*import\b(?![ \t]*\()", re.M)
#: The default config is read, never run. Its ``projects`` array may hold
#: object literals and ``...(FLAG ? [<objects>] : [])`` spreads, nothing else;
#: each object names itself with one string literal and says what it collects
#: with one regular-expression literal, and spreads nothing into itself.
#: Anything else (a glob, an array or a function for ``testMatch``, no
#: ``testMatch``, the word ``testMatch`` twice in any spelling, an escape
#: sequence, a getter or setter, a spread inside a project, a variable, an
#: unbalanced bracket, a ``testMatch`` that names a directory) makes the
#: config unreadable, and every candidate is refused.
MAX_CONFIG_BYTES = 256 * 1024
_COMMENT_LINE = re.compile(r"^[ \t]*//[^\n]{0,1000}$", re.M)
_PROJECTS = re.compile(r"\bprojects\s*:\s*\[")
_SPREADS = re.compile(r"(?:\.\.\.\([A-Za-z_$][\w$]{0,60}\?\[\]:\[\]\))*")
_ANY_NAME = re.compile(r"\bname\s*:")
_NAME = re.compile(
    r"\bname\s*:\s*(?P<q>[\"'])(?P<name>[A-Za-z0-9_-]{1,60})(?P=q)\s*(?:,|$)"
)
#: A getter or setter can stand in for a key the lint reads.
_ACCESSOR = re.compile(r"\b(?:get|set)\b")
_TEST_MATCH = re.compile(r"\btestMatch\s*:\s*/(?P<re>(?:\\/|[^/\n]){1,200})/\s*(?:,|$)")
#: A path separator in a pattern, escaped or spelled as a code point.
_SEPARATOR = re.compile(r"\\/|\\x2f|\\u002f|\\u\{2f\}", re.I)


def _closing(text: str, start: int, opening: str, closing: str) -> int | None:
    """The index of the bracket that closes the one at ``start``, or None."""
    depth = 0
    for index in range(start, len(text)):
        if text[index] == opening:
            depth += 1
        elif text[index] == closing:
            depth -= 1
            if depth == 0:
                return index
    return None


def _objects(text: str) -> tuple[list[str], str] | None:
    """The outermost ``{...}`` blocks of ``text``, and what is left around them."""
    blocks, rest, index = [], [], 0
    while index < len(text):
        if text[index] == "}":
            return None
        if text[index] != "{":
            rest.append(text[index])
            index += 1
            continue
        end = _closing(text, index, "{", "}")
        if end is None:
            return None
        blocks.append(text[index + 1 : end])
        index = end + 1
    return blocks, "".join(rest)


def default_projects(config_text: str) -> list[tuple[str, re.Pattern[str]]] | None:
    """(name, testMatch) of every project the default config declares; None
    when any part of its ``projects`` array cannot be read."""
    if len(config_text.encode("utf-8")) > MAX_CONFIG_BYTES:
        return None
    text = _COMMENT_LINE.sub("", config_text)
    starts = list(_PROJECTS.finditer(text))
    if len(starts) != 1:
        return None
    opening = starts[0].end() - 1
    end = _closing(text, opening, "[", "]")
    if end is None:
        return None
    found = _objects(text[opening + 1 : end])
    if found is None:
        return None
    blocks, glue = found
    if not _SPREADS.fullmatch(re.sub(r"[\s,]+", "", glue)):
        return None
    projects = []
    for block in blocks:
        inner = _objects(block)
        if inner is None:
            return None
        own = inner[1]
        if "..." in own or "\\u" in own or _ACCESSOR.search(own):
            return None
        name, match = _NAME.search(own), _TEST_MATCH.search(own)
        # Every spelling of the key counts ("testMatch", ['testMatch'], a
        # getter): Playwright takes the last, the lint reads the first.
        if len(_ANY_NAME.findall(own)) != 1 or own.count("testMatch") != 1:
            return None
        if name is None or match is None or _SEPARATOR.search(match.group("re")):
            return None
        try:
            projects.append((name.group("name"), re.compile(match.group("re"))))
        except re.error:
            return None
    return projects or None


def _imported_names(rest: str) -> list[tuple[str, bool]] | None:
    """The names an import binds, each with whether it is a type; None for a
    default or namespace import."""
    rest = rest.strip()
    whole_type = False
    if rest.startswith(("type ", "type{")):
        whole_type, rest = True, rest[4:].strip()
    if not (rest.startswith("{") and rest.endswith("}")):
        return None
    names = []
    for part in rest[1:-1].split(","):
        part = part.strip()
        if not part:
            continue
        is_type = whole_type
        if part.startswith("type "):
            is_type, part = True, part[5:].strip()
        names.append((part.split(" as ")[0].strip(), is_type))
    return names


def refusals(
    name: str, text: str, config_text: str, path: str | None = None
) -> list[str]:
    """Every reason to refuse the candidate ``name`` with source ``text``; with
    ``path``, its absolute path is matched too, as Playwright matches it."""
    found: list[str] = []
    projects = default_projects(config_text)
    if projects is None:
        return [
            "LINT: the default config's projects could not be read; candidate refused"
        ]
    collected = [
        p
        for p, pattern in projects
        if pattern.search(name) or (path is not None and pattern.search(path))
    ]
    if collected:
        found.append(
            f"LINT: name refused: {name} matches the default config's {', '.join(collected)}"
        )
    elif not NAME.fullmatch(name):
        found.append(f"LINT: name refused: {name} is not <name>.candidate.ts")
    if len(text.encode("utf-8")) > MAX_BYTES:
        return [*found, f"LINT: size refused: over {MAX_BYTES} bytes"]

    if _BARE_IMPORT.search(text):
        found.append("LINT: import of a module for its side effects refused")
    statements = list(_IMPORT.finditer(text))
    if len(statements) != len(_ANY_IMPORT.findall(text)):
        found.append("LINT: an import the lint cannot read refused")
    for statement in statements:
        spec = statement.group("spec")
        if spec not in ALLOWED:
            found.append(f"LINT: import {spec} refused")
            continue
        names = _imported_names(statement.group("rest"))
        if names is None:
            found.append(f"LINT: default or namespace import of {spec} refused")
            continue
        for imported, is_type in names:
            if not is_type and imported not in ALLOWED[spec]:
                found.append(f"LINT: import {imported} from {spec} refused")

    for shown, pattern in FORBIDDEN:
        if pattern.search(text):
            found.append(f"LINT: {shown} refused")
    if ABSOLUTE_URL.search(text):
        found.append("LINT: absolute URL refused")
    return found


def lint_file(path: Path, config: Path = DEFAULT_CONFIG) -> list[str]:
    return refusals(
        path.name,
        path.read_text(encoding="utf-8", errors="replace"),
        config.read_text(encoding="utf-8"),
        str(path.resolve()),
    )


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        sys.stderr.write("usage: candidate_lint.py <candidate file>\n")
        return 2
    found = lint_file(Path(argv[0]))
    for line in found:
        sys.stdout.write(line + "\n")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
