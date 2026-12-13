"""
Convert another tool's flags into a Controlvar flag document (beta, #2216)::

    python -m backend.scripts.convert_flags <launchdarkly|unleash> \\
        --source <name> --production <file> [--staging <file>] \\
        [--development <file>] > controlvar-flags.json

Each file is one environment's data, named by the option of the Controlvar
environment it becomes; a file's name is never read for it:

* ``launchdarkly``: LaunchDarkly's SDK data (its ``latest-all`` answer,
  fetched with that environment's SDK key), converted by
  :mod:`backend.scripts.convert_launchdarkly`;
* ``unleash``: Unleash's client API answer (``/api/client/features``,
  fetched with that environment's backend token), converted by
  :mod:`backend.scripts.convert_unleash`.

``--source`` names where the files come from (the LaunchDarkly project's
key, or a name for the Unleash instance): converted segment ids are made
from it, so two sources never share one. An environment with no file is off
for every flag.

The document goes to stdout and the notes to stderr: the fixed warning first,
then what was not converted and what was converted with a difference (at most
100 lines; the document's ``conversion`` lists them all), then a count. The
files are read and nothing else: no network, no database.

Exit codes:

* 0 -- the document was written.
* 2 -- a file or an option cannot be read: missing, more than
  :data:`MAX_INPUT_BYTES` together, not JSON, a number that is not finite, a
  key twice in one object, nested deeper than :data:`MAX_DEPTH`, not the
  tool's shape (LaunchDarkly: no ``flags`` or no ``segments`` object;
  Unleash: no ``features`` list, a ``version`` other than 1 or 2, or
  ``segments`` that is not a list); or Controlvar's settings cannot be
  loaded.
* 3 -- the document would pass a bound of a flag document (1,000 flags, 200
  segments, 100,000 user ids, or :data:`MAX_REQUEST_BODY_SIZE` bytes, the
  most the API reads in a request body).
* 1 -- the converter failed (a defect): a fixed sentence, no traceback.

On 1, 2 and 3 nothing is written to stdout.

The order is caps before work: the files' sizes are read before the files,
each file is parsed with no more than the bytes left under the cap, its depth
is checked before anything walks it, and the counts of flags, segments and
user ids before any entry is converted.
"""

from __future__ import annotations

import json
import logging
import math
import os
import sys
from collections.abc import Mapping
from typing import Any, BinaryIO, Dict, List, Optional, Sequence, TextIO, Tuple

#: The most bytes read, across every file given. A crafted file costs about
#: 26 bytes of memory per byte parsed; this keeps a run under 1 GiB.
MAX_INPUT_BYTES = 16 * 1024 * 1024
#: The deepest a file may nest, objects and arrays together.
MAX_DEPTH = 64
#: The most bytes the API reads in a request body (``backend.app.main``), so
#: the most a document may be. Kept here, not imported: importing the API
#: writes a log line to stdout.
MAX_REQUEST_BODY_SIZE = 5 * 1024 * 1024
#: The most note lines written to stderr; the document lists every one.
MAX_NOTE_LINES = 100

#: The tools this command converts from.
TOOLS = ("launchdarkly", "unleash")
#: The options, and the environment each file becomes.
ENVIRONMENT_OPTIONS = {
    "--production": "production",
    "--staging": "staging",
    "--development": "development",
}
OPTIONS = ("--source", *ENVIRONMENT_OPTIONS)

USAGE = (
    "usage: python -m backend.scripts.convert_flags <launchdarkly|unleash> "
    "--source <name> --production <file> [--staging <file>] [--development <file>]"
)
SOURCE_RULE = (
    "--source names where the files come from: 1 to 100 letters, digits, dots, "
    "hyphens and underscores."
)
# The sentences of exit 2 and 1. They repeat no input.
NOT_READABLE = "The {option} file cannot be read."
TOO_LARGE = (
    "The files are more than {limit:,} bytes together; the converter reads at "
    "most {limit:,}."
)
NOT_JSON = "The {option} file is not JSON."
NOT_FINITE = "The {option} file holds a number that is not finite."
TWICE = "The {option} file has the same key twice in one object."
TOO_DEEP = "The {option} file nests deeper than {limit} levels."
NOT_SDK_DATA = (
    "The {option} file is not LaunchDarkly's SDK data: it has no flags object or "
    "no segments object."
)
NOT_CLIENT_API = (
    "The {option} file is not an answer of Unleash's client API "
    "(/api/client/features): it has no features list, a version other than 1 or "
    "2, or segments that are not a list."
)
NO_SETTINGS = (
    "Controlvar's settings could not be loaded. Run the converter with "
    "ENVIRONMENT=development: it reads no database and calls nothing."
)
TOO_BIG_DOCUMENT = (
    "The document would be {size:,} bytes; the API reads at most {limit:,} bytes "
    "in a request body. Convert fewer flags, or fewer user ids, at a time."
)
FAILED = "The converter failed; nothing was written."

# For a test: how files are opened, and how their sizes are read.
_open = open
_stat = os.stat


class Stop(Exception):
    """The run ends with *code* and the sentence *message* on stderr."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class _NotFinite(ValueError):
    pass


class _Twice(ValueError):
    pass


def _refuse_constant(name: str) -> Any:
    raise _NotFinite(name)


def _finite(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise _NotFinite(text)
    return value


def _one_of_each(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    found = dict(pairs)
    if len(found) != len(pairs):
        # LaunchDarkly's reader keeps the last; this one keeps neither.
        raise _Twice()
    return found


def parse(data: bytes, option: str) -> Any:
    """*data* as JSON: no ``NaN`` or ``Infinity``, no number too large for a
    float, no key twice in one object, nested at most :data:`MAX_DEPTH`
    levels. Raises :class:`Stop` with exit 2."""
    try:
        value = json.loads(
            data,
            parse_constant=_refuse_constant,
            parse_float=_finite,
            object_pairs_hook=_one_of_each,
        )
    except _NotFinite:
        raise Stop(2, NOT_FINITE.format(option=option)) from None
    except _Twice:
        raise Stop(2, TWICE.format(option=option)) from None
    except RecursionError:
        raise Stop(2, TOO_DEEP.format(option=option, limit=MAX_DEPTH)) from None
    except ValueError:
        # Not JSON, not UTF-8, or an integer of more digits than Python reads.
        raise Stop(2, NOT_JSON.format(option=option)) from None
    if _deeper_than(value, MAX_DEPTH):
        raise Stop(2, TOO_DEEP.format(option=option, limit=MAX_DEPTH))
    return value


def _deeper_than(value: Any, limit: int) -> bool:
    """Whether *value* nests more than *limit* levels. Iterative."""
    stack = [(value, 1)]
    while stack:
        item, depth = stack.pop()
        if isinstance(item, dict):
            if depth > limit:
                return True
            stack.extend((inner, depth + 1) for inner in item.values())
        elif isinstance(item, list):
            if depth > limit:
                return True
            stack.extend((inner, depth + 1) for inner in item)
    return False


def parse_arguments(argv: Sequence[str]) -> Tuple[str, str, Dict[str, str]]:
    """The tool, ``--source`` and the file of each environment given.
    Raises :class:`Stop` with exit 2."""
    if not argv or argv[0] not in TOOLS:
        raise Stop(2, USAGE)
    tool = argv[0]
    given: Dict[str, str] = {}
    rest = list(argv[1:])
    while rest:
        option = rest.pop(0)
        if option not in OPTIONS or option in given or not rest:
            raise Stop(2, USAGE)
        given[option] = rest.pop(0)
    source = given.pop("--source", None)
    if source is None or "--production" not in given:
        raise Stop(2, USAGE)
    # A LaunchDarkly project key, or a name for an Unleash instance.
    if not (
        0 < len(source) <= 100
        and source.isascii()
        and all(c.isalnum() or c in "._-" for c in source)
    ):
        raise Stop(2, SOURCE_RULE)
    files = {ENVIRONMENT_OPTIONS[option]: path for option, path in given.items()}
    return tool, source, files


def _option(environment: str) -> str:
    return f"--{environment}"


def read_files(files: Mapping[str, str]) -> Dict[str, bytes]:
    """Each file's bytes. Their sizes are read first; past
    :data:`MAX_INPUT_BYTES` together, nothing is read. A file is read with no
    more than the bytes left under the cap, plus one to see it is over.
    Raises :class:`Stop` with exit 2."""
    total = 0
    for environment, path in files.items():
        try:
            total += _stat(path).st_size
        except OSError:
            raise Stop(2, NOT_READABLE.format(option=_option(environment))) from None
    if total > MAX_INPUT_BYTES:
        raise Stop(2, TOO_LARGE.format(limit=MAX_INPUT_BYTES))
    read: Dict[str, bytes] = {}
    left = MAX_INPUT_BYTES
    for environment, path in files.items():
        try:
            with _open(path, "rb") as handle:
                data = handle.read(left + 1)
        except OSError:
            raise Stop(2, NOT_READABLE.format(option=_option(environment))) from None
        if len(data) > left:
            raise Stop(2, TOO_LARGE.format(limit=MAX_INPUT_BYTES))
        left -= len(data)
        read[environment] = data
    return read


def sdk_data(value: Any, option: str) -> Dict[str, Any]:
    """LaunchDarkly's SDK data: a ``flags`` and a ``segments`` object."""
    if not (
        isinstance(value, dict)
        and isinstance(value.get("flags"), dict)
        and isinstance(value.get("segments"), dict)
    ):
        raise Stop(2, NOT_SDK_DATA.format(option=option))
    return value


def client_api(value: Any, option: str) -> Dict[str, Any]:
    """Unleash's client API answer: a ``features`` list, ``version`` 1 or 2,
    and ``segments``, when given, a list."""
    version = value.get("version") if isinstance(value, dict) else None
    if not (
        isinstance(value, dict)
        and isinstance(value.get("features"), list)
        and type(version) is int
        and version in (1, 2)
        and isinstance(value.get("segments", []), (list, type(None)))
    ):
        raise Stop(2, NOT_CLIENT_API.format(option=option))
    return value


#: Each tool's check of a parsed file.
SHAPES = {"launchdarkly": sdk_data, "unleash": client_api}


def _line(text: str) -> str:
    """*text* with every character outside printable ASCII escaped."""
    return "".join(
        c if 0x20 <= ord(c) < 0x7F else c.encode("unicode_escape").decode("ascii")
        for c in text
    )


def _load(tool: str):
    """The tool's converter and the release, imported only now: they load
    Controlvar's settings. Their log lines are not this command's output."""
    logging.getLogger().addHandler(logging.NullHandler())
    try:
        from backend.app.core.config import settings
        from backend.app.services.flag_document import serialise_document

        if tool == "unleash":
            from backend.scripts import convert_unleash as converter
        else:
            from backend.scripts import convert_launchdarkly as converter
    except Exception:
        raise Stop(2, NO_SETTINGS) from None
    return converter, serialise_document, settings.VERSION


def run(argv: Sequence[str], stdout: BinaryIO, stderr: TextIO) -> int:
    """The command: the document on *stdout*, the notes on *stderr*."""
    tool, source, paths = parse_arguments(argv)
    raw = read_files(paths)
    shape = SHAPES[tool]
    files = {
        environment: shape(parse(data, _option(environment)), _option(environment))
        for environment, data in raw.items()
    }
    del raw
    converter, serialise_document, version = _load(tool)
    over = converter.check_bounds(files)
    if over is not None:
        raise Stop(3, over)
    try:
        conversion = converter.convert(files, source, version)
    except converter.Bounded as bounded:
        raise Stop(3, str(bounded)) from None
    body = serialise_document(conversion.document)
    if len(body) > MAX_REQUEST_BODY_SIZE:
        raise Stop(
            3, TOO_BIG_DOCUMENT.format(size=len(body), limit=MAX_REQUEST_BODY_SIZE)
        )

    stdout.write(body)
    stdout.flush()
    lines = [converter.FIXED_WARNING]
    if conversion.every_flag_field is not None:
        lines.append(
            converter.EVERY_FLAG_HAS_FIELD.format(named=conversion.every_flag_field)
        )
    notes = [note for note in conversion.notes if note.text != converter.FIXED_WARNING]
    for note in notes[:MAX_NOTE_LINES]:
        lines.append(_note_line(note))
    if len(notes) > MAX_NOTE_LINES:
        lines.append(
            f"... and {len(notes) - MAX_NOTE_LINES:,} more; the document's "
            "conversion lists every one."
        )
    lines.append(_summary(conversion))
    stderr.write("".join(_line(line) + "\n" for line in lines))
    stderr.flush()
    return 0


def _note_line(note: Any) -> str:
    if note.kind == "document":
        return note.text
    item = "Flag" if note.kind == "flag" else "Segment"
    if note.refused:
        return f'{item} "{note.key}" is not converted. {note.text}'
    return f'{item} "{note.key}": {note.text}'


def _summary(conversion: Any) -> str:
    """The last line. A tool whose data has no deleted items (Unleash)
    gives ``deleted`` as ``None``, and the line does not mention them."""
    document = conversion.document
    not_converted = len(document["conversion"]["not_converted"])
    warned = len(document["conversion"]["warnings"]) - 1
    line = (
        f"Converted {len(document['flags']):,} flags and "
        f"{len(document['segments']):,} segments; {not_converted:,} items not "
        f"converted, {warned:,} warnings"
    )
    if conversion.deleted is None:
        return line + "."
    deleted = sum(conversion.deleted.values())
    return f"{line}; {deleted:,} deleted items skipped."


def main(
    argv: Optional[Sequence[str]] = None,
    stdout: Optional[BinaryIO] = None,
    stderr: Optional[TextIO] = None,
) -> int:
    """Run the command; its exit code. Never a traceback."""
    stdout = sys.stdout.buffer if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr
    try:
        return run(sys.argv[1:] if argv is None else argv, stdout, stderr)
    except Stop as stop:
        stderr.write(_line(stop.message) + "\n")
        return stop.code
    except (RecursionError, MemoryError):
        stderr.write("A file is too deep or too large to convert.\n")
        return 2
    except Exception:
        stderr.write(FAILED + "\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())
