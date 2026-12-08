"""T11：最薄 Web。页面只转发应用接口；进度、正式答复和文件都按身份从持久记录读取。"""

import subprocess
import threading
from contextlib import closing
from urllib.parse import quote

import pytest
from conftest import admitted_client, ORDERS, final, tool, verdict
from data_kratos.clients.web import Web
from data_kratos.read.api import request_answer
from data_kratos.runtime.api import open_session, submit_request, upload_source
from data_kratos.storage.api import append_event, list_model_calls

DAILY = """
orders = data('orders')
daily = orders.groupby('order_date').size().reset_index(name='order_count').sort_values('order_date')
emit_table('daily', daily, scope='6 笔订单，按日期计行')
emit_chart('daily_chart', table='daily', kind='line', x='order_date', y='order_count', title='每日订单笔数')
"""
QUESTION = "每行是一笔订单。按天统计订单笔数，给我一张表和一张折线图。"
DAILY_COUNTS = [["2026-01-05", 2], ["2026-01-06", 1], ["2026-01-07", 2], ["2026-01-08", 1]]


@pytest.fixture
def web(app):
    server, _ = Web(app).listen(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with closing(admitted_client(server)) as web:
        yield web
    server.shutdown()
    server.server_close()


@pytest.fixture
def analysed(app):
    """一次真实本地执行并经审核提交的答复，带表与图。"""
    session = open_session(app)
    upload_source(app, session, "orders.csv", ORDERS.read_bytes())
    app.transport.steps[:] = [lambda body: tool("c1", "run_analysis", mode="python",
                                               inputs=[{"name": "orders", "ref": "source:orders:v1"}], code=DAILY),
                              lambda body: final("四天为 2、1、2、1。[[p1]] [[p2]]\n<!--claims:new-->"),
                              lambda body: verdict("b1")]
    result = submit_request(app, session, QUESTION)
    answer = request_answer(app, session, result["request_id"])
    table, chart = [item["ref"] for item in answer["product_views"]]
    return {"session": session, "result": result, "answer": answer, "table": table, "chart": chart}


def test_page_is_local_and_names_its_fixed_surfaces(web):
    page = web.get("/")
    html = page.text
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
    for element in ("question", "send", "cancel", "sources", "upload", "detail", "turns", "settings", "model"):
        assert f'id="{element}"' in html, element
    assert "http://" not in html and "https://" not in html, "页面不依赖外部资源，离线可打开"
    for stage in ("排队中", "处理中", "计算中", "审核中", "已提交", "已停止", "已取消", "失败"):
        assert stage in html, "固定阶段标签在页面里"


def test_result_view_and_files_are_served_by_identity(web, analysed):
    base = f"/api/sessions/{analysed['session']}/results"
    page = web.get(f"{base}/{analysed['table']}", params={"limit": 2}).json()
    assert (page["columns"], page["rows"], page["row_count"]) == (["order_date", "order_count"], DAILY_COUNTS[:2], 4)
    full = web.get(f"{base}/{analysed['table']}").json()
    assert full["rows"] == DAILY_COUNTS, "独立预期：四天计数 2、1、2、1"
    chart = web.get(f"{base}/{analysed['chart']}/files/html", params={"inline": 1})
    assert chart.status_code == 200 and chart.headers["content-disposition"].startswith("inline;")
    assert chart.headers["content-type"].startswith("text/html") and "Plotly.newPlot" in chart.text
    assert web.get(f"{base}/{analysed['table']}/files/csv").headers["content-disposition"].startswith("attachment;")
    encoded = web.get(f"{base}/{quote(analysed['table'], safe='')}")
    assert encoded.status_code == 200 and encoded.json()["kind"] == "table", "浏览器编码后的引用按原身份读取"


def test_refresh_reads_back_stage_and_the_same_formal_identity(web, analysed):
    base, session = f"/api/sessions/{analysed['session']}", analysed["session"]
    run = web.get(f"/api/runs/{analysed['result']['attempt_id']}").json()
    assert (run["stage"], run["answer_id"], run["executions"]) == ("committed", analysed["answer"]["answer_id"], 1)
    listed = web.get(f"{base}/answers").json()
    assert [(item["answer_id"], item["question"]) for item in listed] == [(analysed["answer"]["answer_id"], QUESTION)]
    by_answer = web.get(f"{base}/answers/{analysed['answer']['answer_id']}").json()
    by_request = web.get(f"/api/requests/{analysed['result']['request_id']}/answer",
                           params={"session_id": session}).json()["answer"]
    assert by_answer == by_request == analysed["answer"], "刷新前后是同一授权正式身份"


def test_late_or_foreign_events_do_not_override_the_persisted_state(web, app, analysed):
    session, attempt = analysed["session"], analysed["result"]["attempt_id"]
    append_event(app.store, session, attempt, "progress", {"stage": "computing"})  # 迟到的旧阶段
    append_event(app.store, session, "att_other", "progress", {"stage": "reviewing"})  # 其他尝试的事件
    events = web.get(f"/api/sessions/{session}/events", params={"after": 0}).json()
    assert [event["attempt_id"] for event in events][-2:] == [attempt, "att_other"]
    assert web.get(f"/api/runs/{attempt}").json()["stage"] == "committed", "读面给出真实阶段"
    answer = web.get(f"/api/sessions/{session}/answers/{analysed['answer']['answer_id']}").json()
    assert answer == analysed["answer"], "终态与已提交答复不因迟到事件改变"


def test_cold_read_follow_up_reuses_the_formal_answer_without_new_analysis(web, app, analysed):
    session = analysed["session"]
    before = len(list_model_calls(app.store, session))

    def read_back(body):
        return tool("r1", "inspect", kind="answer", ref=f"answer:{analysed['answer']['answer_id']}")

    # 真实模型读回旧答时沿用其作者引用；只有候选明确引用的旧产物才随新答复交付
    app.transport.steps[:] = [read_back, lambda body: final("上一答复如下，表和图沿用原件。[[p1]] [[p2]]\n<!--claims:none-->")]
    started = web.post(f"/api/sessions/{session}/requests", json={"question": "把刚才的表和图再给我一次"}).json()
    assert started["state"] == "queued"
    answer = _wait_answer(web, session, started["request_id"])
    calls = list_model_calls(app.store, session)
    assert len(calls) == before + 2 and {call["purpose"] for call in calls[before:]} == {"analysis"}, "冷读续问零重算、零审核"
    assert answer["products"] == analysed["answer"]["products"], "产物按原身份沿用"
    assert answer["answer_id"] != analysed["answer"]["answer_id"]
    assert web.post(f"/api/sessions/{session}/requests", json={"question": " "}).status_code == 400


def test_reload_orders_turns_by_when_each_request_was_asked(web, app, analysed):
    """刷新后回合按请求提出的先后：待答卡属于更晚的请求，应排在已有答复之后，不随读面返回的先后。"""
    session = analysed["session"]
    app.transport.steps[:] = [lambda body: tool("c9", "ask_user", subjects=["source:orders:v1"], questions=[{
        "id": "caliber", "question": "口径按哪一种？", "impact": "两种口径的笔数不同",
        "options": [{"id": "a", "label": "甲"}, {"id": "b", "label": "乙"}]}])]
    waiting = web.post(f"/api/sessions/{session}/requests", json={"question": "口径未定，先看订单"}).json()
    for _ in range(200):
        state = web.get(f"/api/requests/{waiting['request_id']}").json()
        if state["state"] == "awaiting_confirmation":
            break
        threading.Event().wait(0.05)
    listed = web.get(f"/api/sessions/{session}/answers").json()
    assert listed[0]["asked_at"] < state["asked_at"], "答复列表与请求状态给出可比较的提出时刻"
    page = web.get("/").text
    script = page.split("<script>", 1)[1]
    init = script.split("async function init()", 1)[1]
    assert init.index("restoreCards()") < init.index("orderTurns();") < init.index("await resume();")
    assert "asked_at)" in script.split("async function loadConversation")[1].split("function orderTurns")[0]
    assert script.split("async function restoreCards")[1].count("request.asked_at)") == 1, "待答卡按其请求的提出时刻排列"


def test_page_drops_a_failed_notice_once_reading_succeeds(web):
    """断线时的失败提示在下一次成功读取后撤下，不等它自动消失。"""
    script = web.get("/").text.split("<script>", 1)[1]
    tick = script.split("async function tick()")[1].split("async function startTicker")[0]
    read = tick.split("const events = await api(")[1].split("const request = await api(")[0]
    assert "recoverNotice();" in read, "事件读取成功之后才撤下提示"
    assert "notice.failed = true" in script.split("function fail(error)")[1].splitlines()[0]


def test_a_failed_settings_save_shows_the_reason_the_service_gave(web):
    """设置测试未通过时服务返回 400 和一条说明；页面显示这条说明，而不是把整个响应体当成文字。"""
    script = web.get("/").text.split("<script>", 1)[1]
    request = script.split("async function api(method, path, body) {")[1].split("\n}\n")[0]
    harness = """
async function api(method, path, body) {%s}
const protectedFetch = async () => ({ ok: false, status: 400,
  headers: { get: () => "application/json" },
  json: async () => ({ ok: false, message: "测试未通过（network）：ConnectError", settings: null }) });
try { await api("POST", "/api/settings/test-and-save", "{}"); console.log("RESOLVED"); }
catch (error) { console.log("MESSAGE=" + error.message + ";STATUS=" + error.status); }
""" % request
    run = subprocess.run(["node", "-e", harness], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert run.returncode == 0, run.stderr
    assert run.stdout.strip() == "MESSAGE=测试未通过（network）：ConnectError;STATUS=400", \
        "页面上显示的是服务给出的失败原因"


def test_cancel_route_reports_the_real_state(web, app):
    session = open_session(app)
    release = threading.Event()

    def slow(body):
        release.wait(20)
        return final("不应提交。<!--claims:none-->")

    app.transport.steps[:] = [slow]
    started = web.post(f"/api/sessions/{session}/requests", json={"question": "你好"}).json()
    cancelled = web.post(f"/api/attempts/{started['attempt_id']}/cancel").json()
    release.set()
    assert cancelled["applied"] is True
    for _ in range(200):
        state = web.get(f"/api/requests/{started['request_id']}").json()
        if state["state"] == "cancelled":
            break
        threading.Event().wait(0.05)
    assert (state["state"], state["answer_id"]) == ("cancelled", None)
    assert web.get(f"/api/requests/{started['request_id']}/answer", params={"session_id": session}).json() == {
        "answer": None}
    assert web.get(f"/api/sessions/{session}/requests").json() == [{"request_id": started["request_id"], "question": "你好",
        "asked_at": state["asked_at"], "state": "cancelled", "stop_reason": "cancelled"}]


def _wait_answer(web, session, request_id):
    for _ in range(400):
        answer = web.get(f"/api/requests/{request_id}/answer", params={"session_id": session}).json()["answer"]
        if answer:
            return answer
        threading.Event().wait(0.05)
    raise AssertionError("正式答复没有按身份读回")
