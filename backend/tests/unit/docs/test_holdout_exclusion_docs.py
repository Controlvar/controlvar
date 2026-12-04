"""Every sentence the holdout and exclusion copies implement is still on its
page, and in the function that implements it.

``tests/ground_truth/ground_truth/holdout.py`` and ``exclusion.py`` are written
from ``docs/api/mutual-exclusion-groups.md``: each public function quotes the
sentences it implements in its docstring, and the module's ``BASIS`` names
them with their file. A reworded page fails here, so a copy cannot quietly
outlive the sentence it was written from, and a copy changed to match the
server has no sentence to point to.
``backend/tests/unit/ground_truth/test_holdout_exclusion_copies.py`` holds
the copies to fixed vectors and asks the server every one of them.

It reads the copies and the page only, so it runs on a pull request that
changes the docs alone (``test_docs_only_gate.py``).
"""

from __future__ import annotations

import inspect
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
LIBRARY_ROOT = REPO_ROOT / "tests" / "ground_truth"
if str(LIBRARY_ROOT) not in sys.path:
    sys.path.insert(0, str(LIBRARY_ROOT))

from ground_truth import exclusion, holdout

pytestmark = pytest.mark.unit

COPIES = (holdout, exclusion)


def _flat(text: str) -> str:
    return " ".join(text.split())


def _public_functions(module) -> set[str]:
    return {
        name
        for name, value in vars(module).items()
        if inspect.isfunction(value)
        and value.__module__ == module.__name__
        and not name.startswith("_")
    }


#: (module, function name, file, sentence), for every sentence of every copy.
QUOTES = [
    (module, function, path, sentence)
    for module in COPIES
    for function, basis in module.BASIS.items()
    for path, sentence in basis
]


def _name(module) -> str:
    return module.__name__.rsplit(".", 1)[-1]


@pytest.mark.parametrize("module", COPIES, ids=_name)
def test_every_public_function_names_its_sentences(module):
    assert set(module.BASIS) == _public_functions(module)
    assert all(module.BASIS.values()), module.BASIS


@pytest.mark.parametrize(
    "module, function, path, sentence",
    QUOTES,
    ids=[f"{_name(m)}.{f}-{n}" for n, (m, f, _, _) in enumerate(QUOTES)],
)
def test_the_sentence_is_on_its_page_and_in_its_function(
    module, function, path, sentence
):
    where = f"{_name(module)}.{function}"
    page = _flat((REPO_ROOT / path).read_text(encoding="utf-8"))
    assert _flat(sentence) in page, f"{where}: {path} no longer says: {sentence}"
    docstring = getattr(module, function).__doc__ or ""
    assert _flat(sentence) in _flat(docstring), (
        f"{where}: the docstring does not quote: {sentence}"
    )
