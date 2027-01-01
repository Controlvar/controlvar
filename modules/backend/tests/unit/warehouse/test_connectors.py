"""Connectors ship disabled until verified, and recorded fixtures say where they came from."""

from __future__ import annotations

import json
import secrets
import uuid
from pathlib import Path

import pytest

from modules.backend.app.models.warehouse_connection import WAREHOUSE_TYPES
from modules.backend.app.warehouse import connectors
from modules.backend.app.warehouse.connectors import (
    ENABLED_CONNECTORS,
    KNOWN_CONNECTORS,
    ConnectorDisabled,
    is_enabled,
    require_enabled,
)
from modules.backend.tests.live_warehouse import harness
from modules.backend.tests.unit.warehouse import databricks_fake

pytestmark = pytest.mark.unit

RECORDED = Path(__file__).parent / "recorded"

#: Where each vendor's documentation lives; a recorded file's URL must be there.
VENDOR_DOC_ROOTS = {
    "bigquery": ("https://docs.cloud.google.com/", "https://developers.google.com/"),
    "snowflake": ("https://docs.snowflake.com/",),
    "databricks": ("https://docs.databricks.com/",),
}
#: The only ids a committed Databricks recording may hold: the test fake's.
DATABRICKS_FAKE_IDS = (
    databricks_fake.WAREHOUSE_ID,
    databricks_fake.CLIENT_ID,
    databricks_fake.STATEMENT_ID,
)


#: The connectors whose real check has passed, each enabled by its own pull
#: request carrying the run id (Snowflake: wl-snowflake-20261004T225624Z-3787b33c;
#: BigQuery: wl-bigquery-20261005T150837Z-7782e712; Redshift:
#: wl-redshift-20261118T011715Z-6b77b53f; Databricks:
#: wl-databricks-20261227T010338Z-e215b854).
SHIPPED_ENABLED = frozenset({"snowflake", "bigquery", "redshift", "databricks"})
#: Every other connector ships disabled.
SHIPPED_DISABLED = ("athena",)


def test_enabled_connectors_exact():
    """Only a connector whose real check has passed is enabled (a flip PR changes this)."""
    assert ENABLED_CONNECTORS == SHIPPED_ENABLED
    assert isinstance(ENABLED_CONNECTORS, frozenset)
    assert set(KNOWN_CONNECTORS) == set(WAREHOUSE_TYPES)
    assert set(SHIPPED_DISABLED) == set(KNOWN_CONNECTORS) - SHIPPED_ENABLED


@pytest.mark.parametrize("warehouse_type", sorted(SHIPPED_ENABLED))
def test_verified_connectors_are_enabled_as_shipped(warehouse_type):
    assert require_enabled(warehouse_type) == warehouse_type
    assert is_enabled(warehouse_type)


@pytest.mark.parametrize("warehouse_type", SHIPPED_DISABLED)
def test_disabled_connector_refused_with_422(warehouse_type):
    with pytest.raises(ConnectorDisabled) as err:
        require_enabled(warehouse_type)
    assert err.value.status_code == 422
    body = err.value.to_body()
    assert body["code"] == "connector_disabled"
    assert body["message"].endswith("isn't available on this deployment yet.")
    assert not is_enabled(warehouse_type)


def test_disabled_copy_names_the_warehouse():
    assert ConnectorDisabled("bigquery").message == (
        "BigQuery isn't available on this deployment yet."
    )
    assert ConnectorDisabled("athena").message == (
        "Amazon Athena isn't available on this deployment yet."
    )
    assert ConnectorDisabled("redshift").message == (
        "Amazon Redshift isn't available on this deployment yet."
    )
    assert ConnectorDisabled("databricks").message == (
        "Databricks isn't available on this deployment yet."
    )


@pytest.mark.parametrize("value", ["BigQuery", "bigquery ", "postgres", "", None, 1])
def test_unknown_types_refused(value):
    with pytest.raises(ConnectorDisabled):
        require_enabled(value, frozenset(KNOWN_CONNECTORS))


def test_an_enabled_connector_is_allowed():
    assert require_enabled("bigquery", frozenset({"bigquery"})) == "bigquery"
    assert not is_enabled("snowflake", frozenset({"bigquery"}))


def test_there_is_no_setting_that_enables_a_connector():
    """Enabling is a code change, not configuration: nothing here reads settings."""
    source = Path(connectors.__file__).read_text(encoding="utf-8")
    assert "settings" not in source and "environ" not in source


def _recorded_files():
    return sorted(RECORDED.rglob("*.json"))


def test_there_are_recorded_fixtures():
    assert len(_recorded_files()) >= 10


@pytest.mark.parametrize(
    "path", _recorded_files(), ids=lambda p: str(p.relative_to(RECORDED))
)
def test_recorded_fixtures_declare_provenance(path):
    """Each recorded response names its vendor-doc row and URL, or a real run id."""
    data = json.loads(path.read_text(encoding="utf-8"))
    assert set(data) == {"_provenance", "status", "body"}
    provenance = data["_provenance"]
    real_run = provenance.get("real_run_id")
    if real_run:
        assert isinstance(real_run, str) and real_run.strip()
        return
    assert provenance.get("source") == "vendor documentation"
    assert isinstance(provenance.get("vendor_docs_row"), str)
    assert provenance["vendor_docs_row"].strip()
    vendor = path.relative_to(RECORDED).parts[0]
    assert provenance.get("url", "").startswith(VENDOR_DOC_ROOTS[vendor])
    assert isinstance(provenance.get("note"), str) and provenance["note"].strip()


def _databricks_problems(root: Path) -> list:
    return harness.recorded_databricks_problems(
        root, DATABRICKS_FAKE_IDS, VENDOR_DOC_ROOTS["databricks"]
    )


def test_committed_databricks_recordings_name_no_workspace_person_or_id():
    """Every file under recorded/databricks, and any other that names a
    Databricks run, holds no databricks.com name, @, URL, or UUID or hex id
    other than the fake's.  One plain test over every file (the function reads
    them all), so an empty directory is a pass and not a skip."""
    assert VENDOR_DOC_ROOTS["databricks"] == ("https://docs.databricks.com/",)
    assert _databricks_problems(RECORDED) == []


def _write(root: Path, relative: str, text: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _docs_recording(url_tail: str = "api/workspace/statementexecution", **body) -> dict:
    return {
        "_provenance": {
            "source": "vendor documentation",
            "vendor_docs_row": "Statement Execution API: a submit's answer",
            "url": VENDOR_DOC_ROOTS["databricks"][0] + url_tail,
            "note": "Written from the documentation.",
        },
        "status": 200,
        "body": body
        or {
            "statement_id": databricks_fake.STATEMENT_ID,
            "status": {"state": "PENDING"},
        },
    }


def test_the_databricks_recording_rule_reads_every_file_and_refuses_each_plant(
    tmp_path,
):
    root = tmp_path / "recorded"
    clean = json.dumps(_docs_recording(), indent=2)
    _write(root, "databricks/001_post_sql_statements.json", clean)
    # The harness names a poll by its path: the fake's id, its dashes made "_".
    fake_name = "002_get_statements_" + databricks_fake.STATEMENT_ID.replace("-", "_")
    _write(root, f"databricks/{fake_name}.json", clean)
    _write(root, "snowflake/001_other_vendor.json", '{"v": "a@b"}')  # not ours
    assert _databricks_problems(root) == []

    root_text = VENDOR_DOC_ROOTS["databricks"][0]
    planted = {
        "the documentation root in the body": json.dumps(
            _docs_recording(note=root_text)
        ),
        "an @": json.dumps(_docs_recording(owner="someone@example.org")),
        "a databricks.com name": json.dumps(
            _docs_recording(host="x.cloud.databricks.com")
        ),
        "an escaped slash": clean.replace(
            '"status": 200', '"status": 200, "link": "https:\\/\\/x"'
        ),
        "an escaped @": clean.replace(
            '"status": 200', '"status": 200, "a": "x\\u0040y"'
        ),
        # A reader that keeps the last of two keys sees only the clean one.
        "a second url": clean.replace('"url": ', '"url": "b@c", "url": ', 1),
        "a second body": clean.replace(
            '"status": 200,', '"body": {"a": "b@c"}, "status": 200,'
        ),
        "text after the documentation root": json.dumps(
            _docs_recording(url_tail="https://example.org/")
        ),
        "a workspace host's label": json.dumps(
            _docs_recording(label=databricks_fake.HOST.split(".", 1)[0])
        ),
        "a UUID other than the fake's": json.dumps(
            _docs_recording(id=str(uuid.uuid4()))
        ),
        "a hex id other than the fake's": json.dumps(
            _docs_recording(id=secrets.token_hex(8))
        ),
        "not JSON": clean[:-1],
    }
    for name, text in planted.items():
        case = tmp_path / name.replace(" ", "_").replace("'", "")
        _write(case, "databricks/001_x.json", text)
        assert _databricks_problems(case) != [], name
    # Any file under databricks/, not only *.json, and a Databricks run filed
    # under another vendor.
    case = tmp_path / "not_json_suffix"
    _write(case, "databricks/notes.txt", "owner: someone@example.org")
    assert _databricks_problems(case) != []
    case = tmp_path / "filed_elsewhere"
    misfiled = {
        "_provenance": {"real_run_id": harness.new_run_id("databricks")},
        "status": 200,
        "body": {"host": "x.cloud.databricks.com"},
    }
    _write(case, "snowflake/001_x.json", json.dumps(misfiled))
    assert _databricks_problems(case) != []
    # Another id in a file name alone, in either form; the contents are clean.
    for name in (
        "002_get_statements_" + str(uuid.uuid4()).replace("-", "_"),
        "002_post_" + str(uuid.uuid4()) + "_cancel",
    ):
        _write(tmp_path / name, f"databricks/{name}.json", clean)
        assert _databricks_problems(tmp_path / name) != [], name
    # A symbolic link, to a directory or a file: the search does not follow one.
    elsewhere = tmp_path / "elsewhere"
    _write(elsewhere, "001_x.json", '{"v": "a@b"}')
    case = tmp_path / "linked_directory"
    case.mkdir()
    (case / "databricks").symlink_to(elsewhere, target_is_directory=True)
    assert _databricks_problems(case) == ["databricks: is a symbolic link"]
    case = tmp_path / "linked_file"
    (case / "databricks").mkdir(parents=True)
    linked = case / "databricks" / "001_x.json"
    linked.symlink_to(root / f"databricks/{fake_name}.json")
    assert _databricks_problems(case) == ["databricks/001_x.json: is a symbolic link"]


def test_a_recordings_root_given_as_a_symbolic_link_is_refused(tmp_path):
    """A root that is a symbolic link is refused, whether it points at a clean
    directory or at nothing."""
    real = tmp_path / "real"
    _write(
        real, "databricks/001_post_sql_statements.json", json.dumps(_docs_recording())
    )
    assert _databricks_problems(real) == []
    linked = tmp_path / "linked"
    linked.symlink_to(real, target_is_directory=True)
    assert _databricks_problems(linked) == [".: is a symbolic link"]
    broken = tmp_path / "broken"
    broken.symlink_to(tmp_path / "nothing_here", target_is_directory=True)
    assert _databricks_problems(broken) == [".: is a symbolic link"]


def test_every_uuid_in_a_databricks_recording_is_read():
    """A UUID other than the fake's ids is named when one of the fake's ids
    comes before it."""
    found = "a UUID other than an allowed id"
    other = str(uuid.uuid4())
    alone = json.dumps({"client_id": databricks_fake.CLIENT_ID})
    assert harness.recording_problems(alone, DATABRICKS_FAKE_IDS) == []
    body = json.dumps({"client_id": databricks_fake.CLIENT_ID, "statement_id": other})
    assert found in harness.recording_problems(body, DATABRICKS_FAKE_IDS)


def test_every_uuid_in_a_recorded_databricks_file_is_read(tmp_path):
    """The same through a file under a root.  A file is searched with its keys
    sorted, so the fake's id is keyed to come first there too."""
    other = str(uuid.uuid4())
    recording = _docs_recording(client_id=databricks_fake.CLIENT_ID, statement_id=other)
    searched = json.dumps(recording, sort_keys=True)
    assert searched.index(databricks_fake.CLIENT_ID) < searched.index(other)
    _write(tmp_path, "databricks/001_post_sql_statements.json", json.dumps(recording))
    assert (
        "databricks/001_post_sql_statements.json: a UUID other than an allowed id"
        in _databricks_problems(tmp_path)
    )
