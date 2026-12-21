"""V02-13 经过本机 HTTP 入口的访问、个人文件和可信图回放。"""

import csv
import json
import socket
import threading
from contextlib import closing, contextmanager, suppress
from http.client import HTTPResponse
from time import sleep
from urllib.parse import quote, urlsplit

import httpx
import pytest
from conftest import ORDERS, admitted_client, final, handoff, packet, tool, verdict
from test_t08_files import DAILY, _points
from test_v02_excel import book

from data_kratos.app import create_app
from data_kratos.clients import _access
from data_kratos.clients.web import Web
from data_kratos.evidence.read_api import execution_receipt
from data_kratos.read.api import personal_file_list, request_answer, result_view
from data_kratos.runtime.api import app_status, confirm_source_description, open_session, submit_request, upload_source

QUESTION = "核对订单的每日笔数和金额分布，以及独立表分组柱图。"
ORDER_CHARTS = """
orders = data('orders')
observed = orders.groupby('order_date').size().to_dict()
days = ['2026-01-05', '2026-01-06', '2026-01-07', '2026-01-08', '2026-01-09']
daily = pd.DataFrame({'day': days, 'count': pd.Series([observed.get(day) for day in days], dtype='object')})
emit_table('daily', daily, scope='按日计原表行，每日一桶，未观测留空')
emit_chart('line', table='daily', kind='line', x='day', y='count', title='每日订单笔数', unit='笔')
emit_chart('bad_axis', table='daily', kind='line', x='date_unknown', y='count')
emit_chart('bad_parent', table='absent', kind='bar', x='day', y='count')
emit_chart('bad_pie', table='daily', kind='pie', x='day', y='count')
emit_chart('scatter', table='daily', kind='scatter', x='day', y='count', title='散点回归')
amount = orders['amount'].dropna().tolist()
intervals = [(0, 10), (10, 20), (20, 30), (30, 40)]
counts = [sum(lo <= x < hi or (hi == 40 and x == hi) for x in amount) for lo, hi in intervals]
bins = pd.DataFrame({'lo': [p[0] for p in intervals], 'hi': [p[1] for p in intervals], 'count': counts})
emit_table('bins', bins, scope='缺失金额排除，最后一桶含右端点 40')
emit_chart('hist', table='bins', kind='histogram', x='lo', bin_end='hi', y='count', title='金额分布')
"""
OTHER_CSV = b"group,day,amount\nA,d1,0\nA,d2,2\nB,d1,3\nB,d2,4\n"
OTHER_TABLE = """
other = data('other')
emit_table('other_values', other, scope='独立表，分组与实值维持登记顺序')
"""
OTHER_CHART = """
emit_chart('bar', table='registered', kind='bar', x='day', y='amount', group='group', title='分组金额')
emit_chart('pie', table='registered', kind='pie', x='group', y='amount', title='饼图回归')
"""


@contextmanager
def listening(app, port=0):
    server, _ = Web(app).listen(port)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def archive_url(file):
    return f"/api/personal-files/{file['file_id']}/versions/{file['file_version_id']}/preview"


def assert_denied(response):
    assert (response.status_code, response.json()) == (
        403, {"error": "access_denied", "detail": "请从当前本机启动入口进入。"})


def test_web_export_reads_the_current_manifest_and_still_checks_the_asset(tmp_path, monkeypatch):
    from hashlib import sha256
    from data_kratos.clients import _web_export

    monkeypatch.setattr(_web_export, "_ROOT", tmp_path)
    for page in (b"first page", b"replacement page"):
        (tmp_path / "index.html").write_bytes(page)
        manifest = {"index.html": sha256(page).hexdigest()}
        (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf8")
        assert _web_export.resource("/")[:2] == (200, page)
    (tmp_path / "index.html").write_bytes(b"different content")
    assert _web_export.resource("/")[0] == 500


def test_actual_loopback_exchange_is_one_time_and_process_bound(app, monkeypatch):
    monkeypatch.setattr(_access, "monotonic", lambda: 1000.0)
    with listening(app) as server:
        entry = urlsplit(server.entry_url())
        origin = f"http://{entry.netloc}"
        data = {"entry": entry.fragment.removeprefix("entry=")}
        with httpx.Client(base_url=origin, trust_env=False) as client:
            assert client.get("/").status_code == 200
            for route in ("/api/settings", "/api/personal-files", "/api/personal-files/missing/versions/missing/preview"):
                assert_denied(client.get(route))
            assert_denied(client.post("/api/sessions"))
            assert_denied(client.post(_access.EXCHANGE, json=data, headers={"Origin": "http://127.0.0.1:1"}))
            issued = client.post(_access.EXCHANGE, json=data, headers={"Origin": origin, "Sec-Fetch-Site": "same-origin"})
            assert issued.status_code == 200 and issued.headers["cache-control"] == "no-store"
            assert_denied(client.post(_access.EXCHANGE, json=data))
            token = issued.json()["access"]
            headers = {_access.HEADER: token}
            assert client.get("/api/personal-files", headers=headers).json() == []
            for extra in ({"Origin": "null"}, {"Sec-Fetch-Site": "cross-site"}, {"Host": "localhost"}):
                assert_denied(client.get("/api/settings", headers={**headers, **extra}))
            with listening(app) as other, closing(admitted_client(other)) as stranger:
                assert_denied(stranger.get("/api/personal-files", headers=headers))
            expiring = urlsplit(server.entry_url()).fragment.removeprefix("entry=")
            monkeypatch.setattr(_access, "monotonic", lambda: 1120.0)
            assert_denied(client.post(_access.EXCHANGE, json={"entry": expiring}))
            assert client.post("/api/sessions", headers=headers).status_code == 200
    with listening(app, entry.port) as server, closing(admitted_client(server)) as client:
        assert_denied(client.get("/api/settings", headers=headers))
        assert client.get("/api/settings").status_code == 200
    assert app.transport.sent == []


@pytest.mark.parametrize("path", [_access.EXCHANGE, "/api/sessions"])
def test_loopback_denies_split_post_with_public_response_and_no_effects(app, monkeypatch, path):
    with listening(app) as server:
        entry = urlsplit(server.entry_url())
        payload = {"entry": entry.fragment.removeprefix("entry=")}
        body = json.dumps(payload).encode("ascii")
        assessed = threading.Event()
        same_origin = server.access.same_origin

        def observe(headers):
            allowed = same_origin(headers)
            assessed.set()
            return allowed

        monkeypatch.setattr(server.access, "same_origin", observe)
        with socket.create_connection(server.server_address, timeout=3) as conn:
            conn.sendall(f"POST {path} HTTP/1.1\r\nHost: {entry.netloc}\r\n"
                         f"Origin: http://127.0.0.1:1\r\nContent-Length: {len(body)}\r\n\r\n".encode("ascii"))
            assert assessed.wait(2), "应先判定跨源资格，再处理稍后到达的请求体"
            sleep(0.05)
            with suppress(BrokenPipeError, ConnectionResetError):
                conn.sendall(body)  # 服务也可以先给出完整拒绝响应
            with closing(HTTPResponse(conn)) as response:
                response.begin()
                assert_denied(httpx.Response(response.status, content=response.read()))

        origin = f"http://{entry.netloc}"
        with httpx.Client(base_url=origin, trust_env=False) as client:
            issued = client.post(_access.EXCHANGE, json=payload, headers={"Origin": origin})
            assert issued.status_code == 200  # 拒绝请求既不发放资格，也不消耗有效入口
            assert_denied(client.post(_access.EXCHANGE, json=payload, headers={"Origin": origin}))
    assert app_status(app)["sessions"] == 0 and app.transport.sent == []


@pytest.mark.parametrize("length", [32, 16384], ids=["incomplete-small", "over-limit"])
def test_loopback_denial_finishes_when_body_never_finishes(app, length):
    with listening(app) as server, socket.create_connection(server.server_address, timeout=3) as conn:
        host, port = server.server_address
        conn.sendall(f"POST /api/sessions HTTP/1.1\r\nHost: {host}:{port}\r\n"
                     f"Content-Length: {length}\r\n\r\n".encode("ascii"))
        with closing(HTTPResponse(conn)) as response:
            response.begin()
            assert_denied(httpx.Response(response.status, content=response.read()))
    assert app_status(app)["sessions"] == 0 and app.transport.sent == []


def test_personal_preview_survives_restart_with_exact_file_version_and_no_session_grant(app):
    with listening(app) as server, closing(admitted_client(server)) as client:
        session = client.post("/api/sessions").json()["session_id"]
        outsider = client.post("/api/sessions").json()["session_id"]
        base = f"/api/sessions/{session}/sources"
        before = client.post(base, params={"filename": "orders.csv"}, content=ORDERS.read_bytes()).json()
        after = client.post(f"{base}/orders/replace", params={"filename": "orders.csv", "expected_version": 1},
                            content=b"order_id,order_date,amount\nnew,2026-01-09,100\n").json()
        separate = client.post(base, params={"filename": "orders.csv"},
                               content=b"order_id,order_date,amount\nduplicate,2026-01-09,7\n").json()
        choose = client.post(base, params={"filename": "book.xlsx"}, content=book()).json()
        selected = client.post(f"/api/sessions/{session}/source-imports/{choose['ticket_id']}/select",
                               json={"worksheet": "订单"}).json()
        assert before["file_id"] == after["file_id"] != separate["file_id"]
        assert client.get(archive_url(before)).json()["rows"][2][-1] == 0
        assert client.get(archive_url(after)).json()["rows"] == [["new", "2026-01-09", 100]]
        assert client.get(archive_url(selected), params={"worksheet": "空表"}).json()["row_count"] == 0
        assert client.get(archive_url(selected), params={"worksheet": "订单"}).json()["rows"][1][1] == 30
        assert client.get(f"/api/sessions/{outsider}/sources").json() == []
        assert client.get(f"/api/sessions/{outsider}/sources/{before['ref']}").status_code in (403, 404)
        client.post(f"{base}/{after['ref']}/revoke").raise_for_status()
        assert client.get(archive_url(after)).status_code == 403
    cold = create_app(app.store.root, app.config_dir)
    with listening(cold) as server, closing(admitted_client(server)) as client:
        by_id = {item["file_id"]: item["versions"] for item in client.get("/api/personal-files").json()}
        assert [(v["file_version_id"], v["status"]) for v in by_id[before["file_id"]]] == [
            (after["file_version_id"], "revoked"), (before["file_version_id"], "available")]
        assert client.get(archive_url(before)).json()["row_count"] == 6
        for item, status in ((separate, "missing"), (selected, "corrupt")):
            digest = item["sha256"]
            artifact = app.store.root / "artifacts" / digest[:2] / digest
            if status == "missing":
                artifact.unlink()
            else:
                artifact.write_bytes(b"damaged test copy")
        statuses = {item["file_id"]: item["versions"][0]["status"] for item in client.get("/api/personal-files").json()}
        assert (statuses[separate["file_id"]], statuses[selected["file_id"]]) == ("missing", "corrupt")
        assert client.get(archive_url(separate)).json()["error"] == "Missing"
        assert client.get(archive_url(selected), params={"worksheet": "订单"}).json()["error"] == "Corrupt"


def test_chart_data_uses_registered_points_buckets_and_isolates_failures(app):
    session = open_session(app)
    upload_source(app, session, "orders.csv", ORDERS.read_bytes())
    upload_source(app, session, "other.csv", OTHER_CSV)
    confirm_source_description(app, session, "source:orders:v1", 0, {"grain": "每行一笔订单"})

    def bound_chart(body):
        [table] = [item for item in packet(app.transport.sent, 2, "other")["results"] if item["kind"] == "table"]
        return tool("bar", "run_analysis", mode="python", code=OTHER_CHART,
                    inputs=[{"name": "registered", "ref": table["ref"]}])

    app.transport.steps[:] = [
        lambda body: tool("orders", "run_analysis", mode="python", code=ORDER_CHARTS,
                          inputs=[{"name": "orders", "ref": "source:orders:v1"}]),
        lambda body: tool("other", "run_analysis", mode="python", code=OTHER_TABLE,
                          inputs=[{"name": "other", "ref": "source:other:v1"}]),
        bound_chart,
        lambda body: final(handoff("订单口径：每天按行计数，金额缺失排除。[[p1]] [[p2]] [[p3]] [[p4]] [[p5]]"
                                   "\n\n独立口径：按组保留实际值与真零。[[p6]] [[p7]] [[p8]]",
                                   {"kind": "chart", "ref": "p2", "block": "b1", "chart_kind": "line"},
                                   {"kind": "chart", "ref": "p5", "block": "b1", "chart_kind": "histogram"},
                                   {"kind": "chart", "ref": "p7", "block": "b2", "chart_kind": "bar"},
                                   dict(kind="chart", ref="p3", chart_kind="scatter", required=False),
                                   dict(kind="chart", ref="p8", chart_kind="pie", required=False),
                                   *(dict(kind="table", ref=ref, required=False) for ref in ("p1", "p4", "p6")))),
        lambda body: verdict("b1", "b2"),
    ]
    turn = submit_request(app, session, QUESTION)
    written = packet(app.transport.sent, 1, "orders")
    evidence = execution_receipt(app.store, session, written["execution_id"])
    assert {item["name"] for item in evidence["receipt"]["failed_members"]} == {"bad_axis", "bad_parent", "bad_pie"}
    answer = request_answer(app, session, turn["request_id"])
    assert answer["delivery"] == "full" and "bad_axis" not in answer["body"]
    views = {view["ref"].rsplit(":", 1)[1]: view for view in answer["product_views"]}
    assert set(views) == {"daily", "line", "scatter", "bins", "hist", "other_values", "bar", "pie"}
    assert views["bar"]["meta"]["data_ref"] == views["other_values"]["ref"]
    with ORDERS.open(encoding="utf-8") as file:
        amounts = [int(row["amount"]) for row in csv.DictReader(file) if row["amount"]]
    assert sorted(amounts) == [0, 10, 20, 30, 40]
    assert result_view(app, session, views["bins"]["ref"])["rows"] == [[0, 10, 1], [10, 20, 1], [20, 30, 1], [30, 40, 2]]

    def html(client, name, answer_id=None):
        return client.get(f"/api/sessions/{session}/results/{quote(views[name]['ref'], safe='')}/files/html",
                          params={"answer_id": answer_id} if answer_id else None)

    with listening(app) as server, closing(admitted_client(server)) as client:
        line = html(client, "line").text
        hist = html(client, "hist").text
        assert _points(line) == ([f"2026-01-0{day}" for day in range(5, 10)], [2, 1, 2, 1, None])
        assert '"connectgaps":false' in line and "unit" not in views["line"]["meta"]["chart"]
        assert '[[0,10,")"],[10,20,")"],[20,30,")"],[30,40,"]"]]' in hist
        assert '"valid_count":5' in hist
        assert '"y":[0,2]' in html(client, "bar").text and '"y":[3,4]' in html(client, "bar").text
        assert '"type":"pie"' in html(client, "pie").text
        chart_text = html(client, "line", answer["answer_id"]).text
        assert "订单口径：每天按行计数" in chart_text and "独立口径" not in chart_text
        assert "订单口径：每天按行计数" in line and "独立口径" not in line
        assert html(client, "line", "ans_missing").status_code == 404
        client.post(f"/api/sessions/{session}/sources/source:orders:v1/revoke").raise_for_status()
        assert [html(client, item).status_code for item in ("line", "hist", "bar", "pie")] == [200, 200, 200, 200]
        after = request_answer(app, session, turn["request_id"])
        assert all(after[k] == answer[k] for k in ("answer_id", "products", "blocks", "citations"))
        assert html(client, "line").text == line and html(client, "hist").text == hist
        independent = html(client, "bar", answer["answer_id"])
        assert independent.status_code == 200 and '"y":[0,2]' in independent.text
        assert "独立口径" in independent.text
    assert len(personal_file_list(app)) == 2


@pytest.mark.parametrize("requested", [False, True])
def test_raw_chart_locator_does_not_decide_coverage(app, requested):
    session = open_session(app)
    upload_source(app, session, "orders.csv", ORDERS.read_bytes())

    def raw_reference(body):
        [chart] = [item for item in packet(app.transport.sent, 1, "compute")["results"] if item["kind"] == "chart"]
        items = [{"kind": "table", "block": "b1", "ref": "p1"}]
        if requested:
            items.append({"kind": "chart", "block": "b1", "ref": "p2", "chart_kind": "line"})
        return final(handoff(f"实际订单笔数见表 [[p1]]。 图：{chart['ref']}", *items))

    app.transport.steps[:] = [
        lambda body: tool("compute", "run_analysis", mode="python", code=DAILY,
                          inputs=[{"name": "orders", "ref": "source:orders:v1"}]),
        raw_reference,
        lambda body: verdict("b1", action="limit", text="实际订单笔数见表 [E1]。",
                             missing=["折线图尚未正式交付。"] if requested else []),
    ]
    turn = submit_request(app, session, "给表和折线图。" if requested else "只给表，折线图不要了。")
    answer = request_answer(app, session, turn["request_id"])
    assert answer["delivery"] == ("partial" if requested else "full")
    assert ("折线图尚未正式交付" in answer["body"]) is requested
    assert [view["kind"] for view in answer["product_views"]] == ["table"]
