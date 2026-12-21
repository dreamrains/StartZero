"""Move a real SQLite database and its artifacts without permitting writes to the old copy."""

from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
from types import SimpleNamespace

import pytest

from conftest import final, handoff, verdict
from data_kratos.app import _locate_data, create_app, run_cli
from data_kratos.clients import web as web_client
from data_kratos.clients.web import Web
from data_kratos.contracts.codec import encode
from data_kratos.contracts.errors import Denied, Unavailable
from data_kratos.runtime.api import answer_confirmation, create_project, open_session, submit_request, upload_source
from data_kratos.storage.api import list_model_calls, read_card, relocate
from test_t13_confirmation import BOTH, FINAL_85, compute, waiting_for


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


@pytest.mark.parametrize("legacy_marker", [False, True])
def test_cleanup_requires_original_projects_and_allows_later_project_activity(app, tmp_path, legacy_marker):
    installation = tmp_path / "installation"
    origin, location = _locate_data(None, app.config_dir, installation)
    baseline = create_app(origin, app.config_dir)
    baseline.data_location = location
    empty = create_project(baseline, "empty-project", "原空项目")
    occupied = create_project(baseline, "occupied-project", "原会话项目")
    session = open_session(baseline, project_id=occupied["project_id"], command_id="open-occupied")
    target = tmp_path / "target"
    baseline.move_data({"command_id": "move-projects", "path": str(target)})
    if legacy_marker:
        path = target / ".kratos-relocation.json"
        marker = json.loads(path.read_bytes())
        del marker["history"]["projects"]
        path.write_bytes(encode(marker))
    with closing(sqlite3.connect(target / "kratos.db")) as conn, conn:
        rowid, created_at = conn.execute("SELECT rowid, created_at FROM projects WHERE project_id = ?",
                                        (empty["project_id"],)).fetchone()
        conn.execute("DELETE FROM projects WHERE project_id = ?", (empty["project_id"],))
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

    active, metadata = _locate_data(None, app.config_dir, installation)
    cold = create_app(active, app.config_dir)
    cold.data_location = metadata
    web = Web(cold)
    cleanup = "/api/data-location/cleanup"
    payload = encode({"path": str(origin)})
    assert [project["project_id"] for project in web.handle("GET", "/api/projects", {}, b"")[1]] == [occupied["project_id"]]
    assert web.handle("GET", "/api/data-location", {}, b"")[1]["old_copy"] is None
    assert web.handle("POST", cleanup, {}, payload)[0] == 409
    with closing(sqlite3.connect((origin / "kratos.db").as_uri() + "?mode=ro", uri=True)) as conn:
        assert conn.execute("SELECT name FROM projects WHERE project_id = ?", (empty["project_id"],)).fetchone() == (empty["name"],)

    with closing(sqlite3.connect(target / "kratos.db")) as conn, conn:
        conn.execute("INSERT INTO projects(rowid, project_id, name, created_at) VALUES (?, ?, ?, ?)",
                     (rowid, empty["project_id"], "不是原名称", created_at))
    assert web.handle("POST", cleanup, {}, payload)[0] == 409
    with closing(sqlite3.connect(target / "kratos.db")) as conn, conn:
        conn.execute("UPDATE projects SET name = ? WHERE project_id = ?", (empty["name"], empty["project_id"]))
    added = create_project(cold, "added-project", "搬迁后项目")
    assert web.handle("POST", f"/api/sessions/{session}/project", {}, encode({
        "command_id": "move-session", "project_id": added["project_id"], "expected_project_id": occupied["project_id"],
    }))[0] == 200
    assert web.handle("GET", "/api/data-location", {}, b"")[1]["old_copy"]["path"] == str(origin)
    # Explicit removal must preserve the immutable creation record, unlike the missing row above.
    assert web.handle("POST", f"/api/sessions/{session}/project", {}, encode({
        "command_id": "before-remove", "project_id": occupied["project_id"], "expected_project_id": added["project_id"],
    }))[0] == 200
    remove = f"/api/projects/{occupied['project_id']}/remove"
    assert web.handle("POST", remove, {}, encode({"command_id": "remove-old"}))[1]["unassigned"] == 1
    assert web.handle("GET", "/api/data-location", {}, b"")[1]["old_copy"]["path"] == str(origin)
    assert web.handle("POST", f"/api/sessions/{session}/project", {}, encode({
        "command_id": "after-remove", "project_id": added["project_id"], "expected_project_id": None,
    }))[0] == 200
    assert web.handle("POST", cleanup, {}, payload)[1]["cleaned"] and not origin.exists()
    assert {item["name"] for item in web.handle("GET", "/api/projects", {}, b"")[1]} == {empty["name"], added["name"]}
    [current] = web.handle("GET", "/api/sessions", {}, b"")[1]
    assert (current["session_id"], current["project_id"]) == (session, added["project_id"])


@pytest.mark.parametrize("legacy_marker", [False, True])
@pytest.mark.parametrize("outcome", ["missing", "moved_out", "moved", "missing_after_move"])
def test_cleanup_preserves_copied_assignments_and_accepts_later_moves(app, tmp_path, outcome, legacy_marker):
    origin, location = _locate_data(None, app.config_dir, tmp_path / "installation")
    baseline = create_app(origin, app.config_dir)
    baseline.data_location = location
    original = create_project(baseline, "first-project", "原项目")["project_id"]
    other = create_project(baseline, "second-project", "另一项目")["project_id"]
    session = open_session(baseline, project_id=original, command_id="open-with-project")
    target = tmp_path / "target"
    baseline.move_data({"command_id": "move-library", "path": str(target)})
    if legacy_marker:
        path = target / ".kratos-relocation.json"
        marker = json.loads(path.read_bytes())
        for key in ("session_projects", "project_commands"):
            del marker["history"][key]
        path.write_bytes(encode(marker))
    active, metadata = _locate_data(None, app.config_dir, tmp_path / "installation")
    after = create_app(active, app.config_dir)
    after.data_location = metadata
    web = Web(after)
    route = f"/api/sessions/{session}/project"

    def move(command, previous, project):
        payload = encode({"command_id": command, "project_id": project, "expected_project_id": previous})
        assert web.handle("POST", route, {}, payload)[0] == 200

    if outcome != "missing":
        move("remove", original, None)
    if outcome in ("moved", "missing_after_move"):
        move("assign", None, other)
    if outcome in ("missing", "missing_after_move"):
        with closing(sqlite3.connect(target / "kratos.db")) as conn, conn:
            conn.execute("DELETE FROM session_projects WHERE session_id = ?", (session,))
            assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    else:
        open_session(after, project_id=original, command_id="new-session-after-move")

    cold = create_app(active, app.config_dir)
    cold.data_location = metadata
    web = Web(cold)
    sessions = web.handle("GET", "/api/sessions", {}, b"")[1]
    assert next(row for row in sessions if row["session_id"] == session)["project_id"] == (
        other if outcome == "moved" else None)
    cleanup = "/api/data-location/cleanup"
    payload = encode({"path": str(origin)})
    previous = web.handle("GET", "/api/data-location", {}, b"")[1]["old_copy"]
    if outcome in ("missing", "missing_after_move"):
        assert previous is None
        assert web.handle("POST", cleanup, {}, payload)[0] == 409
        with closing(sqlite3.connect((origin / "kratos.db").as_uri() + "?mode=ro", uri=True)) as conn:
            assert conn.execute("SELECT project_id FROM session_projects WHERE session_id = ?",
                                (session,)).fetchone() == (original,)
    else:
        assert previous["path"] == str(origin)
        assert web.handle("POST", cleanup, {}, payload)[1]["cleaned"]
        assert not origin.exists()


@pytest.mark.parametrize(("outcome", "legacy_marker"), [
    ("missing_card", False), ("missing_card", True), ("missing_attempt", False),
    ("inconsistent_card", False), ("answered", False), ("answered", True), ("cancelled", False),
])
def test_moved_confirmation_must_be_recoverable_before_cleanup(app, tmp_path, outcome, legacy_marker):
    installation = tmp_path / "installation"
    origin, location = _locate_data(None, app.config_dir, installation)
    baseline = create_app(origin, app.config_dir, transport=app.transport)
    baseline.data_location = location
    session, waiting = waiting_for(baseline)
    card_id, attempt_id, request_id = (waiting[key] for key in ("card_id", "attempt_id", "request_id"))
    original = read_card(baseline.store, card_id)
    target = tmp_path / "target"
    baseline.move_data({"command_id": "move-card", "path": str(target)})
    if legacy_marker:
        path = target / ".kratos-relocation.json"
        marker = json.loads(path.read_bytes())
        for table in ("attempts", "cards"):
            marker["history"].pop(table, None)
        path.write_bytes(encode(marker))
    moved, metadata = _locate_data(None, app.config_dir, installation)
    base = f"/api/sessions/{session}"
    reply = f"{base}/cards/{card_id}/answer"
    cleanup = "/api/data-location/cleanup"
    payload = encode({"path": str(origin)})
    answer_payload = encode({"answers": BOTH})
    after = create_app(moved, app.config_dir, transport=app.transport)
    after.data_location = metadata
    web = Web(after)
    [turn] = web.handle("GET", f"{base}/turns", {}, b"")[1]
    assert (turn["request_id"], turn["attempt_id"], turn["card"]["card_id"]) == (request_id, attempt_id, card_id)
    assert read_card(after.store, card_id) == original
    assert web.handle("GET", "/api/data-location", {}, b"")[1]["old_copy"]["path"] == str(origin)

    if outcome in ("answered", "cancelled"):
        if outcome == "answered":
            app.transport.steps[:] = [compute(), FINAL_85, lambda _: verdict("b1")]
            resumed = answer_confirmation(after, session, card_id, BOTH)
            assert (resumed["request_id"], resumed["attempt_id"], resumed["state"]) == (request_id, attempt_id, "committed")
            answer = web.handle("GET", f"{base}/answers/{resumed['answer_id']}", {}, b"")[1]
            assert answer["product_views"][0]["meta"]["value"] == 85
        else:
            status, cancelled, _ = web.handle("POST", f"{base}/runs/{attempt_id}/cancel", {}, b"")
            assert (status, cancelled["attempt_id"], cancelled["state"]) == (200, attempt_id, "cancelled")
        assert read_card(after.store, card_id)["state"] == outcome
        calls = list_model_calls(after.store, session)
        assert web.handle("GET", "/api/data-location", {}, b"")[1]["old_copy"]["path"] == str(origin)
        assert web.handle("POST", cleanup, {}, payload)[1]["cleaned"] and not origin.exists()
        code, replay, _ = web.handle("POST", reply, {}, answer_payload)
        assert code == 200 and replay["attempt_id"] == attempt_id
        assert replay["state"] == ("committed" if outcome == "answered" else "cancelled")
        assert list_model_calls(after.store, session) == calls
        return

    with closing(sqlite3.connect(target / "kratos.db")) as conn, conn:
        if outcome == "missing_card":
            conn.execute("DELETE FROM cards WHERE card_id = ?", (card_id,))
        elif outcome == "missing_attempt":
            conn.execute("DELETE FROM attempts WHERE attempt_id = ?", (attempt_id,))
        else:
            conn.execute("UPDATE cards SET state = 'cancelled' WHERE card_id = ?", (card_id,))
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    cold = create_app(moved, app.config_dir, transport=app.transport)
    cold.data_location = metadata
    web = Web(cold)
    if outcome == "missing_card":
        [turn] = web.handle("GET", f"{base}/turns", {}, b"")[1]
        assert turn["state"] == "awaiting_confirmation" and turn["card"] is None
        assert web.handle("POST", reply, {}, answer_payload)[0] == 404
    assert web.handle("GET", "/api/data-location", {}, b"")[1]["old_copy"] is None
    assert web.handle("POST", cleanup, {}, payload)[0] == 409
    with closing(sqlite3.connect((origin / "kratos.db").as_uri() + "?mode=ro", uri=True)) as conn:
        assert conn.execute("SELECT state, attempt_id FROM cards WHERE card_id = ?", (card_id,)).fetchone() == ("pending", attempt_id)


@pytest.mark.parametrize("changed", [False, True])
def test_interrupted_cleanup_checks_the_remaining_originals(app, tmp_path, monkeypatch, changed):
    installation = tmp_path / "installation"
    origin, location = _locate_data(None, app.config_dir, installation)
    baseline = create_app(origin, app.config_dir)
    baseline.data_location = location
    session = open_session(baseline)
    sources = [upload_source(baseline, session, f"part{n}.csv", f"amount\n{n}\n".encode()) for n in (7, 14)]
    target = tmp_path / "target"
    baseline.move_data({"command_id": "move-partial", "path": str(target)})
    moved, metadata = _locate_data(None, app.config_dir, installation)
    after = create_app(moved, app.config_dir)
    after.data_location = metadata
    cleanup = "/api/data-location/cleanup"
    payload = encode({"path": str(origin)})
    unlink = Path.unlink
    removed = []

    def interrupt(path, *args, **kwargs):
        if path.is_relative_to(tmp_path) and path.parent.parent.name == "artifacts" and ".kratos-cleanup-" in path.parent.parent.parent.name:
            if removed:
                raise OSError("interrupted after first artifact")
            removed.append(path)
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", interrupt)
        assert Web(after).handle("POST", cleanup, {}, payload)[0] == 404
    [deleted] = removed
    assert not deleted.exists()
    quarantine = deleted.parent.parent.parent
    [remaining] = [file for file in (quarantine / "artifacts").glob("*/*") if file.is_file()]
    original = remaining.read_bytes()
    if changed:
        remaining.write_bytes(b"amount\n88\n")
    cold = create_app(moved, app.config_dir)
    cold.data_location = metadata
    web = Web(cold)
    if changed:
        assert web.handle("GET", "/api/data-location", {}, b"")[1]["old_copy"] is None
        assert web.handle("POST", cleanup, {}, payload)[0] >= 400
        assert remaining.read_bytes() == b"amount\n88\n"
        remaining.write_bytes(original)
    assert web.handle("GET", "/api/data-location", {}, b"")[1]["old_copy"]["path"] == str(origin)
    assert web.handle("POST", cleanup, {}, payload)[1]["cleaned"]
    assert not quarantine.exists()
    for source, amount in zip(sources, (7, 14)):
        assert web.handle("GET", f"/api/sessions/{session}/sources/{source['ref']}", {}, b"")[1]["rows"] == [[amount]]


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
