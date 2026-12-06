"""T15：冻结候选的关键失败回放。换版、撤权、取消走与 Web 相同的应用命令和真实 SQLite，模型可回放。

每例核请求、尝试、源版、卡与答复身份，以及各属主实际写入的事实。设置 KRATOS_FREEZE_OUT 时，
每例把这些身份与写入事实追加到该文件，供冻结候选记录汇总；平时不写任何文件。
"""

import csv
import hashlib
import io
import json
import os
import sqlite3
from dataclasses import replace

import pytest
from conftest import ORDERS, final, last_packet, tool, verdict
from data_kratos.analysis.api import catalog, modes
from data_kratos.app import create_app
from data_kratos.context.api import system_prompt
from data_kratos.contracts.errors import Conflict, Denied, Invalid
from data_kratos.evidence.read_api import WITHHELD, execution_receipt, read_members, read_ref
from data_kratos.llm._replay import ScriptedTransport
from data_kratos.llm.api import count_input
from data_kratos.read.api import request_answer, result_file, session_answers, session_sources
from data_kratos.runtime import api as runtime
from data_kratos.runtime._tools import tool_definitions
from data_kratos.runtime.api import (Budget, answer_confirmation, cancel_attempt, open_session, replace_source_version,
                                     request_state, revoke_source, submit_request, upload_source)
from data_kratos.sources.read_api import read_version
from data_kratos.storage.api import (list_model_calls, read_card, read_events, read_execution,
                                     read_history, request_attempts)

V1 = b"order_id,order_date,amount\n1,2026-01-05,10\n2,2026-01-06,20\n"
V2 = V1 + b"3,2026-01-07,30\n"
A = b"order_id,order_date,amount\n1,2026-01-05,987654321\n2,2026-01-06,123456789\n"  # 两笔
B = b"order_id,order_date,amount\n1,2026-01-05,5\n2,2026-01-06,10\n3,2026-01-07,15\n4,2026-01-08,20\n5,2026-01-09,25\n"  # 五笔
TITLE_A, TITLE_B = "A 专线订单明细（内部）", "B 订单明细"
COUNT = ("orders = data('orders')\nemit_table('orders', orders, title='订单明细')\n"
         "emit_value('count', len(orders), unit='笔', label='订单笔数', scope='全部行')\n")
CALIBER = {"id": "scope", "question": "金额合计按哪些行算？", "impact": "全部行与仅有效金额行结果不同",
           "options": [{"id": "all", "label": "全部行"}, {"id": "valid", "label": "仅有效金额行"}]}
PICK = [{"id": "scope", "option_id": "all"}]
TWO_SOURCES_QUESTION = "A 和 B 各有几笔订单？"
ORDERS_QUESTION = "一共几笔订单？"


def run_python(call_id, name, ref, code):
    return lambda body: tool(call_id, "run_analysis", mode="python", inputs=[{"name": name, "ref": ref}], code=code)


def group(name, title):
    return (f"{name} = data('{name}')\n"
            f"emit_table('{name}_orders', {name}, title='{title}')\n"
            f"emit_chart('{name}_chart', table='{name}_orders', kind='bar', x='order_date', y='amount', title='{title}图')\n"
            f"emit_value('{name}_count', len({name}), unit='笔', label='{name} 订单笔数')\n")


def member(app, call_id, kind):
    return next(item for item in last_packet(app.transport.sent, call_id)["results"] if item["kind"] == kind)


def purposes(app, session_id, request_id=None):
    return [call["purpose"] for call in list_model_calls(app.store, session_id, request_id=request_id)]


def rows(app, sql, params=()):
    with sqlite3.connect(app.store.root / "kratos.db") as conn:
        return conn.execute(sql, params).fetchall()


def csv_rows(data: bytes):
    """下载文件解析成的文本行：与登记表逐值对应（空值写作空串，其余按原样转成文本）。"""
    return [[("" if value is None else str(value)) for value in row]
            for row in csv.reader(io.StringIO(data.decode("utf-8-sig")))]


def as_text(rows_of_values):
    return [[("" if value is None else str(value)) for value in row] for row in rows_of_values]


def upload_two(app):
    session = open_session(app)
    upload_source(app, session, "a.csv", A)
    upload_source(app, session, "b.csv", B)
    return session


def source_id(app, session, name, version=1):
    return rows(app, "SELECT source_id FROM sources WHERE session_id = ? AND name = ? AND version = ?",
                [session, name, version])[0][0]


def value_of(view):
    return next(item for item in view["product_views"] if item["kind"] == "value")["meta"]["value"]


A_ROWS = "| 987654321 | 123456789 |"
B_ROWS = "| 5 | 10 | 15 | 20 | 25 |"


def analyse_two(app):
    """来源 A、B 各自执行：自己的表、图、派生值与标题。终稿各引各的表头；数据行另起一块、不带引用（真实模型的常见写法）。"""
    app.transport.steps[:] = [run_python("c1", "a", "source:a:v1", group("a", TITLE_A)),
                              run_python("c2", "b", "source:b:v1", group("b", TITLE_B)),
                              lambda body: final(f"A 共 2 笔订单，明细见表。[[p1]]\n\n{A_ROWS}\n\n"
                                                 f"B 共 5 笔订单，明细见表。[[p4]]\n\n{B_ROWS}\n<!--claims:new-->"),
                              lambda body: verdict("b1", "b2", "b3", "b4")]


def analyse_orders():
    return [run_python("c1", "orders", "source:orders:v1", COUNT),
            lambda body: final("共 6 笔订单，明细见表。[[p1]] [[p2]]\n<!--claims:new-->"), lambda body: verdict("b1")]


def freeze(case, app, sessions, **facts):
    """设置 KRATOS_FREEZE_OUT 时追加本例的身份与写入事实。"""
    path = os.environ.get("KRATOS_FREEZE_OUT")
    if not path:
        return
    picks = {
        "requests": "SELECT request_id, session_id, json_extract(payload, '$.question') AS question FROM requests",
        "attempts": "SELECT attempt_id, request_id, number, state, stop_reason FROM attempts",
        "sources": "SELECT source_id, name, version, sha256, row_count FROM sources",
        "pointers": "SELECT name, version FROM source_pointers",
        "cards": "SELECT card_id, request_id, attempt_id, state, frozen, reply FROM cards",
        "answers": "SELECT answer_id, request_id, attempt_id, status, delivery FROM answers",
        "model_calls": "SELECT request_id, attempt_id, purpose, step, termination FROM model_calls",
    }
    marks = ",".join("?" * len(sessions))
    entry = {"case": case, "sessions": sessions}
    with sqlite3.connect(app.store.root / "kratos.db") as conn:
        conn.row_factory = sqlite3.Row
        for name, sql in picks.items():
            entry[name] = [dict(row) for row in conn.execute(f"{sql} WHERE session_id IN ({marks})", sessions)]
        entry["authorization"] = [dict(row) for row in conn.execute("SELECT * FROM source_authorization")]
    entry["facts"] = facts
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")


def test_mb01_version_switch_keeps_the_old_answer_and_the_old_card_does_not_resume(app, monkeypatch):
    session = open_session(app)
    upload_source(app, session, "orders.csv", V1)
    app.transport.steps[:] = [run_python("c1", "orders", "source:orders:v1", COUNT),
                              lambda body: final("v1 共 2 笔订单，明细见表。[[p1]] [[p2]]\n<!--claims:new-->"),
                              lambda body: verdict("b1")]
    submit_request(app, session, "这份订单一共几笔？", request_id="req_answered")
    old = request_answer(app, session, "req_answered")
    old_table = member(app, "c1", "table")["ref"]
    assert (old["redacted"], value_of(old)) == (False, 2)

    app.transport.steps[:] = [lambda body: tool("a1", "ask_user", subjects=["source:orders:v1"], questions=[CALIBER])]
    waiting = submit_request(app, session, "按订单口径算一下金额合计", request_id="req_suspended")
    card_id = waiting["card_id"]
    versions = lambda: [row[0] for row in rows(  # noqa: E731
        app, "SELECT version FROM sources WHERE session_id = ? AND name = 'orders' ORDER BY version", [session])]

    with pytest.raises(Invalid):
        replace_source_version(app, session, "orders", "orders.csv", b"")
    assert (versions(), session_sources(app, session)[0]["version"]) == ([1], 1), "坏文件后指针保 v1"
    switched = replace_source_version(app, session, "orders", "orders.csv", V2)
    assert (switched["version"], versions()) == (2, [1, 2]), "成功只写一次新版与当前指针"
    assert (session_sources(app, session)[0]["version"], read_version(app.store, session, "source:orders").row_count) == (
        2, 3), "按别名读取 v2 得三行"
    assert read_card(app.store, card_id)["state"] == "pending"

    with pytest.raises(Denied) as caught:
        answer_confirmation(app, session, card_id, PICK)
    assert caught.value.reason == "source_version_changed"
    assert [(item["number"], item["state"]) for item in request_attempts(app.store, "req_suspended")] == [
        (1, "awaiting_confirmation")], "旧卡失效不恢复"

    monkeypatch.setattr(runtime, "time", lambda: 2_000_000_000.0)
    frozen = read_card(app.store, card_id)["frozen"]
    app.transport.steps[:] = [run_python("d1", "orders", "source:orders:v2", COUNT),
                              lambda body: final("按当前版本共 3 笔订单，明细见表。[[p1]]\n<!--claims:new-->"),
                              lambda body: verdict("b1")]
    done = answer_confirmation(app, session, card_id, PICK, adopt_current=True)
    assert (done["state"], done["number"], done["request_id"]) == ("committed", 2, "req_suspended")
    old_attempt, new_attempt = request_attempts(app.store, "req_suspended")
    assert (old_attempt["state"], old_attempt["stop_reason"], read_card(app.store, card_id)["state"]) == (
        "superseded", "source_version_changed", "superseded")
    assert new_attempt["facts"]["deadline_epoch"] == 2_000_000_000.0 + frozen["remaining_seconds"], "新尝试沿原请求余量"
    assert [call["attempt_id"] == old_attempt["attempt_id"] for call in list_model_calls(
        app.store, session, request_id="req_suspended")] == [True, False, False, False]

    again = request_answer(app, session, "req_answered")
    assert (again["answer_id"], again["redacted"], value_of(again)) == (old["answer_id"], False, 2), "原答复按身份仍可读"
    assert read_members(app.store, session, old_table)["rows"] == [[1, "2026-01-05", 10], [2, "2026-01-06", 20]], "v1 两行"
    assert read_version(app.store, session, "source:orders:v1").sha256 == hashlib.sha256(V1).hexdigest(), "原件摘要不变"
    assert csv_rows(result_file(app, session, old_table, "csv")["data"])[1:] == [["1", "2026-01-05", "10"],
                                                                                  ["2", "2026-01-06", "20"]]
    sent = len(app.transport.sent)
    resent_card = answer_confirmation(app, session, card_id, PICK, adopt_current=True)
    assert resent_card == done and len(app.transport.sent) == sent, "迟到重送读回已存状态"
    assert cancel_attempt(app, old_attempt["attempt_id"])["applied"] is False
    freeze("MB-01 换版", app, [session], source_versions=versions(), pointer=2, old_answer=old["answer_id"],
          old_card=read_card(app.store, card_id)["state"])


def test_mb02_revoking_a_before_commit_narrows_on_the_same_review(app):
    session = upload_two(app)
    app.hooks["before_commit"] = lambda attempt: revoke_source(app, session, "source:a:v1")
    analyse_two(app)
    result = submit_request(app, session, TWO_SOURCES_QUESTION, request_id="req_narrow")
    view = request_answer(app, session, "req_narrow")
    assert [row[0] for row in rows(app, "SELECT source_id FROM source_authorization")] == [
        source_id(app, session, "a")], "来源事务只更新 A 权限"
    assert (result["state"], [block["text"] for block in view["blocks"]]) == (
        "committed", ["B 共 5 笔订单，明细见表。[[p4]]"]), "提交前只有 B 的五笔取得正式资格"
    exposed = json.dumps(view, ensure_ascii=False)
    for withheld_text in ("A 共 2 笔", TITLE_A, A_ROWS, B_ROWS):
        assert withheld_text not in exposed, f"正式答复里不出现：{withheld_text}"
    assert (view["redacted"], view["delivery"], view["review"]["withheld"]) == (False, "partial", 0), "按收窄后的内容提交，不是事后裁去"
    assert "已不可读" in view["body"], "对用户说明有内容未提供"
    assert purposes(app, session) == ["analysis"] * 3 + ["review"], "审核数仍为一，零补审"
    basis = json.loads(app.transport.sent[3]["body"]["messages"][1]["content"])
    assert (len(basis["evidence"]), basis["citations"]) == (
        6, {f"p{number}": f"E{number}" for number in range(1, 7)}), "一次审核同时看到 A 与 B 的证据"
    with pytest.raises(Denied) as caught:
        result_file(app, session, member(app, "c1", "table")["ref"], "csv")
    assert caught.value.reason == "revoked", "A 没有留下下载入口"
    freeze("MB-02 提交前撤权", app, [session], authorization=[source_id(app, session, "a")],
          delivered=view["products"])


def test_mb02_revoking_a_after_commit_redacts_every_read_surface(app):
    session = upload_two(app)
    analyse_two(app)
    done = submit_request(app, session, TWO_SOURCES_QUESTION, request_id="req_redact")
    before = request_answer(app, session, "req_redact")
    stored = rows(app, "SELECT * FROM answers WHERE answer_id = ?", [done["answer_id"]])
    a_table, a_chart = member(app, "c1", "table")["ref"], member(app, "c1", "chart")["ref"]
    b_table, b_chart = member(app, "c2", "table")["ref"], member(app, "c2", "chart")["ref"]
    a_execution, b_execution = (last_packet(app.transport.sent, call)["execution_id"] for call in ("c1", "c2"))
    assert (before["redacted"], len(before["blocks"]), before["products"]) == (False, 4, [a_table, b_table])

    revoke_source(app, session, "source:a:v1")
    after = request_answer(app, session, "req_redact")
    assert (after["answer_id"], after["redacted"], after["delivery"]) == (before["answer_id"], True, before["delivery"])
    assert ([block["text"] for block in after["blocks"]], after["products"]) == (
        ["B 共 5 笔订单，明细见表。[[p4]]"], [b_table]), "有引用且仍可读的块保留；不能证明无关的无引用块扣留"
    assert A_ROWS not in json.dumps(after, ensure_ascii=False), "写在正文里的 A 数据行不披露"
    assert request_answer(app, session, "req_redact") == after, "刷新读回同一投影"
    assert rows(app, "SELECT * FROM answers WHERE answer_id = ?", [done["answer_id"]]) == stored, "原始记录未改写"

    for ref, fmt in ((a_table, "csv"), (a_chart, "html")):  # 旧下载链接
        with pytest.raises(Denied) as caught:
            result_file(app, session, ref, fmt)
        assert caught.value.reason == "revoked"
    assert csv_rows(result_file(app, session, b_table, "csv")["data"])[1:] == [
        [str(index), f"2026-01-0{4 + index}", str(5 * index)] for index in range(1, 6)], "B 仍可访问"
    assert TITLE_B in result_file(app, session, b_chart, "html")["data"].decode("utf-8")
    assert read_ref(app.store, session, a_table, load=False)["status"] == "revoked", "证据读面"
    with pytest.raises(Denied):
        execution_receipt(app.store, session, a_execution)
    assert execution_receipt(app.store, session, b_execution)["execution_id"] == b_execution

    seen = []

    def capture(body):
        seen.append(body)
        return final("来源 B 仍可读。<!--claims:none-->")

    executions = len(rows(app, "SELECT 1 FROM executions"))
    app.transport.steps[:] = [capture]
    follow = submit_request(app, session, "再看一下")
    messages = seen[0]["messages"]
    text = json.dumps(messages, ensure_ascii=False)
    for leak in ("A 共 2 笔", TITLE_A, "a_orders", "a_chart", "a_count", A_ROWS, "987654321", "123456789", B_ROWS):
        assert leak not in text, f"后续模型视图不披露 A 的内容或标题：{leak}"
    for kept in ("B 共 5 笔", TITLE_B, "b_orders"):
        assert kept in text, f"独立内容原样保留：{kept}"
    a_call = next(m for m in messages if m.get("tool_calls") and m["tool_calls"][0]["id"] == "c1")
    assert (a_call["content"], a_call["tool_calls"][0]["function"]["arguments"]) == (WITHHELD, '{"withheld": true}')
    assert json.loads(next(m for m in messages if m.get("tool_call_id") == "c1")["content"])["withheld"] is True
    assert "b_orders" in next(m for m in messages if m.get("tool_call_id") == "c2")["content"], "B 的回包原样"
    assert (purposes(app, session, follow["request_id"]), len(rows(app, "SELECT 1 FROM executions"))) == (
        ["analysis"], executions), "零补审、零自动重算"
    assert "a_orders" in json.dumps([row["message"] for row in read_history(app.store, session)]), "持久历史原样保存"
    freeze("MB-02 提交后撤权", app, [session], answer_id=after["answer_id"], delivered=after["products"])


def test_mb03_cancel_first_then_commit_first_with_a_lost_notification(app, data_dir, config_dir):
    session = open_session(app)
    upload_source(app, session, "orders.csv", ORDERS.read_bytes())
    seen, applied = [], []
    app.hooks["before_review"] = lambda attempt: seen.append(attempt["attempt_id"])

    def late_reply(body):  # 审核回报在途时取消先到
        applied.append(cancel_attempt(app, seen[0]))
        return verdict("b1")

    app.transport.steps[:] = [*analyse_orders()[:2], late_reply]
    first = submit_request(app, session, ORDERS_QUESTION, request_id="req_cancel")
    assert applied[0]["applied"] is True
    assert (first["state"], first["stop_reason"], first["answer_id"]) == ("cancelled", "cancelled", None)
    cancelled_events = [event for event in read_events(app.store, session) if event["payload"].get("stage") == "cancelled"]
    assert len(cancelled_events) == 1, "只写一次取消状态"
    assert purposes(app, session) == ["analysis", "analysis", "review"], "取消后新增派发为零；在途回报归原尝试"
    assert request_answer(app, session, "req_cancel") is None and session_answers(app, session) == []
    sent = len(app.transport.sent)
    assert cancel_attempt(app, first["attempt_id"])["applied"] is False
    assert submit_request(app, session, ORDERS_QUESTION, request_id="req_cancel")["state"] == "cancelled"
    assert len(app.transport.sent) == sent, "重送零派发"
    execution = last_packet(app.transport.sent, "c1")["execution_id"]
    assert read_execution(app.store, execution)["status"] == "completed", "已发生的写入保留"

    other = open_session(app)
    upload_source(app, other, "orders.csv", ORDERS.read_bytes())

    def lost(attempt):
        raise RuntimeError("提交通知丢失")

    app.hooks.clear()
    app.hooks["after_commit"] = lost
    app.transport.steps[:] = analyse_orders()
    # 提交先成功、通知丢失：按请求身份读回同一正式答复，没有第二次写入
    committed = submit_request(app, other, ORDERS_QUESTION, request_id="req_commit")
    app.hooks.clear()
    state = request_state(app, "req_commit")
    view = request_answer(app, other, "req_commit")
    assert (committed["state"], committed["answer_id"], state["answer_id"]) == (
        "committed", view["answer_id"], view["answer_id"])
    assert [call["attempt_id"] == state["attempt_id"] for call in list_model_calls(app.store, other)] == [True] * 3, "记录归原尝试"
    table = next(ref for ref in view["products"] if ref.endswith(":orders"))
    file = result_file(app, other, table, "csv")
    table_view = read_members(app.store, other, table)
    assert csv_rows(file["data"]) == as_text([table_view["columns"], *table_view["rows"]]), "授权文件与登记表一致"
    late = cancel_attempt(app, state["attempt_id"])
    assert (late["applied"], late["answer_id"]) == (False, view["answer_id"]), "提交先到：取消只返回同一正式身份"

    sent = len(app.transport.sent)
    reopened = create_app(data_dir, config_dir, transport=ScriptedTransport([]))  # 冷读
    cold = request_answer(reopened, other, "req_commit")
    assert (cold["answer_id"], cold["body"]) == (view["answer_id"], view["body"])
    assert result_file(reopened, other, table, "csv")["data"] == file["data"], "授权文件仍在"
    resent = submit_request(reopened, other, ORDERS_QUESTION, request_id="req_commit")
    assert (resent["answer_id"], resent["attempt_id"]) == (view["answer_id"], state["attempt_id"])
    assert (len(rows(app, "SELECT 1 FROM answers")), len(app.transport.sent)) == (1, sent), "重送与冷读无第二次写入"
    with pytest.raises(Conflict):
        submit_request(reopened, other, "换个问法", request_id="req_commit")
    freeze("MB-03 取消", app, [session, other], cancelled=first["attempt_id"], committed_answer=view["answer_id"],
          cancel_events=len(cancelled_events), answer_rows=len(rows(app, "SELECT 1 FROM answers")))


def test_a_revoked_source_hides_its_confirmation_text_in_later_views(app):
    """卡上的题目与选项由模型据数据写成；来源撤权后，那条确认消息与相应答复不再进入后续模型视图。"""
    session = open_session(app)
    upload_source(app, session, "ledger.csv", b"item,value\namount,120\ncoupon,20\nchannel_fee,15\n")
    question = {"id": "cost", "question": "净额要扣哪些成本？", "impact": "都扣得 85 元，仅扣券成本得 100 元",
                "options": [{"id": "both", "label": "都扣，净额 85 元"}, {"id": "coupon", "label": "仅扣券成本，净额 100 元"}]}
    app.transport.steps[:] = [lambda body: tool("a1", "ask_user", subjects=["source:ledger:v1"], questions=[question])]
    waiting = submit_request(app, session, "算一下这笔的净额。")
    net = ("ledger = data('ledger')\nvalues = dict(zip(ledger['item'], ledger['value']))\n"
           "emit_value('net', int(values['amount'] - values['coupon'] - values['channel_fee']), unit='元', label='净额')\n")
    app.transport.steps[:] = [run_python("c1", "ledger", "source:ledger:v1", net),
                              lambda body: final("净额为 85 元。[[p1]]\n<!--claims:new-->"), lambda body: verdict("b1")]
    answer_confirmation(app, session, waiting["card_id"], [{"id": "cost", "option_id": "both"}])
    revoke_source(app, session, "source:ledger:v1")

    seen = []
    app.transport.steps[:] = [lambda body: seen.append(body) or final("来源已撤销读取。<!--claims:none-->")]
    follow = submit_request(app, session, "刚才确认的口径是什么？")
    assert follow["state"] == "committed"
    text = json.dumps(seen[0]["messages"], ensure_ascii=False)
    for leak in ("净额要扣哪些成本", "仅扣券成本", "85 元", "100 元", "净额为 85"):
        assert leak not in text, f"后续模型视图不披露已撤权来源的确认文本与答复：{leak}"
    assert "的提问与答复所涉来源已撤销读取，未提供。" in text
    stored = json.dumps([row["message"] for row in read_history(app.store, session)], ensure_ascii=False)
    assert "净额要扣哪些成本" in stored and "净额为 85" in stored, "持久记录原样保存"


def test_capacity_and_recorded_count_cover_the_request_actually_sent(app):
    """收尾提示追加在消息末尾：容量评估与记录的本地计数都必须针对带上提示的完整请求。"""
    config = app.config()
    session = open_session(app)
    upload_source(app, session, "orders.csv", ORDERS.read_bytes())
    app.budget = Budget(max_calls=4)  # 第一次计算后剩余 3 次，下一次派发带收尾提示
    app.transport.steps[:] = analyse_orders()
    result = submit_request(app, session, ORDERS_QUESTION)
    assert (result["state"], result["calls"]) == ("committed", 3)
    assert app.transport.sent[1]["body"]["messages"][-1]["content"].startswith("[系统提示] 剩余模型调用 3 次"), "确有带收尾提示的派发"
    for index, call in enumerate(list_model_calls(app.store, session)):
        body = app.transport.sent[index]["body"]
        assert call["capacity"]["input_tokens"] == count_input(
            config.profile.tokenizer, body["messages"], body.get("tools"), None), f"第 {index + 1} 次派发的记录对应实际请求"

    def limit(window):  # noqa: E306
        return window - window // 10 - config.output_limit("analysis")

    counted = [count_input(config.profile.tokenizer, body["messages"], body.get("tools"), None) for body in (
        app.transport.sent[0]["body"], app.transport.sent[1]["body"])]
    window = next(size for size in range(1_000, 200_000) if limit(size) >= counted[0])
    assert counted[0] <= limit(window) < counted[1], "上限落在首次派发与带提示的第二次派发之间"
    app.config = lambda: replace(config, profile=replace(config.profile, context_tokens=window))
    other = open_session(app)
    upload_source(app, other, "orders.csv", ORDERS.read_bytes())
    app.budget = Budget(max_calls=4)
    app.transport.steps[:] = analyse_orders()
    sent = len(app.transport.sent)
    stopped = submit_request(app, other, ORDERS_QUESTION)
    assert (stopped["stop_reason"], len(app.transport.sent) - sent) == ("over_capacity", 1), "提示使请求超限时在派发前拒绝"
    assert len(list_model_calls(app.store, other)) == 1
    freeze("带收尾提示的临界容量", app, [other], window=window, limit=limit(window), counted=counted)


def test_critical_capacity_is_judged_at_the_normal_entry(app):
    """恰好到上限的完整请求照常派发；多一个 token 或窗口无法确认时零派发，并各自说明原因。"""
    config = app.config()
    window = 40_000
    limit = window - window // 10 - config.output_limit("analysis")
    tools = tool_definitions(modes(), catalog())
    app.config = lambda: replace(config, profile=replace(config.profile, context_tokens=window))

    def question(padding):
        return "临界" + " x" * padding

    def tokens(padding):
        return count_input(config.profile.tokenizer, [{"role": "system", "content": system_prompt()},
                                                      {"role": "user", "content": question(padding)}], tools, None)

    low, high = 0, limit,  # token 数随填充单调不减，二分找恰好到上限的填充
    while low < high:
        middle = (low + high) // 2
        if tokens(middle + 1) <= limit:
            low = middle + 1
        else:
            high = middle
    while tokens(low) < limit:
        low += 1
    assert tokens(low) == limit
    app.transport.steps[:] = [lambda body: final("临界请求照常作答。<!--claims:none-->")]
    first = open_session(app)
    at_limit = submit_request(app, first, question(low), request_id="req_at_limit")
    assert (at_limit["state"], at_limit["calls"]) == ("committed", 1)
    assert app.transport.sent[0]["body"]["messages"][1]["content"] == question(low), "实际发出的就是计到上限的完整请求"

    sent = len(app.transport.sent)
    second = open_session(app)
    over = submit_request(app, second, question(low + 1), request_id="req_over")
    assert (over["state"], over["stop_reason"], len(app.transport.sent) - sent) == ("stopped", "over_capacity", 0)
    ended = read_events(app.store, second)[-1]
    assert (ended["attempt_id"], ended["payload"]["state"]) == (over["attempt_id"], "stopped")
    assert f"拟发输入 {tokens(low + 1)} token，可容纳上限 {limit}" in ended["payload"]["detail"]

    third = open_session(app)
    app.config = lambda: replace(config, profile=replace(config.profile, context_tokens=None))
    unconfirmed = submit_request(app, third, "窗口未知时的问题", request_id="req_unconfirmed")
    assert (unconfirmed["state"], unconfirmed["stop_reason"], len(app.transport.sent) - sent) == (
        "stopped", "capacity_unconfirmed", 0)
    assert read_events(app.store, third)[-1]["payload"]["reason"] == "capacity_unconfirmed"
    freeze("临界容量", app, [first, second, third], window=window, limit=limit, at_limit=tokens(low), over=tokens(low + 1))
