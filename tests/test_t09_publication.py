"""T09、T10：直答与一次审核的分流、局部坏引用、整体失败交付、唯一提交与授权读回。"""

from contextlib import closing
import json
import sqlite3
import threading
import time

import pytest
from conftest import admitted_client, final, orders, handoff, last_packet, packet, tool, verdict
from data_kratos.app import create_app
from data_kratos.clients.web import Web
from data_kratos.contracts.errors import Conflict, Denied
from data_kratos.llm._replay import ScriptedTransport
from data_kratos.llm._wire import TransportError
from data_kratos.llm.api import sse
from data_kratos.read.api import read_answer, read_run, request_answer, session_answers
from data_kratos.runtime import _publish
from data_kratos.runtime.api import (Budget, cancel_attempt, open_session, request_state, revoke_source,
                                     submit_request)
from data_kratos.storage.api import list_model_calls, read_attempt, read_events, read_history, read_request_answer, read_result

QUESTION = "请按项目标准分析这份订单的金额分布，说明有效数、缺失数以及 P25、P50、P75。"
DISTRIBUTE = {"mode": "method", "inputs": [{"name": "orders", "ref": "source:orders:v1"}],
              "method": "describe.numeric@1", "args": {"input": "orders", "column": "amount"}}
GOOD_BODY = "金额有效 5 个，缺失 1 个；P25/P50/P75 为 10/20/30。[[p1]]"
GOOD = handoff(GOOD_BODY, {"kind": "summary", "block": "b1", "ref": "p1"})
AUDITED = ["analysis", "analysis", "review"]  # 取证一次、成文一次、审核一次


def test_handoff_only_repair_keeps_body_and_evidence_for_an_independent_summary(app):
    session = orders(app)
    marker = handoff("", {"kind": "summary", "ref": "p1"}).strip()
    app.transport.steps[:] = [distribute("d1"), lambda _: final(GOOD_BODY), lambda _: final(marker), lambda _: verdict("b1")]
    state = submit_request(app, session, QUESTION)
    answer = request_answer(app, session, state["request_id"])
    assert answer["body"] == GOOD_BODY and answer["delivery"] == "full"
    assert state["executions"] == 1
    assert [row["purpose"] for row in list_model_calls(app.store, session)] == ["analysis", "analysis", "analysis", "review"]


def assert_missing_handoff(body):
    assert not body.get("tools")
    notice = body["messages"][-1]["content"]
    assert any(key in notice for key in ("交接", "handoff"))
    assert any(key in notice for key in ("缺", "未提供", "未给", "遗漏"))
    assert any(key in notice for key in ("结果", "引用", "关联"))


@pytest.mark.parametrize("attachment", [True, False])
def test_table_display_alone_gets_existing_handoff_repair_without_implying_attachment(app, attachment):
    sid = orders(app)

    def repair(body):
        assert_missing_handoff(body)
        item = dict(kind="table", ref="p1") if attachment else dict(kind="text", block="b1")
        return final(handoff("", item))

    app.transport.steps[:] = [
        lambda _: tool("total", "run_analysis", mode="method", inputs=DISTRIBUTE["inputs"],
                       method="aggregate.groups@1", args=dict(input="orders", group_by=[],
                       aggregations=[dict(op="SIZE", name="笔数")])),
        lambda _: final('[[p1:table]] ["笔数"]'), repair, lambda _: verdict("b1")]
    turn = submit_request(app, sid, "给笔数表，需下载" if attachment else "只在正文展示笔数")
    answer = request_answer(app, sid, turn["request_id"])
    assert turn["executions"] == 1 and answer["delivery"] == "full"
    assert bool(answer["products"]) == attachment
    assert [c["purpose"] for c in list_model_calls(app.store, sid)] == [*AUDITED[:2], "analysis", "review"]


def test_current_exact_result_reference_keeps_body_through_handoff_repair(app):
    session = orders(app)
    reference = None

    def draft(packet):
        nonlocal reference
        product = json.loads(packet["messages"][-1]["content"])["results"][0]
        reference = product["ref"]
        return final(GOOD_BODY.replace("[[p1]]", f"[{reference}]"))

    def repair(packet):
        assert_missing_handoff(packet)
        return final(handoff("", {"kind": "summary", "ref": reference}).strip())

    def audit(packet):
        basis = json.loads(packet["messages"][-1]["content"])
        assert basis["candidate"] == [{"id": "b1", "text": GOOD_BODY.replace("[[p1]]", "[E1]")}]
        return verdict("b1")

    app.transport.steps[:] = [distribute("d1"), draft, repair, audit]
    state = submit_request(app, session, QUESTION)
    answer = request_answer(app, session, state["request_id"])
    assert (state["executions"], state["review"], answer["body"], answer["products"], answer["delivery"]) == (
        1, "passed", GOOD_BODY, [reference], "full")
    assert purposes(app, session) == ["analysis", "analysis", "analysis", "review"]


def test_long_body_reference_and_short_handoff_publish_one_registered_result(app):
    session = orders(app)

    def draft(packet):
        [product] = json.loads(packet["messages"][-1]["content"])["results"]
        body = GOOD_BODY.replace("[[p1]]", f"[{product['ref']}]")
        return final(handoff(f"按原问统计已登记订单。\n\n{body}", {"kind": "summary", "block": "b1", "ref": "p1"}))

    app.transport.steps[:] = [distribute(), draft, lambda _: verdict("b1", "b2")]
    run = submit_request(app, session, QUESTION)
    answer = request_answer(app, session, run["request_id"])
    [item] = answer["items"]
    assert (answer["delivery"], item["state"], item["block"]) == ("full", "delivered", "b2")
    assert answer["products"] == [item["ref"]] and GOOD_BODY in answer["body"]
    assert purposes(app, session) == AUDITED and run["executions"] == 1


@pytest.mark.parametrize("repaired", [True, False])
def test_saved_table_page_with_an_unmarked_reference_uses_one_handoff_repair(app, repaired):
    session = orders(app)
    app.transport.steps[:] = [
        lambda _: tool("save", "run_analysis", mode="python", inputs=[{"name": "t", "ref": "source:orders:v1"}],
                       code="emit_table('orders', data('t'))"),
        lambda _: final(handoff("登记订单。[[p1]]", {"kind": "table", "ref": "p1"})),
        lambda _: verdict("b1"),
    ]
    saved = request_answer(app, session, submit_request(app, session, "登记订单表")["request_id"])
    [ref] = saved["products"]
    original_item = {"kind": "table", "ref": ref, "block": "b1"}
    draft = handoff(f"以下沿已存结果读取。\n\n登记表 {ref} 的最后三条见该页。", original_item)

    def repair(body):
        assert "tools" not in body and f"[{ref}]" in body["messages"][-1]["content"]
        [sent_page] = [json.loads(message["content"]) for message in body["messages"]
                       if message.get("tool_call_id") == "tail"]
        assert sent_page["offset"] == 3 and [row[0] for row in sent_page["rows"]] == ["o4", "o5", "o6"]
        if not repaired:
            return final(draft)
        return final(handoff(f"以下沿已存结果读取。\n\n登记表 [{ref}] 的最后三条见该页。",
                             {**original_item, "block": "b2"}))

    def audit(body):
        basis = json.loads(body["messages"][-1]["content"])
        [page] = [item for item in basis["evidence"] if item.get("ref") == ref]
        if repaired:
            assert {entry["order_id"] for entry in page["rows"]} >= {"o4", "o5", "o6"}
        else:
            [recorded] = page["pages"]
            assert recorded["offset"] == 3 and [row[0] for row in recorded["rows"]] == ["o4", "o5", "o6"]
        return verdict("b1", "b2")

    app.transport.steps[:] = [lambda _: tool("tail", "inspect", kind="result", ref=ref, offset=3, limit=3),
                              lambda _: final(draft), repair, audit]
    run = submit_request(app, session, "给原登记订单表的最后三条，沿原结果引用。")
    answer = request_answer(app, session, run["request_id"])
    assert run["executions"] == 0 and run["review"] == "passed"
    assert [row["purpose"] for row in list_model_calls(app.store, session, run["request_id"])] == ["analysis"] * 3 + ["review"]
    assert answer["products"] == ([ref] if repaired else [])
    assert answer["items"][0]["state"] == ("delivered" if repaired else "missing")


@pytest.mark.parametrize("fmt,delivered", [("csv", True), ("xlsx", False)])
def test_result_file_identity_keeps_format_checks_when_reusing_a_saved_table(app, fmt, delivered):
    session = orders(app)
    app.transport.steps[:] = [
        lambda _: tool("base-table", "run_analysis", mode="python", inputs=[{"name": "orders", "ref": "source:orders:v1"}],
                       code="emit_table('orders', data('orders'))"),
        lambda _: final(handoff("使用登记订单表 [[p1]]。", {"kind": "table", "ref": "p1"})),
        lambda _: verdict("b1"),
    ]
    seed = submit_request(app, session, "保存原订单表")
    [reference] = request_answer(app, session, seed["request_id"])["products"]

    def audit(packet):
        basis = json.loads(packet["messages"][-1]["content"])
        assert basis["evidence"][0]["ref"] == reference
        assert basis["candidate"][0]["text"] == "原登记表及文件见 [E1]。"
        files = [subject for subject in basis["candidate"] if "file" in subject]
        if delivered:
            [subject] = files
            assert subject["file"]["ref"] == reference
            return verdict("b1", subject["id"])
        assert files == [] and basis["items"][1]["missing"] == "结果未提供所求文件格式。"
        return verdict("b1")

    app.transport.steps[:] = [lambda _: final(handoff(
        f"原登记表及文件见 [file:{reference}]。",
        {"kind": "table", "ref": reference},
        {"kind": "file", "ref": f"file:{reference}", "format": fmt})), audit]
    state = submit_request(app, session, f"撤回折线，只给原表及其 {fmt} 文件")
    answer = request_answer(app, session, state["request_id"])
    assert state["executions"] == 0 and state["review"] == "passed"
    assert answer["items"][1]["state"] == ("delivered" if delivered else "missing")
    assert answer["delivery"] == ("full" if delivered else "partial")
    assert [item["format"] for item in answer["product_views"][0]["files"]] == ([fmt] if delivered else [])


@pytest.mark.parametrize(("retain", "keep_body"), [(True, True), (False, True), (False, False)])
def test_independent_registered_summary_uses_its_own_audit_decision(app, retain, keep_body):
    session = orders(app)

    def audit(body):
        basis = json.loads(body["messages"][-1]["content"])
        [subject] = [block for block in basis["candidate"] if "result" in block]
        assert subject["result"] == {"id": "item1", "kind": "summary", "ref": basis["evidence"][0]["ref"]}
        return sse(text=json.dumps({
            "verdicts": [{"id": "b1", "action": "keep" if keep_body else "remove", "reason": "正文判据", "text": ""},
                         {"id": subject["id"], "action": "keep" if retain else "remove", "reason": "摘要范围判据", "text": ""}],
            "missing": [],
        }, ensure_ascii=False))

    app.transport.steps[:] = [distribute("d1"), lambda _: final(handoff("金额分布见已登记的摘要。", {"kind": "summary", "ref": "p1"})), audit]
    state = submit_request(app, session, QUESTION)
    answer = request_answer(app, session, state["request_id"])
    assert ("summary" in [item["kind"] for item in answer["product_views"]]) is retain
    assert answer["items"][0]["state"] == ("delivered" if retain else "missing")
    assert len([row for row in list_model_calls(app.store, session) if row["purpose"] == "review"]) == 1


def distribute(call_id="c1"):
    return lambda body: tool(call_id, "run_analysis", **DISTRIBUTE)


def purposes(app, session_id):
    return [call["purpose"] for call in list_model_calls(app.store, session_id)]


def answer_rows(app):
    with closing(sqlite3.connect(app.store.root / "kratos.db")) as conn:
        return conn.execute("SELECT COUNT(*) FROM answers").fetchone()[0]


def test_direct_answer_commits_without_review_and_reads_back_by_identity(app, data_dir, config_dir):
    session = open_session(app)
    app.transport.steps[:] = [lambda body: final(handoff("同比是本期与上年同期相比的指标。",
                                                        {"kind": "text", "block": "b1"}, claim="none"))]
    result = submit_request(app, session, "解释一下同比的含义", request_id="req_direct")
    assert (result["state"], result["calls"], result["review"], result["delivery"]) == ("committed", 1, "none", "full")
    view = request_answer(app, session, "req_direct")
    assert (view["answer_id"], view["body"], view["status"], view["products"]) == (
        result["answer_id"], "同比是本期与上年同期相比的指标。", "complete", [])
    assert read_attempt(app.store, result["attempt_id"])["state"] == "committed"

    reopened = create_app(data_dir, config_dir, transport=ScriptedTransport([]))  # 进程退出后重开
    again = request_answer(reopened, session, "req_direct")
    assert (again["answer_id"], again["body"]) == (view["answer_id"], view["body"])
    assert request_state(reopened, "req_direct")["answer_id"] == view["answer_id"]
    with pytest.raises(Denied) as caught:
        read_answer(reopened, open_session(reopened), view["answer_id"])
    assert caught.value.reason == "other_session" and answer_rows(app) == 1


def test_new_analysis_gets_exactly_one_audit_on_the_registered_evidence(app):
    session = orders(app)
    app.transport.steps[:] = [distribute(), lambda body: final(GOOD), lambda body: verdict("b1")]
    result = submit_request(app, session, QUESTION)
    assert (result["state"], result["review"], result["delivery"]) == ("committed", "passed", "full")
    assert purposes(app, session) == AUDITED, "新分析一次审核"
    review = app.transport.sent[-1]["body"]
    assert (review["reasoning_effort"], "tools" in review) == ("low", False), "审核不带工具，按用途默认推理档"
    basis = json.loads(review["messages"][1]["content"])
    assert (basis["question"], basis["citations"]) == (QUESTION, {"p1": "E1"})
    assert (basis["evidence"][0]["id"], basis["evidence"][0]["stats"]["valid"],
            basis["evidence"][0]["stats"]["q75"]) == ("E1", 5, 30), "审核看到的是实际登记的结果"
    assert basis["candidate"] == [{"id": "b1", "text": "金额有效 5 个，缺失 1 个；P25/P50/P75 为 10/20/30。[E1]"}]
    assert [(item["ref"], item["row_count"], item["columns"]) for item in basis["sources"]] == [
        ("source:orders:v1", 6, ["order_id", "order_date", "amount"])], "审核同时看到来源概况"

    view = request_answer(app, session, result["request_id"])
    ref = packet(app.transport.sent, 1, "c1")["results"][0]["ref"]
    assert (view["products"], view["citations"], view["review"]) == ([ref], {"p1": ref}, {"state": "passed", "withheld": 0})
    assert view["product_views"][0]["kind"] == "summary" and view["body"] == GOOD.split("\n")[0]
    assert read_events(app.store, session)[-1]["payload"] == {
        "state": "committed", "reason": None, "answer_id": result["answer_id"]}


@pytest.mark.parametrize("unavailable", ["result", "format"])
def test_review_is_not_dispatched_when_no_declared_subject_can_be_delivered(app, unavailable):
    session = orders(app)
    if unavailable == "result":
        first = lambda _: tool("preview", "inspect", kind="source", ref="source:orders:v1", limit=1)
        draft = handoff("结果见这一项。[[p99]]", {"kind": "value", "ref": "p99", "block": "b1"})
    else:
        first = lambda _: tool("table", "run_analysis", mode="python", code="emit_table('table', data('orders'))",
                               inputs=[{"name": "orders", "ref": "source:orders:v1"}])
        draft = handoff("", {"kind": "file", "ref": "p1", "format": "xlsx"})
    app.transport.steps[:] = [first, lambda _: final(draft)]
    run = submit_request(app, session, "请交付所求结果。")
    [first_call, second_call] = list_model_calls(app.store, session, run["request_id"])
    assert first_call["purpose"] == second_call["purpose"] == "analysis"
    assert len(app.transport.sent) == 2
    assert (run["state"], run["review"], run["delivery"]) == ("committed", "not_dispatched", "none"), run
    stored = read_attempt(app.store, run["attempt_id"])["facts"]["review"]
    assert (stored["call_id"], stored["reason"]) == (None, "no_eligible_candidate")
    answer = request_answer(app, session, run["request_id"])
    assert answer["products"] == [] and answer["items"][0]["state"] == "missing"


def test_bad_citation_withholds_only_the_dependent_block(app):
    session = orders(app)
    candidate = "有效 5 个，缺失 1 个。[[p1]]\n\nP75 是 99。[[p9]]\n\n同比是与上年同期相比的指标。\n<!--claims:new-->"
    app.transport.steps[:] = [distribute(), lambda body: final(candidate), lambda body: verdict("b1", "b3")]
    result = submit_request(app, session, QUESTION)
    view = request_answer(app, session, result["request_id"])
    assert [block["id"] for block in view["blocks"]] == ["b1", "b3"]
    assert view["blocks"][0]["text"] == "有效 5 个，缺失 1 个。[[p1]]"
    assert "同比是与上年同期相比" in view["body"] and "99" not in view["body"]
    assert "有 1 段内容经核对未保留" in view["body"], "坏引用块不送审，也不需要裁决"
    assert (view["delivery"], view["status"], len(view["products"])) == ("partial", "complete", 1)
    assert view["review"] == {"state": "passed", "withheld": 1}
    assert purposes(app, session) == AUDITED, "沿用同一次审核"


def test_review_rulings_rewrite_or_withhold_blocks(app):
    session = orders(app)
    app.transport.steps[:] = [distribute(), lambda body: final("P75 是 99。[[p1]]\n<!--claims:new-->"),
                              lambda body: verdict("b1", action="remove")]
    removed = submit_request(app, session, QUESTION)
    view = request_answer(app, session, removed["request_id"])
    assert (view["blocks"], view["delivery"], view["status"]) == ([], "partial", "complete")
    assert view["body"] == "答复正文经核对未保留。" and len(view["products"]) == 1, "错值不成事实，原件仍可核"

    other = orders(app)
    app.transport.steps[:] = [distribute("d1"), lambda body: final(handoff("不受限制。本表 5 个有效金额的 P75 为 30 [[p1]]，不外推到其他期间。",
                                                                          {"kind": "summary", "block": "b1", "ref": "p1"})),
                              lambda body: verdict("b1", action="limit",
                                                   text="本表 5 个有效金额的 P75 为 30 [E1]，不外推到其他期间。")]
    limited = submit_request(app, other, QUESTION)
    view = request_answer(app, other, limited["request_id"])
    assert view["blocks"][0]["action"] == "limit"
    assert view["blocks"][0]["text"] == "本表 5 个有效金额的 P75 为 30 [[p1]]，不外推到其他期间。", "证据短号换回作者引用"
    assert view["delivery"] == "full"


FAILED_REVIEWS = [
    ("timeout", lambda body: TransportError("timeout")),
    ("unparsable", lambda body: final("我觉得大体可以。")),
    ("truncated", lambda body: sse(text='{"verdicts": [{"id": "b1", "action": "k', finish="length")),
    ("no-ruling", lambda body: verdict()),
]


@pytest.mark.parametrize("name,reply", FAILED_REVIEWS)
def test_failed_review_delivers_only_registered_products(app, name, reply):
    session = orders(app)
    app.transport.steps[:] = [distribute(), lambda body: final(GOOD), reply]
    result = submit_request(app, session, QUESTION)
    assert (result["state"], result["stop_reason"], result["delivery"]) == ("committed", "review_unavailable", "partial")
    view = request_answer(app, session, result["request_id"])
    assert (view["status"], view["blocks"], len(view["products"])) == ("review_incomplete", [], 1)
    assert view["products"][0].startswith("result:") and view["body"].startswith("计算已完成，分析审核未完成。")
    assert "10/20/30" not in view["body"], "未经审核的正文不可见"
    assert purposes(app, session) == AUDITED and result["executions"] == 1, "实际派发一次，无自动复审或重算"


def test_failed_review_without_eligible_products_reports_the_failure(app):
    session = orders(app)
    app.transport.steps[:] = [lambda body: tool("c1", "inspect", kind="source", ref="source:orders:v1", limit=10),
                              lambda body: final("第一行金额 100 元。\n<!--claims:new-->"),
                              lambda body: TransportError("timeout")]
    result = submit_request(app, session, "第一行是什么")
    assert (result["state"], result["stop_reason"], result["answer_id"]) == ("failed", "review_unavailable", None)
    assert request_answer(app, session, result["request_id"]) is None and answer_rows(app) == 0
    assert read_run(app, result["attempt_id"])["stage"] == "failed"
    tail = [(event["kind"], event["payload"]) for event in read_events(app.store, session)[-2:]]
    assert tail == [("progress", {"stage": "review_failed", "reason": "timeout"}),
                    ("turn_ended", {"state": "failed", "reason": "review_unavailable", "detail": "timeout"})]


def test_hard_stop_before_review_delivers_eligible_products_through_the_same_entry(app):
    session = orders(app)
    app.budget = Budget(max_calls=3, reserve_calls=0)
    app.transport.steps[:] = [distribute("c1"), distribute("c2"), lambda body: final(GOOD), lambda body: final("不应发出")]
    result = submit_request(app, session, QUESTION)
    assert (result["state"], result["stop_reason"], result["calls"], result["executions"]) == (
        "committed", "budget_exhausted", 3, 1)
    view = request_answer(app, session, result["request_id"])
    assert (view["status"], view["delivery"], view["blocks"], len(view["products"])) == ("stopped", "partial", [], 1)
    assert "运行已停止（budget_exhausted）" in view["body"] and "10/20/30" not in view["body"]
    assert len(app.transport.sent) == 3, "停止生效后新增派发为零"
    assert read_run(app, result["attempt_id"])["stage"] == "committed"


def test_cancel_order_against_commit(app):
    session = orders(app)
    app.hooks["before_review"] = lambda attempt: cancel_attempt(app, attempt["attempt_id"])
    app.transport.steps[:] = [distribute(), lambda body: final(GOOD), lambda body: verdict("b1")]
    early = submit_request(app, session, QUESTION)
    assert (early["state"], early["stop_reason"], early["answer_id"]) == ("cancelled", "cancelled", None)
    assert len(app.transport.sent) == 2 and answer_rows(app) == 0, "取消先生效时审核派发为零"
    assert request_answer(app, session, early["request_id"]) is None
    assert read_events(app.store, session)[-1]["payload"]["state"] == "cancelled"

    other, seen, applied = orders(app), [], []
    app.hooks["before_review"] = lambda attempt: seen.append(attempt["attempt_id"])

    def late_reply(body):  # 审核回包在途时取消到达
        applied.append(cancel_attempt(app, seen[0]))
        return verdict("b1")

    app.transport.steps[:] = [distribute("d1"), lambda body: final(GOOD), late_reply]
    late = submit_request(app, other, QUESTION)
    assert applied == [{"attempt_id": seen[0], "state": "cancelled", "applied": True, "answer_id": None}]
    assert (late["state"], late["answer_id"]) == ("cancelled", None)
    assert purposes(app, other) == AUDITED, "在途回报按原尝试记录，但不取得提交资格"
    assert answer_rows(app) == 0 and request_answer(app, other, late["request_id"]) is None

    third = orders(app)
    app.hooks["before_review"] = None
    app.hooks["before_commit"] = lambda attempt: cancel_attempt(app, attempt["attempt_id"])
    app.transport.steps[:] = [distribute("e1"), lambda body: final(GOOD), lambda body: verdict("b1")]
    reviewed = submit_request(app, third, QUESTION)
    assert (reviewed["state"], reviewed["answer_id"]) == ("cancelled", None) and answer_rows(app) == 0

    fourth = orders(app)
    app.hooks.clear()
    app.transport.steps[:] = [distribute("f1"), lambda body: final(GOOD), lambda body: verdict("b1")]
    done = submit_request(app, fourth, QUESTION)
    sent = len(app.transport.sent)
    repeat = cancel_attempt(app, done["attempt_id"])
    assert repeat == {"attempt_id": done["attempt_id"], "state": "committed", "applied": False,
                      "answer_id": done["answer_id"]}, "提交先成功：之后的取消只返回同一正式身份"
    assert cancel_attempt(app, done["attempt_id"]) == repeat
    assert answer_rows(app) == 1 and len(app.transport.sent) == sent
    assert request_answer(app, fourth, done["request_id"])["answer_id"] == done["answer_id"]


def test_lost_notification_reads_back_the_same_identity(app):
    session = orders(app)

    def lost(attempt):
        raise RuntimeError("提交通知丢失")

    app.hooks["after_commit"] = lost
    app.transport.steps[:] = [distribute(), lambda body: final(GOOD), lambda body: verdict("b1")]
    # 事务已成功、通知丢失：调用方按请求身份读回同一正式答复，不把它显示成保存失败
    result = submit_request(app, session, QUESTION, request_id="req_lost")
    state = request_state(app, "req_lost")
    view = request_answer(app, session, "req_lost")
    assert (result["state"], result["answer_id"], state["answer_id"]) == (
        "committed", view["answer_id"], view["answer_id"])
    assert read_events(app.store, session)[-1]["payload"]["state"] == "committed"
    assert "10/20/30" in view["body"] and read_run(app, state["attempt_id"])["stage"] == "committed"

    app.hooks.clear()
    sent = len(app.transport.sent)
    resent = submit_request(app, session, QUESTION, request_id="req_lost")
    assert (resent["attempt_id"], resent["answer_id"]) == (state["attempt_id"], state["answer_id"])
    assert len(app.transport.sent) == sent and answer_rows(app) == 1, "重送零新增派发、零第二份答复"
    with pytest.raises(Conflict):
        submit_request(app, session, "换个问法", request_id="req_lost")
    assert session_answers(app, session) == [{**session_answers(app, session)[0], "answer_id": view["answer_id"]}]


def test_commit_storage_failure_keeps_the_candidate_internal(app, monkeypatch):
    def broken(store, answer, expected_state):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(_publish, "commit_answer", broken)
    session = orders(app)
    app.transport.steps[:] = [distribute(), lambda body: final(GOOD), lambda body: verdict("b1")]
    result = submit_request(app, session, QUESTION)
    assert (result["state"], result["stop_reason"], result["answer_id"]) == ("failed", "commit_failed", None)
    assert request_answer(app, session, result["request_id"]) is None and answer_rows(app) == 0
    facts = read_attempt(app.store, result["attempt_id"])["facts"]
    assert facts["candidate"]["body"].startswith("金额有效 5 个"), "未提交的候选只有内部记录"
    assert read_events(app.store, session)[-1]["payload"]["state"] == "failed"


def test_revocation_narrows_before_commit_and_preserves_after_commit(app):
    session = orders(app)
    app.hooks["before_commit"] = lambda attempt: revoke_source(app, session, "source:orders:v1")
    app.transport.steps[:] = [distribute(), lambda body: final(GOOD), lambda body: verdict("b1")]
    result = submit_request(app, session, QUESTION)
    view = request_answer(app, session, result["request_id"])
    assert (result["state"], view["delivery"], view["blocks"], view["products"]) == ("committed", "none", [], [])
    assert "10/20/30" not in view["body"] and "已不可读" in view["body"]
    assert purposes(app, session) == AUDITED, "审后失效沿原审核收窄，无第二次语义审核"

    other = orders(app)
    app.hooks.clear()
    app.transport.steps[:] = [distribute("d1"),
                              lambda body: final("有效 5 个。[[p1]]\n\n同比是与上年同期相比。\n<!--claims:new-->"),
                              lambda body: verdict("b1", "b2")]
    done = submit_request(app, other, QUESTION)
    before = request_answer(app, other, done["request_id"])
    assert len(before["blocks"]) == 2 and before["redacted"] is False
    revoke_source(app, other, "source:orders:v1")
    after = request_answer(app, other, done["request_id"])
    assert not after["redacted"] and after["products"] == before["products"]
    assert after["blocks"] == before["blocks"] and after["body"] == before["body"]
    assert read_run(app, done["attempt_id"])["answer_id"] == before["answer_id"]


def test_corrupt_result_before_commit_never_enters_the_formal_answer(app):
    session = orders(app)

    def damage(_):
        ref = packet(app.transport.sent, 1, "c1")["results"][0]["ref"]
        digest = read_result(app.store, ref)["artifact_sha"]
        (app.store.root / "artifacts" / digest[:2] / digest).write_bytes(b"corrupt")

    app.hooks["before_commit"] = damage
    app.transport.steps[:] = [distribute(), lambda _: final(GOOD), lambda _: verdict("b1")]
    run = submit_request(app, session, QUESTION)
    stored = read_request_answer(app.store, run["request_id"])
    cold = request_answer(create_app(app.store.root, app.config_dir), session, run["request_id"])
    assert purposes(app, session) == AUDITED
    assert run["delivery"] == stored["delivery"] == cold["delivery"] == "none"
    assert stored["products"] == stored["blocks"] == cold["products"] == cold["blocks"] == []


@pytest.mark.parametrize("history_ref", [False, True])
def test_verbatim_read_back_has_zero_audit_and_keeps_the_original_products(app, history_ref):
    session = orders(app)
    app.transport.steps[:] = [distribute(), lambda body: final(GOOD), lambda body: verdict("b1")]
    first = submit_request(app, session, QUESTION)
    original = request_answer(app, session, first["request_id"])

    def read_back(body):
        assert f"answer:{original['answer_id']}" in body["messages"][-1]["content"], "视图给出可读回的正式答复"
        return tool("r1", "inspect", kind="answer", ref=f"answer:{original['answer_id']}")

    # 真实模型可能沿原答作者引用，也可能照抄规范历史中的精确结果引用。
    ref = original["products"][0] if history_ref else "p1"
    body = GOOD_BODY.replace("[[p1]]", f"[{ref}]") if history_ref else GOOD_BODY
    candidate = handoff(body, {"kind": "summary", "block": "b1", "ref": ref}, claim="none")
    app.transport.steps[:] = [read_back, lambda body: final(candidate)]
    before = len(app.transport.sent)
    follow = submit_request(app, session, "把刚才那份结果再给我一次")
    assert (follow["state"], follow["review"], follow["executions"]) == ("committed", "none", 0)
    assert follow["answer_id"] != original["answer_id"] and len(app.transport.sent) == before + 2, "读回零审核、零重算"
    view = last_packet(app.transport.sent, "r1")
    assert (view["answer_id"], view["body"], view["citations"]) == (
        original["answer_id"], original["body"], original["citations"])
    assert [item["ref"] for item in view["products"]] == original["products"]
    again = request_answer(app, session, follow["request_id"])
    assert again["delivery"] == "full"
    assert (again["blocks"][0]["refs"], again["products"], again["citations"]) == (
        original["products"], original["products"], original["citations"]), "沿用的引用对应到原产物"
    assert again["review"] == {"state": "none", "withheld": 0} and again["redacted"] is False
    text = read_history(app.store, session)[-1]["message"]["content"]
    assert "[[" not in text and f"[{original['products'][0]}]" in text, "进入历史的是实际结果引用"


def test_exact_readback_keeps_local_alias_when_an_older_answer_used_it_for_another_result(app):
    session = orders(app)
    app.transport.steps[:] = [distribute(), lambda _: final(GOOD), lambda _: verdict("b1")]
    first = submit_request(app, session, QUESTION)
    older = request_answer(app, session, first["request_id"])
    prior = older["citations"]["p1"]
    # The new result owns p1. The older result is cited under a different local alias.
    app.transport.steps[:] = [distribute("r2"), lambda _: final(handoff(
        f"本次有效 5 个。[[p1]]\n\n上次同为 5 个。[{prior}]",
        {"kind": "summary", "ref": "p1"}, {"kind": "summary", "ref": prior})), lambda _: verdict("b1", "b2")]
    second = submit_request(app, session, "重新计算并和上一轮比较。")
    original = request_answer(app, session, second["request_id"])
    assert len(original["products"]) == 2 and original["citations"]["p1"] != prior
    app.transport.steps[:] = [
        lambda _: tool("view", "inspect", kind="answer", ref="answer:" + original["answer_id"]),
        lambda _: final(handoff(original["body"], *({"kind": "summary", "ref": ref}
                             for ref in original["products"]), claim="none"))]
    replay = submit_request(app, session, "原样复述上轮。")
    assert replay["review"] == "none" and replay["executions"] == 0
    actual = request_answer(app, session, replay["request_id"])
    assert actual["body"] == original["body"] and actual["citations"] == original["citations"]


def test_read_back_with_new_claims_is_audited_against_the_carried_products(app):
    session = orders(app)
    app.transport.steps[:] = [distribute(), lambda body: final(GOOD), lambda body: verdict("b1")]
    first = submit_request(app, session, QUESTION)
    original = request_answer(app, session, first["request_id"])
    app.transport.steps[:] = [
        lambda body: tool("r1", "inspect", kind="answer", ref=f"answer:{original['answer_id']}"),
        lambda body: final("P75 是 30，建议下周重点看高价订单。[[p1]]\n<!--claims:new-->"),
        lambda body: verdict("b1")]
    second = submit_request(app, session, "结合上一答给个建议")
    assert (second["state"], second["review"], second["executions"]) == ("committed", "passed", 0), "新建议审核一次，零重算"
    basis = json.loads(app.transport.sent[-1]["body"]["messages"][1]["content"])
    assert (basis["citations"], basis["evidence"][0]["id"], basis["evidence"][0]["reused"]) == (
        {"p1": "E1"}, "E1", "此前已发布的结果，本轮按原身份读回"), "审核看到沿用的旧产物"
    view = request_answer(app, session, second["request_id"])
    assert (view["products"], view["citations"]) == (original["products"], original["citations"])


def test_omitted_handoff_after_exact_old_result_read_is_repaired_before_review(app):
    session = orders(app)
    app.transport.steps[:] = [distribute(), lambda _: final(GOOD), lambda _: verdict("b1")]
    first = submit_request(app, session, QUESTION)
    original = request_answer(app, session, first["request_id"])
    [ref] = original["products"]

    def repair(body):
        assert_missing_handoff(body)
        return final(handoff(f"El percentil 75 es 30. [{ref}]", {"kind": "summary", "ref": ref, "block": "b1"}))

    def audit(body):
        evidence = json.loads(body["messages"][-1]["content"])["evidence"]
        assert [entry["ref"] for entry in evidence] == [ref]
        return verdict("b1")

    app.transport.steps[:] = [
        lambda _: tool("old", "inspect", kind="result", ref=ref),
        lambda _: final("El percentil 75 es 30."),
        repair,
        audit,
    ]
    follow = submit_request(app, session, "Repite en español el percentil 75 del resultado guardado.")
    calls = list_model_calls(app.store, session, follow["request_id"])
    assert [call["purpose"] for call in calls] == ["analysis", "analysis", "analysis", "review"]
    assert (follow["state"], follow["executions"], follow["review"]) == ("committed", 0, "passed")
    delivered = request_answer(app, session, follow["request_id"])
    assert delivered["products"] == [ref] and "El percentil 75 es 30." in delivered["body"]


def test_empty_exact_readback_repairs_the_text_association_without_review(app):
    session = orders(app)
    app.transport.steps[:] = [distribute(), lambda _: final(GOOD), lambda _: verdict("b1")]
    original = request_answer(app, session, submit_request(app, session, QUESTION)["request_id"])
    text_item = {"kind": "text", "block": "b1"}
    app.transport.steps[:] = [
        lambda _: tool("old", "inspect", kind="answer", ref=f"answer:{original['answer_id']}"),
        lambda _: final(handoff("", text_item, claim="none")),
        lambda _: final(handoff(original["body"], text_item, dict(kind="summary", ref="p1"), claim="none")),
    ]
    run = submit_request(app, session, f"原样读回答复 answer:{original['answer_id']}。")
    answer = request_answer(app, session, run["request_id"])
    assert (answer["body"], answer["products"], answer["delivery"]) == (original["body"], original["products"], "full")
    assert run["executions"] == 0
    assert [row["purpose"] for row in list_model_calls(app.store, session, run["request_id"])] == ["analysis"] * 3


def test_located_history_pages_reuse_original_answer_and_respect_revocation(app):
    session = orders(app)
    app.transport.steps[:] = [distribute(), lambda _: final(GOOD), lambda _: verdict("b1")]
    seed = submit_request(app, session, QUESTION)
    original = request_answer(app, session, seed["request_id"])

    def located():
        [candidate] = last_packet(app.transport.sent, "locate")["candidates"]
        assert candidate["request_id"] == seed["request_id"]
        return candidate

    def user_page(_):
        return tool("question", "inspect", kind="history", ref=located()["history_ref"], max_chars=10)

    def first_page(_):
        question = last_packet(app.transport.sent, "question")
        assert (question["content"], question["next_offset"]) == (QUESTION[:10], 10)
        return tool("first", "inspect", kind="history", ref=located()["answer_history_ref"], max_chars=8)

    def second_page(_):
        page = last_packet(app.transport.sent, "first")
        assert page["body"] == GOOD_BODY[:8] and page["answer_id"] == original["answer_id"]
        return tool("second", "inspect", kind="history", ref=page["history_ref"], offset=page["next_offset"])

    def repeat(_):
        pages = [last_packet(app.transport.sent, call_id) for call_id in ("first", "second")]
        assert pages[-1]["next_offset"] is None
        return final(handoff("".join(page["body"] for page in pages), {"kind": "summary", "ref": "p1"}, claim="none"))

    app.transport.steps[:] = [
        lambda _: tool("locate", "inspect", kind="history", query="标准分析"),
        user_page, first_page, second_page, repeat,
    ]
    follow = submit_request(app, session, "定位先前问题，再原样读回当时正式答复。")
    answer = request_answer(app, session, follow["request_id"])
    assert answer["body"] == GOOD_BODY and answer["products"] == original["products"]
    assert follow["executions"] == 0 and follow["review"] == "none"
    ref = located()["answer_history_ref"]

    other = open_session(app)
    app.transport.steps[:] = [lambda _: tool("other", "inspect", kind="history", ref=ref),
                              lambda _: final("没有可读的答复。<!--claims:none-->")]
    submit_request(app, other, "能读到原答吗？")
    assert last_packet(app.transport.sent, "other")["error"] == "Unavailable"

    revoke_source(app, session, "source:orders:v1")
    app.transport.steps[:] = [lambda _: tool("revoked", "inspect", kind="history", ref=ref),
                              lambda _: final("已失权。<!--claims:none-->")]
    result = submit_request(app, session, "再核该历史位置的状态。")
    page = last_packet(app.transport.sent, "revoked")
    assert "10/20/30" in json.dumps(page) and not page.get("withheld")
    assert result["review"] == "none" and result["executions"] == 0


@pytest.mark.parametrize("compact", [False, True])
def test_both_handoffs_publish_the_same_typed_chart_and_file(app, compact):
    session = orders(app)

    def author(packet):
        reports = json.loads(packet["messages"][-1]["content"])["results"]
        refs = {item["kind"]: item["ref"] for item in reports}
        items = [
            {"id": "item1", "label": "订单表", "kind": "table", "required": True, "ref": refs["table"]},
            {"id": "item2", "label": "订单折线", "kind": "chart", "required": True, "ref": refs["chart"],
             "chart_kind": "line", "block": "b2"},
            {"id": "item3", "label": "表格 CSV", "kind": "file", "required": True, "ref": refs["table"], "format": "csv"},
        ]
        envelope = {"claim": "new", "items": items}
        if compact:
            envelope["version"] = 2
            for item in items:
                item.pop("id")
            items[1].pop("block")
        return final("订单表 [[p1]]。\n\n每日折线 [[p2]]。\n" +
                     f"<!--handoff:{json.dumps(envelope, ensure_ascii=False)}-->")

    def audit(packet):
        basis = json.loads(packet["messages"][-1]["content"])
        assert [item["id"] for item in basis["items"]] == ["item1", "item2", "item3"]
        assert basis["items"][1]["block"] == "b2" and basis["items"][1]["chart_kind"] == "line"
        return verdict("b1", "b2", "b3")

    app.transport.steps[:] = [
        lambda _: tool("trend", "run_analysis", mode="python", inputs=[{"name": "t", "ref": "source:orders:v1"}],
                       code="f=data('t').groupby('order_date', as_index=False)['amount'].sum(); "
                            "emit_table('daily', f); emit_chart('trend', table='daily', kind='line', x='order_date', y='amount')"),
        author, audit,
    ]
    state = submit_request(app, session, "给每日订单表、折线与 CSV")
    answer = request_answer(app, session, state["request_id"])
    assert state["delivery"] == "full" and purposes(app, session) == AUDITED
    assert [(item["kind"], item["state"]) for item in answer["items"]] == [
        ("table", "delivered"), ("chart", "delivered"), ("file", "delivered")]
    [table, chart] = answer["products"]
    assert table == answer["items"][2]["ref"] and chart == answer["items"][1]["ref"]


def _registered_chart_and_verbatim_readback(app):
    session = orders(app)
    chart = lambda _: tool(
        "trend", "run_analysis", mode="python", inputs=[{"name": "t", "ref": "source:orders:v1"}],
        code="f=data('t').groupby('order_date', as_index=False)['amount'].sum(); "
             "emit_table('daily', f); emit_chart('trend', table='daily', kind='line', x='order_date', y='amount')")
    original_body = "原有业务值和表在这里 [[p1]]。\n\n折线见 [[p2]]。"
    app.transport.steps[:] = [chart, lambda _: final(handoff(original_body, {"kind": "table", "ref": "p1"},
        {"kind": "chart", "ref": "p2", "block": "b2", "chart_kind": "line"})), lambda _: verdict("b1", "b2")]
    initial = submit_request(app, session, "交付表和折线")
    saved = request_answer(app, session, initial["request_id"])
    table_ref, chart_ref = saved["products"]

    def candidate(body):
        return handoff(body, {"kind": "table", "ref": table_ref},
                       {"kind": "chart", "ref": chart_ref, "block": "b1", "chart_kind": "line"}, claim="none")

    app.transport.steps[:] = [
        lambda _: tool("history", "inspect", kind="answer", ref="answer:" + saved["answer_id"]),
        lambda _: final(candidate(original_body))]
    verbatim = submit_request(app, session, "请原样读回")
    recovered = request_answer(app, session, verbatim["request_id"])
    assert (verbatim["review"], verbatim["executions"], recovered["delivery"]) == ("none", 0, "full")
    assert recovered["body"] == saved["body"] and recovered["products"] == saved["products"]
    return session, saved, candidate


@pytest.mark.parametrize("long_body_refs", [True, False])
def test_formal_chart_readback_aligns_precise_handoff_and_audits_english_revision(app, long_body_refs):
    session, saved, candidate = _registered_chart_and_verbatim_readback(app)
    table_ref, chart_ref = saved["products"]
    table_cite, chart_cite = (f"[{table_ref}]", f"[{chart_ref}]") if long_body_refs else ("[[p1]]", "[[p2]]")
    app.transport.steps[:] = [lambda _: final(candidate(
        f"See the original table {table_cite}.\n\nSee the unchanged line chart {chart_cite}.")), lambda _: verdict("b1", "b2")]
    revision = submit_request(app, session, "Restate the result and chart in English.")
    translated = request_answer(app, session, revision["request_id"])
    assert (revision["review"], revision["executions"], translated["delivery"]) == ("passed", 0, "full")
    assert translated["products"] == saved["products"]
    calls = list_model_calls(app.store, session, request_id=revision["request_id"])
    assert [call["purpose"] for call in calls] == ["analysis", "review"]


def test_web_submits_reads_progress_and_reads_back_the_formal_answer(app):
    session = orders(app)
    app.transport.steps[:] = [distribute(), lambda body: final(GOOD), lambda body: verdict("b1")]
    server, _ = Web(app).listen(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = admitted_client(server)
    try:
        started = client.post(f"/api/sessions/{session}/requests", json={"question": QUESTION}).json()
        assert started["state"] == "queued" and started["attempt_id"]
        request_id = started["request_id"]
        state = {}
        for _ in range(400):  # 通知只负责刷新；这里按身份回读直到终态
            state = client.get(f"/api/requests/{request_id}").json()
            if state["state"] == "committed":
                break
            time.sleep(0.05)
        assert (state["state"], state["review"], state["answer_id"]) == ("committed", "passed", state["answer_id"])
        answer = client.get(f"/api/requests/{request_id}/answer", params={"session_id": session}).json()["answer"]
        assert answer["answer_id"] == state["answer_id"] and "10/20/30" in answer["body"]
        run = client.get(f"/api/runs/{state['attempt_id']}").json()
        assert (run["stage"], run["dispatches"], run["executions"]) == ("committed", 3, 1)
        for _ in range(100):
            events = client.get(f"/api/sessions/{session}/events", params={"after": "0"}).json()
            if events and events[-1]["kind"] == "turn_ended":
                break
            time.sleep(0.02)
        assert [event["kind"] for event in events][-2:] == ["answer_committed", "turn_ended"]
        assert client.get(f"/api/requests/{request_id}/answer").status_code == 400
        assert client.post(f"/api/sessions/{session}/requests", json={"question": " "}).status_code == 400
        cancelled = client.post(f"/api/attempts/{state['attempt_id']}/cancel").json()
        assert (cancelled["applied"], cancelled["answer_id"]) == (False, state["answer_id"])
    finally:
        client.close()
        server.shutdown()
        server.server_close()

@pytest.mark.parametrize("mixed", [False, True])
def test_previous_local_number_requires_exact_identity_before_single_review(app, mixed):
    sid = orders(app)
    app.transport.steps[:] = [distribute(), lambda _: final(GOOD), lambda _: verdict("b1")]
    prior = submit_request(app, sid, QUESTION)
    [ref] = request_answer(app, sid, prior["request_id"])["products"]

    def draft(identity, marker):
        return final("上次的 P75 是 30。" + marker + '\n<!--handoff:' + json.dumps({
            "version": 2, "claim": "new", "items": [{"label": "P75", "ref": identity}]}) + '-->')

    def correct(body):
        assert "本轮没有登记或读回这个短号" in body["messages"][-1]["content"]
        return draft(ref, f"[{ref}]")

    marker = f"[{ref}] [[p3]]" if mixed else "[[p1]]"
    app.transport.steps[:] = [lambda _: draft("p3" if mixed else "p1", marker), correct, lambda _: verdict("b1")]
    result = submit_request(app, sid, "上轮金额的第 75 百分位是多少？")
    assert (result["review"], result["executions"], result["delivery"]) == ("passed", 0, "full")
    assert request_answer(app, sid, result["request_id"])["products"] == [ref]
    assert [c["purpose"] for c in list_model_calls(app.store, sid, request_id=result["request_id"])] == [
        "analysis", "analysis", "review"]
