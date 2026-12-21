"""T13：必要确认。宿主只核结构、真实绑定与恢复状态；题义由模型负责。

样例取自设计文档：金额 120、券成本 20、渠道费 15。两项都扣净额 85，仅扣券成本 100。
"""

from contextlib import closing
import json
import sqlite3
import threading
import time
from urllib.parse import quote

import pytest
from conftest import admitted_client, final, last_packet, tool, verdict, LEDGER, ledger
from data_kratos.app import create_app
from data_kratos.clients.web import Web
from data_kratos.contracts.errors import Conflict, Denied, Invalid, KratosError
from data_kratos.llm.api import sse
from data_kratos.publication.api import REVIEW_SYSTEM
from data_kratos.read.api import pending_card, read_run, request_answer
from data_kratos.runtime import api as runtime
from data_kratos.runtime.api import (Budget, answer_confirmation, cancel_attempt, open_session, replace_source_version,
                                     request_state, resume_confirmation, revoke_source, submit_request, upload_source)
from data_kratos.storage import _run as stored_runs
from data_kratos.storage.api import (list_model_calls, read_attempt, read_card, read_events, read_history,
                                     request_attempts, session_run_lock)

LEDGER_V2 = b"item,value\namount,200\ncoupon,20\nchannel_fee,15\n"
ASK = {"subjects": ["source:ledger:v1"],
       "questions": [{"id": "cost", "question": "净额要扣哪些成本？", "impact": "券成本与渠道费都扣得 85，仅扣券成本得 100",
                      "options": [{"id": "both", "label": "券成本与渠道费都扣"}, {"id": "coupon", "label": "仅扣券成本"}]}]}
BOTH = [{"id": "cost", "option_id": "both"}]
COUPON = [{"id": "cost", "option_id": "coupon"}]
FINAL_85 = lambda body: final("两项都扣，净额为 85 元。[[p1]]\n<!--claims:new-->")


def compute_arguments(subtract=("coupon", "channel_fee"), ref="source:ledger:v1"):
    code = "ledger = data('ledger')\nvalues = dict(zip(ledger['item'], ledger['value']))\nnet = values['amount']\n"
    code += "".join(f"net = net - values['{name}']\n" for name in subtract)
    return {"mode": "python", "inputs": [{"name": "ledger", "ref": ref}],
            "code": code + "emit_value('net', int(net), unit='元', label='净额', scope='amount 减去所扣成本')\n"}


def compute(call_id="c1", **kwargs):
    return lambda body: tool(call_id, "run_analysis", **compute_arguments(**kwargs))


def waiting_for(app, question="算一下这笔的净额。"):
    """模型对一个未定口径提问：原尝试进入待答，原调用带卡身份闭合。"""
    session = ledger(app)
    app.transport.steps[:] = [lambda body: tool("a1", "ask_user", **ASK)]
    waiting = submit_request(app, session, question)
    assert waiting["state"] == "awaiting_confirmation" and waiting["card_id"]
    return session, waiting


def card_states(app):
    with closing(sqlite3.connect(app.store.root / "kratos.db")) as conn:
        return conn.execute("SELECT state, COUNT(*) FROM cards GROUP BY state").fetchall()


def history_packet(app, session, call_id):
    """持久历史里发给 ``call_id`` 的回包；挂起时回包要到续跑才派发，但已按原调用闭合。"""
    rows = [row["message"] for row in read_history(app.store, session) if row["message"].get("tool_call_id") == call_id]
    assert rows, f"历史里没有 {call_id} 的回包"
    return json.loads(rows[-1]["content"])


def net_value(app, session, request_id):
    return request_answer(app, session, request_id)["product_views"][0]["meta"]["value"]


def test_explicit_caliber_runs_without_a_card(app):
    session = ledger(app)
    app.transport.steps[:] = [compute(), FINAL_85, lambda body: verdict("b1")]
    result = submit_request(app, session, "算一下这笔的净额：券成本和渠道费两项都扣。")
    assert (result["state"], result["card_id"], result["executions"]) == ("committed", None, 1)
    assert net_value(app, session, result["request_id"]) == 85 and card_states(app) == []
    assert sum(t["function"]["name"] == "ask_user" for t in app.transport.sent[0]["body"]["tools"]) == 1
    assert "confirmation" not in review_basis(app, 2), "没有确认卡的请求，审核依据不带确认"


def review_basis(app, index):
    """第 index 次派发若是审核，取其依据（审核输入的用户消息）。"""
    body = app.transport.sent[index]["body"]
    assert body["messages"][0] == {"role": "system", "content": REVIEW_SYSTEM}
    return json.loads(body["messages"][-1]["content"])


@pytest.mark.parametrize("timeout_s", [None, 300.0])
def test_single_question_resumes_the_same_attempt_once(app, data_dir, config_dir, monkeypatch, timeout_s):
    app.budget = Budget(timeout_s=timeout_s)
    session, waiting = waiting_for(app)
    question = ASK["questions"][0]
    card = pending_card(app, waiting["attempt_id"])
    assert (card["card_id"], card["questions"], card["subjects"]) == (waiting["card_id"], [question], ["source:ledger:v1"])
    closed = history_packet(app, session, "a1")
    assert (closed["status"], closed["card_id"], closed["questions"]) == ("awaiting_confirmation", waiting["card_id"], [question])
    stored = read_card(app.store, waiting["card_id"])
    assert stored["state"] == "pending" and stored["frozen"]["remaining_calls"] == 11, "待答时冻结剩余模型调用"
    events = read_events(app.store, session)
    assert [(event["kind"], event["payload"].get("stage")) for event in events] == [
        ("progress", "queued"), ("progress", "processing"), ("progress", "awaiting_confirmation"), ("confirmation_required", None)]
    assert events[-1]["payload"] == {"card_id": waiting["card_id"], "questions": [question]}
    assert read_run(app, waiting["attempt_id"])["stage"] == "awaiting_confirmation"
    assert request_answer(app, session, waiting["request_id"]) is None, "待答时没有正式答复"

    reopened = create_app(data_dir, config_dir, transport=app.transport)  # 重启后仍按原身份恢复
    monkeypatch.setattr(runtime, "time", lambda: 2_000_000_000.0)
    app.transport.steps[:] = [compute(), FINAL_85, lambda body: verdict("b1")]
    done = answer_confirmation(reopened, session, waiting["card_id"], BOTH)
    assert (done["state"], done["attempt_id"], done["number"], done["executions"]) == ("committed", waiting["attempt_id"], 1, 1)
    assert net_value(reopened, session, waiting["request_id"]) == 85
    resumed = read_attempt(reopened.store, waiting["attempt_id"])["facts"]
    if timeout_s is None:
        assert stored["frozen"]["remaining_seconds"] is None and resumed.get("deadline_epoch") is None
    else:
        assert resumed["deadline_epoch"] == 2_000_000_000.0 + stored["frozen"]["remaining_seconds"], "待答时间不计入运行时限"
    calls = list_model_calls(reopened.store, session, request_id=waiting["request_id"])
    assert [(call["purpose"], call["attempt_id"] == waiting["attempt_id"]) for call in calls] == [
        ("analysis", True), ("analysis", True), ("analysis", True), ("review", True)], "续跑沿用原请求余量，同一尝试"
    view = app.transport.sent[1]["body"]["messages"]
    assert view[-2]["tool_call_id"] == "a1" and json.loads(view[-2]["content"]) == closed, "原调用回包按原身份送回同一循环"
    assert view[-1]["role"] == "user"
    assert "用户的答复：\n- cost：选择了「券成本与渠道费都扣」" in view[-1]["content"], "用户的选择进入模型视图"
    assert ASK["questions"][0]["question"] in view[-1]["content"]
    assert "仅扣券成本" not in view[-1]["content"] and "券成本与渠道费都扣" in view[-2]["content"]
    assert "仍在等待用户确认" not in view[-1]["content"], "刚答复的卡不再列为待答"
    assert read_card(reopened.store, waiting["card_id"])["reply"] == {"answers": BOTH}
    assert review_basis(reopened, 3)["confirmation"] == {
        "card_id": waiting["card_id"], "questions": ASK["questions"], "sources": ["source:ledger:v1"],
        "reply": [{"id": "cost", "option_id": "both", "choice": "券成本与渠道费都扣"}]}, "审核依据保留确认卡与选择身份"

    sent = len(app.transport.sent)
    again = answer_confirmation(reopened, session, waiting["card_id"], BOTH)
    assert again == done and len(app.transport.sent) == sent, "重复提交同一答复只恢复一次"
    assert len(request_attempts(reopened.store, waiting["request_id"])) == 1, "重启及重复提交不另开尝试"
    with pytest.raises(Conflict):
        answer_confirmation(reopened, session, waiting["card_id"], COUPON)
    assert pending_card(reopened, waiting["attempt_id"]) is None


def test_waiting_does_not_reset_the_remaining_budget(app):
    app.budget = Budget(max_calls=4)
    session, waiting = waiting_for(app)
    assert read_card(app.store, waiting["card_id"])["frozen"]["remaining_calls"] == 3
    app.transport.steps[:] = [compute(), lambda body: final("剩余额度不足以计算，本轮没有净额。<!--claims:none-->")]
    done = answer_confirmation(app, session, waiting["card_id"], BOTH)
    assert (done["state"], done["calls"], done["executions"]) == ("committed", 3, 0), "待答前的派发计入同一请求余量"
    reserved = last_packet(app.transport.sent, "c1")
    assert (reserved["error"], reserved["not_executed"]) == ("ReservedForDraft", True), "余量只够成文时计算不执行"
    assert len(list_model_calls(app.store, session, request_id=waiting["request_id"])) == 3


def test_concurrent_identical_submissions_resume_once(app):
    session, waiting = waiting_for(app)
    app.transport.steps[:] = [compute(), FINAL_85, lambda body: verdict("b1")]
    results, lock = [], threading.Lock()

    def submit():
        try:
            outcome = resume_confirmation(app, session, waiting["card_id"], BOTH)
        except KratosError as error:
            outcome = {"error": type(error).__name__}
        with lock:
            results.append(outcome)

    workers = [threading.Thread(target=submit) for _ in range(6)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(20)
    assert len(results) == 6 and all("error" not in item for item in results), results
    assert sum(set(item) == {"request_id", "attempt_id", "state"} for item in results) == 1, "同一答复并发提交只恢复一次"
    for _ in range(500):
        if request_state(app, waiting["request_id"])["state"] == "committed":
            break
        time.sleep(0.02)
    assert request_state(app, waiting["request_id"])["state"] == "committed"
    assert (len(app.transport.sent), len(request_attempts(app.store, waiting["request_id"]))) == (4, 1)


def test_reopens_accepted_confirmation_before_its_first_claim(app, monkeypatch):
    session, waiting = waiting_for(app)
    before = list_model_calls(app.store, session, request_id=waiting["request_id"])
    with session_run_lock(app.store, session), monkeypatch.context() as stopped:
        stopped.setattr(runtime, "_start_resume", lambda *args: None)
        received = resume_confirmation(app, session, waiting["card_id"], BOTH)
    assert received["state"] == "queued"
    saved = read_attempt(app.store, waiting["attempt_id"])
    assert saved["facts"]["resume_pending"] is True and saved["facts"]["resume"]["reply"] == {"answers": BOTH}
    assert list_model_calls(app.store, session, request_id=waiting["request_id"]) == before
    reopened = create_app(app.store.root, app.config_dir, transport=app.transport)
    app.transport.steps[:] = [compute(), FINAL_85, lambda body: verdict("b1")]
    recovered = read_attempt(reopened.store, waiting["attempt_id"])
    assert recovered["facts"]["resume_pending"] is True
    assert resume_confirmation(reopened, session, waiting["card_id"], BOTH)["attempt_id"] == waiting["attempt_id"]
    with pytest.raises(Conflict):
        resume_confirmation(reopened, session, waiting["card_id"], COUPON)
    runtime.recover_pending_resumes(reopened)
    runtime.recover_pending_resumes(reopened)
    for _ in range(200):
        if request_state(reopened, waiting["request_id"])["state"] == "committed":
            break
        time.sleep(.05)
    assert net_value(reopened, session, waiting["request_id"]) == 85
    calls = list_model_calls(reopened.store, session, request_id=waiting["request_id"])
    assert [row["purpose"] for row in calls[len(before):]] == ["analysis", "analysis", "review"]
    assert all(row["attempt_id"] == waiting["attempt_id"] for row in calls)


def test_mixed_confirmation_preserves_both_choices_and_verbatim_text(app):
    session = ledger(app)
    questions = [
        {**ASK["questions"][0], "kind": "multi"},
        {"id": "scope", "kind": "text", "question": "本次的用途？", "impact": "决定展示说明", "options": []},
    ]
    app.transport.steps[:] = [lambda _: tool("mixed", "ask_user", subjects=ASK["subjects"], questions=questions)]
    turn = submit_request(app, session, "先确认扣除项与汇总说明")
    assert turn["state"] == "awaiting_confirmation"
    reply = [{"id": "cost", "option_ids": ["both", "coupon"], "text": "  保留我的原话  "},
             {"id": "scope", "text": "用作财务说明。"}]
    bad = [{**reply[0], "option_ids": ["both", "both"]}, reply[1]]
    with pytest.raises(Invalid):
        answer_confirmation(app, session, turn["card_id"], bad)
    assert read_card(app.store, turn["card_id"])["state"] == "pending"
    app.transport.steps[:] = [compute(), FINAL_85, lambda _: verdict("b1")]
    done = answer_confirmation(app, session, turn["card_id"], reply)
    assert done["attempt_id"] == turn["attempt_id"] and done["state"] == "committed"
    assert read_card(app.store, turn["card_id"])["reply"] == {"answers": reply}
    content = app.transport.sent[1]["body"]["messages"][-1]["content"]
    assert "option_id=both" in content and "option_id=coupon" in content
    assert "coupon=仅扣券成本" in content  # 补充原话可能指代原备选项
    assert reply[0]["text"] in content and reply[1]["text"] in content
    assert review_basis(app, 3)["confirmation"]["reply"][0]["choices"] == ["券成本与渠道费都扣", "仅扣券成本"]


_QUESTION = ASK["questions"][0]
_SUBJECTS = [*ASK["subjects"], *(f"source:ledger{i}:v1" for i in range(1, 5))]
BAD_BATCHES = [
    ({**ASK, "options": _QUESTION["options"]}, "Invalid", []),
    ({**ASK, "questions": [dict(_QUESTION, id=" ")]}, "Invalid", ["questions", 0, "id"]),
    ({**ASK, "questions": [dict(_QUESTION, options=[_QUESTION["options"][0],
                                                   dict(_QUESTION["options"][1], id=_QUESTION["options"][0]["id"])])]},
     "Invalid", ["questions", 0, "options"]),
    ({"subjects": ["source:ledger:v1"], "questions": []}, "Invalid", ["questions"]),
    ({**ASK, "questions": [dict(_QUESTION, id=f"q{i}") for i in range(5)]}, "Invalid", ["questions"]),
    ({"subjects": ["source:ledger:v1"], "questions": [{**ASK["questions"][0], "question": " "}]}, "Invalid", ["questions", 0, "question"]),
    ({"subjects": ["source:ledger:v1"], "questions": [{**ASK["questions"][0], "options": ASK["questions"][0]["options"][:1]}]},
     "Invalid", ["questions", 0, "options"]),
    ({"subjects": ["source:ledger:v1"], "questions": [{**ASK["questions"][0], "note": "多余字段"}]}, "Invalid", ["questions", 0]),
    ({"subjects": ["source:ledger:v1"], "questions": [{**ASK["questions"][0], "options": [{"id": "a", "label": "甲"}, {"id": "b"}]}]},
     "Invalid", ["questions", 0, "options"]),
    ({"subjects": ["source:ledger:v1"], "questions": [{**ASK["questions"][0], "id": ""}]}, "Invalid", ["questions", 0, "id"]),
    ({"subjects": ["source:ledger:v1"], "questions": [ASK["questions"][0]] * 2}, "Invalid", ["questions", 1, "id"]),
    ({"subjects": ["source:ledger:v1"]}, "Invalid", ["questions"]),
    ({"subjects": [], "questions": ASK["questions"]}, "Invalid", ["subjects"]),
    ({"subjects": "source:ledger:v1", "questions": ASK["questions"]}, "Invalid", ["subjects"]),
    ({**ASK, "subjects": _SUBJECTS}, "Invalid", ["subjects"]),
    ({"questions": ASK["questions"]}, "Invalid", ["subjects"]),
    ({"subjects": ["source:ledger"], "questions": ASK["questions"]}, "Invalid", ["subjects", 0]),
    ({"subjects": ["result:exec_x:net"], "questions": ASK["questions"]}, "Invalid", ["subjects", 0]),
    ({"subjects": ["source:ledger:v9"], "questions": ASK["questions"]}, "Unavailable", ["subjects", 0]),
    ({"subjects": ["source:orders:v1"], "questions": ASK["questions"]}, "Unavailable", ["subjects", 0]),
]


def test_invalid_batches_close_the_original_call_with_zero_cards(app):
    session = ledger(app)
    for i in range(1, 5):
        upload_source(app, session, f"ledger{i}.csv", LEDGER)
    other = open_session(app)  # 他会话里的 ledger v1 对本会话不可见
    upload_source(app, other, "ledger.csv", LEDGER)
    for index, (arguments, error, detail) in enumerate(BAD_BATCHES):
        call_id = f"b{index}"
        app.transport.steps[:] = [lambda body, a=arguments, c=call_id: tool(c, "ask_user", **a),
                                  lambda body: final("无法提问，先说明现状。<!--claims:none-->")]
        result = submit_request(app, session, f"第 {index} 种非法批次")
        assert (result["state"], result["card_id"], result["calls"], result["executions"]) == (
            "committed", None, 2, 0), (detail, arguments)
        closed = last_packet(app.transport.sent, call_id)
        assert (closed["error"], closed.get("path", []), closed["not_executed"]) == (error, detail, True), arguments
    assert card_states(app) == [], "零卡"


def test_misplaced_card_fields_are_reported_before_author_corrects_the_binding(app):
    session = ledger(app)
    upload_source(app, session, "annual.csv", LEDGER)
    other = ["source:annual:v1"]
    misplaced = dict(ASK["questions"][0], subjects=ASK["subjects"], fixed_subjects=ASK["subjects"])

    app.transport.steps[:] = [
        lambda _: tool("misplaced", "ask_user", subjects=other, questions=[misplaced]),
        lambda _: tool("corrected", "ask_user", **ASK, fixed_subjects=ASK["subjects"]),
    ]
    waiting = submit_request(app, session, "请按原版台账计算净额。")
    packet = last_packet(app.transport.sent, "misplaced")
    assert packet["not_executed"] and packet["path"] == ["questions", 0]
    assert all(key in packet["message"] for key in ("subjects", "fixed_subjects", "外层", "移除"))
    card = read_card(app.store, waiting["card_id"])
    assert card["call_id"] == "corrected" and card["questions"] == ASK["questions"]
    assert [(b["ref"], b["fixed"]) for b in card["bindings"]] == [("source:ledger:v1", True)]
    assert len(app.transport.sent) == 2


def test_calls_after_a_question_in_the_same_batch_are_not_executed(app):
    session = ledger(app)
    batch = [("a1", "ask_user", json.dumps(ASK, ensure_ascii=False)),
             ("c2", "run_analysis", json.dumps(compute_arguments(), ensure_ascii=False))]
    app.transport.steps[:] = [lambda body: sse(calls=batch, finish="tool_calls")]
    waiting = submit_request(app, session, "算一下这笔的净额。")
    assert (waiting["state"], waiting["executions"], waiting["calls"]) == ("awaiting_confirmation", 0, 1)
    skipped = history_packet(app, session, "c2")
    assert (skipped["error"], skipped["reason"], skipped["not_executed"]) == ("Denied", "awaiting_confirmation", True)
    assert history_packet(app, session, "a1")["card_id"] == waiting["card_id"]
    assert pending_card(app, waiting["attempt_id"]) is not None and len(read_events(app.store, session)) == 4


def test_four_questions_keep_their_order_and_wording(app):
    session = ledger(app)
    questions = [{**ASK["questions"][0], "id": f"q{number}", "question": f"第 {number} 题的原话"} for number in range(1, 5)]
    app.transport.steps[:] = [lambda body: tool("a1", "ask_user", subjects=ASK["subjects"], questions=questions)]
    waiting = submit_request(app, session, "有四件事需要我决定")
    card = pending_card(app, waiting["attempt_id"])
    assert [(item["id"], item["question"]) for item in card["questions"]] == [(f"q{n}", f"第 {n} 题的原话") for n in range(1, 5)]
    app.transport.steps[:] = [lambda body: final("已按你的四项答复处理。<!--claims:none-->")]
    answers = [{"id": "q1", "option_id": "both"}, {"id": "q2", "text": "第二题我用自己的话回答"},
               {"id": "q3", "option_id": "coupon"}, {"id": "q4", "text": "第四题同上"}]
    done = answer_confirmation(app, session, waiting["card_id"], answers)
    assert done["state"] == "committed"
    text = app.transport.sent[1]["body"]["messages"][-1]["content"]
    asked, replied = text.split("用户的答复：", 1)
    assert [line.split("（", 1)[0] for line in asked.splitlines() if line.startswith("- ")] == [
        f"- {q['id']}：{q['question']}" for q in questions]
    parts = replied.split("q1", 1)[1]
    for following, content, option in [("q2", "券成本与渠道费都扣", "both"), ("q3", answers[1]["text"], None),
                                       ("q4", "仅扣券成本", "coupon"), (None, answers[3]["text"], None)]:
        if following:
            current, parts = parts.split(following, 1)
        else:
            current = parts
        assert content in current and (option is None or option in current)
    assert read_card(app.store, waiting["card_id"])["reply"] == {"answers": answers}, "自由回复原样保存，宿主不推断选项"


def test_free_reply_refreshes_only_bound_definitions_and_preserves_prior_results(app):
    from data_kratos.evidence.read_api import execution_receipt

    sid = open_session(app)
    refs = [upload_source(app, sid, n + ".csv", b"paid\n10\n12\n")["ref"] for n in ("one", "two")]

    def describe(ref, revision, unit):
        runtime.confirm_source_description(app, sid, ref, revision,
            {"grain": "订单", "columns": {"paid": {"meaning": "金额", "unit": unit}}})

    def total(key, ref):
        return lambda _: tool(key, "run_analysis", mode="method", method="aggregate.groups@1",
            inputs=[dict(name="s", ref=ref)], args=dict(input="s", group_by=[],
            aggregations=[dict(name="合计", op="SUM", column="paid")]))

    for ref in refs:
        describe(ref, 0, "分")
    app.transport.steps[:] = [total("first", refs[0]), total("other", refs[1]),
        lambda _: tool("ask", "ask_user", subjects=refs[:1], questions=[
            dict(id="scope", question="第一张表按哪种范围核算？", impact="决定入选记录", options=[], kind="text")])]
    wait = submit_request(app, sid, "先查两表原数，再按确认核对。")
    for ref in refs:
        describe(ref, 1, "元")
    def compose(_):
        cites = [last_packet(app.transport.sent, key)["results"][0]["cite"] for key in ("after", "unrelated")]
        return final("核对结果 " + " ".join(cites) + "。<!--claims:new-->")

    app.transport.steps[:] = [total("after", refs[0]), total("unrelated", refs[1]), compose, lambda _: verdict("b1")]
    done = answer_confirmation(app, sid, wait["card_id"], [dict(id="scope", text="核对第一张表全部记录。")])
    assert done["state"] == "committed"
    for key, revision, unit in (("first", 1, "分"), ("other", 1, "分"), ("after", 2, "元"), ("unrelated", 1, "分")):
        packet = last_packet(app.transport.sent, key)
        assert packet["results"][0]["column_units"]["合计"] == unit
        source, = execution_receipt(app.store, sid, packet["execution_id"])["inputs"]
        assert source["description_revision"] == revision
    assert last_packet(app.transport.sent, "unrelated")["execution_id"] == last_packet(app.transport.sent, "other")["execution_id"]
    assert "计算定义变更" in app.transport.sent[3]["body"]["messages"][-1]["content"]
    material = json.loads(app.transport.sent[-1]["body"]["messages"][-1]["content"])
    assert material["confirmation"]["changed_definitions"] == {refs[0]: {"revision": 2}}


def test_answered_cards_belong_to_one_attempt_in_question_order(app):
    from data_kratos.storage.api import attempt_confirmations

    sid, first = waiting_for(app)
    app.transport.steps[:] = [lambda _: tool("a2", "ask_user", **ASK)]
    second = answer_confirmation(app, sid, first["card_id"], BOTH)
    attempt = first["attempt_id"]
    assert second["attempt_id"] == attempt and second["state"] == "awaiting_confirmation"
    assert [c["card_id"] for c in attempt_confirmations(app.store, sid, attempt)] == [first["card_id"]]
    app.transport.steps[:] = [lambda _: final("已收到更正。")]
    answer_confirmation(app, sid, second["card_id"], COUPON)
    app.transport.steps[:] = [lambda _: tool("a3", "ask_user", **ASK)]
    another = submit_request(app, sid, "核对另一项净额。")
    app.transport.steps[:] = [lambda _: final("已确认。")]
    answer_confirmation(app, sid, another["card_id"], BOTH)
    cards = attempt_confirmations(app.store, sid, attempt)
    assert [c["card_id"] for c in cards] == [first["card_id"], second["card_id"]]
    assert [c["reply"]["answers"] for c in cards] == [BOTH, COUPON]
    assert all(c["refs"] == ASK["subjects"] for c in cards)
    assert attempt_confirmations(app.store, open_session(app), attempt) == []


@pytest.mark.parametrize("same_scope,calculate", [(True, False), (False, False), (True, True)])
def test_source_observations_do_not_associate_unrelated_confirmations(app, same_scope, calculate):
    sid = ledger(app)
    other = upload_source(app, sid, "other.csv", b"kind,count\na,1\n")
    first_scope = ASK["subjects"] if same_scope else [other["ref"]]
    app.transport.steps[:] = [
        lambda _: tool("see", "inspect", kind="source", ref=ASK["subjects"][0], limit=5),
        lambda _: tool("cost", "ask_user", subjects=first_scope, questions=ASK["questions"])]
    first = submit_request(app, sid, "先看明细，确认扣项和单位。")
    app.transport.steps[:] = [
        lambda _: tool("unit", "ask_user", subjects=ASK["subjects"], questions=[
            dict(id="unit", kind="text", question="金额按什么单位？", impact="影响金额解释", options=[])])]
    second = answer_confirmation(app, sid, first["card_id"], COUPON)
    steps = []
    if calculate:
        steps.append(lambda _: tool("summary", "run_analysis", mode="method", method="aggregate.groups@1",
                                   inputs=[dict(name="s", ref=ASK["subjects"][0], source_units={"value": "元"})],
                                   args=dict(input="s", group_by=["item"],
                                             aggregations=[dict(op="SUM", column="value", name="total")])))
    body = "记录中列出了券成本，单位为元。" + ("[[p1]]" if calculate else "")
    app.transport.steps[:] = [*steps, lambda _: final(body + "<!--claims:new-->"), lambda _: verdict("b1")]
    answer_confirmation(app, sid, second["card_id"], [dict(id="unit", text="元")])
    data = json.loads(app.transport.sent[-1]["body"]["messages"][-1]["content"])
    assert data["confirmation"]["card_id"] == second["card_id"]
    if calculate:
        assert data["executions"][0]["user_source_units"] == {ASK["subjects"][0]: {"value": "元"}}
    assert "earlier_confirmations" not in data


def test_free_reply_goes_to_the_model_verbatim_and_plain_chat_leaves_the_card(app):
    session, waiting = waiting_for(app)
    card_id = waiting["card_id"]
    app.transport.steps[:] = [lambda body: final("好的。<!--claims:none-->")]
    chat = submit_request(app, session, "好")  # 普通输入框里的“好”是独立请求，不消费卡
    assert chat["state"] == "committed" and read_card(app.store, card_id)["state"] == "pending"
    pending = app.transport.sent[1]["body"]["messages"][-1]["content"]
    assert card_id in pending and ASK["questions"][0]["question"] in pending

    for bad in ([], [{"id": "cost", "option_id": "nope"}], [{"id": "cost", "text": " "}], [{"id": "other", "text": "x"}],
                [{"id": "cost"}], [{"id": "cost", "option_id": "both", "text": "两者都扣"}], [{"id": "cost", "text": "甲"}, "好"],
                "好", None):
        with pytest.raises(Invalid):
            answer_confirmation(app, session, card_id, bad)
    assert read_card(app.store, card_id)["state"] == "pending", "可纠正的问题留在卡上，卡继续等待"

    wording = "券成本与渠道费都扣，另外把渠道费按整元算"
    app.transport.steps[:] = [lambda body: final("按你说的口径处理。<!--claims:new-->"), lambda body: verdict("b1")]
    done = answer_confirmation(app, session, card_id, [{"id": "cost", "text": wording}])
    assert (done["state"], done["review"]) == ("committed", "passed")
    resumed = app.transport.sent[2]["body"]["messages"][-1]["content"]
    assert "cost" in resumed and resumed.count(wording) == 1
    assert read_card(app.store, card_id)["reply"] == {"answers": [{"id": "cost", "text": wording}]}
    assert review_basis(app, 3)["confirmation"]["reply"] == [{"id": "cost", "text": wording}], "审核看到用户原话"


def test_version_change_invalidates_the_old_card_until_the_user_adopts_the_new_version(app, monkeypatch):
    session, waiting = waiting_for(app)
    card_id, request_id = waiting["card_id"], waiting["request_id"]
    replace_source_version(app, session, "ledger", "ledger.csv", LEDGER_V2)

    app.transport.steps[:] = [lambda body: final("净额是收入减去各项成本后的余额。<!--claims:none-->")]
    assert submit_request(app, session, "净额是什么意思")["state"] == "committed", "独立咨询照常完成"
    with pytest.raises(Denied) as caught:
        answer_confirmation(app, session, card_id, BOTH)
    assert caught.value.reason == "source_version_changed"
    assert read_card(app.store, card_id)["state"] == "pending"
    assert request_state(app, request_id)["state"] == "awaiting_confirmation", "旧卡不用于新版，也不自选默认"

    monkeypatch.setattr(runtime, "time", lambda: 2_000_000_000.0)
    frozen = read_card(app.store, card_id)["frozen"]
    app.transport.steps[:] = [compute(ref="source:ledger:v2"),
                              lambda body: final("按当前数据两项都扣，净额为 165 元。[[p1]]\n<!--claims:new-->"),
                              lambda body: verdict("b1")]
    done = answer_confirmation(app, session, card_id, BOTH, adopt_current=True)
    assert (done["state"], done["number"], done["request_id"]) == ("committed", 2, request_id)
    assert done["attempt_id"] != waiting["attempt_id"] and net_value(app, session, request_id) == 165, "新尝试读取当前版本"
    first, second = request_attempts(app.store, request_id)
    assert (first["state"], first["stop_reason"], second["state"]) == ("superseded", "source_version_changed", "committed")
    assert read_card(app.store, card_id)["state"] == "superseded"
    assert frozen["remaining_seconds"] is None and second["facts"].get("deadline_epoch") is None, "沿用原请求无时限约定"
    calls = list_model_calls(app.store, session, request_id=request_id)
    assert [(call["purpose"], call["attempt_id"] == waiting["attempt_id"]) for call in calls] == [
        ("analysis", True), ("analysis", False), ("analysis", False), ("review", False)], "模型调用按请求累计"
    assert "用户选择按当前版本继续" in app.transport.sent[2]["body"]["messages"][-1]["content"]
    confirmation = review_basis(app, 4)["confirmation"]
    assert (confirmation["reply"], confirmation["note"]) == ([{"id": "cost", "option_id": "both", "choice": "券成本与渠道费都扣"}],
                                                             "卡绑定的来源已换到当前版本，用户选择按当前版本继续")
    ended = [event["payload"] for event in read_events(app.store, session)
             if event["kind"] == "turn_ended" and event["attempt_id"] == waiting["attempt_id"]]
    assert [(item["state"], item["reason"]) for item in ended] == [("superseded", "source_version_changed")]

    sent = len(app.transport.sent)
    late = answer_confirmation(app, session, card_id, BOTH, adopt_current=True)
    assert late == done and len(app.transport.sent) == sent, "旧卡再提交只读回已存状态"

    assert read_attempt(app.store, done["attempt_id"])["facts"]["resume"]["bindings"][0]["ref"] == "source:ledger:v2"
    revoke_source(app, session, "source:ledger:v2")

    def unrelated(wire):
        [confirmation] = [message["content"] for message in wire["messages"]
                          if message["role"] == "user" and message["content"].startswith("[确认答复]")]
        assert "已撤销读取" in confirmation and "source:ledger:v2" not in confirmation
        return final("已切换到独立话题。<!--claims:none-->")

    app.transport.steps[:] = [unrelated]
    separate = submit_request(app, session, "独立说说什么是净额。")
    assert (separate["state"], separate["calls"], separate["review"]) == ("committed", 1, "none")
    with pytest.raises(Conflict):
        answer_confirmation(app, session, card_id, COUPON, adopt_current=True)
    assert cancel_attempt(app, waiting["attempt_id"])["applied"] is False


def test_revoked_binding_cannot_be_adopted(app):
    session, waiting = waiting_for(app)
    revoke_source(app, session, "source:ledger:v1")
    with pytest.raises(Denied) as caught:
        answer_confirmation(app, session, waiting["card_id"], BOTH, adopt_current=True)
    assert caught.value.reason == "revoked" and read_card(app.store, waiting["card_id"])["state"] == "pending"


def test_cancelling_the_waiting_attempt_closes_its_card(app):
    session, waiting = waiting_for(app)
    assert cancel_attempt(app, waiting["attempt_id"])["applied"] is True
    assert read_card(app.store, waiting["card_id"])["state"] == "cancelled"
    app.transport.steps[:] = [lambda body: final("不应发出")]
    late = answer_confirmation(app, session, waiting["card_id"], BOTH)
    assert (late["state"], len(app.transport.sent)) == ("cancelled", 1), "已关闭的卡不误恢复"
    assert pending_card(app, waiting["attempt_id"]) is None
    assert cancel_attempt(app, waiting["attempt_id"])["applied"] is False


def test_other_session_and_unknown_card_are_refused(app):
    session, waiting = waiting_for(app)
    with pytest.raises(Denied) as caught:
        answer_confirmation(app, open_session(app), waiting["card_id"], BOTH)
    assert caught.value.reason == "other_session"
    with pytest.raises(KratosError):
        answer_confirmation(app, session, "card_missing", BOTH)
    assert read_card(app.store, waiting["card_id"])["state"] == "pending"


def test_explicitly_fixed_source_keeps_the_original_attempt_when_current_version_changes(app):
    session = ledger(app)
    app.transport.steps[:] = [lambda _: tool("fixed", "ask_user", **ASK, fixed_subjects=["source:ledger:v1"])]
    waiting = submit_request(app, session, "固定使用 v1 计算这笔净额。")
    assert waiting["state"] == "awaiting_confirmation"
    [binding] = read_card(app.store, waiting["card_id"])["bindings"]
    assert binding["fixed"] and binding["ref"] == "source:ledger:v1"
    replace_source_version(app, session, "ledger", "ledger.csv", LEDGER_V2)

    def first_send(wire):
        assert "本次确认沿用的精确来源：source:ledger:v1" in wire["messages"][-1]["content"]
        return compute()(wire)

    def judge(wire):
        assert json.loads(wire["messages"][-1]["content"])["confirmation"]["sources"] == ["source:ledger:v1"]
        return verdict("b1")

    app.transport.steps[:] = [first_send, FINAL_85, judge]
    done = answer_confirmation(app, session, waiting["card_id"], BOTH)
    assert done["attempt_id"] == waiting["attempt_id"] and done["number"] == 1
    assert done["state"] == "committed" and net_value(app, session, done["request_id"]) == 85
    assert [row["purpose"] for row in list_model_calls(app.store, session, done["request_id"])] == [
        "analysis", "analysis", "analysis", "review"]


def test_card_storage_rolls_back_when_its_tool_group_cannot_be_saved(app, monkeypatch):
    session = ledger(app)
    app.transport.steps[:] = [lambda _: tool("ask", "ask_user", **ASK)]
    append = stored_runs._append_history

    def fail_tool_group(conn, session_id, attempt_id, request_id, messages):
        if any(message["role"] == "tool" for message in messages):
            raise RuntimeError("tool group unavailable")
        return append(conn, session_id, attempt_id, request_id, messages)

    monkeypatch.setattr(stored_runs, "_append_history", fail_tool_group)
    run = submit_request(app, session, "确认净额口径")
    assert (run["state"], run["calls"], run["card_id"]) == ("failed", 1, None)
    assert card_states(app) == []
    assert not any(row["role"] == "tool" for row in read_history(app.store, session))


@pytest.mark.parametrize("invalidated", ["source_version_changed", "revoked"])
def test_explicit_current_version_restart_is_atomic_and_rechecks_the_adopted_version(app, monkeypatch, invalidated):
    session, waiting = waiting_for(app)
    card_id, request_id = waiting["card_id"], waiting["request_id"]
    replace_source_version(app, session, "ledger", "ledger.csv", LEDGER_V2)
    before = list_model_calls(app.store, session, request_id)

    def failed_insert(*_):
        raise RuntimeError("successor insert failed")

    with monkeypatch.context() as broken:
        broken.setattr(stored_runs, "_insert_attempt", failed_insert)
        with pytest.raises(RuntimeError, match="successor insert failed"):
            resume_confirmation(app, session, card_id, BOTH, adopt_current=True)
    assert read_card(app.store, card_id)["state"] == "pending"
    [old] = request_attempts(app.store, request_id)
    assert old["state"] == "awaiting_confirmation"

    with monkeypatch.context() as interrupted:
        interrupted.setattr(runtime, "_start_resume", lambda *_: None)
        accepted = resume_confirmation(app, session, card_id, BOTH, adopt_current=True)
    old, queued = request_attempts(app.store, request_id)
    assert old["state"] == "superseded"
    assert (queued["attempt_id"], queued["state"]) == (accepted["attempt_id"], "queued")
    assert queued["budget"] == old["budget"] and "deadline_epoch" not in queued["facts"]
    assert queued["facts"]["resume"]["bindings"][0]["ref"] == "source:ledger:v2"
    assert list_model_calls(app.store, session, request_id) == before

    if invalidated == "source_version_changed":
        replace_source_version(app, session, "ledger", "ledger.csv", LEDGER_V2.replace(b"200", b"300"))
    else:
        revoke_source(app, session, "source:ledger:v1")
    reopened = create_app(app.store.root, app.config_dir, transport=app.transport)
    runtime.recover_pending_resumes(reopened)
    for _ in range(200):
        state = request_state(reopened, request_id)
        if state["state"] == "stopped":
            break
        time.sleep(.04)
    assert (state["state"], state["stop_reason"], state["attempt_id"]) == (
        "stopped", invalidated, queued["attempt_id"])
    assert list_model_calls(app.store, session, request_id) == before
    repeated = resume_confirmation(reopened, session, card_id, BOTH, adopt_current=True)
    assert repeated == state


def test_web_shows_the_card_and_resumes_through_the_card_entry(app):
    session = ledger(app)
    server, _ = Web(app).listen(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    web = admitted_client(server)
    try:
        app.transport.steps[:] = [lambda body: tool("a1", "ask_user", **ASK)]
        started = web.post(f"/api/sessions/{session}/requests", json={"question": "算一下这笔的净额。"}).json()
        state = _until(web, started["request_id"], "awaiting_confirmation")
        assert [item["id"] for item in state["card"]["questions"]] == ["cost"]
        assert web.get(f"/api/requests/{started['request_id']}/answer", params={"session_id": session}).json() == {
            "answer": None}
        app.transport.steps[:] = [compute(), FINAL_85, lambda body: verdict("b1")]
        entry = f"/api/sessions/{session}/cards/{quote(state['card']['card_id'], safe='')}/answer"
        resumed = web.post(entry, json={"answers": BOTH})
        assert resumed.status_code == 200 and resumed.json()["attempt_id"] == started["attempt_id"]
        answer = _answer(web, session, started["request_id"])
        assert answer["product_views"][0]["meta"]["value"] == 85
        assert pending_card(app, started["attempt_id"]) is None
        repeat = web.post(entry, json={"answers": BOTH})
        assert repeat.status_code == 200 and repeat.json()["state"] == "committed", "同一答复再提交读回原状态"
        for bad in ({"answers": []}, {"answers": BOTH, "adopt_current": "yes"}):
            assert web.post(entry, json=bad).status_code == 400
        [turn] = web.get(f"/api/sessions/{session}/turns").json()
        assert turn["card"] is None and turn["answer_id"] == answer["answer_id"]
    finally:
        web.close()
        server.shutdown()
        server.server_close()


def _until(web, request_id, target):
    for _ in range(500):
        state = web.get(f"/api/requests/{request_id}").json()
        if state["state"] == target:
            return state
        time.sleep(0.02)
    raise AssertionError(f"请求没有进入 {target}")


def _answer(web, session, request_id):
    for _ in range(500):
        answer = web.get(f"/api/requests/{request_id}/answer", params={"session_id": session}).json()["answer"]
        if answer:
            return answer
        time.sleep(0.02)
    raise AssertionError("正式答复没有读回")

def test_follow_up_review_sees_only_committed_same_source_card(app):
    from data_kratos.evidence.read_api import prior_confirmation

    sid, waiting = waiting_for(app)
    card = read_card(app.store, waiting["card_id"])
    source = card["bindings"][0]
    readable = {source["source_id"]: source["ref"]}
    assert prior_confirmation(app.store, sid, readable) is None
    app.transport.steps[:] = [compute(), FINAL_85, lambda body: verdict("b1")]
    answer_confirmation(app, sid, card["card_id"], BOTH)
    app.transport.steps[:] = [compute("again"), FINAL_85, lambda body: verdict("b1")]
    submit_request(app, sid, "按刚才确认的口径复算。")
    basis = json.loads(app.transport.sent[-1]["body"]["messages"][-1]["content"])
    previous = basis["same_version_user_confirmation"]
    assert set(previous["questions"][0]) == {"id", "question"}
    assert previous["sources"] == [source["ref"]] and previous["reply"][0]["choice"] == "券成本与渠道费都扣"
    assert "frozen" not in previous and "confirmation" not in basis
    assert prior_confirmation(app.store, open_session(app), readable) is None
    assert prior_confirmation(app.store, sid, {**readable, "another": "source:other:v1"}) is None
    assert prior_confirmation(app.store, sid, {source["source_id"]: "source:ledger:v2"}) is None
    replace_source_version(app, sid, "ledger", "ledger.csv", LEDGER_V2, 1)
    app.transport.steps[:] = [compute("changed", ref="source:ledger:v2"), FINAL_85, lambda body: verdict("b1")]
    submit_request(app, sid, "新版两项都扣。")
    assert "旧版确认卡" in app.transport.sent[-3]["body"]["messages"][-1]["content"]
    assert "same_version_user_confirmation" not in json.loads(app.transport.sent[-1]["body"]["messages"][-1]["content"])
    revoke_source(app, sid, source["ref"])
    assert prior_confirmation(app.store, sid, readable) is None
