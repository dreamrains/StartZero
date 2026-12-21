"""T03：CSV 上传、精确源版、当前指针、授权预览与来源说明确认。"""

from contextlib import closing
import sqlite3
import threading

import pytest

from data_kratos.clients.web import Web
from conftest import admitted_client, FIXTURES
from data_kratos.contracts.errors import Conflict, Denied, Invalid, Unavailable
from data_kratos.read.api import session_sources, source_detail
from data_kratos.runtime.api import (confirm_source_description, open_session, replace_source_version,
                                    revoke_source, upload_source)
from data_kratos.sources.read_api import check_read_access, current_version, read_version

THREE_ROWS = b"order_id,order_date,amount\na1,2026-02-01,5\na2,2026-02-01,7\na3,2026-02-02,\n"
FORM = {"grain": "每行一笔订单", "columns": {"amount": {"meaning": "实付金额", "unit": "元"}}}


def upload(app, session_id, name="orders.csv", data=None):
    return upload_source(app, session_id, name, FIXTURES.joinpath("orders.csv").read_bytes() if data is None else data)


def test_upload_gives_exact_version_and_real_preview(app):
    session = open_session(app)
    ticket = upload(app, session)
    assert (ticket["ref"], ticket["version"], ticket["row_count"]) == ("source:orders:v1", 1, 6)
    assert ticket["columns"] == ["order_id", "order_date", "amount"]

    detail = source_detail(app, session, "source:orders", 10)
    assert (detail["ref"], detail["row_count"], detail["returned"]) == ("source:orders:v1", 6, 6)
    assert detail["rows"][3] == ["o4", "2026-01-07", None], "金额空白按真实缺失返回"
    assert detail["description"] is None and detail["dtypes"][2]["dtype"] == "float64"
    assert "rows" not in source_detail(app, session, "source:orders:v1"), "不给行数时只有元信息"


def test_preview_limit_is_1_to_50_with_default_10(app):
    session = open_session(app)
    rows = "id,value\n" + "".join(f"r{i:02d},{i}\n" for i in range(60))
    upload(app, session, "sixty.csv", rows.encode())
    assert source_detail(app, session, "source:sixty", 10)["returned"] == 10
    assert source_detail(app, session, "source:sixty", 50)["returned"] == 50
    assert source_detail(app, session, "source:sixty", 50, offset=55)["returned"] == 5
    for bad in (51, 0, True, 2.0, "10", -1):
        with pytest.raises(Invalid):
            source_detail(app, session, "source:sixty", bad)
    upload(app, session, "empty.csv", b"id,value\n")
    assert source_detail(app, session, "source:empty", 10)["note"] == "空表，无可分析记录"


def test_same_name_across_sessions_is_unreadable(app):
    first, second = open_session(app), open_session(app)
    mine = upload(app, first)
    theirs = upload(app, second, data=THREE_ROWS)
    assert mine["ref"] == theirs["ref"] == "source:orders:v1" and mine["sha256"] != theirs["sha256"]
    assert read_version(app.store, second, "source:orders:v1").row_count == 3
    first_source = read_version(app.store, first, "source:orders").source_id
    with pytest.raises(Denied) as caught:
        check_read_access(app.store, second, first_source)
    assert caught.value.reason == "other_session"
    upload(app, first)
    assert current_version(app.store, first, "orders") == 2 and current_version(app.store, second, "orders") == 1
    with pytest.raises(Unavailable):
        read_version(app.store, second, "source:orders:v2")
    with pytest.raises(Invalid):
        upload(app, first, "broken.csv", b"")


def test_failed_replace_keeps_pointer_and_success_switches_once(app):
    session = open_session(app)
    upload(app, session)
    with pytest.raises(Invalid):
        replace_source_version(app, session, "orders", "orders.csv", b"")
    assert current_version(app.store, session, "orders") == 1
    with closing(sqlite3.connect(app.store.root / "kratos.db")) as conn:
        assert [row[0] for row in conn.execute("SELECT version FROM sources WHERE name = 'orders'")] == [1]

    switched = replace_source_version(app, session, "orders", "orders.csv", THREE_ROWS)
    assert (switched["version"], current_version(app.store, session, "orders")) == (2, 2)
    assert read_version(app.store, session, "source:orders").row_count == 3
    assert read_version(app.store, session, "source:orders:v1").row_count == 6, "旧版按原身份仍可读"
    with pytest.raises(Conflict):
        replace_source_version(app, session, "orders", "orders.csv", THREE_ROWS, expected_version=1)
    with pytest.raises(Unavailable):
        replace_source_version(app, session, "missing", "missing.csv", THREE_ROWS)


def test_description_is_bound_to_exact_version(app):
    from data_kratos.context.api import context_notes

    session = open_session(app)
    ticket = upload(app, session)
    assert confirm_source_description(app, session, "source:orders:v1", 0, FORM)["revision"] == 1
    detail = source_detail(app, session, "source:orders", 10)
    assert detail["description"]["grain"] == "每行一笔订单"
    assert detail["description"]["columns"] == FORM["columns"]
    notes = context_notes(app, session)
    assert "修订 1" in notes and "每行一笔订单" not in notes

    with pytest.raises(Invalid) as caught:
        confirm_source_description(app, session, "source:orders:v1", 1, {"columns": {"nope": {"meaning": "x"}}})
    assert caught.value.path == ["columns", "nope"]
    with pytest.raises(Conflict):
        confirm_source_description(app, session, "source:orders:v1", 0, {"grain": "旧表单"})
    with pytest.raises(Invalid):
        confirm_source_description(app, session, "source:orders", 1, FORM)
    assert source_detail(app, session, "source:orders")["description"]["revision"] == 1, "失败零生效写入"

    assert confirm_source_description(app, session, "source:orders:v1", 1, {"grain": "每行一笔退款单"})["revision"] == 2
    assert "修订 2" in context_notes(app, session)
    replace_source_version(app, session, "orders", "orders.csv", THREE_ROWS)
    assert "有已确认说明" not in context_notes(app, session)
    assert source_detail(app, session, "source:orders")["description"] is None, "v2 未确认前不沿用 v1 说明"
    with pytest.raises(Conflict):
        confirm_source_description(app, session, "source:orders:v1", 2, {"grain": "迟到表单"})
    assert source_detail(app, session, "source:orders:v1")["description"]["grain"] == "每行一笔退款单"
    assert source_detail(app, session, "source:orders:v1")["sha256"] == ticket["sha256"], "原文件摘要不变"

    confirm_source_description(app, session, "source:orders:v2", 0, {"grain": "三行"})
    assert source_detail(app, session, "source:orders:v2")["description"]["grain"] == "三行"
    assert source_detail(app, session, "source:orders:v1")["description"]["grain"] == "每行一笔退款单"
    assert "修订 1" in context_notes(app, session)
    revoke_source(app, session, "source:orders:v2")
    assert "有已确认说明" not in context_notes(app, session)


def test_revoke_denies_only_that_version(app):
    session = open_session(app)
    upload(app, session)
    upload(app, session, "other.csv", THREE_ROWS)
    assert revoke_source(app, session, "source:orders") == {"ref": "source:orders:v1", "revoked": True}
    with pytest.raises(Denied) as caught:
        read_version(app.store, session, "source:orders")
    assert caught.value.reason == "revoked"
    with pytest.raises(Denied):
        source_detail(app, session, "source:orders:v1", 10)
    assert read_version(app.store, session, "source:other").row_count == 3
    assert revoke_source(app, session, "source:orders:v1")["revoked"] is True, "重复撤权读回原状态"
    assert [(item["name"], item["readable"]) for item in session_sources(app, session)] == [("orders", False), ("other", True)]


def test_web_upload_detail_and_description(app):
    server, _ = Web(app).listen(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = admitted_client(server)
    try:
        session = client.post("/api/sessions").json()["session_id"]
        ticket = client.post(f"/api/sessions/{session}/sources?filename=orders.csv",
                            content=FIXTURES.joinpath("orders.csv").read_bytes()).json()
        assert ticket["ref"] == "source:orders:v1"
        assert client.get(f"/api/sessions/{session}/sources").json()[0]["row_count"] == 6
        detail = client.get(f"/api/sessions/{session}/sources/source:orders?v=x").json()
        assert detail["returned"] == 6 and detail["ref"] == "source:orders:v1"
        assert client.get(f"/api/sessions/{session}/sources/source:orders?limit=51").status_code == 400
        saved = client.post(f"/api/sessions/{session}/sources/source:orders:v1/description",
                           json={"expected_revision": 0, **FORM})
        assert saved.status_code == 200 and saved.json()["revision"] == 1
        assert client.get(f"/api/sessions/{session}/sources/source:orders").json()["description"]["revision"] == 1
        assert client.post(f"/api/sessions/{session}/sources/source:orders:v1/description",
                          json={"expected_revision": 0, **FORM}).status_code == 409
    finally:
        client.close()
        server.shutdown()
        server.server_close()
