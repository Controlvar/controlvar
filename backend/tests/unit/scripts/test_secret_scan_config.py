"""The secret scan's config holds two tables of exact values and nothing else.

Three CI scans load ``CONFIG``: Release Gate and Secret Detection read it from
the checkout, and ``core_build.sh``'s secrets step reads it over each
profile's tree. A key in it can switch rules off, or narrow what a rule
reports, while every one of those scans stays green. So the keys are listed
here, table by table, and a key that is not listed fails:

- top level: ``title``, ``extend``, ``allowlists``;
- ``extend``: ``useDefault = true``, so the default rules apply;
- ``allowlists``: exactly two tables, each with ``description``,
  ``targetRules``, ``regexTarget = "secret"`` and ``regexes``;
- ``targetRules``: one rule per table, and between them the two tables name
  ``generic-api-key`` and ``curl-auth-header`` once each;
- ``regexes``: each entry is ``^`` + one escaped literal + ``$``, and no entry
  appears twice, in one table or across the two;
- no ``stopwords``, ``path`` or ``paths`` key at any depth, in any case. The
  scanner reads a key whatever its case, so ``Stopwords`` counts as well.

That leaves no place for an entry that matches part of a value, an entry that
counts for a rule other than its table's, a path entry, a disabled rule or a
rule of the repository's own.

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
from typing import Any, Callable, Dict, List

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
CONFIG = REPO_ROOT / ".gitleaks.toml"

# `regression` as well as `unit`: a key outside the sets below changes what
# the scan reports, and none of the three scans that load the file notices.
pytestmark = [pytest.mark.unit, pytest.mark.regression]

TOP_KEYS = {"title", "extend", "allowlists"}
EXTEND = {"useDefault": True}
TABLE_KEYS = {"description", "targetRules", "regexTarget", "regexes"}
RULES = ["curl-auth-header", "generic-api-key"]
BANNED_KEYS = {"stopwords", "path", "paths"}

# `^`, then one or more characters that are either not a regex metacharacter
# or a metacharacter behind a backslash, then `$`. No whitespace, so no
# escape that names a class (`\s`, `\d`, `\w`) can pass as a literal either:
# only a metacharacter may follow a backslash. A flag group such as `(?i)`
# holds two metacharacters, so it fails as well.
_META = r"\\.+*?()|\[\]{}^$"
ONE_VALUE = re.compile(rf"\^(?:[^{_META}\s]|\\[{_META}])+\$")


def load() -> Dict[str, Any]:
    """The parsed config. A missing file raises: it is never a skip."""
    with CONFIG.open("rb") as handle:
        return tomllib.load(handle)


def banned_keys(node: Any, where: str = "") -> List[str]:
    """Every key in ``BANNED_KEYS``, in any case and at any depth, by location."""
    found: List[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            here = f"{where}.{key}" if where else str(key)
            if str(key).lower() in BANNED_KEYS:
                found.append(here)
            found.extend(banned_keys(value, here))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            found.extend(banned_keys(value, f"{where}[{index}]"))
    return found


def problems(config: Dict[str, Any]) -> List[str]:
    """Everything in the parsed config that the contract above refuses.

    A complaint names a position, never an entry: it is printed in a log.
    """
    out: List[str] = [f"banned key: {where}" for where in banned_keys(config)]

    if set(config) != TOP_KEYS:
        out.append(f"top-level keys are {sorted(config)}, not {sorted(TOP_KEYS)}")
    if config.get("extend") != EXTEND:
        out.append(f"[extend] is {config.get('extend')!r}, not {EXTEND!r}")

    tables = config.get("allowlists")
    if (
        not isinstance(tables, list)
        or len(tables) != 2
        or not all(isinstance(table, dict) for table in tables)
    ):
        out.append("[[allowlists]] is not exactly two tables")
        return out

    named: List[str] = []
    seen: Dict[str, str] = {}
    for number, table in enumerate(tables, start=1):
        if set(table) != TABLE_KEYS:
            out.append(
                f"table {number} keys are {sorted(table)}, not {sorted(TABLE_KEYS)}"
            )

        rules = table.get("targetRules")
        if (
            not isinstance(rules, list)
            or len(rules) != 1
            or not isinstance(rules[0], str)
            or rules[0] not in RULES
        ):
            out.append(
                f"table {number} targetRules is {rules!r}, not one of {RULES!r} alone"
            )
        else:
            named.append(rules[0])

        if table.get("regexTarget") != "secret":
            out.append(
                f"table {number} regexTarget is {table.get('regexTarget')!r}, not 'secret'"
            )

        regexes = table.get("regexes")
        if not isinstance(regexes, list) or not regexes:
            out.append(f"table {number} regexes is not a non-empty list")
            continue
        for index, regex in enumerate(regexes):
            here = f"table {number} regexes[{index}]"
            if not isinstance(regex, str) or not ONE_VALUE.fullmatch(regex):
                out.append(f"{here} is not ^ + one escaped literal + $")
                continue
            if regex in seen:
                out.append(f"a value is listed twice: {seen[regex]} and {here}")
            else:
                seen[regex] = here

    if sorted(named) != RULES:
        out.append(f"the tables name {named!r}, not each of {RULES!r} once")
    return out


def test_config_holds_only_the_listed_keys() -> None:
    found = problems(load())
    assert not found, "\n" + "\n".join(found)


Tamper = Callable[[Dict[str, Any]], str]


def _index(config: Dict[str, Any], rule: str) -> int:
    """The position in ``allowlists`` of the table that names ``rule``."""
    for index, table in enumerate(config["allowlists"]):
        if table["targetRules"] == [rule]:
            return index
    raise AssertionError(f"no table names {rule}")


def _generic(config: Dict[str, Any]) -> int:
    return _index(config, "generic-api-key")


def _curl(config: Dict[str, Any]) -> int:
    return _index(config, "curl-auth-header")


# Each defect changes the parsed config and returns the start of the complaint
# it must raise. The complaint is named so that a defect two checks refuse
# still proves the one it is here for: a `Stopwords` key must be found by
# `banned_keys`, whatever the key sets say.


def _stopwords_table_added(config: Dict[str, Any]) -> str:
    config["allowlists"].append({"description": "more", "stopwords": ["made-up"]})
    return "banned key: allowlists[2].stopwords"


def _stopwords_table_for_the_curl_table(config: Dict[str, Any]) -> str:
    index = _curl(config)
    config["allowlists"][index] = {"description": "more", "stopwords": ["made-up"]}
    return f"banned key: allowlists[{index}].stopwords"


def _stopwords_in_a_table(config: Dict[str, Any]) -> str:
    index = _generic(config)
    config["allowlists"][index]["stopwords"] = ["made-up"]
    return f"banned key: allowlists[{index}].stopwords"


def _stopwords_in_a_rule(config: Dict[str, Any]) -> str:
    config["rules"] = [
        {"id": "generic-api-key", "allowlists": [{"stopwords": ["made-up"]}]}
    ]
    return "banned key: rules[0].allowlists[0].stopwords"


def _capital_stopwords(config: Dict[str, Any]) -> str:
    index = _generic(config)
    config["allowlists"][index]["Stopwords"] = ["made-up"]
    return f"banned key: allowlists[{index}].Stopwords"


def _capital_paths(config: Dict[str, Any]) -> str:
    index = _curl(config)
    config["allowlists"][index]["Paths"] = ["backend/tests/"]
    return f"banned key: allowlists[{index}].Paths"


def _paths_in_a_table(config: Dict[str, Any]) -> str:
    index = _generic(config)
    config["allowlists"][index]["paths"] = ["backend/tests/"]
    return f"banned key: allowlists[{index}].paths"


def _paths_in_a_rule(config: Dict[str, Any]) -> str:
    config["rules"] = [
        {"id": "generic-api-key", "allowlists": [{"paths": ["backend/tests/"]}]}
    ]
    return "banned key: rules[0].allowlists[0].paths"


def _path_in_a_rule(config: Dict[str, Any]) -> str:
    config["rules"] = [{"id": "own-rule", "regex": "made-up", "path": "backend/"}]
    return "banned key: rules[0].path"


def _own_rule(config: Dict[str, Any]) -> str:
    config["rules"] = [{"id": "own-rule", "regex": "made-up"}]
    return "top-level keys are "


def _legacy_table(config: Dict[str, Any]) -> str:
    config["allowlist"] = {"description": "more", "regexes": ["^made-up-value$"]}
    return "top-level keys are "


def _disabled_rules(config: Dict[str, Any]) -> str:
    config["extend"]["disabledRules"] = ["aws-access-token"]
    return "[extend] is "


def _no_defaults(config: Dict[str, Any]) -> str:
    config["extend"]["useDefault"] = False
    return "[extend] is "


def _table_dropped(config: Dict[str, Any]) -> str:
    del config["allowlists"][_curl(config)]
    return "[[allowlists]] is not exactly two tables"


def _third_table(config: Dict[str, Any]) -> str:
    table = copy.deepcopy(config["allowlists"][_curl(config)])
    table["regexes"] = ["^made-up-value$"]
    config["allowlists"].append(table)
    return "[[allowlists]] is not exactly two tables"


def _extra_key_in_a_table(config: Dict[str, Any]) -> str:
    index = _curl(config)
    config["allowlists"][index]["condition"] = "AND"
    return f"table {index + 1} keys are "


def _two_rules_in_one_table(config: Dict[str, Any]) -> str:
    index = _generic(config)
    config["allowlists"][index]["targetRules"].append("curl-auth-header")
    return f"table {index + 1} targetRules is "


def _another_rule(config: Dict[str, Any]) -> str:
    index = _curl(config)
    config["allowlists"][index]["targetRules"] = ["jwt"]
    return f"table {index + 1} targetRules is "


def _no_target_rules(config: Dict[str, Any]) -> str:
    index = _generic(config)
    del config["allowlists"][index]["targetRules"]
    return f"table {index + 1} targetRules is "


def _same_rule_in_both(config: Dict[str, Any]) -> str:
    config["allowlists"][_curl(config)]["targetRules"] = ["generic-api-key"]
    return "the tables name "


def _match_target(config: Dict[str, Any]) -> str:
    index = _generic(config)
    config["allowlists"][index]["regexTarget"] = "match"
    return f"table {index + 1} regexTarget is "


def _no_regex_target(config: Dict[str, Any]) -> str:
    index = _curl(config)
    del config["allowlists"][index]["regexTarget"]
    return f"table {index + 1} regexTarget is "


def _no_entries(config: Dict[str, Any]) -> str:
    index = _curl(config)
    config["allowlists"][index]["regexes"] = []
    return f"table {index + 1} regexes is not a non-empty list"


def _unanchored(config: Dict[str, Any]) -> str:
    index = _generic(config)
    regexes = config["allowlists"][index]["regexes"]
    regexes[0] = regexes[0][1:-1]
    return f"table {index + 1} regexes[0] is not "


def _prefix_only(config: Dict[str, Any]) -> str:
    index = _curl(config)
    regexes = config["allowlists"][index]["regexes"]
    regexes[0] = regexes[0][:-1]
    return f"table {index + 1} regexes[0] is not "


def _any_case(config: Dict[str, Any]) -> str:
    index = _generic(config)
    regexes = config["allowlists"][index]["regexes"]
    regexes[0] = "(?i)" + regexes[0]
    return f"table {index + 1} regexes[0] is not "


def _unescaped_dot(config: Dict[str, Any]) -> str:
    index = _generic(config)
    regexes = config["allowlists"][index]["regexes"]
    regexes.append("^made.up.value$")
    return f"table {index + 1} regexes[{len(regexes) - 1}] is not "


def _character_class(config: Dict[str, Any]) -> str:
    index = _curl(config)
    regexes = config["allowlists"][index]["regexes"]
    regexes.append(r"^made\w+value$")
    return f"table {index + 1} regexes[{len(regexes) - 1}] is not "


def _alternation(config: Dict[str, Any]) -> str:
    index = _generic(config)
    regexes = config["allowlists"][index]["regexes"]
    regexes.append("^made-up-value|$")
    return f"table {index + 1} regexes[{len(regexes) - 1}] is not "


def _value_twice_in_one_table(config: Dict[str, Any]) -> str:
    regexes = config["allowlists"][_generic(config)]["regexes"]
    regexes.append(regexes[0])
    return "a value is listed twice: "


def _value_in_both_tables(config: Dict[str, Any]) -> str:
    tables = config["allowlists"]
    tables[_curl(config)]["regexes"].append(tables[_generic(config)]["regexes"][0])
    return "a value is listed twice: "


TAMPERS: List[Tamper] = [
    _stopwords_table_added,
    _stopwords_table_for_the_curl_table,
    _stopwords_in_a_table,
    _stopwords_in_a_rule,
    _capital_stopwords,
    _capital_paths,
    _paths_in_a_table,
    _paths_in_a_rule,
    _path_in_a_rule,
    _own_rule,
    _legacy_table,
    _disabled_rules,
    _no_defaults,
    _table_dropped,
    _third_table,
    _extra_key_in_a_table,
    _two_rules_in_one_table,
    _another_rule,
    _no_target_rules,
    _same_rule_in_both,
    _match_target,
    _no_regex_target,
    _no_entries,
    _unanchored,
    _prefix_only,
    _any_case,
    _unescaped_dot,
    _character_class,
    _alternation,
    _value_twice_in_one_table,
    _value_in_both_tables,
]


@pytest.mark.parametrize(
    "tamper", TAMPERS, ids=[tamper.__name__.lstrip("_") for tamper in TAMPERS]
)
def test_each_tamper_is_refused(tamper: Tamper) -> None:
    config = copy.deepcopy(load())
    complaint = tamper(config)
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
    assert not ONE_VALUE.fullmatch("(?i)^made-up-value$")


def test_a_banned_key_is_found_in_any_case_at_any_depth() -> None:
    """The control for ``banned_keys``: it finds each spelling and no other key."""
    node = {
        "rules": [{"allowlists": [{"STOPWORDS": []}], "Path": "a"}],
        "allowlists": [{"regexes": [], "pathS": []}],
        "description": "paths and stopwords in a value are not keys",
    }
    assert banned_keys(node) == [
        "rules[0].allowlists[0].STOPWORDS",
        "rules[0].Path",
        "allowlists[0].pathS",
    ]
