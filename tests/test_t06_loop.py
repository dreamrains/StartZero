"""T06：最小分析循环的离线回放。回包进入同一循环，错误沿原调用修正，硬停后零派发。"""

import re
import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest
from conftest import KEY, final, handoff, orders, packet, tool, verdict
from data_kratos.analysis.api import catalog, modes
from data_kratos.app import create_app
from data_kratos.llm.api import PRESET, ScriptedTransport, Unconfigured, assess_capacity, count_input, sse
from data_kratos.llm._config import test_and_save as save_settings
from data_kratos.llm._wire import TransportError
from data_kratos.contracts.errors import Conflict
from data_kratos.runtime._tools import tool_definitions
from data_kratos.read.api import request_answer
from data_kratos.runtime.api import Budget, open_session, revoke_source, submit_request
from data_kratos.storage.api import list_model_calls, read_attempt, read_events, read_execution, read_history

QUESTION = "请按项目标准分析这份订单的金额分布，说明有效数、缺失数以及 P25、P50、P75。"
DISTRIBUTE = {"mode": "method", "inputs": [{"name": "orders", "ref": "source:orders:v1"}],
              "method": "describe.numeric@1", "args": {"input": "orders", "column": "amount"}}


def executions(app):
    with closing(sqlite3.connect(app.store.root / "kratos.db")) as conn:
        return conn.execute("SELECT COUNT(*) FROM executions").fetchone()[0]


def script(app, *steps):
    app.transport.steps[:] = list(steps)


def test_prose_sent_with_tool_calls_does_not_become_the_final_analysis(app):
    sid = orders(app)

    def mixed(_):
        return sse(text="错误初步判断。[[p1]]", calls=[("extra", "run_analysis",
                   '{"mode":"python","args":{"code":"pass"}}')], finish="tool_calls")

    def author(body):
        call = next(m for m in body["messages"] if any(c["id"] == "extra" for c in m.get("tool_calls", [])))
        assert not call["content"] and any(m.get("tool_call_id") == "extra" for m in body["messages"])
        return final("有效金额见表。[[p1]]\n<!--claims:new-->")

    script(app, lambda _: tool("first", "run_analysis", **DISTRIBUTE), mixed, author, lambda _: verdict("b1"))
    result = submit_request(app, sid, QUESTION)
    answer = request_answer(app, sid, result["request_id"])
    assert result["calls"] == 4 and result["executions"] == 1
    assert "有效金额见表" in answer["body"] and "错误初步判断" not in answer["body"]
    assert any("错误初步判断" in (row["message"].get("content") or "") for row in read_history(app.store, sid))
    script(app, lambda _: final("已完成。<!--claims:none-->"))
    submit_request(app, sid, "确认收到了吗？")
    assert "错误初步判断" not in str(app.transport.sent[-1]["body"]["messages"])


def test_mixed_tool_prose_and_unwritable_review_do_not_replace_missing_analysis(app):
    sid = orders(app)
    draft = handoff("查看结果。[[p1]]", dict(kind="summary", ref="p1"), dict(kind="text", block="b1"))
    script(app, lambda _: tool("first", "run_analysis", **DISTRIBUTE),
           lambda _: sse(text="初步推断。[[p1]]", calls=[("extra", "run_analysis",
                         '{"mode":"python","args":{"code":"pass"}}')], finish="tool_calls"),
           lambda _: final(draft), lambda _: verdict("b1", action="limit", text="审核另写了分析。 [E1]"))
    result = submit_request(app, sid, QUESTION)
    answer = request_answer(app, sid, result["request_id"])
    assert result["calls"] == 4 and answer["delivery"] == "partial"
    assert answer["products"] and "初步推断" not in answer["body"] and "另写" not in answer["body"]


def test_default_budget_allows_analysis_and_review_past_five_minutes(app, monkeypatch):
    from data_kratos.runtime import _loop, _publish

    assert app.budget.timeout_s is None
    session = orders(app)
    at = [1_800_000_000.0]
    monkeypatch.setattr(_loop, "time", lambda: at[0])
    monkeypatch.setattr(_publish, "time", lambda: at[0])

    def slow_analysis(_):
        at[0] += 620
        return tool("calc", "run_analysis", **DISTRIBUTE)

    def slow_review(_):
        at[0] += 700
        return verdict("b1")

    script(app, slow_analysis, lambda _: final("有效金额有五项。[[p1]]\n<!--claims:new-->"), slow_review)
    result = submit_request(app, session, QUESTION)
    assert (result["state"], result["review"], result["executions"]) == ("committed", "passed", 1)
    assert not read_attempt(app.store, result["attempt_id"])["facts"].get("late_results")


def test_replay_returns_real_packet_into_the_same_loop(app):
    session = orders(app)
    script(app, lambda body: tool("call_read", "inspect", kind="method", ref="describe.numeric@1"),
           lambda body: tool("call_run", "run_analysis", **DISTRIBUTE),
           lambda body: final("金额有效 5 个，缺失 1 个；P25/P50/P75 为 10/20/30。[[p1]]\n<!--claims:new-->",
                              usage={"prompt_tokens": 900, "completion_tokens": 40}),
           lambda body: verdict("b1"))
    result = submit_request(app, session, QUESTION, [{"name": "orders", "ref": "source:orders:v1"}])
    assert (result["state"], result["calls"], result["executions"]) == ("committed", 4, 1)

    sent = app.transport.sent
    first = sent[0]["body"]
    offered = {item["function"]["name"]: item["function"] for item in first["tools"]}
    assert len(offered) == len(first["tools"]) and {"inspect", "run_analysis", "ask_user"} <= offered.keys()
    assert "describe.numeric@1" in offered["inspect"]["description"]
    assert first["messages"][0]["role"] == "system"
    prompt = first["messages"][-1]["content"]
    assert all(word in prompt for word in ("source:orders:v1", "6 行", "order_id", "order_date", "amount"))
    assert "reasoning_effort" not in first and first["max_tokens"] == 4096
    signature = packet(sent, 1, "call_read")
    assert (signature["id"], signature["params"]["column"]["required"]) == ("describe.numeric@1", True)
    run = packet(sent, 2, "call_run")
    entry = run["results"][0]
    assert (run["status"], entry["product_ref"], entry["stats"]["valid"], entry["stats"]["q75"]) == (
        "completed", "p1", 5, 30)
    assert sent[2]["body"]["messages"][-1]["tool_call_id"] == "call_run", "原调用身份把回包送回同一循环"

    candidate = read_attempt(app.store, result["attempt_id"])["facts"]["candidate"]
    assert candidate["body"].startswith("金额有效 5 个") and candidate["claimed_new"] == "new"
    execution = read_execution(app.store, run["execution_id"])
    assert (execution["spec"], execution["call_id"], execution["attempt_id"]) == (
        {"method": "describe.numeric@1", "args": {"input": "orders", "column": "amount"}}, "call_run",
        result["attempt_id"])

    calls = list_model_calls(app.store, session, request_id=result["request_id"])
    assert [call["step"] for call in calls] == [1, 2, 3, 4]
    assert {call["config_version"] for call in calls} == {"local-v1"} and calls[2]["termination"] == "stop"
    assert calls[2]["usage"] == {"prompt_tokens": 900, "completion_tokens": 40}
    assert all(call["capacity"]["decision"] == "ok" and call["capacity"]["input_tokens"] > 200 for call in calls)
    assert KEY not in str(calls), "记录无明文 Key"

    history = read_history(app.store, session)
    assert [row["role"] for row in history] == ["user", "assistant", "tool", "assistant", "tool", "assistant"]
    assert {row["attempt_id"] for row in history[1:]} == {result["attempt_id"]}
    assert [(event["kind"], event["payload"].get("stage") or event["payload"].get("state"))
            for event in read_events(app.store, session)] == [
        ("progress", "queued"), ("progress", "processing"), ("progress", "computing"),
        ("progress", "computed"), ("progress", "reviewing"), ("answer_committed", "committed"),
        ("turn_ended", "committed")]


def test_parameter_error_is_corrected_in_the_same_loop(app):
    session = orders(app)
    script(app, lambda body: tool("c1", "run_analysis", **{**DISTRIBUTE, "args": {"input": "orders", "column": "nope"}}),
           lambda body: tool("c2", "run_analysis", **DISTRIBUTE),
           lambda body: final("P75 为 30。[[p1]]\n<!--claims:new-->"))
    result = submit_request(app, session, QUESTION)
    assert (result["executions"], executions(app)) == (1, 1), "非法调用未派发，修正后产生独立真实执行"
    error = packet(app.transport.sent, 1, "c1")
    assert (error["error"], error["path"], error["not_executed"]) == ("Invalid", ["args", "column"], True)


def test_unreadable_or_unsupported_calls_close_with_zero_execution(app):
    session = orders(app)
    bad_calls = [
        ("c", "run_analysis", {**DISTRIBUTE, "inputs": [{"name": "orders", "ref": "source:orders:v9"}]},
         "Unavailable", ["inputs", 0, "ref"]),
        ("c", "run_analysis", {"mode": "python", "inputs": [], "code": "print(1)", "timeout": True},
         "Invalid", ["timeout"]),
        ("c", "run_analysis", {"inputs": [{"name": "orders"}], "mode": "method"}, "Invalid", ["inputs"]),
        ("c", "run_analysis", {**DISTRIBUTE, "inputs": [{"name": "a", "ref": "source:orders:v1"},
                                                        {"name": "a", "ref": "source:orders:v1"}]},
         "Invalid", ["inputs"]),
        ("c", "no_such_tool", {"x": 1}, "Invalid", None),
        ("c", "inspect", {"kind": "source", "ref": "source:orders:v1", "limit": 51}, "Invalid", ["limit"]),
        ("c", "inspect", {"kind": "unsupported", "ref": "h1"}, "Invalid", ["kind"]),
        ("c", "inspect", {"kind": "history", "ref": "h1"}, "Invalid", ["ref"]),
    ]
    for index, (call_id, name, arguments, error, path) in enumerate(bad_calls):
        script(app, lambda body, a=arguments, n=name, c=call_id: tool(c, n, **a), lambda body: final("无法处理。<!--claims:none-->"))
        result = submit_request(app, session, f"第 {index} 种错误调用")
        closed = packet(app.transport.sent, -1, call_id)
        assert (result["executions"], closed["error"], closed.get("path"), closed["not_executed"]) == (
            0, error, path, True), arguments
    revoke_source(app, session, "source:orders:v1")
    script(app, lambda body: tool("c", "run_analysis", **DISTRIBUTE), lambda body: final("来源已撤销。<!--claims:none-->"))
    assert submit_request(app, session, "撤权后再算")["executions"] == 0
    closed = packet(app.transport.sent, -1, "c")
    assert (closed["error"], closed["reason"]) == ("Denied", "revoked")
    assert executions(app) == 0
    script(app, lambda body: tool("c", "inspect", kind="answer", ref="answer:ans_missing"),
           lambda body: final("没有这份旧答。<!--claims:none-->"))
    submit_request(app, session, "读回不存在的旧答")
    missing = packet(app.transport.sent, -1, "c")
    assert (missing["error"], missing["not_executed"]) == ("Unavailable", True)


def test_truncated_tool_arguments_close_without_execution(app):
    session = orders(app)
    script(app, lambda body: sse(calls=[("c1", "run_analysis", '{"mode":"meth')], finish="length"),
           lambda body: final("无法完成计算。<!--claims:none-->"))
    result = submit_request(app, session, QUESTION)
    closed = packet(app.transport.sent, 1, "c1")
    assert (result["state"], result["executions"]) == ("committed", 0)
    assert (closed["error"], closed["not_executed"]) == ("IncompleteToolCall", True)


def test_wrap_up_notice_then_hard_stop_after_budget(app):
    session = orders(app)
    app.budget = Budget(max_calls=5)
    script(app, *[lambda body, n=index: tool(f"c{n}", "run_analysis", **DISTRIBUTE) for index in range(3)],
           lambda body: final("成文。[[p1]]\n<!--claims:new-->"), lambda body: verdict("b1"),
           lambda body: final("不应发出"))
    result = submit_request(app, session, QUESTION)
    assert (result["state"], result["calls"], result["executions"]) == ("committed", 5, 1)
    repeated = packet(app.transport.sent, 2, "c1")
    assert repeated["reused"] and repeated["execution_id"] == packet(app.transport.sent, 1, "c0")["execution_id"]
    reserved = packet(app.transport.sent, 3, "c2")
    assert reserved["error"] == "ReservedForDraft" and reserved["not_executed"]
    drafting, last = [call["body"] for call in app.transport.sent[2:4]]
    assert not drafting.get("tools") and not last.get("tools")
    assert sum(bool(re.search(r"(?:剩|余|可用)[^\d\n]*\b3\s*次", m.get("content") or ""))
               for m in drafting["messages"] if m["role"] == "user") == 1
    assert sum("剩余模型调用 2 次" in (m.get("content") or "")
               for m in last["messages"] if m["role"] == "user") == 1
    assert any(any(term in (m.get("content") or "") for term in ("未执行", "未运行", "未调用"))
               for m in last["messages"] if m["role"] == "user")

    other = orders(app)
    app.budget = Budget(max_calls=5)
    script(app, *[lambda body, n=index: tool(f"d{n}", "run_analysis", **DISTRIBUTE) for index in range(6)])
    stopped = submit_request(app, other, QUESTION)
    assert (stopped["state"], stopped["stop_reason"], stopped["calls"], stopped["executions"]) == (
        "committed", "budget_exhausted", 4, 1), "硬停后新增派发为零，已有产物按 D12 有限交付"
    assert len(app.transport.sent) == 9, "硬停后新增派发为零"
    limited = request_answer(app, other, stopped["request_id"])
    assert (limited["status"], limited["delivery"], limited["blocks"]) == ("stopped", "partial", [])
    assert "运行已停止（budget_exhausted）" in limited["body"] and "有效 5 个" not in limited["body"]


def test_deadline_stops_before_any_dispatch(app):
    session = orders(app)
    app.budget = Budget(max_calls=5, timeout_s=-1.0)
    script(app, lambda body: final("不应发出"))
    result = submit_request(app, session, QUESTION)
    assert (result["state"], result["stop_reason"], result["calls"]) == ("stopped", "budget_exhausted", 0)
    assert app.transport.sent == []


def test_capacity_is_measured_before_dispatch_and_critical_requests_are_refused(app):
    session = orders(app)
    config = app.config()
    narrow = replace(config, profile=replace(config.profile, context_tokens=1500))
    app.config = lambda: narrow
    script(app, lambda body: final("不应发出"))
    result = submit_request(app, session, QUESTION)
    assert (result["state"], result["stop_reason"], app.transport.sent) == ("stopped", "over_capacity", [])

    app.config = lambda: replace(config, profile=replace(config.profile, context_tokens=None))
    unconfirmed = submit_request(app, orders(app), QUESTION)
    assert (unconfirmed["state"], unconfirmed["stop_reason"]) == ("stopped", "capacity_unconfirmed")

    tools = tool_definitions(modes(), catalog())
    window, max_tokens = 40_000, 4096
    limit = window - window // 10 - max_tokens

    def sized(padding):
        return [{"role": "system", "content": "计数"}, {"role": "user", "content": "临界" + " x" * padding}]

    def tokens(messages):
        return count_input(config.profile.tokenizer, messages, tools, None)

    low, high = 0, limit,  # 二分找恰好到上限的填充；token 数随填充单调不减
    while low < high:
        middle = (low + high) // 2
        if tokens(sized(middle + 1)) <= limit:
            low = middle + 1
        else:
            high = middle
    messages = sized(low)
    while tokens(messages) < limit:  # 末尾逐个补齐到恰好相等
        messages = sized(low := low + 1)
    assert tokens(messages) == limit, "匹配 tokenizer 与模板把拟发请求恰好计到上限"
    pinned = replace(config, profile=replace(config.profile, context_tokens=window))
    assert assess_capacity(pinned, messages, tools, None, max_tokens)["decision"] == "ok"
    over = sized(low + 1)
    assert assess_capacity(pinned, over, tools, None, max_tokens)["decision"] == "over"


def test_pure_consultation_and_transport_failure(app):
    session = open_session(app)
    script(app, lambda body: final("同比是本期与上年同期相比的指标。\n<!--claims:none-->"))
    direct = submit_request(app, session, "解释一下同比的含义")
    assert (direct["state"], direct["executions"]) == ("committed", 0)
    assert read_attempt(app.store, direct["attempt_id"])["facts"]["candidate"]["claimed_new"] == "none"
    assert read_attempt(app.store, direct["attempt_id"])["facts"]["data_seen"] is False
    assert (direct["review"], len(app.transport.sent)) == ("none", 1), "直答零审核派发"

    script(app, lambda body: TransportError("timeout"))
    failed = submit_request(app, session, "再解释一下")
    assert (failed["state"], failed["stop_reason"], failed["calls"]) == ("failed", "timeout", 1)
    assert read_events(app.store, session)[-1]["payload"]["state"] == "failed"


def test_unconfigured_then_resend_runs_under_the_same_request(data_dir):
    bare = create_app(data_dir.parent / "bare-data", data_dir.parent / "bare-config",
                      transport=ScriptedTransport([]))
    session = open_session(bare)
    with pytest.raises(Unconfigured):
        submit_request(bare, session, "你好")
    assert len(list_model_calls(bare.store, session)) == 0
    bare.transport.steps.append(lambda body: final("OK"))
    assert save_settings(bare.config_dir, {**PRESET, "api_key": KEY}, bare.transport)[0]
    bare.transport.steps.append(lambda body: final("你好！<!--claims:none-->"))
    assert submit_request(bare, session, "你好")["state"] == "committed"


def test_resend_reads_back_and_follow_up_sees_prior_tool_pairs(app):
    session = orders(app)
    script(app, lambda body: tool("c1", "run_analysis", **DISTRIBUTE),
           lambda body: final("分布如下。[[p1]]\n<!--claims:new-->"),
           lambda body: verdict("b1"), lambda body: final("复述上一答。<!--claims:none-->"))
    first = submit_request(app, session, QUESTION, request_id="req_again")
    sent = len(app.transport.sent)
    again = submit_request(app, session, QUESTION, request_id="req_again")
    assert again["attempt_id"] == first["attempt_id"] and len(app.transport.sent) == sent
    with pytest.raises(Conflict):
        submit_request(app, session, "换个问法", request_id="req_again")
    follow = submit_request(app, session, "把上一答复述一遍")
    assert follow["attempt_id"] != first["attempt_id"]
    roles = [message["role"] for message in app.transport.sent[-1]["body"]["messages"]]
    assert roles == ["system", "user", "assistant", "tool", "assistant", "user"], "续问视图保留上一轮成组的工具对与正式答复"
