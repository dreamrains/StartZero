"""V02-17 复审的正常入口、实际审核包与正式读回对照。"""

from contextlib import closing
import json
import sqlite3
import threading
from pathlib import Path
from time import monotonic, sleep

import pandas as pd
import pytest
from conftest import final, handoff, last_packet, tool, verdict

from data_kratos.analysis._transform import transform
from data_kratos.app import create_app
from data_kratos.clients.web import Web
from data_kratos.evidence.read_api import _transform_filters_and_lineage, execution_coverage, read_ref
from data_kratos.publication import api as publication
from data_kratos.publication.api import align_handoff, parse_candidate
from data_kratos.read.api import request_answer
from data_kratos.runtime import _loop, api as runtime
from data_kratos.storage.api import get_artifact, list_model_calls, read_execution, read_result


def call(app, session, target, method="GET", params=None, data=b""):
    return Web(app).handle(method, f"/api/sessions/{session}/{target}", params or {}, data)[:2]


def upload(app, session, name, data):
    status, payload = call(app, session, "sources", "POST", {"filename": [name]}, data)
    assert status == 200, payload
    return payload


def compute(call_id, source, code, name="t"):
    return lambda body: tool(call_id, "run_analysis", mode="python", code=code,
                             inputs=[{"name": name, "ref": source}])


def review(body):
    assert not body.get("tools")
    return json.loads(body["messages"][-1]["content"])


@pytest.mark.parametrize("case", [
    "legal_filter", "equal_total", "missing", "limited_groups", "sampled_groups", "ranked_groups", "invalid_members",
])
def test_single_source_coverage_uses_registered_method_receipt(app, data_dir, config_dir, case):
    session = runtime.open_session(app)
    raw = b"id,region,state,amount\n1,A,done,0\n2,A,done,5\n3,B,open,10\n4,B,done,20\n5,C,open,4\n6,B,,9\n"
    if case == "sampled_groups":
        raw = ("region\n" + "".join(f"g{index:02d}\ng{index:02d}\n" for index in range(64))).encode()
    elif case == "ranked_groups":
        raw = b"region\nC\nC\nB\nB\nD\nD\nD\nD\nA\n"
    source = upload(app, session, "coverage.csv", raw)["ref"]
    cutoff = {"column": "state", "operator": "eq", "value": "done"}
    order_by = [{"column": "records", "direction": "desc", "nulls": "last"},
                {"column": "region", "direction": "asc", "nulls": "last"}]
    direct = case in ("limited_groups", "sampled_groups", "ranked_groups", "invalid_members")
    complete = (direct and case != "invalid_members") or case == "legal_filter"

    def group(input_ref):
        params = {"input": "t", "group_by": ["region"], "aggregations": [{"name": "records", "op": "SIZE"}]}
        if case == "limited_groups":
            params["limit"] = 1
        elif case == "ranked_groups":
            params.update(limit=2, order_by=order_by)
        return tool("group", "run_analysis", mode="method", method="aggregate.groups@1",
                    inputs=[{"name": "t", "ref": input_ref}], args=params)

    def table_for(call_id):
        return next(item for item in last_packet(app.transport.sent, call_id)["results"] if item["kind"] == "table")

    def replace_member(_):
        execution_id = last_packet(app.transport.sent, "group")["execution_id"]
        with closing(sqlite3.connect(data_dir / "kratos.db")) as conn, conn:
            payload, = conn.execute("SELECT receipt FROM executions WHERE execution_id=?", (execution_id,)).fetchone()
            receipt = json.loads(payload)
            first, second, *_ = receipt["effects"]["groups"]
            second["input_rows"][0] = first["input_rows"][0]
            conn.execute("UPDATE executions SET receipt=? WHERE execution_id=?", (json.dumps(receipt), execution_id))

    if case == "invalid_members":
        app.hooks["before_review"] = replace_member

    steps = []
    if case == "legal_filter":
        steps.append(lambda _: tool("parent", "run_analysis", mode="method", method="transform.table@1",
                                    inputs=[{"name": "t", "ref": source}],
                                    args={"input": "t", "steps": [{"op": "filter", "where": cutoff}]}))
    elif case in ("equal_total", "missing"):
        steps.append(lambda _: tool("original", "inspect", kind="source", ref=source, limit=10))
        positions = "[1,1,2,3,4,5]" if case == "equal_total" else "[1,2,3,4,5]"
        steps.append(compute("parent", source, f"emit_table('working', data('t').iloc[{positions}])"))
    steps.append(lambda _: group(source if direct else table_for("parent")["ref"]))

    def author(_):
        table = table_for("group")["product_ref"]
        statement = {"legal_filter": "只统计已完成记录。", "limited_groups": "仅列出要求的一组。",
                     "equal_total": "源表每条记录恰好计入一次。", "missing": "包括所有记录。",
                     "sampled_groups": "登记表包含全部地区。", "ranked_groups": "按记录数列出前两组。",
                     "invalid_members": "源表每条记录恰好计入一次。"}[case]
        return final(handoff(f"{statement} 登记表 [[{table}]]。", {"kind": "table", "ref": table}))

    def audited(packet):
        basis = review(packet)
        assert basis["sources"][0]["ref"] == source
        executions = {row["method"] or row["mode"]: row for row in basis["executions"]}
        output = table_for("group")["ref"]
        if case == "invalid_members":
            assert "coverage" not in executions["aggregate.groups@1"], "不能仅凭相等的成员数量认定覆盖"
            evidence = next(item["id"] for item in basis["evidence"] if item["ref"] == output)
            return verdict("b1", action="limit", text=f"登记表 [{evidence}]。",
                           missing=["逐条覆盖未获证。"])
        coverage = executions["aggregate.groups@1"]["coverage"]
        expected = {
            "legal_filter": (3, 2, 2, 3), "equal_total": (6, 3, 3, 6), "missing": (5, 3, 3, 5),
            "limited_groups": (6, 3, 1, 2), "sampled_groups": (128, 64, 64, 128), "ranked_groups": (9, 4, 2, 6),
        }[case]
        counted, groups, returned_groups, returned_rows = expected
        selection = {"limited_groups": {"group_limit": 1}, "ranked_groups": {"group_limit": 2, "order_by": order_by}}
        assert coverage == {
            "input_ref": source if direct else table_for("parent")["ref"],
            "result_ref": output, "input_rows": counted, "grouped_input_rows": counted,
            "total_groups": groups, "output_groups": returned_groups, "input_rows_in_output_groups": returned_rows,
            **selection.get(case, {}),
        }
        if case == "legal_filter":
            assert executions["transform.table@1"]["coverage"] == {
                "input_ref": source, "result_ref": table_for("parent")["ref"], "input_rows": 6, "output_rows": 3,
                "result_column_lineage": {name: name for name in ("id", "region", "state", "amount")},
                "excluded_rows": 3, "filters": [{"where": cutoff, "input_rows": 6, "output_rows": 3,
                                                "column_lineage": {"state": "state"},
                                                "unknown_condition_rows": 1}],
            }
        if case == "sampled_groups":
            table = next(item for item in basis["evidence"] if item["ref"] == output)
            assert table["row_count"] == 64 and table["omitted"] == 34
            assert table["rows"] == [{"region": f"g{index:02d}", "records": 2} for index in range(30)]
        if complete:
            return verdict("b1")
        assert "coverage" not in executions["python"]
        original = next(item for item in basis["evidence"] if item["kind"] == "preview")
        parent = next(item for item in basis["evidence"] if item["ref"] == coverage["input_ref"])
        original_ids = {item["id"] for item in original["rows"]}
        parent_ids = [item["id"] for item in parent["rows"]]
        assert original_ids - set(parent_ids) == {1}
        assert len(parent_ids) - len(set(parent_ids)) == (1 if case == "equal_total" else 0)
        evidence = next(item["id"] for item in basis["evidence"] if item["ref"] == output)
        gap = "漏一条且重一条。" if case == "equal_total" else "少计一条，原因未证。"
        return verdict("b1", action="limit", text=f"登记表 [{evidence}]。", missing=[gap])

    app.transport.steps[:] = [*steps, author, audited]
    question = {"legal_filter": "按地区统计已完成记录。", "limited_groups": "按地区统计，仅返回第一组。",
                "equal_total": "逐地区统计，每条源记录必须恰好一次。", "missing": "逐地区统计所有记录。",
                "sampled_groups": "逐地区统计所有地区并交付正式表，可下载 CSV。",
                "ranked_groups": "按记录数降序返回前两组，并列按地区升序。",
                "invalid_members": "逐地区统计全量，每条源记录恰好一次。"}[case]
    run = runtime.submit_request(app, session, question)
    answer = request_answer(app, session, run["request_id"])
    assert [item["purpose"] for item in list_model_calls(app.store, session, request_id=run["request_id"])] == (
        ["analysis"] * (len(steps) + 1) + ["review"])
    assert answer["review"]["state"] == "passed"
    assert answer["delivery"] == ("full" if complete else "partial")
    if complete:
        assert answer["notes"] == []
    elif case == "equal_total":
        assert answer["notes"] == ["未完成项：\n- 漏一条且重一条。"]
    elif case == "missing":
        assert answer["notes"] == ["未完成项：\n- 少计一条，原因未证。"]

    route = f"results/{table_for('group')['ref']}/files/csv"
    params = {"answer_id": [answer["answer_id"]]}
    status, data = call(app, session, route, params=params)
    assert status == 200 and b"region,records" in data
    if case == "sampled_groups":
        assert data.decode("utf-8-sig").splitlines() == ["region,records", *(f"g{index:02d},2" for index in range(64))]
    if case == "ranked_groups":
        assert data.decode("utf-8-sig").splitlines() == ["region,records", "D,4", "B,2"]
    restarted = create_app(data_dir, config_dir)
    assert request_answer(restarted, session, run["request_id"]) == answer
    assert call(restarted, session, route, params=params) == (200, data)
    runtime.revoke_source(restarted, session, source)
    assert call(restarted, session, route, params=params) == (200, data)
    assert len(list_model_calls(restarted.store, session, request_id=run["request_id"])) == len(steps) + 2


@pytest.mark.parametrize("parents", [0, 1, 2])
def test_review_distinguishes_same_values_filtered_on_different_input_columns(app, data_dir, config_dir, parents):
    raw = (b"region,payment_status,review_status,amount,fee\n"
           b"A,done,open,8,2\nA,open,done,8,14\nB,done,open,11,9\nB,open,done,11,13\n")
    question = "按 payment_status 等于 done 筛选，给地区和金额表、正式 CSV，并说明原表记录数。"
    predicate = {"column": "chosen_status", "operator": "eq", "value": "done"}
    gap = "按支付状态筛选的表和 CSV 未交付，实际使用了审核状态。"
    packets = []
    coverages = []

    def run_case(column, positions):
        accepted = column == "payment_status"
        session = runtime.open_session(app)
        source = upload(app, session, "status.csv", raw)["ref"]

        def judged(body):
            basis = review(body)
            coverage_by_result = {entry["coverage"]["result_ref"]: entry["coverage"]
                                  for entry in basis["executions"] if "coverage" in entry}
            coverages.append(coverage_by_result)
            coverage = coverage_by_result[table()["ref"]]
            assert basis["sources"][0]["ref"] == source and basis["sources"][0]["row_count"] == 4
            evidence_table = next(item for item in basis["evidence"] if item["ref"] == coverage["result_ref"])
            assert evidence_table["rows"] == [{"region": "A", "amount": 8}, {"region": "B", "amount": 11}]
            assert basis["question"] == question
            normalized = json.dumps(basis, ensure_ascii=False, sort_keys=True)
            for index, entry in enumerate(basis["executions"]):
                normalized = normalized.replace(entry["execution_id"], f"execution-{index}")
            packets.append(normalized)
            if accepted:
                return file_review(basis)
            decisions = [{"id": part["id"], "action": "keep" if part["id"] == "b2" else "remove",
                          "reason": "原表确有四行" if part["id"] == "b2" else gap} for part in basis["candidate"]]
            return final(json.dumps({"verdicts": decisions, "missing": [gap],
                                     "reject_evidence": [evidence_table["id"]]}))

        def table():
            return last_packet(app.transport.sent, "filtered")["results"][0]

        def author(_):
            [export] = last_packet(app.transport.sent, "csv")["results"]
            return final(handoff(f"支付状态为 done 的地区与金额见 [[{table()['product_ref']}]]。\n\n原表共 4 条记录。",
                                 {"kind": "table", "ref": table()["product_ref"], "block": "b1", "label": "支付完成表"},
                                 {"kind": "text", "block": "b2", "label": "原表记录数"},
                                 {"kind": "file", "ref": export["product_ref"], "format": "csv", "label": "支付完成 CSV"}))

        def transformation(call_id, steps, parent_call=None):
            def respond(_):
                ref = source if parent_call is None else last_packet(app.transport.sent, parent_call)["results"][0]["ref"]
                return tool(call_id, "run_analysis", mode="method", method="transform.table@1",
                            inputs=[{"name": "t", "ref": ref}], args={"input": "t", "steps": steps})
            return respond

        rename = {"op": "rename", "columns": {column: "chosen_status"}}
        select = {"op": "select", "columns": ["region", "chosen_status", "amount"]}
        filtering = [{"op": "filter", "where": predicate}, {"op": "select", "columns": ["region", "amount"]}]
        steps = []
        parent_calls = []
        if parents:
            order = [{"column": name, "direction": "asc"} for name in ("chosen_status", "region")]
            steps.append(transformation("rename", [rename, select, {"op": "sort", "keys": order}]))
            parent_calls.append("rename")
            if parents == 2:
                steps.append(transformation("project", [select], "rename"))
                parent_calls.append("project")
        else:
            filtering.insert(0, rename)
        app.transport.steps[:] = [
            *steps, transformation("filtered", filtering, parent_calls[-1] if parent_calls else None),
            lambda _: tool("csv", "run_analysis", mode="export", formats=["csv"],
                           inputs=[{"name": "table", "ref": table()["ref"]}]),
            author, judged,
        ]
        status, run = call(app, session, "requests", "POST", data=json.dumps({"question": question}).encode())
        assert status == 200
        answer_path = f"/api/requests/{run['request_id']}/answer"
        query = {"session_id": [session]}
        deadline = monotonic() + 15
        state_path = f"/api/requests/{run['request_id']}"
        while Web(app).handle("GET", state_path, {}, b"")[1]["state"] in ("queued", "running", "drafted", "committing"):
            assert monotonic() < deadline
            sleep(0.03)
        status, payload, _ = Web(app).handle("GET", answer_path, query, b"")
        table_coverage = coverages[-1][table()["ref"]]
        assert table_coverage["filters"] == [
            {"where": predicate, "column_lineage": {"chosen_status": "chosen_status" if parents else column},
             "input_rows": 4, "output_rows": 2, "unknown_condition_rows": 0}
        ]
        from_input = table_coverage["input_ref"]
        for parent_call in reversed(parent_calls):
            parent = last_packet(app.transport.sent, parent_call)["results"][0]
            assert from_input == parent["ref"]
            link = coverages[-1][from_input]
            assert link["result_column_lineage"] == {
                "region": "region", "chosen_status": column if parent_call == "rename" else "chosen_status",
                "amount": "amount",
            }
            from_input = link["input_ref"]
        assert from_input == source
        assert status == 200 and payload["answer"] and len(packets) == (1 if accepted else 2)
        answer = payload["answer"]
        assert (answer["review"]["state"], answer["delivery"]) == ("passed", "full" if accepted else "partial")
        assert "原表共 4 条记录。" in answer["body"]
        assert (gap in answer["body"]) is not accepted
        execution_id = last_packet(app.transport.sent, "filtered")["execution_id"]
        members = read_execution(app.store, execution_id)["receipt"]["effects"]["output_input_rows"]
        for parent_call in reversed(parent_calls):
            parent_exec = last_packet(app.transport.sent, parent_call)["execution_id"]
            parent_members = read_execution(app.store, parent_exec)["receipt"]["effects"]["output_input_rows"]
            members = [parent_members[pos - 1] for pos in members]
        assert members == positions
        calls = list_model_calls(app.store, session, request_id=run["request_id"])
        assert [entry["purpose"] for entry in calls] == ["analysis"] * (3 + parents) + ["review"]

        [exported] = last_packet(app.transport.sent, "csv")["results"]
        route = f"results/{exported['ref']}/files/csv"
        params = {"answer_id": [answer["answer_id"]]}
        status, data = call(app, session, route, params=params)
        assert status == (200 if accepted else 404)
        if accepted:
            assert data.decode("utf-8-sig").splitlines() == ["region,amount", "A,8", "B,11"]
        else:
            assert answer["products"] == []
            assert call(app, session, f"results/{table()['ref']}/files/csv", params=params)[0] == 404
        restarted = create_app(data_dir, config_dir)
        assert Web(restarted).handle("GET", answer_path, query, b"")[:2] == (200, payload)
        assert call(restarted, session, route, params=params) == (status, data)
        if accepted and parents == 1:
            parent = last_packet(app.transport.sent, "rename")
            output = read_ref(restarted.store, session, parent["results"][0]["ref"])
            execution = read_execution(restarted.store, parent["execution_id"])
            views = {output["ref"]: output}
            readable = {execution["inputs"][0]["source_id"]: source}
            effects = execution["receipt"]["effects"]
            assert "result_column_lineage" in execution_coverage(execution, output, views, readable)
            registered = effects.pop("column_lineage")
            assert "result_column_lineage" not in execution_coverage(execution, output, views, readable)
            effects["column_lineage"] = {**registered, "chosen_status": "review_status"}
            assert "result_column_lineage" not in execution_coverage(execution, output, views, readable)
            assert execution_coverage(execution, output, views, {}) is None
        assert call(restarted, session, f"sources/{source}/revoke", "POST")[0] == 200
        assert call(restarted, session, route, params=params)[0] == (200 if accepted else 403)
        assert len(list_model_calls(restarted.store, session, request_id=run["request_id"])) == len(calls)

    run_case("payment_status", [1, 3])
    run_case("review_status", [2, 4])
    assert packets[0].replace('"chosen_status": "payment_status"', '"chosen_status": "review_status"') == packets[1]


def test_filter_lineage_follows_nested_conditions_and_reused_names_in_receipt_order():
    frame = pd.DataFrame({"paid": [1, 1, 0], "approved": [0, 1, 1], "amount": [10, 20, 30]})
    first = {"all": [{"column": "approved", "operator": "eq", "value": 1},
                     {"any": [{"column": "paid", "operator": "eq", "value": 0},
                              {"column": "amount", "operator": "gt", "value": 15}]}]}
    second = {"all": [{"column": "paid", "operator": "eq", "value": 1},
                      {"column": "chosen", "operator": "eq", "value": 1}]}
    args = {"steps": [
        {"op": "rename", "columns": {"paid": "approved", "approved": "paid"}},
        {"op": "filter", "where": first},
        {"op": "select", "columns": ["approved", "paid"]},
        {"op": "rename", "columns": {"paid": "chosen", "approved": "paid"}},
        {"op": "filter", "where": second},
    ]}
    _, _, effects = transform(args, frame, {"ref": "source:status:v1"})
    assert effects["output_input_rows"] == [2]
    (first_filter, second_filter), lineage = _transform_filters_and_lineage(effects["steps"])
    assert first_filter["where"] == first
    assert first_filter["column_lineage"] == {"approved": "paid", "paid": "approved", "amount": "amount"}
    assert second_filter["where"] == second
    assert second_filter["column_lineage"] == {"paid": "paid", "chosen": "approved"}
    assert lineage == effects["column_lineage"]
    del effects["steps"][0]["output_columns"]
    assert _transform_filters_and_lineage(effects["steps"]) is None


@pytest.mark.parametrize("version,revoke", [(1, False), (2, False), (1, True)])
def test_review_receives_only_the_exact_source_version_and_adopted_revision(app, version, revoke):
    session = runtime.open_session(app)
    original = upload(app, session, "orders.csv", b"amount\n15\n")
    runtime.confirm_source_description(app, session, original["ref"], 0,
                                       {"grain": "原订单", "columns": {"amount": {"unit": "元"}}})
    status, replacement = call(app, session, "sources/orders/replace", "POST",
                               {"filename": ["orders.csv"], "expected_version": ["1"]}, b"amount\n92\n")
    assert status == 200
    runtime.confirm_source_description(app, session, replacement["ref"], 0,
                                       {"grain": "结算行", "columns": {"amount": {"unit": "分"}}})
    selected = (original, replacement)[version - 1]

    def change_description(_):
        if revoke:
            runtime.revoke_source(app, session, selected["ref"])
        elif version == 2:
            runtime.confirm_source_description(app, session, selected["ref"], 1, {"grain": "计算后修订"})

    def judged(packet):
        basis = review(packet)
        [source] = basis["sources"]
        assert source["ref"] == selected["ref"] and source["description_revision"] == 1
        assert source["description"]["grain"] == ("原订单", "结算行")[version - 1]
        assert source["description"]["columns"]["amount"]["unit"] == ("元", "分")[version - 1]
        assert basis["evidence"][0]["sources"] == [selected["ref"]]
        return verdict("b1")

    app.hooks["before_review"] = change_description
    app.transport.steps[:] = [compute("table", selected["ref"], "emit_table('amounts', data('t'))"),
                              lambda _: final("实际金额表如下。[[p1]]<!--claims:new-->"), judged]
    run = runtime.submit_request(app, session, f"用订单 v{version} 交付金额表。")
    answer = request_answer(app, session, run["request_id"])
    assert sum(not step["body"].get("tools") for step in app.transport.sent) == int(not revoke)
    if revoke:
        assert answer["review"]["state"] == "not_dispatched" and answer["products"] == []
    else:
        assert answer["review"]["state"] == "passed"


@pytest.mark.parametrize("export_case", ["correct", "wrong_source", "format_failed", "other_item_missing"])
def test_blockless_file_handoff_survives_one_review_only_when_qualified(app, monkeypatch, export_case):
    from data_kratos.evidence import _table_exports

    session = runtime.open_session(app)
    original = upload(app, session, "a.csv", b"amount\n15\n25\n")
    other = upload(app, session, "b.csv", b"amount\n92\n")
    export_source = other if export_case == "wrong_source" else original
    if export_case in ("format_failed", "other_item_missing"):
        render = _table_exports.render
        failed_fmt = "csv" if export_case == "format_failed" else "json"

        def fail_format(fmt, data):
            if fmt == failed_fmt:
                raise ValueError(f"{fmt.upper()} 测试写入失败")
            return render(fmt, data)

        monkeypatch.setattr(_table_exports, "render", fail_format)

    def judged(packet):
        basis = review(packet)
        file = next(item for item in basis["items"] if item["id"] == "csv")
        assert "block" not in file and file["format"] == "csv"
        eligible = {subject["file"]["format"] for subject in basis["candidate"] if "file" in subject}
        assert eligible == (set() if export_case == "format_failed" else {"csv"})
        if export_case == "wrong_source":
            assert any(item["ref"] == file["ref"] and item["sources"] == [other["ref"]]
                       for item in basis["evidence"])
            return file_review(basis, rejected={"csv": "A 的 CSV 未交付，生成的文件来自 B。"})
        if export_case == "other_item_missing":
            return file_review(basis, body="中位数为 20。[E1]")
        return file_review(basis)

    items = [{"kind": "summary", "block": "b1", "ref": "p1"},
             {"id": "csv", "kind": "file", "ref": "p2", "format": "csv"}]
    if export_case == "other_item_missing":
        items.append({"id": "json", "kind": "file", "ref": "p2", "format": "json"})
    app.transport.steps[:] = [
        lambda _: tool("median", "run_analysis", mode="method", method="describe.numeric@1",
                       args={"input": "a", "column": "amount"}, inputs=[{"name": "a", "ref": original["ref"]}]),
        lambda _: tool("export", "run_analysis", mode="export", formats=["csv", "json"],
                       inputs=[{"name": "file", "ref": export_source["ref"]}]),
        lambda _: final(handoff("中位数为 20。[[p1]]", *items)), judged]
    suffix = "及 JSON" if export_case == "other_item_missing" else ""
    run = runtime.submit_request(app, session, f"给 A 的金额中位数及原表 CSV{suffix}。")
    packet = last_packet(app.transport.sent, "export")
    [exported] = packet["results"]
    assert packet["handoff"]["available"] == [
        {"kind": "file", "ref": "p2", "format": file["format"]}
        for file in exported["formats"] if file["status"] == "available"]
    reopened = create_app(app.store.root, app.config_dir)
    answer = request_answer(reopened, session, run["request_id"])
    assert answer["answer_id"] == run["answer_id"] and answer["review"]["state"] == "passed"
    assert sum(not step["body"].get("tools") for step in app.transport.sent) == 1
    status, data = call(reopened, session, f"results/{exported['ref']}/files/csv",
                        params={"answer_id": [answer["answer_id"]]})
    if export_case in ("correct", "other_item_missing"):
        assert answer["delivery"] == ("full" if export_case == "correct" else "partial") and status == 200
        assert data.decode("utf-8-sig").splitlines() == ["amount", "15", "25"]
        if export_case == "other_item_missing":
            assert "JSON 测试写入失败" in answer["body"]
    else:
        assert answer["delivery"] == "partial" and status == 404 and "中位数为 20" in answer["body"]
        assert ("生成的文件来自 B" if export_case == "wrong_source" else "CSV 测试写入失败") in answer["body"]


def file_review(basis, *, rejected=None, body=""):
    rejected = rejected or {}
    decisions = []
    for subject in basis["candidate"]:
        if "file" in subject:
            reason = rejected.get(subject["file"]["id"])
            decisions.append({"id": subject["id"], "action": "remove" if reason else "keep",
                              "reason": reason or "文件符合所求"})
        else:
            decisions.append({"id": subject["id"], "action": "limit" if body else "keep",
                              "reason": "正文可保留", "text": body})
    return final(json.dumps({"verdicts": decisions, "missing": list(rejected.values())}))


def test_history_references_keep_markdown_code_literal_during_publication_and_cold_read(app):
    session = runtime.open_session(app)
    source = upload(app, session, "orders.csv", b"amount\n15\n")
    app.transport.steps[:] = [compute("table", source["ref"], "emit_table('orders', data('t'))"),
                              lambda _: final(handoff("订单表。[[p1]]", dict(kind="table", ref="p1"))), lambda _: verdict("b1")]
    previous = runtime.submit_request(app, session, "给订单表。")
    [ref] = request_answer(app, session, previous["request_id"])["products"]
    example = f"行内示例 `[{ref}]` 和 `[[p1]]`。\n\n```text\n[{ref}]\n[E1]\n```"
    app.transport.steps[:] = [lambda _: final(example + "<!--claims:none-->")]
    consulted = runtime.submit_request(app, session, "只说明引用语法。")
    reopened = create_app(app.store.root, app.config_dir)
    cold = request_answer(reopened, session, consulted["request_id"])
    assert cold["body"] == example and cold["review"]["state"] == "none" and cold["products"] == []

    def judged(packet):
        basis = review(packet)
        assert f"`[{ref}]`" in basis["candidate"][0]["text"]
        assert basis["candidate"][-1]["text"] == "实际表 [E1]。"
        return verdict("b1", "b2", "b3")

    app.transport.steps[:] = [lambda _: tool("old", "inspect", kind="result", ref=ref),
                              lambda _: final(handoff(f"{example}\n\n实际表 [{ref}]。", dict(kind="table", ref=ref))), judged]
    run = runtime.submit_request(app, session, "解释语法并用已发布的表给出实际订单结果。")
    answer = request_answer(reopened, session, run["request_id"])
    assert answer["body"] == f"{example}\n\n实际表 [[p1]]。"
    assert answer["citations"] == {"p1": ref}
    assert answer["products"] == [ref] and answer["review"]["state"] == "passed"


def test_excess_tsv_fields_prevent_upload_and_replacement(app):
    session = runtime.open_session(app)
    good = b'id\tamount\tnote\r\n001\t50\t"a\tb\r\nc"\r\n002\t0\t\r\n'
    source = upload(app, session, "sheet.tsv", good)
    runtime.confirm_source_description(app, session, source["ref"], 0, {"columns": {"amount": {"unit": "元"}}})
    bad = b"id\tamount\tnote\r\n001\t50\tok\textra\r\n"
    for target, params in (("sources", {"filename": ["new.tsv"]}),
                           (f"sources/{source['name']}/replace", {"filename": ["sheet.tsv"], "expected_version": ["1"]})):
        status, result = call(app, session, target, "POST", params, bad)
        assert status == 400 and "第 2 行" in result["detail"]
    _, available = call(app, session, "sources")
    assert [record["ref"] for record in available] == [source["ref"]]
    _, original = call(app, session, f"sources/{source['ref']}")
    assert original["rows"] == [["001", 50, "a\tb\r\nc"], ["002", 0, None]]
    assert original["description"]["revision"] == 1 and original["sha256"] == source["sha256"]


def test_cancel_wins_across_the_queued_to_running_transition(app, monkeypatch):
    session = runtime.open_session(app)
    may_run, running, held = threading.Event(), threading.Event(), threading.Event()
    release = threading.Event()
    transition = _loop._set_state
    update = runtime.update_attempt

    def change(app_, attempt, state):
        if state != "running":
            return transition(app_, attempt, state)
        held.set()
        assert may_run.wait(10)
        reply = transition(app_, attempt, state)
        running.set()
        return reply

    def cancel_after_transition(store, attempt, changes, expected_state=None):
        if changes.get("state") == "cancelled":
            may_run.set()
            assert running.wait(10)
        return update(store, attempt, changes, expected_state)

    def late_reply(body):
        assert release.wait(10)
        return final("不能提交的正文。<!--claims:none-->")

    monkeypatch.setattr(_loop, "_set_state", change)
    monkeypatch.setattr(runtime, "update_attempt", cancel_after_transition)
    app.transport.steps[:] = [late_reply]
    _, started = call(app, session, "requests", "POST", data=b'{"question":"hello"}')
    assert held.wait(10)
    try:
        status, cancelled, _ = Web(app).handle("POST", f"/api/attempts/{started['attempt_id']}/cancel", {}, b"")
        assert status == 200 and cancelled["applied"] and cancelled["state"] == "cancelled"
    finally:
        release.set()
    assert not runtime.cancel_attempt(app, started["attempt_id"])["applied"]
    assert request_answer(create_app(app.store.root, app.config_dir), session, started["request_id"]) is None


@pytest.mark.parametrize("revoke_before_audit", [False, True])
def test_file_page_is_revalidated_in_one_audit_and_in_cold_read(app, revoke_before_audit):
    session = runtime.open_session(app)
    first = '{"amount":914259}\r\n'
    source = upload(app, session, "orders.jsonl", (first + '{"amount":893747}\r\n').encode())
    if revoke_before_audit:
        app.hooks["before_review"] = lambda _: runtime.revoke_source(app, session, source["ref"])

    def judged(body):
        basis = review(body)
        [page] = basis["evidence"]
        assert (page["kind"], page["ref"], page["sha256"], page["offset"], page["end_offset"], page["content"]) == (
            "file_page", source["file_ref"], source["sha256"], 0, len(first), first)
        assert page["sources"] == [source["ref"]] and basis["sources"][0]["ref"] == source["ref"]
        assert "893747" not in json.dumps(basis)
        return verdict("b1")

    app.transport.steps[:] = [
        lambda _: tool("file", "inspect", kind="file", ref=source["file_ref"], max_chars=len(first)),
        lambda _: tool("method", "inspect", kind="file", ref="file:method:python@1", max_chars=30),
        lambda _: final("首笔金额为 914259。<!--claims:new-->"), judged]
    run = runtime.submit_request(app, session, "按原文件报告首笔金额")
    assert sum(not step["body"].get("tools") for step in app.transport.sent) == int(not revoke_before_audit)
    answer = request_answer(app, session, run["request_id"])
    if revoke_before_audit:
        assert answer["review"]["state"] == "not_dispatched"
    else:
        assert "914259" in answer["body"]
        runtime.revoke_source(app, session, source["ref"])
    cold = request_answer(create_app(app.store.root, app.config_dir), session, run["request_id"])
    assert cold["answer_id"] == answer["answer_id"] and cold["body"] == answer["body"]
    assert ("914259" in cold["body"]) is not revoke_before_audit
    assert "893747" not in cold["body"] and not cold["redacted"]


def test_delivered_file_page_prose_and_table_survive_revocation(app):
    session = runtime.open_session(app)
    page = upload(app, session, "original.jsonl", b'{"amount":914259}\n')
    table = upload(app, session, "other.csv", b"amount\n30\n")
    app.transport.steps[:] = [
        lambda _: tool("file", "inspect", kind="file", ref=page["file_ref"]),
        compute("keep", table["ref"], "emit_table('other', data('t'))"),
        lambda _: final(handoff("原件金额为 914259，另一份表如下。[[p1]]",
                                {"kind": "text", "block": "b1"}, {"kind": "table", "ref": "p1"})),
        lambda _: verdict("b1"),
    ]
    run = runtime.submit_request(app, session, "报告原件金额并交另一份表")
    answer = request_answer(app, session, run["request_id"])
    assert "914259" in answer["body"] and answer["delivery"] == "full"
    [ref] = answer["products"]
    runtime.revoke_source(app, session, page["ref"])
    cold = request_answer(create_app(app.store.root, app.config_dir), session, run["request_id"])
    assert cold["delivery"] == "full" and cold["body"] == answer["body"]
    assert cold["products"] == [ref]
    status, data = call(app, session, f"results/{ref}/files/csv", params={"answer_id": [cold["answer_id"]]})
    assert status == 200 and data.decode("utf-8-sig").splitlines() == ["amount", "30"]


@pytest.mark.parametrize("when", ["before_commit", "commit_race", "cold_read", "old_review"])
def test_review_text_uses_authorization_of_supplied_preview_outside_products(app, monkeypatch, when):
    from data_kratos.runtime import _publish

    session = runtime.open_session(app)
    source = upload(app, session, "preview.csv", b"amount\n987654321\n")["ref"]
    independent = upload(app, session, "independent.csv", b"amount\n30\n")["ref"]
    sensitive = "原预览金额 987654321 对应的费用未登记。"
    gap = "预览费用均值未交付。" + sensitive

    def audit(packet):
        basis = review(packet)
        preview = next(item for item in basis["evidence"] if item["kind"] == "preview")
        assert preview["sources"] == [source] and preview["rows"] == [{"amount": 987654321}]
        table = next(item for item in basis["evidence"] if item["kind"] == "table")
        assert table["sources"] == [independent]
        return final(json.dumps({"verdicts": [
            {"id": "b1", "action": "keep", "reason": "独立表可核"},
            {"id": "b2", "action": "limit", "reason": "缺少费用", "text": sensitive + f"[{table['id']}]"},
        ], "missing": [gap]}, ensure_ascii=False))

    if when == "before_commit":
        app.hooks["before_commit"] = lambda _: runtime.revoke_source(app, session, source)
    if when == "commit_race":
        commit = _publish.commit_answer
        attempts = []

        def revoke_during_commit(store, answer, expected):
            attempts.append(answer)
            if len(attempts) == 1:
                assert "987654321" in json.dumps(answer["notes"])
                runtime.revoke_source(app, session, source)
                assert commit(store, answer, expected) == "changed"
                return "changed"
            assert "987654321" not in json.dumps(answer["notes"])
            return commit(store, answer, expected)

        monkeypatch.setattr(_publish, "commit_answer", revoke_during_commit)

    app.transport.steps[:] = [
        lambda _: tool("preview", "inspect", kind="source", ref=source, limit=2),
        compute("table", independent, "emit_table('actual', data('t'))"),
        lambda _: final(handoff("独立表见 [[p1]]。\n\n另一来源的费用均值待核。" + sensitive + "[[p1]]",
                                {"kind": "table", "ref": "p1"}, {"kind": "text", "block": "b2"})),
        audit,
    ]
    run = runtime.submit_request(app, session, "给独立表和另一来源的费用均值。")
    answer = request_answer(app, session, run["request_id"])
    if when == "old_review":
        with closing(sqlite3.connect(app.store.root / "kratos.db")) as db, db:
            payload = json.loads(db.execute("SELECT review FROM answers WHERE answer_id=?", (answer["answer_id"],)).fetchone()[0])
            assert payload.pop("basis")
            assert payload.pop("note_digests")
            db.execute("UPDATE answers SET review=? WHERE answer_id=?", (json.dumps(payload), answer["answer_id"]))
    if when in ("cold_read", "old_review"):
        assert sensitive in request_answer(app, session, run["request_id"])["body"]
        runtime.revoke_source(app, session, source)
    reopened = create_app(app.store.root, app.config_dir, transport=app.transport)
    cold = request_answer(reopened, session, run["request_id"])
    assert cold["answer_id"] == answer["answer_id"] and cold["delivery"] == "partial"
    retained = when in ("cold_read", "old_review")
    if retained:
        assert cold["body"] == answer["body"] and sensitive in cold["body"]
    else:
        assert "987654321" not in json.dumps(cold)
        assert not cold["blocks"] and "当前不可核对" in cold["body"]
    [table_ref] = cold["products"]
    status, csv_data = call(reopened, session, f"results/{table_ref}/files/csv", params={"answer_id": [cold["answer_id"]]})
    assert status == 200 and csv_data.decode("utf-8-sig").splitlines() == ["amount", "30"]
    assert [c["purpose"] for c in list_model_calls(reopened.store, session, request_id=run["request_id"])].count("review") == 1

    def next_turn(packet):
        assert ("987654321" in json.dumps(packet)) == retained
        return final("可以给报表。<!--claims:none-->")

    app.transport.steps[:] = [next_turn]
    assert runtime.submit_request(reopened, session, "用一句话解释什么是报表。")["state"] == "committed"


@pytest.mark.parametrize(("when", "revoke_scope"), [
    *((when, "source") for when in
      ("authorized", "before_review", "during_handoff", "reviewing_event", "review_serialized", "before_commit", "cold_read")),
    *((when, scope) for scope in ("binding", "version")
      for when in ("review_serialized", "reviewing_event", "before_commit", "cold_read")),
])
@pytest.mark.parametrize("same_block", [True, False])
def test_web_retracts_reviewed_prose_and_keeps_independent_files(app, monkeypatch, when, revoke_scope, same_block):
    session = runtime.open_session(app)
    independent = upload(app, session, "sales.csv", b"amount\n12\n30\n")["ref"]
    preview = upload(app, session, "preview.csv", b"amount\n987654321\n")
    source = preview["ref"]
    if revoke_scope == "binding":
        _, sources = call(app, session, "sources")
        source_id = next(item["source_id"] for item in sources if item["ref"] == source)
        revoke_route = f"/api/sessions/{session}/source-bindings/{source_id}/remove"
    elif revoke_scope == "version":
        revoke_route = f"/api/personal-files/{preview['file_id']}/versions/{preview['file_version_id']}/revoke"
    else:
        revoke_route = f"/api/sessions/{session}/sources/{source}/revoke"
    value = "987654321"
    dispatch_race = when == "review_serialized"
    revocations = []
    audit_packets = []

    def revoke():
        assert Web(app).handle("POST", revoke_route, {}, b'{"command_id":"review-race-revoke"}')[0] == 200
        assert call(app, session, f"sources/{source}")[0] == 403
        revocations.append(when)

    def audit(packet):
        basis = review(packet)
        audit_packets.append(packet)
        table = next(item for item in basis["evidence"] if item["kind"] == "table")
        assert table["sources"] == [independent]
        if when in ("before_review", "during_handoff"):
            assert value not in json.dumps(basis)
            assert [item["file"]["format"] for item in basis["candidate"]] == ["csv"]
        elif not dispatch_race:
            preview = next(item for item in basis["evidence"] if item["kind"] == "preview")
            assert preview["rows"] == [{"amount": int(value)}] and preview["sources"] == [source]
        return verdict(*(part["id"] for part in basis["candidate"]))

    if when == "before_review":
        app.hooks["before_review"] = lambda _: revoke()
    if when == "before_commit":
        app.hooks["before_commit"] = lambda _: revoke()
    if when == "reviewing_event":
        from data_kratos.runtime import _dispatch

        stream_request = _dispatch.stream_request

        def revoke_after_progress(request, config, transport, cancelled, *, dispatch):
            def after_write(wire, write):
                dispatch(wire, write)
                if request.purpose == "review":
                    revoke()

            return stream_request(request, config, transport, cancelled, dispatch=after_write)

        monkeypatch.setattr(_dispatch, "stream_request", revoke_after_progress)
    if when == "review_serialized":
        from data_kratos.llm import _wire
        from data_kratos.runtime import _dispatch

        build_body = _wire.build_body
        stream_request = _dispatch.stream_request
        serializing_review = False

        def dispatch_review(request, *args, **kwargs):
            nonlocal serializing_review
            serializing_review = request.purpose == "review"
            try:
                return stream_request(request, *args, **kwargs)
            finally:
                serializing_review = False

        def revoke_after_serialization(*args, **kwargs):
            body, record = build_body(*args, **kwargs)
            if serializing_review and not revocations:
                assert value.encode() in body
                revoke()
            return body, record

        monkeypatch.setattr(_dispatch, "stream_request", dispatch_review)
        monkeypatch.setattr(_wire, "build_body", revoke_after_serialization)
    body = "金额表如下。[[p1]]" + (" " if same_block else "\n\n") + f"另一来源首笔金额为 {value}。"
    items = ({"kind": "table", "ref": "p1", "block": "b1"},
             {"kind": "file", "ref": "p1", "format": "csv", "block": "b1", "label": value},
             {"kind": "text", "block": "b1" if same_block else "b2"})

    def author(_):
        if when == "during_handoff":
            revoke()
            return final(handoff(body, items[0], {**items[1], "ref": "p9"}, items[2]))
        return final(handoff(body, *items))

    def repair(packet):
        assert not packet.get("tools") and value not in json.dumps(packet)
        return final(handoff("", *items))

    # 源撤权覆盖全部时点和两种段落布局。绑定和版本撤权用同一原表的登记投影，核同一份 CSV。
    if revoke_scope == "source":
        table_step = compute("table", independent, "emit_table('sales', data('t'))")
    else:
        def table_step(_):
            return tool("table", "run_analysis", mode="method", method="transform.table@1",
                        inputs=[{"name": "t", "ref": independent}],
                        args={"input": "t", "steps": [{"op": "select", "columns": ["amount"]}]})

    app.transport.steps[:] = [
        lambda _: tool("preview", "inspect", kind="source", ref=source, limit=1),
        table_step,
        author,
        *([repair] if when == "during_handoff" else []),
        audit,
    ]

    def web_ask(on, question):
        status, run = call(on, session, "requests", "POST", data=json.dumps({"question": question}).encode())
        assert status == 200, run
        endpoint = f"/api/requests/{run['request_id']}/answer"
        deadline = monotonic() + 10
        while monotonic() < deadline:
            status, response, _ = Web(on).handle("GET", endpoint, {"session_id": [session]}, b"")
            assert status == 200, response
            if response["answer"]:
                return run, response["answer"]
            sleep(0.02)
        pytest.fail(f"正式答复未提交：{run['request_id']}")

    def download(on, ref, answer):
        return call(on, session, f"results/{ref}/files/csv", params={"answer_id": [answer["answer_id"]]})

    run, answer = web_ask(app, "给出 A 的金额表和 CSV，并报告 B 首笔金额。")
    [ref] = answer["products"]
    original = download(app, ref, answer)
    assert original[0] == 200 and original[1].decode("utf-8-sig").splitlines() == ["amount", "12", "30"]
    if when in ("authorized", "cold_read"):
        assert value in answer["body"] and answer["delivery"] == "full"
    if when == "cold_read":
        def saw_old_answer(packet):
            assert value in last_packet(app.transport.sent, "read-old")["body"]
            return final("已读取。<!--claims:none-->")

        app.transport.steps[:] = [
            lambda _: tool("read-old", "inspect", kind="answer", ref=f"answer:{answer['answer_id']}"),
            saw_old_answer,
        ]
        web_ask(app, "读取上一份答复。")
        revoke()
    reopened = create_app(app.store.root, app.config_dir, transport=app.transport)
    endpoint = f"/api/requests/{run['request_id']}/answer"
    status, response, _ = Web(reopened).handle("GET", endpoint, {"session_id": [session]}, b"")
    cold = response["answer"]
    assert status == 200 and cold["answer_id"] == answer["answer_id"] and cold["products"] == [ref]
    assert download(reopened, ref, cold) == original
    if when == "authorized":
        assert call(reopened, session, f"sources/{source}")[0] == 200
        assert cold == answer
    elif when == "cold_read":
        assert call(reopened, session, f"sources/{source}")[0] == 403
        assert cold["body"] == answer["body"] and cold["delivery"] == "full"
    else:
        assert call(reopened, session, f"sources/{source}")[0] == 403
        assert value not in json.dumps(cold) and cold["blocks"] == [] and cold["delivery"] == "partial"
        assert {item["kind"] for item in cold["items"] if item["state"] == "delivered"} == {"table", "file"}
    [audit_call] = [call for call in list_model_calls(reopened.store, session, request_id=run["request_id"])
                    if call["purpose"] == "review"]
    [actual_audit] = audit_packets
    saved = json.loads(get_artifact(reopened.store, audit_call["request_sha"]))
    assert saved["messages"] == actual_audit["messages"]
    if dispatch_race:
        assert revocations == [when]
        basis = review(actual_audit)
        assert [item["file"]["format"] for item in basis["candidate"] if "file" in item] == ["csv"]
        assert value not in json.dumps(basis)

    def next_turn(packet):
        assert (value in json.dumps(packet)) == (when in ("authorized", "cold_read"))
        return final("可以解释什么是报表。<!--claims:none-->")

    app.transport.steps[:] = [next_turn]
    web_ask(reopened, "解释什么是报表。")


def assert_remaining_table(answer, required, ref):
    assert answer["products"] == [ref]
    assert answer["delivery"] == ("partial" if required else "full")


@pytest.mark.parametrize("required", [False, True])
def test_audited_removal_of_ancillary_text_keeps_required_delivery(app, required):
    session = runtime.open_session(app)
    source = upload(app, session, "orders.csv", b"amount\n15\n25\n")["ref"]
    items = [{"kind": "table", "ref": "p1", "block": "b1"}]
    if required:
        items.append({"kind": "text", "block": "b2", "label": "确定原因"})

    def audit(_):
        return final(json.dumps({"verdicts": [
            {"id": "b1", "action": "keep", "reason": "所求表已交付"},
            {"id": "b2", "action": "remove", "reason": "断言因果的证据不足"},
        ], "missing": []}, ensure_ascii=False))

    app.transport.steps[:] = [
        compute("table", source, "emit_table('shown', data('t'))"),
        lambda _: final(handoff("金额见表 [[p1]]。\n\n促销是差异的原因。", *items)),
        audit,
    ]
    run = runtime.submit_request(app, session, "给实际金额表。" + ("另查明差异原因。" if required else ""))
    answer = request_answer(app, session, run["request_id"])
    assert "促销" not in answer["body"] and answer["review"]["withheld"] == 1
    table = next(item for item in last_packet(app.transport.sent, "table")["results"] if item["kind"] == "table")
    assert_remaining_table(answer, required, table["ref"])
    cold = create_app(app.store.root, app.config_dir)
    assert request_answer(cold, session, run["request_id"]) == answer


@pytest.mark.parametrize("required", [False, True])
def test_retention_of_optional_or_required_table_preserves_cold_coverage(app, required):
    session = runtime.open_session(app)
    a = upload(app, session, "a.csv", b"amount\n15\n")["ref"]
    b = upload(app, session, "b.csv", b"amount\n25\n")["ref"]
    app.transport.steps[:] = [
        compute("a", a, "emit_table('a', data('t'))"), compute("b", b, "emit_table('b', data('t'))"),
        lambda _: final(handoff("A 表 [[p1]]。\n\nB 表 [[p2]]。",
                                {"kind": "table", "ref": "p1", "block": "b1"},
                                {"kind": "table", "ref": "p2", "block": "b2", "required": required})),
        lambda _: verdict("b1", "b2"),
    ]
    run = runtime.submit_request(app, session, "给 A 的表。" + ("再给 B 表。" if required else ""))
    assert request_answer(app, session, run["request_id"])["delivery"] == "full"
    runtime.revoke_source(app, session, b)
    cold = request_answer(create_app(app.store.root, app.config_dir), session, run["request_id"])
    assert not cold["redacted"] and "B 表" in cold["body"] and len(cold["products"]) == 2
    assert cold["delivery"] == "full"


@pytest.mark.parametrize("approve", [False, True])
def test_export_is_readable_from_an_answer_only_when_the_audit_keeps_it(app, approve):
    session = runtime.open_session(app)
    desired = upload(app, session, "a.csv", b"amount\n15\n")
    other = upload(app, session, "b.csv", b"amount\n92\n")
    source = desired if approve else other
    app.transport.steps[:] = [
        lambda _: tool("export", "run_analysis", mode="export", inputs=[{"name": "table", "ref": source["ref"]}], formats=["csv"]),
        lambda _: final(handoff("导出见此。[[p1]]", {"kind": "file", "id": "csv", "ref": "p1", "format": "csv", "block": "b1"})),
        lambda packet: file_review(review(packet), rejected={} if approve else {"csv": "A 的 CSV 尚未交付。"})]
    run = runtime.submit_request(app, session, "给 A 的下载和口径结论")
    [exported] = last_packet(app.transport.sent, "export")["results"]
    answer = request_answer(app, session, run["request_id"])
    status, data = call(app, session, f"results/{exported['ref']}/files/csv", params={"answer_id": [answer["answer_id"]]})
    if approve:
        assert status == 200 and b"15" in data
    else:
        assert status == 404 and answer["products"] == [] and "A 的 CSV 尚未交付" in answer["body"]


@pytest.mark.parametrize("attach", [False, True])
def test_one_audit_resolves_chart_coverage_without_parsing_the_user_language(app, attach):
    session = runtime.open_session(app)
    source = upload(app, session, "series.csv", b"date,amount\na,0\nb,3\n")
    code = "emit_table('values',data('t')); emit_chart('trend','values','line','date','amount',title='Fluxo')"
    question = "Entregue a tabela e um gráfico de linhas."

    def judged(body):
        basis = review(body)
        assert basis["question"] == question
        assert [item["kind"] for item in basis["evidence"]] == ["table", "chart"]
        assert basis["evidence"][1]["cited"] is attach
        return (verdict("b1", action="limit", text="Tabela [E1] e gráfico [E2].") if attach
                else verdict("b1", action="limit", text="Tabela [E1].", missing=["O gráfico de linhas está ausente."]))

    app.transport.steps[:] = [compute("both", source["ref"], code),
                              lambda _: final(handoff(("Tabela [[p1]] e gráfico [[p2]]." if attach else "Tabela [[p1]].") + " Gráfico no anexo.",
                                                      {"kind": "table", "block": "b1", "ref": "p1"},
                                                      {"kind": "chart", "block": "b1", "ref": "p2", "chart_kind": "line"})),
                              judged]
    run = runtime.submit_request(app, session, question)
    answer = request_answer(create_app(app.store.root, app.config_dir), session, run["request_id"])
    assert (answer["delivery"], [p["kind"] for p in answer["product_views"]]) == (
        ("full", ["table", "chart"]) if attach else ("partial", ["table"]))
    if attach:
        chart = answer["products"][1]
        assert call(app, session, f"results/{chart}/files/html", params={"answer_id": [answer["answer_id"]]})[0] == 200
    else:
        assert "O gráfico de linhas está ausente." in answer["body"]


@pytest.mark.parametrize("shape", ["unique_reference", "repeated_table", "image_alias", "long_ref", "long_image_alias",
                                   "ambiguous_reference", "compact_ambiguous_reference", "malformed", "missing"])
def test_primary_loop_repairs_handoff_once_before_review(app, shape):
    session = runtime.open_session(app)
    source = upload(app, session, "series.csv", b"date,amount\na,0\nb,3\n")
    code = "emit_table('values',data('t')); emit_chart('trend','values','line','date','amount',title='Pedidos')"
    body = "Tabla de pedidos [[p1]].\n\nLos registros indican 0 y 3. [[p2]]"
    table = {"kind": "table", "block": "b1", "ref": "p1"}
    chart = {"kind": "chart", "block": "b2", "ref": "p2", "chart_kind": "line"}
    if shape == "malformed":
        draft = handoff(body, table, chart, {"kind": "text", "block": "b2", "ref": "p1"})
    elif shape == "compact_ambiguous_reference":
        items = [{"label": "Tabla", "required": True, **table},
                 {"label": "Gráfica", "required": True, "kind": "chart", "ref": "p2", "chart_kind": "line"}]
        draft = body + "\n\nVéase también [[p2]].\n<!--handoff:" + json.dumps(
            {"version": 2, "claim": "new", "items": items}) + "-->"
    elif shape == "missing":
        draft = body
    elif shape == "repeated_table":
        body += "\n\nVéase también [[p1]]."
        draft = handoff(body, {**table, "block": "b2"}, chart)
    elif shape in ("image_alias", "long_image_alias"):
        title = "Los registros indican 0 y 3."
        draft = handoff(f"Tabla de pedidos [[p1]].\n\n![{title}](p2)", table, {**chart, "block": "b1"})
    else:
        draft_body = body + "\n\nVéase también [[p2]]." if shape == "ambiguous_reference" else body
        draft = handoff(draft_body, table, {**chart, "block": "b1"})

    def fix(packet):
        assert "tools" not in packet
        assert any(message["content"] == draft for message in packet["messages"] if message["role"] == "assistant")
        feedback = packet["messages"][-1]["content"]
        expected_feedback = {"missing": "尚缺末行交接", "malformed": "文字项无需 ref"}
        assert expected_feedback[shape] in feedback
        if shape == "missing":
            return final(handoff("", table, chart))
        return final(handoff(body, table, chart))

    def judged(packet):
        submitted = review(packet)
        assert submitted["items"][1]["block"] == "b2"
        if shape == "repeated_table":
            assert "block" not in submitted["items"][0]
        if shape != "missing":
            assert all(draft not in message["content"] for message in packet["messages"])
        return verdict("b1", "b2", "b3") if repeated else verdict("b1", "b2")

    def author(_):
        if shape in ("long_ref", "long_image_alias"):
            [registered] = [item for item in last_packet(app.transport.sent, "both")["results"] if item["kind"] == "chart"]
            return final(draft.replace('"ref": "p2"', f'"ref": "{registered["ref"]}"'))
        return final(draft)

    repeated = shape in ("ambiguous_reference", "compact_ambiguous_reference", "repeated_table")
    needs_repair = shape in ("malformed", "missing")
    app.transport.steps[:] = [compute("both", source["ref"], code), author,
                              *([fix] if needs_repair else []), judged]
    run = runtime.submit_request(app, session, "Entregue una tabla y una gráfica en español.")
    answer = request_answer(app, session, run["request_id"])
    assert (run["calls"], run["executions"], answer["review"]["state"], answer["delivery"]) == (
        3 + needs_repair, 1, "passed", "full")
    assert answer["body"] == (body + "\n\nVéase también [[p2]]." if repeated and shape != "repeated_table" else body)
    assert answer["items"][1]["block"] == "b2"
    if shape in ("image_alias", "long_ref", "long_image_alias"):
        chart_ref = next(view["ref"] for view in answer["product_views"] if view["kind"] == "chart")
        assert call(app, session, f"results/{chart_ref}/files/html", params={"answer_id": [answer["answer_id"]]})[0] == 200


def test_image_alias_alignment_uses_only_one_exact_declared_chart_marker():
    body = "\n\n".join(("```md\n![示例](p2)\n```", "`![示例](p2)`", "![外链](https://example.com/p2)",
                        "![非图所求项](p1)", "![不同短号](p3)", "![正式图注](p2)"))
    items = ({"kind": "chart", "block": "b1", "ref": "p2", "chart_kind": "line"},
             {"kind": "table", "ref": "p1"})
    aligned, feedback = align_handoff(parse_candidate(handoff(body, *items)))
    assert not feedback and aligned["items"][0]["block"] == "b6"
    assert aligned["body"] == body.replace("![正式图注](p2)", "正式图注 [[p2]]")
    repeated = f"{body}\n\n![另一处图注](p2)"
    aligned, _ = align_handoff(parse_candidate(handoff(repeated, *items)))
    assert aligned["body"] == body.replace("![正式图注](p2)", "正式图注 [[p2]]") + "\n\n另一处图注 [[p2]]"


def test_terminal_handoff_after_prose_is_parsed_before_the_only_review(app):
    session = runtime.open_session(app)
    source = upload(app, session, "series.csv", b"date,amount\na,0\nb,3\n")
    body = "按原行统计。[[p1]] 折线显示实际两项。[[p2]]"
    text = handoff(body, {"kind": "table", "block": "b1", "ref": "p1"},
                   {"kind": "chart", "block": "b1", "ref": "p2", "chart_kind": "line"})
    inline = text.replace("\n<!--handoff:", "<!--handoff:")

    def audit(packet):
        basis = review(packet)
        assert "<!--handoff:" not in basis["candidate"][0]["text"]
        assert [item["kind"] for item in basis["items"]] == ["table", "chart"]
        return verdict("b1")

    app.transport.steps[:] = [
        compute("both", source["ref"], "emit_table('t',data('t')); emit_chart('c','t','line','date','amount')"),
        lambda _: final(inline), audit]
    run = runtime.submit_request(app, session, "给表和折线图。")
    answer = request_answer(app, session, run["request_id"])
    assert (run["calls"], run["executions"], answer["delivery"], answer["review"]["state"]) == (3, 1, "full", "passed")
    assert answer["body"] == body and answer["items"][1]["block"] == "b1"


@pytest.mark.parametrize("label_kind, expected", [("value", "full"), ("chart", "partial")])
def test_handoff_uses_registered_numeric_evidence_kind_without_substituting_a_chart(app, label_kind, expected):
    session = runtime.open_session(app)
    source = upload(app, session, "amounts.csv", b"amount\n15\n25\n")
    question = "计算金额中位数。" if label_kind == "value" else "给出金额折线图。"
    item = {"kind": label_kind, "ref": "p1", "block": "b1"}

    def audit(packet):
        basis = review(packet)
        assert basis["evidence"][0]["kind"] == "summary"
        assert basis["items"][0]["kind"] == ("summary" if label_kind == "value" else "chart")
        return verdict("b1")

    app.transport.steps[:] = [
        lambda _: tool("stats", "run_analysis", mode="method", method="describe.numeric@1",
                       inputs=[{"name": "a", "ref": source["ref"]}], args={"input": "a", "column": "amount"}),
        lambda _: final(handoff("金额中位数为 20。[[p1]]", item)), audit]
    run = runtime.submit_request(app, session, question)
    answer = request_answer(app, session, run["request_id"])
    assert run["calls"] == 3 and answer["delivery"] == expected
    if label_kind == "value":
        assert answer["items"][0]["kind"] == "summary" and answer["items"][0]["state"] == "delivered"
    else:
        assert answer["items"][0]["state"] == "missing"


def test_handoff_example_in_code_or_before_more_prose_is_not_the_terminal_contract():
    marker = handoff("", {"kind": "text", "block": "b1"}, claim="none").lstrip()
    for body in (f"示例\n```html\n{marker}", f"示例 {marker}\n后续正文。"):
        assert parse_candidate(body) == {"body": body, "claimed_new": None, "items": None}


def test_precise_historical_result_and_new_short_id_do_not_collide(app):
    session = runtime.open_session(app)
    a = upload(app, session, "a.csv", b"amount\n15\n")
    b = upload(app, session, "b.csv", b"amount\n15\n")
    app.transport.steps[:] = [compute("a", a["ref"], "emit_table('a',data('t'))"),
                              lambda _: final(handoff("A [[p1]]。", dict(kind="table", ref="p1"))), lambda _: verdict("b1")]
    old = runtime.submit_request(app, session, "Prepare A")
    [a_ref] = request_answer(app, session, old["request_id"])["products"]

    def judged(body):
        basis = review(body)
        chosen = {item["sources"][0]: item for item in basis["evidence"]}
        assert set(chosen) == {a["ref"], b["ref"]} and all(item["cited"] for item in chosen.values())
        assert all(item["rows"] == [{"amount": 15.0}] for item in chosen.values())
        assert chosen[a["ref"]]["ref"] == a_ref and chosen[b["ref"]]["ref"] != a_ref
        assert len(basis["citations"]) == 2 and "[E" in basis["candidate"][0]["text"]
        return verdict("b1")

    app.transport.steps[:] = [lambda _: tool("old", "inspect", kind="answer", ref=f"answer:{old['answer_id']}"),
                              compute("b", b["ref"], "emit_table('b',data('t'))"),
                              lambda _: final(handoff(f"A [{a_ref}] 与 B [[p1]]。", dict(kind="table", ref=a_ref), dict(kind="table", ref="p1"))), judged]
    run = runtime.submit_request(app, session, "Keep the saved A and add B")
    answer = request_answer(app, session, run["request_id"])
    [b_ref] = [x["ref"] for x in last_packet(app.transport.sent, "b")["results"] if x["kind"] == "table"]
    assert set(answer["products"]) == {a_ref, b_ref}
    runtime.revoke_source(app, session, a["ref"])
    cold = request_answer(app, session, run["request_id"])
    assert cold["products"] == answer["products"] and cold["body"] == answer["body"]


@pytest.mark.parametrize("revoke_at_commit", [False, True])
@pytest.mark.parametrize("files_only", [False, True])
def test_ac_pub_09_reads_only_consumed_old_results_and_current_counterevidence(app, monkeypatch, revoke_at_commit, files_only):
    session = runtime.open_session(app)
    ledger = upload(app, session, "ledger.csv", b"state,amount\npaid,15\nopen,7\n")["ref"]
    wrong = upload(app, session, "wrong.csv", b"state,amount\npaid,15\n")["ref"]
    independent = upload(app, session, "independent.csv", b"state,amount\npaid,20\n")["ref"]
    driver = upload(app, session, "window.csv", b"days\n7\n")["ref"]

    def result(call_id, kind="table"):
        packet = last_packet(app.transport.sent, call_id)
        assert packet.get("results"), packet
        return next(item["ref"] for item in packet["results"] if item["kind"] == kind)

    app.transport.steps[:] = [
        compute("browsed", wrong, "emit_table('browsed', data('t'))"),
        lambda _: final(handoff("另一份表。[[p1]]", {"kind": "table", "ref": "p1"})),
        lambda _: verdict("b1"),
    ]
    browse = runtime.submit_request(app, session, "另存一份可查的旧答。")
    app.transport.steps[:] = [
        compute("parent", ledger, "emit_table('parent', data('t'))"),
        lambda _: tool("selected", "run_analysis", mode="method", method="transform.table@1",
                       inputs=[{"name": "t", "ref": result("parent")}],
                       args={"input": "t", "steps": [
                           {"op": "filter", "where": {"column": "state", "operator": "eq", "value": "paid"}}]}),
        # 旧尝试的同源同值兄弟产物，不是当前执行的父项。
        lambda _: tool("unused", "run_analysis", mode="python",
                       inputs=[{"name": "t", "ref": result("parent")}],
                       code="emit_table('unused', data('t').iloc[:1])"),
        lambda _: tool("window", "ask_user", subjects=[driver], questions=[
            {"id": "window", "question": "按哪个窗口？", "impact": "会改变比较范围",
             "options": [{"id": "days7", "label": "七天"}, {"id": "days30", "label": "三十天"}]}]),
    ]
    question = ("只交 ledger.csv 的已付款明细及 independent.csv 的两份 CSV，正文留空。" if files_only else
                "复用 ledger.csv 的已付款明细并注明范围。另将独立来源 independent.csv 的表单独交付，保持该表原值。")
    waiting = runtime.submit_request(app, session, question)
    assert waiting["state"] == "awaiting_confirmation"
    parent, selected, unused = (result(call_id) for call_id in ("parent", "selected", "unused"))
    runtime.replace_source_version(app, session, "window", "window.csv", b"days\n30\n")
    projected = []
    read = publication.read_ref

    def read_for_publication(store, session_id, ref, **kwargs):
        projected.append(ref)
        return read(store, session_id, ref, **kwargs)

    monkeypatch.setattr(publication, "read_ref", read_for_publication)
    if revoke_at_commit:
        app.hooks["before_commit"] = lambda _: runtime.revoke_source(app, session, ledger)

    delivery_kind = "export" if files_only else "table"

    def audit(packet):
        basis = review(packet)
        current, unrelated = (result(call_id, delivery_kind) for call_id in ("current", "independent"))
        counter = result("counter")
        effects = next(item["ref"] for item in last_packet(app.transport.sent, "counter")["results"]
                       if item["kind"] == "summary")
        evidence = {item["ref"]: item for item in basis["evidence"]}
        assert set(evidence) == {parent, selected, current, counter, effects, unrelated}
        assert evidence[current]["parents"] == [selected] and evidence[selected]["parents"] == [parent]
        assert not evidence[counter]["cited"]
        assert {row["state"]: row["amount"] for row in evidence[counter]["rows"]} == {"paid": 15, "open": 7}
        assert {item["ref"] for item in basis["sources"]} == {ledger, independent}
        assert basis["confirmation"]["reply"][0]["choice"] == "三十天"
        assert set(projected) == {parent, selected}
        if files_only:
            assert {subject["file"]["ref"] for subject in basis["candidate"]} == {current, unrelated}
            return file_review(basis)
        blocks = [{"id": "b1", "action": "limit", "reason": "只统计已付款，另有未付款。", "text": basis["candidate"][0]["text"]},
                  {"id": "b2", "action": "keep", "reason": "独立来源。", "text": ""}]
        return final(json.dumps({"verdicts": blocks, "missing": []}, ensure_ascii=False))

    def export(call_id, ref):
        return tool(call_id, "run_analysis", mode="export", formats=["csv"], inputs=[{"name": "t", "ref": ref}])

    def author(_):
        current, unrelated = (result(call_id, delivery_kind) for call_id in ("current", "independent"))
        if files_only:
            return final(handoff("", *({"kind": "file", "format": "csv", "ref": ref} for ref in (current, unrelated))))
        return final(handoff(f"已付款明细只含 ledger:v1 的 1 条 paid 记录，排除 open 状态。"
                             f"[{current}]\n\n独立表。[{unrelated}]",
                             {"kind": "table", "ref": current}, {"kind": "table", "ref": unrelated}))

    app.transport.steps[:] = [
        lambda _: tool("view_old", "inspect", kind="answer", ref="answer:" + browse["answer_id"]),
        (lambda _: export("current", selected)) if files_only else compute("current", selected, "emit_table('current', data('t'))"),
        lambda _: tool("counter", "run_analysis", mode="method", method="aggregate.groups@1",
                       inputs=[{"name": "t", "ref": ledger}],
                       args={"input": "t", "group_by": ["state"],
                             "aggregations": [{"name": "amount", "op": "SUM", "column": "amount"}]}),
        (lambda _: export("independent", independent)) if files_only else compute("independent", independent, "emit_table('independent', data('t'))"),
        author,
        audit,
    ]
    done = runtime.answer_confirmation(app, session, waiting["card_id"], [{"id": "window", "option_id": "days30"}],
                                       adopt_current=True)
    assert done["state"] == "committed" and done["number"] == 2, done
    calls = list_model_calls(app.store, session, request_id=waiting["request_id"])
    [review_call] = [call for call in calls if call["purpose"] == "review"]
    assert review_call["attempt_id"] == done["attempt_id"] != waiting["attempt_id"]
    assert result("browsed") not in projected and unused not in projected
    restarted = create_app(app.store.root, app.config_dir)
    cold = request_answer(restarted, session, waiting["request_id"])
    current, unrelated = (result(call_id, delivery_kind) for call_id in ("current", "independent"))
    assert set(cold["products"]) == ({unrelated} if revoke_at_commit else {current, unrelated})
    assert cold["delivery"] == ("partial" if revoke_at_commit else "full")
    status, data = call(restarted, session, f"results/{unrelated}/files/csv",
                        params={"answer_id": [cold["answer_id"]]})
    assert status == 200 and b"paid,20" in data


@pytest.mark.parametrize("legacy", [False, True])
def test_denominator_loss_narrows_ratio_and_keeps_independent_value(app, legacy):
    session = runtime.open_session(app)
    src = upload(app, session, "sample.csv", b"n\n2\n")
    code = ("data('t'); emit_value('base',4); emit_value('ratio',0.5,denominator='base'); "
            "emit_value('independent',2)")
    app.transport.steps[:] = [compute("ratio", src["ref"], code),
                              lambda _: final("比率 50%。[[p2]]\n\n独立值为 2。[[p3]]\n<!--claims:new-->"),
                              lambda _: verdict("b1", "b2")]
    run = runtime.submit_request(app, session, "Compare and report both values")
    [base, ratio, independent] = [row for row in last_packet(app.transport.sent, "ratio")["results"] if row["kind"] == "value"]
    assert read_result(app.store, ratio["ref"])["parents"] == [base["ref"]]
    if legacy:
        with closing(sqlite3.connect(app.store.root / "kratos.db")) as db, db:
            db.execute("UPDATE results SET parents = '[]' WHERE result_id = ?", (ratio["ref"],))
    sha = read_result(app.store, base["ref"])["artifact_sha"]
    (app.store.root / "artifacts" / sha[:2] / sha).write_bytes(b"bad fixture")
    assert read_ref(app.store, session, ratio["ref"])["status"] == "corrupt"
    after = request_answer(app, session, run["request_id"])
    assert after["products"] == [independent["ref"]] and "50%" not in after["body"] and "独立值为 2" in after["body"]


def test_repeated_pages_reuse_verified_utf8_but_check_changes_and_rights(app, monkeypatch):
    session = runtime.open_session(app)
    raw = ("\ufeffid,amount\r\n" + "金额,1200\r\n" * 80000).encode()
    src = upload(app, session, "wide.csv", raw)
    sha = src["sha256"]
    original = app.store.root / "artifacts" / sha[:2] / sha
    read = Path.read_bytes
    hits = []

    def counted(path):
        data = read(path)
        if path == original:
            hits.append(len(data))
        return data

    monkeypatch.setattr(Path, "read_bytes", counted)
    assert len(raw) > 1_000_000
    chunks = []
    for i in range(30):
        status, page = call(app, session, "files/page", params={"ref": [src["file_ref"]], "offset": [str(i * 2000)],
                                                                "expected_sha256": [sha]})
        assert status == 200 and page["sha256"] == sha
        chunks.append(page["content"])
    assert hits == [len(raw)] and "".join(chunks) == raw.decode()[:60000]
    original.write_bytes(raw[:-2] + b"xx")
    assert call(app, session, "files/page", params={"ref": [src["file_ref"]]})[1]["error"] == "Corrupt"
    runtime.revoke_source(app, session, src["ref"])
    assert call(app, session, "files/page", params={"ref": [src["file_ref"]]})[0] == 403
