"""S5 定向返修。走实际交接、登记、事务和网页读回，传输只用合成回放。"""
import sqlite3
from threading import Event

import pytest

from conftest import final, handoff, last_packet, orders, tool, verdict
from data_kratos.app import create_app
from data_kratos.read import api as read
from data_kratos.runtime import _loop, _publish, _run, _tools, api
from data_kratos.storage.api import read_events, read_history, read_request_answer
from test_fix_checklist import clock
from test_t09_publication import GOOD, distribute
from test_v03_run_control import post, web_at
from test_v04_reports import command


@pytest.mark.parametrize("when", ["pending", "late", "renewed", "revised", "original"])
def test_stop_after_draft_revision(app, monkeypatch, when):
    now = clock(app, monkeypatch)
    sid = api.open_session(app)
    ref = api.upload_source(app, sid, "shop.csv", b"shop,id,ok\nA,D1,1\nA,D2,0\n")["ref"]
    seal = _loop.seal_draft
    seen = []

    def at_seal(store, aid, facts):
        if not seen and when != "original":
            api.add_run_input(app, sid, aid, "r1", "禁止交明细，只交汇总。")
        seen.append(seal(store, aid, facts))
        if when == "pending":
            now[0] += 1000
        return seen[-1]

    def revise(body):
        assert any(m["content"] == "禁止交明细，只交汇总。" for m in body["messages"])
        if when == "late":
            now[0] += 1000
        if when == "renewed":
            return method("renewed", last_packet(app.transport.sent, "ok")["results"][0]["ref"],
                          "aggregate.groups", group_by=["shop"], aggregations=[dict(name="n", op="SIZE")])
        return final(handoff("汇总 [[p3]]", dict(kind="table", ref="p3")))

    def method(name, source, method, **args):
        return tool(name, "run_analysis", inputs=[dict(name="t", ref=source)], mode="method",
                    method=method+"@1", args=args, independent=["table"])

    original = _loop._record_execution

    def record(*args):
        packet = original(*args)
        if when == "renewed" and args[3] == "renewed":
            now[0] += 1000
        return packet

    monkeypatch.setattr(_loop, "_record_execution", record)
    monkeypatch.setattr(_loop, "seal_draft", at_seal)
    app.hooks["before_review"] = lambda _: now.__setitem__(0, now[0]+1000)
    app.transport.steps[:] = [
        lambda _: method("ok", ref, "transform.table", steps=[dict(op="filter", where=dict(
            column="ok", operator="eq", value=1))]),
        lambda _: method("sum", last_packet(app.transport.sent, "ok")["results"][0]["ref"],
                         "aggregate.groups", group_by=["shop"], aggregations=[dict(name="n", op="SIZE")]),
        lambda _: final(handoff("明细 [[p1]] 与汇总 [[p3]]", dict(kind="table", ref="p1"),
                                dict(kind="table", ref="p3"))), revise]
    result = api.submit_request(app, sid, "过滤有效订单，交明细及分店汇总。")
    assert result["stop_reason"] == "budget_exhausted"
    assert (seen[0] == "pending") == (when != "original")
    assert len(app.transport.sent) == (4 if when in ("late", "renewed", "revised") else 3)
    cold = create_app(app.store.root, app.config_dir, transport=app.transport)
    answer = read.request_answer(cold, sid, result["request_id"])
    files = [read.result_file(cold, sid, ref, "csv")["data"].decode("utf-8-sig")
             for ref in answer["products"]] if answer else []
    print(when, seen, result["state"], files)
    assert any("D1" in csv for csv in files) == (when == "original")
    if when in ("original", "renewed", "revised"):
        assert any("shop,n" in csv for csv in files)
    if answer:
        assert answer["blocks"] == []
        saved = api.save_report(cold, command(cold, sid, answer["answer_id"]))
        rows = [read.report_table(cold, saved["report_id"], p)["rows"] for p in answer["products"]]
        assert ("D1" in str(rows)) == (when == "original")


@pytest.mark.parametrize("values,check,coverage", [
    (("1.005", "1.005"), False, "unknown"), (("1.005", "4"), False, "unknown"),
    (("1.005", "1.005"), True, "full"), (("0", "0"), False, "full"), (("2", "4"), False, "full")])
def test_grouped_unknown(app, values, check, coverage):
    sid = api.open_session(app)
    ref = api.upload_source(app, sid, "g.csv", f"site,v\nA,{values[0]}\nB,{values[1]}\n".encode())["ref"]
    tables = []

    def draft(_):
        table = last_packet(app.transport.sent, "g")["results"][0]
        tables.append(table)
        item = dict(kind="text", block="b1") if check else dict(kind="table", ref="p1")
        return final(handoff(("均无有效金额。" if check else "各站小计。")+"[[p1]]", item))

    app.transport.steps[:] = [lambda _: tool("g", "run_analysis", mode="method",
        inputs=[dict(name="t", ref=ref)], method="aggregate.groups@1",
        args=dict(group_by=["site"], aggregations=[dict(name="amount", op="SUM", column="v")])),
        draft, lambda _: verdict("b1")]
    state = api.submit_request(app, sid, "只核查金额有效性" if check else "分别求两站金额小计")
    ans = read.request_answer(app, sid, state["request_id"])
    print(values, tables[0]["preview"], ans["delivery"], ans["body"])
    assert [r[-1] for r in tables[0]["preview"]] == [None if x == "1.005" else int(x) for x in values]
    assert ans["delivery"] == coverage
    if coverage == "unknown":
        assert "无有效" in ans["body"] and "amount" in ans["body"]


@pytest.mark.parametrize("first,recompute", [(2, False), (2, True), (3, False)])
def test_wider_key_check_supersedes_measured_subset(app, first, recompute):
    sid = api.open_session(app)
    inputs = []
    for name, key in zip("abc", "112"):
        ref = api.upload_source(app, sid, name+".csv", (
            f"period,unit,amount,oid,alt\n2026-02,CNY,5,{key},{name}\n").encode())["ref"]
        api.confirm_source_description(app, sid, ref, 0, dict(grain="每行一笔", columns={
            "amount": dict(meaning="实收", unit="CNY"), "oid": dict(meaning="跨店唯一订单号"),
            "alt": dict(meaning="全局交易流水号")}))
        inputs.append(dict(name=name, ref=ref))
    turn = dict(session_id=sid, attempt_id="wide", request_id="test", facts={}, question="核互斥，实收可加")

    def run(n, label, **kwargs):
        args = dict(sources=[t["ref"] for t in inputs[:n]], amount_column="amount", month_column="period",
                    unit_column="unit", additive_measure="实收", disjoint="yes", additive="yes", **kwargs)
        return _tools.run_analysis(app, turn, dict(mode="method", method="total.sources@1",
                                   inputs=inputs[:n], args=args, recompute=recompute), label)

    assert run(first, "collision", global_key="oid")["key_check"]["shared_keys"] == 1
    if first == 2:
        first_scope = turn["facts"]["source_limits"][0]
        original = first_scope["sources"].copy()
        # A failed key check on a wider scope cannot clear the known collision.
        if not recompute:
            assert run(3, "unverified", global_key="absent")["key_check"]["limits"]
            assert run(3, "retry")["key_check"]["shared_keys"] == 1
        assert first_scope["sources"] == original
    good = run(3, "fixed", global_key="alt")
    assert good["key_check"]["shared_keys"] == 0 and good["results"][-1]["stats"]["total_amount"] == 15
    repeat = run(3, "again")
    print(first, recompute, repeat.get("key_check", {}).get("shared_keys"), repeat["status"])
    assert repeat["results"][-1]["stats"].get("total_amount") == 15
    if first == 2:
        # Replay the real check with one description revision changed or only part of the group covered.
        scope = {**original, inputs[2]["ref"]: 1}
        params = dict(amount_column="amount", month_column="period", unit_column="unit", additive_measure="实收")
        for source_set in ({**scope, inputs[0]["ref"]: 2}, {inputs[0]["ref"]: 1, inputs[2]["ref"]: 1}):
            check = {**good["key_check"], "members": [m for m in good["key_check"]["members"]
                                                      if m["source"] in source_set]}
            test = {"facts": {"source_limits": [first_scope]}}
            _tools._remember_limits(test, dict(good, key_check=check), source_set, params)
            assert test["facts"]["source_limits"] == [first_scope]
        restricted = {**first_scope, "conditions": {**first_scope["conditions"],
                      "additive": {"value": "no", "origin": "author"}}}
        test = {"facts": {"source_limits": [restricted]}}
        _tools._remember_limits(test, good, scope, params)
        remaining, = test["facts"]["source_limits"]
        assert not remaining.get("key_check") and remaining["conditions"]["additive"]["value"] == "no"


@pytest.mark.parametrize("written", [True, False])
def test_web_status_unreadable_then_restored(app, monkeypatch, written):
    sid = orders(app)
    request_id = "req_poll"
    writes = []
    bad = Event()
    finished = Event()
    commit, complete = _publish.commit_answer, _run.complete

    def interrupt(*args):
        writes.append(1)
        if written:
            commit(*args)
        bad.set()
        raise sqlite3.OperationalError("receipt unavailable")

    def finish(aid):
        complete(aid)
        finished.set()

    def guarded(original):
        def unavailable(*args, **kwargs):
            if bad.is_set():
                raise sqlite3.OperationalError("reading unavailable")
            return original(*args, **kwargs)
        return unavailable

    monkeypatch.setattr(_publish, "commit_answer", interrupt)
    monkeypatch.setattr(_run, "complete", finish)
    for module, name in [(_publish, "read_request_answer"), (_publish, "read_attempt"),
                         (_run, "request_attempts"), (read, "session_turn_records")]:
        monkeypatch.setattr(module, name, guarded(getattr(module, name)))
    app.transport.steps[:] = [distribute("d"), lambda _: final(GOOD), lambda _: verdict("b1")]
    with web_at(app) as web:
        accepted = post(web, f"/api/sessions/{sid}/requests", question="分布", request_id=request_id)
        assert finished.wait(15) and bad.is_set()
        path = f"/api/requests/{request_id}"
        turns = f"/api/sessions/{sid}/turns"
        lost = [(web.get(path), web.get(turns)) for _ in range(2)]
        print("unreadable", written, [(x.status_code, x.json()) for x in lost[0]])
        status = api.request_state(app, request_id)
        bad.clear()
        assert status["state"] == "unknown" and status["request_id"] == request_id
        found = web.get(path).json()
        turn, = web.get(turns).json()
        expected = "committed" if written else "failed"
        assert turn["state"] == found["state"] == expected
        assert found["attempt_id"] == turn["attempt_id"] == accepted["attempt_id"]
        assert turn["answer_id"] == found["answer_id"]
        assert bool(found["answer_id"]) == written
        cold = create_app(app.store.root, app.config_dir, transport=app.transport)
        assert api.start_request(cold, sid, "分布", request_id=request_id)["attempt_id"] == accepted["attempt_id"]
        assert bool(read_request_answer(cold.store, request_id)) == written
        assert sum("P25" in str(m) for m in read_history(cold.store, sid) if m["role"] == "assistant") == int(written)
        assert len(writes) == 1 and len(app.transport.sent) == 3
        events = [e["kind"] for e in read_events(cold.store, sid)]
        print("restored", found["state"], found["stop_reason"], events.count("turn_ended"))
        assert all(x.status_code == 503 and x.json()["reason"] == "commit_unconfirmed"
                   for pair in lost for x in pair)
        assert events.count("turn_ended") == 1
        assert events.count("answer_committed") == int(written)
