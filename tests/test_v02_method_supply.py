"""V02-11 正常工具入口的目录、分页、原件和审核证据。"""

import csv
import io
import json
from hashlib import sha256
from statistics import median

import pytest
from conftest import final, handoff, last_packet, tool, verdict
from test_v02_cleaning import SAMPLES, run, upload

from data_kratos.analysis.api import catalog, search_methods, signature
from data_kratos.clients.web import Web
from data_kratos.evidence.read_api import read_ref
from data_kratos.read.api import request_answer
from data_kratos.runtime.api import Budget, open_session, submit_request
from data_kratos.storage.api import read_execution


def test_directory_find_signature_original_and_no_match(app):
    session = open_session(app)
    # Freeze the required IDs independently of the registry that supplies both catalog and pages.
    required = {"describe.numeric@1", "compare.periods@1", "diagnose.types@1", "convert.types@1",
                "clean.missing@1", "transform.table@1", "aggregate.frequency@1", "aggregate.groups@1",
                "derive.columns@1", "profile.table@1", "describe.numeric@2", "rank.top@1", "compare.periods@2",
                "multi.sources@1", "join.tables@1", "python@1"}
    directory = catalog(include_all=True)
    ids = {item["id"] for item in directory}
    assert required <= ids and len(ids) == len(directory)
    app.budget = Budget(max_calls=10 + (len(ids) + 4) // 5)

    def page(offset):
        return lambda _: tool(f"page{offset}", "inspect", kind="method", offset=offset)

    def follow(body):
        result = last_packet(app.transport.sent, f"page{len(seen)}")
        assert (result["offset"], result["total"]) == (len(seen), len(ids))
        assert len(result["candidates"]) == min(5, len(ids) - len(seen))
        for item in result["candidates"]:
            assert item["id"] in ids - seen and item["file_ref"] and item["not_applicable"]
            seen.add(item["id"])
        if seen == ids:
            assert result["next_offset"] is None
            return tool("search", "inspect", kind="method", query="查看多列各自的分布")
        assert result["next_offset"] == len(seen)
        app.transport.steps.insert(0, follow)
        return page(result["next_offset"])(body)

    seen = set()
    app.transport.steps[:] = [
        lambda _: tool("missing", "inspect", kind="method", query="zzz_unrelated_topic"),
        page(0), follow,
        lambda body: tool("signature", "inspect", kind="method", ref="describe.numeric@2"),
        lambda body: tool("part", "inspect", kind="file", max_chars=85,
                          ref=last_packet(app.transport.sent, "search")["candidates"][0]["file_ref"]),
        lambda body: tool("rest", "inspect", kind="file", ref=last_packet(app.transport.sent, "part")["ref"],
                          offset=last_packet(app.transport.sent, "part")["next_offset"],
                          expected_sha256=last_packet(app.transport.sent, "part")["sha256"]),
        lambda body: final("已查方法和适用范围。<!--claims:none-->"),
    ]
    state = submit_request(app, session, "请检查方法目录和签名。")
    assert state["state"] == "committed" and seen == ids
    search = last_packet(app.transport.sent, "search")
    assert search["has_standard_match"] and search["candidates"][0]["id"] == "describe.numeric@2"
    assert search_methods("Top N")[0]["id"] == "rank.top@1"
    assert search_methods("按门店分组看每组有多少笔")[0]["id"] == "aggregate.groups@1"
    signed = last_packet(app.transport.sent, "signature")
    part, rest = (last_packet(app.transport.sent, call) for call in ("part", "rest"))
    assert rest["eof"] and json.loads(part["content"] + rest["content"]) == signed == signature("describe.numeric@2")
    assert part["sha256"] == sha256((part["content"] + rest["content"]).encode()).hexdigest()
    missing = last_packet(app.transport.sent, "missing")
    assert not missing["has_standard_match"] and missing["next"]
    assert all(item["id"] == "python@1" for item in missing["candidates"])
    tools = {item["function"]["name"]: item["function"] for item in app.transport.sent[0]["body"]["tools"]}
    method = tools["run_analysis"]["parameters"]["properties"]["method"]
    assert method["enum"] == [entry["id"] for entry in directory if entry["id"] != "python@1"]
    inspect = tools["inspect"]["description"]
    assert all(item["id"] in inspect for item in catalog())
    assert "sum_divisor" in inspect and state["executions"] == 0
    # Both stages must be discoverable before any signature lookup, even with Python enabled.
    for method_id in ("convert.types@1", "derive.columns@1"):
        assert signature(method_id)["hint"] in inspect


def test_missing_inspect_kind_explains_recovery_without_guessing_the_operation(app):
    session = open_session(app)
    app.transport.steps[:] = [
        lambda _: tool("ambiguous", "inspect", query="rank.top"),
        lambda _: tool("search", "inspect", kind="method", query="rank.top"),
        lambda _: tool("bad_ref", "inspect", ref="method:rank.top@1"),
        lambda _: tool("signature", "inspect", kind="method",
                       ref=last_packet(app.transport.sent, "search")["candidates"][0]["id"]),
        lambda _: final("已查排名方法。<!--claims:none-->"),
    ]
    state = submit_request(app, session, "只查排名方法的用法。")
    assert state["state"] == "committed" and state["executions"] == 0
    for key, hint in (("ambiguous", 'kind="history"'), ("bad_ref", "不添加 method: 前缀")):
        error = last_packet(app.transport.sent, key)
        assert error["not_executed"] and error["path"] == ["kind"]
        assert 'kind="method"' in error["message"] and hint in error["message"]
    assert "候选 id" in last_packet(app.transport.sent, "search")["next"]
    assert last_packet(app.transport.sent, "signature") == signature("rank.top@1")


def test_source_inspection_does_not_assume_units_from_integers_or_prior_versions(app):
    from data_kratos.runtime import api
    from data_kratos.runtime._tools import inspect

    session = open_session(app)
    raw = "实付金额\n900\n300\n".encode()
    source = api.upload_source(app, session, "orders.csv", raw)
    attempt = dict(session_id=session, question="合计换算为元", facts={})

    def read(ref):
        return inspect(app, attempt, dict(kind="source", ref=ref, limit=2))[0]

    first = read(source["ref"])
    assert first["description"] is None and "ask_user" in first["unit_note"]
    api.confirm_source_description(app, session, source["ref"], 0, {
        "grain": "一行一笔", "columns": {"实付金额": {"meaning": "实际支付", "unit": "分"}}})
    known = read(source["ref"])
    assert known["description"]["columns"]["实付金额"]["unit"] == "分" and "unit_note" not in known
    current = api.replace_source_version(app, session, "orders", "orders.csv", raw.replace(b"900", b"800"), 1)
    replaced = read(current["ref"])
    assert replaced["description"] is None and "ask_user" in replaced["unit_note"]


def test_filter_then_group_counts_the_paid_row_with_missing_amount(app):
    """固定选路只验证方法组合的实算和父表，智能体能否自主选对另由 R4 验证。"""
    session = open_session(app)
    raw = ("行键,门店,状态,数量,单价,金额\n1,A,已付款,2,5,10\n2,A,已取消,1,9,9\n"
           "3,A,已付款,3,4,12\n4,B,已付款,1,7,\n").encode()
    source = upload(Web(app), session, "orders.csv", raw)["ref"]

    def table(call):
        packet = last_packet(app.transport.sent, call)
        entry, = [r for r in packet["results"] if r["kind"] == "table"]
        return read_ref(app.store, session, entry["ref"])

    def grouped(_):
        return tool("count", "run_analysis", mode="method", method="aggregate.groups@1",
                    inputs=[{"name": "t", "ref": table("filter")["ref"]}],
                    args={"input": "t", "group_by": ["门店"], "aggregations": [{"op": "SIZE", "name": "笔数"}]})

    def draft(_):
        entry, = [r for r in last_packet(app.transport.sent, "count")["results"] if r["kind"] == "table"]
        ref = entry["product_ref"]
        return final(handoff(f"A 店 2 笔，B 店 1 笔。[[{ref}]]", {"kind": "table", "ref": ref}))

    app.transport.steps[:] = [
        lambda _: tool("filter", "run_analysis", mode="method", method="transform.table@1",
                       inputs=[{"name": "t", "ref": source}], args={"input": "t", "steps": [
                           {"op": "filter", "where": {"column": "状态", "operator": "ne", "value": "已取消"}}]}),
        grouped,
        draft,
        lambda _: verdict("b1"),
    ]
    run = submit_request(app, session, "把已取消的剔除后，各门店还有几笔？")
    assert (run["state"], run["executions"], run["review"]) == ("committed", 2, "passed")
    selected, counts = table("filter"), table("count")
    assert selected["data"]["rows"] == [[1, "A", "已付款", 2, 5, 10], [3, "A", "已付款", 3, 4, 12],
                                        [4, "B", "已付款", 1, 7, None]]
    assert counts["parents"] == [selected["ref"]]
    assert counts["data"]["columns"] == ["门店", "笔数"]
    assert sorted(counts["data"]["rows"]) == [["A", 2], ["B", 1]]
    for call, method, ref in [("filter", "transform.table@1", source), ("count", "aggregate.groups@1", selected["ref"])]:
        record = read_execution(app.store, last_packet(app.transport.sent, call)["execution_id"])
        assert (record["mode"], record["spec"]["method"]) == ("method", method)
        assert [i["ref"] for i in record["inputs"]] == [ref]
    answer = request_answer(app, session, run["request_id"])
    assert counts["ref"] in answer["products"] and "A 店 2 笔，B 店 1 笔" in answer["body"]


def test_source_preview_audit_and_saved_tail_use_exact_pages_and_files(app):
    web, session = Web(app), open_session(app)
    raw = (SAMPLES / "daily.csv").read_bytes()
    source = upload(web, session, "daily.csv", raw)
    ref = source["ref"]
    saved = run(app, session, ref, "transform.table@1", {"steps": [{"op": "select", "columns": ["date", "amount"]}]})
    result = saved["products"]["table"]["ref"]
    packet = next(item for item in last_packet(app.transport.sent, "clean_0")["results"] if item["kind"] == "table")
    assert (packet["row_count"], packet["returned"], packet["next_offset"]) == (60, 10, 10)
    tail = [["2026-02-27", 58], ["2026-02-28", 59], ["2026-03-01", 60]]
    app.transport.steps[:] = [
        lambda body: tool("source", "inspect", kind="source", ref=ref, offset=57, limit=3),
        lambda body: tool("original", "inspect", kind="file", ref=last_packet(app.transport.sent, "source")["file_ref"]),
        lambda body: tool("tail", "inspect", kind="result", ref=result, offset=57, limit=3),
        lambda body: tool("result_file", "inspect", kind="file", ref=packet["file_ref"]),
        lambda body: final("读回末三行，分别是 58、59、60。<!--claims:new-->"),
        lambda body: verdict("b1"),
    ]
    state = submit_request(app, session, "读回日表末三行和原件。")
    source_page, tail_page = (last_packet(app.transport.sent, call) for call in ("source", "tail"))
    assert all(page["rows"] == tail and page["offset"] == 57 and page["next_offset"] is None
               for page in (source_page, tail_page))
    assert last_packet(app.transport.sent, "original")["sha256"] == sha256(raw).hexdigest()
    assert json.loads(last_packet(app.transport.sent, "result_file")["content"])["rows"][-3:] == tail
    basis = json.loads(app.transport.sent[-1]["body"]["messages"][-1]["content"])
    preview = next(item for item in basis["evidence"] if item["kind"] == "preview")
    assert preview["offset"] == 57 and [list(row.values()) for row in preview["rows"]] == tail
    assert state["executions"] == 0


@pytest.mark.parametrize("replace_sevens", [False, True], ids=["original", "shifted"])
def test_invalid_method_reaches_review_without_registering_execution(app, replace_sevens):
    web, session = Web(app), open_session(app)
    raw = (SAMPLES / "retention.csv").read_bytes()
    if replace_sevens:
        assert raw.count(b",7,") == 2
        raw = raw.replace(b",7,", b",10,")
    values = [int(row["active"]) for row in csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))]
    expected = median(values)
    assert (len(values), expected) == (7, 8 if replace_sevens else 7)
    ref = upload(web, session, "retention.csv", raw)["ref"]
    rules = {"mode": "method", "method": "describe.numeric@2", "inputs": [{"name": "table", "ref": ref}]}
    app.transport.steps[:] = [
        lambda body: tool("bad", "run_analysis", **rules, args={"input": "table", "columns": ["active", "unknown"]}),
        lambda body: tool("good", "run_analysis", **rules, args={"input": "table", "columns": ["active"]}),
        lambda body: final(handoff(f"unknown 列不存在，改用 active 后中位数为 {expected}。[[p1]]",
                                    {"kind": "text", "block": "b1"}, dict(kind="summary", ref="p1"))),
        lambda body: verdict("b1"),
    ]
    state = submit_request(app, session, "测试坏参数后修正并交代第一次拒绝。")
    rejection = last_packet(app.transport.sent, "bad")
    basis = json.loads(app.transport.sent[-1]["body"]["messages"][-1]["content"])
    assert rejection["not_executed"] and "execution_id" not in rejection
    assert basis["parameter_rejections"] == [{"tool_call_id": "bad", "path": rejection["path"],
                                               "message": rejection["message"], "not_executed": True}]
    assert rejection["path"][:2] == ["args", "columns"]
    assert (state["executions"], state["delivery"], state["review"]) == (1, "full", "passed")
    good = last_packet(app.transport.sent, "good")
    execution = read_execution(app.store, good["execution_id"])
    assert execution["mode"] == "method" and execution["spec"]["method"] == rules["method"]
    assert execution["spec"]["args"] == {"input": "table", "columns": ["active"]}
    assert [item["ref"] for item in execution["inputs"]] == [ref]
    reviewed, = basis["executions"]
    assert (reviewed["execution_id"], reviewed["method"]) == (good["execution_id"], rules["method"])
    summary, = [item for item in good["results"] if item["kind"] == "summary"]
    evidence, = [item for item in basis["evidence"] if item["id"] in reviewed["registered_evidence"]
                 and item["kind"] == "summary"]
    registered = read_ref(app.store, session, summary["ref"])["data"]
    for stats in (registered, evidence["stats"]):
        column = stats["columns"]["active"]
        assert (column["valid"], column["missing"], column["median"]) == (7, 0, expected)
    answer = request_answer(app, session, state["request_id"])
    for text in (basis["candidate"][0]["text"], answer["body"]):
        assert f"中位数为 {expected}。" in text
    assert summary["ref"] in answer["products"]
