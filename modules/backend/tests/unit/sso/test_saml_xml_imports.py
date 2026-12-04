"""Which XML functions the SSO service uses.

The module imports nothing from the standard library's ``xml`` package.
Every XML document it reads goes through ``ET``, defusedxml's ElementTree
(python3-saml reads the library branch's response with its own parser), and
the fallback service-provider metadata escapes its two attribute values with
``html.escape``. These tests pin all three.
"""

from __future__ import annotations

import ast
import html
import re
import uuid
from pathlib import Path
from typing import List, Set, Tuple
from unittest.mock import MagicMock

import defusedxml.ElementTree
import pytest

from modules.backend.app.models.sso_config import SSOConfig
from modules.backend.app.services import sso_service

pytestmark = [pytest.mark.unit]

TREE = ast.parse(Path(sso_service.__file__).read_text(encoding="utf-8"))

MD = "{urn:oasis:names:tc:SAML:2.0:metadata}"

#: The names the standard library's and defusedxml's XML packages read a
#: document with (ElementTree, minidom, pulldom, sax and expat).
READ_NAMES = frozenset(
    {
        "fromstring",
        "fromstringlist",
        "iterparse",
        "make_parser",
        "parse",
        "parseString",
        "ParserCreate",
        "XML",
        "XMLID",
        "XMLParser",
        "XMLPullParser",
    }
)

#: Every character an attribute value must not carry raw, in one value.
AWKWARD = "https://sso.example.com/a?b=1&c=<d>&e=\"f\"&g='h'"


def _standard_library_xml_imports(tree: ast.AST) -> Set[Tuple[str, str]]:
    """``(module, name)`` for every import of ``xml`` or ``xml.*`` in *tree*."""
    found: Set[Tuple[str, str]] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "xml" or alias.name.startswith("xml."):
                    found.add((alias.name, ""))
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if node.module == "xml" or node.module.startswith("xml."):
                found.update((node.module, alias.name) for alias in node.names)
    return found


def _read_calls() -> List[Tuple[str, str, int]]:
    """``(owner, name, line)`` for every call of a name in READ_NAMES."""
    calls: List[Tuple[str, str, int]] = []
    for node in ast.walk(TREE):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in READ_NAMES:
            calls.append((ast.unparse(func.value), func.attr, node.lineno))
        elif isinstance(func, ast.Name) and func.id in READ_NAMES:
            calls.append(("", func.id, node.lineno))
    return calls


def _minimal_metadata(entity_id: str, acs_url: str) -> str:
    config = MagicMock(spec=SSOConfig)
    config.id = uuid.uuid4()
    return sso_service._build_minimal_sp_metadata(config, entity_id, acs_url)


def test_the_import_reader_sees_standard_library_xml_imports():
    """A control: the reader below must find these, or its empty answer means
    nothing."""
    tree = ast.parse("import xml.dom.minidom\nfrom xml.sax.saxutils import escape\n")
    assert _standard_library_xml_imports(tree) == {
        ("xml.dom.minidom", ""),
        ("xml.sax.saxutils", "escape"),
    }


def test_the_module_imports_nothing_from_the_standard_library_xml_package():
    assert _standard_library_xml_imports(TREE) == set()


def test_et_is_defusedxml_element_tree():
    assert sso_service.ET is defusedxml.ElementTree


def test_every_xml_read_goes_through_et():
    calls = _read_calls()
    # The stand-in parser's ET.fromstring is known to be there: an empty list
    # would mean the walk no longer sees the module, not that it is clean.
    assert calls, "no XML read found in sso_service.py"
    assert {(owner, name) for owner, name, _ in calls} == {("ET", "fromstring")}, calls


@pytest.mark.parametrize("attribute", ["entityID", "Location"])
def test_the_fallback_metadata_escapes_each_attribute_value(attribute):
    xml = _minimal_metadata(AWKWARD, AWKWARD)
    (raw,) = re.findall(rf'\b{attribute}="([^"]*)"', xml)
    # The whole value is inside the quotes: a raw " would end it early.
    assert html.unescape(raw) == AWKWARD, raw
    for character in "<>\"'":
        assert character not in raw, (character, raw)
    # Every & left in the raw text starts a reference, so none is a bare &.
    references = r"&(?:amp|lt|gt|quot|apos|#x?[0-9a-fA-F]+);"
    assert "&" not in re.sub(references, "", raw), raw


def test_the_fallback_metadata_reads_back_with_the_same_values():
    entity_id = AWKWARD + "/metadata"
    acs_url = AWKWARD + "/acs"
    root = defusedxml.ElementTree.fromstring(_minimal_metadata(entity_id, acs_url))
    assert root.get("entityID") == entity_id
    (acs,) = root.iter(f"{MD}AssertionConsumerService")
    assert acs.get("Location") == acs_url
