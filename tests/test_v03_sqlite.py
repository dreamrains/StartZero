"""SQLite queries through the authenticated Web entry and cold source reads."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
import sqlite3
from time import monotonic, sleep

from data_kratos.app import create_app
from data_kratos.storage.api import list_model_calls
from test_v03_sources import open_web


def database_file(path, *, wal=False):
    with closing(sqlite3.connect(path)) as conn, conn:
        if wal:
            conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE activity(day TEXT, amount, memo, payload BLOB)")
        conn.executemany("INSERT INTO activity VALUES (?,?,?,?)", [
            ("2026-01-01 08:00", 2, "002", b"\x00"),
            ("2026-01-01 12:00", 3.5, None, None),
            ("2026-01-03 12:00", 0, "零", b""),
        ])
        conn.commit()
        return path.read_bytes()


def dispatches(app):
    with closing(sqlite3.connect(app.store.root / "kratos.db")) as conn:
        return dict(conn.execute("SELECT command_id, executed FROM source_queries"))


def test_snapshot_types_refresh_cold_read_and_revocation(app, tmp_path):
    data = database_file(tmp_path / "activity.sqlite")
    server, web = open_web(app)
    session_id = web.post("/api/sessions").json()["session_id"]
    session = f"/api/sessions/{session_id}"
    sql = {"command_id": "read-v1", "name": "activity_snapshot",
           "sql": "-- exact scope\nSELECT day, amount, memo, payload FROM activity WHERE amount >= ? ORDER BY day",
           "parameters": [0]}
    try:
        parent = web.post(f"{session}/sources", params={"filename": "activity.sqlite"}, content=data).json()
        file_source = web.post(f"{session}/sources", params={"filename": "other.csv"}, content=b"count\n1\n").json()
        query = f"{session}/sources/{parent['ref']}/query"
        result = web.post(query, json=sql)
        assert result.status_code == 200, result.text
        first = result.json()
        assert first["columns"] == ["day", "amount", "memo", "payload"]
        assert first["rows"] == [
            ["2026-01-01 08:00", 2, "002", {"blob_base64": "AA=="}],
            ["2026-01-01 12:00", 3.5, None, None],
            ["2026-01-03 12:00", 0, "零", {"blob_base64": ""}],
        ]
        assert type(first["rows"][0][1]) is int and type(first["rows"][1][1]) is float
        assert first["table_info"]["database_sha256"] == sha256(data).hexdigest()
        assert first["table_info"]["engine"]["query_only"] is True
        assert first["table_info"]["storage_types"][1] == ["integer", "real"]
        assert web.post(query, json=sql).json() == first
        refresh = web.post(query, json={**sql, "command_id": "read-v2", "expected_version": 1,
                                       "sql": "WITH scoped AS (SELECT day, amount FROM activity WHERE amount > :floor) "
                                              "SELECT * FROM scoped", "parameters": {"floor": 100}})
        assert refresh.status_code == 200, refresh.text
        assert refresh.json()["ref"] == "source:activity_snapshot:v2"
        assert refresh.json()["columns"] == ["day", "amount"] and refresh.json()["rows"] == []
        total = web.post(query, json={**sql, "command_id": "count", "name": "total",
                                     "sql": "SELECT count(*) AS n FROM activity", "parameters": []})
        assert total.status_code == 200 and total.json()["rows"] == [[3]], total.text
        assert dispatches(app) == {"read-v1": 1, "read-v2": 1, "count": 1}
        original = web.get(f"{session}/files/page", params={"ref": first["file_ref"]}).json()["content"]
        assert sha256(original.encode()).hexdigest() == first["sha256"]
    finally:
        web.close()
        server.shutdown()
        server.server_close()

    cold = create_app(app.store.root, app.config_dir, transport=app.transport)
    server, web = open_web(cold)
    try:
        detail = f"{session}/sources/{first['ref']}"
        assert web.get(detail, params={"limit": 10}).json()["rows"] == first["rows"]
        assert web.post(query, json=sql).json() == first
        assert dispatches(cold) == {"read-v1": 1, "read-v2": 1, "count": 1}
        parent_id = next(item["source_id"] for item in web.get(f"{session}/sources").json()
                         if item["ref"] == parent["ref"])
        assert web.post(f"{session}/source-bindings/{parent_id}/remove", json={"command_id": "remove-db"}).status_code == 200
        assert web.get(detail).status_code == 403
        assert web.get(f"{session}/files/page", params={"ref": first["file_ref"]}).status_code == 403
        assert web.get(f"{session}/sources/{file_source['ref']}", params={"limit": 1}).json()["rows"] == [[1]]
        assert web.post(query, json=sql).status_code == 403
        assert dispatches(cold) == {"read-v1": 1, "read-v2": 1, "count": 1}
        assert list_model_calls(cold.store, session_id) == []
    finally:
        web.close()
        server.shutdown()
        server.server_close()


def test_failed_queries_preserve_pointer_and_revoke_in_flight(app, tmp_path):
    data = database_file(tmp_path / "fixture.db")
    server, web = open_web(app)
    long_query = ("WITH RECURSIVE n(x) AS (VALUES(0) UNION ALL SELECT x+1 FROM n WHERE x < 1000000000)"
                  " SELECT max(x) FROM n")
    try:
        session = "/api/sessions/" + web.post("/api/sessions").json()["session_id"]
        other = "/api/sessions/" + web.post("/api/sessions").json()["session_id"]
        parent = web.post(f"{session}/sources", content=data, params={"filename": "fixture.db"}).json()
        ref = parent["ref"]
        query = f"{session}/sources/{ref}/query"
        body = {"command_id": "ok", "name": "saved", "sql": "SELECT amount FROM activity WHERE amount=0"}
        ok = web.post(query, json=body)
        assert ok.status_code == 200, ok.text
        assert web.post(f"{other}/sources/{ref}/query", json=body).status_code == 404
        assert web.post(f"{session}/sources", params={"filename": "broken.db"}, content=b"not a database").status_code == 404
        wal = database_file(tmp_path / "wal.sqlite", wal=True)
        assert web.post(f"{session}/sources", params={"filename": "wal.sqlite"}, content=wal).status_code == 404
        for tag, sql, options, code in [
            ("write", "WITH a AS (SELECT 1) DELETE FROM activity", {}, 400),
            ("multi", "SELECT 1; SELECT 2", {}, 400),
            ("bind", "SELECT ?", {"parameters": []}, 400),
            ("nested", "SELECT ?", {"parameters": [[1]]}, 400),
            ("column", "SELECT quantity FROM activity", {}, 400),
            ("rows", "SELECT amount FROM activity", {"max_rows": 1}, 404),
            ("bytes", "SELECT zeroblob(6500000)", {}, 404),
            ("timeout", long_query, {"timeout": 1}, 404),
        ]:
            failed = web.post(query, json={**body, "command_id": tag, "expected_version": 1, "sql": sql, **options})
            assert failed.status_code == code, failed.text
            reasons = {"column": "sqlite_query_failed", "rows": "sqlite_row_limit",
                       "bytes": "sqlite_byte_limit", "timeout": "sqlite_query_stopped"}
            if tag in reasons:
                assert failed.json().get("reason") == reasons[tag], failed.text
            if tag == "column":
                assert failed.json()["detail"] == "no such column: quantity"
            assert web.get(f"{session}/sources/source:saved", params={"limit": 1}).json()["rows"] == [[0]]
        assert "nested" not in dispatches(app)
        assert web.get(f"{session}/sources/source:saved:v2").status_code == 404
        with ThreadPoolExecutor(max_workers=1) as worker:
            task = worker.submit(web.post, query,
                                 json={**body, "command_id": "revoked-in-flight", "expected_version": 1, "sql": long_query})
            deadline = monotonic() + 3
            while not dispatches(app).get("revoked-in-flight") and monotonic() < deadline:
                sleep(0.01)
            assert dispatches(app).get("revoked-in-flight") == 1
            assert web.post(f"{session}/sources/{ref}/revoke").status_code == 200
            assert task.result(timeout=5).status_code == 403
        assert web.get(f"{session}/sources/source:saved:v2").status_code == 404
        assert web.get(f"{session}/sources/source:saved:v1").status_code == 403
        missing = web.post(f"{other}/sources", content=data, params={"filename": "missing.db"}).json()
        digest = missing["sha256"]
        (app.store.root / "artifacts" / digest[:2] / digest).unlink()
        assert web.post(f"{other}/sources/{missing['ref']}/query",
                        json={**body, "command_id": "missing"}).status_code == 404
        assert dispatches(app)["missing"] == 0
        assert (tmp_path / "fixture.db").read_bytes() == data
    finally:
        web.close()
        server.shutdown()
        server.server_close()
