"""V03-08. Normal-entry capacity, canonical history, and first-write fault witnesses."""

from contextlib import closing
import json
import sqlite3
from dataclasses import replace
from hashlib import sha256

import pytest
from conftest import final, handoff, last_packet, tool, verdict
from data_kratos.app import create_app
from data_kratos.contracts.codec import compact
from data_kratos.contracts.errors import Unavailable
from data_kratos.context.api import history_prefix_view, history_segment
from data_kratos.evidence.read_api import authorized_history
from data_kratos.llm.api import sse
from data_kratos.read.api import pending_card, request_answer, result_view
from data_kratos.runtime import _dispatch, _loop, api as runtime
from data_kratos.storage.api import (append_history, list_model_calls, read_events, read_history, read_history_prefix,
                                     read_result, request_attempts, save_history_prefix)
from test_t13_confirmation import BOTH, FINAL_85, compute, waiting_for

BYTES = " 数据" * 30_000
TOKENS = " 0" * 40_000
NEAR = " 0" * 5_000
ANSWER = "已处理当前问题。<!--claims:none-->"
INDEX = "[已闭合历史索引]"


def reply(app, session, question, *, request_id=None):
    app.transport.steps[:] = [lambda _: final(ANSWER)]
    run = runtime.submit_request(app, session, question, request_id=request_id)
    assert run["state"] == "committed", run
    return run


def active_window(app, session):
    reply(app, session, "近期第一轮")
    reply(app, session, "近期第二轮")


def messages(app, call=-1):
    return app.transport.sent[call]["body"]["messages"]


def audit_log(app, session, run):
    return list_model_calls(app.store, session, run["request_id"])


def set_input_limit(app, limit):
    config = replace(app.config(), max_input_tokens=limit)
    app.config = lambda: config


def assert_shape(sent):
    waiting = set()
    for message in sent:
        if message["role"] == "tool":
            waiting.remove(message["tool_call_id"])
        else:
            assert not waiting
            waiting = {call["id"] for call in message.get("tool_calls", ())}
    assert not waiting


@pytest.mark.parametrize("legacy", [False, True])
def test_history_distinguishes_an_original_question_from_identical_card_text(app, legacy):
    session, pending = waiting_for(app)
    app.transport.steps[:] = [compute(), FINAL_85, lambda _: verdict("b1")]
    runtime.answer_confirmation(app, session, pending["card_id"], BOTH)
    [confirmation] = [row for row in read_history(app.store, session) if row.get("user_message") == "confirmation"]
    identical = confirmation["message"]["content"]
    if legacy:
        with closing(sqlite3.connect(app.store.root / "kratos.db")) as conn, conn:
            conn.execute("UPDATE history SET payload=json_remove(payload,'$.confirmation_card_id') WHERE seq=?",
                         (confirmation["seq"],))
    asked = reply(app, session, identical)
    active_window(app, session)
    reply(app, session, "当前轮")
    runtime.revoke_source(app, session, "source:ledger:v1")
    raw = read_history(app.store, session)
    [question] = [row for row in raw if row["request_id"] == asked["request_id"] and row["role"] == "user"]
    ref = f"history:{question['seq']}"
    assert history_segment(app.store, session, ref=ref)["content"] == identical
    assert [item["history_ref"] for item in history_segment(app.store, session, query=pending["card_id"])["candidates"]] == [ref]
    with pytest.raises(Unavailable):
        history_segment(app.store, session, ref=f"history:{confirmation['seq']}")
    visible = {row["seq"]: row["message"]["content"] for row in authorized_history(app.store, session, raw)}
    assert visible[question["seq"]] == identical and visible[confirmation["seq"]] != identical
    index = history_prefix_view(app, session, raw[-1]["seq"]).index
    assert ref in {turn.get("question") for turn in index["turns"]}


@pytest.mark.parametrize(("padding", "limit", "cause", "signals"), [
    pytest.param(BYTES, None, "bytes_target", (True, False, False), id="bytes-only"),
    pytest.param(TOKENS, None, "soft_target", (False, True, False), id="tokens-only"),
    pytest.param(NEAR, 15_000, "near_limit", (False, False, True), id="near-hard-limit"),
])
def test_independent_pressure_compresses_then_sends_one_measured_wire(app, padding, limit, cause, signals):
    session = runtime.open_session(app)
    original = reply(app, session, "首轮原文标记" + padding)
    active_window(app, session)
    app.history_prefix = True
    if limit:
        set_input_limit(app, limit)
    baseline = len(app.transport.sent)
    run = reply(app, session, "当前请求必须原样供给")
    [physical] = audit_log(app, session, run)
    capacity = physical["capacity"]
    proof = capacity["history_prefix"]
    before = proof["before"]
    assert (before["bytes_exceeded"], before["soft_exceeded"], before["near_limit"]) == signals
    assert proof["trigger"] == cause and proof["projection"] == "prefix"
    assert before["input_bytes"] > capacity["input_bytes"] and before["input_tokens"] > capacity["input_tokens"]
    assert capacity["decision"] == "ok" and len(app.transport.sent) == baseline + 1
    body = compact(app.transport.sent[-1]["body"]).encode("utf-8")
    assert (len(body), sha256(body).hexdigest()) == (capacity["input_bytes"], capacity["input_sha256"])
    sent = messages(app)
    assert sent[1]["content"].startswith(INDEX)
    assert f"answer:{original['answer_id']}" in sent[1]["content"]
    assert all(not msg.get("content", "").startswith("首轮原文标记") for msg in sent)
    assert [msg["content"].split("\n", 1)[0] for msg in sent if msg["role"] == "user"][-3:] == [
        "近期第一轮", "近期第二轮", "当前请求必须原样供给",
    ]
    raw = read_history(app.store, session)
    assert raw[0]["message"]["content"] == "首轮原文标记" + padding
    index, digest = read_history_prefix(app.store, session)
    assert digest == proof["index_sha256"]
    assert json.loads(index)["turns"][0]["question"] == f"history:{raw[0]['seq']}"
    print(cause, before["input_tokens"], before["input_bytes"], capacity["input_tokens"], capacity["input_bytes"])


def saved_table(app, session, *, padding=NEAR):
    src = runtime.upload_source(app, session, "first.csv", ("day,amount\n" + "".join(
        f"{day},{day}\n" for day in range(1, 31))).encode())
    app.transport.steps[:] = [
        lambda _: tool("old-table", "run_analysis", mode="python",
                       inputs=[{"name": "t", "ref": src["ref"]}], code="emit_table('days', data('t'))"),
        lambda _: final(handoff("前段独有文字，旧窗口含 30 行。[[p1]]", dict(kind="table", ref="p1"))),
        lambda _: verdict("b1"),
    ]
    run = runtime.submit_request(app, session, "早期日表原问：" + padding)
    answer = request_answer(app, session, run["request_id"])
    [ref] = answer["products"]
    return src, ref, run, answer


def test_prefix_preserves_late_revision_pending_card_current_pages_and_tool_pairs(app, monkeypatch):
    session = runtime.open_session(app)
    source, ref, original, answer = saved_table(app, session, padding=BYTES)
    active_window(app, session)
    ask = {"subjects": [source["ref"]], "fixed_subjects": [source["ref"]], "questions": [{
        "id": "scope", "question": "仍待回答的实际口径？", "impact": "口径影响窗口。",
        "options": [{"id": "a", "label": "全部"}, {"id": "b", "label": "指定窗口"}],
    }]}
    app.transport.steps[:] = [lambda _: tool("pending", "ask_user", **ask)]
    waiting = runtime.submit_request(app, session, "另外先确认旧口径")
    assert waiting["state"] == "awaiting_confirmation"
    card = pending_card(app, waiting["attempt_id"])
    app.history_prefix = True
    revision = "撤回 30 日窗口，改为最近 7 日，保原数据源。"
    injected = []
    stream = _dispatch.stream_request

    def late_input(request, *args, **kwargs):
        if request.purpose == "analysis" and not injected:
            [attempt] = request_attempts(app.store, "req_prefix_revision")
            injected.append(runtime.add_run_input(app, session, attempt["attempt_id"], "rev-prefix", revision))
        return stream(request, *args, **kwargs)

    monkeypatch.setattr(_dispatch, "stream_request", late_input)
    seq = next(row["seq"] for row in read_history(app.store, session)
               if row["request_id"] == original["request_id"] and row["formal"])
    explore = [
        ("current-page", "inspect", json.dumps({"kind": "result", "ref": ref, "offset": 5, "limit": 25})),
        ("original-answer", "inspect", json.dumps({"kind": "history", "ref": f"history:{seq}"})),
    ]
    app.transport.steps[:] = [
        lambda _: sse(calls=explore, finish="tool_calls"),
        lambda _: tool("new-window", "run_analysis", mode="python", inputs=[{"name": "t", "ref": source["ref"]}],
                       code="emit_value('last7', int(data('t')['amount'].tail(7).sum()))"),
        lambda _: final("最近 7 日的合计为 189。[[p1]]<!--claims:new-->"),
        lambda _: verdict("b1"),
    ]
    started = len(app.transport.sent)
    run = runtime.submit_request(app, session, "这轮补读旧表并确认窗口", request_id="req_prefix_revision")
    assert (run["state"], run["executions"], len(app.transport.sent)) == ("committed", 1, started + 4)
    calls = audit_log(app, session, run)
    assert [call["purpose"] for call in calls] == ["analysis", "analysis", "analysis", "review"]
    assert all(call["capacity"]["history_prefix"]["projection"] == "prefix" for call in calls[:3])
    assert calls[0]["capacity"]["history_prefix"]["fallback"] == "revision_changed"
    assert injected[0]["state"] == "pending"
    first, second = messages(app, started), messages(app, started + 1)
    assert all(any(msg["content"] == revision for msg in sent) for sent in (first, second))
    for sent in (first, second):
        assert_shape(sent)
        assert any(card["card_id"] in msg.get("content", "") for msg in sent)
        assert any(msg.get("tool_call_id") == "pending" for msg in sent)
    page = last_packet(app.transport.sent, "current-page")
    assert page["rows"] == [[day, day] for day in range(6, 31)] and page["offset"] == 5
    exact = last_packet(app.transport.sent, "original-answer")
    assert (exact["answer_id"], exact["body"], exact["products"]) == (answer["answer_id"], answer["body"], [{"ref": ref}])
    [new] = request_answer(app, session, run["request_id"])["products"]
    assert result_view(app, session, new)["data"]["value"] == 189
    assert request_answer(app, session, original["request_id"])["products"] == [ref]
    assert pending_card(app, waiting["attempt_id"]) == card


@pytest.mark.parametrize("fault", ["invalid_index", "missing", "corrupt", "revoked"])
def test_first_write_rebuilds_and_falls_back_after_index_or_evidence_changes(app, monkeypatch, fault):
    session = runtime.open_session(app)
    source, ref, original, _ = saved_table(app, session)
    side = runtime.upload_source(app, session, "separate.csv", b"amount\n87654321\n")
    app.transport.steps[:] = [
        lambda _: tool("second-table", "run_analysis", mode="python",
                       inputs=[{"name": "x", "ref": side["ref"]}], code="emit_table('side', data('x'))"),
        lambda _: final(handoff("独立的结果仍可读。[[p1]]", dict(kind="table", ref="p1"))),
        lambda _: verdict("b1"),
    ]
    independent = runtime.submit_request(app, session, "保留独立明细")
    active_window(app, session)
    # This case needs pressure AND enough room to send the authorized baseline.
    # Measure the actual baseline once. Keep that limit fixed on rebuild,
    # regardless of catalog growth and the generated identities.
    assess = _loop.assess_capacity
    limit = None

    def at_capacity(config, *args):
        nonlocal limit
        if limit is None:
            limit = assess(config, *args)["input_tokens"]
            assert assess(replace(config, max_input_tokens=limit-1), *args)["decision"] == "over"
        return assess(replace(config, max_input_tokens=limit), *args)

    monkeypatch.setattr(_loop, "assess_capacity", at_capacity)
    app.history_prefix = True
    original_transport = _dispatch.stream_request
    changes = []
    original_rows = read_history(app.store, session)

    def mutate(request, *args, **kwargs):
        if not changes:
            assert request.messages[1]["content"].startswith(INDEX)
            if fault == "invalid_index":
                data, _ = read_history_prefix(app.store, session)
                corrupted = json.loads(data)
                corrupted["turns"][0]["answer_history"] = "history:99999999"
                payload = compact(corrupted)
                save_history_prefix(app.store, session, payload, sha256(payload.encode()).hexdigest())
            elif fault in ("missing", "corrupt"):
                digest = read_result(app.store, ref)["artifact_sha"]
                path = app.store.root / "artifacts" / digest[:2] / digest
                if fault == "missing":
                    path.unlink()
                else:
                    path.write_bytes(b"corrupt fixture")
            else:
                runtime.revoke_source(app, session, source["ref"])
        changes.append(request.messages)
        return original_transport(request, *args, **kwargs)

    monkeypatch.setattr(_dispatch, "stream_request", mutate)
    count = len(app.transport.sent)
    run = reply(app, session, "短请求可沿授权原文回退")
    [physical] = audit_log(app, session, run)
    proof = physical["capacity"]["history_prefix"]
    assert proof["before"]["near_limit"] and proof["before"]["decision"] == "ok", proof
    assert proof["projection"] == "baseline" and len(changes) == 2
    assert len(app.transport.sent) == count + 1
    assert read_history(app.store, session)[:len(original_rows)] == original_rows
    assert all(not msg.get("content", "").startswith(INDEX) for msg in messages(app))
    assert_shape(messages(app))
    if fault == "invalid_index":
        assert proof["fallback"] == "invalid_index"
        assert "99999999" not in read_history_prefix(app.store, session)[0]
    elif fault == "revoked":
        assert not proof["unavailable"] and "前段独有文字" in compact(messages(app))
        assert request_answer(app, session, original["request_id"])["products"] == [ref]
    else:
        assert fault in proof["unavailable"] and "前段独有文字" not in compact(messages(app))
        assert request_answer(app, session, original["request_id"])["products"] == []
        [unaffected] = request_answer(app, session, independent["request_id"])["products"]
        assert result_view(app, session, unaffected)["rows"] == [[87654321]]
    print(fault, proof["fallback"], proof["unavailable"], len(app.transport.sent) - count)


@pytest.mark.parametrize(("condition", "reason"), [
    ("over", "over_capacity"), ("unknown", "capacity_unconfirmed"), ("incomplete", "history_unavailable"),
])
def test_refusal_is_logged_with_zero_physical_dispatches(app, condition, reason, monkeypatch):
    session = runtime.open_session(app)
    original = reply(app, session, "首轮：" + NEAR)
    active_window(app, session)
    if condition == "incomplete":
        append_history(app.store, session, original["attempt_id"], original["request_id"], [{
            "role": "assistant", "content": "", "tool_calls": [
                {"id": "never-closed", "type": "function", "function": {"name": "inspect", "arguments": "{}"}}],
        }])
    config = app.config()
    if condition == "unknown":
        config = replace(config, profile=replace(config.profile, tokenizer=None))
    else:
        config = replace(config, max_input_tokens=6000)
    reopened = create_app(app.store.root, app.config_dir, transport=app.transport, history_prefix=True)
    reopened.config = lambda: config
    # A worker opened by the earlier app can still own this same database and session.
    from data_kratos.runtime import _run
    monkeypatch.setattr(runtime, "_wake", lambda owner, sid: _run.wake(app, sid))
    before = len(reopened.transport.sent)
    reopened.transport.steps.clear()
    run = runtime.submit_request(reopened, session, "当前原问不能裁掉：" + NEAR)
    assert (run["state"], run["stop_reason"], run["executions"]) == ("stopped", reason, 0)
    assert len(reopened.transport.sent) == before and audit_log(reopened, session, run) == []
    [event] = [event for event in read_events(reopened.store, session)
               if event["attempt_id"] == run["attempt_id"] and event["kind"] == "capacity_refused"]
    assert event["payload"]["reason"] == reason
    measured = event["payload"]["capacity"]
    if condition == "over":
        assert measured["history_prefix"]["projection"] == "prefix"
        assert measured["history_prefix"]["range_only"]
        assert measured["input_tokens"] > measured["limit"]
    elif condition == "unknown":
        assert measured["input_tokens"] is None
        assert measured["history_prefix"]["candidate"]["decision"] == "unconfirmed"
    else:
        assert measured["history_prefix"]["fallback"] == "tool_pair_incomplete"
    assert request_answer(reopened, session, original["request_id"]) is not None
    print(reason, measured["input_tokens"], measured.get("limit"), len(audit_log(reopened, session, run)))
