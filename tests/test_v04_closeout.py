"""Recheck computation and final coverage with synthetic inputs on the normal loop."""
import json
from time import perf_counter

import pytest
from conftest import final, handoff, last_packet, tool, verdict
from data_kratos.analysis import api as analysis
from data_kratos.contracts.errors import Invalid
from data_kratos.evidence import read_api
from data_kratos.read.api import request_answer, result_file
from data_kratos.runtime import api, _tools
from test_v02_table_export import export
from test_v03_multi import independent, _keyed_sources
from test_v03_run_control import web_at, post, wait_for


def subtotal(src, **options):
    return dict(mode="method", inputs=[dict(name="t", ref=src)], method="aggregate.groups@1",
                args=dict(input="t", group_by=[], aggregations=[dict(name="小计", op="SUM", column="金额")], **options))


@pytest.mark.parametrize("raw,expected,check", [("1.005", None, False), ("1.005", None, True),
                                                 ("0", 0, False), ("1.0050", 1.005, False)])
def test_subtotals(app, raw, expected, check):
    sid = api.open_session(app)
    refs = [api.upload_source(app, sid, f"{i}.csv", f"金额\n{raw}\n".encode())["ref"] for i in range(3)]
    steps = [lambda _, i=i: tool(str(i), "run_analysis", **subtotal(refs[i])) for i in range(3)]
    observed = []

    def draft(body):
        tables = [last_packet(app.transport.sent, str(i))["results"][0] for i in range(3)]
        for t in tables:
            calc = t["metric_basis"]["calculations"]["小计"]
            observed.append((calc["valid"], calc["value"], calc["value_scope"]))
        text = ("没有有效金额。" if check else "重叠未排除，不合报。") + "".join(t["cite"] for t in tables)
        return final(handoff(text, *([dict(kind="text", block="b1")] if check else
                                     [dict(kind="table", ref=t["product_ref"]) for t in tables])))

    app.transport.steps[:] = [*steps, draft, lambda _: verdict("b1")]
    result = api.submit_request(app, sid, "只核查金额有没有有效数。" if check else "三份逐源求小计，不要合报。")
    assert observed == [(int(expected is not None), expected, "unknown" if expected is None else "all_input_rows")] * 3
    answer = request_answer(app, sid, result["request_id"])
    print(observed, answer["delivery"])
    assert len(answer["products"]) == (0 if check else 3)
    assert len(answer["citations"]) == 3
    if not check and expected is None:
        assert answer["delivery"] != "full" and "无有效" in answer["body"]
    else:
        assert answer["delivery"] == "full"


def test_key_resolution_follows_members(app):
    sid, call = _keyed_sources(app, ("K2", "K4"))
    run = dict(session_id=sid, attempt_id="keys", request_id="test", question="核互斥，按全局流水号合报", facts={})
    bad = _tools.run_analysis(app, run, call, "first")
    assert bad["key_check"]["shared_keys"] == 1
    third = api.upload_source(app, sid, "c.csv", b"period,unit,amount,oid,alt\n2026-02,CNY,5,K5,T\n")["ref"]
    api.confirm_source_description(app, sid, third, 0, {"grain": "每行一笔", "columns": {
        "amount": {"meaning": "实收", "unit": "CNY"}, "alt": {"meaning": "全局交易流水号"}}})
    wider = dict(call, inputs=[*call["inputs"], dict(name="c", ref=third)],
                 args=dict(call["args"], sources=[*call["args"]["sources"], third]))
    del wider["args"]["global_key"]
    assert _tools.run_analysis(app, run, wider, "third")["key_check"]["shared_keys"] == 1
    changed = dict(call["args"], additive_measure="另一指标")
    del changed["global_key"]
    partial = _tools.run_analysis(app, run, dict(call, args=changed), "second")
    assert partial["key_check"]["shared_keys"] == 1
    resolved = _tools.run_analysis(app, run, dict(call, args=dict(call["args"], global_key="alt")), "fixed")
    assert resolved["results"][-1]["stats"]["total_amount"] == 42
    no_key = dict(call["args"])
    del no_key["global_key"]
    retry = _tools.run_analysis(app, run, dict(call, args=no_key), "again")
    assert retry["results"][-1]["stats"]["total_amount"] == 42
    # A subset's retired collision cannot surface as a measurement on three inputs.
    assert not _tools.run_analysis(app, run, wider, "again3").get("key_check")


def test_single_input_and_conflicts(app):
    sid = api.open_session(app)
    ref = api.upload_source(app, sid, "one.csv", "金额\n1\n1\n2\n".encode())["ref"]
    call = subtotal(ref)
    run = dict(session_id=sid, attempt_id="one", request_id="test", facts={})
    del call["args"]["input"]
    assert _tools.run_analysis(app, run, call, "single")["results"][0]["preview"] == [[4]]
    other = api.upload_source(app, sid, "two.csv", "金额\n9\n".encode())["ref"]
    bad = independent([*call["inputs"], dict(name="wrong", ref=other)])
    bad["args"]["operations"][0]["args"] = dict(call["args"], input="wrong")
    with pytest.raises(Invalid) as exc:
        _tools.run_analysis(app, run, bad, "conflict")
    assert exc.value.path == ["args", "operations", 0, "args", "input"]


def test_web_reuse(app, monkeypatch):
    sid = api.open_session(app)
    inputs = [dict(name=name, ref=api.upload_source(app, sid, name + ".csv", b"amount\n4\n6\n")["ref"])
              for name in "ab"]
    counts = {}
    for module, name in ((_tools, "read_version"), (analysis, "_run_method"), (analysis, "_compute_method"),
                         (analysis, "register_result")):
        original = getattr(module, name)

        def counted(*args, f=original, key=name, **kw):
            counts[key] = counts.get(key, 0) + 1
            return f(*args, **kw)

        monkeypatch.setattr(module, name, counted)
    packets = []

    def draft(_):
        packet = last_packet(app.transport.sent, "both")
        packets.append(packet)
        tables = [r for r in packet["results"] if r["kind"] == "table"]
        assert [t["preview"] for t in tables] == [[[2, 10]], [[2, 10]]]
        return final(handoff("逐源" + "".join(t["cite"] for t in tables),
                             *[dict(kind="table", ref=t["product_ref"]) for t in tables]))

    with web_at(app) as web:
        app.transport.steps[:] = [lambda _: tool("both", "run_analysis", **independent(inputs)),
                                  lambda _: tool("both", "run_analysis", **independent(inputs)),
                                  draft, lambda _: verdict("b1")]
        start = perf_counter()
        req = post(web, f"/api/sessions/{sid}/requests", question="逐源列行数和合计")
        wait_for(web, req["request_id"], "committed")
        answer = request_answer(app, sid, req["request_id"])
        assert answer["delivery"] == "full" and len(answer["products"]) == 2
        for ref in answer["products"]:
            assert "2,10" in result_file(app, sid, ref, "csv")["data"].decode("utf-8-sig")
        print("reuse", counts, len(app.transport.sent), perf_counter() - start)
    assert [item.get("reused") for item in packets[0]["executions"]] == [True, True]
    assert counts["_compute_method"] == counts["register_result"] == 2


def test_file_reads(app, monkeypatch):
    sid = api.open_session(app)
    src = api.upload_source(app, sid, "t.csv", b"k,v\na,11\nb,13\n")
    reads = []
    original = read_api.get_artifact

    def get(store, key):
        reads.append(key)
        return original(store, key)

    monkeypatch.setattr(read_api, "get_artifact", get)
    start = perf_counter()
    data = export(app, sid, src["ref"])
    product = data["product"]
    hashes = [f["sha256"] for f in product["files"]]
    before = [reads.count(k) for k in hashes]
    files = [result_file(app, sid, product["ref"], fmt)["data"] for fmt in ("csv", "xlsx", "json")]
    assert b"b,13" in files[0] and files[1].startswith(b"PK") and json.loads(files[2])["rows"][-1] == ["b", 13]
    assert before == [4, 4, 4]
    print("export", before, [reads.count(k) for k in hashes], len(app.transport.sent), perf_counter()-start)
