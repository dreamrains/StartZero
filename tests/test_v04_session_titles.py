"""Session titles belong to the list, independently of the original conversation."""

from data_kratos.app import create_app
from test_v03_branches import browser_api, counts, fork, text_answer


def test_session_title_persists_without_changing_the_question_or_branch(app):
    with browser_api(app) as client:
        sid = client.post("/api/sessions").json()["session_id"]
        parent = f"/api/sessions/{sid}"
        assert client.post(parent + "/rename", json={"title": " 初稿 "}).json()["title"] == "初稿"
        first = text_answer(app, sid, "原始提问", "原始答复。")
        before = counts(app)
        child = fork(client, parent, first["answer_id"], "new-branch")
        assert client.get("/api/sessions").json()[0]["title"] == "原始提问"
        for title in ("  ", None, 12):
            assert client.post(child + "/rename", json={"title": title}).status_code == 400
        assert client.post(child + "/rename", json={"title": "分支"}).status_code == 200
        assert client.post(parent + "/rename", json={"title": " 业务复盘 "}).status_code == 200

    cold = create_app(app.store.root, app.config_dir, transport=app.transport)
    with browser_api(cold) as client:
        assert [row["title"] for row in client.get("/api/sessions").json()] == ["分支", "业务复盘"]
        for path in (parent, child):
            assert client.get(path + "/turns").json()[0]["question"] == "原始提问"
        assert client.post(parent + "/delete").status_code == 200
        assert client.post(parent + "/rename", json={"title": "不可恢复"}).status_code == 404
        assert [row["title"] for row in client.get("/api/sessions").json()] == ["分支"]
        assert counts(cold) == before
