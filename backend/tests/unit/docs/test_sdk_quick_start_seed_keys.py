"""The JavaScript and Python quick starts name keys the demo seed creates (#2697).

Each page's Quick start block assigns a user in an experiment and evaluates a
flag by key. The Quick Start's stack applies the ``demo`` seed
(``backend/scripts/seed_demo_data.py``), and a flag key the server does not
have answers 404 and stops the block, so every key a block names must be one
that seed creates ACTIVE. The keys are read from the pages' blocks and held to
what the seed's own functions create, run against a session that records what
they add, so renaming a key on a page or in the seed fails here. The sentence
before each block names the same keys, so it cannot drift from the block.

Reads the two pages; runs the seed's functions with no database (the 30,000
history events each experiment makes are not written).
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Set, Tuple
from unittest.mock import MagicMock, patch

import pytest

from backend.app.models import register_core_models
from backend.app.models.experiment import ExperimentStatus
from backend.app.models.feature_flag import FeatureFlagStatus
from backend.scripts import seed_demo_data as seed

pytestmark = [pytest.mark.unit, pytest.mark.regression]

REPO_ROOT = Path(__file__).resolve().parents[4]
HEADING = "## Quick start"

#: The calls that name an experiment key and a flag key, per page, each the
#: key as its first quoted argument or as the keyword's value.
PAGES: Dict[str, Tuple[re.Pattern, re.Pattern]] = {
    "docs/sdk/javascript.md": (
        re.compile(
            r"(?:getAssignment|getVariant)\(\s*'([^'\n]{1,200})'"
            r"|experimentKey:\s*'([^'\n]{1,200})'"
        ),
        re.compile(
            r"(?:evaluateFlag|isFeatureEnabled)\(\s*'([^'\n]{1,200})'"
            r"|featureFlagKey:\s*'([^'\n]{1,200})'"
        ),
    ),
    "docs/sdk/python.md": (
        re.compile(
            r'(?:get_variant|get_assignment)\(\s*"([^"\n]{1,200})"'
            r'|experiment_key="([^"\n]{1,200})"'
        ),
        re.compile(
            r'(?:is_feature_enabled|get_feature_flag)\(\s*"([^"\n]{1,200})"'
            r'|feature_flag_key="([^"\n]{1,200})"'
        ),
    ),
}


def quick_start(page: str) -> Tuple[str, str]:
    """``(prose, block)``: the section's text before its first fenced block,
    and that block, as the docs journeys and the reader take it."""
    lines = (REPO_ROOT / page).read_text(encoding="utf-8").splitlines()
    start = lines.index(HEADING) + 1
    prose: List[str] = []
    block: List[str] = []
    inside = False
    for line in lines[start:]:
        if line.startswith("```"):
            if inside:
                return "\n".join(prose), "\n".join(block)
            inside = True
            continue
        if line.startswith("#") and not inside:
            break
        (block if inside else prose).append(line)
    raise AssertionError(f"{page}: no closed code block under {HEADING!r}")


def keys(pattern: re.Pattern, block: str) -> Set[str]:
    return {next(g for g in m.groups() if g) for m in pattern.finditer(block)}


class _Session:
    """Finds no row, keeps what it is added, and gives ids as a flush would."""

    def __init__(self) -> None:
        self.added: List[Any] = []

    def query(self, *args: Any) -> "_Session":
        return self

    def filter(self, *args: Any) -> "_Session":
        return self

    def first(self) -> None:
        return None

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    def add_all(self, objs: List[Any]) -> None:
        self.added.extend(objs)

    def flush(self) -> None:
        now = datetime.utcnow()
        for obj in self.added:
            for column, value in (("id", uuid.uuid4()), ("created_at", now)):
                if hasattr(obj, column) and getattr(obj, column) is None:
                    setattr(obj, column, value)

    def commit(self) -> None:
        self.flush()


@pytest.fixture(scope="module")
def seeded() -> SimpleNamespace:
    """The ACTIVE experiment and flag keys the demo seed creates."""
    register_core_models()
    admin = SimpleNamespace(id=uuid.uuid4())
    experiments = {}
    for create in (
        seed.seed_homepage_hero_experiment,
        seed.seed_checkout_button_experiment,
        seed.seed_recommendation_mab_experiment,
    ):
        db = MagicMock()
        db.query.return_value.filter.return_value.first.return_value = None
        with patch.object(seed, "_bulk_insert"):
            experiment = create(db, admin)
        experiments[experiment.key] = experiment.status
    flags = seed.seed_feature_flags(_Session(), admin)
    return SimpleNamespace(
        experiments={k for k, s in experiments.items() if s == ExperimentStatus.ACTIVE},
        flags={k for k, f in flags.items() if f.status == FeatureFlagStatus.ACTIVE},
    )


def test_the_seed_has_active_keys_to_compare_with(seeded):
    assert seeded.experiments and seeded.flags, seeded


@pytest.mark.parametrize("page", sorted(PAGES))
def test_every_key_a_quick_start_names_is_one_the_demo_seed_creates(seeded, page):
    experiment_call, flag_call = PAGES[page]
    _, block = quick_start(page)
    experiments, flags = keys(experiment_call, block), keys(flag_call, block)
    assert experiments and flags, f"{page}: the quick start names no key the calls find"
    assert experiments <= seeded.experiments, (
        f"{page}: {sorted(experiments - seeded.experiments)} is not an ACTIVE "
        f"experiment the demo seed creates ({sorted(seeded.experiments)})"
    )
    assert flags <= seeded.flags, (
        f"{page}: {sorted(flags - seeded.flags)} is not an ACTIVE flag the demo "
        f"seed creates ({sorted(seeded.flags)})"
    )


@pytest.mark.parametrize("page", sorted(PAGES))
def test_the_sentence_before_the_block_names_its_keys(page):
    experiment_call, flag_call = PAGES[page]
    prose, block = quick_start(page)
    for key in keys(experiment_call, block) | keys(flag_call, block):
        assert f"`{key}`" in prose, (
            f"{page}: the text before the block does not name {key}"
        )
