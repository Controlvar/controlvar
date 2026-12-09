"""The secret scan's config holds two allowlist tables and nothing else.

Three CI scans load ``CONFIG``: Release Gate and Secret Detection read it from
the checkout, and ``core_build.sh``'s secrets step reads it over each
profile's tree. A key in it can switch rules off, or narrow what a rule
reports, while every one of those scans stays green. So the keys are listed
here, table by table, and a key that is not listed fails:

- top level: ``title``, ``extend``, ``allowlists``;
- ``extend``: ``useDefault = true``, so the default rules apply;
- table 1: ``description`` and ``stopwords``;
- table 2, the made-up values in test files: ``description``,
  ``targetRules = ["generic-api-key"]``, ``regexTarget = "secret"`` and
  ``regexes``, each of them ``^`` + one escaped literal + ``$``.

That leaves no place for a path entry, a disabled rule, a rule of the
repository's own or a pattern that matches more than one value.

The test reads only the file, so it runs in ``core_build.sh``'s copy, which has
no ``.git``. It does not run the scanner. ``test_each_tamper_is_refused``
applies each defect to the parsed file and requires the complaint that
defect must raise, so a check that stops firing fails here too.
"""

from __future__ import annotations

import copy
import re
import tomllib
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
CONFIG = REPO_ROOT / ".gitleaks.toml"

# `regression` as well as `unit`: a key outside the sets below changes what
# the scan reports, and none of the three scans that load the file notices.
pytestmark = [pytest.mark.unit, pytest.mark.regression]

TOP_KEYS = {"title", "extend", "allowlists"}
EXTEND = {"useDefault": True}
STOPWORD_KEYS = {"description", "stopwords"}
VALUE_KEYS = {"description", "targetRules", "regexTarget", "regexes"}
VALUE_RULES = ["generic-api-key"]

# `^`, then one or more characters that are either not a regex metacharacter
# or a metacharacter behind a backslash, then `$`. No whitespace, so no
# escape that names a class (`\s`, `\d`, `\w`) can pass as a literal either:
# only a metacharacter may follow a backslash.
_META = r"\\.+*?()|\[\]{}^$"
ONE_VALUE = re.compile(rf"\^(?:[^{_META}\s]|\\[{_META}])+\$")


def load() -> Dict[str, Any]:
    """The parsed config. A missing file raises: it is never a skip."""
    with CONFIG.open("rb") as handle:
        return tomllib.load(handle)


def path_keys(node: Any, where: str = "") -> List[str]:
    """Every ``path`` or ``paths`` key at any depth, as a dotted location."""
    found: List[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            here = f"{where}.{key}" if where else key
            if key in ("path", "paths"):
                found.append(here)
            found.extend(path_keys(value, here))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            found.extend(path_keys(value, f"{where}[{index}]"))
    return found


def problems(config: Dict[str, Any]) -> List[str]:
    """Everything in the parsed config that the contract above refuses."""
    out: List[str] = [f"path key: {where}" for where in path_keys(config)]

    if set(config) != TOP_KEYS:
        out.append(f"top-level keys are {sorted(config)}, not {sorted(TOP_KEYS)}")
    if config.get("extend") != EXTEND:
        out.append(f"[extend] is {config.get('extend')!r}, not {EXTEND!r}")

    tables = config.get("allowlists")
    if not isinstance(tables, list) or len(tables) != 2:
        out.append("[[allowlists]] is not exactly two tables")
        return out
    stopword_table, value_table = tables

    if set(stopword_table) != STOPWORD_KEYS:
        out.append(
            f"table 1 keys are {sorted(stopword_table)}, not {sorted(STOPWORD_KEYS)}"
        )

    if set(value_table) != VALUE_KEYS:
        out.append(f"table 2 keys are {sorted(value_table)}, not {sorted(VALUE_KEYS)}")
    if value_table.get("targetRules") != VALUE_RULES:
        out.append(
            f"table 2 targetRules is {value_table.get('targetRules')!r}, not {VALUE_RULES!r}"
        )
    if value_table.get("regexTarget") != "secret":
        out.append(
            f"table 2 regexTarget is {value_table.get('regexTarget')!r}, not 'secret'"
        )

    regexes = value_table.get("regexes")
    if not isinstance(regexes, list) or not regexes:
        out.append("table 2 regexes is not a non-empty list")
        return out
    for index, regex in enumerate(regexes):
        # The position, never the entry: a failure message is printed in a log.
        if not isinstance(regex, str) or not ONE_VALUE.fullmatch(regex):
            out.append(f"table 2 regexes[{index}] is not ^ + one escaped literal + $")
    if len(set(map(str, regexes))) != len(regexes):
        out.append("table 2 regexes lists a value twice")
    return out


def test_config_holds_only_the_listed_keys() -> None:
    assert problems(load()) == []


def _rule_paths(config: Dict[str, Any]) -> None:
    config["rules"] = [
        {"id": "generic-api-key", "allowlists": [{"paths": ["backend/tests/"]}]}
    ]


def _table_paths(config: Dict[str, Any]) -> None:
    config["allowlists"][0]["paths"] = ["backend/tests/"]


def _disabled_rules(config: Dict[str, Any]) -> None:
    config["extend"]["disabledRules"] = ["generic-api-key"]


def _no_defaults(config: Dict[str, Any]) -> None:
    config["extend"]["useDefault"] = False


def _unanchored(config: Dict[str, Any]) -> None:
    regexes = config["allowlists"][1]["regexes"]
    regexes[0] = regexes[0][1:-1]


def _half_anchored(config: Dict[str, Any]) -> None:
    regexes = config["allowlists"][1]["regexes"]
    regexes[0] = regexes[0][:-1]


def _no_target_rules(config: Dict[str, Any]) -> None:
    del config["allowlists"][1]["targetRules"]


def _other_target_rule(config: Dict[str, Any]) -> None:
    config["allowlists"][1]["targetRules"].append("aws-access-token")


def _match_target(config: Dict[str, Any]) -> None:
    config["allowlists"][1]["regexTarget"] = "line"


def _stopword_table_regexes(config: Dict[str, Any]) -> None:
    config["allowlists"][0]["regexes"] = ["^made-up-value$"]


def _own_rule(config: Dict[str, Any]) -> None:
    config["rules"] = [{"id": "own-rule", "regex": "made-up"}]


def _unescaped_dot(config: Dict[str, Any]) -> None:
    config["allowlists"][1]["regexes"].append("^made.up.value$")


def _character_class(config: Dict[str, Any]) -> None:
    config["allowlists"][1]["regexes"].append(r"^made\w+value$")


def _alternation(config: Dict[str, Any]) -> None:
    config["allowlists"][1]["regexes"].append("^made-up-value|$")


def _third_table(config: Dict[str, Any]) -> None:
    config["allowlists"].append({"description": "more", "stopwords": ["made-up"]})


def _legacy_table(config: Dict[str, Any]) -> None:
    config["allowlist"] = {"description": "more", "stopwords": ["made-up"]}


def _stopwords_in_value_table(config: Dict[str, Any]) -> None:
    config["allowlists"][1]["stopwords"] = ["made-up"]


# Each defect with the start of the complaint it must raise. The complaint is
# named so that a defect two checks refuse still proves each of them: the two
# `paths` defects must be found by `path_keys`, whatever the key sets say.
TAMPERS: List[Tuple[Callable[[Dict[str, Any]], None], str]] = [
    (_rule_paths, "path key: rules[0].allowlists[0].paths"),
    (_table_paths, "path key: allowlists[0].paths"),
    (_disabled_rules, "[extend] is "),
    (_no_defaults, "[extend] is "),
    (_unanchored, "table 2 regexes[0] is not "),
    (_half_anchored, "table 2 regexes[0] is not "),
    (_no_target_rules, "table 2 targetRules is "),
    (_other_target_rule, "table 2 targetRules is "),
    (_match_target, "table 2 regexTarget is "),
    (_stopword_table_regexes, "table 1 keys are "),
    (_own_rule, "top-level keys are "),
    (_unescaped_dot, "table 2 regexes["),
    (_character_class, "table 2 regexes["),
    (_alternation, "table 2 regexes["),
    (_third_table, "[[allowlists]] is not exactly two tables"),
    (_legacy_table, "top-level keys are "),
    (_stopwords_in_value_table, "table 2 keys are "),
]


@pytest.mark.parametrize(
    "tamper, complaint",
    TAMPERS,
    ids=[tamper.__name__.lstrip("_") for tamper, _ in TAMPERS],
)
def test_each_tamper_is_refused(
    tamper: Callable[[Dict[str, Any]], None], complaint: str
) -> None:
    config = copy.deepcopy(load())
    tamper(config)
    found = problems(config)
    assert any(problem.startswith(complaint) for problem in found), (
        complaint,
        len(found),
    )


def test_an_escaped_literal_passes() -> None:
    """The positive control for ``ONE_VALUE``: it does not refuse everything."""
    assert ONE_VALUE.fullmatch(r"^made-up_value\.with\+marks/and=signs$")
    assert not ONE_VALUE.fullmatch(r"^two values$")
    assert not ONE_VALUE.fullmatch("^$")
