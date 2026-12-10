"""Exact file-version bindings and independent revocations through the Web API."""

from io import BytesIO
from threading import Thread

import pytest
from openpyxl import Workbook

from conftest import admitted_client
from data_kratos.app import create_app
from data_kratos.clients.web import Web
from data_kratos.storage.api import list_model_calls


def workbook(multiplier):
    book = Workbook()
    sheet = book.active
    sheet.title = "North"
    sheet.append(["amount"])
    sheet.append([30 * multiplier])
    sheet = book.create_sheet("South")
    sheet.append(["amount"])
    sheet.append([90 * multiplier])
    data = BytesIO()
    book.save(data)
    return data.getvalue()


def open_web(app):
    server, _ = Web(app).listen()
    Thread(target=server.serve_forever, daemon=True).start()
    return server, admitted_client(server)


def select_north(web, session, imported):
    assert imported.status_code == 200
    ticket = imported.json()["ticket_id"]
    selected = web.post(f"{session}/source-imports/{ticket}/select", json={"worksheet": "North"})
    assert selected.status_code == 200
    return selected.json()


@pytest.mark.parametrize("version_first", [False, True])
def test_exact_bindings_survive_restart_and_two_revocation_orders(app, version_first):
    server, web = open_web(app)
    session_ids = [web.post("/api/sessions").json()["session_id"] for _ in range(2)]
    a, b = [f"/api/sessions/{session_id}" for session_id in session_ids]
    try:
        v1 = select_north(web, a, web.post(f"{a}/sources", params={"filename": "data.xlsx"}, content=workbook(1)))
        a_id = web.get(f"{a}/sources").json()[0]["source_id"]
        personal = f"/api/personal-files/{v1['file_id']}/versions/{v1['file_version_id']}"
        assert web.get(f"{personal}/preview", params={"worksheet": "South"}).json()["rows"] == [[90]]
        assert web.get(f"{b}/sources").json() == []
        assert web.get(f"{b}/sources/{v1['ref']}").status_code == 404
        inputs = {"file_id": v1["file_id"], "file_version_id": v1["file_version_id"], "worksheet": "North", "command_id": "bind-v1"}
        bound = web.post(f"{b}/source-bindings", json=inputs)
        assert bound.status_code == 200
        use = bound.json()
        assert use["source_id"] != a_id and use["file_version_id"] == v1["file_version_id"]
        assert web.post(f"{b}/source-bindings", json=inputs).json() == use
        assert web.post(f"{b}/source-bindings", json={**inputs, "worksheet": "South"}).status_code == 409
        assert web.get(f"{b}/sources/{use['ref']}", params={"limit": 1}).json()["rows"] == [[30]]
        assert web.get(f"{b}/files/page", params={"ref": f"file:source:{a_id}"}).status_code == 403
        assert web.get(f"{b}/files/page", params={"ref": f"file:source:{use['source_id']}"}).status_code == 400

        v2 = select_north(web, a, web.post(f"{a}/sources/data/replace",
                         params={"filename": "data.xlsx", "expected_version": 1}, content=workbook(10)))
        assert v1["file_id"] == v2["file_id"] and v1["file_version_id"] != v2["file_version_id"]
        assert web.get(f"{b}/sources/{use['ref']}", params={"limit": 1}).json()["rows"] == [[30]]
    finally:
        web.close()
        server.shutdown()
        server.server_close()

    cold = create_app(app.store.root, app.config_dir, transport=app.transport)
    server, web = open_web(cold)
    try:
        assert web.post(f"{b}/source-bindings", json=inputs).json() == use
        remove = f"{b}/source-bindings/{use['source_id']}/remove"
        revoke = f"{personal}/revoke"
        assert web.post(f"{b}/source-bindings/{a_id}/remove", json={"command_id": "bad"}).status_code == 403
        first, second = (revoke, remove) if version_first else (remove, revoke)
        for route in (first, second):
            result = web.post(route, json={"command_id": route})
            assert result.status_code == 200
            assert web.post(route, json={"command_id": route}).json() == result.json()
            assert web.get(f"{b}/sources/{use['ref']}", params={"limit": 1}).status_code == 403
            if route == first and not version_first:
                assert web.get(f"{a}/sources/{v1['ref']}", params={"limit": 1}).json()["rows"] == [[30]]
                assert web.get(f"{personal}/preview", params={"worksheet": "North"}).status_code == 200
        assert web.get(f"{a}/sources/{v1['ref']}").status_code == 403
        assert web.get(f"{personal}/preview", params={"worksheet": "North"}).status_code == 403
        assert web.get(f"{a}/sources/{v2['ref']}", params={"limit": 1}).json()["rows"] == [[300]]
        assert web.post(f"{b}/source-bindings", json={**inputs, "command_id": "after-revoke"}).status_code == 403
        assert web.post(f"{b}/source-bindings", json=inputs).json()["readable"] is False
        assert all(list_model_calls(cold.store, session_id) == [] for session_id in session_ids)
    finally:
        web.close()
        server.shutdown()
        server.server_close()
