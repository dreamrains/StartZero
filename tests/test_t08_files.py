"""T08：受信制图与实际文件。图由已登记的表和结构化图声明渲染，文件只经授权读面取得。"""

import csv
import io
import json
import re
import threading

import pytest
from conftest import admitted_client, ORDERS, final, handoff, packet, tool, verdict
from data_kratos.clients.web import Web
from data_kratos.contracts.errors import Denied, Invalid, Unavailable
from data_kratos.read.api import read_run, request_answer, result_file, result_view, session_events
from data_kratos.runtime.api import open_session, revoke_source, submit_request, upload_source
from data_kratos.storage.api import read_attempt

DAILY = """
orders = data('orders')
daily = orders.groupby('order_date').size().reset_index(name='order_count').sort_values('order_date')
emit_table('daily', daily, scope='6 笔订单，按日期计行，金额空白保留')
emit_chart('daily_chart', table='daily', kind='line', x='order_date', y='order_count', title='每日订单笔数')
"""


DAILY_QUESTION = "每行是一笔订单。按天统计订单笔数，给我一张表和一张折线图。"
DAILY_COUNTS = [["2026-01-05", 2], ["2026-01-06", 1], ["2026-01-07", 2], ["2026-01-08", 1]]


def assert_daily_csv(data):
    rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))
    assert rows == [["order_date", "order_count"], *[[day, str(count)] for day, count in DAILY_COUNTS]]


def daily_call(_):
    return tool("c1", "run_analysis", mode="python",
                inputs=[{"name": "orders", "ref": "source:orders:v1"}], code=DAILY)


def registered_daily(app):
    """只登记订单表和折线图，保留真实计算、审核及授权。"""
    session = open_session(app)
    upload_source(app, session, "orders.csv", ORDERS.read_bytes())
    app.transport.steps[:] = [daily_call, lambda _: final(handoff("四天为 2、1、2、1。[[p1]] [[p2]]", dict(kind="table", ref="p1"), dict(kind="chart", ref="p2"))),
                              lambda _: verdict("b1")]
    result = submit_request(app, session, DAILY_QUESTION)
    answer = request_answer(app, session, result["request_id"])
    assert (result["executions"], result["review"]) == (1, "passed")
    table, chart = answer["product_views"]
    assert (table["kind"], chart["kind"]) == ("table", "chart")
    return {"session": session, "result": result, "answer": answer, "table": table["ref"], "chart": chart["ref"]}


@pytest.fixture
def run(app):
    return registered_daily(app)


@pytest.fixture
def independent_run(app):
    """一次真实本地执行后的表与图引用，以及一个不依赖同一来源的独立结果。"""
    session = open_session(app)
    upload_source(app, session, "orders.csv", ORDERS.read_bytes())
    upload_source(app, session, "other.csv", b"x\n1\n2\n3\n")
    app.transport.steps[:] = [
        daily_call,
        lambda body: tool("c2", "run_analysis", mode="method", method="describe.numeric@1",
                          inputs=[{"name": "other", "ref": "source:other"}], args={"input": "other", "column": "x"}),
        lambda body: final(handoff("四天为 2、1、2、1。[[p1]] [[p2]]", dict(kind="table", ref="p1"), dict(kind="chart", ref="p2"))),
        lambda body: verdict("b1")]
    result = submit_request(app, session, "给我每日订单笔数的表和折线图，另算另一表的分布。")
    tables = packet(app.transport.sent, 1, "c1")["results"]
    other = packet(app.transport.sent, 2, "c2")
    return {"session": session, "attempt": result["attempt_id"], "table": tables[1]["ref"],
            "chart": tables[2]["ref"], "independent": other["results"][0]["ref"]}


def test_csv_and_html_come_from_the_same_registered_table(app, run):
    table = result_file(app, run["session"], run["table"], "csv")
    assert (table["media_type"], table["filename"]) == ("text/csv; charset=utf-8", "daily.csv")
    assert_daily_csv(table["data"])
    assert result_view(app, run["session"], run["table"])["rows"] == DAILY_COUNTS

    chart = result_file(app, run["session"], run["chart"], "html")
    html = chart["data"].decode("utf-8")
    assert chart["filename"] == "每日订单笔数.html" and html.startswith("<!doctype html>")
    assert "plotly" in html.lower() and "<script" in html, "脚本内嵌，文件离线可打开"
    assert _points(html) == (["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08"], [2, 1, 2, 1]), "图四点与表一致"
    assert "6 笔订单" in html, "独立文件附理解内容所需的口径"


def test_progress_projects_fixed_stages(app, independent_run):
    run = independent_run
    stages = [event["payload"].get("stage") or event["payload"].get("state")
              for event in session_events(app, run["session"])]
    assert stages == ["queued", "processing", "computing", "computed", "computing", "computed", "reviewing",
                      "committed", "committed"]
    view = read_run(app, run["attempt"])
    assert (view["stage"], view["executions"], view["dispatches"], view["review"]) == ("committed", 2, 4, "passed")
    facts = read_attempt(app.store, run["attempt"])["facts"]
    assert facts["last_execution"] == "completed" and facts["computing"] is False


def test_revoked_source_retains_delivered_files(app, independent_run):
    run = independent_run
    formats = [(run["table"], "csv"), (run["chart"], "html")]
    before = [result_file(app, run["session"], ref, fmt)["data"] for ref, fmt in formats]
    revoke_source(app, run["session"], "source:orders:v1")
    assert [result_file(app, run["session"], ref, fmt)["data"] for ref, fmt in formats] == before
    assert result_view(app, run["session"], run["independent"])["kind"] == "summary", "独立结果仍可读"


def test_chart_whose_table_is_unreadable_is_not_rendered(app, run, monkeypatch):
    from data_kratos.evidence import read_api

    assert _points(result_file(app, run["session"], run["chart"], "html")["data"].decode())[1] == [2, 1, 2, 1]
    real = read_api.read_ref

    def without_table(store, session_id, ref, **kwargs):
        if ref == run["table"]:
            raise Unavailable(f"结果不存在：{ref}")
        return real(store, session_id, ref, **kwargs)

    monkeypatch.setattr(read_api, "read_ref", without_table)
    with pytest.raises(Unavailable):
        result_file(app, run["session"], run["chart"], "html")


def test_wrong_formats_missing_and_other_sessions_are_refused(app, run):
    assert_daily_csv(result_file(app, run["session"], run["table"], "csv")["data"])
    for ref, fmt in ((run["table"], "html"), (run["chart"], "csv"), (run["chart"], "exe")):
        with pytest.raises(Invalid):
            result_file(app, run["session"], ref, fmt)
    with pytest.raises(Unavailable):
        result_file(app, run["session"], "result:exec_missing:daily", "csv")
    outsider = open_session(app)
    with pytest.raises(Denied) as caught:
        result_file(app, outsider, run["table"], "csv")
    assert caught.value.reason == "other_session"


def test_web_download_returns_the_real_file(app, run):
    server, _ = Web(app).listen(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = admitted_client(server)
    try:
        base = f"/api/sessions/{run['session']}/results"
        table = client.get(f"{base}/{run['table']}/files/csv")
        assert table.status_code == 200 and table.headers["content-type"].startswith("text/csv")
        assert "attachment" in table.headers["content-disposition"]
        assert_daily_csv(table.content)
        chart = client.get(f"{base}/{run['chart']}/files/html")
        assert chart.status_code == 200 and _points(chart.text)[1] == [2, 1, 2, 1]
        assert client.get(f"{base}/{run['table']}/files/html").status_code == 400
        revoke_source(app, run["session"], "source:orders:v1")
        assert client.get(f"{base}/{run['table']}/files/csv").content == table.content
    finally:
        client.close()
        server.shutdown()
        server.server_close()


def _points(html: str):
    data = html.split("Plotly.newPlot", 1)[1]
    xs = re.search(r'"x":\s*(\[[^\]]*\])', data)
    ys = re.search(r'"y":\s*(\[[^\]]*\])', data)
    return json.loads(xs.group(1)), json.loads(ys.group(1))
