"""V03-04 B 从正常入口核持久队列、安全派发边界及冷恢复。"""

import json
import subprocess
import sys
from contextlib import contextmanager
from threading import Event, Thread
from time import monotonic, sleep

from conftest import admitted_client, final, tool, verdict
from data_kratos.app import create_app
from data_kratos.clients.web import Web
from data_kratos.contracts.errors import Unavailable
from data_kratos.runtime import _loop, _tools, api as runtime
from data_kratos.storage.api import list_model_calls, read_attempt
from test_t13_confirmation import ASK, BOTH, FINAL_85, compute, ledger, waiting_for


@contextmanager
def web_at(app):
    server, _ = Web(app).listen()
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    client = admitted_client(server)
    try:
        yield client
    finally:
        client.close()
        server.shutdown()
        server.server_close()
        worker.join(3)


def post(web, path, **body):
    reply = web.post(path, json=body)
    assert reply.status_code == 200, reply.text
    return reply.json()


def wait_for(web, request_id, expected):
    end = monotonic() + 15
    while monotonic() < end:
        state = web.get(f"/api/requests/{request_id}").json()
        if state["state"] == expected:
            return state
        sleep(0.04)
    raise AssertionError(state)


def test_inflight_supplement_applies_in_order_and_review_keeps_its_frozen_input(app, monkeypatch):
    session = runtime.open_session(app)
    source = runtime.upload_source(app, session, "orders.csv", b"amount\n7\n11\n")["ref"]
    computing, tool_release, reviewing, review_release = (Event() for _ in range(4))
    original_execute = _tools.analysis_execute

    def during_tool(*args, **kwargs):
        computing.set()
        assert tool_release.wait(15)
        return original_execute(*args, **kwargs)

    monkeypatch.setattr(_tools, "analysis_execute", during_tool)

    def author(wire):
        assert [msg["content"] for msg in wire["messages"][-2:]] == ["只交实际表。", "保留两行原值。"]
        return final("原值表。[[p1]]<!--claims:new-->")

    def review(wire):
        basis = json.loads(wire["messages"][-1]["content"])
        assert [entry["text"] for entry in basis["revisions"]] == ["只交实际表。", "保留两行原值。"]
        reviewing.set()
        assert review_release.wait(15)
        return verdict("b1")

    app.transport.steps[:] = [
        lambda _: tool("table", "run_analysis", mode="python", inputs=[{"name": "t", "ref": source}],
                       code="emit_table('rows', data('t'))"),
        author, review,
    ]
    with web_at(app) as web:
        base = f"/api/sessions/{session}"
        first = post(web, base + "/requests", question="列出订单原值。")
        run = base + "/runs/" + first["attempt_id"]
        try:
            assert computing.wait(10)
            earlier = post(web, run + "/inputs", input_id="i1", text="只交实际表。")
            assert earlier["state"] == "pending"
            assert post(web, run + "/inputs", input_id="i1", text="只交实际表。") == earlier
            assert web.post(run + "/inputs", json={"input_id": "i1", "text": "不同内容"}).status_code == 409
            assert post(web, run + "/inputs", input_id="i2", text="保留两行原值。")["state"] == "pending"
            assert web.get(f"/api/runs/{first['attempt_id']}").json()["stage"] == "computing"
            assert len(list_model_calls(app.store, session)) == 1
            tool_release.set()
            assert reviewing.wait(12)
            later = post(web, run + "/inputs", input_id="i3", text="下一题按地区分析。")
            assert later["state"] == "follow_up" and later["call_id"] is None
            [turn] = web.get(base + "/turns").json()
            assert [item["state"] for item in turn["inputs"]] == ["applied", "applied", "follow_up"]
            assert web.post(run + "/inputs/i1/retrieve", json={}).status_code == 403
            assert post(web, run + "/inputs/i3/retrieve")["text"] == later["text"]
        finally:
            tool_release.set()
            review_release.set()
        wait_for(web, first["request_id"], "committed")
    calls = list_model_calls(app.store, session, first["request_id"])
    assert [row["purpose"] for row in calls] == ["analysis", "analysis", "review"]
    assert all(row["attempt_id"] == first["attempt_id"] for row in calls)


def test_reorder_preserves_current_request_and_rejects_stale_or_claimed_items(app):
    session = runtime.open_session(app)
    entered, release = Event(), Event()

    def active(_):
        entered.set()
        assert release.wait(20)
        return final("A<!--claims:none-->")

    app.transport.steps[:] = [active, *(lambda _, q=q: final(q + "<!--claims:none-->") for q in "DBC")]
    with web_at(app) as web:
        base = f"/api/sessions/{session}"
        first = post(web, base + "/requests", question="A")
        try:
            assert entered.wait(10)
            queue = [post(web, base + "/requests", question=q) for q in "BCD"]
            b, c, d = order = [item["attempt_id"] for item in queue]
            route = base + "/runs/" + d + "/reorder"
            args = {"command_id": "move-d", "expected": order, "position": 1}
            for bad in [True, 0, 4, 1.5]:
                assert web.post(route, json=dict(args, position=bad)).status_code == 400
            moved = post(web, route, **args)
            assert moved["order"] == [d, b, c]
            assert post(web, route, **args) == moved
            assert web.post(route, json=dict(args, position=2)).status_code == 409
            assert web.post(route, json=dict(args, command_id="late")).status_code == 409
            assert [t["queue_position"] for t in web.get(base + "/turns").json()] == [None, 2, 3, 1]
            assert len(list_model_calls(app.store, session)) == 1
        finally:
            release.set()
        for item in [first, queue[2], queue[0], queue[1]]:
            wait_for(web, item["request_id"], "committed")
        assert post(web, route, **args) == moved
        assert web.post(route, json=dict(args, expected=[d, b, c], command_id="claimed")).status_code == 409
    assert [row["attempt_id"] for row in list_model_calls(app.store, session)] == [first["attempt_id"], d, b, c]


def test_reorder_is_durable_and_claim_wins_against_late_move(app, monkeypatch):
    session = runtime.open_session(app)
    with monkeypatch.context() as offline:
        offline.setattr(runtime, "_wake", lambda *_: None)
        queued = [runtime.start_request(app, session, q) for q in "BCD"]
    b, c, d = order = [r["attempt_id"] for r in queued]
    runtime.reorder_request(app, session, d, "move", order, 1)
    cold = create_app(app.store.root, app.config_dir, transport=app.transport)
    entered, release = Event(), Event()

    def pause(_):
        entered.set()
        assert release.wait(15)
        return final("D<!--claims:none-->")

    app.transport.steps[:] = [pause, lambda _: final("B<!--claims:none-->"), lambda _: final("C<!--claims:none-->")]
    with web_at(cold) as web:
        runtime.recover_pending_resumes(cold)
        try:
            assert entered.wait(10)
            route = f"/api/sessions/{session}/runs/{d}/reorder"
            assert web.post(route, json={"expected": [d, b, c], "position": 2, "command_id": "late"}).status_code == 409
        finally:
            release.set()
        wait_for(web, queued[1]["request_id"], "committed")
    assert [row["attempt_id"] for row in list_model_calls(cold.store, session)] == [d, b, c]


def test_queue_priority_cancellation_and_late_reply_keep_independent_identity(app):
    session = runtime.open_session(app)
    entered, release = Event(), Event()

    def late(_):
        entered.set()
        assert release.wait(15)
        return tool("late", "run_analysis", mode="python", inputs=[], code="emit_value('old', 50)")

    def next_question(expected):
        def respond(wire):
            assert wire["messages"][-1]["content"].split("\n\n", 1)[0] == expected
            return final(expected + "<!--claims:none-->")
        return respond

    app.transport.steps[:] = [late, next_question("改后的第三条"), next_question("第二条")]
    with web_at(app) as web:
        base = f"/api/sessions/{session}"
        old = post(web, base + "/requests", question="旧任务")
        try:
            assert entered.wait(10)
            leftover = post(web, base + "/runs/" + old["attempt_id"] + "/inputs", input_id="unused", text="还未应用")
            second = post(web, base + "/requests", question="第二条")
            third = post(web, base + "/requests", question="原第三条")
            path = base + "/runs/" + third["attempt_id"]
            post(web, path + "/edit", expected_question="原第三条", question="改后的第三条")
            before = web.get(base + "/turns").json()
            assert [turn["queue_position"] for turn in before] == [None, 1, 2]
            jump = post(web, path + "/priority", command_id="jump-third")
            assert jump["stopping_attempt_id"] == old["attempt_id"]
            assert post(web, path + "/priority", command_id="jump-third") == jump
            assert post(web, base + "/runs/" + old["attempt_id"] + "/inputs/unused/retrieve")["text"] == leftover["text"]
            [call] = list_model_calls(app.store, session)
            assert call["attempt_id"] == old["attempt_id"] and call["termination"] == "in_flight"
        finally:
            release.set()
        wait_for(web, third["request_id"], "committed")
        wait_for(web, second["request_id"], "committed")
        assert post(web, path + "/priority", command_id="jump-third") == jump
    assert [row["attempt_id"] for row in list_model_calls(app.store, session)] == [
        old["attempt_id"], third["attempt_id"], second["attempt_id"]]
    stopped = read_attempt(app.store, old["attempt_id"])
    assert (stopped["state"], stopped["facts"]["executions"]) == ("cancelled", 0)


def test_waiting_card_becomes_visible_with_closed_tool_group_and_queues_behind_independent_work(app, monkeypatch):
    entered, release, independent_started, independent_release = (Event() for _ in range(4))
    original_write = _loop.write_card

    def before_close(*args):
        entered.set()
        assert release.wait(15)
        return original_write(*args)

    def pause_independent(_):
        independent_started.set()
        assert independent_release.wait(15)
        return final("独立咨询。<!--claims:none-->")

    monkeypatch.setattr(_loop, "write_card", before_close)
    session = ledger(app)
    app.transport.steps[:] = [lambda _: tool("ask", "ask_user", **ASK), pause_independent,
                              compute(), FINAL_85, lambda _: verdict("b1")]
    with web_at(app) as web:
        base = f"/api/sessions/{session}"
        original = post(web, base + "/requests", question="算净额")
        try:
            assert entered.wait(10)
            turns = web.get(base + "/turns").json()
            assert turns[0]["card"] is None and turns[0]["state"] == "running"
            independent = post(web, base + "/requests", question="独立咨询")
            release.set()
            assert independent_started.wait(10)
            card = web.get(f"/api/requests/{original['request_id']}").json()["card"]["card_id"]
            received = post(web, f"{base}/cards/{card}/answer", answers=BOTH)
            assert received["attempt_id"] == original["attempt_id"]
            assert read_attempt(app.store, original["attempt_id"])["facts"]["resume_pending"]
        finally:
            release.set()
            independent_release.set()
        wait_for(web, independent["request_id"], "committed")
        current = wait_for(web, original["request_id"], "committed")
        assert current["attempt_id"] == original["attempt_id"] and current["calls"] == 4
    calls = list_model_calls(app.store, session)
    assert [row["attempt_id"] for row in calls] == [
        original["attempt_id"], independent["attempt_id"], *([original["attempt_id"]] * 3)]


def test_cold_start_prioritizes_earlier_independent_request_over_accepted_resume(app, monkeypatch):
    session, original = waiting_for(app)
    with monkeypatch.context() as offline:
        offline.setattr(runtime, "_wake", lambda *_: None)
        independent = runtime.start_request(app, session, "独立咨询")
        accepted = runtime.resume_confirmation(app, session, original["card_id"], BOTH)
    assert accepted["attempt_id"] == original["attempt_id"] and accepted["state"] == "queued"
    entered, release = Event(), Event()

    def pause_independent(wire):
        assert wire["messages"][-1]["content"].split("\n\n", 1)[0] == "独立咨询"
        entered.set()
        assert release.wait(15)
        return final("独立咨询答复。<!--claims:none-->")

    reopened = create_app(app.store.root, app.config_dir, transport=app.transport)
    app.transport.steps[:] = [pause_independent, compute(), FINAL_85, lambda _: verdict("b1")]
    with web_at(reopened) as web:
        base = f"/api/sessions/{session}"
        try:
            assert entered.wait(10)
            repeated = post(web, f"{base}/cards/{original['card_id']}/answer", answers=BOTH)
            assert repeated["attempt_id"] == original["attempt_id"] and repeated["state"] == "queued"
            pending = read_attempt(app.store, original["attempt_id"])
            assert pending["facts"]["resume_pending"] and "deadline_epoch" not in pending["facts"]
        finally:
            release.set()
        wait_for(web, independent["request_id"], "committed")
        wait_for(web, original["request_id"], "committed")
    calls = list_model_calls(app.store, session)
    assert [call["attempt_id"] for call in calls] == [
        original["attempt_id"], independent["attempt_id"], *([original["attempt_id"]] * 3)]
    assert [call["purpose"] for call in calls if call["attempt_id"] == original["attempt_id"]] == [
        "analysis", "analysis", "analysis", "review"]


def test_process_interruption_preserves_unknown_effect_and_recovers_queued_request(app):
    session = runtime.open_session(app)
    script = """
import json, sys
from pathlib import Path
from threading import Event
from data_kratos.app import create_app
from data_kratos.llm.api import ScriptedTransport
from data_kratos.runtime.api import start_request
started = Event()
def block(_):
    started.set()
    Event().wait()
app = create_app(sys.argv[1], Path(sys.argv[2]), transport=ScriptedTransport([block]))
first = start_request(app, sys.argv[3], 'old', request_id='req_interrupted')
assert started.wait(12)
second = start_request(app, sys.argv[3], 'new', request_id='req_queued')
print(json.dumps([first, second]), flush=True)
Event().wait()
"""
    child = subprocess.Popen([sys.executable, "-c", script, str(app.store.root), str(app.config_dir), session],
                             stdout=subprocess.PIPE, text=True, encoding="utf-8")
    try:
        until = monotonic() + 15
        while monotonic() < until and child.poll() is None:
            try:
                if runtime.request_state(app, "req_queued")["state"] == "queued":
                    break
            except Unavailable:
                pass
            sleep(0.04)
        assert runtime.request_state(app, "req_queued")["state"] == "queued"
        [old, queued] = json.loads(child.stdout.readline())
    finally:
        if child.poll() is None:
            child.terminate()
        child.communicate(timeout=10)
    reopened = create_app(app.store.root, app.config_dir, transport=app.transport)
    app.transport.steps[:] = [lambda _: final("new<!--claims:none-->")]
    with web_at(reopened) as web:
        recovered = wait_for(web, queued["request_id"], "committed")
        assert recovered["attempt_id"] == queued["attempt_id"]
        stopped = wait_for(web, old["request_id"], "stopped")
        assert stopped["stop_reason"] == "effect_unknown" and stopped["attempt_id"] == old["attempt_id"]
        assert post(web, f"/api/sessions/{session}/requests", request_id=old["request_id"], question="old")["state"] == "stopped"
    calls = list_model_calls(app.store, session)
    assert [(call["attempt_id"], call["termination"]) for call in calls] == [
        (old["attempt_id"], "in_flight"), (queued["attempt_id"], "stop")]
