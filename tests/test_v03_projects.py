"""Project assignment uses durable IDs and leaves session identities intact."""

from contextlib import closing
from threading import Thread

from conftest import admitted_client, final, handoff
from data_kratos.app import create_app
from data_kratos.clients.web import Web
from data_kratos.runtime.api import submit_request
from test_v03_multi import web_app


def test_projects_move_same_named_sessions_by_identity_after_reopen(app):
    server, _ = Web(app).listen()
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        with closing(admitted_client(server)) as web:
            a, b = [web.post("/api/sessions").json()["session_id"] for _ in range(2)]
            for session in (a, b):
                app.transport.steps[:] = [lambda _: final(handoff("回读内容", {"kind": "text", "block": "b1"}, claim="none"))]
                assert submit_request(app, session, "相同名称")["state"] == "committed"
            inputs = {"command_id": "create-a", "name": "项目 A"}
            pa = web.post("/api/projects", json=inputs).json()["project_id"]
            assert web.post("/api/projects", json=inputs).json()["project_id"] == pa
            assert web.post("/api/projects", json={**inputs, "name": "不同"}).status_code == 409
            pb = web.post("/api/projects", json={"command_id": "create-b", "name": "项目 B"}).json()["project_id"]
            assign = {"command_id": "move-a", "project_id": pa, "expected_project_id": None}
            assert web.post(f"/api/sessions/{a}/project", json=assign).json() == {"session_id": a, "project_id": pa}
            assert web.post(f"/api/sessions/{a}/project", json=assign).status_code == 200
            assert web.post(f"/api/sessions/{b}/project", json={**assign, "project_id": pb}).status_code == 409
            assert web.post(f"/api/sessions/{a}/project", json={**assign, "command_id": "stale", "project_id": pb}).status_code == 409
            assert web.post(f"/api/sessions/{b}/project", json={**assign, "command_id": "move-b", "project_id": pb}).status_code == 200
            old_answer = web.get(f"/api/sessions/{b}/answers").json()[0]["answer_id"]
    finally:
        server.shutdown()
        server.server_close()

    reopened = create_app(app.store.root, app.config_dir, transport=app.transport)
    server, _ = Web(reopened).listen()
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        with closing(admitted_client(server)) as web:
            sessions = {entry["session_id"]: entry for entry in web.get("/api/sessions").json()}
            assert sessions[a]["title"] == sessions[b]["title"] == "相同名称"
            assert (sessions[a]["project_id"], sessions[b]["project_id"]) == (pa, pb)
            change = {"command_id": "move-b-to-a", "project_id": pa, "expected_project_id": pb}
            assert web.post(f"/api/sessions/{b}/project", json=change).json()["project_id"] == pa
            unset = {"command_id": "move-b-out", "project_id": None, "expected_project_id": pa}
            assert web.post(f"/api/sessions/{b}/project", json=unset).json()["project_id"] is None
            result = web.get(f"/api/sessions/{b}/answers/{old_answer}").json()
            assert result["answer_id"] == old_answer and result["body"] == "回读内容"
            assert web.get(f"/api/sessions/{a}/answers/{old_answer}").status_code in (403, 404)
    finally:
        server.shutdown()
        server.server_close()


def test_remove_project_unassigns_all_sessions_without_removing_their_results(app):
    with web_app(app) as web:
        pid = web.post("/api/projects", json={"command_id": "new", "name": "主题"}).json()["project_id"]
        ids = [web.post("/api/sessions", json={"project_id": pid, "command_id": key}).json()["session_id"]
               for key in ("one", "two")]
        app.transport.steps[:] = [lambda _: final(handoff("保留", {"kind": "text", "block": "b1"}, claim="none"))]
        answer = submit_request(app, ids[0], "原问")["answer_id"]
        route = f"/api/projects/{pid}/remove"
        result = web.post(route, json={"command_id": "remove"}).json()
        assert result == {"removed_project_id": pid, "unassigned": 2}
        assert web.post(route, json={"command_id": "new"}).status_code == 409
        assert web.post("/api/sessions", json={"project_id": pid, "command_id": "late"}).status_code == 404
    cold = create_app(app.store.root, app.config_dir, transport=app.transport)
    with web_app(cold) as web:
        assert web.post(route, json={"command_id": "remove"}).json() == result
        assert web.post(route, json={"command_id": "again"}).json()["unassigned"] == 0
        assert web.get("/api/projects").json() == []
        assert {s["session_id"]: s["project_id"] for s in web.get("/api/sessions").json()} == dict.fromkeys(ids)
        assert web.get(f"/api/sessions/{ids[0]}/answers/{answer}").json()["body"] == "保留"
        assert web.post(f"/api/sessions/{ids[1]}/project", json={"command_id": "stale", "project_id": pid,
                        "expected_project_id": None}).status_code == 404


def test_created_sessions_keep_their_initial_project_on_reopen(app):
    with web_app(app) as web:
        projects = [web.post("/api/projects", json={"command_id": name, "name": name}).json()["project_id"]
                    for name in ("项目 A", "项目 B")]
        locations = {}
        for project in [*projects, None]:
            command = {"command_id": f"create-{project}", "project_id": project}
            session = web.post("/api/sessions", json=command).json()["session_id"]
            assert web.post("/api/sessions", json=command).json()["session_id"] == session
            locations[session] = project
            app.transport.steps[:] = [lambda _: final(handoff("同名会话原答", {"kind": "text", "block": "b1"}, claim="none"))]
            assert submit_request(app, session, "相同名称")["state"] == "committed"
        assert web.post("/api/sessions", json={"project_id": "missing", "command_id": "invalid"}).status_code == 404
    cold = create_app(app.store.root, app.config_dir, transport=app.transport)
    with web_app(cold) as web:
        rows = web.get("/api/sessions").json()
        assert {row["session_id"]: row["project_id"] for row in rows} == locations
        assert all(row["title"] == "相同名称" and row["latest_answer_id"] for row in rows)
