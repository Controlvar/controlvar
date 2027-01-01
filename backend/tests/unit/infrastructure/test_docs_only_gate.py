"""A docs-only pull request reports every required check -- and still runs the docs tests.

Branch protection requires ``core-build``, ``full-build`` and
``SDK Live Contract / sdk-live-contract (core)``. All three used to be skipped
by a job-level ``if: needs.changes.outputs.docs_only != 'true'`` and, unlike a
plain job, neither skip reported under the required name: ``core-build`` and
``full-build`` were then one matrix job, which skipped before it expands
reports once as the literal ``${{ matrix.profile }}-build``, and a skipped
reusable-workflow caller reports only as ``SDK Live Contract``. #133
(``docs/auth/sso.md`` only) sat BLOCKED with every check that ran green.

So those jobs always run and every STEP is conditioned instead. Since #869
the matrix is two plain jobs, ``core-build`` and ``full-build``, with the
steps each leg had and the profile written out. These are YAML reads, not
greps, and they pin the exact condition on every step, so a new step that is
not classified here fails until it is:

* ``core-build-shard`` (the core profile's build, in shards, #2126): every
  step but the printed reason ``docs_only != 'true'``, and no docs tests;
* ``core-build`` (the summary of the shards, the required check): on a
  docs-only change it checks out, sets up Python and runs the tests that pin
  ``docs/`` content (``DOCS_TESTS``); on any other change it reads the
  shards' results and reports;
* ``full-build``: every step but the printed reason ``docs_only != 'true'``,
  and no docs tests;
* ``unit-shard`` (the unit suite in shards, #2771) and ``unit-tests`` (their
  summary, the required ``Unit Tests``): on a docs-only change each prints its
  reason, and the summary reads the results;
* the shards and full-build share their runner, Postgres service,
  environment and every step they both have, as the matrix legs did by
  construction; the shards alone have the ``redis`` service their
  integration sessions need (#899);
* ``_platform.yml``: a ``skip`` input, every step's condition starting with
  ``!inputs.skip`` inside ``${{ }}`` (a bare leading ``!`` is a YAML tag);
* the three sources of the required check names;
* ``git diff --no-renames`` in the ``changes`` job, without which
  ``git mv backend/a.py docs/a.py`` lists only ``docs/a.py``.

The classification itself is tested in
``backend/tests/unit/scripts/test_classify_changes.py``.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest
import yaml

pytestmark = [pytest.mark.unit, pytest.mark.regression]

REPO_ROOT = Path(__file__).resolve().parents[4]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
GATE = WORKFLOWS / "pr-qa-gate.yml"
PLATFORM = WORKFLOWS / "_platform.yml"

#: A distribution that does not ship the workflows has nothing here to check.
if not GATE.is_file() or not PLATFORM.is_file():
    pytest.skip("this tree has no .github/workflows", allow_module_level=True)

NOT_DOCS = "needs.changes.outputs.docs_only != 'true'"
DOCS = "needs.changes.outputs.docs_only == 'true'"

#: The two jobs that were the `profile-build` matrix (#869), by job id. The id
#: is the check name: neither has a `name:`.
BUILD_JOBS = ("core-build", "full-build")

#: A step that runs after a failed step too, except on a docs-only change.
ALWAYS_NOT_DOCS = "${{ always() && needs.changes.outputs.docs_only != 'true' }}"

#: Every step of core-build, the summary, by name (or `uses:` when unnamed),
#: and its exact `if:`. Insertion order is the step order. The tree for the
#: checker or the docs tests; Python and the docs tests on a docs-only change;
#: otherwise the shards' reports, their results and the checker.
CORE_BUILD_STEPS: Dict[str, Optional[str]] = {
    "Docs-only change": DOCS,
    "actions/checkout@v7": None,
    "Set up Python": DOCS,
    "Install backend dependencies (docs tests)": DOCS,
    "Docs content tests": DOCS,
    "No docs content test was skipped": DOCS,
    "Collect the shard reports": NOT_DOCS,
    "Every job passed": None,
    "Every test ran in exactly one shard": ALWAYS_NOT_DOCS,
}

#: The same for core-build-shard: the build steps of the single core-build job
#: before the split, each `docs_only != 'true'`, and the reports' upload.
CORE_BUILD_SHARD_STEPS: Dict[str, Optional[str]] = {
    "Docs-only change": DOCS,
    "actions/checkout@v7": NOT_DOCS,
    "Set up Python": NOT_DOCS,
    "Set up Node.js": NOT_DOCS,
    "Install backend dependencies": NOT_DOCS,
    "Install gitleaks": NOT_DOCS,
    "The jq these tests run with": NOT_DOCS,
    "Start a password-protected Redis": NOT_DOCS,
    "core build": NOT_DOCS,
    "Upload the shard reports": ALWAYS_NOT_DOCS,
}

#: The same for full-build, the matrix's full leg: `X || false` is X, so the
#: checkout and Python are skipped on a docs-only change, and the two docs
#: steps (`X && false`) are no steps.
FULL_BUILD_STEPS: Dict[str, Optional[str]] = {
    "Docs-only change": DOCS,
    "actions/checkout@v7": NOT_DOCS,
    "Set up Python": NOT_DOCS,
    "Set up Node.js": NOT_DOCS,
    "Install backend dependencies": NOT_DOCS,
    "Install module dependencies": NOT_DOCS,
    "Install gitleaks": NOT_DOCS,
    "full build": NOT_DOCS,
}

#: The same for unit-shard (#2771). Two steps run in shard 1 alone.
SHARD_1_NOT_DOCS = f"{NOT_DOCS} && matrix.shard == 1"
UNIT_SHARD_STEPS: Dict[str, Optional[str]] = {
    "Docs-only change": DOCS,
    "actions/checkout@v7": NOT_DOCS,
    "Set up Python": NOT_DOCS,
    "Install dependencies": NOT_DOCS,
    "The jq these tests run with": SHARD_1_NOT_DOCS,
    "Run unit tests": NOT_DOCS,
    "Run Lambda tests": SHARD_1_NOT_DOCS,
    "Upload the shard reports": ALWAYS_NOT_DOCS,
}

#: The same for unit-tests, the summary. Its results step has no condition, so
#: a classifier that failed is red whatever it wrote first.
UNIT_TESTS_STEPS: Dict[str, Optional[str]] = {
    "Docs-only change": DOCS,
    "actions/checkout@v7": NOT_DOCS,
    "Collect the shard reports": NOT_DOCS,
    "Every job passed": None,
    "Every test ran in exactly one shard": ALWAYS_NOT_DOCS,
    "No required test was skipped": ALWAYS_NOT_DOCS,
}

#: The build step's exact command in each job: the matrix's
#: `scripts/core_build.sh --profile ${{ matrix.profile }} ${{ matrix.steps }}`
#: with each row's values, the core one in shards.
BUILD_COMMANDS = {
    "core-build-shard": (
        "core build",
        "scripts/core_build.sh --profile core "
        "--shard ${{ matrix.shard }}/${{ strategy.job-total }} "
        '--shard-reports "$RUNNER_TEMP/core-build-shard-reports"',
    ),
    "full-build": (
        "full build",
        "scripts/core_build.sh --profile full "
        "--steps copy,strip,reuse,secrets,import,bootstrap,frontend,licences",
    ),
}

#: Every step of _platform.yml's job and its exact `if:`.
PLATFORM_STEPS: Dict[str, str] = {
    "Skipped": "${{ inputs.skip }}",
    "actions/checkout@v7": "${{ !inputs.skip }}",
    "Make the core profile real": "${{ !inputs.skip && inputs.profile == 'core' }}",
    "Set up Python": "${{ !inputs.skip }}",
    "Set up Node.js": (
        "${{ !inputs.skip && (inputs.suite == 'sdk-live-contract' || "
        "contains(inputs.sdks, 'js') || "
        "contains(inputs.sdks, 'react') || contains(inputs.sdks, 'edge') || "
        "contains(inputs.sdks, 'openfeature')) }}"
    ),
    "Set up Go": "${{ !inputs.skip && contains(inputs.sdks, 'go') }}",
    "Set up Java": (
        "${{ !inputs.skip && (contains(inputs.sdks, 'java') || "
        "contains(inputs.sdks, 'android')) }}"
    ),
    "Set up Ruby": "${{ !inputs.skip && contains(inputs.sdks, 'ruby') }}",
    "Set up PHP": "${{ !inputs.skip && contains(inputs.sdks, 'php') }}",
    "Set up .NET": "${{ !inputs.skip && contains(inputs.sdks, 'dotnet') }}",
    "Install backend dependencies": "${{ !inputs.skip }}",
    "Install module dependencies": "${{ !inputs.skip && inputs.profile == 'full' }}",
    "Install SDK dependencies": (
        "${{ !inputs.skip && inputs.suite == 'sdk-live-contract' }}"
    ),
    "Install the fuzzer": "${{ !inputs.skip && inputs.suite == 'fuzz' }}",
    "Create the schema": "${{ !inputs.skip }}",
    "Apply seeds": "${{ !inputs.skip && inputs.seed != '' }}",
    "Start the API": "${{ !inputs.skip }}",
    "Assert the running profile": "${{ !inputs.skip }}",
    "Run suite": "${{ !inputs.skip }}",
    # sdk-live-contract's second step, never in a fuzz pass (fuzz.yml calls
    # this workflow three times; #1607).
    "Run the MCP server's contract suite": (
        "${{ !inputs.skip && inputs.suite == 'sdk-live-contract' }}"
    ),
    # Not on a fuzz run: its API log quotes the requests, and the log is public.
    "Backend log (on failure)": (
        "${{ !inputs.skip && failure() && inputs.suite != 'fuzz' }}"
    ),
}

#: The tests that read docs/ content and so must run on the pull request that
#: changes docs/ alone. On any other change unit-tests / smoke-tests run them.
DOCS_TESTS = (
    "backend/tests/unit/scripts/test_doc_examples.py",
    # docs/self-hosting/kubernetes.md against chart_kind.sh; stdlib only.
    "backend/tests/unit/scripts/test_guide_blocks.py",
    # Includes test_dashboard_and_api.py, which reads frontend/src (and, in the
    # full profile, modules/frontend/src) as well as docs/: a docs-only change
    # to its table must still meet the dashboard.
    "backend/tests/unit/docs/",
    "backend/tests/smoke/test_openapi_snapshot.py",
    "backend/tests/smoke/test_version_sources.py",
    "backend/tests/unit/infrastructure/test_dashboard_image_docs.py",
    "backend/tests/unit/infrastructure/test_rollback_uses_codedeploy.py",
    # The deploy docs' anchors, runbook and checklist (B3a), and the generated
    # IAM table in docs/deployment/iam-permissions.md; yaml, stdlib, and
    # jmespath for the API count commands (#816; installed with boto3 from
    # backend/requirements.txt).
    "backend/tests/unit/infrastructure/test_deploy_docs.py",
    "backend/tests/unit/infrastructure/test_iam_actions.py",
    # Evaluates the rollback runbook's describe-task-definition --query with
    # jmespath (installed with boto3 from backend/requirements.txt) (#298).
    "backend/tests/unit/infrastructure/test_rollback_runbook_env_check.py",
    "backend/tests/unit/db/test_alembic_plan.py",
    # Reads docs/auth/sso.md and the SSO code through `ast`; imports no module
    # code, and passes with backend/requirements.txt alone (checked).
    "modules/backend/tests/unit/services/test_sso_docs_messages.py",
    # Video 2's SDK card quotes docs/sdk/javascript.md's quick start line for
    # line (#1066); passes with backend/requirements.txt alone (checked).
    # Video 9's claims check (CLAIMS) holds a sentence to the pages of docs/
    # that state it, and imports no module it did not before.
    "backend/tests/unit/showcase/test_showcase_quoted_docs.py",
    # The event contract's rules quote docs/guides/how-events-count.md and the
    # pages beside it (#1544); reads the library as text, stdlib only.
    "backend/tests/unit/ground_truth/test_contract_citations.py",
    # Video 4's description says what docs/getting-started/limitations.md says
    # about native SDKs (D163), so a docs-only reword of that row must meet it.
    # Reads the manifest, storyboards and transcripts as text; passes with
    # backend/requirements.txt alone (checked).
    "backend/tests/unit/showcase/test_site_walkthroughs.py",
    # The persona catalogue and the role matrix cite anchors in docs/ (the
    # RBAC page, the API-key page, the guides) and refuse one that is gone, so
    # a docs-only reword of a cited sentence must meet it. Reads YAML, JSON and
    # text; passes with backend/requirements.txt alone (checked).
    "backend/tests/unit/personas/",
)

#: Python tests that name docs/ but are deliberately NOT in DOCS_TESTS.
NOT_DOCS_TESTS = {
    # Reads only docs/api/stability.md, and docs/api/** is never docs-only
    # (scripts/classify_changes.py), so a change there runs unit-tests.
    "backend/tests/unit/scripts/test_makefile_guards.py": "docs/api only",
    # Reads only docs/api/openapi-v1.full.json (same reason as above).
    "backend/tests/unit/scripts/test_load_test_runner.py": "docs/api only",
    # Reads only docs/api/openapi-v1.full.json, for the MCP contract suite's
    # allow-list (same reason as above).
    "backend/tests/unit/scripts/test_run_mcp_contract.py": "docs/api only",
    # Reads only docs/api/openapi-v1.stable.json (same reason as above).
    "backend/tests/unit/api/test_segment_preview_limits.py": "docs/api only",
    # Reads only the two docs/api/ OpenAPI snapshots (same reason as above).
    "backend/tests/unit/schemas/test_cuped_covariate_description.py": ("docs/api only"),
    # Reads only docs/api/openapi-v1.stable.json (same reason as above).
    "backend/tests/unit/api/test_user_response_email_schema.py": "docs/api only",
    # Reads only the two docs/api/ OpenAPI snapshots (same reason as above).
    "backend/tests/smoke/test_api_key_environment_in_snapshot.py": "docs/api only",
    # Reads only docs/api/openapi-v1.stable.json and docs/api/stability.md
    # (same reason as above).
    "backend/tests/smoke/test_segment_routes_in_snapshot.py": "docs/api only",
    # Reads only the two docs/api/ OpenAPI snapshots and
    # frontend/src/tests/fixtures/openapi.json (same reason as above).
    "backend/tests/unit/api/test_bandit_history_contract.py": "docs/api only",
    # Reads only the docs/api/ snapshots and frontend/src/tests/fixtures/openapi.json
    # (same reason as above).
    "backend/tests/smoke/test_audit_export_in_snapshot.py": "docs/api only",
    # Reads only docs/api/openapi-v1.stable.json (same reason as above).
    "backend/tests/smoke/test_assign_batch_route.py": "docs/api only",
    # Reads only the two docs/api/ OpenAPI snapshots (same reason as above).
    "backend/tests/smoke/test_app_user_erase_route_in_snapshot.py": "docs/api only",
    # Reads only the two docs/api/ OpenAPI snapshots (same reason as above).
    "backend/tests/smoke/test_experiment_unarchive_route_in_snapshot.py": (
        "docs/api only"
    ),
    # Reads only the two docs/api/ OpenAPI snapshots (same reason as above).
    "backend/tests/smoke/test_experiment_decision_route_in_snapshot.py": (
        "docs/api only"
    ),
    # Reads only the docs/api/ snapshots and frontend/src/tests/fixtures/openapi.json
    # (same reason as above).
    "backend/tests/smoke/test_alias_route_in_snapshot.py": "docs/api only",
    # Reads only the two docs/api/ OpenAPI snapshots (same reason as above).
    "backend/tests/smoke/test_flag_environment_routes_in_snapshot.py": "docs/api only",
    # Reads only the two docs/api/ OpenAPI snapshots, docs/api/stability.md and
    # frontend/src/tests/fixtures/openapi.json (same reason as above).
    "backend/tests/smoke/test_metric_library_routes_in_snapshot.py": "docs/api only",
    # Reads only docs/api/openapi-v1.full.json and demo/*/src, to hold the
    # routes the demo apps print to the live document (same reason as above).
    "backend/tests/unit/scripts/test_demo_routes_in_snapshot.py": "docs/api only",
    # Reads only docs/api/openapi-v1.full.json, to hold tests/fuzz/'s lists to
    # the full profile's operations (same reason as above).
    "backend/tests/unit/scripts/test_fuzz_check.py": "docs/api only",
    # Reads the `json` extra-files in release-please-config.json: the two
    # docs/api/ snapshots and frontend/src/tests/fixtures/openapi.json. None
    # of those, nor the config, is docs-only (same reason as above).
    "backend/tests/smoke/test_openapi_release_rewrite.py": "docs/api only",
    # Reads only docs/api/endpoints.md (same reason as above).
    # Runs the quick start of sdk/python/README.md, which is not under docs/:
    # a change to it is never docs-only (scripts/classify_changes.py), and the
    # SDK suite it is in runs on every pull request (sdk-unit-tests.yml).
    "sdk/python/tests/test_readme.py": "reads sdk/python/README.md only",
    # Reads the Contract smoke section of six sdk/*/README.md files and the smoke each
    # one names, none of them under docs/ (a change to either is never docs-only).
    "tests/sdk-contract/test_readme_smoke_env.py": "reads sdk/*/README.md only",
    # Reads docs/api/warehouse-analytics.md and the warehouse sentence of
    # docs/getting-started/faq.md, docs/getting-started/modules.md, README.md and
    # demo/DEMO_GUIDE.md; the last two are never docs-only (same reason as above).
    "modules/backend/tests/unit/test_warehouse_docs_availability.py": (
        "docs/api, two docs pages, README.md and demo/DEMO_GUIDE.md"
    ),
    # Reads docs/getting-started/modules.md and docs/api/openapi-v1.full.json.
    "modules/backend/tests/unit/test_modules_page_route_prefixes.py": (
        "docs/getting-started and docs/api only"
    ),
    # Reads only docs/api/auth.md's table of password sign-ins, for the rows
    # under modules/ (same reason as above).
    "modules/backend/tests/unit/test_password_sign_ins_modules.py": "docs/api only",
    # Reads only docs/api/split-url.md: the reference integration it prints,
    # its reasons and its crawler list (same reason as above).
    "modules/backend/tests/integration/split_url/test_split_url_reference_page.py": (
        "docs/api only"
    ),
    # Reads only docs/api/openapi-v1.full.json, to hold the warehouse source
    # components to the live document (same reason as above).
    "modules/backend/tests/smoke/test_warehouse_source_direction_snapshot.py": (
        "docs/api only"
    ),
    # Runs the runbook SQL of docs/self-hosting/migrations.md against
    # PostgreSQL, which the docs-only lane does not have. It reads the page
    # through backend/tests/unit/docs/test_email_case_runbook.py, which is in
    # DOCS_TESTS and pins the anchor and the SQL steps on a docs-only change.
    "backend/tests/integration/database/test_users_email_lower_migration.py": (
        "needs PostgreSQL; its docs reader is in DOCS_TESTS"
    ),
    # Hands the classifier path STRINGS such as "docs/a.py"; opens no file.
    "backend/tests/unit/scripts/test_classify_changes.py": "fixture strings only",
    # Hands scripts/contributor_guard.py path STRINGS such as "docs/x.md";
    # walks the tree, where docs/_claims/ and docs/security/ must each hold a
    # file (it reads their names, opens none of them); and reads the headings
    # of CONTRIBUTING.md, which is never docs-only (scripts/classify_changes.py),
    # so a change to it runs this test. A docs-only change that emptied either
    # directory would fail here on the next full run, not on its own.
    "backend/tests/unit/scripts/test_contributor_guard.py": (
        "names under docs/_claims/ and docs/security/; CONTRIBUTING.md headings"
    ),
    # Gives storyboard narration claims a source STRING such as
    # "docs/getting-started/quick-start.md"; opens no file under docs/.
    "backend/tests/unit/showcase/test_showcase_narration.py": "fixture strings only",
    # Builds its own base and head trees in tmp_path with pages such as
    # "docs/a.md" for scripts/removed_units.py; opens no file under docs/.
    "backend/tests/unit/scripts/test_removed_units.py": "fixture strings only",
    # Hands scripts/fuzz_gate.py diff TEXTS that name pages such as
    # "docs/guides/user-guide.md", and commits pages such as "docs/page.md"
    # to a repository of its own in tmp_path; opens no file under docs/. It
    # reads a section of CONTRIBUTING.md, which is never docs-only
    # (scripts/classify_changes.py), so a change to it runs this test.
    "backend/tests/unit/scripts/test_fuzz_gate.py": (
        "fixture strings only; a CONTRIBUTING.md section"
    ),
    # Names made-up pages such as "docs/a.md" in its fixtures; it reads the
    # registries only to compare scripts/rc_evidence.py's reading of them with
    # scripts/doc_claims.py's own, and test_doc_claims.py (DOCS_TESTS) holds
    # the registries on a docs-only change.
    "backend/tests/unit/scripts/test_rc_evidence.py": (
        "fixture strings; compares two readers of the registries"
    ),
    # Pins docs-journeys.yml's script lines, one of which names mkdocs.yml and
    # docs (the git archive of the published site's source); opens no file
    # under docs/.
    "backend/tests/unit/scripts/test_docs_journeys_workflow.py": (
        "fixture strings only"
    ),
    # Pins scale-evidence.yml's pull_request path filter, two of whose entries
    # name docs/ paths (the capacity page, the results directory); opens no
    # file under docs/.
    "backend/tests/unit/scripts/test_scale_workflow.py": "fixture strings only",
    # Hands stub `git` and `python3` path STRINGS such as "docs/a.md" to the
    # classifier step's script; opens no file under docs/.
    "backend/tests/unit/infrastructure/test_ci_classification.py": (
        "fixture strings only"
    ),
    # Assert that the scripts' and workflow's printed copy CONTAINS a
    # docs/...#anchor string; they open no file under docs/. Whether the
    # anchors exist is test_deploy_docs.py's, which is in DOCS_TESTS.
    "backend/tests/unit/infrastructure/test_shift_traffic_alarm.py": (
        "printed link strings only"
    ),
    "backend/tests/unit/infrastructure/test_deploy_alarm_wiring.py": (
        "printed link strings only"
    ),
    "backend/tests/unit/infrastructure/test_refuse_alarm_active.py": (
        "printed link strings only"
    ),
    "backend/tests/unit/infrastructure/test_refuse_migrating_api_revision.py": (
        "printed link strings only"
    ),
    "backend/tests/unit/infrastructure/test_deploy_secrets_preflight.py": (
        "printed link strings only"
    ),
    "backend/tests/unit/infrastructure/test_rollback_false_success.py": (
        "printed link strings only"
    ),
    "backend/tests/unit/infrastructure/test_rollback_verdict.py": (
        "printed link strings only"
    ),
    # Walks every file for the former name, docs/ included; the lint job runs
    # the same check (scripts/check_legacy_name.py) on every pull request,
    # docs-only ones too.
    "backend/tests/smoke/test_legacy_name.py": "the lint job runs the same check",
    # Holds the ground-truth library's CUPED copy to the docs runner's CUPED
    # oracles, imported from tests/acceptance/docs/docs_runner (a path with a
    # quoted "docs" segment); it opens no page.
    "backend/tests/unit/ground_truth/test_journey_cuped.py": "imports tests/acceptance/docs/docs_runner, never docs-only; reads nothing under docs/",
}
# A Jest test that reads docs/ runs on a docs-only change as its Python twin
# (JEST_TWINS below).
# The real-tree scan in test_leak_guard.py reads docs/ through `git ls-files`;
# the required Leak Guard workflow runs the same guard on every pull request.

#: A test that reads docs/: the directory as a quoted path segment, a quoted
#: path under it, or the site config. Catches `REPO_ROOT / "docs" / ...` and
#: `Path("docs")`, not only the literal "docs/...".
DOCS_READER = re.compile(r"""["']docs["']|["']docs/|mkdocs\.yml""")


class _NoDuplicateKeys(yaml.SafeLoader):
    """safe_load keeps the LAST of two `if:` keys silently; this refuses.

    It also refuses a mapping, at any depth, that holds both a bare ``on`` and
    a quoted ``"on"``: this loader reads the first as the boolean True and the
    second as a string, so it sees two keys where GitHub sees ``on`` twice,
    and which value a reader takes would depend on the reader. At the top of a
    workflow that key is the trigger key."""

    def construct_mapping(self, node, deep=False):
        seen = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            if key in seen:
                raise AssertionError(
                    f"duplicate key {key!r} at line {key_node.start_mark.line + 1}"
                )
            seen.add(key)
        if "on" in seen and any(key is True for key in seen):
            raise AssertionError(
                "both a key read as True (a bare `on`, `true` or `yes`) and a "
                f'quoted `"on"` in the mapping at line {node.start_mark.line + 1}'
            )
        return super().construct_mapping(node, deep=deep)


def _load(path: Path) -> Dict[str, Any]:
    return yaml.load(path.read_text(encoding="utf-8"), Loader=_NoDuplicateKeys)


def _key(step: Dict[str, Any]) -> str:
    return step.get("name") or step["uses"]


def _conditions(steps: List[Dict[str, Any]]) -> Dict[str, Optional[str]]:
    keys = [_key(s) for s in steps]
    assert len(keys) == len(set(keys)), f"two steps share a name: {keys}"
    return {_key(s): s.get("if") for s in steps}


@pytest.fixture(scope="module")
def gate() -> Dict[str, Any]:
    return _load(GATE)


@pytest.fixture(scope="module")
def platform() -> Dict[str, Any]:
    return _load(PLATFORM)


# ---------------------------------------------------------------------------
# The classification input
# ---------------------------------------------------------------------------
class TestTheChangesJob:
    def _run(self, gate) -> str:
        (step,) = [
            s for s in gate["jobs"]["changes"]["steps"] if s.get("id") == "check"
        ]
        return step["run"]

    def test_the_diff_does_not_detect_renames(self, gate):
        """Without it, `git mv backend/a.py docs/a.py` lists only docs/a.py."""
        diffs = [line for line in self._run(gate).splitlines() if "git diff" in line]
        assert diffs, "the changes job no longer runs git diff"
        for line in diffs:
            assert "git diff --no-renames --name-only" in line, line

    def test_the_diff_feeds_the_classifier_into_github_output(self, gate):
        """Collected first, written last; the whole script is pinned and run
        by test_ci_classification.py."""
        run = self._run(gate)
        assert run.startswith("set -euo pipefail\n"), "a failing git diff must fail"
        assert 'files="$(git diff --no-renames --name-only "$BASE" "$HEAD")"\n' in run
        assert "| python3 scripts/classify_changes.py)" in run
        assert run.endswith('printf \'%s\\n\' "$lane" >> "$GITHUB_OUTPUT"\n')
        assert run.count("GITHUB_OUTPUT") == 1, "one write, at the end"

    def test_the_output_is_wired(self, gate):
        outputs = gate["jobs"]["changes"]["outputs"]
        assert outputs == {"docs_only": "${{ steps.check.outputs.docs_only }}"}


# ---------------------------------------------------------------------------
# No job-level skip on a job whose check name protection cannot see skipped
# ---------------------------------------------------------------------------
#: The only job-level `if:` a matrix or reusable job may have: run unless the
#: run was cancelled, including after a failed classifier.
NEVER_SKIPS = "${{ !cancelled() }}"


#: The jobs that always run and condition their steps instead.
NEVER_SKIP_JOBS = (
    "unit-shard",
    "core-build-shard",
    "full-build",
    "sdk-live-contract",
)

#: The summary's `if:`: after any result of the shards, a cancelled run too,
#: so that it reports (test_ci_aggregators.py holds a required summary to it).
SUMMARY_IF = "${{ always() }}"


class TestNoJobLevelSkip:
    @pytest.mark.parametrize("job", NEVER_SKIP_JOBS)
    def test_the_jobs_have_no_job_level_if(self, gate, job):
        assert gate["jobs"][job].get("if") == NEVER_SKIPS, (
            f"{job} has a job-level if: other than {NEVER_SKIPS}. Skipped, it "
            "skips the docs tests or never reports its required check name; "
            "without it, a failed classifier skips it."
        )

    def test_the_core_build_summary_runs_after_any_result(self, gate):
        """The required `core-build` needs the classifier and the shards and
        runs whatever they ended with, so it never skips."""
        job = gate["jobs"]["core-build"]
        assert job.get("if") == SUMMARY_IF, job.get("if")
        assert job.get("needs") == ["changes", "core-build-shard"], job.get("needs")

    def test_the_unit_tests_summary_runs_after_any_result(self, gate):
        """The required `Unit Tests`, likewise (#2771)."""
        job = gate["jobs"]["unit-tests"]
        assert job.get("if") == SUMMARY_IF, job.get("if")
        assert job.get("needs") == ["changes", "unit-shard"], job.get("needs")

    def test_no_matrix_or_reusable_job_skips_on_docs_only(self, gate):
        """The same trap for any job added later in either shape, and for
        the two build jobs, which are no longer a matrix."""
        checked = set()
        for name, job in gate["jobs"].items():
            if "strategy" in job or "uses" in job or name in NEVER_SKIP_JOBS:
                assert job.get("if") == NEVER_SKIPS, name
                checked.add(name)
        assert checked >= set(NEVER_SKIP_JOBS), sorted(checked)


# ---------------------------------------------------------------------------
# The three sources of the required check names
# ---------------------------------------------------------------------------
class TestTheRequiredCheckNames:
    @pytest.mark.parametrize("job_id", BUILD_JOBS)
    def test_the_build_jobs_report_under_their_ids(self, gate, job_id):
        """No `name:` and no matrix: the check name is the job id, exactly
        `core-build` / `full-build`. A `name:` or a matrix would change it."""
        job = gate["jobs"][job_id]
        assert "name" not in job, f"{job_id}: a name: replaces the required name"
        assert "strategy" not in job, f"{job_id}: a matrix appends its values"
        assert "profile-build" not in gate["jobs"]

    def test_the_caller_is_named_sdk_live_contract(self, gate):
        job = gate["jobs"]["sdk-live-contract"]
        assert job["name"] == "SDK Live Contract"
        assert job["uses"] == "./.github/workflows/_platform.yml"
        assert job["with"]["profile"] == "core"
        assert job["with"]["suite"] == "sdk-live-contract"

    def test_the_callee_job_is_named_suite_and_profile(self, platform):
        jobs = platform["jobs"]
        assert list(jobs) == ["platform"]
        assert jobs["platform"]["name"] == "${{ inputs.suite }} (${{ inputs.profile }})"
        assert "if" not in jobs["platform"]


# ---------------------------------------------------------------------------
# core-build and full-build: every step conditioned, docs tests in core-build
# ---------------------------------------------------------------------------
class TestBuildJobSteps:
    def test_core_build_steps_have_exactly_their_conditions(self, gate):
        actual = _conditions(gate["jobs"]["core-build"]["steps"])
        assert list(actual.items()) == list(CORE_BUILD_STEPS.items())

    def test_core_build_shard_steps_have_exactly_their_conditions(self, gate):
        actual = _conditions(gate["jobs"]["core-build-shard"]["steps"])
        assert list(actual.items()) == list(CORE_BUILD_SHARD_STEPS.items())

    def test_full_build_steps_have_exactly_their_conditions(self, gate):
        actual = _conditions(gate["jobs"]["full-build"]["steps"])
        assert list(actual.items()) == list(FULL_BUILD_STEPS.items())

    def test_unit_shard_steps_have_exactly_their_conditions(self, gate):
        actual = _conditions(gate["jobs"]["unit-shard"]["steps"])
        assert list(actual.items()) == list(UNIT_SHARD_STEPS.items())

    def test_unit_tests_steps_have_exactly_their_conditions(self, gate):
        actual = _conditions(gate["jobs"]["unit-tests"]["steps"])
        assert list(actual.items()) == list(UNIT_TESTS_STEPS.items())

    @pytest.mark.parametrize("job_id", list(BUILD_COMMANDS))
    def test_the_build_itself_is_the_core_build_script(self, gate, job_id):
        steps = {_key(s): s for s in gate["jobs"][job_id]["steps"]}
        name, command = BUILD_COMMANDS[job_id]
        assert steps[name]["run"].strip() == command

    @pytest.mark.parametrize(
        "job_id", BUILD_JOBS + ("core-build-shard", "unit-shard", "unit-tests")
    )
    def test_the_skip_reason_is_printed(self, gate, job_id):
        first = gate["jobs"][job_id]["steps"][0]
        assert "docs-only change" in first["run"]

    def test_the_two_jobs_run_in_the_same_environment(self, gate):
        """The matrix gave both legs one runner, timeout, service set and
        environment by construction; the core shards and full-build have to
        be held to it."""
        shard, full = gate["jobs"]["core-build-shard"], gate["jobs"]["full-build"]
        # Every job-level key is listed, so a new one (a `name:`, a
        # `concurrency:`, a `strategy:`) is a decision, not a drift. The
        # shards' `name:` and `strategy:` are pinned in
        # test_core_build_shards.py.
        keys = {"needs", "if", "runs-on", "timeout-minutes", "services", "env"}
        assert set(full) == keys | {"steps"}, sorted(full)
        assert set(shard) == keys | {"steps", "name", "strategy"}, sorted(shard)
        for key in sorted(keys - {"services", "timeout-minutes"}):
            assert shard[key] == full[key], f"{key} differs between the jobs"
        # The one difference: the core shards' integration sessions need
        # Redis (#899), and full-build runs no pytest session.
        shard_services = dict(shard["services"])
        assert sorted(shard_services) == ["postgres", "redis"], sorted(shard_services)
        shard_services.pop("redis")
        assert shard_services == full["services"], "the Postgres services differ"
        # 75 a shard (#2126): as one job core-build took 97-146 minutes in
        # eight passing runs on 2026-11-25, against 180; a shard is about a
        # quarter of its two pytest sessions. A shard over 60 minutes adds a
        # shard to the matrix rather than raising this. full-build keeps the
        # 180 the single job had. A different number is a decision about the
        # slowest required check.
        assert shard["timeout-minutes"] == 75
        assert full["timeout-minutes"] == 180
        assert shard["needs"] == "changes"
        # The summary runs no build: no services and no build environment.
        summary = gate["jobs"]["core-build"]
        assert set(summary) == {"needs", "if", "runs-on", "timeout-minutes", "steps"}, (
            sorted(summary)
        )
        assert summary["runs-on"] == full["runs-on"]
        assert summary["timeout-minutes"] == 20

    def test_the_steps_both_jobs_have_are_the_same_step(self, gate):
        """Apart from its `if:` and the printed reason, a step in the core
        shards and full-build is one step written twice; a pin or a version
        moved in one is a diff. The summary's checkout and Python are the
        shards' too."""
        core, full, summary = (
            {_key(s): s for s in gate["jobs"][j]["steps"]}
            for j in ("core-build-shard", "full-build", "core-build")
        )
        shared = (set(core) & set(full)) - {"Docs-only change"}
        assert len(shared) == 5, sorted(shared)
        for key in shared:
            a = {k: v for k, v in core[key].items() if k != "if"}
            b = {k: v for k, v in full[key].items() if k != "if"}
            assert a == b, key
        for key in ("actions/checkout@v7", "Set up Python"):
            a = {k: v for k, v in core[key].items() if k != "if"}
            b = {k: v for k, v in summary[key].items() if k != "if"}
            assert a == b, key

    def test_the_docs_tests_are_exactly_the_list(self, gate):
        steps = {_key(s): s for s in gate["jobs"]["core-build"]["steps"]}
        words = steps["Docs content tests"]["run"].split()
        assert words[:3] == ["python", "-m", "pytest"]
        # Every path argument (option values like `no:cov` have no slash), not
        # only backend/ ones: a modules/ test dropped from the step fails here.
        assert tuple(w for w in words[3:] if "/" in w) == DOCS_TESTS
        install = steps["Install backend dependencies (docs tests)"]["run"]
        assert install.strip() == "pip install -r backend/requirements.txt"

    @pytest.mark.parametrize("path", DOCS_TESTS)
    def test_every_docs_test_exists(self, path):
        # The step runs in the full checkout, before core-build copies the
        # tree without modules/; in that core copy a modules/ path is absent
        # by design, not gone.
        if path.startswith("modules/") and not (REPO_ROOT / "modules").exists():
            pytest.skip("core tree: modules/ is deleted by design")
        assert (REPO_ROOT / path).exists(), f"{path} is gone: the step would error"

    def test_every_python_docs_reader_is_classified(self):
        """A new test that reads docs/ is either in DOCS_TESTS or excused.

        Found by the path shape, including paths composed from a root
        constant (`REPO_ROOT / "docs" / ...`), not by the literal string.
        """
        roots = [
            REPO_ROOT / "backend" / "tests",
            REPO_ROOT / "modules" / "backend" / "tests",
        ]
        readers = set()
        for root in roots:
            if not root.is_dir():
                continue
            for path in root.rglob("*.py"):
                if DOCS_READER.search(
                    path.read_text(encoding="utf-8", errors="replace")
                ):
                    readers.add(path.relative_to(REPO_ROOT).as_posix())
        assert readers, "the scan found nothing: it is broken, not clean"

        def covered(rel: str) -> bool:
            if rel == Path(__file__).relative_to(REPO_ROOT).as_posix():
                return True
            if rel in NOT_DOCS_TESTS:
                return True
            return any(
                rel == t or (t.endswith("/") and rel.startswith(t)) for t in DOCS_TESTS
            )

        unclassified = sorted(r for r in readers if not covered(r))
        assert not unclassified, (
            "these tests read docs/ but a docs-only pull request would not run "
            f"them: add them to DOCS_TESTS and the workflow step, or to "
            f"NOT_DOCS_TESTS with the reason: {unclassified}"
        )


def _doc_claims():
    """scripts/doc_claims.py, loaded by path (it is standard library only)."""
    name = "doc_claims_for_the_gate"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, REPO_ROOT / "scripts" / "doc_claims.py"
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module  # dataclasses looks its module up
        spec.loader.exec_module(module)
    return sys.modules[name]


def _classified(rel: str) -> bool:
    return rel in NOT_DOCS_TESTS or any(
        rel == t or (t.endswith("/") and rel.startswith(t)) for t in DOCS_TESTS
    )


def test_every_claims_mechanism_is_classified():
    """A mechanism of the claims registry (``MECHANISMS`` in
    ``scripts/doc_claims.py``) is a test that reads a page and holds units of
    it. Like any test that reads docs/, it runs on a docs-only change
    (DOCS_TESTS) or is excused with its reason (NOT_DOCS_TESTS). The scan above
    finds a reader by the path it names; this finds a mechanism by name, so one
    that builds its path another way is still classified."""
    files = sorted({m.test.split("::")[0] for m in _doc_claims().MECHANISMS.values()})
    assert files, "MECHANISMS is empty: this check would pass on nothing"
    unclassified = [f for f in files if not _classified(f)]
    assert not unclassified, (
        "these claims mechanisms are neither in DOCS_TESTS nor in NOT_DOCS_TESTS:"
        f" {unclassified}"
    )


def test_the_claims_registry_refuses_what_this_gate_classes_as_reading_docs():
    """scripts/doc_claims.py refuses a test: target that reads documentation:
    one this file lists in DOCS_TESTS or NOT_DOCS_TESTS, or whose file matches
    DOCS_READER. It reads the lists from this file and keeps its own copy of
    the pattern, so both must stay readable and equal."""
    module = _doc_claims()
    assert module.DOCS_READER.pattern == DOCS_READER.pattern
    files, dirs, problem = module.Context(REPO_ROOT, {}, {}).gate_lists()
    assert problem is None, problem
    assert files == {t for t in DOCS_TESTS if not t.endswith("/")} | set(NOT_DOCS_TESTS)
    assert set(dirs) == {t for t in DOCS_TESTS if t.endswith("/")}


def test_the_dashboard_and_api_gate_runs_on_a_docs_only_change():
    """docs/guides/dashboard-and-api.md is held to frontend/src by this test;
    a pull request that edits only the table must run it (#442)."""
    rel = "backend/tests/unit/docs/test_dashboard_and_api.py"
    assert (REPO_ROOT / rel).is_file(), f"{rel} is gone"
    assert rel not in NOT_DOCS_TESTS, f"{rel} must run on a docs-only change"
    assert any(
        rel == t or (t.endswith("/") and rel.startswith(t)) for t in DOCS_TESTS
    ), f"{rel} is not in DOCS_TESTS, by path or by directory"


#: Python twins of Jest tests that read docs/, and the Jest file each mirrors.
#: Jest does not run on a docs-only change, so the twin is what fails the
#: pull request that rewords the docs side; without it that pull request
#: merges green and the next one to run the frontend suite goes red.
JEST_TWINS = {
    # docsUrl() links in frontend/src address pages that exist under docs/.
    "backend/tests/unit/docs/test_dashboard_docs_links.py": (
        "frontend/src/tests/services/docs-links.test.ts"
    ),
    # The homepage's quoted sentences (frontend/src/content/home-quotes.json)
    # against the pages they quote, the capability page's list item each rests
    # on and whether that says beta, the linked page's "(beta)" title and its
    # place in the mkdocs nav.
    "backend/tests/unit/docs/test_homepage_quotes_docs.py": (
        "frontend/src/tests/content/home-quotes.test.tsx"
    ),
}


@pytest.mark.parametrize("twin", sorted(JEST_TWINS))
def test_every_jest_twin_runs_on_a_docs_only_change(twin):
    """The twin and its Jest file exist, and the twin is in DOCS_TESTS (by
    path or by directory), never excused in NOT_DOCS_TESTS."""
    assert (REPO_ROOT / twin).is_file(), f"{twin} is gone"
    jest = JEST_TWINS[twin]
    assert (REPO_ROOT / jest).is_file(), f"{jest}, which {twin} mirrors, is gone"
    assert twin not in NOT_DOCS_TESTS, f"{twin} must run on a docs-only change"
    assert any(
        twin == t or (t.endswith("/") and twin.startswith(t)) for t in DOCS_TESTS
    ), f"{twin} is not in DOCS_TESTS, by path or by directory"


def test_jest_twins_lists_every_twin():
    """A twin names its Jest file in a module-level `JEST_TWIN`; the files that
    do are exactly JEST_TWINS's keys, so deleting an entry fails on its own."""
    found = {
        path.relative_to(REPO_ROOT).as_posix()
        for root in ("backend/tests", "modules/backend/tests")
        if (REPO_ROOT / root).is_dir()
        for path in (REPO_ROOT / root).rglob("*.py")
        if re.search(r"^JEST_TWIN\s*=", path.read_text(encoding="utf-8"), re.M)
    }
    assert found == set(JEST_TWINS), (
        "files defining JEST_TWIN and the keys of JEST_TWINS differ: "
        f"{sorted(found ^ set(JEST_TWINS))}"
    )


# ---------------------------------------------------------------------------
# _platform.yml: the skip input
# ---------------------------------------------------------------------------
class TestPlatformSkip:
    def test_skip_is_a_boolean_input_defaulting_to_false(self, platform):
        # PyYAML reads the `on:` key as True.
        inputs = platform[True]["workflow_call"]["inputs"]
        assert inputs["skip"]["type"] == "boolean"
        assert inputs["skip"]["default"] is False

    def test_the_caller_passes_docs_only_as_skip(self, gate):
        assert gate["jobs"]["sdk-live-contract"]["with"]["skip"] == (
            "${{ needs.changes.outputs.docs_only == 'true' }}"
        )

    def test_every_step_has_exactly_its_condition(self, platform):
        actual = _conditions(platform["jobs"]["platform"]["steps"])
        assert list(actual.items()) == list(PLATFORM_STEPS.items())

    def test_every_work_step_starts_with_not_skip(self, platform):
        """Belt and braces over the exact table: the shape of each condition."""
        steps = platform["jobs"]["platform"]["steps"]
        assert steps[0]["if"] == "${{ inputs.skip }}"
        for step in steps[1:]:
            cond = step.get("if", "")
            assert cond.startswith("${{ !inputs.skip") and cond.endswith("}}"), _key(
                step
            )
            assert cond.count("${{") == 1, f"{_key(step)}: nested expression {cond}"
