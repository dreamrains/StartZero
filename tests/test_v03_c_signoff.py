"""V03-16 acceptance against the normal Web endpoints and persisted results."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from time import monotonic, sleep

import pytest

from conftest import final, handoff, last_packet, tool, verdict
from data_kratos.evidence import _table_exports
from data_kratos.runtime import _publish
from data_kratos.runtime.api import revoke_source
from data_kratos.storage.api import list_model_calls
from test_v03_join import FORMATS, join_call
from test_v03_multi import independent, joint, table, web_app
from test_v03_reproduction import unzip
from test_v03_sqlite import dispatches


QUESTION = ("C 阶段联验。分别交六个来源的实际行数，交两主源自然日对齐表及折线，"
            "用共同键 k 做外连接并另存，交实际 CSV、Excel、JSON。缺项说明原因。")


def seed(client, session, root: Path, *, missing=False):
    route = f"/api/sessions/{session}"
    database = root / "fact.sqlite"
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute("CREATE TABLE facts(k INTEGER, day TEXT, amount INTEGER)")
        conn.executemany("INSERT INTO facts VALUES (?,?,?)", [
            (1, "2026-01-01 08:00", 2), (2, "2026-01-01 12:00", 3), (2, "2026-01-03 12:00", 0),
        ])

    def upload(name, content):
        reply = client.post(f"{route}/sources", params={"filename": name}, content=content)
        assert reply.is_success, reply.text
        return reply.json()

    db = upload("fact.sqlite", database.read_bytes())
    query = client.post(f"{route}/sources/{db['ref']}/query", json={
        "command_id": "snapshot-once", "name": "left_snapshot",
        "sql": "SELECT k, day, amount FROM facts WHERE amount >= ? ORDER BY rowid", "parameters": [0],
    })
    assert query.is_success, query.text
    left = query.json()
    right = upload("right.csv", b"k,day,amount\n2,2026-01-02,7\n3,2026-01-03,11\n")
    sources = {}
    for n in (1, 4, 5, 6):
        text = "k,day,amount\n" + "".join(f"{i},2026-01-01,{i}\n" for i in range(n))
        sources[n] = upload(f"aux{n}.csv", text.encode())
    sources.update({2: right, 3: left})
    if missing:
        digest = sources[6]["sha256"]
        (root / "data" / "artifacts" / digest[:2] / digest).unlink()
    for source in sources.values():
        response = client.post(f"{route}/sources/{source['ref']}/description", json={
            "grain": "一笔交易", "columns": {"amount": {"meaning": "实收金额", "unit": "CNY"}},
        })
        assert response.is_success, response.text
    return {"database": db["ref"], "left": left["ref"], "right": right["ref"],
            "inputs": [{"name": f"S{n}", "ref": sources[n]["ref"]} for n in range(1, 7)]}


def steps(transport, sample, *, missing=False, failed_file=False):
    combined = [{"name": "L", "ref": sample["left"]}, {"name": "R", "ref": sample["right"]}]

    def call(identity, arguments):
        return lambda _: tool(identity, "run_analysis", **arguments)

    def result(identity):
        return last_packet(transport.sent, identity)

    def chart(_):
        aligned = table(result("align"))
        return tool("chart", "run_analysis", mode="python", inputs=[{"name": "aligned", "ref": aligned["ref"]}],
                    code="emit_chart('daily', table='aligned', kind='line', x='date', y='value:L', title='自然日联验折线')")

    def author(_):
        singles = [entry for entry in result("six")["results"] if entry["kind"] == "table"]
        assert [entry["preview"][0][0] for entry in singles] == list(range(1, 6 if missing else 7))
        aligned, joined = table(result("align")), table(result("join"))
        graph = next(entry for entry in result("chart")["results"] if entry["kind"] == "chart")
        assert aligned["preview"] == [["2026-01-01", 5, None], ["2026-01-02", None, 7], ["2026-01-03", 0, 11]]
        assert joined["preview"] == [[1, "2026-01-01 08:00", 2, None, None],
                                     [2, "2026-01-01 12:00", 3, "2026-01-02", 7],
                                     [2, "2026-01-03 12:00", 0, "2026-01-02", 7],
                                     [3, None, None, "2026-01-03", 11]]
        items, paragraphs = [], []
        for number, entry in enumerate(singles, 1):
            items.append({"kind": "table", "ref": entry["product_ref"], "label": f"独立来源 {number}"})
            paragraphs.append(f"独立来源 {number} 为 {number} 行。[[{entry['product_ref']}]]")
        for label, entry in (("自然日对齐", aligned), ("外连接结果", joined), ("自然日折线", graph)):
            items.append({"kind": entry["kind"], "ref": entry["product_ref"], "label": label,
                          **({"chart_kind": "line", "block": f"b{len(paragraphs) + 1}"} if entry["kind"] == "chart" else {})})
            paragraphs.append(f"{label} [[{entry['product_ref']}]]")
        for fmt in FORMATS:
            item = {"kind": "file", "ref": joined["product_ref"], "format": fmt, "label": f"连接 {fmt.upper()}"}
            if failed_file and fmt == "xlsx":
                item["missing"] = "Excel 落盘失败"
            items.append(item)
        if missing:
            assert result("six")["failed"][0]["ref"] == "source:aux6:v1"
            assert result("joint-all")["status"] == "failed" and result("joint-all")["results"] == []
            items += [{"kind": "table", "label": "第六来源", "missing": "source:aux6:v1 原件缺失"}]
        return final(handoff("\n\n".join(paragraphs), *items),
                     usage={"prompt_tokens": 2048, "completion_tokens": 220, "total_tokens": 2268})

    def audit(body):
        material = json.loads(body["messages"][-1]["content"])
        evidence = next(item for item in material["executions"] if item["method"] == "join.tables@1")["coverage"]
        assert evidence["row_pairs_sample"] == [[1, None], [2, 1], [3, 1], [None, 2]]
        assert [evidence[side]["output_input_rows"] for side in ("left", "right")] == [3, 2]
        assert evidence["right"]["repeated_matches"] == 1
        assert evidence["result_column_lineage"]["k"] == {"left": "k", "right": "k"}
        if missing:
            assert material["input_failures"][0]["ref"] == "source:aux6:v1"
        notes = ["第六来源 source:aux6:v1 原件缺失"] if missing else []
        if failed_file:
            notes.append("连接 XLSX 落盘失败")
        return verdict(*(item["id"] for item in material["candidate"]), missing=notes)

    seq = [call("six", independent(sample["inputs"]))]
    if missing:
        seq.append(call("joint-all", joint(sample["inputs"], "sum")))
    seq.extend([call("align", joint(combined)),
                call("join", join_call(sample["left"], sample["right"], save_as="联验外连接", formats=FORMATS)),
                chart, author, audit])
    return seq


def answered(client, request):
    deadline = monotonic() + 25
    while monotonic() < deadline:
        state = client.get(f"/api/requests/{request}").json()
        if state.get("answer_id"):
            return state
        assert state["state"] not in {"failed", "cancelled", "stopped"}, state
        sleep(.03)
    raise AssertionError(state)


@pytest.mark.parametrize("case", ["complete", "missing", "after-review", "disk", "lost-notification"])
def test_c_joint_acceptance(app, tmp_path, monkeypatch, case):
    with web_app(app) as web:
        session = web.post("/api/sessions").json()["session_id"]
        route = f"/api/sessions/{session}"
        sample = seed(web, session, tmp_path, missing=case == "missing")
        if case == "after-review":
            app.hooks["before_commit"] = lambda _: revoke_source(app, session, sample["database"])
        if case == "lost-notification":
            append_event = _publish.append_event

            def omit(store, sid, aid, kind, payload):
                if kind not in {"answer_committed", "turn_ended"}:
                    return append_event(store, sid, aid, kind, payload)

            monkeypatch.setattr(_publish, "append_event", omit)
        if case == "disk":
            put_artifact = _table_exports.put_artifact

            def fail_xlsx(store, data):
                if data.startswith(b"PK"):
                    raise OSError("fixture disk full")
                return put_artifact(store, data)

            monkeypatch.setattr(_table_exports, "put_artifact", fail_xlsx)
        app.transport.steps[:] = steps(app.transport, sample, missing=case == "missing", failed_file=case == "disk")
        request = web.post(f"{route}/requests", json={"question": QUESTION}).json()["request_id"]
        state = answered(web, request)
        url = f"{route}/answers/{state['answer_id']}"
        answer = web.get(url).json()
        assert answer["delivery"] == ("full" if case in {"complete", "lost-notification"} else "partial"), answer
        join_result = table(last_packet(app.transport.sent, "join"))["ref"]
        if case == "lost-notification":
            events = web.get(f"{route}/events").json()
            assert not {entry["kind"] for entry in events} & {"answer_committed", "turn_ended"}
            assert web.get(f"{route}/turns").json()[0]["answer_id"] == state["answer_id"]
        calls = list_model_calls(app.store, session, request)
        assert [call["purpose"] for call in calls].count("review") == 1
        assert dispatches(app) == {"snapshot-once": 1}
        manifest, payloads = unzip(web.get(f"{url}/reproduction", params={"files": "1"}))
        chart = next((item for item in answer["product_views"] if item["kind"] == "chart"), None)
        if case == "after-review":
            assert join_result not in answer["products"] and not chart
            assert all(entry["ref"] != sample["left"] for entry in manifest["sources"])
            assert all(b"SELECT k, day, amount FROM facts" not in data for data in payloads.values())
            independent_right = next(item for item in last_packet(app.transport.sent, "six")["results"]
                                     if item.get("input_ref") == sample["right"] and item["kind"] == "table")
            assert web.get(f"{route}/results/{independent_right['ref']}/files/csv",
                           params={"answer_id": state["answer_id"]}).is_success
        else:
            assert chart is not None and web.get(f"{route}/results/{chart['ref']}/files/html",
                                                  params={"answer_id": state["answer_id"]}).is_success
            formats = {entry["format"] for entry in manifest["files"] if entry["result"] == join_result}
            assert formats == ({"csv", "json"} if case == "disk" else set(FORMATS))
            assert any(entry["spec"].get("code_sha256") and entry.get("code") for entry in manifest["executions"])
        assert len(answer["products"]) >= (5 if case == "after-review" else 8), answer
        assert list_model_calls(app.store, session, request) == calls and dispatches(app) == {"snapshot-once": 1}
