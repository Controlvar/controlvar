"""The data directory: what the relay keeps on disk, and what it reads back.

A relay with ``RELAY_DATA_DIR`` writes each document it gets, with its ETag and
the time the server confirmed it, and reads them back when it starts, so that
a relay restarted while the server is down answers as before, its age counted
from the stored time.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import stat
from pathlib import Path
from typing import Any, List

import httpx
import pytest
from controlvar_relay import store as store_module
from controlvar_relay.polls import KEY_REFUSED_401
from controlvar_relay.store import FILE_IGNORED, Store

pytestmark = [pytest.mark.unit]


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    path = tmp_path / "relay-data"
    path.mkdir(mode=0o700)
    os.chmod(path, 0o700)
    return path


def names(directory: Path) -> List[str]:
    return sorted(p.name for p in directory.iterdir())


def down(request: Any) -> Any:
    raise httpx.ConnectError("connection refused", request=request)


def local_check(app: Any, call: Any, tools: Any) -> Any:
    return call(
        app,
        "GET",
        b"/api/v1/feature-flags/evaluate/str-contains-0?user_id=user-1",
        headers=[("X-API-Key", tools.CLIENT_KEY)],
    )


def test_each_document_is_kept_in_a_file_of_mode_0600_named_by_kind_schema_and_tag(
    relay, upstream, documents, data_dir, tools
):
    app = relay(RELAY_DATA_DIR=str(data_dir))
    tools.run(app.poller.poll_once)
    tag = hashlib.sha256(f"{tools.API_URL}\n{tools.SERVER_KEY}".encode()).hexdigest()[
        :16
    ]
    assert names(data_dir) == [f"keys-{tag}.json", f"ruleset-1-{tag}.json"]
    for name in names(data_dir):
        info = os.stat(data_dir / name)
        assert stat.S_IMODE(info.st_mode) == 0o600, (name, oct(info.st_mode))
        assert stat.S_ISREG(info.st_mode)
    kept = json.loads((data_dir / f"ruleset-1-{tag}.json").read_text(encoding="utf-8"))
    assert kept["document"] == documents.ruleset
    assert kept["etag"] == f'"{documents.ruleset["version"]}"'
    assert kept["kind"] == "ruleset"
    # The name is the server URL and key's tag, never the key or its hash.
    for name in names(data_dir):
        assert tools.SERVER_KEY not in name
        assert hashlib.sha256(tools.SERVER_KEY.encode()).hexdigest()[:16] not in name


def test_files_are_written_under_any_umask_as_0600(
    relay, upstream, documents, data_dir, tools
):
    old = os.umask(0)
    try:
        app = relay(RELAY_DATA_DIR=str(data_dir))
        tools.run(app.poller.poll_once)
    finally:
        os.umask(old)
    assert {stat.S_IMODE(os.stat(data_dir / n).st_mode) for n in names(data_dir)} == {
        0o600
    }


def test_without_a_data_directory_nothing_is_written(
    relay, upstream, documents, tools, tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    app = relay()
    tools.run(app.poller.poll_once)
    assert app.poller.store is None
    assert names(tmp_path) == []


def test_a_relay_restarted_while_the_server_is_down_answers_from_its_files(
    relay, upstream, documents, data_dir, call, tools
):
    clock = tools.FakeClock()
    first = relay(clock=clock.clock(), RELAY_DATA_DIR=str(data_dir))
    tools.run(first.poller.poll_once)
    before = local_check(first, call, tools)

    clock.advance(7200)
    clock.mono = 5.0  # a new process: its monotonic clock starts again
    upstream.reply = down
    second = relay(clock=clock.clock(), RELAY_DATA_DIR=str(data_dir))
    assert second.poller.ruleset.age(second.clock) == 7200
    assert second.poller.keys.age(second.clock) == 7200
    tools.run(second.poller.poll_once)
    upstream.requests.clear()
    after = local_check(second, call, tools)
    assert (after.status, after.body) == (before.status, before.body)
    assert upstream.requests == []


def test_a_304_rewrites_the_stored_time(relay, upstream, documents, data_dir, tools):
    clock = tools.FakeClock()
    app = relay(clock=clock.clock(), RELAY_DATA_DIR=str(data_dir))
    tools.run(app.poller.poll_once)
    clock.advance(30)
    tools.run(app.poller.poll_once)
    for name in names(data_dir):
        kept = json.loads((data_dir / name).read_text(encoding="utf-8"))
        assert kept["confirmed_at"] == clock.now


def test_a_write_cut_off_before_the_rename_leaves_the_old_file(
    relay, upstream, documents, data_dir, tools, monkeypatch
):
    clock = tools.FakeClock()
    app = relay(clock=clock.clock(), RELAY_DATA_DIR=str(data_dir))
    tools.run(app.poller.poll_once)
    old = {name: (data_dir / name).read_bytes() for name in names(data_dir)}

    def cut(*args):
        raise OSError("disk full")

    monkeypatch.setattr(store_module.os, "replace", cut)
    clock.advance(30)
    tools.run(app.poller.poll_once)
    monkeypatch.undo()
    assert {name: (data_dir / name).read_bytes() for name in names(data_dir)} == old
    restarted = relay(clock=clock.clock(), RELAY_DATA_DIR=str(data_dir))
    assert restarted.poller.usable() is not None


def ignored_on_start(relay: Any, data_dir: Path, caplog: Any) -> Any:
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="controlvar_relay"):
        app = relay(RELAY_DATA_DIR=str(data_dir))
    return app, [r.getMessage() for r in caplog.records]


def ruleset_file(data_dir: Path) -> Path:
    return next(p for p in data_dir.iterdir() if p.name.startswith("ruleset-"))


@pytest.mark.parametrize(
    "spoil",
    [
        lambda p: p.write_bytes(p.read_bytes()[:100]),
        lambda p: p.write_bytes(b"\xff" * 10),
        lambda p: p.write_text(
            json.dumps({"kind": "ruleset", "document": {}}), encoding="utf-8"
        ),
        lambda p: p.write_text(
            json.dumps(
                {"kind": "keys", "etag": None, "confirmed_at": 1, "document": {}}
            ),
            encoding="utf-8",
        ),
        lambda p: p.write_text(
            json.dumps(
                {"kind": "ruleset", "etag": None, "confirmed_at": "now", "document": {}}
            ),
            encoding="utf-8",
        ),
        lambda p: os.chmod(p, 0o644),
        lambda p: os.chmod(p, 0o640),
    ],
    ids=[
        "truncated",
        "not UTF-8",
        "no time",
        "another kind",
        "a time that is not a number",
        "mode 0644",
        "mode 0640",
    ],
)
def test_a_file_the_relay_cannot_use_is_named_in_the_log_and_ignored(
    relay, upstream, documents, data_dir, tools, caplog, spoil
):
    app = relay(RELAY_DATA_DIR=str(data_dir))
    tools.run(app.poller.poll_once)
    path = ruleset_file(data_dir)
    spoil(path)
    upstream.reply = down
    restarted, lines = ignored_on_start(relay, data_dir, caplog)
    assert restarted.poller.ruleset is None and restarted.poller.keys is not None
    assert lines == [f"{FILE_IGNORED} ({path.name})"]
    assert restarted.poller.usable() is None


def test_a_file_another_user_owns_is_ignored(
    relay, upstream, documents, data_dir, tools, caplog, monkeypatch
):
    """The owner is read from the open file and compared with the relay's
    effective user: here the relay runs as another user than the files'."""
    from controlvar_relay.app import create_app
    from controlvar_relay.settings import Settings

    app = relay(RELAY_DATA_DIR=str(data_dir))
    tools.run(app.poller.poll_once)
    settings = Settings.from_environ(tools.environ(RELAY_DATA_DIR=str(data_dir)))
    owner = os.geteuid()
    monkeypatch.setattr(store_module.os, "geteuid", lambda: owner + 1)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="controlvar_relay"):
        restarted = create_app(settings, transport=upstream.transport)
    assert (restarted.poller.keys, restarted.poller.ruleset) == (None, None)
    assert sorted(r.getMessage() for r in caplog.records) == sorted(
        f"{FILE_IGNORED} ({name})" for name in names(data_dir)
    )


def test_a_link_in_place_of_a_file_is_not_followed(
    relay, upstream, documents, data_dir, tools, caplog, tmp_path
):
    app = relay(RELAY_DATA_DIR=str(data_dir))
    tools.run(app.poller.poll_once)
    path = ruleset_file(data_dir)
    elsewhere = tmp_path / "elsewhere.json"
    os.replace(path, elsewhere)
    os.symlink(elsewhere, path)
    restarted, lines = ignored_on_start(relay, data_dir, caplog)
    assert restarted.poller.ruleset is None
    assert lines == [f"{FILE_IGNORED} ({path.name})"]


def test_a_fifo_in_place_of_a_file_does_not_hold_the_start(
    relay, upstream, documents, data_dir, tools, caplog
):
    app = relay(RELAY_DATA_DIR=str(data_dir))
    tools.run(app.poller.poll_once)
    path = ruleset_file(data_dir)
    path.unlink()
    os.mkfifo(path, 0o600)
    restarted, lines = ignored_on_start(relay, data_dir, caplog)
    assert restarted.poller.ruleset is None
    assert lines == [f"{FILE_IGNORED} ({path.name})"]


def test_a_stored_time_still_to_come_makes_the_file_unusable(
    relay, upstream, documents, data_dir, tools, caplog
):
    clock = tools.FakeClock()
    app = relay(clock=clock.clock(), RELAY_DATA_DIR=str(data_dir))
    tools.run(app.poller.poll_once)
    clock.now -= 60
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="controlvar_relay"):
        restarted = relay(clock=clock.clock(), RELAY_DATA_DIR=str(data_dir))
    assert (restarted.poller.keys, restarted.poller.ruleset) == (None, None)
    assert len(caplog.records) == 2


def test_another_key_or_server_finds_none_of_the_files(
    relay, upstream, documents, data_dir, tools
):
    """A staging relay restarted over a production relay's directory, while
    the server is down, serves nothing from it: the files are tagged by the
    server's URL and the relay's key."""
    app = relay(RELAY_DATA_DIR=str(data_dir))
    tools.run(app.poller.poll_once)
    upstream.reply = down
    staging = relay(
        RELAY_DATA_DIR=str(data_dir), CONTROLVAR_SERVER_KEY="staging-relay-key"
    )
    assert (staging.poller.keys, staging.poller.ruleset) == (None, None)
    other = relay(
        RELAY_DATA_DIR=str(data_dir), CONTROLVAR_API_URL="http://other.internal:8000"
    )
    assert (other.poller.keys, other.poller.ruleset) == (None, None)
    same = relay(RELAY_DATA_DIR=str(data_dir))
    assert same.poller.usable() is not None


def test_the_relays_key_refused_deletes_its_files(
    relay, upstream, documents, data_dir, tools
):
    app = relay(RELAY_DATA_DIR=str(data_dir))
    tools.run(app.poller.poll_once)
    assert len(names(data_dir)) == 2
    upstream.reply = lambda request: httpx.Response(
        401, json={"detail": "Invalid API Key"}
    )
    tools.run(app.poller.poll_once)
    assert app.poller.last_error == KEY_REFUSED_401
    assert names(data_dir) == []


def test_a_dropped_ruleset_deletes_its_file_only(
    relay, upstream, documents, data_dir, tools
):
    app = relay(RELAY_DATA_DIR=str(data_dir))
    tools.run(app.poller.poll_once)
    documents.ruleset = {
        "schema": 2,
        "bucketing": "md5-mod100-v1",
        "version": "v2",
        "flags": [],
    }
    tools.run(app.poller.poll_once)
    assert [n.split("-")[0] for n in names(data_dir)] == ["keys"]


def test_another_relays_files_in_the_same_directory_are_left_alone(
    relay, upstream, documents, data_dir, tools
):
    other = Store(str(data_dir), "http://other.internal:8000", "other-key")
    other.write("ruleset", 1, {"schema": 1}, None, 1.0)
    app = relay(RELAY_DATA_DIR=str(data_dir))
    tools.run(app.poller.poll_once)
    upstream.reply = lambda request: httpx.Response(403, json={"detail": "x"})
    tools.run(app.poller.poll_once)
    assert names(data_dir) == [other.name("ruleset", 1)]
