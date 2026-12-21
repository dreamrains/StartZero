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


def test_independent_tables_show_the_actual_denominators_to_author_and_review(app):
    from data_kratos.publication.api import _review_index

    sid = open_session(app)
    inputs = [dict(name=name, ref=upload_source(app, sid, name + ".csv", b"done,n,days\n1,2,5\n")["ref"])
              for name in ("a", "b")]
    spec = independent(inputs)
    for op, col in zip(spec["args"]["operations"], ("n", "days"), strict=True):
        op["args"] = dict(group_by=[], aggregations=[
            dict(name="rate", op="RATIO_OF_SUMS", column="done", denominator=col),
            dict(name="average", op="MEAN", column="done")])
    packet = run_analysis(app, dict(session_id=sid, attempt_id="compare", request_id="request", facts={}), spec, "run")
    tables = [dict(r, id=r["product_ref"]) for r in packet["results"] if r["kind"] == "table"]
    assert len(tables) == 2
    index = _review_index([], tables)
    for table, col, source, op in zip(tables, ("n", "days"), inputs, spec["args"]["operations"], strict=True):
        fact, = [c["comparison"] for c in index["checks"] if c["evidence"] == table["id"] and "comparison" in c]
        assert table["id"] + " " + fact in packet["continuation"]
        assert "done / " + col in fact and "有效行等权均值 done" in fact
        single = run_analysis(app, dict(session_id=sid, attempt_id=col, request_id=col, facts={}),
                              dict(mode="method", method=op["method"], inputs=[source],
                                   args=dict(input=source["name"], **op["args"])), "run")
        assert single["continuation"] == single["results"][0]["product_ref"] + " " + fact
    assert not any("criterion" in check for check in index["checks"])
    assert not any("comparison" in c for c in _review_index([], tables[:1])["checks"])


def test_reuse_only_complete_matching_calendar_groups_for_comparison(app):
    sid = open_session(app)
    attempt = dict(session_id=sid, attempt_id="calendar", request_id="comparison", facts={})
    inputs = []
    for label, amount in (("east", 2), ("west", 3)):
        raw = "day,amount\n" + "".join(f"2026/02/{d:02},{amount}\n" for d in range(1, 29))
        source = upload_source(app, sid, f"{label}.csv", (raw + "2026/03/01,999\n").encode())
        inputs.append(dict(name=label, ref=source["ref"]))
    spec = independent(inputs)
    full = run_analysis(app, attempt, spec, "totals")
    assert [i["ref"] for i in full["next_inputs"]] == [t["ref"] for t in full["results"] if t["kind"] == "table"]
    assert "method_options" not in full
    for step in spec["args"]["operations"]:
        step["args"] = dict(group_by=["day"], calendar=dict(column="day", period="month", coverage="complete"),
                            aggregations=[dict(name=step["input"], op="SUM", column="amount")])
    monthly = run_analysis(app, attempt, spec, "months")
    join = monthly["method_options"][0]["call"]
    assert [v["ref"] for v in join["inputs"]] == [v["ref"] for v in monthly["next_inputs"]]
    joined = run_analysis(app, attempt, join, "join")
    child = run_analysis(app, attempt, dict(mode="method", method="reshape.table@1", inputs=[joined["next_input"]],
        args=dict(input="t", operation="melt", index=["day"], key="shop", value="sales", columns=["east", "west"])), "melt")
    assert table(child)["preview"] == [["2026-02-01", "east", 56], ["2026-02-01", "west", 84]]
    spec["args"]["operations"][0]["args"]["calendar"]["coverage"] = "all"
    mismatch = run_analysis(app, attempt, spec, "different")
    assert "method_options" not in mismatch


def test_subtotals_must_follow_actual_members_through_join_and_derive(app):
    sid = open_session(app)
    attempt = dict(session_id=sid, attempt_id="attempt", request_id="request", facts={})
    for index, changed in enumerate((30, 37)):
        stores = {"a": [10], "b": [20, 0], "c": [changed, 0, 0]}
        if index:
            stores = dict(reversed(stores.items()))
        sources = []
        for name, amounts in stores.items():
            raw = "period,unit,amount\n" + "".join(f"2026-01,CNY,{n}\n" for n in amounts)
            source = upload_source(app, sid, f"{name}{index}.csv", raw.encode())
            sources.append(dict(name=name, ref=source["ref"]))
        keys = ["period", "unit"]
        spec = independent(sources)
        for op in spec["args"]["operations"]:
            name = op["input"]
            op["args"] = dict(group_by=keys, aggregations=[
                dict(name=name+"n", op="SIZE"), dict(name=name+"s", op="SUM", column="amount")])
        packet = run_analysis(app, attempt, spec, f"group{index}")
        refs = {r["input"]: r["ref"] for r in packet["results"] if r["kind"] == "table"}
        assert set(refs) == stores.keys()
        suggestion, = packet["method_options"]
        suggested = suggestion["call"]
        assert suggested["method"] == "join.tables@1" and suggested["args"]["keys"] == keys
        assert [v["ref"] for v in suggested["inputs"]] + suggestion["remaining"] == [refs[n] for n in stores]
        literal = run_analysis(app, attempt, dict(
            mode="python", inputs=[dict(name=k, ref=v) for k, v in refs.items()],
            code="total = 10 + 20 + 30\nemit_value('total', total)"), f"literal{index}")
        assert literal["failed"][0]["name"] == "total"
        assert all(r["kind"] == "stdout" for r in literal["results"])

        def method(label, method_id, inputs, **args):
            response = run_analysis(app, attempt, dict(mode="method", method=method_id, args=args,
                                    inputs=[dict(name=n, ref=refs[n]) for n in inputs]), f"{label}{index}")
            refs[label] = table(response)["ref"]
            view = read_ref(app.store, sid, refs[label])
            assert set(view["parents"]) == {refs[n] for n in inputs}
            return dict(zip(view["columns"], view["data"]["rows"][0], strict=True))

        for name, left, right in (("ab", "a", "b"), ("abc", "ab", "c")):
            method(name, "join.tables@1", [left, right], left=left, right=right, keys=keys, how="outer")
        for name, parent, left, right in (("part", "abc", "a", "b"), ("total", "part", "part", "c")):
            row = method(name, "derive.columns@1", [parent], input=parent, formulas=[
                dict(op="sum", left=left+k, right=right+k, name=name+k) for k in ("n", "s")])
        assert (row["totaln"], row["totals"]) == (sum(map(len, stores.values())), sum(map(sum, stores.values())))
        assert (row["period"], row["unit"]) == ("2026-01", "CNY")
        lineage = read_ref(app.store, sid, refs["total"])["data"]["metric_basis"]["column_sources"]
        by_name = {s["name"]: s["ref"] for s in sources}
        for suffix in ("n", "s"):
            assert lineage["part"+suffix] == [by_name[k] for k in "ab"]
            assert lineage["total"+suffix] == [by_name[k] for k in "abc"]
        assert not set(keys).intersection(lineage)


def test_source_totals_preserve_independent_parts_and_require_complete_compatible_scope(app):
    from data_kratos.runtime.api import replace_source_version, revoke_source

    sid = open_session(app)
    quote = "这些来源的订单互不重叠，实收可直接相加"
    attempt = dict(session_id=sid, attempt_id="totals", request_id="total", question=quote, facts={})
    sources = []
    for name, values, unit in (("a", [10], "CNY"), ("b", [20, 0], "CNY"), ("c", [30, 0, 0], "CNY"),
                               ("a_fine", [.004], "CNY"), ("b_fine", [.004], "CNY"), ("foreign", [7], "USD")):
        raw = "period,unit,amount\n" + "".join(f"2026-01,{unit},{value}\n" for value in values)
        source = upload_source(app, sid, f"{name}.csv", raw.encode())
        confirm_source_description(app, sid, source["ref"], 0,
                                   {"grain": "每行一笔订单", "columns": {"amount": {"meaning": "实收", "unit": unit}}})
        sources.append({"name": name, "ref": source["ref"]})
    original = [source["ref"] for source in sources[:3]]

    def summary(inputs, expected, confirmed=True, **options):
        args = {"sources": expected, "amount_column": "amount", "unit_column": "unit", "month_column": "period", **options}
        if confirmed:
            args.update(disjoint="yes", additive="yes")
            args.setdefault("additive_measure", "实收")
        return run_analysis(app, attempt, {"mode": "method", "method": "total.sources@1",
                                          "inputs": inputs, "args": args}, "totals-call")

    def reports(packet):
        return [p["stats"] for p in packet["results"]]

    all_stores = summary(list(reversed(sources[:3])), original)
    assert all_stores["status"] == "completed"
    *parts, total = reports(all_stores)
    assert [p["source"] for p in parts] == original
    assert [(p["rows"], p["amount"]) for p in parts] == [(1, 10), (2, 20), (3, 30)]
    assert (total["total_count"], total["total_amount"]) == (6, 60)
    attempt["question"] = "Les commandes sont disjointes et les montants peuvent être additionnés."
    from data_kratos.evidence.read_api import execution_receipt
    explicit = summary(sources[:3], original)
    assert reports(explicit)[-1]["total_amount"] == 60
    sample = execution_receipt(app.store, sid, explicit["execution_id"])["receipt"]["sample"]
    assert sample["independence_evidence"] == {"question": attempt["question"], "confirmations": []}
    assert len(reports(summary(sources[:3], original, additive_measure=""))) == 3
    assert len(reports(summary(sources[:3], original, False, additive_measure="实收"))) == 3
    attempt["question"] = ""
    assert len(reports(summary(sources[:3], original))) == 3
    attempt["question"] = quote
    replacement = replace_source_version(app, sid, "c", "c.csv", b"period,unit,amount\n2026-01,CNY,37\n"
                                                                  b"2026-01,CNY,0\n2026-01,CNY,0\n", 1)
    confirm_source_description(app, sid, replacement["ref"], 0,
                               {"grain": "每行一笔订单", "columns": {"amount": {"meaning": "实收", "unit": "CNY"}}})
    updated = {"name": "c_new", "ref": replacement["ref"]}
    current = [*original[:2], updated["ref"]]
    with pytest.raises(Invalid) as error:
        summary([updated, *sources[:2]], current, obsolete=True, other=True)
    assert error.value.path == ["args", "obsolete"] and "other" in str(error.value)
    assert reports(summary([updated, *sources[:2]], current))[-1]["total_amount"] == 67
    fine = sources[3:5]
    fine_refs = [s["ref"] for s in fine]
    assert reports(summary(fine, fine_refs))[-1]["total_amount"] == .008
    for stage, expected in (("per_source", 0), ("grand_total", .01)):
        rounded = summary(fine, fine_refs, rounding={"places": 2, "rule": "half_up", "stage": stage})
        assert reports(rounded)[-1]["total_amount"] == expected
    for inputs, expected, confirmed in (
        (sources[:2], original, True),
        (sources[:3], original, False),
        ([*sources[:3], {**sources[0], "name": "duplicate"}], original, True),
        ([sources[0], sources[-1]], [sources[0]["ref"], sources[-1]["ref"]], True),
        ([sources[2], updated], [sources[2]["ref"], updated["ref"]], True),
        ([*sources[:2], {"name": "unknown", "ref": "source:unknown:v1"}],
         [*original[:2], "source:unknown:v1"], True),
    ):
        partial = summary(inputs, expected, confirmed)
        assert partial["status"] == "partial" and len(reports(partial)) >= 2
        assert all("total_amount" not in record for record in reports(partial))
    for name, month, grain in (("tmp_feb", "02", "每行一笔订单"), ("tmp_person", "01", "每行一位客户"),
                                ("tmp_same", "01", "每行一笔订单")):
        src = upload_source(app, sid, name + ".csv", f"period,unit,amount\n2026-{month},CNY,10\n".encode())
        confirm_source_description(app, sid, src["ref"], 0, {"grain": grain, "columns": {
            "amount": {"meaning": "实收", "unit": "CNY"}}})
        copy = {"ref": src["ref"], "name": name}
        report = reports(summary([copy, sources[0]], [original[0], src["ref"]]))
        assert [part["source"] for part in report[:2]] == [original[0], src["ref"]]
        if name == "tmp_same":
            assert report[-1]["total_amount"] == 20 and report[-1]["total_count"] == 2
        else:
            assert len(report) == 2
    averages = []
    for name in ("mean_a", "mean_b"):
        src = upload_source(app, sid, name + ".csv", b"period,unit,amount\n2026-01,CNY,10\n")
        confirm_source_description(app, sid, src["ref"], 0, {"grain": "店", "columns": {
            "amount": {"meaning": "平均客单价", "unit": "CNY"}}})
        averages.append({"ref": src["ref"], "name": name})
    assert len(reports(summary(averages, [s["ref"] for s in averages]))) == 2
    stopped = run_analysis(app, attempt, {"mode": "method", "method": "total.sources@1", "inputs": sources[:3],
        "args": {"sources": original, "amount_column": "amount", "unit_column": "unit", "month_column": "period",
                 "disjoint": "yes", "additive": "yes", "additive_measure": "实收"}}, "stopped", cancelled=lambda: True)
    assert stopped["results"] == [] and stopped["status"] != "completed"
    revoke_source(app, sid, sources[2]["ref"])
    partial = summary(sources[:3], original)
    assert partial["status"] == "partial"
    assert [(p["source"], p["amount"]) for p in reports(partial)] == list(zip(original[:2], [10, 20]))
    assert all_stores["results"][2]["ref"] not in {p["ref"] for p in partial["results"]}
    assert read_ref(app.store, sid, all_stores["results"][0]["ref"])["status"] == "available"
    assert read_ref(app.store, sid, all_stores["results"][-1]["ref"])["status"] == "revoked"


def _two_sources(app, amounts, **conditions):
    sid = open_session(app)
    inputs = []
    for name, amount in zip(("a", "b"), amounts, strict=True):
        ref = upload_source(app, sid, name + ".csv", f"period,unit,amount\n2026-02,CNY,{amount}\n".encode())["ref"]
        confirm_source_description(app, sid, ref, 0, {"grain": "订单", "columns": {
            "amount": {"meaning": "实收", "unit": "CNY"}}})
        inputs.append(dict(name=name, ref=ref))
    args = dict(sources=[i["ref"] for i in inputs], amount_column="amount", unit_column="unit", month_column="period",
                additive_measure="实收", **conditions)
    return sid, dict(mode="method", method="total.sources@1", inputs=inputs, args=args)


@pytest.mark.parametrize("pending,measure", [
    ("disjoint", "实收"), ("additive", "实收"), ("disjoint", None), ("additive", "其他"), ("overlap", None),
])
def test_joint_sum_separates_membership_from_metric_and_preserves_raw_statistics(app, pending, measure):
    sid = open_session(app)
    inputs = []
    for name, amount in [("a", 8), ("b", 11)]:
        oid = "AB" if pending == "overlap" else name
        csv = f"day,later,period,unit,amount,other,oid\n2026-02-03,2026-03-01,2026-02,CNY,{amount},4,{oid}\n"
        ref = upload_source(app, sid, name + ".csv", csv.encode())["ref"]
        confirm_source_description(app, sid, ref, 0, {"grain": "订单", "columns": {
            "amount": {"meaning": "实收", "unit": "CNY"}, "other": {"meaning": "实收", "unit": "CNY"},
            "oid": {"meaning": "跨店唯一订单号"}}})
        inputs.append(dict(name=name, ref=ref))
    attempt = dict(session_id=sid, request_id="rq", attempt_id="same", facts={}, question="核对独立订单的合计和各表原始行数")
    args = dict(sources=[i["ref"] for i in inputs], month_column="period", unit_column="unit",
                amount_column="amount", additive_measure="实收", disjoint="yes", additive="yes")
    choices = {"global_key": "oid"} if pending == "overlap" else {pending: "unknown"}
    call = dict(mode="method", method="total.sources@1", inputs=inputs, args=dict(args, **choices))
    if measure is None:
        del call["args"]["additive_measure"]
    else:
        call["args"]["additive_measure"] = measure
    prior = run_analysis(app, attempt, call, "parts")
    assert len(prior["results"]) == 2
    daily = list(reversed(inputs))
    raw = run_analysis(app, attempt, independent(daily), "raw")
    assert [r["preview"] for r in raw["results"] if r["kind"] == "table"] == [[[1, 11]], [[1, 8]]]
    for operation, column, row in [("parallel", "amount", [11, 8]), ("difference", "amount", [11, 8, 3]),
                                   ("sum", "other", [4, 4, 8] if pending == "additive" else [4, 4]),
                                   ("sum", "amount", [11, 8])]:
        packet = run_analysis(app, attempt, joint(daily, operation, metric_column=column), operation + column)
        assert table(packet)["preview"] == [["2026-02-03", *row]]
        if operation == "sum" and len(row) == 2:
            assert packet["status"] == "partial" and "combined" not in table(packet)["columns"]
        else:
            assert packet["status"] == "completed"
    other_window = run_analysis(app, attempt, joint(daily, "sum", date_column="later"), "other-period")
    if pending == "overlap":
        assert prior["key_check"]["shared_keys"] == 1
        assert table(other_window)["preview"] == [["2026-03-01", 11, 8]]
        return
    assert table(other_window)["preview"] == [["2026-03-01", 11, 8, 19]]
    attempt["facts"]["revisions"] = [dict(input_id="r", text="订单号全局唯一，实收可加", call_id="resolved")]
    resolved = run_analysis(app, attempt, dict(call, args=dict(args, global_key="oid")), "resolved")
    assert resolved["status"] == "completed" and resolved["key_check"]["shared_keys"] == 0
    assert table(run_analysis(app, attempt, joint(daily, "sum"), "valid"))["preview"] == [["2026-02-03", 11, 8, 19]]


def test_joint_amount_uses_original_operands_even_when_source_subtotal_rounds(app):
    sid = open_session(app)
    inputs = []
    for name, amounts in [("a", ["10000000000000000", "0.25"]), ("b", ["-10000000000000000"])]:
        csv = "day,amount\n" + "".join(f"2026-02-03,{v}\n" for v in amounts)
        ref = upload_source(app, sid, name + ".csv", csv.encode())["ref"]
        confirm_source_description(app, sid, ref, 0, {"grain": "调整记录", "columns": {
            "amount": {"meaning": "调整", "unit": "元"}}})
        inputs.append(dict(name=name, ref=ref))
    attempt = dict(session_id=sid, request_id="rq", attempt_id="daily", facts={}, question="求原始调整净额")
    result = table(run_analysis(app, attempt, joint(inputs, "sum"), "sum"))
    assert read_ref(app.store, sid, result["ref"])["data"]["rows"][0][-1] == 0.25


def _converted(app, attempt, item, fmt, column="amount"):
    spec = dict(column=column, target_type="numeric", format=fmt, on_error="keep")
    packet = run_analysis(app, attempt, dict(mode="method", method="convert.types@1", inputs=[item],
                          args=dict(input=item["name"], conversions=[spec])), "convert-" + item["name"] + fmt)
    table = next(r for r in packet["results"] if r["kind"] == "table")
    return dict(name=item["name"], ref=table["ref"])


def test_total_cannot_count_numeric_literals_retained_after_failed_suffix_conversion(app):
    sid = open_session(app)
    a = upload_source(app, sid, "a.json", '{"period":["2026-01","2026-01"],"amount":["1万",3],"unit":["CNY","CNY"]}'.encode())
    b = upload_source(app, sid, "b.csv", b"period,amount,unit\n2026-01,9,CNY\n")
    for item in (a, b):
        confirm_source_description(app, sid, item["ref"], 0, {"grain": "一行一单", "columns": {
            "amount": {"meaning": "收入", "unit": "CNY"}}})
    attempt = dict(session_id=sid, attempt_id="suffix", request_id="test", facts={}, question="独立订单收入可加")
    spec = dict(column="amount", target_type="numeric_with_suffix", on_error="keep")
    converted = run_analysis(app, attempt, dict(mode="method", method="convert.types@1",
        inputs=[dict(name="a", ref=a["ref"])], args=dict(input="a", conversions=[spec])), "convert")
    ref = converted["results"][0]["ref"]
    assert read_ref(app.store, sid, ref)["data"]["rows"][1][1] == 3
    args = dict(sources=[a["ref"], b["ref"]], amount_column="amount", unit_column="unit", month_column="period",
                additive_measure="收入", additive="yes", disjoint="yes")
    packet = run_analysis(app, attempt, dict(mode="method", method="total.sources@1", args=args,
                          inputs=[dict(name="a", ref=ref), dict(name="b", ref=b["ref"])]), "sum")
    assert [r["stats"]["amount"] for r in packet["results"]] == [10000, 9]
    assert packet["results"][0]["stats"]["excluded"] == 1


def test_missing_mode_does_not_misdiagnose_valid_original_units(app):
    sid = open_session(app)
    ref = upload_source(app, sid, "items.csv", b"amount\n2\n")["ref"]
    attempt = dict(session_id=sid, attempt_id="mode", request_id="test", question="amount 的单位是元", facts={})
    call = dict(method="aggregate.groups@1", inputs=[dict(name="s", ref=ref, source_units={"amount": "元"})],
                args=dict(AGGREGATE, input="s"))
    with pytest.raises(Invalid) as error:
        run_analysis(app, attempt, call, "missing")
    assert error.value.path == ["mode"] and "method" in str(error.value) and not attempt["facts"]
    result = run_analysis(app, attempt, dict(call, mode="method"), "fixed")
    assert result["results"][0]["column_units"]["total"] == "元"


@pytest.mark.parametrize("fmt,total", [("decimal_point", 42.003), ("decimal_comma", 42003)])
def test_source_totals_consume_registered_conversions(app, fmt, total):
    from data_kratos.evidence.read_api import execution_receipt

    sid, call = _two_sources(app, ["13.002", "29.001"], disjoint="yes", additive="yes")
    attempt = dict(session_id=sid, attempt_id="prepared", request_id="test", question="两来源互斥，实收可加", facts={})
    inputs = [_converted(app, attempt, item, fmt) for item in call["inputs"]]
    args = dict(call["args"])
    if fmt == "decimal_comma":
        args["sources"] = [i["ref"] for i in inputs]
    result = run_analysis(app, attempt, dict(call, inputs=inputs, args=args), "sum")
    assert result["results"][-1]["stats"]["total_amount"] == total
    receipt = execution_receipt(app.store, sid, result["execution_id"])
    assert [i["ref"] for i in receipt["inputs"]] == call["args"]["sources"]
    assert [i["result_id"] for i in receipt["inputs"]] == [i["ref"] for i in inputs]
    for item, part in zip(inputs, result["results"][:-1], strict=True):
        assert read_ref(app.store, sid, part["ref"])["parents"] == [item["ref"]]


def test_prepared_subtotals_ask_about_the_sources_and_resume_exact_operands(app):
    from data_kratos.evidence.read_api import attempt_results
    from data_kratos.runtime.api import answer_confirmation, submit_request

    sid, call = _two_sources(app, ["13.002", "29.001"], disjoint="ask", additive="yes")
    attempt = dict(session_id=sid, attempt_id="prepared", request_id="test", facts={})
    inputs = [_converted(app, attempt, item, "decimal_point") for item in call["inputs"]]
    args = dict(call["args"], sources=[i["ref"] for i in inputs], fixed_subjects=[inputs[0]["ref"]])
    app.transport.steps[:] = [lambda _: tool("sum", "run_analysis", **dict(call, inputs=inputs, args=args))]
    wait = submit_request(app, sid, "点为小数点，独立订单实收可加。请核对是否可以合计。")
    assert wait["state"] == "awaiting_confirmation"
    app.transport.steps[:] = [lambda _: final("分源 [[p1]] [[p2]]，合计 [[p3]]。<!--claims:new-->"),
                              lambda _: verdict("b1")]
    answer_confirmation(app, sid, wait["card_id"], [dict(id="disjoint", option_id="yes")])
    results = attempt_results(app.store, sid, wait["attempt_id"])
    assert len(results) == 3
    total, = [r for r in results if "total_amount" in r["meta"]["stats"]]
    assert total["meta"]["stats"]["total_amount"] == 42.003
    assert total["meta"]["stats"]["conditions"]["disjoint"]["origin"] == wait["card_id"]
    assert "number_formats" in json.dumps(app.transport.sent[-1], ensure_ascii=False)


def _keyed_sources(app, second=("K3", "K4"), definition="跨店唯一订单号"):
    sid = open_session(app)
    inputs = []
    for name, ids, amounts in (("a", ("K1", "K2"), (10, 3)), ("b", second, (12, 17))):
        data = "period,unit,amount,oid,alt\n" + "".join(
            f"2026-02,CNY,{amount},{oid},{name}{i}\n" for i, (amount, oid) in enumerate(zip(amounts, ids)))
        ref = upload_source(app, sid, name + ".csv", data.encode())["ref"]
        columns = {"amount": {"meaning": "实收", "unit": "CNY"}, "alt": {"meaning": "全局交易流水号"}}
        if name == "a" or definition:
            columns["oid"] = {"meaning": "跨店唯一订单号" if name == "a" else definition}
        confirm_source_description(app, sid, ref, 0, {"grain": "每行一笔", "columns": columns})
        inputs.append(dict(name=name, ref=ref))
    args = dict(sources=[i["ref"] for i in inputs], amount_column="amount", unit_column="unit", month_column="period",
                additive_measure="实收", global_key="oid", disjoint="yes", additive="yes")
    return sid, dict(mode="method", method="total.sources@1", inputs=inputs, args=args)


def test_prepared_source_keeps_key_conflicts_and_cannot_substitute_changed_keys_or_definitions(app):
    sid, call = _keyed_sources(app, ("K2", "K4"))
    attempt = dict(session_id=sid, attempt_id="prepared", request_id="test", question="互斥且实收可加", facts={})
    a, b = call["inputs"]
    prepared = _converted(app, attempt, a, "decimal_point")
    packet = run_analysis(app, attempt, dict(call, inputs=[prepared, b]), "sum")
    assert packet["key_check"]["shared_keys"] == 1
    assert [r["stats"]["amount"] for r in packet["results"]] == [13, 29]
    changed_key = _converted(app, attempt, b, "decimal_point", column="oid")
    partial = run_analysis(app, attempt, dict(call, inputs=[a, changed_key]), "partial")
    assert [r["stats"]["amount"] for r in partial["results"]] == [13]
    confirm_source_description(app, sid, a["ref"], 1, {"grain": "每行一笔", "columns": {
        "amount": {"meaning": "另一口径", "unit": "CNY"}}})
    stale = run_analysis(app, attempt, dict(call, inputs=[prepared, b]), "stale")
    assert [r["stats"]["amount"] for r in stale["results"]] == [29]
    assert "来源说明已变" in str(stale)


@pytest.mark.parametrize(("keys", "definition", "issue"), [
    (("K3", "K3"), "跨店唯一订单号", "源内重复 1"),
    (("K3", ""), "跨店唯一订单号", "缺失 1"),
    (("K3", "K4"), "门店内唯一编号", "定义或单位不同"),
    (("K3", "K4"), "", "缺少业务键"),
    (("K3", "K2"), "跨店唯一订单号", "互斥声明"),
])
def test_key_conflict_preserves_parts_and_rechecks_corrected_key(app, keys, definition, issue):
    from data_kratos.evidence.read_api import execution_receipt

    sid, call = _keyed_sources(app, keys, definition)
    attempt = dict(session_id=sid, attempt_id="keys", request_id="test", question="两来源互斥，实收可加", facts={})
    packet = run_analysis(app, attempt, call, "one")
    assert [part["stats"]["amount"] for part in packet["results"]] == [13, 29]
    assert issue in " ".join(packet["limits"])
    check = packet["key_check"]
    assert "K3" not in json.dumps(check)
    if check.get("shared_keys"):
        assert check["shared_keys"] == 1
        del call["args"]["global_key"]
        retry = run_analysis(app, attempt, call, "retry")
        assert retry["key_check"] == check and len(retry["results"]) == 2
    call["args"]["global_key"] = "alt"
    fixed = run_analysis(app, attempt, call, "two")
    total = fixed["results"][-1]["stats"]
    assert total["total_amount"] == 42 and total["key_check"]["shared_keys"] == 0
    assert not attempt["facts"]["source_limits"]
    sample = execution_receipt(app.store, sid, packet["execution_id"])["receipt"]["sample"]
    assert sample["key_check"] == check


def test_unsuccessful_key_change_does_not_erase_an_observed_overlap(app):
    sid, call = _keyed_sources(app, ("K2", "K4"))
    attempt = dict(session_id=sid, attempt_id="keys", request_id="test", question="跨店互斥，实收可加", facts={})
    conflict = run_analysis(app, attempt, call, "first")
    assert conflict["key_check"]["shared_keys"] == 1
    call["args"]["global_key"] = "unavailable"
    missing = run_analysis(app, attempt, call, "missing")
    assert missing["key_check"]["limits"]
    del call["args"]["global_key"]
    retry = run_analysis(app, attempt, call, "retry")
    assert len(retry["results"]) == 2
    assert retry["key_check"] == conflict["key_check"]
    call["args"]["global_key"] = "alt"
    fixed = run_analysis(app, attempt, call, "corrected")
    assert fixed["results"][-1]["stats"]["total_amount"] == 42
    assert not attempt["facts"]["source_limits"]


def test_overlap_checked_even_when_subtotals_fail(app):
    sid, call = _keyed_sources(app, ("K2", "K4"))
    attempt = dict(session_id=sid, attempt_id="retry", request_id="test",
                   question="两来源互斥，实收可加", facts={})
    failed = run_analysis(app, attempt, {**call, "args": dict(call["args"], month_column="absent")}, "bad")
    assert not failed["results"] and failed["key_check"]["shared_keys"] == 1
    del call["args"]["global_key"]
    retry = run_analysis(app, attempt, call, "retry")
    assert retry["key_check"] == failed["key_check"]
    assert [part["stats"]["amount"] for part in retry["results"]] == [13, 29]


def test_expanding_scope_preserves_measured_overlap_only_while_both_sources_remain(app):
    sid, call = _keyed_sources(app, ("K2", "K4"))
    third = upload_source(app, sid, "c.csv", b"period,unit,amount,oid,alt\n2026-02,CNY,6,K5,c0\n")["ref"]
    confirm_source_description(app, sid, third, 0, {"grain": "每行一笔", "columns": {
        "amount": {"meaning": "实收", "unit": "CNY"}, "oid": {"meaning": "跨店唯一订单号"},
        "alt": {"meaning": "全局交易流水号"}}})
    attempt = dict(session_id=sid, attempt_id="expand", request_id="test",
                   question="三份都互斥且实收可加，先核前两份，再核全部。", facts={})
    original = run_analysis(app, attempt, call, "pair")
    assert original["key_check"]["shared_keys"] == 1
    del call["args"]["global_key"]
    call["inputs"].insert(0, dict(name="c", ref=third))
    call["args"]["sources"].insert(0, third)
    expanded = run_analysis(app, attempt, call, "all")
    assert len(expanded["results"]) == 3
    assert [item["stats"]["amount"] for item in expanded["results"]] == [6, 13, 29]
    assert expanded["key_check"] == original["key_check"]
    reduced = {**call, "inputs": call["inputs"][:2], "args": dict(call["args"], sources=call["args"]["sources"][:2])}
    pair = run_analysis(app, attempt, reduced, "different_pair")
    assert pair["results"][-1]["stats"]["total_amount"] == 19
    call["args"]["global_key"] = "alt"
    rechecked = run_analysis(app, attempt, call, "new_key")
    assert rechecked["results"][-1]["stats"]["total_amount"] == 48
    assert len(rechecked["key_check"]["members"]) == 3


def test_complete_key_only_asks_remaining_condition_and_resumes_with_same_proof(app):
    from data_kratos.runtime.api import answer_confirmation, submit_request
    from data_kratos.storage.api import read_card

    sid, call = _keyed_sources(app)
    call["args"].update(disjoint="ask", additive="ask")
    app.transport.steps[:] = [lambda _: tool("sum", "run_analysis", **call)]
    wait = submit_request(app, sid, "请列各自实收和合计。")
    card = read_card(app.store, wait["card_id"])
    assert [q["id"] for q in card["questions"]] == ["additive"]
    app.transport.steps[:] = [lambda _: final("合计 [[p3]]。<!--claims:new-->"), lambda _: verdict("b1")]
    answer_confirmation(app, sid, card["card_id"], [dict(id="additive", option_id="yes")])
    basis = json.loads(app.transport.sent[-1]["body"]["messages"][-1]["content"])
    total, = [e["stats"] for e in basis["evidence"] if "total_amount" in e.get("stats", {})]
    assert total["total_amount"] == 42 and total["total_count"] == 4
    assert total["conditions"]["disjoint"]["origin"] == "key_check"
    assert total["conditions"]["additive"]["origin"] == card["card_id"]
    assert total["key_check"]["shared_keys"] == 0
    assert [i["distinct"] for i in total["key_check"]["members"]] == [2, 2]


@pytest.mark.parametrize("choice", ["yes", "no", "unknown"])
def test_key_check_after_subtotals_reuses_operands_and_reaches_review(app, choice):
    from data_kratos.runtime.api import answer_confirmation, submit_request
    from data_kratos.storage.api import read_card
    from data_kratos.evidence.read_api import attempt_results

    sid, call = _keyed_sources(app)
    parts = {**call, "args": dict(call["args"], disjoint="unknown", additive="unknown")}
    del parts["args"]["global_key"]
    call["args"].update(disjoint="ask", additive="ask")
    app.transport.steps[:] = [
        lambda _: tool("parts", "run_analysis", **parts),
        lambda _: tool("key", "run_analysis", **call)]
    wait = submit_request(app, sid, "需要核查能否合计。")
    card = read_card(app.store, wait["card_id"])
    assert [q["id"] for q in card["questions"]] == ["additive"]
    text = "两店合计 [[p3]]。" if choice == "yes" else "小计 [[p1]] [[p2]]。跨来源业务键未重叠，暂不合计。"
    app.transport.steps[:] = [lambda _: final(text + "<!--claims:new-->"), lambda _: verdict("b1")]
    answer_confirmation(app, sid, card["card_id"], [dict(id="additive", option_id=choice)])
    products = attempt_results(app.store, sid, wait["attempt_id"])
    basis = json.loads(app.transport.sent[-1]["body"]["messages"][-1]["content"])
    if choice != "yes":
        assert len(products) == 2
        assert basis["confirmation"]["reply"][0]["option_id"] == choice
        assert basis["confirmation"]["key_check"] == last_packet(app.transport.sent, "key")["key_check"]
        assert "key_check" not in basis["executions"][0]
        return
    assert len(products) == 3
    assert "key_check" not in basis["confirmation"]
    assert "related_limits" not in basis
    total, = [e["stats"] for e in basis["evidence"] if "total_amount" in e.get("stats", {})]
    assert total["key_check"]["column"] == "oid" and total["total_amount"] == 42


def test_shared_key_review_sees_conflict_even_with_only_subtotals(app):
    from data_kratos.runtime.api import submit_request
    from data_kratos.read.api import request_answer

    sid, call = _keyed_sources(app, ("K2", "K4"))
    app.transport.steps[:] = [
        lambda _: tool("parts", "run_analysis", **call),
        lambda _: final("两份小计 [[p1]] [[p2]]。跨来源有一个共同键，暂缺合计。<!--claims:new-->"),
        lambda _: verdict("b1", missing=["合计需先明确业务键范围"])]
    run = submit_request(app, sid, "两来源记录互斥，实收可加，求小计和合计。")
    basis = json.loads(app.transport.sent[-1]["body"]["messages"][-1]["content"])
    check = basis["executions"][0]["key_check"]
    assert check["shared_keys"] == 1 and "K2" not in json.dumps(check)
    answer = request_answer(app, sid, run["request_id"])
    assert len(answer["products"]) == 2 and "共同键" in answer["body"]
    assert answer["delivery"] == "partial"


@pytest.mark.parametrize("both", [True, False])
def test_key_check_without_subtotals_in_review_of_separate_results(app, both):
    from data_kratos.runtime.api import submit_request

    sid, call = _keyed_sources(app, ("K2", "K4"))
    call["args"]["month_column"] = "absent"

    def separate(item):
        return tool("count_" + item["name"], "run_analysis", mode="method", method="aggregate.groups@1",
                    inputs=[item], args={"input": item["name"], "group_by": [],
                                         "aggregations": [{"name": "rows", "op": "SIZE"}]})

    app.transport.steps[:] = [
        lambda _: tool("parts", "run_analysis", **call),
        lambda _: separate(call["inputs"][0]),
        *([lambda _: separate(call["inputs"][1])] if both else []),
        lambda _: final("首表行数 [[p1]]" + ("，另一表 [[p3]]，业务键重叠" if both else "") + "。<!--claims:new-->"),
        lambda _: verdict("b1")]
    submit_request(app, sid, "分别核对原始记录行数，核实两份记录能否合计。")
    first = last_packet(app.transport.sent, "parts")
    assert first["status"] == "failed" and first["key_check"]["shared_keys"] == 1
    basis = json.loads(app.transport.sent[-1]["body"]["messages"][-1]["content"])
    assert "related_limits" not in basis  # neither observation uses both sources
    checks = [e for e in basis["executions"] if e.get("key_check")]
    if both:
        check, = checks
        assert check["execution_id"] == first["execution_id"] and check["status"] == "failed"
        assert check["key_check"] == first["key_check"] and not check["registered_evidence"]
    else:
        assert not checks


@pytest.mark.parametrize(("amounts", "choice", "parts"), [
    ([13, 29], "no", 2), ([13, "29.001"], "ask", 1), (["13.002", "29.001"], "ask", 0),
])
def test_switch_to_python_only_attaches_unresolved_scope_to_related_observation(app, amounts, choice, parts):
    from data_kratos.evidence.read_api import execution_receipt
    from data_kratos.runtime.api import submit_request
    from data_kratos.read.api import request_answer

    sid, call = _two_sources(app, amounts, disjoint=choice, additive="yes")
    code = """a = data('a')
emit_value('one', len(a), label='第一份行数')
b = data('b')
emit_value('both', len(a)+len(b), label='原始行数')"""
    one, two = f"p{parts + 1}", f"p{parts + 2}"
    app.transport.steps[:] = [
        lambda _: tool("parts", "run_analysis", **call),
        lambda _: tool("rows", "run_analysis", mode="python", inputs=call["inputs"], code=code),
        lambda _: final(handoff(f"首份行数 [[{one}]]，两份原始行数 [[{two}]]，无法去重。",
                                dict(kind="value", ref=one), dict(kind="value", ref=two))),
        lambda _: verdict("b1")]
    run = submit_request(app, sid, "实收可加，记录" + ("重叠" if choice == "no" else "可能重叠") + "，看首份行数和原始行数。")
    original = last_packet(app.transport.sent, "parts")
    assert len(original["results"]) == parts
    execution = execution_receipt(app.store, sid, original["execution_id"])
    assert [i["ref"] for i in execution["inputs"]] == call["args"]["sources"]
    if parts == 1:
        assert original["results"][0]["stats"]["amount"] == 13
        assert len(read_ref(app.store, sid, original["results"][0]["ref"])["depends"]) == 1
    packet = last_packet(app.transport.sent, "rows")
    single, both = [i for i in packet["results"] if i["kind"] == "value"]
    scope, = packet["related_limits"]
    assert scope["results"] == [both["ref"]] and single["ref"] != both["ref"]
    assert scope["conditions"]["disjoint"]["value"] == choice
    if parts < 2:
        assert "数字格式有歧义" in " ".join(scope["limits"])
    basis = json.loads(app.transport.sent[-1]["body"]["messages"][-1]["content"])
    assert basis["related_limits"] == [scope]
    answer = request_answer(app, sid, run["request_id"])
    assert "原始行数" in answer["body"] and answer["delivery"] == "full"
    assert len(app.transport.sent) == 4


def test_switched_period_result_does_not_resolve_the_original_scope(app):
    sid = open_session(app)
    inputs = []
    for name in ("a", "b"):
        ref = upload_source(app, sid, name+".csv", b"booked,settled,unit,amount\n2026-01,2026-02,CNY,13\n")["ref"]
        confirm_source_description(app, sid, ref, 0, {"grain": "交易", "columns": {
            "amount": {"meaning": "实收", "unit": "CNY"}}})
        inputs.append(dict(name=name, ref=ref))
    args = dict(sources=[i["ref"] for i in inputs], month_column="booked", amount_column="amount",
                unit_column="unit", additive_measure="实收", disjoint="unknown", additive="yes")
    call = dict(mode="method", method="total.sources@1", inputs=inputs)
    attempt = dict(session_id=sid, attempt_id="periods", request_id="test",
                   question="实收可加。结算月互斥，入账范围待定。", facts={})
    first = run_analysis(app, attempt, dict(call, args=args), "booked")
    second = run_analysis(app, attempt, dict(call, args=dict(args, month_column="settled", disjoint="yes")), "settled")
    assert second["results"][-1]["stats"]["period"] == "2026-02"
    left, = attempt["facts"]["source_limits"]
    assert left["execution_id"] == first["execution_id"] and left["month_column"] == "booked"


def test_prior_scope_for_python_with_registered_inputs_tracks_reads_not_all_bindings(app):
    sid, call = _two_sources(app, [13, 29], disjoint="unknown", additive="yes")
    attempt = dict(session_id=sid, attempt_id="readtables", request_id="test", question="实收可加，互斥性待定。", facts={})
    run_analysis(app, attempt, call, "parts")
    tables = [_converted(app, attempt, item, "decimal_point") for item in call["inputs"]]
    code = """a = data('a')
emit_value('early',len(a),label='首表行数')
emit_table('one',a)
b = data('b')
emit_chart('plot','one','bar','period','amount')
emit_value('both',len(a)+len(b),label='两表原始行数')"""
    packet = run_analysis(app, attempt, dict(mode="python", inputs=tables, code=code), "rows")
    assert packet["status"] == "completed" and len(packet["results"]) >= 4
    scope, = packet["related_limits"]
    assert scope["results"] == [next(r["ref"] for r in packet["results"] if r.get("value") == 2)]
    # A narrower observation cannot grant wider access to the bound tables.
    early = next(r for r in packet["results"] if r.get("value") == 1)
    assert set(read_ref(app.store, sid, early["ref"])["parents"]) == {t["ref"] for t in tables}


def test_review_links_only_previous_reads_to_python_observations():
    from data_kratos.publication.api import _review_index

    first, later = "result:first:table", "result:later:table"
    evidence = [dict(id=key, ref=ref, kind="table", parents=[], used_by=[block],
                     table_facts={"columns": {"value": {"zeros": 1}}})
                for key, ref, block in (("E1", first, "b1"), ("E2", later, "b2"))]
    evidence.extend([
        dict(id="E3", ref="result:python:table", kind="table", parents=[first, later],
             execution_basis={"read_before_emit": [first]}, used_by=["b3"]),
        dict(id="E4", ref="result:python:plot", kind="chart", parents=[first, later, "result:python:table"],
             data_ref="result:python:table", used_by=["b4"]),
        dict(id="E5", ref="result:python:both", kind="value", parents=[first, later],
             execution_basis={"read_before_emit": [first, later]}, used_by=["b5"])])
    blocks = [dict(id=f"b{i}", text="观察") for i in range(1, 6)]
    locations = _review_index(blocks, evidence)["incompatible"]
    assert locations["E1.zero1"]["blocks"] == ["b1", "b3", "b4", "b5"]
    assert locations["E2.zero1"]["blocks"] == ["b2", "b5"]


def test_veto_follows_real_chart_and_ratio_edges_not_python_reads_or_permissions(app):
    from data_kratos.publication.api import apply_verdict, parse_candidate, prepare_candidate, review_messages
    from data_kratos.runtime.api import revoke_source

    sid, call = _two_sources(app, [13, 29])
    attempt = dict(session_id=sid, attempt_id="links", request_id="rq", facts={"data_seen": True},
                   question="分别核实两个来源，第二份表另绘图，核首份订单数与比率。")
    tables = [_converted(app, attempt, i, "decimal_point") for i in call["inputs"]]
    code = """a = data('a')
emit_value('early', len(a))
b = data('b')
emit_value('late', len(a))
emit_value('second', len(b))
emit_ratio('ratio', 'late', 'second')
emit_value('child',len(b)+1,parents=['second'])
emit_chart('bad_plot', 'b', 'bar', 'period', 'amount')
emit_chart('good_plot', 'a', 'bar', 'period', 'amount')
emit_table('subset',a.head(1))
emit_value('size',len(a.head(1)),parents=['subset'])
emit_chart('subset_plot','subset','bar','period','amount')"""
    output = run_analysis(app, attempt, dict(mode="python", inputs=tables, code=code), "python")
    results = [x for x in output["results"] if x["kind"] != "stdout"]
    early, late, second, ratio, child, bad, good, subset, size, plot = results
    assert early["execution_basis"]["read_before_emit"] == [tables[0]["ref"]]
    assert late["execution_basis"]["read_before_emit"] == [t["ref"] for t in tables]
    body = "\n\n".join(f"结果 [[{r['product_ref']}]]" for r in results)
    attempt["facts"]["candidate"] = parse_candidate(body + "\n<!--claims:new-->")
    prepared = prepare_candidate(app.store, sid, attempt)
    basis = json.loads(review_messages(app.store, sid, prepared, attempt)[1]["content"])
    ids = {e["ref"]: e["id"] for e in basis["evidence"]}
    rulings = [dict(id=b["id"], action="keep") for b in basis["candidate"]]
    for veto in (second, late, subset):
        result = apply_verdict(prepared, dict(verdicts=rulings, missing=[],
                               reject_evidence=[ids[tables[1]["ref"]], ids[veto["ref"]]]))
        excluded = {tables[1]["ref"], veto["ref"], bad["ref"]}
        if veto is subset:
            excluded.update([size["ref"], plot["ref"]])
        else:
            excluded.add(ratio["ref"])
            if veto is second:
                excluded.add(child["ref"])
        assert set(result["rejected_refs"]) == excluded
        assert {ref for b in result["blocks"] for ref in b["refs"]} == {x["ref"] for x in results} - excluded
    revoke_source(app, sid, call["inputs"][1]["ref"])
    assert read_ref(app.store, sid, early["ref"])["status"] == "revoked"
    assert read_ref(app.store, sid, good["ref"])["status"] == "revoked"


@pytest.mark.parametrize("other", [dict(option_id="unknown"), dict(text="暂时无法核清是否重叠")])
def test_one_decision_does_not_settle_the_other_on_switch_or_retry(app, other):
    from data_kratos.runtime.api import answer_confirmation, submit_request
    from data_kratos.evidence.read_api import attempt_results
    from data_kratos.read.api import request_answer

    sid, call = _two_sources(app, [13, 29], disjoint="ask", additive="ask")
    app.transport.steps[:] = [lambda _: tool("parts", "run_analysis", **call)]
    wait = submit_request(app, sid, "两份分别有几行？若互斥，金额可否直接合计？")
    reply = [dict(id="disjoint", **other), dict(id="additive", option_id="yes")]
    code = """a = data('a')
emit_value('one', len(a), label='首份行数')
b = data('b')
emit_value('raw', len(a)+len(b), label='两份原始行数')"""
    retry = dict(call, args=dict(call["args"], additive="unknown",
                                disjoint="unknown" if "text" in other else "yes"))
    app.transport.steps[:] = [
        lambda _: tool("rows", "run_analysis", mode="python", inputs=call["inputs"], code=code),
        lambda _: tool("again", "run_analysis", **retry),
        lambda _: final(handoff("首份行数 [[p3]]，原始行数 [[p4]]，记录互斥未核实，未合计金额。",
                                dict(kind="value", ref="p3"), dict(kind="value", ref="p4"))),
        lambda _: verdict("b1")]
    answer_confirmation(app, sid, wait["card_id"], reply)
    rows = last_packet(app.transport.sent, "rows")
    single, both = [p for p in rows["results"] if p["kind"] == "value"]
    scope, = rows["related_limits"]
    assert scope["results"] == [both["ref"]] and single["ref"] != both["ref"]
    confirmed = {"value": "yes", "origin": wait["card_id"]}
    assert scope["conditions"]["additive"] == confirmed
    assert scope["conditions"]["disjoint"]["value"] == ("ask" if "text" in other else "unknown")
    again = last_packet(app.transport.sent, "again")
    assert again["conditions"]["additive"] == confirmed
    assert again["conditions"]["disjoint"]["value"] == "unknown"
    registered = attempt_results(app.store, sid, wait["attempt_id"])
    assert len(again["results"]) == 2 and len(registered) == 4 + len(rows["results"])
    basis = json.loads(app.transport.sent[-1]["body"]["messages"][-1]["content"])
    assert basis["related_limits"][0]["conditions"] == again["conditions"]
    assert request_answer(app, sid, wait["request_id"])["delivery"] == "full"


@pytest.mark.parametrize(("stage", "expected"), [("per_source", 0), ("grand_total", .01), ("free", None)])
def test_resume_exact_subtotals_or_return_free_reply_to_author(app, stage, expected):
    from data_kratos.runtime.api import answer_confirmation, submit_request
    from data_kratos.storage.api import read_card
    from data_kratos.read.api import request_answer
    from data_kratos.evidence.read_api import attempt_results

    sid, call = _two_sources(app, [".004", ".004"], disjoint="ask", additive="ask")
    if stage != "free":
        call["args"]["rounding"] = dict(places=2, rule="half_up", stage=stage)
    app.transport.steps[:] = [lambda _: tool("parts", "run_analysis", **call)]
    wait = submit_request(app, sid, "请分别列出两份实收，条件具备时再合计。")
    card = read_card(app.store, wait["card_id"])
    assert [q["id"] for q in card["questions"]] == ["disjoint", "additive"]
    assert all("2026-02" in q["question"] and "实收" in q["question"] for q in card["questions"])
    free = "先只看每个来源，合计以后再决定"
    reply = [dict(id="disjoint", option_id="yes"),
             dict(id="additive", text=free) if stage == "free" else dict(id="additive", option_id="yes")]
    app.transport.steps[:] = [
        lambda _: final("分项 [[p1]] [[p2]]。" + ("合计 [[p3]]。" if expected is not None else "") + "<!--claims:new-->"),
        lambda _: verdict("b1")]
    done = answer_confirmation(app, sid, card["card_id"], reply)
    sent = len(app.transport.sent)
    assert answer_confirmation(app, sid, card["card_id"], reply)["answer_id"] == done["answer_id"]
    assert len(app.transport.sent) == sent == 3
    results = attempt_results(app.store, sid, wait["attempt_id"])
    message = app.transport.sent[1]["body"]["messages"][-1]["content"]
    if expected is None:
        assert free in message and len(results) == 2
        return
    assert "p3" in message and len(results) == 3
    from data_kratos.storage.api import read_attempt
    candidate = read_attempt(app.store, wait["attempt_id"])["facts"]["candidate"]
    assert {r["ref"] for r in results} <= set(candidate["input_basis"]["refs"])
    answer = request_answer(app, sid, wait["request_id"])
    assert len(answer["products"]) == 3
    basis = json.loads(app.transport.sent[-1]["body"]["messages"][-1]["content"])
    total, = [e["stats"] for e in basis["evidence"] if "total_amount" in e.get("stats", {})]
    assert total["total_amount"] == expected and total["total_count"] == 2
    assert {d["origin"] for d in total["conditions"].values()} == {basis["confirmation"]["card_id"]}


@pytest.mark.parametrize("valid", [False, True])
def test_withdraw_total_only_for_invalid_premise_not_wrong_explanation(app, valid):
    from data_kratos.runtime.api import submit_request
    from data_kratos.read.api import request_answer, report_detail, report_export
    from data_kratos.runtime.api import save_report
    from test_v04_reports import command

    sid, call = _two_sources(app, [100, "35.26"], disjoint="yes", additive="yes")
    question = "两来源实收分别多少、合计多少？" + ("记录互斥，实收能直接相加。" if valid else "")

    def judge(body):
        basis = json.loads(body["messages"][-1]["content"])
        total, = [e for e in basis["evidence"] if "total_amount" in e.get("stats", {})]
        assert total["stats"]["conditions"]["disjoint"]["origin"] == "author"
        return final(json.dumps(dict(verdicts=[dict(id="b1", action="keep"), dict(id="b2", action="keep"),
            dict(id="b3", action="remove", reason="原表不能证明互斥")],
            missing=[] if valid else ["未确认两表互斥，缺合计"], reject_evidence=[] if valid else [total["id"]])))

    app.transport.steps[:] = [lambda _: tool("sum", "run_analysis", **call),
        lambda _: final(handoff("小计 [[p1]] [[p2]]。\n\n合计 135.26 元 [[p3]]。\n\n由表头可知两来源互斥。",
            *(dict(kind="summary", ref=f"p{i}") for i in (1, 2, 3)))), judge]
    run = submit_request(app, sid, question)
    answer = request_answer(app, sid, run["request_id"])
    assert len(answer["products"]) == (3 if valid else 2)
    assert ("135.26" in answer["body"]) == valid
    assert "由表头" not in answer["body"]
    if not valid:
        assert answer["delivery"] == "partial"
    report = save_report(app, command(app, sid, run["answer_id"]))["report_id"]
    assert len(report_detail(app, report)["content"]["product_views"]) == len(answer["products"])
    for fmt in ("html", "md"):
        text = report_export(app, report, fmt)["data"].decode()
        assert ("135.26" in text) == valid and "35.26 CNY" in text and "100 CNY" in text


def test_request_decision_after_subtotals_keeps_original_registered_operands(app):
    from data_kratos.runtime.api import answer_confirmation, submit_request
    from data_kratos.evidence.read_api import attempt_results

    sid, call = _two_sources(app, [13, 29], disjoint="unknown", additive="unknown")
    ask = {**call, "args": dict(call["args"], disjoint="ask", additive="ask")}
    app.transport.steps[:] = [
        lambda _: tool("parts", "run_analysis", **call),
        lambda _: tool("ask", "run_analysis", **ask),
        lambda _: final("分项 [[p1]] [[p2]]。合计 [[p3]]。<!--claims:new-->"),
        lambda _: verdict("b1")]
    wait = submit_request(app, sid, "分别给出实收小计和合计。")
    assert wait["state"] == "awaiting_confirmation"
    done = answer_confirmation(app, sid, wait["card_id"], [dict(id=key, option_id="yes")
                                                           for key in ("disjoint", "additive")])
    assert done["state"] == "committed"
    first = last_packet(app.transport.sent, "parts")
    asked = last_packet(app.transport.sent, "ask")
    assert asked["reused"] and asked["execution_id"] == first["execution_id"]
    for packet in (first, asked):
        assert [item["cite"] for item in packet["results"]] == ["[[p1]]", "[[p2]]"]
    assert '"cite":"[[p3]]"' in app.transport.sent[2]["body"]["messages"][-1]["content"]
    results = attempt_results(app.store, sid, done["attempt_id"])
    assert len(results) == 3
    total, = [r for r in results if "total_amount" in r["meta"]["stats"]]
    assert total["meta"]["stats"]["total_amount"] == 42
    assert set(total["parents"]) == {r["ref"] for r in first["results"]}


@pytest.mark.parametrize("change", ["metric", "unit", "grain", "unrelated"])
def test_pending_total_rechecks_only_the_definitions_it_used(app, change):
    from data_kratos.evidence.read_api import attempt_results
    from data_kratos.runtime.api import answer_confirmation, submit_request

    sid = open_session(app)
    inputs = []
    for name, amount in (("a", 12), ("b", 44)):
        data = f"period,unit,amount,memo\n2026-02,CNY,{amount},x\n"
        ref = upload_source(app, sid, name + ".csv", data.encode())["ref"]
        form = {"grain": "订单", "columns": {"amount": {"meaning": "实收", "unit": "CNY"}}}
        confirm_source_description(app, sid, ref, 0, form)
        inputs.append(dict(name=name, ref=ref))
    args = dict(sources=[i["ref"] for i in inputs], amount_column="amount", unit_column="unit",
                month_column="period", additive_measure="实收", disjoint="ask", additive="yes")
    call = dict(mode="method", method="total.sources@1", inputs=inputs, args=args)
    app.transport.steps[:] = [lambda _: tool("parts", "run_analysis", **call)]
    wait = submit_request(app, sid, "用当前说明核对实收，有必要先问我。")
    ref = call["args"]["sources"][1]
    if change == "metric":
        form["columns"]["amount"]["meaning"] = "客单价"
    elif change == "unit":
        form["columns"]["amount"]["unit"] = "USD"
    elif change == "grain":
        form["grain"] = "客户"
    else:
        form["columns"]["memo"] = {"meaning": "备注"}
    confirm_source_description(app, sid, ref, 1, form)
    reply = [dict(id="disjoint", option_id="yes")]
    ok = change == "unrelated"
    app.transport.steps[:] = [lambda _: final("小计 [[p1]] [[p2]]。" + ("总计 [[p3]]。" if ok else "")
                                               + "<!--claims:new-->"), lambda _: verdict("b1")]
    done = answer_confirmation(app, sid, wait["card_id"], reply)
    assert done["state"] == "committed"
    assert answer_confirmation(app, sid, wait["card_id"], reply)["answer_id"] == done["answer_id"]
    results = attempt_results(app.store, sid, wait["attempt_id"])
    assert len(results) == (3 if ok else 2)
    if ok:
        assert results[-1]["meta"]["stats"]["total_amount"] == 56
    else:
        msg = app.transport.sent[1]["body"]["messages"][-1]["content"]
        assert "未续算" in msg and ref in msg
        material = json.loads(app.transport.sent[-1]["body"]["messages"][-1]["content"])
        assert ref in material["confirmation"]["changed_definitions"]


@pytest.mark.parametrize("both", [False, True])
def test_review_recovers_prior_bound_question_once_without_promoting_it_to_the_new_definition(app, both):
    from data_kratos.runtime.api import answer_confirmation, submit_request

    sid, call = _two_sources(app, [12, 44], disjoint="ask", additive="yes")
    first, second = call["args"]["sources"]
    app.transport.steps[:] = [lambda _: tool("parts", "run_analysis", **call)]
    wait = submit_request(app, sid, "按说明汇总实收，实收可加。")
    confirm_source_description(app, sid, second, 1, {
        "grain": "订单", "columns": {"amount": {"meaning": "客单价", "unit": "CNY"}}})
    revised = {**call, "args": dict(call["args"], disjoint="yes")}
    app.transport.steps[:] = [
        lambda _: tool("check", "run_analysis", **revised),
        lambda _: tool("ask", "ask_user", subjects=[second], questions=[
            dict(id="meaning", kind="text", question="第二份金额按哪个定义？", impact="影响可加性", options=[])])]
    again = answer_confirmation(app, sid, wait["card_id"], [dict(id="disjoint", option_id="yes")])
    assert again["state"] == "awaiting_confirmation"
    reply = "第二份按新说明，只列第一份实收。"
    body = "第一份实收 12 CNY [[p3]]。" + ("第二份口径不同 [[p4]]。" if both else "")
    app.transport.steps[:] = [lambda _: final(body + "<!--claims:new-->"), lambda _: verdict("b1")]
    answer_confirmation(app, sid, again["card_id"], [dict(id="meaning", text=reply)])
    material = json.loads(app.transport.sent[-1]["body"]["messages"][-1]["content"])
    assert material["confirmation"]["reply"][0]["text"] == reply
    if not both:
        assert "earlier_confirmations" not in material
        return
    previous, = material["earlier_confirmations"]
    assert previous["card_id"] == wait["card_id"]
    assert previous["reply"][0]["choice"] == "各来源记录互不重叠"
    assert previous["calculation"]["sources"] == {first: 1, second: 1}
    execution = last_packet(app.transport.sent, "check")
    assert previous["executions"] == [execution["execution_id"]]
    from data_kratos.evidence.read_api import execution_receipt
    receipt = execution_receipt(app.store, sid, execution["execution_id"])["receipt"]
    assert receipt["sample"]["conditions"]["disjoint"]["origin"] == "author"
    assert [item["stats"]["definition"] for item in execution["results"]] == ["实收", "客单价"]
    assert all("total_amount" not in entry.get("stats", {}) for entry in material["evidence"])


@pytest.mark.parametrize("path", ["fixed", "stale", "renew"])
def test_changed_source_cannot_inherit_confirmation_of_disjoint_orders(app, path):
    from data_kratos.evidence.read_api import attempt_results
    from data_kratos.runtime.api import answer_confirmation, replace_source_version, submit_request
    from data_kratos.read.api import request_answer

    sid, call = _two_sources(app, [100, "35.25"], disjoint="ask", additive="yes")
    if path == "fixed":
        call["args"]["fixed_subjects"] = list(call["args"]["sources"])
    app.transport.steps[:] = [lambda _: tool("original", "run_analysis", **call)]
    wait = submit_request(app, sid, "实收可加，确认互斥后再汇总。" + ("固定原版。" if path == "fixed" else "按当前版。"))
    new = replace_source_version(app, sid, "b", "b.csv", b"period,unit,amount\n2026-02,CNY,35.26\n", 1)
    confirm_source_description(app, sid, new["ref"], 0, {"grain": "订单", "columns": {
        "amount": {"meaning": "实收", "unit": "CNY"}}})
    reply = [dict(id="disjoint", option_id="yes")]
    if path != "fixed":
        call["args"]["disjoint"] = "yes" if path == "stale" else "ask"
        call["args"]["sources"][1] = new["ref"]
        call["inputs"][1]["ref"] = new["ref"]
        call["inputs"][0]["source_units"] = {"amount": "CNY"}
        app.transport.steps[:] = [lambda _: tool("new", "run_analysis", **call)]
    app.transport.steps.extend([
        lambda _: final("小计 [[p1]] [[p2]]。" + ("合计 [[p3]]。" if path != "stale" else "") + "<!--claims:new-->"),
        lambda _: verdict("b1")])
    done = answer_confirmation(app, sid, wait["card_id"], reply, adopt_current=True)
    assert (done["attempt_id"] == wait["attempt_id"]) == (path == "fixed")
    if path == "renew":
        assert done["state"] == "awaiting_confirmation" and done["card_id"] != wait["card_id"]
        done = answer_confirmation(app, sid, done["card_id"], reply)
    assert done["state"] == "committed"
    results = attempt_results(app.store, sid, done["attempt_id"])
    assert len(results) == (2 if path == "stale" else 3)
    stats = [r["meta"]["stats"] for r in results]
    if path != "fixed":
        old_parts = attempt_results(app.store, sid, wait["attempt_id"])
        old_a = next(r["ref"] for r in old_parts if r["meta"]["stats"]["amount"] == 100)
        renewed = {r["meta"]["stats"]["amount"]: r["parents"] for r in results if "amount" in r["meta"]["stats"]}
        assert renewed == {100: [old_a], 35.26: []}
    assert sorted(r["amount"] for r in stats if "amount" in r) == [35.25 if path == "fixed" else 35.26, 100]
    if path != "stale":
        assert next(r["total_amount"] for r in stats if "total_amount" in r) == (135.25 if path == "fixed" else 135.26)
    assert len(request_answer(app, sid, wait["request_id"])["products"]) == len(results)


@pytest.mark.parametrize("bound", [True, False])
@pytest.mark.parametrize("choice", ["yes", "no", "unknown"])
@pytest.mark.parametrize("flag", [True, False])
def test_source_totals_use_the_selected_reply_only_for_the_same_sources(app, bound, choice, flag):
    from data_kratos.evidence.read_api import execution_receipt
    from data_kratos.runtime.api import answer_confirmation, submit_request

    sid, call = _two_sources(app, [13, 29], confirmed_additive=flag)
    args, inputs = call["args"], call["inputs"]
    refs = args["sources"]
    if bound:
        args.update(disjoint="ask", additive="yes")
        app.transport.steps[:] = [lambda _: tool("sum", "run_analysis", mode="method", method="total.sources@1",
                                                  args=args, inputs=inputs)]
    else:
        # A generic card with identical ids does not confer a calculation decision.
        question = dict(id="disjoint", question="A 表是否一行一笔？", impact="核对 A 表粒度",
                        options=[dict(id=i, label=i) for i in ("yes", "no", "unknown")])
        app.transport.steps[:] = [lambda _: tool("ask", "ask_user", subjects=refs[:1], questions=[question])]
    wait = submit_request(app, sid, "给两个来源各自的金额，实收可加，记录不重叠时再汇总。")
    assert wait["state"] == "awaiting_confirmation", wait
    total = bound and choice == "yes"
    app.transport.steps[:] = [] if bound else [
        lambda _: tool("sum", "run_analysis", mode="method", method="total.sources@1", args=args, inputs=inputs)]
    if bound and not total:
        app.transport.steps.append(lambda _: tool("contrary", "run_analysis", mode="method",
            method="total.sources@1", inputs=inputs, args=dict(args, disjoint="yes")))
    app.transport.steps.extend([lambda _: final("分源小计见 [[p1]] [[p2]]。" + ("合计 [[p3]]。" if total else "")
                                               + "<!--claims:new-->"), lambda _: verdict("b1")])
    reply = [dict(id="disjoint", option_id=choice)]
    done = answer_confirmation(app, sid, wait["card_id"], reply)
    assert done["attempt_id"] == wait["attempt_id"]
    from data_kratos.evidence.read_api import attempt_results
    from data_kratos.read.api import request_answer
    results = attempt_results(app.store, sid, wait["attempt_id"])
    assert len(results) == (3 if total else 4 if bound else 2), done
    answer = request_answer(app, sid, wait["request_id"])
    assert len(answer["products"]) == (3 if total else 2)
    packet = last_packet(app.transport.sent, "sum")
    sample = execution_receipt(app.store, sid, packet["execution_id"])["receipt"]["sample"]
    assert [row["amount"] for row in sample["sources"]] == [13, 29]
    assert sample["total"] is None
    if total:
        aggregate, = [r for r in results if r["execution_id"] != packet["execution_id"]]
        receipt = execution_receipt(app.store, sid, aggregate["execution_id"])["receipt"]
        assert receipt["subtotal_refs"] == [p["ref"] for p in packet["results"]]
        assert set(aggregate["parents"]) == set(receipt["subtotal_refs"])
        sample = receipt["sample"]
        assert sample["total"]["total_amount"] == 42
        assert sample["conditions"]["disjoint"]["origin"] == wait["card_id"]
        assert sample["independence_evidence"]["confirmations"][0]["reply"]["answers"] == reply
    elif bound:
        from data_kratos.storage.api import read_attempt
        facts = read_attempt(app.store, wait["attempt_id"])["facts"]
        assert facts["total_cards"][wait["card_id"]]["execution_id"] == packet["execution_id"]
        again = last_packet(app.transport.sent, "contrary")
        assert len(again["results"]) == 2 and again["status"] == "partial"
        recorded = execution_receipt(app.store, sid, again["execution_id"])["receipt"]["sample"]
        assert recorded["conditions"]["disjoint"] == {"value": choice, "origin": wait["card_id"]}
    else:
        assert not sample["independence_evidence"]["confirmations"]


def test_equal_subtotals_and_grand_total_survive_reference_only_answer_and_report(app):
    from data_kratos.app import create_app
    from data_kratos.evidence.read_api import execution_receipt
    from data_kratos.read.api import report_detail, report_export, request_answer
    from data_kratos.runtime.api import save_report, submit_request
    from test_v04_reports import command

    sid = open_session(app)
    inputs = []
    for name, amounts in (("north", ["15.51","13.02"]), ("east", ["12.33","16.20"])):
        raw = "month,unit,paid\n" + "".join(f"2026-04,CNY,{v}\n" for v in amounts)
        ref = upload_source(app, sid, name + ".csv", raw.encode())["ref"]
        confirm_source_description(app, sid, ref, 0, {"grain":"一行一笔订单",
            "columns":{"paid":{"meaning":"实收", "unit":"CNY"}}})
        inputs.append(dict(name=name, ref=ref, source_units={"paid":"CNY"}))
    refs = [item["ref"] for item in inputs]
    args = dict(sources=refs, month_column="month", unit_column="unit", amount_column="paid",
                disjoint="yes", additive="yes", additive_measure="实收")
    app.transport.steps[:] = [
        lambda _:tool("sum", "run_analysis", mode="method", method="total.sources@1", inputs=inputs, args=args),
        lambda _:final(handoff("各店与两店合计见下。[[p1]] [[p2]] [[p3]]",
            *(dict(kind="summary", ref=f"p{i}") for i in (1,2,3)))), lambda _:verdict("b1")]
    run = submit_request(app, sid, "两店订单互不重叠，实收和笔数可直接相加。给各店与两店合计。")
    packet = last_packet(app.transport.sent, "sum")
    receipt = execution_receipt(app.store, sid, packet["execution_id"])
    assert packet["status"] == "completed"
    assert all("unit_basis" not in i and i["description_revision"] == 1 for i in receipt["inputs"])
    original = request_answer(app, sid, run["request_id"])
    products = original["product_views"]
    assert len(products) == 3 and set(products[2]["parents"]) == {p["ref"] for p in products[:2]}
    title = {p["meta"]["title"]:p["meta"]["summary_text"] for p in products}
    for ref in refs:
        assert "28.53 CNY · 记录数 2" in title[f"{ref} 小计"]
    assert "57.06 CNY · 记录数 4" in title["各来源总计"]
    rid = save_report(app, command(app, sid, run["answer_id"]))["report_id"]
    cold = create_app(app.store.root, app.config_dir)
    frozen = report_detail(cold, rid)["content"]["product_views"]
    assert [p["ref"] for p in frozen] == [p["ref"] for p in products]
    assert all("stats" not in p["meta"] for p in frozen)
    for fmt in ("html","md"):
        text = report_export(cold, rid, fmt)["data"].decode()
        assert text.count("28.53 CNY") == 2 and text.count("57.06 CNY") == 1
        assert "记录数 4" in text and "2026-04" in text


def test_source_summary_distinguishes_known_zero_from_unknown():
    from data_kratos.contracts.observations import source_total_text

    part = dict(definition="成交额", currency="CNY", rows=2, valid_amounts=1, amount=0)
    assert source_total_text(part) == "成交额列合计（已知小计） 0 CNY · 记录数 2"
    assert source_total_text(dict(part, amount=None, valid_amounts=0)) == "成交额列合计 未知 · 记录数 2"


@pytest.mark.parametrize("multiple", [False, True])
def test_unit_conflict_needs_a_selected_answer_for_this_source_and_version(app, multiple):
    from data_kratos.evidence.read_api import execution_receipt
    from data_kratos.runtime.api import answer_confirmation, submit_request, replace_source_version

    sid = open_session(app)
    ref = upload_source(app, sid, "a.csv", b"paid\n20\n25\n")["ref"]
    other = upload_source(app, sid, "b.csv", b"paid\n45\n")["ref"]
    confirm_source_description(app, sid, ref, 0, {"grain":"订单", "columns":{"paid":{"unit":"分"}}})
    args = dict(mode="method", method="aggregate.groups@1", args=dict(input="s", group_by=[],
                aggregations=[dict(op="SUM", column="paid", name="sales")]))
    def bind(ref, unit):
        return dict(**args, inputs=[dict(name="s", ref=ref, source_units={"paid":unit})])

    ask = dict(id="u", question="本次按哪个原单位核算？", impact="影响金额",
               options=[dict(id="y", label="元"), dict(id="d", label="USD")])
    selection = dict(option_id="y")
    if multiple:
        ask["kind"] = "multi"
        selection = dict(option_ids=["y"], text="本问按所选单位算")
    def clarify(_):
        assert "冲突" in str(last_packet(app.transport.sent, "conflict"))
        return tool("card", "ask_user", subjects=[ref], questions=[ask])
    app.transport.steps[:] = [lambda _:tool("conflict", "run_analysis", **bind(ref, "元")), clarify]
    wait = submit_request(app, sid, "以元为原单位，计算合计。")
    app.transport.steps[:] = [lambda _:tool("sum", "run_analysis", **bind(ref, "元")),
        lambda _:final(handoff("[[p1:calc1]]",dict(kind="table",ref="p1"))), lambda _:verdict("b1")]
    done = answer_confirmation(app, sid, wait["card_id"], [dict(id="u", **selection)])
    packet = last_packet(app.transport.sent, "sum")
    original, = execution_receipt(app.store, sid, packet["execution_id"])["inputs"]
    assert original["description"]["columns"]["paid"]["unit"] == "分"
    assert packet["results"][0]["column_units"] == {"sales":"元"}
    card, = original["unit_basis"]["confirmations"]
    assert card["card_id"] == wait["card_id"] and card["reply"]["answers"] == [dict(id="u", **selection)]
    attempt = dict(session_id=sid, request_id=done["request_id"], attempt_id=done["attempt_id"],
                   question="求合计", facts={"resume":{"card_id":wait["card_id"]}})
    replace_source_version(app, sid, "a", "a.csv", b"paid\n17\n", 1)
    for source, unit in ((ref, "USD"), (other, "元"), ("source:a:v2", "元")):
        with pytest.raises(Invalid, match="原单位"):
            run_analysis(app, attempt, bind(source, unit), "wrong")


def test_same_source_step_recovery_and_join_require_complete_matching_keys(app, monkeypatch):
    from data_kratos.evidence import write_api
    from data_kratos.runtime._tools import inspect

    sid = open_session(app)
    inputs = []
    for name, unit in (("first", "EUR"), ("second", "EUR"), ("third", "USD")):
        raw = f"period,unit,revenue\n2026-02,{unit},4\n2026-02,{unit},7\n".encode()
        source = upload_source(app, sid, f"{name}.csv", raw)
        inputs.append(dict(name=name, ref=source["ref"]))
        confirm_source_description(app, sid, source["ref"], 0,
                                   dict(grain="收款", columns={"revenue": dict(meaning="实收", unit=unit)}))
    attempt = dict(session_id=sid, attempt_id="attempt", request_id="request", facts={}, attachments=inputs)
    spec = independent(inputs)
    for op, source in zip(spec["args"]["operations"], inputs):
        def options(limit):
            page, _ = inspect(app, attempt, dict(kind="source", ref=source["ref"], limit=limit))
            return [o["call"] for o in page.get("method_options", []) if any(
                m.get("column") == "revenue" and m["op"] == "SUM" for m in o["call"]["args"].get("aggregations", []))]
        assert not options(1)
        call, = options(2)
        assert call["inputs"][0]["ref"] == source["ref"]
        op["args"] = call["args"]
    mismatch = run_analysis(app, attempt, spec, "mismatch")
    assert "method_options" not in mismatch and "键值不一" in mismatch["continuation"]
    spec["inputs"] = inputs[:2]
    spec["args"]["operations"].pop()
    original = write_api.register_execution_result
    writes = []

    def lose_first_ack(store, execution, members, **kwargs):
        writes.append(execution["execution_id"])
        result = original(store, execution, members, **kwargs)
        if len(writes) == 1:
            raise OSError("response interrupted")
        return result

    monkeypatch.setattr(write_api, "register_execution_result", lose_first_ack)
    spec["args"]["mode"] = spec["args"].pop("operation")
    reused = run_analysis(app, attempt, spec, "reuse")
    assert all(step["reused"] for step in reused["executions"]) and writes == []
    assert [s["execution_id"] for s in reused["executions"]] == [s["execution_id"] for s in mismatch["executions"][:2]]
    # Both fault injections require a real write even after a successful preparation.
    spec["recompute"] = True
    finished = run_analysis(app, attempt, spec, "recover")
    assert finished["normalized"]["args.mode"] == "args.operation" and "operation" not in spec["args"]
    assert finished["status"] == "completed" and len(writes) == 2
    assert finished["executions"][0]["reconciled"]["error"] == "OSError"
    assert [step["execution_id"] for step in finished["executions"]] == writes
    joined = run_analysis(app, attempt, finished["method_options"][0]["call"], "join")
    assert joined["next_input"]["ref"] == table(joined)["ref"]
    assert table(joined)["preview"] == [["2026-02", "EUR", 2, 11, 2, 11]]
    assert len(writes) == 3

    def fail_before_first_commit(store, execution, members, **kwargs):
        writes.append(execution["execution_id"])
        if len(writes) == 4:
            raise OSError("no acknowledgement")
        return original(store, execution, members, **kwargs)

    monkeypatch.setattr(write_api, "register_execution_result", fail_before_first_commit)
    partial = run_analysis(app, attempt, spec, "unknown")
    assert partial["status"] == "partial" and len(writes) == 5
    assert partial["failed"][0]["registration_unknown"] and "method_options" not in partial
    assert {r["input"] for r in partial["results"]} == {"second"}
    assert [s["execution_id"] for s in partial["executions"]] == writes[-1:]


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
