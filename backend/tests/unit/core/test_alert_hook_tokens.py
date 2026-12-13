"""An alert hook's token (#2217): its shape, its digest, and the comparison.

No database: what ``alert_hooks.token_hash`` stores is the digest these give,
and the receiver compares a presented token only through them.
"""

from __future__ import annotations

import ast
import hashlib
import re
from pathlib import Path

import pytest

from backend.app.core import alert_hook_tokens as tokens

pytestmark = [pytest.mark.unit]

MODULE = Path(tokens.__file__)


def test_a_token_is_the_prefix_and_32_random_bytes():
    made = {tokens.generate_token() for _ in range(50)}
    assert len(made) == 50
    for token in made:
        assert re.fullmatch(r"cvah_[A-Za-z0-9_-]{43}", token)


def test_the_digest_is_sha256_hex():
    token = tokens.generate_token()
    digest = tokens.hash_token(token)
    assert re.fullmatch(r"[0-9a-f]{64}", digest)
    assert digest == hashlib.sha256(token.encode()).hexdigest()
    assert token not in digest


def test_a_token_matches_only_its_own_digest():
    token = tokens.generate_token()
    stored = tokens.hash_token(token)
    assert tokens.token_matches(token, stored)
    assert not tokens.token_matches(token + "x", stored)
    assert not tokens.token_matches(tokens.generate_token(), stored)
    assert not tokens.token_matches(token, stored.upper())
    assert not tokens.token_matches(token, "")


@pytest.mark.regression
def test_a_value_that_is_not_ascii_is_refused_not_raised():
    """``hmac.compare_digest`` raises ``TypeError`` on a ``str`` that is not
    ASCII: the comparison is on bytes, so it only answers False."""
    stored = tokens.hash_token(tokens.generate_token())
    assert tokens.token_matches("café", stored) is False
    assert tokens.token_matches("\ud800", stored) is False
    assert tokens.digest_matches("é" * 64, stored) is False
    assert tokens.digest_matches(stored, "é" * 64) is False


@pytest.mark.parametrize(
    "value, kept",
    [(None, None), ("", None), ("a" * 256, "a" * 256), ("a" * 257, None)],
    ids=["missing", "empty", "longest", "too long"],
)
def test_the_header_value_read(value, kept):
    assert tokens.presented_token(value) == kept


def test_the_comparison_is_on_bytes_with_compare_digest():
    tree = ast.parse(MODULE.read_text(encoding="utf-8"))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "compare_digest"
    ]
    assert len(calls) == 1
    assert "==" not in ast.unparse(
        next(f for f in tree.body if getattr(f, "name", "") == "digest_matches")
    )


def test_core_imports_no_module():
    tree = ast.parse(MODULE.read_text(encoding="utf-8"))
    imported = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert not any(name and name.startswith("modules") for name in imported)
