"""Read-only ZIP, original version material, file decisions and request usage."""

import io
import json
from zipfile import ZipFile

from conftest import final, handoff, last_packet, tool, verdict
from data_kratos.app import create_app
from data_kratos.read import _reproduction
from data_kratos.runtime.api import replace_source_version, revoke_source, submit_request
from data_kratos.storage.api import list_model_calls, read_execution
from test_v03_join import FORMATS, join_call, join_inputs
from test_v03_multi import table, web_app
from test_v03_sqlite import dispatches


def unzip(response):
    assert response.status_code == 200, response.text if not response.is_success else ""
    with ZipFile(io.BytesIO(response.content)) as archive:
        return json.loads(archive.read("manifest.json")), {name: archive.read(name) for name in archive.namelist()}


def run_formal_join(app, session, left, right, *, deny_xlsx=False):
    def author(_):
        joined = table(last_packet(app.transport.sent, "join"))
        independent = table(last_packet(app.transport.sent, "independent"))
        items = [{"kind": "table", "ref": joined["product_ref"]}, {"kind": "table", "ref": independent["product_ref"]}]
        if deny_xlsx:
            items.extend({"kind": "file", "ref": joined["product_ref"], "format": fmt} for fmt in FORMATS)
        return final(handoff(f"连接表 [[{joined['product_ref']}]]\n\n独立右表 [[{independent['product_ref']}]]", *items),
                     usage={"prompt_tokens": 123, "completion_tokens": 24, "total_tokens": 147,
                            "prompt_tokens_details": {"cached_tokens": 19}})

    def audit(body):
        basis = json.loads(body["messages"][-1]["content"])
        ids = [entry["id"] for entry in basis["candidate"] if not deny_xlsx or entry.get("file", {}).get("format") != "xlsx"]
        if not deny_xlsx:
            return verdict(*ids)
        denied = next(entry["id"] for entry in basis["candidate"] if entry.get("file", {}).get("format") == "xlsx")
        return final(json.dumps({"verdicts": [{"id": key, "action": "keep", "reason": "已核对"} for key in ids]
                                 + [{"id": denied, "action": "remove", "reason": "Excel 交付资格未通过"}],
                                 "missing": []}, ensure_ascii=False))

    app.transport.steps[:] = [
        lambda _: tool("join", "run_analysis", **join_call(left, right, save_as="combined", formats=FORMATS)),
        lambda _: tool("independent", "run_analysis", mode="method", method="transform.table@1",
                       inputs=[{"name": "R", "ref": right}],
                       args={"input": "R", "steps": [{"op": "select", "columns": ["k", "note"]}]}),
        author, audit,
    ]
    state = submit_request(app, session, "交 SQLite 与文件的连接表和独立右表。"
                                         + ("连接表交 CSV、Excel 和 JSON 文件。" if deny_xlsx else ""))
    assert state["state"] == "committed", state
    return state, table(last_packet(app.transport.sent, "join")), table(last_packet(app.transport.sent, "independent"))


def test_reproduction_preserves_original_inputs_and_rechecks_after_revocation(app, tmp_path, monkeypatch):
    with web_app(app) as web:
        session = web.post("/api/sessions").json()["session_id"]
        route = f"/api/sessions/{session}"
        database, left, right = join_inputs(app, web, route, tmp_path / "left.db")
        state, joined, independent = run_formal_join(app, session, left, right, deny_xlsx=True)
        base = f"{route}/answers/{state['answer_id']}"
        request = f"{base}/reproduction"
        sql = dispatches(app)
        calls = list_model_calls(app.store, session)
        assert len(calls) == 4 and sum(call["purpose"] == "review" for call in calls) == 1
        assert web.get(f"{base}/usage").json()["tokens"]["input"] == {
            "known_sum": 123, "reported_calls": 1, "unknown_calls": 3,
        }
        assert web.get(request, params={"ref": "result:unrelated"}).status_code == 400
        manifest, entries = unzip(web.get(request, params={"files": "1", "ref": joined["ref"]}))
        assert {entry["ref"] for entry in manifest["sources"]} == {left, right}
        assert {entry["format"] for entry in manifest["files"]} == {"csv", "json"}
        assert any(entry.get("format") == "xlsx" and entry["reason"] == "not_delivered" for entry in manifest["missing"])
        snapshot = next(entry for entry in manifest["sources"] if entry["ref"] == left)
        assert snapshot["query"]["sql"] == "SELECT k,note FROM l ORDER BY rowid"
        assert json.loads(entries[snapshot["path"]])["rows"] == [[1, "left"], [2, "first"], [2, "second"]]
        assert manifest["executions"][0]["spec"]["method"] == "join.tables@1"
        assert manifest["executions"][0]["environment"]["python"]

    replace_source_version(app, session, "right", "right.csv", b"k,note\n99,replacement\n", 1)
    cold = create_app(app.store.root, app.config_dir, transport=app.transport)
    with web_app(cold) as web:
        _, cold_entries = unzip(web.get(request, params={"files": "1", "ref": joined["ref"]}))
        assert cold_entries == entries
        before = _reproduction.ZipFile
        revoked = False

        def prepare(*args, **kwargs):
            nonlocal revoked
            if not revoked:
                revoked = True
                revoke_source(cold, session, database)
            return before(*args, **kwargs)

        monkeypatch.setattr(_reproduction, "ZipFile", prepare)
        manifest, entries = unzip(web.get(request, params={"files": "1"}))
        assert manifest["status"] == "partial"
        assert manifest["missing"] == [{"result": joined["ref"], "reason": "revoked"}]
        assert [item["ref"] for item in manifest["results"]] == [independent["ref"]]
        assert [entry["ref"] for entry in manifest["sources"]] == [right]
        assert not any(b"SELECT k,note FROM l" in value for value in entries.values())
        assert {entry["result"] for entry in manifest["files"]} == {independent["ref"]}
        assert web.get(f"{base}/usage").json()["status"] == "restricted"
        assert dispatches(cold) == sql and list_model_calls(cold.store, session) == calls
        assert read_execution(cold.store, joined["ref"].split(":")[1])["status"] == "completed"
