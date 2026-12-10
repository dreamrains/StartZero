"""Actual SQLite/file row pairs, immutable versions and independent downloads."""

import csv
from contextlib import closing
import io
import sqlite3

from openpyxl import load_workbook
import pytest

from data_kratos.contracts.errors import Conflict, Invalid
from data_kratos.evidence import _table_exports
from data_kratos.runtime._tools import run_analysis
from data_kratos.runtime.api import upload_source
from data_kratos.storage.api import read_execution
from test_v03_multi import table, web_app


FORMATS = ["csv", "xlsx", "json"]


def join_call(left, right, how="outer", **args):
    return {"mode": "method", "method": "join.tables@1", "inputs": [
        {"name": "L", "ref": left}, {"name": "R", "ref": right},
    ], "args": {"left": "L", "right": "R", "keys": ["k"], "how": how, **args}}


def join_inputs(app, web, route, path):
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("CREATE TABLE l(k INTEGER, note TEXT)")
        conn.executemany("INSERT INTO l VALUES (?,?)", [(1, "left"), (2, "first"), (2, "second")])
    source = web.post(f"{route}/sources", params={"filename": "left.db"}, content=path.read_bytes()).json()
    snapshot = web.post(f"{route}/sources/{source['ref']}/query", json={
        "command_id": "left-once", "name": "left_snapshot", "sql": "SELECT k,note FROM l ORDER BY rowid",
    }).json()
    file = upload_source(app, route.rsplit("/", 1)[1], "right.csv", b"k,note\n2,match\n3,right\n")
    return source["ref"], snapshot["ref"], file["ref"]


def call_context(session):
    return {"session_id": session, "attempt_id": "att_join", "request_id": "req_join", "facts": {}}


def test_sqlite_file_join_modes_and_actual_formats(app, tmp_path):
    with web_app(app) as web:
        context = call_context(web.post("/api/sessions").json()["session_id"])
        route = f"/api/sessions/{context['session_id']}"
        database, left, right = join_inputs(app, web, route, tmp_path / "left.db")
        for how, pairs in {
            "inner": [[2, 1], [3, 1]],
            "left": [[1, None], [2, 1], [3, 1]],
            "right": [[2, 1], [3, 1], [None, 2]],
            "outer": [[1, None], [2, 1], [3, 1], [None, 2]],
        }.items():
            opts = {"save_as": "joined", "formats": FORMATS} if how == "outer" else {}
            packet = run_analysis(app, context, join_call(left, right, how, **opts), f"call_{how}")
            assert packet["status"] == "completed", packet
            joined = table(packet)
            assert joined["row_count"] == len(pairs) and joined["columns"] == ["k", "note_x", "note_y"]
            receipt = read_execution(app.store, packet["execution_id"])["receipt"]
            assert receipt["effects"]["row_pairs"] == pairs
            assert [receipt["sample"][side]["input_rows"] for side in ("left", "right")] == [3, 2]
            assert [receipt["sample"][side]["matched_input_rows"] for side in ("left", "right")] == [2, 1]
            assert receipt["sample"]["right"]["repeated_matches"] == 1
            assert ("saved_ref" in joined) == (how == "outer")
        assert joined["preview"] == [[1, "left", None], [2, "first", "match"],
                                      [2, "second", "match"], [3, None, "right"]]
        assert web.get(f"{route}/results/{joined['saved_ref']}").json()["ref"] == joined["ref"]
        downloads = {fmt: web.get(f"{route}/results/{joined['ref']}/files/{fmt}") for fmt in FORMATS}
        assert all(response.is_success for response in downloads.values())
        assert list(csv.reader(io.StringIO(downloads["csv"].content.decode("utf-8-sig"))))[-1] == ["3", "", "right"]
        workbook = load_workbook(io.BytesIO(downloads["xlsx"].content), read_only=True)
        try:
            assert list(workbook.active.values)[1:] == [tuple(row) for row in joined["preview"]]
        finally:
            workbook.close()
        assert downloads["json"].json()["rows"] == joined["preview"]
        independent = run_analysis(app, context, {"mode": "export", "inputs": [{"name": "R", "ref": right}],
                                                   "formats": FORMATS}, "right-only")["results"][0]
        assert web.post(f"{route}/sources/{database}/revoke").is_success
        assert [web.get(f"{route}/results/{joined['ref']}/files/{fmt}").status_code for fmt in FORMATS] == [403] * 3
        assert [web.get(f"{route}/results/{independent['ref']}/files/{fmt}").status_code for fmt in FORMATS] == [200] * 3


def test_null_and_typed_keys_named_replacement_and_failed_format(app, monkeypatch):
    with web_app(app) as web:
        context = call_context(web.post("/api/sessions").json()["session_id"])
        session = context["session_id"]
        route = f"/api/sessions/{session}"
        left = upload_source(app, session, "left.csv", b"k,x\n,a\n2,b\n")["ref"]
        right = upload_source(app, session, "right.csv", b"j,x\n,z\n2,y\n")["ref"]
        bad = upload_source(app, session, "bad.json", b'[{"j":"2","x":"txt"}]')["ref"]
        options = {"keys": [{"left": "k", "right": "j"}], "save_as": "named", "formats": FORMATS}
        original = table(run_analysis(app, context, join_call(left, right, **options), "initial"))
        assert original["preview"] == [[None, "a", None, "z"], [2, "b", 2, "y"]]
        with pytest.raises(Conflict):
            run_analysis(app, context, join_call(left, right, **options), "no-overwrite")
        with pytest.raises(Invalid, match="实际类型不一致"):
            run_analysis(app, context, join_call(left, bad, keys=options["keys"]), "wrong-type")
        replacement = join_call(left, right, replace_ref=original["ref"], **options)
        save = _table_exports.put_artifact

        def write(store, data):
            if data.startswith(b"PK"):
                raise OSError("disk full")
            return save(store, data)

        with monkeypatch.context() as scope:
            scope.setattr(_table_exports, "put_artifact", write)
            degraded = run_analysis(app, context, replacement, "failed-xlsx")
            assert degraded["status"] == "partial" and table(degraded)["downloads"] == ["csv", "json"]
            assert web.get(f"{route}/results/result:saved:named").json()["ref"] == original["ref"]
            assert web.get(f"{route}/results/{table(degraded)['ref']}/files/xlsx").status_code == 500
            assert web.get(f"{route}/results/{original['ref']}/files/xlsx").is_success
        replaced = table(run_analysis(app, context, replacement, "new-version"))
        assert replaced["ref"] != original["ref"]
        assert web.get(f"{route}/results/result:saved:named").json()["ref"] == replaced["ref"]
        assert web.get(f"{route}/results/{original['ref']}").json()["rows"] == original["preview"]
