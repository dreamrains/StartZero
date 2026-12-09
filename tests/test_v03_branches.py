"""Branch cutoffs and cold recovery through the Windows loopback API."""

from contextlib import closing, contextmanager
from hashlib import sha256
import json
import sqlite3
from threading import Event, Thread

from conftest import admitted_client, final, handoff, tool, verdict
from data_kratos.app import create_app
from data_kratos.clients.web import Web
from data_kratos.runtime.api import submit_request
from data_kratos.storage.api import read_attempt, read_card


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
            lambda _: tool("restricted", "run_analysis", mode="python",
                           inputs=[{"name": "t", "ref": uploaded[0]["ref"]}],
                           code="emit_table('protected', data('t'))"),
            lambda _: tool("separate", "run_analysis", mode="python",
                           inputs=[{"name": "t", "ref": uploaded[1]["ref"]}],
                           code="emit_table('independent', data('t'))"),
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
            assert narrowed["products"] == [independent]
            assert "987654321" not in json.dumps(narrowed)
            assert client.get(f"{branch}/answers/{first['answer_id']}").json()["body"] == "独立原答。"
            assert client.get(file_url(branch, protected), params=params).status_code == 403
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
