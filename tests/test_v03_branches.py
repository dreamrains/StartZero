"""Branch cutoffs and cold recovery through the Windows loopback API."""

from contextlib import closing, contextmanager
from hashlib import sha256
import json
import sqlite3
from threading import Event, Thread
from unittest.mock import patch

from conftest import admitted_client, final, handoff, last_packet, tool, verdict
from data_kratos.app import create_app
from data_kratos.clients.web import Web
from data_kratos.context.api import history_segment
from data_kratos.llm.api import sse
from data_kratos.read.api import request_answer
from data_kratos.runtime import _dispatch
from data_kratos.runtime.api import answer_confirmation, revoke_personal_version, submit_request
from data_kratos.storage import _engine
from data_kratos.storage.api import list_model_calls, read_attempt, read_card, read_history, read_result


@contextmanager
def browser_api(app):
    server, _ = Web(app).listen()
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        with closing(admitted_client(server)) as client:
            yield client
    finally:
        server.shutdown()
        server.server_close()
        worker.join()


def counts(app):
    with closing(sqlite3.connect(app.store.root / "kratos.db")) as conn:
        return (
            conn.execute("SELECT count(*) FROM model_calls WHERE purpose = 'analysis'").fetchone()[0],
            conn.execute("SELECT count(*) FROM model_calls WHERE purpose = 'review'").fetchone()[0],
            conn.execute("SELECT count(*) FROM executions").fetchone()[0],
        )


def fork(client, parent, answer, command, *, include=True, status=200):
    response = client.post(f"{parent}/branches", json={
        "answer_id": answer, "include_answer": include, "command_id": command,
    })
    assert response.status_code == status, response.text
    return f"/api/sessions/{response.json()['session_id']}" if status == 200 else None


def text_answer(app, session, question, body):
    app.transport.steps[:] = [lambda _: final(handoff(body, {"kind": "text", "block": "b1"}, claim="none"))]
    run = submit_request(app, session, question)
    assert run["state"] == "committed", run
    return run


def test_turn_reads_batch_history_and_expose_the_current_authorization_revision(app):
    web = Web(app)
    sid = web.handle("POST", "/api/sessions", {}, b"")[1]["session_id"]
    parent = f"/api/sessions/{sid}"
    source = web.handle("POST", f"{parent}/sources", {"filename": ["scope.csv"]}, b"amount\n42\n")[1]
    counts_by_size = []
    for size in range(1, 11):
        run = text_answer(app, sid, f"问题 {size}", "正式答复。")
        if size in (1, 10):
            with patch.object(_engine, "connect", wraps=_engine.connect) as connect:
                turns = web.handle("GET", f"{parent}/turns", {}, b"")[1]
                counts_by_size.append(connect.call_count)
            assert len(turns) == size and turns[-1]["answer_id"] == run["answer_id"]
    assert counts_by_size == [4, 4]
    assert [turn["answer_revision"] for turn in turns] == [0] * 10
    assert web.handle("POST", f"{parent}/sources/{source['ref']}/revoke", {}, b"")[0] == 200
    assert [turn["answer_revision"] for turn in web.handle("GET", f"{parent}/turns", {}, b"")[1]] == [1] * 10


def test_branch_prefix_delete_restart_and_selective_revocation(app):
    with browser_api(app) as client:
        sid = client.post("/api/sessions").json()["session_id"]
        parent = f"/api/sessions/{sid}"
        project = client.post("/api/projects", json={"command_id": "create", "name": "合成见证"}).json()["project_id"]
        assert client.post(f"{parent}/project", json={
            "command_id": "assign", "project_id": project, "expected_project_id": None,
        }).status_code == 200
        first = text_answer(app, sid, "第一轮原问", "独立原答。")
        uploaded = [
            client.post(f"{parent}/sources", params={"filename": f"{name}.csv"}, content=data).json()
            for name, data in (("protected", b"amount\n987654321\n"), ("independent", b"amount\n12\n30\n"))
        ]
        items = ({"kind": "file", "ref": "p1", "format": "csv", "block": "b1"},
                 {"kind": "file", "ref": "p2", "format": "csv", "block": "b2"})

        def audit(body):
            candidate = json.loads(body["messages"][-1]["content"])["candidate"]
            return verdict(*(item["id"] for item in candidate))

        app.transport.steps[:] = [
            lambda _: tool("restricted", "run_analysis", mode="export", formats=["csv"],
                           inputs=[{"name": "t", "ref": uploaded[0]["ref"]}]),
            lambda _: tool("separate", "run_analysis", mode="export", formats=["csv"],
                           inputs=[{"name": "t", "ref": uploaded[1]["ref"]}]),
            lambda _: final(handoff("受影响金额 987654321。[[p1]]\n\n独立金额表。[[p2]]", *items)),
            audit,
        ]
        anchor = submit_request(app, sid, "交付两个来源各自的 CSV")
        assert anchor["state"] == "committed", anchor
        identity = anchor["answer_id"]
        answer = client.get(f"{parent}/answers/{identity}").json()
        assert answer["delivery"] == "full", answer
        protected, independent = answer["products"]

        def file_url(base, ref):
            return f"{base}/results/{ref}/files/csv"

        params = {"answer_id": identity}
        originals = []
        for ref in (protected, independent):
            response = client.get(file_url(parent, ref), params=params)
            assert response.status_code == 200, response.text
            originals.append(response.content)
        assert [file.decode("utf-8-sig").splitlines() for file in originals] == [
            ["amount", "987654321"], ["amount", "12", "30"],
        ]
        for ref, data in zip((protected, independent), originals):
            registered = read_result(app.store, ref)["meta"]["formats"]["csv"]
            assert registered["sha256"] == sha256(data).hexdigest()
        before_fork = counts(app)
        child = fork(client, parent, identity, "child")
        assert fork(client, parent, identity, "child") == child
        fork(client, parent, identity, "child", include=False, status=409)
        edit = fork(client, parent, identity, "edit", include=False)
        assert [turn["answer_id"] for turn in client.get(f"{edit}/turns").json()] == [first["answer_id"]]
        assert client.get(f"{edit}/answers/{identity}").status_code == 403
        nested = fork(client, child, identity, "nested")
        assert counts(app) == before_fork == (4, 1, 2)
        assignment = {"command_id": "move-child", "project_id": None, "expected_project_id": project}
        assert client.post(f"{child}/project", json=assignment).status_code == 200
        by_id = {item["session_id"]: item for item in client.get("/api/sessions").json()}
        assert by_id[sid]["project_id"] == by_id[nested.rsplit("/", 1)[-1]]["project_id"] == project
        assert by_id[child.rsplit("/", 1)[-1]]["project_id"] is None

        late = text_answer(app, sid, "父会话分支后问题", "父会话分支后才产生的答复。")
        app.transport.steps[:] = [lambda _: tool("pending", "ask_user",
            subjects=[uploaded[0]["ref"]], questions=[{
                "id": "scope", "question": "待答口径", "impact": "口径决定范围",
                "options": [{"id": "a", "label": "甲"}, {"id": "b", "label": "乙"}],
            }])]
        pending = submit_request(app, sid, "父会话未完成请求")
        assert pending["state"] == "awaiting_confirmation", pending
        assert fork(client, child, late["answer_id"], "outside", status=404) is None
        assert client.get(f"{child}/answers/{late['answer_id']}").status_code == 403
        assert client.get(f"{child}/sources").json() == []
        assert client.get(f"{child}/sources/{uploaded[0]['ref']}").status_code == 404
        assert client.get(file_url(child, independent)).status_code == 400
        assert client.post(f"{parent}/delete").json() == {"session_id": sid, "deleted": True}
        assert client.post(f"{parent}/delete").status_code == 200
        assert read_card(app.store, pending["card_id"])["state"] == "cancelled"
        assert client.get(f"/api/runs/{pending['attempt_id']}").status_code == 404
        assert client.get(f"/api/requests/{late['request_id']}").status_code == 404
        assert client.post(f"{parent}/requests", json={"question": "删后请求"}).status_code == 404
        baseline = counts(app)
        assert baseline == (6, 1, 2)

    cold = create_app(app.store.root, app.config_dir, transport=app.transport)
    sent = len(cold.transport.sent)
    with browser_api(cold) as client:
        assert client.get(f"{parent}/answers/{identity}").status_code == 404
        assert sid not in {item["session_id"] for item in client.get("/api/sessions").json()}
        for branch in (child, nested):
            turns = client.get(f"{branch}/turns").json()
            assert [turn["answer_id"] for turn in turns] == [first["answer_id"], identity]
            assert all(turn["inherited"] and not turn["card"] for turn in turns)
            assert client.get(f"{branch}/events").json() == []
            assert client.get(f"{branch}/answers/{identity}").json() == answer
            by_request = client.get(f"/api/requests/{anchor['request_id']}/answer",
                                    params={"session_id": branch.rsplit("/", 1)[-1]}).json()
            assert by_request["answer"] == answer
            for ref, original in zip((protected, independent), originals):
                response = client.get(file_url(branch, ref), params=params)
                assert response.status_code == 200, response.text
                assert response.content == original

        affected = uploaded[0]
        version = f"/api/personal-files/{affected['file_id']}/versions/{affected['file_version_id']}"
        assert client.post(f"{version}/revoke", json={"command_id": "revoke-protected"}).status_code == 200
        for branch in (child, nested):
            narrowed = client.get(f"{branch}/answers/{identity}").json()
            assert narrowed["answer_id"] == identity
            assert narrowed["products"] == answer["products"]
            assert narrowed["body"] == answer["body"]
            assert client.get(f"{branch}/answers/{first['answer_id']}").json()["body"] == "独立原答。"
            assert client.get(file_url(branch, protected), params=params).content == originals[0]
            response = client.get(file_url(branch, independent), params=params)
            assert response.status_code == 200 and response.content == originals[1]
    assert len(cold.transport.sent) == sent
    assert counts(cold) == baseline
    print(f"original answer={identity}; CSV SHA256={[sha256(data).hexdigest() for data in originals]}; dispatch/execute={baseline}")


def test_branch_never_adopts_in_flight_reply_or_queue(app):
    entered, release = Event(), Event()
    with browser_api(app) as client:
        sid = client.post("/api/sessions").json()["session_id"]
        parent = f"/api/sessions/{sid}"
        answer = text_answer(app, sid, "分支锚点", "保存的原答")["answer_id"]

        def delayed(_):
            entered.set()
            assert release.wait(10)
            return final("取消后才到达的回包<!--claims:none-->")

        app.transport.steps[:] = [delayed]
        live = client.post(f"{parent}/requests", json={"question": "在途问题"}).json()
        try:
            assert entered.wait(5)
            queued = client.post(f"{parent}/requests", json={"question": "排队问题"}).json()
            child = fork(client, parent, answer, "during-flight")
            assert client.post(f"{parent}/delete").status_code == 200
        finally:
            release.set()
        for attempt in (live, queued):
            stopped = read_attempt(app.store, attempt["attempt_id"])
            assert (stopped["state"], stopped["stop_reason"]) == ("cancelled", "session_deleted")
        assert [turn["answer_id"] for turn in client.get(f"{child}/turns").json()] == [answer]
        assert counts(app) == (2, 0, 0)


def test_branch_cutoff_uses_question_order_when_the_first_answer_completes_last(app):
    with browser_api(app) as client:
        sid = client.post("/api/sessions").json()["session_id"]
        parent = f"/api/sessions/{sid}"
        source = client.post(f"{parent}/sources", params={"filename": "later.csv"}, content=b"amount\n42\n").json()
        app.transport.steps[:] = [lambda _: tool("confirm", "ask_user", subjects=[source["ref"]], questions=[{
            "id": "scope", "question": "确认第一问", "impact": "决定口径",
            "options": [{"id": "yes", "label": "确认"}, {"id": "no", "label": "改用其他范围"}],
        }])]
        pending = submit_request(app, sid, "第一问")
        assert pending["state"] == "awaiting_confirmation"
        app.transport.steps[:] = [
            lambda _: tool("second", "run_analysis", mode="python",
                           inputs=[{"name": "t", "ref": source["ref"]}], code="emit_table('later', data('t'))"),
            lambda _: final(handoff("第二问的 42。[[p1]]", {"kind": "table", "ref": "p1", "block": "b1"})),
            lambda _: verdict("b1"),
        ]
        second = submit_request(app, sid, "第二问")
        app.transport.steps[:] = [lambda _: final(handoff("第一问的原答。", {"kind": "text", "block": "b1"}, claim="none"))]
        first = answer_confirmation(app, sid, pending["card_id"], [{"id": "scope", "option_id": "yes"}])
        assert first["state"] == second["state"] == "committed"
        first_id, second_id = first["answer_id"], second["answer_id"]
        product, = client.get(f"{parent}/answers/{second_id}").json()["products"]
        original = client.get(f"{parent}/turns").json()
        assert [(turn["question"], turn["answer_id"]) for turn in original] == [("第一问", first_id), ("第二问", second_id)]
        edit_first = fork(client, parent, first_id, "edit-first", include=False)
        include_first = fork(client, parent, first_id, "include-first")
        edit_second = fork(client, parent, second_id, "edit-second", include=False)
        include_second = fork(client, parent, second_id, "include-second")
        nested = fork(client, include_second, first_id, "nested-first")
        assert client.post(f"{parent}/delete").status_code == 200

    before = counts(app)
    cold = create_app(app.store.root, app.config_dir, transport=app.transport)
    with browser_api(cold) as client:
        for branch, expected in ((edit_first, []), (include_first, [first_id]), (edit_second, [first_id]),
                                 (include_second, [first_id, second_id]), (nested, [first_id])):
            turns = client.get(f"{branch}/turns").json()
            assert [turn["answer_id"] for turn in turns] == expected
            sid = branch.rsplit("/", 1)[-1]
            assert {row["request_id"] for row in read_history(cold.store, sid)} == {
                turn["request_id"] for turn in turns}
            later_answer = client.get(f"{branch}/answers/{second_id}")
            later_result = client.get(f"{branch}/results/{product}")
            if second_id in expected:
                assert later_answer.json()["products"] == [product]
                assert later_result.json()["rows"] == [[42]]
            else:
                assert later_answer.status_code == later_result.status_code == 403
    assert counts(cold) == before


def test_branch_reuses_original_history_and_audits_new_language_against_exact_source(app, monkeypatch):
    with browser_api(app) as client:
        sid = client.post("/api/sessions").json()["session_id"]
        parent = f"/api/sessions/{sid}"
        source = client.post(f"{parent}/sources", params={"filename": "orders.csv"}, content=b"amount\n42\n").json()
        other = text_answer(app, sid, "独立概念", "甲乙是示例符号。")
        started, release = Event(), Event()

        def multi_tool(_):
            started.set()
            assert release.wait(10)
            return sse(calls=[
                ("rows", "run_analysis", json.dumps({"mode": "python", "inputs": [{"name": "t", "ref": source["ref"]}],
                                                     "code": "emit_table('first', data('t'))"})),
                ("unavailable", "inspect", json.dumps({"kind": "source", "ref": "source:missing:v1"})),
            ], finish="tool_calls")

        body = "实际金额为 42。[[p1]]"
        item = {"kind": "table", "ref": "p1", "block": "b1"}
        revision = "撤回汇总要求，保留原始金额。"
        app.transport.steps[:] = [multi_tool, lambda _: final(handoff(body, item)), lambda _: verdict("b1")]
        queued = client.post(f"{parent}/requests", json={"question": "原文关键词：查看原始金额"}).json()
        try:
            assert started.wait(10)
            route = f"{parent}/runs/{queued['attempt_id']}/inputs"
            response = client.post(route, json={"input_id": "applied", "text": revision})
            assert response.status_code == 200 and response.json()["state"] == "pending"
        finally:
            release.set()
        for _ in range(200):
            status = client.get(f"/api/requests/{queued['request_id']}").json()
            if status["state"] == "committed":
                break
            Event().wait(0.05)
        assert status["state"] == "committed", status
        original = request_answer(app, sid, queued["request_id"])
        prefix = fork(client, parent, original["answer_id"], "history")
        child = prefix.rsplit("/", 1)[-1]
        inherited = client.get(f"{prefix}/turns").json()[-1]
        assert [(item["text"], item["state"]) for item in inherited["inputs"]] == [(revision, "applied")]
        late = text_answer(app, sid, "父后续原文关键词", "不得进入子分支。")
        after = next(row for row in read_history(app.store, sid) if row["request_id"] == late["request_id"])
        assert client.post(f"{parent}/delete").status_code == 200

    cold = create_app(app.store.root, app.config_dir, transport=app.transport)
    rows = read_history(cold.store, child)
    inherited_content = [row["message"] for row in rows]
    assert other["request_id"] in {row["request_id"] for row in rows}
    assert late["request_id"] not in {row["request_id"] for row in rows}
    rev = next(row for row in rows if row["message"]["content"] == revision)
    recovered = history_segment(cold.store, child, ref=f"history:{rev['seq']}")
    assert (recovered["content"], recovered["input_id"]) == (revision, "applied")

    def search(wire):
        prompts = wire["messages"]
        assert any(message["content"] == revision for message in prompts)
        assert not any("不得进入子分支" in (message.get("content") or "") for message in prompts)
        index = next(i for i, message in enumerate(prompts) if message.get("tool_calls"))
        calls = [call["id"] for call in prompts[index]["tool_calls"]]
        assert calls == ["rows", "unavailable"]
        assert [prompts[index + offset]["tool_call_id"] for offset in (1, 2)] == calls
        assert prompts[index + 1]["content"] == next(message["content"] for message in inherited_content
                                                     if message.get("tool_call_id") == "rows")
        return tool("search", "inspect", kind="history", query="原文关键词")

    def locate(_):
        [match] = last_packet(cold.transport.sent, "search")["candidates"]
        assert match["request_id"] == queued["request_id"]
        return tool("exact", "inspect", kind="history", ref=match["answer_history_ref"])

    def copy(_):
        page = last_packet(cold.transport.sent, "exact")
        assert (page["answer_id"], page["body"]) == (original["answer_id"], original["body"])
        [ref] = original["products"]
        return final(handoff(body.replace("[[p1]]", f"[[{ref}]]"), {**item, "ref": ref}, claim="none"))

    cold.transport.steps[:] = [search, locate, copy]
    repeated = submit_request(cold, child, "先回到金额历史，逐字复述原答。")
    assert (repeated["state"], repeated["review"], repeated["executions"]) == ("committed", "none", 0)
    echoed = request_answer(cold, child, repeated["request_id"])
    assert (echoed["body"], echoed["products"]) == (original["body"], original["products"])
    assert [row["purpose"] for row in list_model_calls(cold.store, child, repeated["request_id"])] == ["analysis"] * 3

    with browser_api(cold) as client:
        collision = client.post(f"{prefix}/sources", params={"filename": "orders.csv"}, content=b"amount\n99\n").json()
        assert collision["ref"] == source["ref"]

    def review_translation(wire):
        basis = json.loads(wire["messages"][-1]["content"])
        [table] = basis["evidence"]
        assert table["ref"] == original["products"][0]
        [summary] = basis["sources"]
        assert summary["ref"] == source["ref"] and summary["result_refs"] == original["products"]
        assert table["rows"] == [{"amount": 42}]
        assert [summary["source_id"]] == read_result(cold.store, table["ref"])["depends"]
        return verdict("b1")

    cold.transport.steps[:] = [
        lambda _: tool("original", "inspect", kind="answer", ref=f"answer:{original['answer_id']}"),
        lambda _: final(handoff("The recorded amount was 42. [[p1]]", item, claim="none")),
        review_translation,
    ]
    translated = submit_request(cold, child, "Restate the original result in English.")
    assert (translated["state"], translated["review"], translated["executions"]) == ("committed", "passed", 0)
    assert request_answer(cold, child, translated["request_id"])["products"] == original["products"]
    assert [row["purpose"] for row in list_model_calls(cold.store, child, translated["request_id"])] == [
        "analysis", "analysis", "review",
    ]
    assert after["seq"] not in {row["seq"] for row in read_history(cold.store, child)}

    # Revoke the ancestor source between construction of the would-be request and its first write.
    stream = _dispatch.stream_request
    rebuilt = []

    def revoke_before_wire(*args, **kwargs):
        if not rebuilt:
            revoke_personal_version(cold, source["file_id"], source["file_version_id"], "revoke-during-dispatch")
        rebuilt.append(args[0].messages)
        return stream(*args, **kwargs)

    monkeypatch.setattr(_dispatch, "stream_request", revoke_before_wire)
    cold.transport.steps[:] = [lambda _: final("已按当前权限读回。<!--claims:none-->")]
    after_revoke = submit_request(cold, child, "再确认有哪些内容仍可读。")
    assert (after_revoke["state"], after_revoke["calls"], after_revoke["review"]) == ("committed", 1, "none")
    assert len(rebuilt) == 2
    assert any("The recorded amount was 42" in (message.get("content") or "") for message in rebuilt[0])
    assert any("金额为 42" in (message.get("content") or "") or "amount was 42" in (message.get("content") or "")
                   for message in rebuilt[1])
    assert not request_answer(cold, child, translated["request_id"])["redacted"]
