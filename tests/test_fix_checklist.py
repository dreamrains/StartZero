"""首链修复清单的回归：每条对应 `docs/design/first-runnable-chain-fix-checklist.md` 的一个修复项。

走与 Web 相同的应用命令、真实 SQLite 与本地 Python 子进程；模型回包可回放，时钟与传输可控。
"""

import csv
import io
import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import is_review_packet, KEY, ORDERS, final, handoff, last_packet, packet, tool, verdict, LEDGER, ledger, rows, upload_two
from data_kratos.analysis import api as analysis
from data_kratos.app import create_app
from data_kratos.clients.web import Web
from data_kratos.context.api import model_view
from data_kratos.contracts.errors import Conflict, Denied, Unavailable
from data_kratos.evidence import write_api
from data_kratos.evidence.read_api import DRAFT_WITHHELD, WITHHELD
from data_kratos.llm import _config as llm_config
from data_kratos.llm._config import read_legacy_env, resolve_config
from data_kratos.llm._config import test_and_save as save_settings
from data_kratos.llm._http import HttpTransport
from data_kratos.llm._replay import ScriptedTransport
from data_kratos.llm._wire import TransportError
from data_kratos.publication.api import parse_verdict
from data_kratos.llm.api import (PRESET, PROTOCOL, ModelRequest, ResolvedConfig, Unconfigured, count_input, profile_for,
                                 sse, stream_request)
from data_kratos.read.api import pending_card, read_run, request_answer, result_file, result_view
from data_kratos.runtime import _loop, _publish, _tools
from data_kratos.runtime import api as runtime
from data_kratos.runtime.api import (answer_confirmation, cancel_attempt, confirm_source_description, open_session,
                                     replace_source_version, request_state, revoke_source, start_request, submit_request,
                                     upload_source)
from data_kratos.storage.api import (get_artifact, list_model_calls, read_attempt, read_card, read_events,
                                     read_execution, read_history, read_result, request_attempts)
from data_kratos.sources.read_api import read_version

ORDERS_BYTES = ORDERS.read_bytes()
COUNT = "orders = data('orders')\nemit_table('orders', orders, title='订单明细')\nemit_value('count', len(orders))\n"
TITLE_A, TITLE_B = "A 专线订单明细（内部）", "B 订单明细"
A_ROWS, B_ROWS = "| 987654321 | 123456789 |", "| 5 | 10 | 15 | 20 | 25 |"


def orders(app, data=ORDERS_BYTES, name="orders.csv"):
    session = open_session(app)
    upload_source(app, session, name, data)
    return session


def run_python(call_id="c1", inputs=None, code="", **extra):
    return lambda body: tool(call_id, "run_analysis", mode="python",
                             inputs=inputs or [{"name": "orders", "ref": "source:orders:v1"}], code=code, **extra)


def group(name, title):
    return (f"{name} = data('{name}')\n"
            f"emit_table('{name}_orders', {name}, title='{title}')\n"
            f"emit_chart('{name}_chart', table='{name}_orders', kind='bar', x='order_date', y='amount', title='{title}图')\n"
            f"emit_value('{name}_count', len({name}))\n")


def calls(app, session_id, request_id=None):
    return list_model_calls(app.store, session_id, request_id=request_id)


def purposes(app, session_id, request_id=None):
    return [call["purpose"] for call in calls(app, session_id, request_id)]


def history_packet(app, session, call_id):
    """持久历史里发给 ``call_id`` 的回包。"""
    found = [row["message"] for row in read_history(app.store, session) if row["message"].get("tool_call_id") == call_id]
    assert found, f"历史里没有 {call_id} 的回包"
    return json.loads(found[-1]["content"])


def basis_of(sent, index):
    """第 index 次派发若是审核，取其依据。"""
    body = sent[index]["body"]
    assert is_review_packet(body)
    return json.loads(body["messages"][-1]["content"])


def clock(app, monkeypatch, start=None):
    """受控时钟：主循环与发布层共用。"""
    app.budget = replace(app.budget, timeout_s=300.0)
    now = [start or time.time()]
    for module in (_loop, _publish):
        monkeypatch.setattr(module, "time", lambda: now[0])
    return now


def wait_until(predicate, seconds=20):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


# ---------------------------------------------------------------- 运行收口


def test_nonfinite_table_is_rejected_while_independent_results_stay(app):
    """零基期计算产出含 inf 的表：该成员按失败登记，同次独立有效的表与值照常可读，尝试正常收口。"""
    session = orders(app)
    code = ("orders = data('orders')\n"
            "base = orders[orders['order_id'] == 'o3']['amount'].iloc[0]\n"
            "rates = orders.assign(rate=(orders['amount'] - base) / base)\n"
            "emit_table('growth', rates, title='相对零基期的变化率')\n"
            "emit_table('amounts', orders[['order_id', 'amount']].dropna(), title='有效金额')\n"
            "emit_value('total', float(orders['amount'].sum()))\n")
    app.transport.steps[:] = [run_python(code=code), lambda body: final(handoff("有效金额合计 100。[[p1]] [[p2]]", dict(kind="table", ref="p1"), dict(kind="value", ref="p2"))),
                              lambda body: verdict("b1")]
    result = submit_request(app, session, "以 o3 为基期算变化率，并给出有效金额")
    assert (result["state"], result["executions"]) == ("committed", 1)
    run = packet(app.transport.sent, 1, "c1")
    assert run["status"] == "completed"
    assert [item["name"] for item in run["failed"]] == ["growth"], "含非有限值的表只有它自己失败"
    assert "非有限" in run["failed"][0]["message"] and "rate" in run["failed"][0]["message"]
    assert [item["kind"] for item in run["results"]] == ["stdout", "table", "value"]
    view = request_answer(app, session, result["request_id"])
    assert [item["kind"] for item in view["product_views"]] == ["table", "value"]
    assert (view["product_views"][0]["row_count"], view["product_views"][1]["meta"]["value"]) == (5, 100.0)
    assert read_run(app, result["attempt_id"])["stage"] == "committed"


def test_registration_failure_reports_the_real_step_and_the_attempt_settles(app, monkeypatch):
    """登记处意外失败：该步骤显示真实失败，没有“计算完成”或成功产物，尝试有持久终态，同键重送读回该状态。"""
    def broken(store, execution, results, artifacts=None, clock=None):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(analysis, "register_result", broken)
    session = orders(app)
    app.transport.steps[:] = [run_python(code="emit_table('t', data('orders'))"),
                              lambda body: final("本次计算的结果没能登记，没有可用的数字。<!--claims:none-->")]
    result = submit_request(app, session, "统计一下")
    closed = packet(app.transport.sent, 1, "c1")
    assert (closed["registration_failed"], closed["error"]) == (True, "OperationalError")
    assert closed["execution_state"] == "unknown" and not closed.get("not_executed")
    assert "disk I/O error" in closed["message"] and "execution_id" not in closed and "results" not in closed
    assert (result["state"], result["executions"], result["review"]) == ("committed", 0, "none")
    stages = [event["payload"].get("stage") for event in read_events(app.store, session)]
    assert "computing" in stages and "execution_failed" in stages and "computed" not in stages
    assert rows(app, "SELECT COUNT(*) FROM executions")[0][0] == rows(app, "SELECT COUNT(*) FROM results")[0][0] == 0
    assert read_run(app, result["attempt_id"])["stage"] == "committed"
    assert read_attempt(app.store, result["attempt_id"])["facts"]["last_execution"] == "registration_failed"
    assert request_answer(app, session, result["request_id"])["products"] == []
    sent = len(app.transport.sent)
    again = submit_request(app, session, "统计一下", request_id=result["request_id"])
    assert (again["state"], again["answer_id"], len(app.transport.sent)) == ("committed", result["answer_id"], sent)


def test_unexpected_exception_in_the_loop_leaves_a_recorded_terminal_state(app, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("视图构造失败")

    monkeypatch.setattr(_loop, "model_view", boom)
    session = open_session(app)
    result = submit_request(app, session, "你好", request_id="req_boom")
    assert (result["state"], result["stop_reason"]) == ("failed", "internal_error")
    assert read_events(app.store, session)[-1]["payload"] == {
        "state": "failed", "reason": "internal_error", "detail": "RuntimeError: 视图构造失败"}
    assert read_run(app, result["attempt_id"])["stage"] == "failed" and app.transport.sent == []


def test_an_exhausted_replay_script_fails_explicitly_and_the_attempt_settles(app):
    session = open_session(app)
    result = submit_request(app, session, "你好")
    assert (result["state"], result["stop_reason"], len(app.transport.sent)) == ("failed", "script_exhausted", 1)
    assert read_events(app.store, session)[-1]["payload"]["state"] == "failed"


# ---------------------------------------------------------------- 硬截止、在途取消及迟到回报


def test_budget_exhausted_after_review_preparation_dispatches_no_review(app, monkeypatch):
    now = clock(app, monkeypatch)
    session = orders(app)
    app.hooks["before_review"] = lambda attempt: now.__setitem__(0, now[0] + 1000)  # 审核准备完成、实际派发前耗尽
    app.transport.steps[:] = [run_python(code=COUNT, independent=["table"]), lambda body: final("共 6 笔订单。[[p1]] [[p2]]\n<!--claims:new-->"),
                              lambda body: verdict("b1")]
    result = submit_request(app, session, "一共几笔订单？同时交订单明细表。")
    assert (result["state"], result["stop_reason"], len(app.transport.sent)) == ("committed", "budget_exhausted", 2)
    view = request_answer(app, session, result["request_id"])
    assert (view["status"], view["delivery"], view["blocks"]) == ("stopped", "partial", [])
    assert "运行已停止（budget_exhausted）" in view["body"] and "共 6 笔" not in view["body"], "只按截止前的适格回执结算"
    assert len(view["products"]) == 2 and purposes(app, session) == ["analysis", "analysis"]
    review = read_attempt(app.store, result["attempt_id"])["facts"]["review"]
    assert (review["state"], review["reason"], review["hard_stop"]) == ("not_dispatched", "budget_exhausted", True)


def test_direct_answer_returning_after_the_deadline_is_not_committed(app, monkeypatch):
    now = clock(app, monkeypatch)
    session = orders(app)

    def late(body):  # 迟到的直答：没有计算，声明没有新主张
        now[0] += 1000
        return final("分位数是把数据等分的取值点。<!--claims:none-->")

    app.transport.steps[:] = [late]
    bare = submit_request(app, session, "解释一下分位数", request_id="req_late_bare")
    assert (bare["state"], bare["stop_reason"], len(app.transport.sent)) == ("stopped", "budget_exhausted", 1), "迟到的直答不正常保存"
    assert request_answer(app, session, "req_late_bare") is None
    assert purposes(app, session, "req_late_bare") == ["analysis"], "迟到回包按原尝试记账"
    assert read_events(app.store, session)[-1]["payload"]["state"] == "stopped"

    def late_with_results(body):  # 已有登记产物时只按截止前的适格回执结算，迟到正文不进入答复
        now[0] += 1000
        return final("P75 是 30。这是迟到的正文。\n<!--claims:new-->")

    now[0] = time.time()
    app.transport.steps[:] = [run_python(code=COUNT, independent=["table"]), late_with_results, lambda body: verdict("b1")]
    result = submit_request(app, session, "分布怎样？同时交明细和笔数。", request_id="req_late")
    assert (result["state"], result["stop_reason"], len(app.transport.sent)) == ("committed", "budget_exhausted", 3)
    view = request_answer(app, session, "req_late")
    assert view["blocks"] == [] and "迟到的正文" not in view["body"] and len(view["products"]) == 2
    assert purposes(app, session, "req_late") == ["analysis", "analysis"], "迟到回包按原尝试记账，审核派发为零"
    assert read_events(app.store, session)[-1]["payload"]["state"] == "committed"


def test_review_verdict_returning_after_the_deadline_does_not_enter_the_commit(app, monkeypatch):
    now = clock(app, monkeypatch)
    session = orders(app)

    def late_verdict(body):
        now[0] += 1000
        return verdict("b1")

    app.transport.steps[:] = [run_python(code=COUNT), lambda body: final("共 6 笔订单。[[p1]] [[p2]]\n<!--claims:new-->"),
                              late_verdict]
    result = submit_request(app, session, "一共几笔订单？")
    assert (result["state"], result["stop_reason"], len(app.transport.sent)) == ("committed", "budget_exhausted", 3)
    view = request_answer(app, session, result["request_id"])
    assert (view["status"], view["blocks"]) == ("stopped", []), "截止后才到的裁决不进入提交"
    assert read_attempt(app.store, result["attempt_id"])["facts"]["review"]["state"] == "late"
    assert purposes(app, session) == ["analysis", "analysis", "review"], "在途审核回报归原尝试的内部记录"


def test_a_tool_in_the_same_batch_is_not_executed_once_the_deadline_passes(app, monkeypatch):
    now = clock(app, monkeypatch)
    real = _loop._emit

    def emit(app_, attempt_, kind, payload):
        real(app_, attempt_, kind, payload)
        if payload.get("stage") == "computed":
            now[0] += 1000  # 第一个工具已登记完成；同批下一个调用开始之前，整轮时限已过

    monkeypatch.setattr(_loop, "_emit", emit)
    session = orders(app)
    batch = [("c1", "run_analysis", json.dumps({"mode": "python", "inputs": [{"name": "orders", "ref": "source:orders:v1"}],
                                                "code": COUNT})),
             ("c2", "run_analysis", json.dumps({"mode": "python", "inputs": [{"name": "orders", "ref": "source:orders:v1"}],
                                                "code": "print(1)"}))]
    app.transport.steps[:] = [lambda body: sse(calls=batch, finish="tool_calls"), lambda body: final("不应发出")]
    result = submit_request(app, session, "连续两次计算")
    assert (result["state"], result["stop_reason"], result["executions"]) == ("committed", "budget_exhausted", 1)
    assert history_packet(app, session, "c2") == {
        "error": "Denied", "reason": "budget_exhausted", "not_executed": True, "message": "整轮运行时间已用尽，本次调用未执行。"}
    assert len(app.transport.sent) == 1, "截止后模型与重算增量均为零"


class BlockingTransport:
    """受控阻塞传输：一直等到运行给的中止信号真正到达才中断，并记下信号是否到达。"""

    def __init__(self):
        self.sent, self.observed = [], []
        self.started = threading.Event()

    def send(self, url, body, headers, cancelled=None, *, first_write=None):
        first_write(lambda: self.sent.append(json.loads(body)))
        self.started.set()
        while True:
            if cancelled is not None and cancelled():
                self.observed.append(True)
                raise TransportError("cancelled", "已取消：在途模型传输中止")
            time.sleep(0.01)
            yield b""


def test_cancel_reaches_the_in_flight_transport_and_the_session_goes_on(app):
    session = open_session(app)
    blocking = BlockingTransport()
    app.transport = blocking
    outcome = {}

    def run():
        try:
            outcome.update(submit_request(app, session, "你好", request_id="req_block"))
        except Exception as error:  # pragma: no cover - 失败时把原因带出来
            outcome.update(error=repr(error))

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    assert blocking.started.wait(5)
    attempt_id = request_state(app, "req_block")["attempt_id"]
    began = time.monotonic()
    assert cancel_attempt(app, attempt_id)["applied"] is True
    worker.join(20)
    assert not worker.is_alive() and time.monotonic() - began < 10, "取消信号中止了在途传输，会话锁随之释放"
    assert "error" not in outcome and outcome["state"] == "cancelled"
    assert blocking.observed == [True], "取消信号实际到达传输"
    assert [call["termination"] for call in calls(app, session, "req_block")] == ["cancelled"], "中止按实际结果记在原尝试"
    assert request_answer(app, session, "req_block") is None

    app.transport = ScriptedTransport([lambda body: final("下一问照常回答。<!--claims:none-->")])
    follow = submit_request(app, session, "下一问", request_id="req_next")
    assert (follow["state"], purposes(app, session, "req_next")) == ("committed", ["analysis"])


def test_cancel_during_a_python_execution_closes_the_child_and_the_attempt(app, monkeypatch):
    session = orders(app)
    captured, request_id = [], "req_py_cancel"
    real = analysis._execution
    monkeypatch.setattr(analysis, "_execution", lambda *a, **k: captured.append(real(*a, **k)) or captured[-1])
    app.transport.steps[:] = [run_python(code="while True: pass"), lambda body: final("不应发出")]
    outcome = {}
    worker = threading.Thread(target=lambda: outcome.update(submit_request(app, session, "死循环", request_id=request_id)),
                              daemon=True)
    worker.start()
    assert wait_until(lambda: captured), "计算确实启动"
    attempt_id = request_state(app, request_id)["attempt_id"]
    cancel_attempt(app, attempt_id)
    worker.join(30)
    assert outcome["state"] == "cancelled" and outcome["stop_reason"] == "cancelled"
    record = read_execution(app.store, captured[0]["execution_id"])
    assert (record["status"], record["receipt"]["process_closed"]) == ("cancelled", True)
    assert len(app.transport.sent) == 1 and request_answer(app, session, request_id) is None


def test_http_transport_closes_an_in_flight_stream_when_cancelled():
    class Slow(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b'data: {"choices": [{"delta": {"content": "start"}}]}\n\n')
            self.wfile.flush()
            time.sleep(8)  # 很久以后才结束

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        config = ResolvedConfig("test", "zhipu", PROTOCOL, f"http://127.0.0.1:{server.server_address[1]}",
                                "glm-5.3-flash", "", "k", "t", "c", profile_for("glm-5.3-flash"))
        flag = threading.Event()
        threading.Timer(0.6, flag.set).start()
        began = time.monotonic()
        reply = stream_request(ModelRequest("analysis", 64, [{"role": "user", "content": "你好"}]), config,
                               HttpTransport(), flag.is_set)
        assert (reply.termination, reply.ok) == ("cancelled", False)
        assert time.monotonic() - began < 6, "在途读取被实际中断，而不是等上游结束"
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------- 并发同键重送


def test_concurrent_same_key_submissions_run_once_and_read_back_one_answer(app):
    session = orders(app)
    app.transport.steps[:] = [run_python(code=COUNT), lambda body: final("共 6 笔订单。[[p1]] [[p2]]\n<!--claims:new-->"),
                              lambda body: verdict("b1")]
    gate = threading.Barrier(3)

    def submit():
        gate.wait(10)
        return submit_request(app, session, "一共几笔订单？", request_id="req_race")

    with ThreadPoolExecutor(3) as pool:
        outcomes = [future.result() for future in [pool.submit(submit) for _ in range(3)]]
    assert all(item["state"] == "committed" for item in outcomes), outcomes
    assert len({item["attempt_id"] for item in outcomes}) == 1, "两个响应指向同一尝试"
    assert len({item["answer_id"] for item in outcomes}) == 1
    assert purposes(app, session, "req_race") == ["analysis", "analysis", "review"], "只有一套实际派发"
    assert [rows(app, f"SELECT COUNT(*) FROM {table}")[0][0] for table in ("executions", "answers")] == [1, 1]
    assert len(app.transport.sent) == 3

    app.transport.steps[:] = [run_python(code=COUNT), lambda body: final("共 6 笔订单。[[p1]] [[p2]]\n<!--claims:new-->"),
                              lambda body: verdict("b1")]
    async_gate = threading.Barrier(2)

    def start():
        async_gate.wait(10)
        return start_request(app, session, "一共几笔订单？", request_id="req_async")

    with ThreadPoolExecutor(2) as pool:
        started = [future.result() for future in [pool.submit(start) for _ in range(2)]]
    assert len({item["attempt_id"] for item in started}) == 1
    assert wait_until(lambda: request_state(app, "req_async")["state"] == "committed"), "完成后读回同一答复"
    assert purposes(app, session, "req_async") == ["analysis", "analysis", "review"]
    with pytest.raises(Conflict):
        submit_request(app, session, "换个问法", request_id="req_race")  # 同键异输入冲突
    assert len(app.transport.sent) == 6, "冲突零新增派发"


# ---------------------------------------------------------------- 撤权


def test_revocation_before_a_later_dispatch_removes_the_material_from_the_model_view(app):
    """A 的回包已进入历史后撤销 A：此后的分析派发与审核派发都按当前授权，不再带 A 的数据、标题或来源概况。"""
    session = upload_two(app)
    a_input, b_input = [{"name": "a", "ref": "source:a:v1"}], [{"name": "b", "ref": "source:b:v1"}]

    def revoke_then_b(body):  # 下一次派发前撤销 A
        revoke_source(app, session, "source:a:v1")
        return run_python("c2", inputs=b_input, code=group("b", TITLE_B))(body)

    app.transport.steps[:] = [run_python("c1", inputs=a_input, code=group("a", TITLE_A)), revoke_then_b,
                              lambda body: final("B 共 5 笔订单，明细见表。[[p4]]\n<!--claims:new-->"), lambda body: verdict("b1")]
    result = submit_request(app, session, "A 和 B 各有几笔订单？", request_id="req_mid")
    sent = app.transport.sent
    assert "a_orders" in json.dumps(sent[1]["body"]["messages"], ensure_ascii=False), "撤销前 A 的回包确实已进入历史"
    later = json.dumps(sent[2]["body"]["messages"], ensure_ascii=False)
    for leak in ("987654321", "123456789", TITLE_A, "a_orders", "a_chart", "a_count", "source:a:v1"):
        assert leak not in later, f"后续派发不披露已失权的数据、正文或标题：{leak}"
    assert "b_orders" in later and "source:b:v1，5 行" in later, "B 的回包与来源概况照常"
    basis = basis_of(sent, 3)
    assert [item["kind"] for item in basis["evidence"]] == ["table", "chart", "value"], "审核只拿仍可读的 B 的证据"
    assert all(item["sources"] == ["source:b:v1"] for item in basis["evidence"])
    assert [item["ref"] for item in basis["sources"]] == ["source:b:v1"], "无关来源概况不进审核"
    view = request_answer(app, session, "req_mid")
    assert (result["state"], [block["text"] for block in view["blocks"]]) == (
        "committed", ["B 共 5 笔订单，明细见表。[[p4]]"])


def test_a_truncated_draft_is_projected_by_its_own_dependencies(app):
    """撤权收回截断稿及曾实际收到 A 的自由正文，独立 B 表仍可读。"""
    session = upload_two(app)
    app.transport.steps[:] = [
        run_python("c1", inputs=[{"name": "a", "ref": "source:a:v1"}], code=group("a", TITLE_A)),
        run_python("c2", inputs=[{"name": "b", "ref": "source:b:v1"}], code=group("b", TITLE_B)),
        lambda body: sse(text=f"草稿：A 共 2 笔订单。[[p1]]\n\n{A_ROWS}\n<!--claims:ne", finish="length"),
        lambda body: final(handoff(f"B 共 5 笔订单，明细见表。[[p4]]", dict(kind="table", ref="p4"))), lambda body: verdict("b1")]
    done = submit_request(app, session, "A 和 B 各有几笔订单？", request_id="req_draft")
    assert done["state"] == "committed"
    drafts = [message for message in app.transport.sent[3]["body"]["messages"] if "草稿：A 共 2 笔" in str(message.get("content"))]
    assert drafts and set(drafts[0]) == {"role", "content"}, "撤销前草稿原文进入视图，内部标记不外露"

    revoke_source(app, session, "source:a:v1")
    seen = []
    app.transport.steps[:] = [lambda body: seen.append(body) or final("来源 B 仍可读。<!--claims:none-->")]
    assert submit_request(app, session, "再看一下")["state"] == "committed"
    text = json.dumps(seen[0]["messages"], ensure_ascii=False)
    assert "草稿：A 共 2 笔" not in text and "987654321" not in text, "截断稿按它自己引用的产物判读"
    assert "此前被输出长度截断的草稿" in text and "B 共 5 笔订单，明细见表。" in text
    assert "b_orders" in text and request_answer(app, session, "req_draft")["product_views"][0]["meta"]["row_count"] == 5


def two_sources(name, count):
    body = "".join(f"{name}{index},2026-01-05,{index + 1}\n" for index in range(count))
    code = f"{name} = data('{name}')\nemit_table('{name}_t', {name}, title='{name} 表')\n"
    return ("order_id,order_date,amount\n" + body).encode(), code


def test_two_consecutive_narrowings_keep_independent_items_in_order(app, monkeypatch):
    """连续撤权保留已核独立项，无法验证依赖的自由缺项收回，同一状态只说明一次。"""
    session = open_session(app)
    steps = []
    for name, count in (("a", 2), ("b", 3), ("c", 4), ("d", 5)):
        data, code = two_sources(name, count)
        upload_source(app, session, f"{name}.csv", data)
        steps.append(run_python(f"c_{name}", inputs=[{"name": name, "ref": f"source:{name}:v1"}], code=code))
    app.transport.steps[:] = [*steps,
                              lambda body: final(handoff("A 共 2 笔 [[p1]]\n\nB 共 3 笔 [[p2]]\n\nC 共 4 笔 [[p3]]\n\n"
                                                 "D 共 5 笔 [[p4]]",
                                                 *(dict(kind="table", ref=f"p{i}") for i in range(1, 5)))),
                              lambda body: verdict("b1", "b2", "b3", "b4", missing=["E 的数据缺失"])]
    revocations = ["a", "b"]

    original_commit = _publish.commit_answer

    def revoke_next(store, answer, expected_state):  # 每次在可用性准备和原子提交之间撤权一次
        if revocations:
            revoke_source(app, session, f"source:{revocations.pop(0)}:v1")
        return original_commit(store, answer, expected_state)

    monkeypatch.setattr(_publish, "commit_answer", revoke_next)
    result = submit_request(app, session, "各 source 有几笔订单？", request_id="req_twice")
    view = request_answer(app, session, "req_twice")
    assert (result["state"], view["delivery"]) == ("committed", "partial")
    assert not view["blocks"], "没有单独核定来源的自由正文随审材收窄"
    assert [item["meta"]["title"] for item in view["product_views"]] == ["c 表", "d 表"]
    assert "E 的数据缺失" not in view["body"], "自由缺项的独立依赖未获证"
    assert view["body"].count("答复正文或审核说明所依据的部分材料当前不可核对") == 1
    assert view["body"].count("已不可读") == 1, "连续两次收窄只说明一次"
    assert "A 共 2 笔" not in json.dumps(view, ensure_ascii=False) and "B 共 3 笔" not in json.dumps(view, ensure_ascii=False)
    assert purposes(app, session, "req_twice") == ["analysis"] * 5 + ["review"], "一次审核"
    assert result["executions"] == 4, "零自动重算"


# ---------------------------------------------------------------- 审核触发、有效取证和不可用裁决

LONG_ORDERS = ("order_id,order_date,amount\n" + "".join(f"o{index},2026-01-05,\n" for index in range(30))
               + "".join(f"o{index},2026-01-06,{100 + index}\n" for index in range(30, 40))).encode()
MEMBERS = ("member_id,level\n" + "".join(f"m{index},{index % 7}\n" for index in range(500))).encode()


def test_review_sees_counter_evidence_beyond_the_preview_and_skips_unrelated_tables(app):
    """候选称金额列缺失，而金额都在第 30 行之后；另有一张无关的长表。审核请求确有反证与原问，排除无关长表。"""
    session = open_session(app)
    upload_source(app, session, "orders.csv", LONG_ORDERS)
    upload_source(app, session, "members.csv", MEMBERS)
    app.transport.steps[:] = [
        run_python("c1", code="orders = data('orders')\nemit_table('orders', orders, title='订单明细')\n"),
        run_python("c2", inputs=[{"name": "members", "ref": "source:members:v1"}],
                   code="members = data('members')\nemit_table('members', members, title='会员长表')\n"),
        lambda body: final("共 40 笔订单；金额列缺失，无法分析金额。[[p1]]\n<!--claims:new-->"), lambda body: verdict("b1")]
    result = submit_request(app, session, "订单有多少？金额能分析吗？", request_id="req_counter")
    assert result["state"] == "committed"
    basis = basis_of(app.transport.sent, 3)
    assert basis["question"] == "订单有多少？金额能分析吗？" and basis["candidate"][0]["text"].startswith("共 40 笔订单")
    assert [item["id"] for item in basis["evidence"]] == ["E1"], "无关来源的长表不进审核"
    text = json.dumps(basis, ensure_ascii=False)
    assert "members" not in text and "会员长表" not in text
    entry = basis["evidence"][0]
    assert (entry["sources"], entry["parents"], entry["cited"]) == (["source:orders:v1"], [], True), "带实际源版与父依据"
    assert (entry["row_count"], entry["profile"]["amount"]) == (40, {"non_null": 10, "min": 130, "max": 139})
    beyond = [row for row in entry["rows"] if row["amount"] is not None]
    assert beyond and all(row["order_id"] in {f"o{index}" for index in range(30, 40)} for row in beyond), "默认预览之后的行进入审核"
    assert len(entry["rows"]) < 40 and entry["omitted"] == 40 - len(entry["rows"]), "长表按需要供料，不是全量"
    assert [item["ref"] for item in basis["sources"]] == ["source:orders:v1"], "无关来源概况不进审核"
    execution = basis["executions"][0]
    assert (execution["execution_id"], execution["mode"], execution["failed"]) == (
        packet(app.transport.sent, 2, "c1")["execution_id"], "python", [])


def test_business_values_in_the_view_trigger_one_review_without_declaration_or_citation(app):
    session = orders(app)
    app.transport.steps[:] = [run_python(code=COUNT), lambda body: final("共 6 笔订单。"), lambda body: verdict("b1")]
    computed = submit_request(app, session, "一共几笔订单？", request_id="req_trigger_run")
    assert (computed["state"], computed["review"]) == ("committed", "passed")
    assert purposes(app, session, "req_trigger_run") == ["analysis", "analysis", "review"], "实际计算后终稿漏声明、漏引用，仍审核一次"

    app.transport.steps[:] = [lambda body: tool("c1", "inspect", kind="source", ref="source:orders:v1", limit=10),
                              lambda body: final("第一行金额是 10。"), lambda body: verdict("b1")]
    previewed = submit_request(app, session, "第一行是什么", request_id="req_trigger_preview")
    assert (previewed["state"], previewed["review"], previewed["executions"]) == ("committed", "passed", 0)
    assert purposes(app, session, "req_trigger_preview") == ["analysis", "analysis", "review"], "来源预览把业务值送入模型，审核一次"


# Each rejection starts with a valid verdict. Change only the field under test.
_KEEP = {"id": "b1", "action": "keep"}
_REMOVE = {"id": "b1", "action": "remove", "reason": "数值无依据"}
_ALLOWED = {"verdicts": [_KEEP], "missing": []}
_NO_MISSING = {"verdicts": [_KEEP]}
_CONFLICT = {"verdicts": [_REMOVE, _KEEP], "missing": []}


def _parse_reply(reply):
    return parse_verdict(json.dumps(reply, ensure_ascii=False))


def test_review_accepts_minimal_keep_and_explicit_gaps():
    assert _parse_reply(_ALLOWED) == _parse_reply({"keep": ["b1"], "missing": []}) == _ALLOWED
    for action in (_REMOVE, dict(_KEEP, reason="可以"), dict(_KEEP, action="limit", reason="范围", text="仅限四月")):
        reply = {"verdicts": [action], "missing": ["少了四月汇总"]}
        assert _parse_reply(reply) == reply


@pytest.mark.parametrize("reply", [
    pytest.param(_NO_MISSING, id="missing-absent"),
    pytest.param(dict(_ALLOWED, missing=3), id="missing-number"),
    pytest.param(dict(_ALLOWED, missing="无"), id="missing-string"),
    pytest.param(dict(_ALLOWED, missing=[None]), id="missing-null-element"),
    pytest.param(dict(_ALLOWED, missing=[" "]), id="missing-blank-element"),
    pytest.param(dict(_ALLOWED, missing=[{"item": "全期间汇总", "detail": "少了四月"}]), id="missing-object"),
    pytest.param(dict(_ALLOWED, verdicts="b1 keep"), id="verdicts-string"),
    pytest.param(dict(_ALLOWED, verdicts=[dict(_KEEP, id=1)]), id="id-number"),
    pytest.param(dict(_ALLOWED, verdicts=[dict(_KEEP, reason="可以", text=5)]), id="text-number"),
    pytest.param(dict(_ALLOWED, verdicts=[dict(_KEEP, reason="可以", action="")]), id="empty-action"),
    pytest.param(dict(_ALLOWED, verdicts=[dict(_KEEP, reason="可以", action="approve")]), id="unknown-action"),
    pytest.param(dict(_ALLOWED, verdicts=[dict(_KEEP, action="limit", reason="范围", text="")]), id="limit-no-text"),
    pytest.param(dict(_ALLOWED, verdicts=[dict(_KEEP, action="remove")]), id="remove-no-reason"),
    pytest.param(_CONFLICT, id="conflicting-verdicts"),
])
def test_review_rejects_one_invalid_field(reply):
    assert _parse_reply(reply) is None


@pytest.mark.parametrize(("reply", "computed"), [
    pytest.param(_ALLOWED, True, id="minimal-keep"),
    pytest.param(_NO_MISSING, True, id="missing-with-products"),
    pytest.param(_NO_MISSING, False, id="missing-preview"),
    pytest.param(_CONFLICT, True, id="conflict-with-products"),
    pytest.param(_CONFLICT, False, id="conflict-preview"),
])
def test_review_delivery_after_a_single_ruling(app, data_dir, config_dir, reply, computed):
    session = orders(app)
    if computed:
        start = run_python(code=COUNT)
        question, claim = "一共几笔订单？", "共 6 笔订单。"
        draft = claim + "[[p1]] [[p2]]\n<!--claims:new-->"
    else:
        start = lambda body: tool("c1", "inspect", kind="source", ref="source:orders:v1", limit=10)
        question = "第一行是什么"
        draft = claim = "第一行金额是 10。"
    app.transport.steps[:] = [start, lambda body: final(draft), lambda body: final(json.dumps(reply))]
    result = submit_request(app, session, question)
    attempt, request = result["attempt_id"], result["request_id"]
    assert purposes(app, session) == ["analysis", "analysis", "review"]
    assert result["executions"] == int(computed)
    assert [b["id"] for b in basis_of(app.transport.sent, -1)["candidate"]] == ["b1"]
    reopened = create_app(data_dir, config_dir, transport=ScriptedTransport([]))
    view = request_answer(reopened, session, request)
    assert view == request_answer(app, session, request)
    assert read_run(reopened, attempt)["stage"] == result["state"]
    assert read_events(reopened.store, session)[-1]["payload"]["state"] == result["state"]
    expected = "passed" if reply == _ALLOWED else "unavailable"
    assert result["review"] == read_attempt(reopened.store, attempt)["facts"]["review"]["state"] == expected
    if expected == "unavailable":
        assert result["stop_reason"] == "review_unavailable"
    if not computed:
        assert (result["state"], result["answer_id"], view) == ("failed", None, None)
        return
    assert result["state"] == "committed"
    assert view["review"]["state"] == expected
    outputs = last_packet(app.transport.sent, "c1")["results"]
    assert [(item["kind"], item.get("product_ref")) for item in outputs] == [
        ("stdout", None), ("table", "p1"), ("value", "p2")]
    assert view["products"] == [outputs[2]["ref"]]  # 旧稿只保独立笔数，明细引用不授予原件。
    if expected == "passed":
        # 旧 claims:new 未声明逐项所求，审核通过不自动证明全部交付。
        assert result["delivery"] == "unknown" and claim in view["body"]
        assert [block["action"] for block in view["blocks"]] == ["keep"]
    else:
        assert (result["delivery"], view["status"], view["blocks"]) == ("partial", "review_incomplete", [])
        assert claim not in view["body"]


def test_only_explicitly_reused_old_results_enter_the_review_and_the_delivery(app):
    session = orders(app)
    upload_source(app, session, "other.csv", b"x\n1\n2\n3\n")

    def old(index, ref):
        app.transport.steps[:] = [run_python(f"c{index}", inputs=[{"name": "s", "ref": ref}], code=f"emit_table('t{index}', data('s'))"),
                                  lambda body, i=index: final(handoff(f"旧答 {i}。[[p1]]", dict(kind="table", ref="p1"))), lambda body: verdict("b1")]
        return submit_request(app, session, f"旧问 {index}", request_id=f"req_old{index}")

    old(0, "source:orders:v1")
    old(1, "source:other:v1")
    first, second = request_answer(app, session, "req_old0"), request_answer(app, session, "req_old1")
    table1, table2 = first["products"][0], second["products"][0]
    app.transport.steps[:] = [
        lambda body: tool("r1", "inspect", kind="answer", ref=f"answer:{first['answer_id']}"),  # 明确复用：之后沿原引用引用它
        lambda body: tool("r2", "inspect", kind="result", ref=table2),  # 仅浏览，不引用
        lambda body: final(handoff("沿用之前的订单表：本期订单集中在 1 月上旬。[[p1]]", dict(kind="table", ref="p1"))), lambda body: verdict("b1")]
    assert submit_request(app, session, "结合之前的表说说本期", request_id="req_reuse")["state"] == "committed"
    basis = basis_of(app.transport.sent, -1)
    assert [(item["kind"], item["reused"]) for item in basis["evidence"]] == [("table", "此前已发布的结果，本轮按原身份读回")]
    text = json.dumps(basis, ensure_ascii=False)
    assert table2 not in text and "旧答 1" not in text, "仅浏览的旧材料不进审核"
    assert [item["ref"] for item in basis["sources"]] == ["source:orders:v1"]
    view = request_answer(app, session, "req_reuse")
    assert (view["products"], view["review"]["state"]) == ([table1], "passed")
    revoke_source(app, session, "source:other:v1")
    narrowed = request_answer(app, session, "req_reuse")
    assert narrowed["blocks"] == view["blocks"] and narrowed["products"] == view["products"]


def test_a_useful_insight_keeps_its_limit_on_cold_read_and_an_unfounded_claim_is_removed(app, data_dir, config_dir):
    session = orders(app)
    limited = "本表 5 个有效金额的 P75 为 30 [E1]，只说明这份样本，不外推到其他期间。"
    ruling = json.dumps({"verdicts": [
        {"id": "b1", "action": "limit", "reason": "限定适用范围", "text": limited},
        {"id": "b2", "action": "remove", "reason": "证据不支持收益结论", "text": ""}], "missing": []})
    app.transport.steps[:] = [run_python(code="emit_table('amounts', data('orders')[['order_id', 'amount']].dropna())"),
                              lambda body: final("说明本表订单金额普遍不高。本表 5 个有效金额的 P75 为 30 [[p1]]，只说明这份样本，不外推到其他期间。\n\n高价订单已证明带来收益增长。\n<!--claims:new-->"),
                              lambda body: final(ruling)]
    result = submit_request(app, session, "金额分布说明什么？", request_id="req_insight")
    view = request_answer(create_app(data_dir, config_dir, transport=ScriptedTransport([])), session, "req_insight")  # 冷读
    assert (result["state"], [block["action"] for block in view["blocks"]]) == ("committed", ["limit"])
    assert view["blocks"][0]["text"] == "本表 5 个有效金额的 P75 为 30 [[p1]]，只说明这份样本，不外推到其他期间。"
    assert "已证明" not in view["body"] and "收益增长" not in view["body"], "无依据的确定收益不发布"
    assert view["delivery"] == "partial"


# ---------------------------------------------------------------- 模型配置随请求生效

ASK = {"subjects": ["source:ledger:v1"],
       "questions": [{"id": "cost", "question": "净额要扣哪些成本？", "impact": "券成本与渠道费都扣得 85，仅扣券成本得 100",
                      "options": [{"id": "both", "label": "券成本与渠道费都扣"}, {"id": "coupon", "label": "仅扣券成本"}]}]}
BOTH = [{"id": "cost", "option_id": "both"}]
NET = ("ledger = data('ledger')\nvalues = dict(zip(ledger['item'], ledger['value']))\n"
       "net = values['amount'] - values['coupon'] - values['channel_fee']\n"
       "emit_value('net', int(net), unit='元', label='净额', scope='amount 减去券成本与渠道费')\n")


def ledger_python(code=NET, call_id="c1"):
    return run_python(call_id, inputs=[{"name": "ledger", "ref": "source:ledger:v1"}], code=code)


def ask(app):
    session = ledger(app)
    app.transport.steps[:] = [lambda body: tool("a1", "ask_user", **ASK)]
    waiting = submit_request(app, session, "算一下这笔的净额。")
    assert waiting["state"] == "awaiting_confirmation"
    return session, waiting


def test_a_request_keeps_its_pinned_config_for_the_review_and_the_confirmation_resume(app):
    tester = ScriptedTransport([lambda body: sse(text="OK")] * 10)

    def switch(model, base_url):  # 模拟用户在设置页测试并保存新的生效设置
        assert save_settings(app.config_dir, {**PRESET, "model": model, "base_url": base_url, "reasoning_effort": "",
                                              "api_key": KEY}, tester)[0]

    session = ledger(app)
    app.hooks["before_review"] = lambda attempt: switch("GLM-5.3-Flash", "https://second.invalid/v4")  # 成文之后
    app.transport.steps[:] = [ledger_python(), lambda body: final("净额为 85。[[p1]]\n<!--claims:new-->"),
                              lambda body: verdict("b1")]
    assert submit_request(app, session, "算一下净额", request_id="req_cfg1")["state"] == "committed"
    sent = app.transport.sent
    assert [call["config_version"] for call in calls(app, session, "req_cfg1")] == ["local-v1"] * 3
    assert (sent[2]["url"], sent[2]["body"]["model"]) == (
        "https://open.bigmodel.cn/api/paas/v4/chat/completions", "glm-5.3-flash"), "审核沿原请求固定的配置"
    app.hooks.clear()
    app.transport.steps[:] = [lambda body: final("好的。<!--claims:none-->")]
    assert submit_request(app, session, "你好", request_id="req_cfg2")["state"] == "committed"
    assert (sent[3]["url"], sent[3]["body"]["model"]) == (
        "https://second.invalid/v4/chat/completions", "GLM-5.3-Flash"), "新请求用新版本"
    assert [call["config_version"] for call in calls(app, session, "req_cfg2")] == ["local-v2"]

    session, waiting = ask(app)  # 待答期间再切换：恢复沿原配置
    switch("glm-5.3-flash", "https://third.invalid/v4")
    app.transport.steps[:] = [lambda body: final("已按口径处理。<!--claims:none-->")]
    done = answer_confirmation(app, session, waiting["card_id"], BOTH)
    assert (done["state"], done["attempt_id"]) == ("committed", waiting["attempt_id"])
    assert (sent[5]["url"], sent[5]["body"]["model"]) == (
        "https://second.invalid/v4/chat/completions", "GLM-5.3-Flash"), "确认恢复沿原请求固定的配置"
    stored = json.dumps(read_attempt(app.store, waiting["attempt_id"])["facts"]["config"], ensure_ascii=False)
    assert KEY not in stored and "api_key" not in stored, "历史只保配置与凭据版本标识"


def test_legacy_env_supplies_only_three_fields_and_gaps_stop_before_dispatch(tmp_path, data_dir, config_dir):
    env = tmp_path / ".env"
    env.write_text("MODEL_ID=openai/glm-5.3-flash\nAPI_BASE=https://open.bigmodel.cn/api/paas/v4\nAPI_KEY=sk-env-key\n"
                   "MAIN_REASONING_EFFORT=high\nMOONSHOT_API_KEY=sk-other\nexport OTHER=1\n", encoding="utf-8")
    assert set(read_legacy_env(env)) == {"MODEL_ID", "API_BASE", "API_KEY"}
    explicit = resolve_config(config_dir, env)
    assert (explicit.source, explicit.model, explicit.reasoning_effort) == ("explicit", "glm-5.3-flash", ""), "推理设置不从 .env 读"
    tester = ScriptedTransport([lambda body: sse(text="OK")])
    assert save_settings(config_dir, {**PRESET, "api_key": KEY}, tester)[0]
    assert (resolve_config(config_dir, env).source, resolve_config(config_dir).source) == ("explicit", "saved"), "显式来源优先于已保存连接"
    gapped = tmp_path / "gapped.env"
    gapped.write_text("MODEL_ID=glm-5.3-flash\nAPI_BASE=https://open.bigmodel.cn/api/paas/v4\n", encoding="utf-8")
    bare = create_app(data_dir, config_dir, legacy_env=gapped, transport=ScriptedTransport([]))
    with pytest.raises(Unconfigured) as caught:
        submit_request(bare, open_session(bare), "你好")
    assert caught.value.reason == "explicit_incomplete"
    assert bare.transport.sent == [] and list_model_calls(bare.store, open_session(bare)) == [], "缺项时零派发"


def test_a_request_whose_pinned_credential_is_gone_fails_before_dispatch(app, data_dir, config_dir):
    session, waiting = ask(app)
    (config_dir / "credentials.json").write_text(json.dumps({}), encoding="utf-8")  # 重启前原凭据已被移除
    reopened = create_app(data_dir, config_dir, transport=ScriptedTransport([lambda body: final("不应发出")]))
    done = answer_confirmation(reopened, session, waiting["card_id"], BOTH)
    assert (done["state"], done["stop_reason"], len(reopened.transport.sent)) == ("failed", "credential_unavailable", 0)
    assert read_events(reopened.store, session)[-1]["payload"]["reason"] == "credential_unavailable"
    assert read_card(reopened.store, waiting["card_id"])["reply"] == {"answers": BOTH}, "用户的答复保留"


# ---------------------------------------------------------------- 来源说明修订与派生值口径

FORM1 = {"grain": "每行一个科目", "columns": {"value": {"meaning": "金额", "unit": "元"}}}
FORM2 = {"grain": "每行一个科目", "columns": {"value": {"meaning": "金额", "unit": "美元"}}}


def test_the_description_revision_adopted_by_the_analysis_is_what_review_and_old_answer_read_back(app):
    session = ledger(app)
    ref = "source:ledger:v1"
    assert confirm_source_description(app, session, ref, 0, FORM1)["revision"] == 1
    app.hooks["before_review"] = lambda attempt: confirm_source_description(app, session, ref, 1, FORM2)  # 分析之后、审核之前
    app.transport.steps[:] = [lambda body: tool("c0", "inspect", kind="source", ref=ref), ledger_python(),
                              lambda body: final("净额为 85 元。[[p1]]\n<!--claims:new-->"), lambda body: verdict("b1")]
    assert submit_request(app, session, "算一下净额：券成本和渠道费两项都扣。", request_id="req_rev1")["state"] == "committed"
    assert packet(app.transport.sent, 1, "c0")["description"]["revision"] == 1, "分析读到的是第 1 版"
    source = basis_of(app.transport.sent, 3)["sources"][0]
    assert (source["ref"], source["description_revision"], source["description"]) == (ref, 1, FORM1), "审核沿分析实际采用的第 1 版"
    execution = read_execution(app.store, packet(app.transport.sent, 2, "c1")["execution_id"])
    assert (execution["inputs"][0]["description_revision"], execution["inputs"][0]["description"]["grain"]) == (1, "每行一个科目")
    old = request_answer(app, session, "req_rev1")
    assert old["sources"] == [{"ref": ref, "description_revision": 1, "description": FORM1}], "旧答按当时的绑定读回"
    net = old["product_views"][0]["meta"]
    assert (net["unit"], net["unit_declared"]) == ("", "元")  # 自定义净额没有可复核的列映射
    assert "85 元" in old["body"]
    assert read_version(app.store, session, ref).sha256 == sha256(LEDGER).hexdigest(), "原件摘要不变"

    app.hooks.clear()
    upload_source(app, session, "plain.csv", b"x\n1\n2\n")  # 没有已确认说明的来源
    app.transport.steps[:] = [lambda body: tool("c0", "inspect", kind="source", ref=ref),
                              lambda body: tool("c1", "inspect", kind="source", ref="source:plain:v1", limit=2),
                              lambda body: final("科目表的金额单位是美元。<!--claims:new-->"), lambda body: verdict("b1")]
    assert submit_request(app, session, "科目表的金额单位是什么？", request_id="req_rev2")["state"] == "committed"
    assert packet(app.transport.sent, 5, "c0")["description"]["revision"] == 2, "新问采用第 2 版"
    assert packet(app.transport.sent, 6, "c1")["description"] is None, "说明缺省的来源如实为空"
    adopted = [(ref, 2), ("source:plain:v1", None)]
    assert [(item["ref"], item["description_revision"]) for item in basis_of(app.transport.sent, 7)["sources"]] == adopted
    assert [(item["ref"], item["description_revision"]) for item in request_answer(app, session, "req_rev2")["sources"]] == adopted
    with pytest.raises(Conflict):
        confirm_source_description(app, session, ref, 1, FORM1)  # 过期表单：不写入
    assert read_version(app.store, session, ref).description["revision"] == 2


def test_same_source_revisions_follow_their_own_executions_in_audit_and_cold_read(app):
    session = ledger(app)
    ref = "source:ledger:v1"
    confirm_source_description(app, session, ref, 0, FORM1)

    def read_revised_detail(_):
        confirm_source_description(app, session, ref, 1, FORM2)
        return tool("adopt", "inspect", kind="source", ref=ref)

    def calculate(call_id):
        return lambda _: tool(call_id, "run_analysis", mode="method", method="describe.numeric@1",
                              inputs=[{"name": "t", "ref": ref}], args={"input": "t", "column": "value"})

    app.transport.steps[:] = [calculate("first"), read_revised_detail, calculate("second"),
                              lambda _: final(handoff("分别保留两套口径。[[p1]] [[p2]]",
                                                       {"kind": "summary", "ref": "p1"}, {"kind": "summary", "ref": "p2"})),
                              lambda _: verdict("b1")]
    run = submit_request(app, session, "同时列出两次执行采用的实际口径。")
    expected = []
    for revision, call_id, form in ((1, "first", FORM1), (2, "second", FORM2)):
        identity = last_packet(app.transport.sent, call_id)["execution_id"]
        execution = read_execution(app.store, identity)
        assert execution["inputs"][0]["description_revision"] == revision
        expected.append({"ref": ref, "description_revision": revision, "description": form, "execution_ids": [identity]})
    sent = basis_of(app.transport.sent, 4)
    assert [{key: source[key] for key in expected[0]} for source in sent["sources"]] == expected
    cold = Web(create_app(app.store.root, app.config_dir, transport=ScriptedTransport([])))
    route = f"/api/sessions/{session}/answers/{run['answer_id']}"
    code, answer, _ = cold.handle("GET", route, {}, b"")
    assert code == 200 and answer["delivery"] == "full" and answer["sources"] == expected
    assert purposes(app, session) == ["analysis"] * 4 + ["review"]
    revoke_source(app, session, ref)
    code, redacted, _ = cold.handle("GET", route, {}, b"")
    assert code == 200 and redacted["sources"] == [dict(item,status="revoked") for item in expected]
    assert redacted["products"] == answer["products"]
    assert not cold.app.transport.sent


def test_a_difference_cites_its_two_period_inputs_and_recomputes(app):
    session = orders(app)
    confirm_source_description(app, session, "source:orders:v1", 0, {"grain": "每行一笔订单"})
    code = ("orders = data('orders')\n"
            "daily = orders.groupby('order_date').size()\n"
            "six, seven = int(daily['2026-01-06']), int(daily['2026-01-07'])\n"
            "emit_value('jan6', six, unit='笔', label='1 月 6 日订单笔数')\n"
            "emit_value('jan7', seven, unit='笔', label='1 月 7 日订单笔数')\n"
            "emit_value('diff', seven - six, unit='笔', label='1 月 7 日比 6 日多的订单笔数', scope='两日订单笔数之差', "
            "parents=['jan6', 'jan7'])\n")
    app.transport.steps[:] = [run_python(code=code), lambda body: final("多 1 笔。[[p3]]\n<!--claims:new-->"),
                              lambda body: verdict("b1")]
    assert submit_request(app, session, "1 月 7 日比 6 日多几笔订单？", request_id="req_diff")["state"] == "committed"
    run = packet(app.transport.sent, 1, "c1")
    jan6, jan7, diff = [item["ref"] for item in run["results"] if item["kind"] == "value"]
    assert read_result(app.store, diff)["parents"] == [jan6, jan7], "差值回指两期输入"
    counts = {}
    with open(ORDERS, encoding="utf-8", newline="") as handle:  # 独立复算：不经项目工具
        for row in csv.DictReader(handle):
            counts[row["order_date"]] = counts.get(row["order_date"], 0) + 1
    assert (counts["2026-01-06"], counts["2026-01-07"]) == (1, 2)
    assert [item["meta"]["value"] for item in request_answer(app, session, "req_diff")["product_views"]] == [
        counts["2026-01-07"] - counts["2026-01-06"]]
    assert "artifact_shas" not in run and "registered_at" not in run
    digest = read_execution(app.store, run["execution_id"])["receipt"]["code_sha256"]
    assert get_artifact(app.store, digest).decode("utf-8") == code, "实际代码原件可读"


def test_a_unit_without_basis_stays_unknown_and_a_zero_denominator_is_a_real_gap(app):
    session = ledger(app)  # 原件没有给出任何单位，也没有已确认说明
    code = ("ledger = data('ledger')\n"
            "values = dict(zip(ledger['item'], ledger['value']))\n"
            "emit_table('items', ledger, title='科目')\n"
            "emit_value('amount', float(values['amount']), unit='元', label='金额')\n"
            "emit_value('zero', 0)\n"
            "emit_value('share', values['coupon'] / values['amount'], unit='%', label='券成本占比', denominator='zero')\n"
            "emit_value('half', 0.5, label='占比', denominator='missing')\n")
    app.transport.steps[:] = [ledger_python(code),
                              lambda body: final("金额 120（来源没有给出单位），券成本占比是缺项。[[p2]]\n<!--claims:new-->"),
                              lambda body: verdict("b1", missing=["券成本占比无法计算：分母为 0"])]
    assert submit_request(app, session, "金额多少？券成本占比多少？", request_id="req_unit")["state"] == "committed"
    run = packet(app.transport.sent, 1, "c1")
    assert [item["name"] for item in run["failed"]] == ["share", "half"]
    assert "分母 'zero' 为 0" in run["failed"][0]["message"] and "分母不可用" in run["failed"][1]["message"]
    amount = next(item for item in run["results"] if item.get("label") == "金额")
    assert (amount["unit"], amount["unit_declared"]) == ("", "元"), "来源没有给出的单位按未知登记"
    basis = basis_of(app.transport.sent, 2)
    assert [item["name"] for item in basis["executions"][0]["failed"]] == ["share", "half"], "审核看到实际的缺项"
    entry = next(item for item in basis["evidence"] if item["kind"] == "value")
    assert (entry["unit"], entry["unit_declared"]) == ("", "元")
    view = request_answer(app, session, "req_unit")
    assert (view["product_views"][0]["meta"]["value"], view["product_views"][0]["meta"]["unit"]) == (120.0, "")
    assert "未完成项：\n- 券成本占比无法计算：分母为 0" in view["body"], "缺所需分母时按实际缺项交付"


def test_a_value_cannot_use_itself_as_a_parent_or_denominator(app):
    session = ledger(app)
    code = ("ledger = data('ledger')\n"
            "amount = int(ledger.loc[ledger['item'] == 'amount', 'value'].iloc[0])\n"
            "emit_value('invalid', amount, parents=['invalid'])\n"
            "emit_value('invalid_ratio', 0.5, denominator='invalid_ratio')\n"
            "emit_value('ledger', amount, parents=['ledger'])\n"
            "emit_value('net', amount - 20, parents=['ledger'])\n")
    app.transport.steps[:] = [ledger_python(code),
                              lambda body: final("只扣券得 100。[[p2]]\n<!--claims:new-->"),
                              lambda body: verdict("b1")]
    run = submit_request(app, session, "只扣券的净额多少？", request_id="req_self_parent")
    assert (run["state"], run["executions"], run["review"]) == ("committed", 1, "passed")
    reply = packet(app.transport.sent, 1, "c1")
    assert [item["name"] for item in reply["failed"]] == ["invalid", "invalid_ratio"]
    amount, net = [item for item in reply["results"] if item["kind"] == "value"]
    assert read_result(app.store, amount["ref"])["parents"] == []
    assert read_result(app.store, net["ref"])["parents"] == [amount["ref"]]
    assert request_answer(app, session, "req_self_parent")["products"] == [net["ref"]]


# ---------------------------------------------------------------- 确认回复


def test_a_free_reply_is_kept_verbatim_however_long_or_padded(app):
    session, waiting = ask(app)
    wording = "  \n券成本与渠道费都扣，另外把渠道费按整元算\n" + "这一点请务必按我说的口径处理。" * 300 + "\n "
    assert len(wording) > 2000
    app.transport.steps[:] = [lambda body: final("按你说的口径处理。<!--claims:new-->"), lambda body: verdict("b1")]
    done = answer_confirmation(app, session, waiting["card_id"], [{"id": "cost", "text": wording}])
    assert (done["state"], done["attempt_id"]) == ("committed", waiting["attempt_id"]), "进入同一尝试"
    text = app.transport.sent[1]["body"]["messages"][-1]["content"]
    assert "cost" in text and text.count(wording) == 1
    assert basis_of(app.transport.sent, -1)["confirmation"]["reply"] == [{"id": "cost", "text": wording}]
    assert read_card(app.store, waiting["card_id"])["reply"] == {"answers": [{"id": "cost", "text": wording}]}


def test_question_shape_limits_absent_from_the_design_are_gone(app):
    session = ledger(app)
    for i in range(1, 4):
        upload_source(app, session, f"ledger{i}.csv", LEDGER)
    subjects = [*ASK["subjects"], *(f"source:ledger{i}:v1" for i in range(1, 4))]
    seven = [{"id": f"o{index}", "label": f"选项 {index}"} for index in range(7)]
    question = {"id": "题位-" + "x" * 60, "question": "净额要扣哪些成本？", "impact": "结果不同", "options": seven}
    app.transport.steps[:] = [lambda body: tool("a1", "ask_user", subjects=subjects, questions=[question])]
    waiting = submit_request(app, session, "算一下这笔的净额。")
    card = pending_card(app, waiting["attempt_id"])
    assert waiting["state"] == "awaiting_confirmation" and card["questions"] == [question]
    saved = read_card(app.store, waiting["card_id"])
    assert [binding["ref"] for binding in saved["bindings"]] == subjects
    assert cancel_attempt(app, waiting["attempt_id"])["applied"]
    assert pending_card(app, waiting["attempt_id"]) is None


# ---------------------------------------------------------------- 容量


def test_a_request_above_the_soft_target_is_still_dispatched_when_it_fits(app):
    session = open_session(app)
    app.transport.steps[:] = [lambda body: final("收到。<!--claims:none-->")]
    padding = "\n".join(f"第 {index} 行：订单金额 {index} 元，渠道 {index % 7}" for index in range(12_000))
    result = submit_request(app, session, padding, request_id="req_soft")
    assert result["state"] == "committed"
    capacity = calls(app, session, "req_soft")[0]["capacity"]
    assert (capacity["decision"], capacity["soft_exceeded"], capacity["input_tokens"] > 65_536) == ("ok", True, True)


# ---------------------------------------------------------------- 第二轮复审：运行、撤权、审核、配置与证据口径

LEDGER_V2 = b"item,value\namount,200\ncoupon,20\nchannel_fee,15\n"
ORDERS_ASK = {"subjects": ["source:orders:v1"],
              "questions": [{"id": "scope", "question": "只统计已支付的订单吗？", "impact": "全部订单得 6 笔，只算已支付得 4 笔",
                             "options": [{"id": "all", "label": "全部订单"}, {"id": "paid", "label": "只算已支付"}]}]}
SCOPE_ALL = [{"id": "scope", "option_id": "all"}]


def python_call(call_id, code, inputs=None, **extra):
    """一次模型回包里的一个本地 Python 调用。"""
    return (call_id, "run_analysis", json.dumps({"mode": "python", "inputs": inputs or [
        {"name": "orders", "ref": "source:orders:v1"}], "code": code, **extra}, ensure_ascii=False))


@contextmanager
def delayed_headers():
    """本地 HTTP 测试服务：读完请求体后等 ``release`` 放行才发响应头。"""
    class Slow(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"
        received, release = threading.Event(), threading.Event()

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.received.set()
            self.release.wait(20)
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(b'data: {"choices": [{"delta": {"content": "late"}}]}\n\ndata: [DONE]\n\n')
            except OSError:
                pass

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", Slow
    finally:
        Slow.release.set()
        server.shutdown()
        server.server_close()


def in_flight(app, session, question, request_id):
    """在后台提交请求，等到测试服务收到请求体：此时响应头还没到。"""
    outcome = {}

    def run():
        try:
            outcome.update(submit_request(app, session, question, request_id=request_id))
        except Exception as error:  # pragma: no cover - 失败时把原因带出来
            outcome.update(error=repr(error))

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    return outcome, worker


def cancelled_before_headers(app, session, outcome, worker, request_id, server, purpose):
    """取消在途派发：运行在服务放行响应头之前收口，中止按实际结果记在原尝试。"""
    assert server.received.wait(10), "请求已到达测试服务"
    attempt_id = request_state(app, request_id)["attempt_id"]
    began = time.monotonic()
    assert cancel_attempt(app, attempt_id)["applied"] is True
    worker.join(20)
    assert not worker.is_alive() and time.monotonic() - began < 4, "响应头尚未到达，客户端传输已随取消退出"
    assert "error" not in outcome and outcome["state"] == "cancelled" and not server.release.is_set()
    assert [call["termination"] for call in calls(app, session, request_id) if call["purpose"] == purpose] == ["cancelled"]
    assert request_answer(app, session, request_id) is None
    return attempt_id


def goes_on(app, session, tag):
    """同一会话的下一问照常：会话锁随取消释放。"""
    follow_id = f"req_next_{tag}"
    app.transport = ScriptedTransport([lambda body: final("下一问照常回答。<!--claims:none-->")])
    follow = submit_request(app, session, "下一问", request_id=follow_id)
    assert (follow["state"], purposes(app, session, follow_id)) == ("committed", ["analysis"])


class Mixed:
    """分析回包走脚本，审核派发走真实 HTTP 传输。"""

    def __init__(self, http, steps):
        self.http, self.scripted = http, ScriptedTransport(steps)

    def send(self, url, body, headers, cancelled=None, *, first_write=None):
        if is_review_packet(json.loads(body)):
            return self.http.send(url, body, headers, cancelled, first_write=first_write)
        return self.scripted.send(url, body, headers, cancelled, first_write=first_write)


def test_cancel_aborts_the_wait_for_response_headers():
    with delayed_headers() as (url, server):
        config = ResolvedConfig("test", "zhipu", PROTOCOL, url, "glm-5.3-flash", "", "k", "t", "c",
                                profile_for("glm-5.3-flash"))
        flag = threading.Event()
        threading.Timer(0.6, flag.set).start()
        began = time.monotonic()
        reply = stream_request(ModelRequest("analysis", 64, [{"role": "user", "content": "你好"}]), config,
                               HttpTransport(), flag.is_set)
        assert (reply.termination, reply.ok) == ("cancelled", False)
        assert server.received.is_set() and not server.release.is_set(), "服务尚未放行响应头"
        assert time.monotonic() - began < 4, "等响应头的传输被实际取消，而不是等上游放行"


def local_model(app, monkeypatch, url):
    """把生效设置指到本地 http 测试服务：只在测试进程里放宽地址必须是 https 的校验。"""
    monkeypatch.setattr(llm_config, "_check_url", lambda base_url: base_url.strip().rstrip("/"))
    tester = ScriptedTransport([lambda body: sse(text="OK")])
    assert save_settings(app.config_dir, {**PRESET, "base_url": url, "reasoning_effort": "", "api_key": KEY}, tester)[0]


@pytest.mark.parametrize("purpose", ["analysis", "review"])
def test_cancel_while_waiting_for_headers_closes_the_run_and_the_session_goes_on(app, monkeypatch, purpose):
    with delayed_headers() as (url, server):
        local_model(app, monkeypatch, url)
        if purpose == "analysis":
            session, question = open_session(app), "你好"
            app.transport = HttpTransport()
        else:
            session, question = orders(app), "一共几笔订单？"
            app.transport = Mixed(HttpTransport(), [run_python(code=COUNT),
                                                    lambda body: final("共 6 笔订单。[[p1]] [[p2]]\n<!--claims:new-->")])
        request = f"req_{purpose}_headers"
        outcome, worker = in_flight(app, session, question, request)
        cancelled_before_headers(app, session, outcome, worker, request, server, purpose)
        if purpose == "review":
            assert len(app.transport.scripted.sent) == 2 and outcome["executions"] == 1
            assert read_attempt(app.store, outcome["attempt_id"])["facts"]["review"]["state"] == "failed"
        else:
            assert outcome["executions"] == 0 and request_answer(app, session, request) is None
        goes_on(app, session, purpose + "_headers")


@pytest.mark.parametrize("purpose", ["analysis", "review"])
def test_deadline_closes_model_transport_before_headers(app, monkeypatch, purpose):
    now = clock(app, monkeypatch)
    with delayed_headers() as (url, server):
        local_model(app, monkeypatch, url)
        session = orders(app)
        app.transport = HttpTransport() if purpose == "analysis" else Mixed(
            HttpTransport(), [run_python(code=COUNT, independent=["table"]),
                              lambda body: final("共 6 笔订单。[[p1]] [[p2]]\n<!--claims:new-->")])
        request_id = f"req_deadline_{purpose}_headers"
        outcome, worker = in_flight(app, session, "一共几笔订单？同时交订单明细表。", request_id)
        assert server.received.wait(10)
        now[0] += app.budget.timeout_s + 1
        worker.join(4)
        assert not worker.is_alive() and not server.release.is_set()
        assert outcome["stop_reason"] == "budget_exhausted"
        records = calls(app, session, request_id)
        assert ([row["purpose"] for row in records], records[-1]["termination"]) == (
            ["analysis"] if purpose == "analysis" else ["analysis", "analysis", "review"], "cancelled")
        view = request_answer(app, session, request_id)
        if purpose == "analysis":
            assert outcome["state"] == "stopped" and outcome["executions"] == 0 and view is None
        else:
            assert outcome["state"] == "committed" and outcome["executions"] == 1
            assert (view["delivery"], view["blocks"], len(view["products"])) == ("partial", [], 2)


def test_a_table_registered_after_the_deadline_gets_no_formal_entry(app, monkeypatch):
    """同批两个计算：前一个在截止前登记，后一个在截止后才完成登记。有限交付只含前者，后者如实留在原尝试。"""
    now = clock(app, monkeypatch)
    real = _tools.dispatch

    def second_finishes_late(app_, attempt, call, call_id, cancelled=None, remaining=None):
        if call_id == "c2":
            now[0] += 1000  # 第二个计算开始之前整轮时限已过：它的登记必然晚于截止
        return real(app_, attempt, call, call_id, cancelled, remaining)

    monkeypatch.setattr(_loop._tools, "dispatch", second_finishes_late)
    session = orders(app)
    batch = [python_call("c1", "emit_table('early', data('orders'), title='截止前的表')", independent=["table"]),
             python_call("c2", "emit_table('late', data('orders'), title='截止后才登记的表')", independent=["table"])]
    app.transport.steps[:] = [lambda body: sse(calls=batch, finish="tool_calls"), lambda body: final("不应发出")]
    result = submit_request(app, session, "连续两次计算，分别交明细表", request_id="req_late_table")
    assert (result["state"], result["stop_reason"], result["executions"], len(app.transport.sent)) == (
        "committed", "budget_exhausted", 2, 1), "截止后无新增派发"
    assert purposes(app, session, "req_late_table") == ["analysis"], "截止后没有审核与重算"
    run = history_packet(app, session, "c2")
    early = next(item["ref"] for item in history_packet(app, session, "c1")["results"] if item["kind"] == "table")
    late = next(item["ref"] for item in run["results"] if item["kind"] == "table")
    view = request_answer(app, session, "req_late_table")
    assert (view["status"], view["products"]) == ("stopped", [early]), "晚到表没有正式入口"
    assert [item["meta"]["title"] for item in view["product_views"]] == ["截止前的表"]
    early_rows = csv_rows(result_file(app, session, early, "csv")["data"])
    assert (len(early_rows), early_rows[1]) == (7, ["o1", "2026-01-05", "10.0"]), "早先适格表可读"
    assert read_result(app.store, late)["execution_id"] == run["execution_id"], "晚到表的登记仍归原尝试"
    for identity in (view["answer_id"], None):
        with pytest.raises(Unavailable):
            result_file(app, session, late, "csv", identity)
    assert rows(app, "SELECT COUNT(*) FROM answers")[0][0] == 1 and view["answer_id"] == result["answer_id"], "唯一 answer_id"


def csv_rows(data):
    return list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))


def test_cancel_after_a_tool_in_the_batch_leaves_the_rest_unexecuted(app, monkeypatch):
    captured = []
    real = analysis._execution
    monkeypatch.setattr(analysis, "_execution", lambda *a, **k: captured.append(real(*a, **k)) or captured[-1])
    session = orders(app)
    batch = [python_call("c1", "while True: pass"), python_call("c2", COUNT)]
    app.transport.steps[:] = [lambda body: sse(calls=batch, finish="tool_calls"), lambda body: final("不应发出")]
    outcome, worker = in_flight(app, session, "先死循环再统计", "req_batch_cancel")
    assert wait_until(lambda: captured), "第一个计算确实启动"
    cancel_attempt(app, request_state(app, "req_batch_cancel")["attempt_id"])
    worker.join(30)
    assert (outcome["state"], outcome["stop_reason"]) == ("cancelled", "cancelled")
    assert history_packet(app, session, "c2") == {
        "error": "Denied", "reason": "cancelled", "not_executed": True, "message": "尝试已取消，本次调用未执行。"}
    assert (rows(app, "SELECT COUNT(*) FROM executions")[0][0], len(app.transport.sent)) == (1, 1), "后续工具零执行"
    assert request_answer(app, session, "req_batch_cancel") is None


def test_the_deadline_crossed_between_metering_and_dispatch_leaves_zero_dispatch(app, monkeypatch):
    now = clock(app, monkeypatch)
    real = _loop.assess_capacity

    def then_time_passes(*args, **kwargs):
        report = real(*args, **kwargs)
        now[0] += 1000  # 计量完成、实际派发之前整轮时限越过
        return report

    monkeypatch.setattr(_loop, "assess_capacity", then_time_passes)
    session = orders(app)
    app.transport.steps[:] = [lambda body: final("不应发出")]
    result = submit_request(app, session, "一共几笔订单？", request_id="req_crossed")
    assert (result["state"], result["stop_reason"], app.transport.sent) == ("stopped", "budget_exhausted", [])
    assert result["executions"] == 0 and request_answer(app, session, "req_crossed") is None


# ---------------------------------------------------------------- 确认卡冻结形成时的余量


def card_after_a_slow_tool(app, monkeypatch):
    """批次开始时整轮只剩 50 秒，同批前一个计算耗时 20 秒后才形成确认卡。"""
    now = clock(app, monkeypatch)
    monkeypatch.setattr(runtime, "time", lambda: now[0])
    real = _tools.dispatch

    def slow(app_, attempt, call, call_id, cancelled=None, remaining=None):
        outcome = real(app_, attempt, call, call_id, cancelled, remaining)
        now[0] += 20
        return outcome

    monkeypatch.setattr(_loop._tools, "dispatch", slow)
    session = orders(app)

    def batch(body):
        now[0] += 250
        return sse(calls=[python_call("c1", COUNT), ("a1", "ask_user", json.dumps(ORDERS_ASK, ensure_ascii=False))],
                   finish="tool_calls")

    app.transport.steps[:] = [batch]
    waiting = submit_request(app, session, "订单怎么算？", request_id="req_frozen")
    assert waiting["state"] == "awaiting_confirmation"
    return session, waiting, now


def test_a_confirmation_card_freezes_the_budget_left_when_it_is_formed(app, monkeypatch):
    session, waiting, now = card_after_a_slow_tool(app, monkeypatch)
    card = read_card(app.store, waiting["card_id"])
    assert card["frozen"] == {"remaining_calls": app.budget.max_calls - 1, "remaining_seconds": 30.0}, "卡上是形成卡时的真实余量"
    now[0] += 600  # 待答十分钟，不计入运行时限
    app.transport.steps[:] = [lambda body: final("共 6 笔订单。[[p1]] [[p2]]\n<!--claims:new-->"), lambda body: verdict("b1")]
    resumed_at = now[0]
    done = answer_confirmation(app, session, waiting["card_id"], SCOPE_ALL)
    assert (done["state"], done["attempt_id"]) == ("committed", waiting["attempt_id"]), "沿原尝试续跑"
    assert read_attempt(app.store, done["attempt_id"])["facts"]["deadline_epoch"] == resumed_at + 30, "恢复时限等于卡上冻结的余量"
    sent, dispatches = len(app.transport.sent), purposes(app, session, "req_frozen")
    again = answer_confirmation(app, session, waiting["card_id"], SCOPE_ALL)
    assert (again["answer_id"], len(app.transport.sent), purposes(app, session, "req_frozen")) == (
        done["answer_id"], sent, dispatches), "重复提交同一卡只恢复一次"
    assert [item["number"] for item in request_attempts(app.store, "req_frozen")] == [1]


def test_a_resumed_attempt_runs_on_the_actual_remaining_time(app, monkeypatch):
    session, waiting, now = card_after_a_slow_tool(app, monkeypatch)
    real = _loop.build_model_view
    monkeypatch.setattr(_loop, "build_model_view",
                        lambda *a, **k: now.__setitem__(0, now[0] + 40) or real(*a, **k))  # 恢复后、首次派发前过了 40 秒
    now[0] += 600
    app.transport.steps[:] = [lambda body: final("不应发出")]
    sent = len(app.transport.sent)
    done = answer_confirmation(app, session, waiting["card_id"], SCOPE_ALL)
    assert (done["state"], done["stop_reason"], len(app.transport.sent) - sent) == (
        "committed", "budget_exhausted", 0), "真实余量 30 秒已用尽：零派发，只交截止前的产物"
    # V0.4：答卡未把工作明细变成交件。保留截止前的独立计数，明细无独立交付依据。
    assert [p["kind"] for p in request_answer(app, session, "req_frozen")["product_views"]] == ["value"]


# ---------------------------------------------------------------- 撤权投影：工具调用旁的模型文字与无引用截断稿


def test_model_text_beside_tool_calls_is_withheld_once_its_basis_is_revoked(app):
    """读过 A 的回包之后，模型在发起 B 的计算时顺带描述了 A 的数据。撤销 A 后这段文字按实际取用依据扣留。"""
    session = upload_two(app)
    b_input = [{"name": "b", "ref": "source:b:v1"}]
    app.transport.steps[:] = [
        run_python("c1", inputs=[{"name": "a", "ref": "source:a:v1"}], code=group("a", TITLE_A)),
        lambda body: sse(text="A 有一笔 987654321，另一笔 123456789。", calls=[python_call("c2", group("b", TITLE_B), b_input)],
                         finish="tool_calls"),
        lambda body: final(handoff("B 共 5 笔订单，明细见表。[[p4]]", dict(kind="table", ref="p4"))), lambda body: verdict("b1")]
    assert submit_request(app, session, "A 和 B 各是什么", request_id="req_beside")["state"] == "committed"
    a_table = next(item["ref"] for item in last_packet(app.transport.sent, "c1")["results"] if item["kind"] == "table")
    b_id = read_version(app.store, session, "source:b:v1").source_id
    revoke_source(app, session, "source:a:v1")

    seen = []
    app.transport.steps[:] = [lambda body: seen.append(body) or run_python("c3", inputs=b_input, code=group("b", TITLE_B))(body),
                              lambda body: final("B 仍是 5 笔。[[p1]]\n<!--claims:new-->"), lambda body: verdict("b1")]
    assert submit_request(app, session, "B 再算一次", request_id="req_beside_later")["state"] == "committed"
    analysis_text = json.dumps(seen[0]["messages"], ensure_ascii=False)
    for leak in ("987654321", "123456789", "另一笔"):
        assert leak not in analysis_text, "工具调用旁的模型文字不进入撤权后的分析请求"
    beside = next(message for message in seen[0]["messages"]
                  if any(call["id"] == "c2" for call in message.get("tool_calls") or []))
    assert (beside["content"], json.loads(beside["tool_calls"][0]["function"]["arguments"])["inputs"]) == (
        WITHHELD, b_input), "旁白扣留，调用本身与其后的回包照常成对"
    assert "b_orders" in analysis_text and "source:b:v1，5 行" in analysis_text, "独立的 B 照常可用"
    basis = basis_of(app.transport.sent, -1)
    assert [item["sources"] for item in basis["evidence"]] == [["source:b:v1"]] * 3, "审核请求只带 B 的证据"
    assert [item["ref"] for item in basis["sources"]] == ["source:b:v1"]
    view = request_answer(app, session, "req_beside")
    assert ([block["text"] for block in view["blocks"]], [item["depends"] for item in view["product_views"]]) == (
        ["B 共 5 笔订单，明细见表。[[p4]]"], [[b_id]]), "正式交付保留，未交付的 A 旁白仍须扣留"
    with pytest.raises(Denied):
        result_file(app, session, a_table, "csv")  # 旧下载入口按现行授权拒绝


def test_an_uncited_truncated_draft_is_withheld_once_its_basis_is_revoked(app):
    """截断稿没有写任何引用，但写的是刚读到的 A 的数值。撤销 A 后它不进入后续视图。"""
    session = upload_two(app)
    app.transport.steps[:] = [
        run_python("c1", inputs=[{"name": "a", "ref": "source:a:v1"}], code=group("a", TITLE_A)),
        run_python("c2", inputs=[{"name": "b", "ref": "source:b:v1"}], code=group("b", TITLE_B)),
        lambda body: sse(text="草稿：大额订单为 987654321 与 123456789。\n<!--claims:ne", finish="length"),
        lambda body: final("B 共 5 笔订单，明细见表。[[p4]]\n<!--claims:new-->"), lambda body: verdict("b1")]
    assert submit_request(app, session, "A 和 B 各是什么", request_id="req_draft_plain")["state"] == "committed"
    revoke_source(app, session, "source:a:v1")
    seen = []
    app.transport.steps[:] = [lambda body: seen.append(body) or final("B 仍可读。<!--claims:none-->")]
    assert submit_request(app, session, "再看一下", request_id="req_draft_plain_later")["state"] == "committed"
    text = json.dumps(seen[0]["messages"], ensure_ascii=False)
    assert "987654321" not in text and "草稿：大额订单" not in text, "漏引用的截断稿按它实际读过的回包判读"
    assert DRAFT_WITHHELD in text and "B 共 5 笔订单，明细见表。" in text and "b_orders" in text


# ---------------------------------------------------------------- 审核依据与裁决可用性


def test_an_uncited_candidate_brings_registered_summaries_to_one_review(app):
    """引用缺失时供本轮登记摘要，无关长表原始行与仅浏览的旧表不进审核。"""
    session = orders(app)
    upload_source(app, session, "members.csv", MEMBERS)
    app.transport.steps[:] = [run_python("c1", code="emit_table('old', data('orders'))"),
                              lambda body: final(handoff("旧答。[[p1]]", dict(kind="table", ref="p1"))), lambda body: verdict("b1")]
    assert submit_request(app, session, "旧问", request_id="req_uncited_old")["state"] == "committed"
    old_table = request_answer(app, session, "req_uncited_old")["products"][0]

    app.transport.steps[:] = [
        run_python("c1", code=COUNT),  # 实际计算：订单表与笔数 6
        run_python("c2", inputs=[{"name": "members", "ref": "source:members:v1"}],
                   code="members = data('members')\nemit_table('members', members, title='会员长表')\n"),
        lambda body: tool("r1", "inspect", kind="result", ref=old_table),  # 仅浏览的旧结果
        lambda body: final("共 6 笔订单。"), lambda body: verdict("b1")]
    result = submit_request(app, session, "一共几笔订单？", request_id="req_uncited")
    assert (result["state"], result["review"]) == ("committed", "passed")
    assert purposes(app, session, "req_uncited") == ["analysis"] * 4 + ["review"], "只审核一次"
    basis = basis_of(app.transport.sent, -1)
    table, value, members = basis["evidence"]
    assert (table["id"], table["kind"], table["title"], table["cited"], table["row_count"]) == (
        "E1", "table", "订单明细", False, 6), "支撑结论的表连同身份进入审核；候选确实没有引用"
    assert (value["id"], value["kind"], value["value"], value["cited"]) == ("E2", "value", 6, False)
    assert table["sources"] == value["sources"] == ["source:orders:v1"], "带实际源版"
    assert members["summary_only"] and members["title"] == "会员长表" and members["row_count"] == 500
    assert all(item["summary_only"] and "rows" not in item for item in basis["evidence"])
    text = json.dumps(basis, ensure_ascii=False)
    assert "m490" not in text and old_table not in text
    assert {item["ref"] for item in basis["sources"]} == {"source:orders:v1", "source:members:v1"}

    app.transport.steps[:] = [  # 来源预览后作答，同样不写声明与引用
        lambda body: tool("c0", "inspect", kind="source", ref="source:orders:v1", limit=10),
        lambda body: tool("r2", "inspect", kind="result", ref=old_table),
        lambda body: final("第一行金额是 10。"), lambda body: verdict("b1")]
    previewed = submit_request(app, session, "第一行是什么", request_id="req_uncited_preview")
    assert (previewed["state"], previewed["review"], previewed["executions"]) == ("committed", "passed", 0)
    basis = basis_of(app.transport.sent, -1)
    assert [(item["kind"], item["sources"]) for item in basis["evidence"]] == [("preview", ["source:orders:v1"])], \
        "据此作答的来源预览行进入审核"
    assert basis["evidence"][0]["rows"][0]["amount"] == 10.0 and old_table not in json.dumps(basis), "仅浏览的旧结果不进审核"
    assert [(item["ref"], item["row_count"]) for item in basis["sources"]] == [("source:orders:v1", 6)], "据此作答的来源概况及其身份"


@pytest.mark.parametrize("read_tail", [False, True])
@pytest.mark.parametrize(("question", "candidate"), [
    ("Qual foi o valor de A10?", "A10 em 2026-03-16, montante 12,00."),
    ("A10の金額はいくらですか。", "A10 の２０２６年３月１６日の金額は１２です。"),
])
def test_audit_table_rows_follow_the_actual_read_range_and_not_draft_words(app, read_tail, question, candidate):
    lines = [(f"o{index:02d}", "2026-01-05", 12) for index in range(78)] + [
        ("A1", "2026-03-15", 12), ("A10", "2026-03-16", 12)]
    session = orders(app, ("order_id,order_date,amount\n" + "".join(",".join(map(str, row)) + "\n" for row in lines)).encode())
    app.transport.steps[:] = [run_python(code="emit_table('orders', data('orders'), title='订单明细')")]
    if read_tail:
        def read_last(_):
            [table] = [item for item in last_packet(app.transport.sent, "c1")["results"] if item["kind"] == "table"]
            return tool("tail", "inspect", kind="result", ref=table["ref"], offset=79, limit=1)

        app.transport.steps.append(read_last)
    app.transport.steps.extend([
        lambda _: final(handoff(f"{candidate} [[p1]]", {"kind": "text", "block": "b1"})),
        lambda _: verdict("b1") if read_tail else verdict("b1", action="limit", text="Tabela de pedidos [E1].",
                                                         missing=["O valor de A10 não pôde ser confirmado."])
    ])
    turn = submit_request(app, session, question)
    assert turn["state"] == "committed" and turn["delivery"] == ("full" if read_tail else "none")
    assert not request_answer(app, session, turn["request_id"])["products"]
    entry = basis_of(app.transport.sent, -1)["evidence"][0]
    assert [row["order_id"] for row in entry["rows"]] == [f"o{i:02d}" for i in range(30)] + (["A10"] if read_tail else [])
    assert (entry["sampled"], entry["omitted"]) == ({"head": 30, "read": int(read_tail), "extremes": 0}, 50 - int(read_tail))
    assert entry["row_offsets"] == list(range(30)) + ([79] if read_tail else [])


# ---------------------------------------------------------------- 同一请求换版续开沿原配置


def test_a_new_attempt_under_the_same_request_keeps_the_config_pinned_by_the_request(app):
    tester = ScriptedTransport([lambda body: sse(text="OK")] * 10)

    def switch(model, base_url):  # 用户在设置页换成另一套生效设置
        assert save_settings(app.config_dir, {**PRESET, "model": model, "base_url": base_url, "reasoning_effort": "",
                                              "api_key": KEY}, tester)[0]

    session, waiting = ask(app)  # local-v1
    replace_source_version(app, session, "ledger", "ledger.csv", LEDGER_V2)  # 旧卡失效
    switch("GLM-5.3-Flash", "https://second.invalid/v4")  # 设置已换成 local-v2
    v2 = [{"name": "ledger", "ref": "source:ledger:v2"}]
    app.transport.steps[:] = [run_python(code=NET, inputs=v2), lambda body: final("净额为 165 元。[[p1]]\n<!--claims:new-->"),
                              lambda body: verdict("b1")]
    done = answer_confirmation(app, session, waiting["card_id"], BOTH, adopt_current=True)
    assert (done["state"], done["request_id"], done["number"]) == ("committed", waiting["request_id"], 2), "请求身份不变"
    execution = read_execution(app.store, last_packet(app.transport.sent, "c1")["execution_id"])
    assert (execution["inputs"][0]["ref"], execution["inputs"][0]["sha256"]) == (
        "source:ledger:v2", sha256(LEDGER_V2).hexdigest()), "新尝试实际读取新版来源"
    sent = app.transport.sent
    review = next(item for item in sent if is_review_packet(item["body"]))
    assert (review["url"], review["body"]["model"]) == ("https://open.bigmodel.cn/api/paas/v4/chat/completions", "glm-5.3-flash"), "审核沿原请求固定的配置"
    assert {call["config_version"] for call in calls(app, session, waiting["request_id"])} == {"local-v1"}, "同一请求不静默换配置"
    assert {call["attempt_id"] for call in calls(app, session, waiting["request_id"])} == {
        waiting["attempt_id"], done["attempt_id"]}

    app.transport.steps[:] = [lambda body: final("好的。<!--claims:none-->")]
    assert submit_request(app, session, "你好", request_id="req_cfg_fresh")["state"] == "committed"
    assert (sent[-1]["url"], sent[-1]["body"]["model"]) == ("https://second.invalid/v4/chat/completions", "GLM-5.3-Flash"), "新请求才用新配置"


# ---------------------------------------------------------------- 审核与读回沿实际采用的说明和单位


def test_rereading_a_newer_description_does_not_rewrite_what_was_already_computed(app):
    """按第 1 版说明算完，成文前说明改成第 2 版且模型实际再读。已算结果、审核和旧答仍指第 1 版，新问才用第 2 版。"""
    session = ledger(app)
    ref = "source:ledger:v1"
    assert confirm_source_description(app, session, ref, 0, FORM1)["revision"] == 1

    def reread(body):
        assert confirm_source_description(app, session, ref, 1, FORM2)["revision"] == 2
        return tool("c0", "inspect", kind="source", ref=ref)

    app.transport.steps[:] = [ledger_python(), reread, lambda body: final("净额为 85 元。[[p1]]\n<!--claims:new-->"),
                              lambda body: verdict("b1")]
    assert submit_request(app, session, "算一下净额：券成本和渠道费两项都扣。", request_id="req_reread")["state"] == "committed"
    assert last_packet(app.transport.sent, "c0")["description"]["revision"] == 2, "模型确实读到了第 2 版"
    execution = read_execution(app.store, last_packet(app.transport.sent, "c1")["execution_id"])
    assert execution["inputs"][0]["description_revision"] == 1, "回执沿实际执行"
    source = basis_of(app.transport.sent, 3)["sources"][0]
    assert (source["ref"], source["description_revision"], source["description"]) == (ref, 1, FORM1), "审核按已算结果实际采用的第 1 版"
    old = request_answer(app, session, "req_reread")
    assert old["sources"] == [{"ref": ref, "description_revision": 1, "description": FORM1}], "旧答按第 1 版读回"
    net = old["product_views"][0]["meta"]
    assert (net["unit"], net["unit_declared"]) == ("", "元")
    assert "85 元" in old["body"]
    assert read_version(app.store, session, ref).sha256 == sha256(LEDGER).hexdigest(), "原件摘要不变"

    app.transport.steps[:] = [ledger_python(), lambda body: final("净额为 85 美元。[[p1]]\n<!--claims:new-->"),
                              lambda body: verdict("b1")]
    assert submit_request(app, session, "再算一次净额", request_id="req_reread_new")["state"] == "committed"
    execution = read_execution(app.store, last_packet(app.transport.sent, "c1")["execution_id"])
    assert execution["inputs"][0]["description_revision"] == 2, "新问用第 2 版"
    source = basis_of(app.transport.sent, -1)["sources"][0]
    assert (source["description_revision"], source["description"]) == (2, FORM2)


AMOUNT = ("ledger = data('ledger')\nvalues = dict(zip(ledger['item'], ledger['value']))\n"
          "emit_value('amount', float(values['amount']), unit='元', label='金额')\n")
UNIT_ASK = {"subjects": ["source:ledger:v1"],
            "questions": [{"id": "unit", "question": "金额按什么单位？", "impact": "决定金额记元还是万元",
                           "options": [{"id": "yuan", "label": "金额单位是元"}, {"id": "wan", "label": "金额单位是万元"}]}]}


def unit_faces(app, session, request_id):
    """同一个登记值在短回包、按引用读回、审核依据和产物概况四处呈现的单位。"""
    short = next(item for item in last_packet(app.transport.sent, "c1")["results"] if item.get("label") == "金额")
    full = result_view(app, session, short["ref"])["data"]
    entry = next(item for item in basis_of(app.transport.sent, -1)["evidence"] if item.get("label") == "金额")
    return short, full, entry, request_answer(app, session, request_id)["product_views"][0]["meta"]


@pytest.mark.parametrize(("question", "unit", "draft_unit"), [
    pytest.param("金额多少？金额单位是元。", "元", "元", id="stated"),
    pytest.param("金额 120 元是多少？", "元", "元", id="after-number"),
    pytest.param("金额多少？", "元", "", id="unspecified"),
    pytest.param("金额单位是美元。", "元", "", id="usd"),
    pytest.param("金额按万元统计。", "元", "", id="ten-thousand"),
    pytest.param("金额的分位数是多少？", "分", "分", id="percentile"),
    pytest.param("金额的波动程度如何？", "度", "度", id="degree"),
])
def test_question_and_declared_unit_do_not_change_source_units(app, question, unit, draft_unit):
    session = ledger(app)
    code = AMOUNT.replace("unit='元'", f"unit='{unit}'")
    wording = f"金额 120 {draft_unit}".rstrip() + "。"
    app.transport.steps[:] = [ledger_python(code=code), lambda body: final(wording + "[[p1]]\n<!--claims:new-->"),
                              lambda body: verdict("b1")]
    result = submit_request(app, session, question)
    assert result["state"] == "committed" and result["review"] == "passed"
    assert basis_of(app.transport.sent, -1)["question"] == question
    faces = unit_faces(app, session, result["request_id"])
    for name, item in zip(("packet", "registered", "review", "answer"), faces, strict=True):
        assert (item["unit"], item["unit_declared"]) == ("", unit), name
        assert "unit_basis" not in item, name
    if draft_unit == "元":
        assert wording in request_answer(app, session, result["request_id"])["body"]


@pytest.mark.parametrize(("answer", "unit"), [
    pytest.param({"option_id": "yuan"}, "元", id="yuan"),
    pytest.param({"option_id": "wan"}, "万元", id="wan"),
    pytest.param({"text": "金额单位按元。"}, "元", id="free"),
])
def test_a_unit_given_in_a_confirmation_reply_is_available_to_review(app, answer, unit):
    session = ledger(app)
    app.transport.steps[:] = [lambda body: tool("a1", "ask_user", **UNIT_ASK)]
    waiting = submit_request(app, session, "金额多少？", request_id="req_unit_reply")
    assert waiting["state"] == "awaiting_confirmation"
    card_id = waiting["card_id"]
    selected = {"id": "unit", **answer}
    wording = f"金额 120 {unit}。"
    app.transport.steps[:] = [ledger_python(code=AMOUNT), lambda body: final(wording + "[[p1]]\n<!--claims:new-->"),
                              lambda body: verdict("b1")]
    done = answer_confirmation(app, session, card_id, [selected.copy()])
    assert (done["state"], done["attempt_id"]) == ("committed", waiting["attempt_id"])
    confirmation = basis_of(app.transport.sent, -1)["confirmation"]
    assert confirmation["card_id"] == card_id
    assert confirmation["questions"] == UNIT_ASK["questions"]
    expected = dict(selected, choice=f"金额单位是{unit}") if "option_id" in selected else selected
    assert confirmation.get("reply") == [expected], "送审缺少实际答复或选项不符"
    assert read_card(app.store, card_id)["reply"] == {"answers": [selected]}
    # 脚本始终自报元。既不能冒充来源单位，也不能覆盖用户所选的万元。
    assert all((item["unit"], item["unit_declared"]) == ("", "元")
               for item in unit_faces(app, session, "req_unit_reply"))
    assert wording in request_answer(app, session, "req_unit_reply")["body"]


# ---------------------------------------------------------------- 容量软触发：已闭合长回包的基础收敛

WIDE_ASK = {"subjects": ["source:wide:v1"],
            "questions": [{"id": "rows", "question": "按全部行统计吗？", "impact": "结果不同",
                           "options": [{"id": "all", "label": "全部行"}, {"id": "head", "label": "只看前 100 行"}]}]}


def wide_bytes(rows=200, columns=24):
    header = ",".join(f"c{column}" for column in range(columns))
    body = "".join(",".join(str(1000 + row * columns + column) for column in range(columns)) + "\n" for row in range(rows))
    return (header + "\n" + body).encode()


def question_seq(app, session, question):
    """规范历史里这条原问的行号。"""
    return next(row["seq"] for row in read_history(app.store, session) if row["message"]["content"] == question)


def test_closed_long_packets_are_shortened_and_remeasured_before_dispatch(app):
    """五次按需读取各带回 200 行，已闭合的长回包把拟发请求推过软目标：视图改为真实预览加原引用，复核后照常派发。"""
    config = app.config()
    session = open_session(app)
    upload_source(app, session, "wide.csv", wide_bytes())
    app.transport.steps[:] = [lambda body: tool("a0", "ask_user", **WIDE_ASK)]  # 另一请求停在待答
    waiting = submit_request(app, session, "宽表怎么统计？", request_id="req_waiting")
    assert waiting["state"] == "awaiting_confirmation"
    question = "宽表一共有多少行？"
    compute = tool("c1", "run_analysis", mode="python", inputs=[{"name": "wide", "ref": "source:wide:v1"}],
                   code="wide = data('wide')\n" + "".join(f"emit_table('w{index}', wide)\n" for index in range(5)))
    app.transport.steps[:] = [lambda body: compute]
    for index in range(5):

        def read(body, index=index):
            refs = [item["ref"] for item in last_packet(app.transport.sent, "c1")["results"] if item["kind"] == "table"]
            return tool(f"r{index}", "inspect", kind="result", ref=refs[index], limit=200)

        app.transport.steps.append(read)
    app.transport.steps += [lambda body: final("宽表共 200 行。[[p1]]\n<!--claims:new-->"), lambda body: verdict("b1")]
    result = submit_request(app, session, question, request_id="req_converge")
    assert (result["state"], result["review"]) == ("committed", "passed")
    sent, recorded = app.transport.sent, calls(app, session, "req_converge")
    assert purposes(app, session, "req_converge") == ["analysis"] * 7 + ["review"]
    converged = {number: call["capacity"]["converged"]["packets"] for number, call in enumerate(recorded)
                 if "converged" in call["capacity"]}
    # 固定提示和工具签名也参与实际计量。核首次越过软目标，而非写死越界轮次。
    assert converged[6] == 3
    for index, call in enumerate(recorded[:7]):
        capacity = call["capacity"]
        original = capacity.get("converged", {}).get("input_tokens_before", capacity["input_tokens"])
        if original > 65_536:
            assert converged[index] == index - 3  # 已读 index-1 页，最近两页原样保留
        else:
            assert index not in converged
    index = 6  # 成文那次派发
    body, capacity = sent[len(sent) - len(recorded) + index]["body"], recorded[index]["capacity"]
    assert (capacity["decision"], capacity["soft_exceeded"]) == ("ok", False), "复核后的完整请求可容纳"
    before = capacity["converged"]["input_tokens_before"]
    assert (before > 65_536, capacity["input_tokens"] < 65_536, capacity["converged"]["packets"]) == (True, True, 3), "五个长回包触发基础收敛：最近两页保留，三个旧回包缩短"
    assert capacity["converged"]["reason"] == "soft_target"
    effort = config.effective_reasoning("analysis")
    assert capacity["input_tokens"] == count_input(config.profile.tokenizer, body["messages"], body.get("tools"), effort), "记录的是实际发出请求的计量"

    shown = body["messages"][1:]
    notices = [message for message in shown
               if message["role"] == "user" and message["content"].startswith("[系统提示] ")]
    shown = shown[:len(shown) - len(notices)]  # 实际发出的历史与当前消息（不含收尾提示）
    history = read_history(app.store, session)
    current = [row["seq"] for row in history].index(question_seq(app, session, question))
    raw = model_view(app, session, history[current]["seq"])[:len(shown)]  # 同一段历史的未收敛视图
    assert [message["role"] for message in shown] == [message["role"] for message in raw]
    shortened = 0
    long_packets = [row for row in raw if row["role"] == "tool"
                    and len((json.loads(row["content"]) if isinstance(json.loads(row["content"]), dict) else {}).get("rows") or []) > 10]
    for position, (was, now_is) in enumerate(zip(raw, shown)):
        if was["role"] == "tool":
            old, new = json.loads(was["content"]), json.loads(now_is["content"])
            assert now_is["tool_call_id"] == was["tool_call_id"]
            if isinstance(old, dict) and len(old.get("rows") or []) > 10 and was in long_packets[:-2]:
                shortened += 1
                assert (new["rows"], new["ref"], new["row_count"], new["returned"]) == (
                    old["rows"][:10], old["ref"], 200, 10), "窗口之外的长回包改为真实预览加原引用"
                assert new["converged"]["omitted"] == 190
            else:
                assert old == new, "最近两页与短回包原样保留"
        elif position != current:
            assert now_is == was, "工具调用、原问与说明原样保留，回包与调用成对"
    assert (shortened, len(long_packets)) == (3, 5), "五个长回包保留最近两页，缩短前三页"
    current_text = shown[current]["content"]
    assert current_text.startswith(question)
    assert current_text.count(waiting["card_id"]) == current_text.count(WIDE_ASK["questions"][0]["question"]) == 1
    assert any(word in current_text for word in ("待答", "等待", "尚未答复", "未确认"))
    assert read_card(app.store, waiting["card_id"])["state"] == "pending"

    app.config = lambda: replace(config, profile=replace(config.profile, context_tokens=4_000))
    app.transport.steps[:] = [lambda body: final("不应发出")]
    dispatches, executions = len(app.transport.sent), rows(app, "SELECT COUNT(*) FROM executions")[0][0]
    refused = submit_request(app, session, "再看看宽表", request_id="req_converge_over")
    assert (refused["state"], refused["stop_reason"], len(app.transport.sent)) == ("stopped", "over_capacity", dispatches), "收敛后仍超限维持零派发"
    assert rows(app, "SELECT COUNT(*) FROM executions")[0][0] == executions


# ---------------------------------------------------------------- 第三轮复审：撤权跨请求文本、备注与待答读面

A_INPUT = [{"name": "a", "ref": "source:a:v1"}]
B_INPUT = [{"name": "b", "ref": "source:b:v1"}]


def later_view(app, session, request_id):
    """撤权之后的下一问：返回实际分析请求的消息。"""
    seen = []
    app.transport.steps[:] = [lambda body: seen.append(body) or final("好。<!--claims:none-->")]
    assert submit_request(app, session, "继续", request_id=request_id)["state"] == "committed"
    return seen[0]["messages"]


def answered_on_a(app, session, request_id, question="A 有几笔"):
    app.transport.steps[:] = [
        run_python("c1", inputs=A_INPUT, code=group("a", TITLE_A)),
        lambda body: final("A 共 2 笔订单。[[p1]]\n<!--claims:new-->"), lambda body: verdict("b1")]
    assert submit_request(app, session, question, request_id=request_id)["state"] == "committed"


def test_model_text_written_in_a_later_request_from_a_revoked_packet_is_withheld(app):
    """请求 2 自己只算了 B，但旁白与截断稿写的是从请求 1 的回包里读到的 A 的数值。撤销 A 后不再进入模型请求。"""
    session = upload_two(app)
    answered_on_a(app, session, "req_cross_1")
    app.transport.steps[:] = [
        lambda body: sse(text="先看 A：两笔金额是 987654321 和 123456789。现在算 B。",
                         calls=[python_call("c2", group("b", TITLE_B), B_INPUT)], finish="tool_calls"),
        lambda body: sse(text="草稿：A 的大额订单为 987654321。\n<!--claims:ne", finish="length"),
        lambda body: final("B 共 5 笔订单，明细见表。[[p1]]\n<!--claims:new-->"), lambda body: verdict("b1")]
    assert submit_request(app, session, "A 的金额是多少，再算 B", request_id="req_cross_2")["state"] == "committed"
    revoke_source(app, session, "source:a:v1")
    messages = later_view(app, session, "req_cross_3")
    text = json.dumps(messages, ensure_ascii=False)
    for leak in ("987654321", "123456789", "先看 A", "草稿：A"):
        assert leak not in text, f"后续请求不披露取用了失权材料的文字：{leak}"
    beside = next(message for message in messages if any(call["id"] == "c2" for call in message.get("tool_calls") or []))
    assert beside["content"] == WITHHELD and json.loads(beside["tool_calls"][0]["function"]["arguments"])[
        "inputs"] == B_INPUT, "旁白扣留；请求 2 自己的调用与回包照常成对"
    drafts = [row["message"] for row in read_history(app.store, session) if row["message"].get("draft")]
    assert drafts and "987654321" in drafts[0]["content"], "持久记录不改写"
    assert "b_orders" in text and "B 共 5 笔订单，明细见表。" in text, "独立的 B 表照常可用"


def test_preview_answer_keeps_only_the_delivered_value(app):
    session = upload_two(app)
    app.transport.steps[:] = [
        lambda body: tool("c1", "inspect", kind="source", ref="source:a:v1", limit=10),
        lambda body: final("A 的第一行金额是 987654321。<!--claims:none-->"), lambda body: verdict("b1")]
    assert submit_request(app, session, "A 的第一行是什么", request_id="req_preview_1")["state"] == "committed"
    revoke_source(app, session, "source:a:v1")
    view = request_answer(app, session, "req_preview_1")
    assert not view["redacted"] and "987654321" in view["body"]
    messages = later_view(app, session, "req_preview_2")
    text = json.dumps(messages, ensure_ascii=False)
    assert "987654321" in text and "123456789" not in text
    packets = [json.loads(message["content"]) for message in messages if message.get("role") == "tool"]
    assert any(packet.get("withheld") for packet in packets), "来源预览回包本身以说明闭合"


@pytest.mark.parametrize("subject", ["a", "b"])
def test_restated_figures_follow_their_source_after_revoking_a(app, subject):
    session = upload_two(app)
    if subject == "a":
        answered_on_a(app, session, "req_restate_1")
        question, text = "A 的金额再说一遍", "A 的两笔金额是 987654321 和 123456789。"
    else:
        app.transport.steps[:] = [
            run_python("c1", inputs=B_INPUT, code=group("b", TITLE_B)),
            lambda body: final("B 共 5 笔订单。[[p1]]\n<!--claims:new-->"), lambda body: verdict("b1")]
        assert submit_request(app, session, "B 有几笔", request_id="req_keep_1")["state"] == "committed"
        question, text = "再说一遍", "B 一共 5 笔订单。"
    app.transport.steps[:] = [lambda body: final(text + "<!--claims:none-->")]
    second = submit_request(app, session, question, request_id="req_restate_2")
    assert (second["state"], second["review"], second["executions"]) == ("committed", "none", 0)
    assert request_answer(app, session, "req_restate_2")["body"] == text
    revoke_source(app, session, "source:a:v1")
    view = request_answer(app, session, "req_restate_2")
    later = json.dumps(later_view(app, session, "req_restate_3"), ensure_ascii=False)
    assert (view["redacted"], view["body"]) == (False, text)
    assert text in later


@pytest.mark.parametrize(("subject", "inputs", "title", "count", "note"), [
    ("a", A_INPUT, TITLE_A, 2, "订单 1 的金额 987654321 缺少付款状态，未核对"),
    ("b", B_INPUT, TITLE_B, 5, "B 的付款状态没有数据，未核对"),
], ids=["revoked", "readable"])
def test_review_notes_follow_their_source_after_revoking_a(app, subject, inputs, title, count, note):
    session = upload_two(app)
    app.transport.steps[:] = [
        run_python("c1", inputs=inputs, code=group(subject, title)),
        lambda body: final(f"{subject.upper()} 共 {count} 笔订单。[[p1]]\n<!--claims:new-->"),
        lambda body: verdict("b1", missing=[note])]
    assert submit_request(app, session, f"{subject.upper()} 有几笔", request_id="req_notes")["state"] == "committed"
    assert note in request_answer(app, session, "req_notes")["body"]
    revoke_source(app, session, "source:a:v1")
    view = request_answer(app, session, "req_notes")
    later = json.dumps(later_view(app, session, "req_notes_later"), ensure_ascii=False)
    assert note in view["body"] and note in later


def _pending_after_revoking_a(app, session, ask, question, request):
    app.transport.steps[:] = [lambda body: tool("a1", "ask_user", **ask)]
    waiting = submit_request(app, session, question, request_id=request)
    assert waiting["state"] == "awaiting_confirmation"
    revoke_source(app, session, "source:a:v1")
    status, payload, _ = Web(app).handle("GET", f"/api/requests/{request}", {}, b"")
    assert status == 200 and payload["state"] == "awaiting_confirmation"
    assert payload["card"]["card_id"] == waiting["card_id"]
    return waiting, payload


def test_a_pending_card_whose_bound_source_is_revoked_is_no_longer_offered(app):
    """卡仍待答时撤销它绑定的来源：页面读面与模型视图都不再披露模型据数据写出的题目与选项，卡身份与状态仍可读回。"""
    session = upload_two(app)
    ask = {"subjects": ["source:a:v1"],
           "questions": [{"id": "scope", "question": "金额 987654321 的那笔订单要计入吗？", "impact": "结果不同",
                          "options": [{"id": "yes", "label": "计入 987654321"}, {"id": "no", "label": "不计入"}]}]}
    waiting, payload = _pending_after_revoking_a(app, session, ask, "A 怎么算", "req_card_revoke")
    assert "987654321" not in json.dumps(payload, ensure_ascii=False), "页面读面不披露失权的题目与选项"
    card = payload["card"]
    assert (card["card_id"], card["attempt_id"], card["available"], card["reason"]) == (
        waiting["card_id"], waiting["attempt_id"], False, "revoked"), "卡身份与真实状态仍可读回"
    assert "questions" not in card and "subjects" not in card
    assert "987654321" not in json.dumps(later_view(app, session, "req_card_revoke_later"), ensure_ascii=False), \
        "待答摘要不把失权的题目带进模型请求"
    with pytest.raises(Denied) as error:
        answer_confirmation(app, session, waiting["card_id"], [{"id": "scope", "option_id": "yes"}])
    assert getattr(error.value, "reason", None) == "revoked"


def test_a_pending_card_with_readable_sources_is_offered_as_before(app):
    """对照：绑定来源仍可读的待答卡，页面读面与模型视图照常给出题目。"""
    session = upload_two(app)
    ask = {"subjects": ["source:b:v1"],
           "questions": [{"id": "scope", "question": "只统计 1 月 5 日之后的订单吗？", "impact": "结果不同",
                          "options": [{"id": "yes", "label": "统计全部"}, {"id": "no", "label": "只看之后"}]}]}
    _, payload = _pending_after_revoking_a(app, session, ask, "B 怎么算", "req_card_ok")
    card = payload["card"]
    assert (card["available"], card["questions"][0]["question"]) == (True, "只统计 1 月 5 日之后的订单吗？")
    assert "只统计 1 月 5 日之后的订单吗？" in json.dumps(later_view(app, session, "req_card_ok_later"), ensure_ascii=False)
# ---------------------------------------------------------------- 第三轮复审：登记时点、预览取证、重复裁决与单位


def test_a_result_registered_before_the_deadline_is_delivered_even_if_its_packet_returns_after(app, monkeypatch):
    """表在截止前完成登记，工具回包在截止后才回到循环：按登记时点它仍是适格产物，有限交付里有它。"""
    now = clock(app, monkeypatch)
    real = _tools.dispatch
    stamps = {}

    def returns_after(app_, attempt, call, call_id, cancelled=None, remaining=None):
        outcome = real(app_, attempt, call, call_id, cancelled, remaining)
        stamps.update(registered_at=outcome[0].get("registered_at"), deadline=attempt["facts"]["deadline_epoch"])
        now[0] += 1000  # 登记已经完成；回包回到循环时时限已过
        return outcome

    monkeypatch.setattr(_loop._tools, "dispatch", returns_after)
    session = orders(app)
    app.transport.steps[:] = [run_python(code=COUNT, independent=["table"]), lambda body: final("不应发出")]
    result = submit_request(app, session, "一共几笔订单？同时交订单明细表。", request_id="req_registered_early")
    assert stamps["registered_at"] < stamps["deadline"], "登记完成的时刻早于整轮时限"
    assert (result["state"], result["stop_reason"], len(app.transport.sent)) == ("committed", "budget_exhausted", 1)
    facts = read_attempt(app.store, result["attempt_id"])["facts"]
    assert not facts.get("late_results"), "按登记时点裁决：没有迟到结果"
    view = request_answer(app, session, "req_registered_early")
    assert (view["status"], view["delivery"]) == ("stopped", "partial") and len(view["products"]) == 2, "截止前登记的产物仍可交付"
    table = next(item for item in view["product_views"] if item["kind"] == "table")
    assert csv_rows(result_file(app, session, table["ref"], "csv")["data"])[0] == ["order_id", "order_date", "amount"], "正式文件入口可用"
    assert rows(app, "SELECT COUNT(*) FROM answers")[0][0] == 1 and view["answer_id"] == result["answer_id"]
    assert purposes(app, session, "req_registered_early") == ["analysis"], "截止后零新增派发、审核与重算"


def test_a_result_registered_after_the_deadline_stays_internal(app, monkeypatch):
    """对照：登记本身在截止之后完成，只留在原尝试，没有正式入口。"""
    now = clock(app, monkeypatch)
    real = analysis.register_result

    def registers_late(store, execution, results, artifacts=None, clock=None):
        now[0] += 1000  # 登记事务之前整轮时限已过
        return real(store, execution, results, artifacts, clock)

    monkeypatch.setattr(analysis, "register_result", registers_late)
    session = orders(app)
    app.transport.steps[:] = [run_python(code=COUNT), lambda body: final("不应发出")]
    result = submit_request(app, session, "一共几笔订单？", request_id="req_registered_late")
    facts = read_attempt(app.store, result["attempt_id"])["facts"]
    assert facts.get("late_results"), "截止后才登记的仍是迟到结果"
    assert request_answer(app, session, "req_registered_late") is None or \
        request_answer(app, session, "req_registered_late")["products"] == []


def test_the_registration_time_is_taken_at_the_commit_itself(app, monkeypatch):
    """登记事务已提交、回包还在整理时时限才到：产物算截止前登记的，按原身份交付。"""
    now = clock(app, monkeypatch)
    real = write_api.short_packet

    def packet_takes_time(execution, records):
        now[0] += 1000  # 登记已提交，时钟在回包整理完成之前越过截止
        return real(execution, records)

    monkeypatch.setattr(write_api, "short_packet", packet_takes_time)
    session = orders(app)
    app.transport.steps[:] = [run_python(code=COUNT, independent=["table"]), lambda body: final("不应发出")]
    result = submit_request(app, session, "一共几笔订单？同时交订单明细表。", request_id="req_registered_at_commit")
    assert (result["state"], result["stop_reason"]) == ("committed", "budget_exhausted"), "时限确实在登记之后才到"
    assert not read_attempt(app.store, result["attempt_id"])["facts"].get("late_results"), "回包整理得再久，登记时点也是提交那一刻"
    view = request_answer(app, session, "req_registered_at_commit")
    assert (view["status"], view["delivery"], len(view["products"])) == ("stopped", "partial", 2), "已登记的表与值照常交付"
    assert purposes(app, session, "req_registered_at_commit") == ["analysis"], "截止后零新增派发、审核与重算"


def test_a_review_of_an_answer_from_a_source_preview_sees_the_rows_it_talks_about(app):
    """候选据来源预览的首行金额作答：实际审核能看到那一行的值、来源及版本，审核仍只一次。"""
    session = orders(app)
    app.transport.steps[:] = [
        lambda body: tool("c0", "inspect", kind="source", ref="source:orders:v1", limit=10),
        lambda body: final("第一行金额是 10。"), lambda body: verdict("b1")]
    result = submit_request(app, session, "第一行是什么", request_id="req_preview_rows")
    assert (result["state"], result["review"]) == ("committed", "passed")
    assert purposes(app, session, "req_preview_rows") == ["analysis", "analysis", "review"], "审核一次"
    basis = basis_of(app.transport.sent, -1)
    preview = basis["evidence"][0]
    assert (preview["kind"], preview["sources"], preview["cited"]) == ("preview", ["source:orders:v1"], False)
    assert (preview["offset"], len(preview["rows"]), preview["row_count"]) == (0, 6, 6), "模型实际读到的页：从首行起，表共 6 行"
    assert preview["rows"][0] == {"order_id": "o1", "order_date": "2026-01-05", "amount": 10.0}, "候选谈到的首行金额可核对"
    assert [item["ref"] for item in basis["sources"]] == ["source:orders:v1"]


def test_a_unit_after_a_chinese_numeral_remains_user_wording(app):
    session = orders(app)
    code = ("orders = data('orders')\ndaily = orders.groupby('order_date').size()\n"
            "emit_value('amount', int(daily.max()), unit='笔', label='金额')\n")
    app.transport.steps[:] = [run_python(code=code), lambda body: final("单日最多 2 笔。[[p1]]\n<!--claims:new-->"),
                              lambda body: verdict("b1")]
    assert submit_request(app, session, "每行是一笔订单。哪一天订单最多？", request_id="req_unit_numeral")["state"] == "committed"
    short, full, entry, meta = unit_faces(app, session, "req_unit_numeral")
    assert all((item["unit"], item["unit_declared"]) == ("", "笔") for item in (short, full, entry, meta))
    assert "每行是一笔订单" in basis_of(app.transport.sent, -1)["question"]
# ---------------------------------------------------------------- 第三轮复审：容量触发与保留当前页


def wide_session(app):
    session = open_session(app)
    # Three full pages plus the current tool definitions should exceed
    # the small window but stay below the 65,536-token soft target.
    upload_source(app, session, "wide.csv", wide_bytes(columns=21))
    return session


def compute_five(app):
    return tool("c1", "run_analysis", mode="python", inputs=[{"name": "wide", "ref": "source:wide:v1"}],
                code="wide = data('wide')\n" + "".join(f"emit_table('w{index}', wide)\n" for index in range(5)))


def first_table(app):
    return [item["ref"] for item in last_packet(app.transport.sent, "c1")["results"] if item["kind"] == "table"][0]


def read_page(app, call_id, **arguments):
    def step(body):
        return tool(call_id, "inspect", kind="result", ref=first_table(app), **arguments)
    return step


def test_a_small_window_triggers_convergence_before_refusing(app):
    """窗口上限低于软目标：拟发请求已超过可用上限、token 仍低于软目标。先收敛再复核，能装下就照常派发。"""
    config = app.config()
    session = wide_session(app)
    app.transport.steps[:] = [lambda body: compute_five(app)]
    for index in range(3):
        app.transport.steps.append(read_page(app, f"r{index}", limit=200))
    app.transport.steps += [lambda body: final("宽表共 200 行。[[p1]]\n<!--claims:new-->"), lambda body: verdict("b1")]
    app.config = lambda: replace(config, profile=replace(config.profile, context_tokens=60_000))
    result = submit_request(app, session, "宽表一共有多少行？", request_id="req_small_window")
    assert result["state"] == "committed" and result["review"] == "passed", "小窗口下先收敛再派发，而不是直接拒绝"
    recorded = [call for call in calls(app, session, "req_small_window") if call["purpose"] == "analysis"]
    refused = [call for call in recorded if call["capacity"]["decision"] != "ok"]
    assert not refused, "每次实际派发前都已确认可容纳"
    converged = [call for call in recorded if "converged" in call["capacity"]]
    assert converged and all(call["capacity"]["input_tokens"] < call["capacity"]["limit"] for call in converged)
    first = converged[0]["capacity"]
    assert first["converged"]["input_tokens_before"] > first["limit"], "收敛前确实超过了可用上限"
    assert first["converged"]["reason"] == "near_limit", "token 数仍低于软目标：由逼近上限触发"
    assert first["converged"]["input_tokens_before"] < 65_536, "收敛前的 token 数没有越过软目标"
    assert len(app.transport.sent) == len(calls(app, session, "req_small_window")), "每次只派发一次"


def test_the_latest_on_demand_page_is_kept_after_convergence(app):
    """收敛只缩短近期活动窗口之前的旧供料：模型当前正在读的页（刚读的页与随后的翻页）完整到达下一次实际派发。"""
    session = wide_session(app)
    app.transport.steps[:] = [lambda body: compute_five(app)]
    for index in range(6):
        app.transport.steps.append(read_page(app, f"r{index}", limit=200))
    app.transport.steps += [read_page(app, "r6", offset=10, limit=190),
                            lambda body: final("宽表共 200 行。[[p1]]\n<!--claims:new-->"), lambda body: verdict("b1")]
    result = submit_request(app, session, "宽表一共有多少行？", request_id="req_keep_page")
    assert (result["state"], result["review"]) == ("committed", "passed")
    sent_packets = [packet for message in app.transport.sent[8]["body"]["messages"] if message.get("role") == "tool"
                    for packet in [json.loads(message["content"])] if "rows" in packet]
    kept = [packet for packet in sent_packets if "converged" not in packet]
    shortened = [packet for packet in sent_packets if "converged" in packet]
    assert [(len(packet["rows"]), packet["offset"]) for packet in kept] == [(200, 0), (190, 10)], \
        "模型刚读的 200 行与翻页的 190 行按原位置完整保留"
    assert shortened and all(len(packet["rows"]) < 200 for packet in shortened), "更早的旧供料已被缩短，并带省略说明"
    recorded = [call for call in calls(app, session, "req_keep_page") if call["purpose"] == "analysis"]
    assert any("converged" in call["capacity"] for call in recorded), "收敛确有发生"


def test_bytes_of_the_request_body_are_recorded_around_convergence(app):
    """拟发请求体的 UTF-8 字节数进入计量记录，收敛前后各有一次。"""
    session = wide_session(app)
    app.transport.steps[:] = [lambda body: compute_five(app)]
    for index in range(5):
        app.transport.steps.append(read_page(app, f"r{index}", limit=200))
    app.transport.steps += [lambda body: final("宽表共 200 行。[[p1]]\n<!--claims:new-->"), lambda body: verdict("b1")]
    assert submit_request(app, session, "宽表一共有多少行？", request_id="req_bytes")["state"] == "committed"
    recorded = calls(app, session, "req_bytes")
    assert [c["purpose"] for c in recorded] == ["analysis"] * 7 + ["review"]
    assert len(app.transport.sent) == len(recorded)
    capacities = [c["capacity"] for c in recorded[:-1]]
    assert [i for i, cap in enumerate(capacities) if "converged" in cap] == [5, 6]

    def byte_count(body):
        return len(json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

    original = {}
    for cap, sent in zip(capacities, app.transport.sent[:-1], strict=True):
        body = sent["body"]
        assert cap["input_bytes"] == byte_count(body)
        restored = []
        for message in body["messages"]:
            if message["role"] == "tool":
                # 同一调用第一次出现时仍是完整页。用当时的真实回包重建收敛前请求。
                message = original.setdefault(message["tool_call_id"], message)
            restored.append(message)
        before = byte_count(dict(body, messages=restored))
        if "converged" in cap:
            assert cap["converged"]["input_bytes_before"] == before > cap["input_bytes"]
        else:
            assert before == cap["input_bytes"]


def chinese_bytes(rows=200, columns=16):
    """每行列数与表头一致。中文单元格让第三页越过字节目标，仍留出 token 余量。"""
    words = ["订单", "渠道", "金额", "日期", "地区", "品类", "状态", "备注"]
    header = ",".join(f"列{column}" for column in range(columns))
    body = "\n".join(",".join(f"{words[(row + col) % len(words)]}统计{row}" for col in range(columns))
                     for row in range(rows))
    return (header + "\n" + body).encode("utf-8")


def test_bytes_alone_trigger_convergence_and_the_request_is_still_dispatched(app):
    """UTF-8 字节数越过软目标、token 数仍低于 token 软目标的请求：由字节触发收敛，复核可容纳后照常派发一次。"""
    session = open_session(app)
    upload_source(app, session, "cn.csv", chinese_bytes())
    compute = tool("c1", "run_analysis", mode="python", inputs=[{"name": "cn", "ref": "source:cn:v1"}],
                   code="cn = data('cn')\n" + "".join(f"emit_table('w{index}', cn)\n" for index in range(5)))
    app.transport.steps[:] = [lambda body: compute]
    for index in range(3):
        app.transport.steps.append(lambda body, index=index: tool(
            f"r{index}", "inspect", kind="result", ref=first_table(app), limit=200))
    app.transport.steps += [lambda body: final("宽表共 200 行。[[p1]]\n<!--claims:new-->"), lambda body: verdict("b1")]
    result = submit_request(app, session, "宽表一共有多少行？", request_id="req_bytes_alone")
    assert (result["state"], result["review"]) == ("committed", "passed"), "由字节触发后先收敛再派发，没有直接拒绝"
    recorded = [call for call in calls(app, session, "req_bytes_alone") if call["purpose"] == "analysis"]
    triggered = [call for call in recorded if "converged" in call["capacity"]]
    assert len(triggered) == 1, "只有读满三页之后的那次派发需要收敛"
    before = triggered[0]["capacity"]["converged"]
    assert before["input_bytes_before"] > 196_608 and before["input_tokens_before"] < 65_536, "字节数越过软目标，token 数没有"
    assert triggered[0]["capacity"]["converged"]["reason"] == "bytes_target"
    assert (triggered[0]["capacity"]["decision"], triggered[0]["capacity"]["soft_exceeded"]) == ("ok", False), "复核后可容纳"
    assert len(app.transport.sent) == len(calls(app, session, "req_bytes_alone")), "每次只派发一次"
