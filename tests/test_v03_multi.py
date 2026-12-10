"""Verify multi-source business results, their actual inputs and formal readback."""

from contextlib import contextmanager
import json
from time import monotonic, sleep

import pytest

from conftest import final, handoff, last_packet, tool, verdict
from data_kratos.contracts.errors import Invalid
from data_kratos.evidence.read_api import read_ref
from data_kratos.runtime._tools import run_analysis
from data_kratos.runtime.api import confirm_source_description, open_session, upload_source
from data_kratos.storage.api import list_model_calls, read_result
from test_v03_sources import open_web
from test_v03_sqlite import database_file, dispatches


AGGREGATE = {"group_by": [], "aggregations": [
    {"name": "rows", "op": "SIZE"}, {"name": "total", "op": "SUM", "column": "amount"},
]}


@contextmanager
def web_app(app):
    server, web = open_web(app)
    try:
        yield web
    finally:
        web.close()
        server.shutdown()
        server.server_close()


def independent(inputs):
    return {"mode": "method", "method": "multi.sources@1", "inputs": inputs, "args": {
        "operation": "independent",
        "operations": [{"input": item["name"], "method": "aggregate.groups@1", "args": AGGREGATE} for item in inputs],
    }}


def joint(inputs, combine="parallel", **fields):
    return {"mode": "method", "method": "multi.sources@1", "inputs": inputs, "args": {
        "operation": "joint", "combine": combine, "metrics": [
            {"input": item["name"], "date_column": "day", "metric_column": "amount", **fields} for item in inputs],
    }}


def table(packet):
    return next(result for result in packet["results"] if result["kind"] == "table")


def test_sqlite_and_file_preserve_independent_results_and_report_missing_input(app, tmp_path):
    with web_app(app) as web:
        session = web.post("/api/sessions").json()["session_id"]
        route = f"/api/sessions/{session}"
        native = database_file(tmp_path / "daily.sqlite")
        added = web.post(f"{route}/sources", params={"filename": "daily.sqlite"}, content=native)
        assert added.is_success, added.text
        snapshot = web.post(f"{route}/sources/{added.json()['ref']}/query",
                            json={"name": "A", "command_id": "setup", "sql": "SELECT day, amount FROM activity"}).json()
        b = upload_source(app, session, "B.csv", b"day,amount\n2026-01-02,7\n2026-01-03,11\n")
        c = upload_source(app, session, "C.csv", b"day,amount\n2026-01-01,13\n")
        digest = c["sha256"]
        (app.store.root / "artifacts" / digest[:2] / digest).unlink()
        for source, unit in ((snapshot, "CNY"), (b, "USD")):
            confirm_source_description(app, session, source["ref"], 0,
                                       {"grain": "收款", "columns": {"amount": {"meaning": "实收", "unit": unit}}})
        inputs = [{"name": name, "ref": f"source:{name}:v1"} for name in "ABC"]

        def packet(call_id):
            return last_packet(app.transport.sent, call_id)

        def author(_):
            batch = packet("independent")
            independent_tables = [p for p in batch["results"] if p["kind"] == "table"]
            assert [(p["input_ref"], p["preview"], p["column_units"]) for p in independent_tables] == [
                ("source:A:v1", [[3, 5.5]], {"total": "CNY"}),
                ("source:B:v1", [[2, 18]], {"total": "USD"}),
            ]
            assert batch["status"] == "partial" and batch["failed"][0]["ref"] == "source:C:v1"
            assert not packet("all")["results"] and packet("all")["failed"][0]["ref"] == "source:C:v1"
            aligned = table(packet("alignment"))
            assert packet("alignment")["status"] == "partial"
            assert aligned["preview"] == [["2026-01-01", 5.5, None], ["2026-01-02", None, 7], ["2026-01-03", 0, 11]]
            assert aligned["columns"] == ["date", "value:A", "value:B"]
            items = [{"kind": "table", "ref": record["product_ref"]} for record in [*independent_tables, aligned]]
            return final(handoff("A 和 B 各自按原单位交表。C v1 原件缺失，三源联合量缺失。"
                                 + " ".join(f"[[{item['ref']}]]" for item in items), *items))

        def reviewer(body):
            evidence = json.loads(body["messages"][-1]["content"])
            assert evidence["input_failures"][0]["ref"] == "source:C:v1"
            scope = next(entry["coverage"] for entry in evidence["executions"] if entry["method"] == "multi.sources@1")
            assert scope["union_days"] == 3
            assert [(item["ref"], item["input_rows"], item["span_days"], item["unit"]) for item in scope["sources"].values()] == [
                ("source:A:v1", 3, 3, "CNY"), ("source:B:v1", 2, 2, "USD"),
            ]
            return verdict(*(block["id"] for block in evidence["candidate"]), missing=["C v1 原件缺失，三源联合量缺失"])

        app.transport.steps.extend([
            lambda _: tool("independent", "run_analysis", **independent(inputs)),
            lambda _: tool("all", "run_analysis", **joint(inputs, "sum")),
            lambda _: tool("alignment", "run_analysis", **joint(inputs[:2], "sum")),
            author, reviewer,
        ])
        request = web.post(f"{route}/requests", json={"question": "保留各源实际结果。三方联合量遇到缺项要写明。"}).json()
        request_id = request["request_id"]
        deadline = monotonic() + 10
        while monotonic() < deadline:
            state = web.get(f"/api/requests/{request_id}").json()
            if state.get("answer_id"):
                break
            sleep(0.03)
        assert state.get("answer_id"), state
        answer = web.get(f"{route}/answers/{state['answer_id']}").json()
        assert answer["delivery"] == "partial"
        tables = [item for item in packet("independent")["results"] if item["kind"] == "table"]
        refs = [item["ref"] for item in tables] + [table(packet("alignment"))["ref"]]
        assert answer["products"] == refs
        lineage = [read_result(app.store, ref)["depends"] for ref in refs]
        assert lineage[2] == [lineage[0][0], lineage[1][0]]
        assert len([call for call in list_model_calls(app.store, session, request_id) if call["purpose"] == "review"]) == 1
        assert web.post(f"{route}/sources/{added.json()['ref']}/revoke").is_success
        assert [read_ref(app.store, session, ref)["status"] for ref in refs] == ["revoked", "available", "revoked"]
        assert dispatches(app) == {"setup": 1}


def test_input_width_same_digest_and_numeric_alignment(app):
    session = open_session(app)
    attempt = {"session_id": session, "attempt_id": "attempt", "request_id": "request", "facts": {}}
    raw = b'day,amount\n2026-01-01,"1,5"\n2026-01-01,2\n2026-01-03,0\n'
    inputs = [{"name": str(n), "ref": upload_source(app, session, f"sample{n}.csv", raw)["ref"]} for n in range(17)]
    for item in inputs[:2]:
        confirm_source_description(app, session, item["ref"], 0,
                                   {"grain": "收款", "columns": {"amount": {"meaning": "实收", "unit": "CNY"}}})
    for size in (1, 16):
        call = independent(inputs[:size])
        for entry in call["args"]["operations"]:
            entry["args"] = {"group_by": [], "aggregations": [{"name": "rows", "op": "SIZE"}]}
        packet = run_analysis(app, attempt, call, f"independent-{size}")
        assert packet["status"] == "completed"
        tables = [result for result in packet["results"] if result["kind"] == "table"]
        assert [result["input_ref"] for result in tables] == [item["ref"] for item in inputs[:size]]
        assert all(result["preview"] == [[3]] for result in tables)
    with pytest.raises(Invalid, match="1—16"):
        run_analysis(app, attempt, independent(inputs), "too-wide")
    for operation, expected in (("sum", [7, 0]), ("difference", [0, 0])):
        packet = run_analysis(app, attempt, joint(inputs[:2], operation, number_format="decimal_comma"), operation)
        assert packet["status"] == "completed"
        assert [row[-1] for row in table(packet)["preview"]] == expected
    repeat = [inputs[0], {**inputs[1], "ref": inputs[0]["ref"]}]
    with pytest.raises(Invalid, match="重复"):
        run_analysis(app, attempt, joint(repeat, number_format="decimal_comma"), "duplicate")
    with pytest.raises(Invalid, match="列不存在"):
        run_analysis(app, attempt, joint(inputs[:2], metric_column="invented"), "wrong-column")
    aware = upload_source(app, session, "aware.csv", b"day,amount\n2026-01-03T12:00:00+08:00,0\n")
    with pytest.raises(Invalid, match="同一时区"):
        run_analysis(app, attempt, joint([inputs[0], {"name": "aware", "ref": aware["ref"]}],
                                        number_format="decimal_comma"), "timezone")
