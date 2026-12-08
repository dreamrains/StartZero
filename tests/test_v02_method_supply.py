"""V02-11 正常工具入口的目录、分页、原件和审核证据。"""

import json
from hashlib import sha256

from conftest import final, handoff, last_packet, tool, verdict
from test_v02_cleaning import SAMPLES, run, upload

from data_kratos.analysis.api import catalog, search_methods, signature
from data_kratos.clients.web import Web
from data_kratos.runtime.api import open_session, submit_request


def test_directory_find_signature_original_and_no_match(app):
    session = open_session(app)
    app.transport.steps[:] = [
        lambda body: tool("first", "inspect", kind="method"),
        lambda body: tool("second", "inspect", kind="method", offset=last_packet(app.transport.sent, "first")["next_offset"]),
        lambda body: tool("third", "inspect", kind="method", offset=last_packet(app.transport.sent, "second")["next_offset"]),
        lambda body: tool("search", "inspect", kind="method", query="查看多列各自的分布"),
        lambda body: tool("signature", "inspect", kind="method", ref="describe.numeric@2"),
        lambda body: tool("part", "inspect", kind="file", max_chars=85,
                          ref=last_packet(app.transport.sent, "search")["candidates"][0]["file_ref"]),
        lambda body: tool("rest", "inspect", kind="file", ref=last_packet(app.transport.sent, "part")["ref"],
                          offset=last_packet(app.transport.sent, "part")["next_offset"],
                          expected_sha256=last_packet(app.transport.sent, "part")["sha256"]),
        lambda body: tool("missing", "inspect", kind="method", query="一元直线拟合"),
        lambda body: final("已查方法和适用范围。<!--claims:none-->"),
    ]
    state = submit_request(app, session, "请检查方法目录和签名。")
    pages = [last_packet(app.transport.sent, call) for call in ("first", "second", "third")]
    assert [item["id"] for page in pages for item in page["candidates"]] == [item["id"] for item in catalog(include_all=True)]
    assert [page["next_offset"] for page in pages] == [5, 10, None]
    search = last_packet(app.transport.sent, "search")
    assert search["has_standard_match"] and search["candidates"][0]["id"] == "describe.numeric@2"
    assert search_methods("Top N")[0]["id"] == "rank.top@1"
    assert search_methods("按门店分组看每组有多少笔")[0]["id"] == "aggregate.groups@1"
    signed = last_packet(app.transport.sent, "signature")
    part, rest = (last_packet(app.transport.sent, call) for call in ("part", "rest"))
    assert rest["eof"] and json.loads(part["content"] + rest["content"]) == signed == signature("describe.numeric@2")
    assert part["sha256"] == sha256((part["content"] + rest["content"]).encode()).hexdigest()
    missing = last_packet(app.transport.sent, "missing")
    assert not missing["has_standard_match"] and [item["id"] for item in missing["candidates"]] == ["python@1"]
    inspect = next(sent["body"]["tools"][0]["function"]["description"]
                   for sent in app.transport.sent if sent["body"].get("tools"))
    assert all(item["id"] in inspect for item in catalog())
    assert "convert.types@1" not in inspect and state["executions"] == 0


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


def test_invalid_method_reaches_review_without_registering_execution(app):
    web, session = Web(app), open_session(app)
    ref = upload(web, session, "retention.csv", (SAMPLES / "retention.csv").read_bytes())["ref"]
    rules = {"mode": "method", "method": "describe.numeric@2", "inputs": [{"name": "table", "ref": ref}]}
    app.transport.steps[:] = [
        lambda body: tool("bad", "run_analysis", **rules, args={"input": "table", "columns": ["active", "unknown"]}),
        lambda body: tool("good", "run_analysis", **rules, args={"input": "table", "columns": ["active"]}),
        lambda body: final(handoff("unknown 列不存在，改用 active 后中位数为 7。[[p1]]",
                                    {"kind": "text", "block": "b1"})),
        lambda body: verdict("b1"),
    ]
    state = submit_request(app, session, "测试坏参数后修正并交代第一次拒绝。")
    rejection = last_packet(app.transport.sent, "bad")
    basis = json.loads(app.transport.sent[-1]["body"]["messages"][-1]["content"])
    assert rejection["not_executed"] and "execution_id" not in rejection
    assert basis["parameter_rejections"] == [{"tool_call_id": "bad", "path": rejection["path"],
                                               "message": rejection["message"], "not_executed": True}]
    assert state["executions"] == 1 and state["delivery"] == "full"
