"""S5.1 — fixed local transport, actual registrations, transaction and cold reads."""
import json
import sqlite3

import pytest

from conftest import final, handoff, last_packet, orders, tool, verdict
from data_kratos.app import create_app
from data_kratos.read.api import request_answer, report_table, result_file
from data_kratos.runtime import api, _publish, _loop
from data_kratos.storage.api import read_events, read_request_answer, read_history
from test_fix_checklist import clock, COUNT, run_python
from test_t09_publication import distribute, GOOD
from test_v04_reports import command


@pytest.mark.parametrize("fault", ["db", "dbboth", "lost", "lostboth", "notify", "lost_packet"])
def test_commit_readback(app, monkeypatch, fault):
    sid = orders(app)
    write = _publish.commit_answer
    writes = []

    def commit(*args):
        writes.append(1)
        if fault.startswith("db"):
            raise sqlite3.OperationalError("no write")
        result = write(*args)
        if fault.startswith("lost"):
            raise sqlite3.OperationalError("receipt lost")
        return result

    def failed(*args):
        raise sqlite3.OperationalError("unavailable")

    monkeypatch.setattr(_publish, "commit_answer", commit)
    if fault.endswith("both"):
        monkeypatch.setattr(_publish, "read_request_answer", failed)
    if fault == "notify":
        app.hooks["after_commit"] = failed
    if fault == "lost_packet":
        monkeypatch.setattr(_loop, "_record_execution", failed)
    app.transport.steps[:] = [distribute("d"), lambda _: final(GOOD), lambda _: verdict("b1")]
    state = api.submit_request(app, sid, "分布", request_id="req_fault")
    cold = create_app(app.store.root, app.config_dir, transport=app.transport)
    assert api.submit_request(cold, sid, "分布", request_id="req_fault") == state
    answer = read_request_answer(cold.store, "req_fault")
    ended = [e["payload"] for e in read_events(cold.store, sid) if e["kind"] == "turn_ended"]
    assert len(ended) == 1 and ended[0]["state"] == state["state"]
    assert len(writes) == (0 if fault == "lost_packet" else 1)
    assert len(app.transport.sent) == (1 if fault == "lost_packet" else 3)
    print(fault, state["state"], state["stop_reason"], state["delivery"], ended)
    if fault.startswith("db") or fault == "lost_packet":
        assert not answer and state["state"] == "failed"
        if fault.startswith("db"):
            assert state["stop_reason"] == "commit_failed"
    else:
        assert state["state"] == "committed" and answer["answer_id"] == state["answer_id"]
        assert state["delivery"] == "full"
        assert len([e for e in read_events(cold.store, sid) if e["kind"] == "answer_committed"]) == 1
        assert sum("P25" in str(m) for m in read_history(cold.store, sid) if m["role"] == "assistant") == 1


QUESTIONS = ("排除作废，只要按店单数。", "排除作废，交按店单数和明细。", "排除作废，按店计单，禁止交明细。")


@pytest.mark.parametrize("question", QUESTIONS)
@pytest.mark.parametrize("stop", ["filter", "sum", "before_commit", "after_commit"])
def test_independent(app, monkeypatch, question, stop):
    now = clock(app, monkeypatch)
    sid = api.open_session(app)
    src = api.upload_source(app, sid, "shops.csv", "店,状态,明细号\n东,正常,X1\n西,作废,X2\n东,正常,X3\n".encode())
    both = question == QUESTIONS[1]
    calls = []

    def compute(name, ref, method, mark, **params):
        return tool(name, "run_analysis", mode="method", method=method + "@1", inputs=[dict(name="t", ref=ref)],
                    args=dict(input="t", **params), **({"independent": ["table"]} if mark else {}))

    def group(_):
        table = last_packet(app.transport.sent, "filter")["results"][0]
        assert table["preview"] == [["东", "正常", "X1"], ["东", "正常", "X3"]]
        return compute("sum", table["ref"], "aggregate.groups", True, group_by=["店"],
                       aggregations=[dict(op="SIZE", name="单数")])

    def draft(_):
        assert last_packet(app.transport.sent, "sum")["results"][0]["preview"] == [["东", 2]]
        return final(handoff("正式分析 [[p3]]" + (" [[p1]]" if both else ""),
                             *[dict(kind="table", block="b1", ref=r) for r in (["p1", "p3"] if both else ["p3"])]))

    def expire(*_):
        app.hooks.pop(stop, None)
        calls.append(stop)
        now[0] += 1000

    if stop in ("filter", "sum"):
        emit = _loop._emit

        def after(*args):
            emit(*args)
            if args[-1].get("stage") == "computed" and args[-1]["call_id"] == stop:
                expire()

        monkeypatch.setattr(_loop, "_emit", after)
    else:
        app.hooks[stop] = expire
    app.transport.steps[:] = [
        lambda _: compute("filter", src["ref"], "transform.table", both,
                          steps=[dict(op="filter", where=dict(column="状态", operator="ne", value="作废"))]),
        group, draft, lambda _: verdict("b1")]
    result = api.submit_request(app, sid, question)
    assert calls == [stop], result
    assert len(app.transport.sent) == {"filter": 1, "sum": 2}.get(stop, 4)
    cold = create_app(app.store.root, app.config_dir, transport=app.transport)
    answer = request_answer(cold, sid, result["request_id"])
    if stop == "filter" and not both:
        assert not answer and result["state"] == "stopped"
        return
    assert answer["status"] == ("complete" if stop == "after_commit" else "stopped")
    assert ("正式分析" in answer["body"]) == (stop == "after_commit")
    assert len(answer["products"]) == int(both) + int(stop != "filter")
    contents = [result_file(cold, sid, ref, "csv")["data"].decode("utf-8-sig") for ref in answer["products"]]
    assert any("X1" in s for s in contents) == both
    assert any("单数" in s for s in contents) == (stop != "filter")
    saved = api.save_report(cold, command(cold, sid, answer["answer_id"]))
    rows = [report_table(cold, saved["report_id"], ref)["rows"] for ref in answer["products"]]
    assert ("X1" in json.dumps(rows)) == both


def test_unmarked_count_only(app, monkeypatch):
    now = clock(app, monkeypatch)
    session = orders(app)
    real = _loop._record_execution

    def expire(*args):
        packet = real(*args)
        now[0] += 1000
        return packet

    monkeypatch.setattr(_loop, "_record_execution", expire)
    app.transport.steps[:] = [run_python(code=COUNT)]
    result = api.submit_request(app, session, "一共几笔订单？")
    view = request_answer(app, session, result["request_id"])
    assert [v["kind"] for v in view["product_views"]] == ["value"]


def test_unreadable_attempt_is_transient_and_does_not_resend(app, monkeypatch):
    from data_kratos.runtime import _run

    sid = orders(app)
    app.transport.steps[:] = [distribute("d"), lambda _: final(GOOD), lambda _: verdict("b1")]
    done = api.submit_request(app, sid, "分布")
    with monkeypatch.context() as patch:
        def unreadable(*args):
            raise sqlite3.OperationalError("unavailable")

        patch.setattr(_run, "request_attempts", unreadable)
        pending = _run.readback(app, dict(done, session_id=sid))
        assert pending["state"] == "unknown" and pending["answer_id"] is None
    assert api.request_state(app, done["request_id"]) == done
    assert len(app.transport.sent) == 3


@pytest.mark.parametrize("change", ["revision", "withdraw", "multiple", "superseded"])
def test_unqualified_mark_does_not_expand_scope(app, monkeypatch, change):
    now = clock(app, monkeypatch)
    sid = orders(app)
    original = _loop._record_execution

    def interrupt(client, attempt, *args):
        packet = original(client, attempt, *args)
        if change == "revision":
            api.add_run_input(client, sid, attempt["attempt_id"], "r1", "不交明细。")
        elif change == "withdraw":
            api.revoke_source(client, sid, "source:orders:v1")
        if change != "superseded":
            now[0] += 1000
        return packet

    monkeypatch.setattr(_loop, "_record_execution", interrupt)
    code = COUNT + ("emit_table('second', orders)\n" if change == "multiple" else "")
    app.transport.steps[:] = [run_python(code=code, independent=["table"]),
                              lambda _: final(handoff("笔数 [[p2]]", dict(kind="value", ref="p2")))]
    app.hooks["before_review"] = lambda _: now.__setitem__(0, now[0]+1000)
    done = api.submit_request(app, sid, "交笔数及明细。")
    assert done["stop_reason"] == "budget_exhausted"
    view = request_answer(app, sid, done["request_id"])
    if change == "withdraw":
        assert not view
    else:
        assert [p["kind"] for p in view["product_views"]] == ["value"]


def test_precondition_change_then_deadline_keeps_only_reviewed_items(app, monkeypatch):
    now = clock(app, monkeypatch)
    sid = orders(app)
    write = _publish.commit_answer
    writes = []

    def change(*args):
        writes.append(args[1]["status"])
        if len(writes) == 1:
            now[0] += 1000
            return "changed"
        return write(*args)

    monkeypatch.setattr(_publish, "commit_answer", change)
    draft = handoff("分布 [[p1]]", dict(kind="summary", ref="p1"), dict(kind="text", label="解释", block="b1"))
    app.transport.steps[:] = [distribute("d"), lambda _: final(draft), lambda _: verdict("b1")]
    done = api.submit_request(app, sid, "分布和解释")
    view = request_answer(app, sid, done["request_id"])
    assert writes == ["complete", "complete", "stopped"]
    assert view["blocks"] == [] and len(view["products"]) == 1
    assert view["delivery"] == "partial" and "解释" in view["body"]
    assert len(app.transport.sent) == 3
