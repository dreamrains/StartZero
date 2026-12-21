"""V0.3.1 preparation, actual member selection and recovery against E10 controls."""
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from conftest import bound, context, final, last_packet, tool, verdict
from data_kratos.analysis import _cleaning, _explore
from data_kratos.analysis.api import execute, source_method_candidates
from data_kratos.app import create_app
from data_kratos.contracts.errors import Corrupt, Denied, Invalid, Unavailable
from data_kratos.evidence.read_api import execution_receipt, read_ref
from data_kratos.read.api import request_answer, result_file
from data_kratos.runtime import _tools
from data_kratos.runtime.api import (open_session, replace_source_version, revoke_source, start_source_import,
                                     submit_request, upload_source)
from data_kratos.sources import _table
from data_kratos.sources.read_api import inspect_version, read_version


def amounts(last=900):
    vals = [*range(0, 900, 100), last, "", "bad"]
    return ("id,amount\n" + "".join(f"{i:03},{v}\n" for i, v in enumerate(vals, 1))).encode()


def method(app, session, label, name, **params):
    return execute(app, context(session, label), {"mode": "method", "method": name,
                   "args": {"input": "orders", **params}}, bound(app, session))


def test_concurrent_source_pages_share_parse_and_isolate_mutations(app, monkeypatch):
    count = []
    parse = _table._parse

    def track(*a):
        count.append(a[1])
        return parse(*a)

    monkeypatch.setattr(_table, "_parse", track)
    reads = []
    read = Path.read_bytes

    def counted(p):
        data = read(p)
        if data == amounts(950):
            reads.append(p)
        return data

    monkeypatch.setattr(Path, "read_bytes", counted)
    session = open_session(app)
    start_source_import(app, session, "orders.csv", amounts(950))
    with ThreadPoolExecutor(4) as pool:
        views = list(pool.map(lambda _: read_version(app.store, session, "source:orders:v1"), range(5)))
    assert count == ["orders.csv"]
    views[0].frame.iloc[0, 0] = "edited"
    assert views[1].frame.iloc[0, 0] == "001"
    page, _ = inspect_version(app.store, session, "source:orders:v1", 2, 10)
    assert page["rows"][-1] == ["012", "bad"] and count == ["orders.csv"]
    assert len(reads) == 1
    reads[0].write_bytes(amounts(955) + b"\n")
    with pytest.raises(Corrupt):
        read_version(app.store, session, "source:orders:v1")
    revoke_source(app, session, "source:orders:v1")
    with pytest.raises(Denied):
        read_version(app.store, session, "source:orders:v1")


def test_mixed_amounts_reuse_after_restart_and_never_use_same_shape_for_a_new_version(app, monkeypatch):
    session = open_session(app)
    upload_source(app, session, "orders.csv", amounts())
    page, _ = inspect_version(app.store, session, "source:orders:v1", 10)
    spec = next(x["call"]["args"]["conversions"] for x in source_method_candidates(page)
                if x["call"]["method"] == "convert.types@1")
    assert [r["column"] for r in spec] == ["amount"]
    spec[0]["sum_divisor"] = 100
    calls = []
    convert = _cleaning.convert

    def track(*args):
        calls.append(1)
        return convert(*args)

    monkeypatch.setattr(_cleaning, "convert", track)

    def calculate(app, tag, rule):
        result = method(app, session, tag, "convert.types@1", conversions=[rule])
        table, summary = result["results"]
        assert "明细、下载表和极值保留原单位" in table["scope"]
        assert table["row_count"] == 12
        record = summary["stats"]["columns"][0]
        assert (record["converted"], record["original_missing"], record["failed"]) == (10, 1, 1)
        assert record["numeric"]["zeros"] == 1
        assert read_ref(app.store, session, table["ref"])["data"]["rows"][-1] == ["012", None]
        assert bound(app, session)[0]["frame"].iloc[-1, 1] == "bad"
        return result, record["numeric"]["scaled_sum"]

    first, subtotal = calculate(app, "first", spec[0])
    assert subtotal == 45
    cold = create_app(app.store.root, app.config_dir)
    reused, subtotal = calculate(cold, "second", spec[0])
    assert subtotal == 45 and len(calls) == 1 and reused["reused"]
    e = execution_receipt(cold.store, session, reused["execution_id"])["receipt"]
    assert e["reused_from"] == first["execution_id"]
    assert calculate(cold, "unit", {**spec[0], "sum_divisor": 10})[1] == 450
    replace_source_version(cold, session, "orders", "orders.csv", amounts(1000), 1)
    assert calculate(cold, "replacement", spec[0])[1] == 46
    assert len(calls) == 3


@pytest.mark.parametrize("name", ["profile.table@1", "describe.numeric@2"])
def test_overlapping_column_requests_only_compute_unseen_columns(app, monkeypatch, name):
    session = open_session(app)
    upload_source(app, session, "orders.csv", b"a,b,c\n1,0,4\n3,2,8\n")
    seen = []
    original = _explore.numeric_sample

    def observe(series, *args, **kw):
        seen.append(series.name)
        return original(series, *args, **kw)

    monkeypatch.setattr(_explore, "numeric_sample", observe)

    def request(tag):
        return method(app, session, tag, name, columns=["b", "a"])

    with ThreadPoolExecutor(3) as executor:
        packets = list(executor.map(request, ("one", "two", "three")))
    assert sum(bool(p.get("reused")) for p in packets) == 2
    result = method(app, session, "extra", name, columns=["c", "b"])
    stats = result["results"][0]["stats"]["columns"]
    assert set(stats) == {"c", "b"} and seen == ["b", "a", "c"]
    assert (stats["b"]["median"], stats["b"]["mean"], stats["b"]["zeros"]) == (1, 1, 1)
    assert stats["c"]["max"] == 8
    assert execution_receipt(app.store, session, result["execution_id"])["receipt"]["reused_columns"] == ["b"]


def test_scaled_sum_and_no_valid_values(app):
    session = open_session(app)
    upload_source(app, session, "orders.csv", b"x,y\n123,\n77,\n")
    metrics = [{"op": "SUM", "column": c, "name": c, "divisor": 100} for c in ("x", "y")]
    result = method(app, session, "sum", "aggregate.groups@1", group_by=[], aggregations=metrics)
    assert result["results"][0]["preview"] == [[2.0, None]]
    for invalid in (0, -1, True, "100"):
        with pytest.raises(Invalid):
            method(app, session, "sum", "aggregate.groups@1", group_by=[],
                   aggregations=[{**metrics[0], "divisor": invalid}])


@pytest.mark.parametrize("broken", [True, False])
def test_chart_delivery_requires_a_verified_parent(app, data_dir, config_dir, broken):
    session = open_session(app)
    upload_source(app, session, "series.csv", b"key,n\na,1\nb,2\n")
    args = dict(input="t", group_by=["key"], aggregations=[dict(name="y", op="SUM", column="n")],
                chart=dict(kind="line", x="key", y="y"))
    items = [dict(kind="chart", label="chart", ref="p3", required=True)]
    draft = "Trend [[p3]]\n<!--handoff:" + json.dumps(dict(version=2, claim="new", items=items)) + "-->"
    app.transport.steps[:] = [
        lambda _: tool("series", "run_analysis", mode="method", method="aggregate.groups@1",
                       inputs=[{"name": "t", "ref": "source:series:v1"}], args=args),
        lambda _: final(draft),
        lambda _: final('{"verdicts":[{"id":"id":"item7"}]}') if broken else verdict("b1")]
    run = submit_request(app, session, "Show a line chart.")
    assert run["state"] == "committed" and len(app.transport.sent) == 3
    table, _, chart = last_packet(app.transport.sent, "series")["results"]
    ref = chart["ref"]
    cold = create_app(data_dir, config_dir)
    assert read_ref(cold.store, session, ref)["parents"] == [table["ref"]]
    answer = request_answer(cold, session, run["request_id"])
    item, = answer["items"]
    assert item["kind"] == "chart" and item["chart_kind"] == "line"
    if broken:
        # 整审不可用时，未核实的父表也不能经由图表披露。
        assert (run["stop_reason"], run["delivery"]) == ("review_unavailable", "none")
        assert answer["status"] == "review_incomplete" and not answer["blocks"] and not answer["products"]
        assert item["state"] == "missing" and item["missing"] in answer["body"]
        with pytest.raises(Unavailable):
            result_file(cold, session, ref, "html", answer["answer_id"])
    else:
        assert run["review"] == "passed" and answer["delivery"] == "full"
        assert answer["products"] == [ref] and item["state"] == "delivered"
        assert b"Plotly.newPlot" in result_file(cold, session, ref, "html", answer["answer_id"])["data"]


def test_bound_input_preparation_retains_only_explicit_subsets_and_units(app):
    sid = open_session(app)
    upload_source(app, sid, "orders.csv", amounts())
    ctx = {**context(sid), "facts": {}}

    def apply(name, ref, **params):
        packet = _tools.run_analysis(app, ctx, dict(mode="method", method=name,
            inputs=[{"name": "r", "ref": ref}], args=dict(input="r", **params)), "call")
        return packet["results"][0]

    def totals(ref):
        return apply("aggregate.groups@1", ref, group_by=[], aggregations=[
            dict(name="size", op="SIZE"), dict(name="n", op="COUNT", column="amount"),
            dict(name="sum", op="SUM", column="amount")])["preview"][0]

    parent = "source:orders:v1"
    rule = dict(column="amount", target_type="numeric", on_error="null")
    converted = apply("convert.types@1", parent, conversions=[rule])["ref"]
    filtered = apply("clean.missing@1", converted, strategy="drop", columns=["amount"])["ref"]
    assert totals(parent) == [12, 11, None]
    assert totals(converted) == [12, 10, 4500]
    assert totals(filtered) == [10, 10, 4500]
    for version, last, expected in [(1, 6, 60), (2, 16, 70)]:
        raw = "id,amount\n" + "".join(f"{i:03},{n}\n" for i, n in enumerate([*range(10), 4, 5, last], 1))
        replace_source_version(app, sid, "orders", "orders.csv", raw.encode(), version)
        assert totals("source:orders") == [13, 13, expected]
    assert totals(parent) == [12, 11, None]


def test_row_oriented_python_keeps_text_blanks_and_unambiguous_members(app):
    sid = open_session(app)
    upload_source(app, sid, "orders.csv", amounts())
    code = """
frame = data("orders")
rows = frame.to_dict("records") if hasattr(frame, "to_dict") else []
values = []
for row in rows:
    if row["amount"] is not None:
        try:
            values.append(float(row["amount"]))
        except ValueError:
            pass
emit_table("金额 明细", [{"k": "total", "n": sum(values)}, {"n": len(values), "k": "valid"}])
emit_chart("1 图", "金额 明细", "bar", "k", "n")
emit_value("0 金额笔数", values.count(0), parents=["金额 明细"])
emit_table("bad", [{"a": 1}, {"b": 2}])
"""
    result = execute(app, context(sid), {"mode": "python", "code": code}, bound(app, sid))
    table, chart, value = [entry for entry in result["results"] if entry["kind"] != "stdout"]
    assert table["preview"] == [["total", 4500], ["valid", 10]]
    assert chart["data_ref"] == table["ref"] and value["value"] == 1
    assert [x["name"] for x in result["failed"]] == ["bad"]


def test_reusing_a_table_preserves_facts_but_never_an_old_product_handle(app):
    sid = open_session(app)
    upload_source(app, sid, "orders.csv", b"x,y\na,1\nb,2\nb,3\n")

    def group(attempt, alias, revision):
        data = [{**bound(app, sid)[0], "name": alias, "description_revision": revision}]
        args = dict(input=alias, group_by=["x"], aggregations=[dict(name="total", op="SUM", column="y")])
        return execute(app, context(sid, attempt), dict(mode="method", method="aggregate.groups@1", args=args), data)

    first = group("a", "t", 1)["results"][0]
    method(app, sid, "b", "profile.table@1", columns=["y"])
    reused = group("b", "new_alias", 1)
    table = reused["results"][0]
    assert reused["reused"] and table["ref"] != first["ref"]
    assert (first["product_ref"], table["product_ref"]) == ("p1", "p2")
    assert first["table_facts"] == table["table_facts"]
    assert not group("b", "new_alias", 2).get("reused")
    revoke_source(app, sid, "source:orders:v1")
    with pytest.raises(Denied):
        group("c", "t", 1)
