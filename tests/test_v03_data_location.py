"""Move a real SQLite database and its artifacts without permitting writes to the old copy."""

from pathlib import Path
import shutil
import sqlite3
from types import SimpleNamespace

import pytest

from conftest import final, handoff
from data_kratos.app import _locate_data, create_app, run_cli
from data_kratos.clients import web as web_client
from data_kratos.clients.web import Web
from data_kratos.contracts.codec import encode
from data_kratos.contracts.errors import Denied, Unavailable
from data_kratos.runtime.api import open_session, submit_request, upload_source
from data_kratos.storage.api import relocate


def test_moves_data_and_restarts_with_existing_answer_and_source(app, tmp_path):
    installation = tmp_path / "application"
    root, location = _locate_data(None, app.config_dir, installation)
    assert root == installation / "data"
    baseline = create_app(root, app.config_dir, transport=app.transport)
    baseline.data_location = location
    session = open_session(baseline)
    source = upload_source(baseline, session, "amounts.csv", b"amount\n90\n")
    app.transport.steps[:] = [lambda _: final(handoff("已保存原答。", {"kind": "text", "block": "b1"}, claim="none"))]
    state = submit_request(baseline, session, "原会话问题")
    exact_answer = f"/api/sessions/{session}/answers/{state['answer_id']}"
    original = Web(baseline).handle("GET", exact_answer, {}, b"")[1]
    target = tmp_path / "另一个盘符"
    route = "/api/data-location"
    web = Web(baseline)
    nonempty = tmp_path / "occupied"
    nonempty.mkdir()
    (nonempty / "note.txt").write_text("keep", encoding="utf8")
    assert web.handle("POST", route, {}, encode({"command_id": "occupied", "path": str(nonempty)}))[0] == 409
    assert web.handle("POST", route, {}, encode({"command_id": "nested", "path": str(root / "new")}))[0] == 400
    payload = encode({"command_id": "move-test", "path": str(target)})
    status, moved, _ = web.handle("POST", route, {}, payload)
    assert status == 200 and moved["restart_required"]
    assert web.handle("POST", route, {}, payload)[1] == moved
    with pytest.raises(Denied, match="迁移"):
        open_session(baseline)
    assert web.handle("GET", exact_answer, {}, b"")[0] == 403
    active, metadata = _locate_data(None, app.config_dir, installation)
    assert active == target and metadata.origin == "saved"
    after = create_app(active, app.config_dir, transport=app.transport)
    after.data_location = metadata
    reopened = Web(after)
    assert reopened.handle("GET", exact_answer, {}, b"")[1] == original
    fetched = reopened.handle("GET", f"/api/sessions/{session}/sources/{source['ref']}", {"limit": ["1"]}, b"")
    assert fetched[1]["rows"] == [[90]]
    later = open_session(after)
    another = upload_source(after, later, "later.csv", b"amount\n120\n")
    assert reopened.handle("GET", route, {}, b"")[1]["old_copy"]["path"] == str(root)
    assert Path(root / "kratos.db").is_file()
    cleanup = "/api/data-location/cleanup"
    assert reopened.handle("POST", cleanup, {}, encode({"path": str(target)}))[0] == 409
    protected = root / "unrelated.txt"
    protected.write_text("keep", encoding="utf8")
    assert reopened.handle("POST", cleanup, {}, encode({"path": str(root)}))[0] == 409
    assert protected.read_text(encoding="utf8") == "keep"
    protected.unlink()
    assert reopened.handle("POST", cleanup, {}, encode({"path": str(root)}))[1]["cleaned"]
    assert not root.exists()
    assert reopened.handle("GET", exact_answer, {}, b"")[1] == original
    assert reopened.handle("GET", f"/api/sessions/{later}/sources/{another['ref']}", {}, b"")[1]["rows"] == [[120]]


@pytest.mark.parametrize("failure", ["missing", "corrupt", "old_changed", "history", "interrupted"])
def test_cleanup_preserves_the_old_copy_until_reopened_history_and_artifacts_are_readable(app, tmp_path, monkeypatch, failure):
    installation = tmp_path / "installation"
    origin, location = _locate_data(None, app.config_dir, installation)
    baseline = create_app(origin, app.config_dir, transport=app.transport)
    baseline.data_location = location
    session = open_session(baseline)
    source = upload_source(baseline, session, "original.csv", b"amount\n35\n")
    app.transport.steps[:] = [lambda _: final(handoff("原答。", {"kind": "text", "block": "b1"}, claim="none"))]
    answer = submit_request(baseline, session, "原问")["answer_id"]
    target = tmp_path / "target"
    baseline.move_data({"command_id": "move", "path": str(target)})
    active, location = _locate_data(None, app.config_dir, installation)
    digest = source["sha256"]
    relative = Path("artifacts", digest[:2], digest)
    original = origin / relative
    copied = target / relative
    original_bytes = original.read_bytes()
    cleanup = "/api/data-location/cleanup"
    payload = encode({"path": str(origin)})
    if failure == "interrupted":
        reopened = create_app(active, app.config_dir)
        reopened.data_location = location
        unlink = Path.unlink

        def interrupt(path, *args, **kwargs):
            if path.name == digest and ".kratos-cleanup-" in path.parent.parent.parent.name:
                raise OSError("interrupted cleanup")
            return unlink(path, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(Path, "unlink", interrupt)
            assert Web(reopened).handle("POST", cleanup, {}, payload)[0] == 404
        [quarantine] = origin.parent.glob(f"{origin.name}.kratos-cleanup-*")
        original = quarantine / relative
    if failure in ("missing", "interrupted"):
        copied.unlink()
    elif failure == "corrupt":
        copied.write_bytes(b"bad artifact")
    elif failure == "old_changed":
        original.write_bytes(b"external update")
    else:
        with sqlite3.connect(target / "kratos.db") as conn:
            conn.execute("DELETE FROM answers WHERE answer_id = ?", (answer,))

    after = create_app(active, app.config_dir)
    after.data_location = location
    web = Web(after)
    assert web.handle("GET", "/api/data-location", {}, b"")[1]["old_copy"] is None
    if failure in ("missing", "interrupted"):
        view = f"/api/sessions/{session}/sources/{source['ref']}"
        assert web.handle("GET", view, {}, b"")[0] == 404
    assert web.handle("POST", cleanup, {}, payload)[0] >= 400
    assert original.read_bytes() == (b"external update" if failure == "old_changed" else original_bytes)
    if failure == "interrupted":
        copied.write_bytes(original_bytes)
        assert web.handle("POST", cleanup, {}, payload)[1]["cleaned"]
        assert not quarantine.exists()


def test_recovers_published_migration_if_locator_write_was_interrupted(app, tmp_path):
    installation = tmp_path / "application"
    root, location = _locate_data(None, app.config_dir, installation)
    baseline = create_app(root, app.config_dir, transport=app.transport)
    session = open_session(baseline)
    upload_source(baseline, session, "real.csv", b"amount\n31\n")
    target = tmp_path / "target"
    relocate(baseline.store, target, "before-pointer")
    assert not location.locator.exists()
    recovered, metadata = _locate_data(None, app.config_dir, installation)
    assert recovered == target and metadata.locator.is_file()
    (target / "kratos.db").rename(target / "unavailable.db")
    with pytest.raises(Unavailable, match="不可访问"):
        _locate_data(None, app.config_dir, installation)


def test_reopens_existing_library_from_a_changed_mount_without_creating_a_new_one(app, tmp_path, monkeypatch, capsys):
    installation = tmp_path / "application"
    root, location = _locate_data(None, app.config_dir, installation)
    original = create_app(root, app.config_dir)
    original.data_location = location
    sid = open_session(original)
    destination = tmp_path / "first mount"
    original.move_data({"command_id": "test-remount", "path": str(destination)})
    mounted = tmp_path / "second mount"
    destination.rename(mounted)
    previous = location.locator.read_bytes()
    cli = ["--config-dir", str(app.config_dir), "--install-root", str(installation), "serve"]
    assert run_cli(cli) == 1
    assert "start.bat --reopen-data-dir" in capsys.readouterr().out

    def serve(reopened, *_port, **_browser):
        assert reopened.store.root == mounted
        assert reopened.location_status()["source"] == "explicit"
        code, sessions, _ = Web(reopened).handle("GET", "/api/sessions", {}, b"")
        assert code == 200 and [session["session_id"] for session in sessions] == [sid]
        return 0

    monkeypatch.setattr(web_client, "serve", serve)
    assert run_cli([*cli, "--reopen-data-dir", str(mounted)]) == 0
    assert run_cli([*cli, "--reopen-data-dir", str(root)]) == 1
    assert run_cli([*cli, "--reopen-data-dir", str(destination)]) == 1
    assert not destination.exists() and location.locator.read_bytes() == previous


def test_retries_interrupted_copy_without_publishing_partial_data(app, tmp_path, monkeypatch):
    installation = tmp_path / "application"
    origin, location = _locate_data(None, app.config_dir, installation)
    baseline = create_app(origin, app.config_dir, transport=app.transport)
    baseline.data_location = location
    sid = open_session(baseline)
    upload_source(baseline, sid, "real.csv", b"amount\n31\n")
    destination = tmp_path / "retry-target"
    web = Web(baseline)
    payload = encode({"command_id": "retry", "path": str(destination)})
    with monkeypatch.context() as low_disk:
        low_disk.setattr(shutil, "disk_usage", lambda *_: SimpleNamespace(free=0))
        code, result, _ = web.handle("POST", "/api/data-location", {}, payload)
        assert code == 404 and "可用空间不足" in result["detail"]
    assert not (destination / "kratos.db").exists() and not location.locator.exists()

    def interrupted(_source, partial):
        partial.write_bytes(b"interrupted")
        raise OSError("interrupted copy")
    with monkeypatch.context() as stopped:
        stopped.setattr(shutil, "copyfile", interrupted)
        assert web.handle("POST", "/api/data-location", {}, payload)[0] == 404
    assert open_session(baseline) != sid
    with pytest.raises(Unavailable, match="尚未完成迁移"):
        create_app(destination, app.config_dir)
    assert web.handle("POST", "/api/data-location", {}, payload)[0] == 200
    active, _ = _locate_data(None, app.config_dir, installation)
    assert active == destination
