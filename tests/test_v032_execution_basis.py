"""Execution scope, series coverage and chart reuse on independent input variants."""
from __future__ import annotations

import json
from datetime import date, timedelta

import pandas as pd
import pytest

from conftest import bound, context, final, handoff, last_packet, tool, verdict
from data_kratos.analysis import _aggregate
from data_kratos.analysis.api import execute
from data_kratos.contracts.table_facts import table_facts
from data_kratos.evidence.read_api import execution_receipt, read_members, read_ref
from data_kratos.publication.api import _item_coverage, _review_index, apply_verdict, parse_verdict
from data_kratos.read.api import request_answer
from data_kratos.runtime import _tools
from data_kratos.runtime.api import open_session, replace_source_version, submit_request, upload_source


def aggregate(frame, specs, keys=(), **options):
    params = _aggregate.validate(dict(input="t", group_by=list(keys), aggregations=specs, **options), {"t": frame})
    return _aggregate.aggregate(params, frame, {"ref": "source:observations:v1"})


def test_dates_custom_operations_and_access_are_separate(app):
    sid = open_session(app)
    upload_source(app, sid, "orders.csv", b"id,x,y\na,1,3\nb,2,2\nc,3,1\n")
    code = """
emit_value('literal', 1, label='association', parents=['unused'])
df = data('orders')
emit_table('custom', df.to_dict("list"), parents=['orders'])
emit_table('ragged', {"a": [1], "b": []})
emit_chart('plot', 'custom', 'line', 'id', 'y')
emit_value('r', df.x.corr(df.y), parents=['custom'])
emit_value('start', '2025-04-10')
emit_value('stop', '2025-04-11 14:00:00')
emit_value('invalid', '2025-04-31')
emit_value('rate', 42, denominator='start')
emit_table('bad', df, parents=['unknown'])
"""
    inputs = bound(app, sid)
    upload_source(app, sid, "other.csv", b"z\n1\n")
    inputs.append({**bound(app, sid, "other")[0], "name": "unused"})
    packet = execute(app, context(sid), {"mode": "python", "code": code}, inputs)
    custom, plot, r, start, stop = [q for q in packet["results"] if q["kind"] != "stdout"]
    assert "未读取" in packet["failed"][0]["message"]
    assert r["value"] == pytest.approx(-1)
    assert custom["execution_basis"] == r["execution_basis"] == {
        "operation": "custom", "read_before_emit": [inputs[0]["ref"]]}
    assert "metric_basis" not in custom and plot["data_ref"] == custom["ref"]
    assert (start["value_type"], stop["value_type"], stop["value"]) == ("date", "datetime", "2025-04-11T14:00:00")
    assert [item["name"] for item in packet["failed"]] == ["literal", "ragged", "invalid", "rate", "bad"]


def test_python_units_follow_verified_operands_and_chart_axis_not_bound_labels(app):
    from data_kratos.runtime.api import confirm_source_description

    sid = open_session(app)
    upload_source(app, sid, "orders.csv", b"k,x,y\na,1,2\nb,2,1\n")
    ref = "source:orders:v1"
    confirm_source_description(app, sid, ref, 0, {"grain": "事件", "columns": {
        "x": {"meaning": "金额", "unit": "元"}, "y": {"meaning": "时长", "unit": "秒"}}})
    attempt = {**context(sid), "question": "按原单位核实", "facts": {}}
    code = """df = data('s')
emit_value('seconds', int(df['y'].sum()))
emit_table('direct',df)
emit_chart('verified','direct','bar','k','y',unit='元')
emit_value('cost',3,unit='元')
emit_table('made',df[['k','y']].rename(columns={'y':'x'}))
emit_chart('unverified','made','bar','k','x',unit='元')"""
    packet = _tools.run_analysis(app, attempt, dict(mode="python", inputs=[dict(name="s", ref=ref)], code=code), "unit")
    seconds, direct, verified, cost, made, unverified = [r for r in packet["results"] if r["kind"] != "stdout"]
    assert seconds["value"] == cost["value"] == 3
    assert seconds["unit"] == verified["chart"]["unit"] == "秒"
    assert direct["column_units"] == {"x": "元", "y": "秒"}
    assert (cost["unit"], cost["unit_declared"]) == ("", "元")
    assert "column_units" not in made and "unit" not in unverified["chart"]
    assert read_ref(app.store, sid, direct["ref"])["data"]["column_units"] == direct["column_units"]
    assert read_ref(app.store, sid, cost["ref"])["data"]["unit"] == ""

    # Check the relation graph separately. Raw source IDs are not result vetoes
    # in a normal review. Only the two host-checked results use it as an operand.
    from data_kratos.publication.api import _propagate_rejection
    views = {x["ref"]: read_ref(app.store, sid, x["ref"], load=False)
             for x in (seconds, direct, verified, cost, made, unverified)}
    rejected = {ref}
    _propagate_rejection({"views": views, "evidence": []}, rejected)
    assert rejected == {ref, seconds["ref"], direct["ref"], verified["ref"]}


def test_standard_table_reuse_survives_rename_and_version_change(app):
    sid = open_session(app)
    for version, amount in enumerate(("0.2", "0.5"), 1):
        raw = f"k,x,n,extra\na,0.1,1,5\na,{amount},2,7\n".encode()
        if version == 1:
            upload_source(app, sid, "orders.csv", raw)
        else:
            replace_source_version(app, sid, "orders", "orders.csv", raw, 1)
        attempt = {**context(sid, f"attempt{version}"), "facts": {}}
        source = bound(app, sid)[0]["ref"]

        def step(method, item, **params):
            result = _tools.run_analysis(app, attempt, dict(
                mode="method", method=method, inputs=[item], args=dict(input=item["name"], **params)), method)
            table = result["results"][0]
            assert result["next_input"] == dict(name="t", ref=table["ref"])
            return result["next_input"]

        group = step("aggregate.groups@1", dict(name="t", ref=source), group_by=["k"],
                     aggregations=[dict(op="SUM", name=c, column=c) for c in ("x", "n", "extra")])
        renamed = step("transform.table@1", group, steps=[
            dict(op="select", columns=["k", "x", "n"]), dict(op="rename", columns={"x": "amount"})])
        computed = step("derive.columns@1", renamed, formulas=[
            dict(op="ratio", left="amount", right="n", name="per")])
        result = read_ref(app.store, sid, computed["ref"])
        assert result["parents"] == [renamed["ref"]]
        assert result["data"]["rows"] == [["a", 0.3 * version, 3, 0.1 * version]]
        assert result["data"]["metric_basis"]["column_sources"] == {
            "amount": [source], "n": [source], "per": [source]}
        if version == 1:
            mixed = _tools.run_analysis(app, attempt, dict(mode="python", inputs=[computed], code="""
emit_table('copy', {'amount':[0.3]})
emit_chart('plot', 't', 'bar', 'k', 'per')
emit_value('manual', sum([1, 2]))
df = data('t')
emit_value('actual', df['per'].max())
"""), "mixed")
            assert [fail["name"] for fail in mixed["failed"]] == ["copy", "manual"]
            chart, actual = [item for item in mixed["results"] if item["kind"] != "stdout"]
            assert chart["data_ref"] == computed["ref"]
            assert actual["execution_basis"] == {"operation": "custom", "read_before_emit": [computed["ref"]]}
            assert actual["value"] == 0.1
            receipt = execution_receipt(app.store, sid, mixed["execution_id"])["receipt"]
            assert receipt["reads"] == ["t"] and len(receipt["failed_members"]) == 2


def test_explicit_ratio_computes_from_two_registered_values_without_reinterpreting_legacy_calls(app):
    sid = open_session(app)
    upload_source(app, sid, "orders.csv", b"part,whole\n0.1,0.3\n0.2,0.6\n")
    code = """
df = data('orders')
emit_value('部分', int(round(df['part'].sum()*100)))
emit_value('合计', int(round(df['whole'].sum()*100)))
emit_ratio('占比', '部分', '合计')
emit_value('old', 30, denominator='合计')
emit_value('empty', 0)
emit_ratio('invalid','部分','empty')
emit_ratio('absent','部分','later')
emit_value('day','2026-06-12')
emit_ratio('date','day','合计')
emit_ratio('zero','empty','部分')
"""
    packet = execute(app, context(sid), {"mode":"python","code":code}, bound(app, sid))
    assert [r["name"] for r in packet["failed"]] == ["invalid", "absent", "date"]
    top, base, ratio, legacy, empty, day, zero = [r for r in packet["results"] if r["kind"] == "value"]
    assert ratio["value"] == 1/3 and zero["value"] == 0 and legacy["value"] == 30
    assert ratio["numerator"] == dict(ref=top["ref"], value=30)
    assert ratio["denominator"] == legacy["denominator"] == dict(ref=base["ref"], value=90)
    assert "numerator" not in legacy
    view = read_ref(app.store, sid, ratio["ref"])
    assert view["parents"] == [top["ref"], base["ref"]]
    assert view["meta"]["calculations"][0]["formula"] == f"30 / 90 = {1/3}"
    assert list(ratio["inline_facts"].values()) == [f"30 / 90 = {1/3}"]


def test_independent_example_and_period_amounts(app):
    sid = open_session(app)
    example = execute(app, context(sid), dict(mode="python", code="emit_value('example', 6 / 2)"), [])
    assert example["results"][-1]["value"] == 3
    assert example["results"][-1]["execution_basis"]["read_before_emit"] == []
    upload_source(app, sid, "orders.csv", b"day,paid\n2026-01-01,12.49\n2026-01-02,1.88\n")
    for version in (1, 2):
        report = execute(app, context(sid, call=f"compare{version}"), dict(mode="method",
            method=f"compare.periods@{version}", args=dict(input="orders", date_column="day",
                period_a=dict(start="2026-01-01", end="2026-01-01"),
                period_b=dict(start="2026-01-02", end="2026-01-02"), metric_column="paid", aggregation="sum")),
            bound(app, sid))
        summary = next(r for r in report["results"] if r["kind"] == "summary")
        assert summary["stats"]["difference"] == -10.61


def test_correlations_and_ratio_use_operands_not_a_display_name_or_equal_value():
    subset = pd.DataFrame({"x": [1, 2, 3, 6], "y": [4, 3, 2, None], "z": [10, 9, 8, 7], "w": [None]*4})
    table, _, effects = aggregate(subset, [
        dict(op="PEARSON", column="x", other="y", name="y against z"),
        dict(op="PEARSON", column="y", other="z"),
        dict(op="PEARSON", column="w", other="x"),
        dict(op="RATIO_OF_SUMS", column="x", denominator="x", name="y per x"),
        dict(op="RATIO_OF_SUMS", column="y", denominator="x")])
    assert list(table)[:2] == ["PEARSON(x, y)", "PEARSON(y, z)"]
    assert table.iloc[0].tolist() == [-1, 1, None, 1, None]
    assert "y per x" not in table
    metrics = effects["groups"][0]["aggregations"]
    assert metrics["PEARSON(x, y)"]["excluded_input_rows"] == [4]
    assert metrics["PEARSON(w, x)"]["valid"] == 0
    assert metrics["RATIO_OF_SUMS(y, x)"]["denominator_sum"] == 6
    assert metrics["RATIO_OF_SUMS(y, x)"]["numerator_sum"] == 9
    assert metrics["RATIO_OF_SUMS(y, x)"]["known_ratio"] == 1.5
    assert metrics["RATIO_OF_SUMS(y, x)"]["full_denominator_sum"] == 12

    orders = pd.DataFrame({"paid": [10, None], "orders": [2, 8]})
    ratio = dict(name="每单", op="RATIO_OF_SUMS", column="paid", denominator="orders")
    result, _, effects = aggregate(orders, [ratio])
    details = effects["groups"][0]["aggregations"]["每单"]
    assert result.iloc[0, 0] is None
    assert (details["known_ratio"], details["denominator_sum"], details["full_denominator_sum"]) == (5, 2, 10)
    by_column, _, _ = aggregate(orders, [{**ratio, "ratio_scope": "columns"}])
    assert by_column.iloc[0, 0] == 1


def test_complete_windows_before_ranking_and_correction_is_not_a_whole_table_claim():
    dates = pd.date_range("2024-01-01", "2024-04-02")
    frame = pd.DataFrame({"time": dates, "v": [1]*31 + [4]*29 + [2]*31 + [7]*2})
    calendar = dict(column="time", period="month")
    specs = [dict(op="SUM", column="v", name="s")]
    mixed, _, _ = aggregate(frame, specs, ["time"], calendar=calendar)
    exact, _, e = aggregate(frame, specs, ["time"], calendar={**calendar, "coverage": "complete"})
    assert mixed.s.min() == 14 and exact.s.min() == 31
    assert e["incomplete"][0]["input_rows"] == [92, 93]
    ranked, _, _ = aggregate(frame, specs, ["time"], calendar={**calendar, "coverage": "complete"},
                              order_by=[dict(column="s", direction="asc", nulls="last")], limit=2)
    assert ranked.s.tolist() == [31, 62]
    for table, allow in ((mixed, False), (exact, True)):
        basis = table.attrs["metric_basis"]
        facts = table_facts(list(table), table.values.tolist(), basis)
        item = dict(id="E1", kind="table", metric_basis=basis, table_facts=facts)
        issues = _review_index([], [item])["incompatible"]
        assert ("observation" in issues["E1.down1"]) == allow
    blocks = [dict(id="b1", text="Every month fell. February increased.", refs=[], cites=[])]
    prepared = dict(blocks=blocks, broken_blocks=[], evidence=[], standalone=[], items=[], file_gaps={},
                    resolve={}, incompatible={"E1.down1": {"claim": "falls"}})
    verdict = dict(verdicts=[dict(id="b1", action="limit", text="February increased.", reason="counterexample")],
                   conflicts={"E1.down1": ["b1"]}, missing=[])
    assert apply_verdict(prepared, parse_verdict(json.dumps(verdict)))["blocks"][0]["text"] == "February increased."


@pytest.mark.parametrize(("n", "count"), [(10000, 8), (10001, 9)])
def test_tail_measure_crosses_batch_and_order_does_not_hide_the_counterexample(n, count):
    columns = [str(i) for i in range(count)]
    basis = {"group_by": ["date"], "measures": [{"name": c, "op": "SUM"} for c in columns]}
    header = [f"ignore{i}" for i in range(34)] + columns + ["date"]
    start = date(1998, 1, 1)
    rows = [[0]*34 + [1]*(count-1) + [int(i >= 2048), (start + timedelta(days=i)).isoformat()] for i in range(n)]
    facts = table_facts(header, rows[::-1], basis)
    assert set(facts["columns"]) == set(columns)
    metric = facts["columns"][columns[-1]]
    assert not facts["calendar"]["ordered"]
    assert metric["first_rise_rows"] == [n - 2047, n - 2048]
    assert metric["equal"] == n - 2 and metric["rises"] == 1 and metric["min_ties"] == 2048
    assert "columns" not in table_facts(header, rows)
    from_chart = table_facts(header, rows, selection={"x": "date", "y": [columns[-1]], "group": None})
    assert from_chart["columns"][columns[-1]]["rises"] == 1


def test_missing_repeated_and_grouped_periods_do_not_create_false_comparisons():
    basis = dict(group_by=["region", "date"], calendar={"column": "date", "period": "day"},
                 measures=[dict(name="y", op="SUM")])
    rows = [["a", "2024-01-03", 6], ["b", "2024-01-02", 8], ["a", "2024-01-01", 1],
            ["b", "2024-01-02", 3], ["a", "2024-01-04", None], ["a", "2024-01-05", -1]]
    a, b = table_facts(["region", "date", "y"], rows, basis)["series"]
    assert a["calendar"]["unrepresented_days"] == 1
    assert a["columns"]["y"]["first_rise_rows"] == [3, 1]
    assert a["columns"]["y"]["comparable"] == 1
    assert b["duplicate_keys"] == 1 and "falls" not in b["columns"]["y"]


def test_scaled_table_and_chart_rebind_only_when_needed_and_scalar_projection(app, monkeypatch):
    sid = open_session(app)
    def source(last):
        return ("bucket,v,other\n" + "".join(f"all,{i},{i}\n" for i in range(0, 900, 100))
                + f"all,{last},900\nall,,\nall,bad,bad\n").encode()
    upload_source(app, sid, "orders.csv", source(900))
    def run(attempt, name, ref, recompute=False, **params):
        return _tools.run_analysis(app, {**context(sid, attempt), "facts": {}}, dict(mode="method", method=name,
            inputs=[{"name": "r", "ref": ref}], args=dict(input="r", **params), recompute=recompute), "call")
    calls = []
    original = _aggregate.aggregate
    def track(*args):
        calls.append(1)
        return original(*args)
    monkeypatch.setattr(_aggregate, "aggregate", track)
    for version, expected in ((1, 45), (2, 46)):
        if version == 2:
            replace_source_version(app, sid, "orders", "orders.csv", source(1000), 1)
        attempt = f"attempt{version}"
        converted, summary = run(attempt, "convert.types@1", "source:orders", conversions=[
            dict(column=c, target_type="numeric", on_error="null", sum_divisor=100) for c in ("v", "other")])["results"]
        scaled = summary["inline_facts"][f"[[{summary['product_ref']}:scaled1]]"]
        assert scaled == (f"`v` 有效 10 行，合计 {expected * 100}，除以 100 后为 {expected}，"
                          "该除数不作用于明细，仅为已知小计，全范围金额未知")
        params = dict(group_by=["bucket"], aggregations=[
            dict(op="SUM", name=c, column=c, divisor=100) for c in ("v", "other")])
        def group(who, **opts):
            return run(who, "aggregate.groups@1", converted["ref"], **params, **opts)
        first = group(attempt)
        assert first["results"][0]["preview"] == [["all", expected, 45]]
        for who, y in ((attempt, "v"), (attempt, "v"), (attempt+"other", "other")):
            result = group(who, chart=dict(kind="bar", x="bucket", y=y))
            table, _, chart = result["results"]
            assert result["reused"]
            assert chart["data_ref"] == table["ref"] and chart["chart"]["y"] == y
            assert read_members(app.store, sid, table["ref"])["rows"] == [["all", expected, 45]]
            assert read_ref(app.store, sid, chart["ref"])["parents"] == [table["ref"]]
            effects = execution_receipt(app.store, sid, result["execution_id"])["receipt"]["effects"]
            assert effects["groups"][0]["aggregations"]["v"]["valid"] == 10
        fresh = group(attempt + "fresh", recompute=True)
        assert not fresh.get("reused") and fresh["execution_id"] != first["execution_id"]
        execution = execution_receipt(app.store, sid, fresh["execution_id"])
        assert execution["inputs"][0]["result_id"] == converted["ref"]
        assert execution["receipt"]["recompute"] and execution["receipt"]["runtime"] == "in-process"
        assert fresh["results"][0]["preview"] == first["results"][0]["preview"]
    assert len(calls) == 4
    for metrics, ok in (([dict(op="SIZE")], True), (params["aggregations"], False)):
        packet = run("scalar", "aggregate.groups@1", converted["ref"], group_by=[], aggregations=metrics)
        assert "results" in packet, packet
        scalar = packet["results"][0]
        ref = scalar["ref"]
        view = read_ref(app.store, sid, ref)
        assert _item_coverage(app.store, {"kind": "value"}, view, None, [ref])[0] is ok
        assert _item_coverage(app.store, {"kind": "chart"}, view, None, [ref])[0] is False


def test_equal_totals_do_not_authorize_another_source_label(app):
    from data_kratos.publication.api import parse_candidate, prepare_candidate, review_messages

    sid = open_session(app)
    attempt = {**context(sid), "question": "求春季合计", "facts": {"data_seen": True}}
    for name in ("winter", "spring"):
        src = upload_source(app, sid, name + ".csv", b"amount\n123456789\n")
        packet = _tools.run_analysis(app, attempt, dict(mode="method", method="convert.types@1",
            inputs=[dict(name="t", ref=src["ref"])], args=dict(input="t", conversions=[
                dict(column="amount", target_type="numeric", on_error="null", sum_divisor=100)])), name)
        assert "1234567.89" in next(iter(packet["results"][1]["inline_facts"].values()))
    attempt["facts"]["candidate"] = parse_candidate(
        "source:spring:v1：[[p2:scaled1]]\n\nsource:spring:v1：[[p4:scaled1]]\n<!--claims:new-->")
    prepared = prepare_candidate(app.store, sid, attempt)
    assert prepared["broken_blocks"] == ["b1"]
    assert prepared["blocks"][1]["refs"] == [packet["results"][1]["ref"]]
    basis = json.loads(review_messages(app.store, sid, prepared, attempt)[1]["content"])
    entry, = [e for e in basis["evidence"] if e.get("expanded_facts")]
    assert entry["sources"] == ["source:spring:v1"]
    assert "other_registered_sources" not in entry
    assert all("source:winter:v1" not in e["sources"] for e in basis["evidence"])

    attempt["facts"]["candidate"] = parse_candidate(handoff(
        "春季已知小计 [[p2:scaled1]]", dict(kind="summary", ref="p2")))
    prepared = prepare_candidate(app.store, sid, attempt)
    wrong = json.loads(review_messages(app.store, sid, prepared, attempt)[1]["content"])
    wrong_entry, = [e for e in wrong["evidence"] if e.get("expanded_facts")]
    assert wrong_entry["sources"] == ["source:winter:v1"]
    assert prepared["blocks"][0]["refs"] == [wrong_entry["ref"]] != [entry["ref"]]
    # The reviewer caught the citation but invented the cause. Keep this
    # counterexample visible. A verbatim ruling does not make its reason true.
    decision = dict(verdicts=[dict(id="b1", action="remove", reason="引用了冬季")], missing=["未提供春季数据"])
    result = apply_verdict(prepared, decision)
    assert not result["blocks"] and result["gaps"] == decision["missing"]
    decision["missing"].append("其他独立缺项")
    assert apply_verdict(prepared, decision)["gaps"] == decision["missing"]
    decision["missing"][0] = "[b1] 未执行春季换算"
    bound_gap, unrelated = apply_verdict(prepared, decision)["gaps"]
    assert bound_gap == decision["missing"][0] and unrelated == "其他独立缺项"


def test_actual_model_call_shape_rebinds_axes_and_input_name(app):
    sid = open_session(app)
    upload_source(app, sid, "orders.csv", b"g,x,y\na,1,2\na,2,4\nb,2,1\nb,1,2\n")
    packet = _tools.run_analysis(app, {**context(sid), "facts": {}}, {
        "mode": "method", "method": "aggregate.groups@1", "inputs": [{"name": "t", "ref": "source:orders"}],
        "args": {"input": "t", "group_by": ["g"],
                 "aggregations": [dict(op="SIZE"), dict(name="wrong", op="PEARSON", column="x", other="y")],
                 "chart": dict(x="g", y="wrong", kind="bar"),
                 "order_by": [dict(column="wrong", direction="asc", nulls="last")]}}, "calc")
    table, _, chart = packet["results"]
    assert table["preview"] == [["b", 2, -1], ["a", 2, 1]]
    assert chart["chart"]["y"] == table["columns"][-1] == "PEARSON(x, y)"
    assert chart["data_ref"] == table["ref"]


def test_cutoff_preserves_tied_primary_keys_and_measure_specific_exclusions():
    frame = pd.DataFrame({"k": ["b", "a", "a", "c"], "u": [3, 3, None, 1], "v": [None, 5, 2, 3]})
    frame.attrs["column_units"] = {"u": "grams"}
    table, _, effects = aggregate(frame, [dict(name="n", op="SUM", column="u", divisor=1000),
                                         dict(name="other", op="COUNT", column="v")], ["k"], limit=1,
                                  order_by=[dict(column="n", direction="desc", nulls="last"),
                                            dict(column="k", direction="asc", nulls="last")])
    basis = table.attrs["metric_basis"]
    assert basis["input_units"] == {"u": "grams"} and "n" not in table.attrs["column_units"]
    assert basis["coverage"]["ranking"] == dict(column="n", boundary=0.003, omitted_equal=1)
    assert effects["groups"][0]["aggregations"]["n"]["excluded_input_rows"] == [3]
    assert effects["groups"][0]["aggregations"]["other"]["valid"] == 2


def test_tail_uses_inclusive_calendar_and_excludes_incomplete_windows_even_with_extra_rows():
    dates = ["2024-02-23", "2024-02-24", "2024-02-24", "2024-02-26", "2024-02-27",
             "2024-02-28", "2024-02-29", "2024-03-25", "2024-03-26", "2024-03-27",
             "2024-03-28", "2024-03-29", "2024-03-30", "2024-03-31"]
    t, _, e = aggregate(pd.DataFrame({"t": dates}), [dict(op="SIZE")], ["t"],
                        calendar=dict(column="t", period="month", last_days=6, coverage="complete"))
    assert list(t.iloc[0]) == ["2024-03-26", "2024-03-31", 6, 6, 6, 6]
    assert e["source_dates"] == ["2024-02-23", "2024-03-31"]
    assert e["included_dates"] == ["2024-03-26", "2024-03-31"]
    assert e["outside_window"] == [1, 8]
    assert e["incomplete"][0]["observed"] == 5
    assert e["groups"][0]["input_rows"] == [9, 10, 11, 12, 13, 14]


@pytest.mark.parametrize(("last", "expected"), [(900, 45), (1000, 46)])
def test_converted_sum_expands_in_official_body_and_matches_chart_readback(app, last, expected):
    sid = open_session(app)
    source = ("g,amount\n" + "".join(f"all,{i}\n" for i in range(0, 900, 100))
              + f"all,{last}\nall,\nall,bad\n")
    upload_source(app, sid, "orders.csv", source.encode())

    def plot(_):
        converted = last_packet(app.transport.sent, "convert")["results"][0]
        return tool("plot", "run_analysis", mode="method", method="aggregate.groups@1",
                    inputs=[{"name": "t", "ref": converted["ref"]}],
                    args=dict(input="t", group_by=["g"],
                              aggregations=[dict(name="yuan", op="SUM", column="amount", divisor=100)],
                              chart=dict(kind="bar", x="g", y="yuan")))

    def draft(_):
        packet = last_packet(app.transport.sent, "plot")
        assert packet["results"][0]["preview"] == [["all", expected]]
        summary = last_packet(app.transport.sent, "convert")["results"][1]
        assert summary["cite"] == "[[p2]]"
        quality = next(key for key in summary["inline_facts"] if ":conversion" in key)
        scaled = "[[p2: scaled1]]" if last == 900 else "[[p2:scaled1]]"
        return final(handoff(f"{scaled} 元。{quality}。[[p3]] [[p5]]",
                             dict(kind="table", ref="p3"),
                             dict(kind="chart", ref="p5", chart_kind="bar", block="b1")))

    app.transport.steps[:] = [
        lambda _: tool("convert", "run_analysis", mode="method", method="convert.types@1",
                       inputs=[{"name": "t", "ref": "source:orders:v1"}],
                       args=dict(input="t", conversions=[dict(column="amount", target_type="numeric",
                                                              on_error="null", sum_divisor=100)])),
        plot, draft, lambda _: verdict("b1")]
    run = submit_request(app, sid, "amount 单位是分，给出可计算金额的合计（元）和柱状图。")
    stored = request_answer(app, sid, run["request_id"])
    assert str(expected * 100) in stored["blocks"][0]["text"]
    assert f"后为 {expected}，该除数不作用于明细，仅为已知小计，全范围金额未知" in stored["blocks"][0]["text"]
    assert "原缺失 1 行，转换成功 10 行，失败 1 行，其中新增缺失 1 行" in stored["body"]
    table, _, chart = last_packet(app.transport.sent, "plot")["results"]
    assert chart["ref"] in stored["products"] and table["ref"] in stored["products"]
    parent = read_ref(app.store, sid, chart["ref"])["meta"]["data_ref"]
    assert read_members(app.store, sid, parent)["rows"] == [["all", expected]]


def test_calendar_already_supplies_time_key_without_losing_other_groups(app):
    sid = open_session(app)
    upload_source(app, sid, "orders.csv", b"g,d,y\na,2025-01-02,1\nb,2025-01-02,2\na,2025-01-02,3\n")
    params = dict(input="orders", calendar=dict(column="d", period="day"),
                  aggregations=[dict(op="SUM", column="y", name="v")], chart=dict(x="d", y="v", kind="line"))
    def run(**changes):
        return execute(app, context(sid), {"mode": "method", "method": "aggregate.groups@1",
                                           "args": {**params, **changes}}, bound(app, sid))
    daily = run()
    assert daily["results"][0]["preview"][0][-1] == 6
    for group in ([], ["d"]):
        assert run(group_by=group)["execution_id"] == daily["execution_id"]
    split = run(group_by=["g"], chart=dict(x="d", y="v", group="g", kind="bar"))
    assert [row[-1] for row in split["results"][0]["preview"]] == [4, 2]
    assert split["results"][0]["metric_basis"]["group_by"] == ["d", "g"]


def test_actual_source_dates_are_not_inferred_from_the_week_boundaries():
    data = pd.DataFrame({"d": ["2026-01-01", "2026-01-02"]})
    table, _, effects = aggregate(data, [dict(op="SIZE")], calendar=dict(column="d", period="week"))
    assert table.d.tolist() == ["2025-12-29"]
    assert effects["source_dates"] == effects["included_dates"] == list(data.d)
    assert effects["groups"][0]["first_observed"] == "2026-01-01"
    assert effects["groups"][0]["last_observed"] == "2026-01-02"
    rows = [[i, i**2] for i in range(200)]
    assert "columns" not in table_facts(["x", "y"], rows)
    selected = table_facts(["x", "y"], rows, selection={"x": "x", "y": ["y"], "group": None})
    assert selected["columns"]["y"]["max"] == [199, 39601]


def test_follow_up_review_receives_the_user_unit_for_the_exact_reused_conversion(app):
    from data_kratos.evidence.read_api import origin_question
    from data_kratos.storage.api import read_execution

    sid = open_session(app)
    upload_source(app, sid, "orders.csv", b"order_id,amount\n010,900\n011,bad\n")
    question = "可用实付合计（分换元），保行转换。"
    app.transport.steps[:] = [
        lambda _: tool("convert", "run_analysis", mode="method", method="convert.types@1",
                       inputs=[{"name": "t", "ref": "source:orders:v1"}],
                       args=dict(input="t", conversions=[dict(column="amount", target_type="numeric",
                                                              on_error="null", sum_divisor=100)])),
        lambda _: final(handoff("可用金额 9 元。[[p1]]", dict(kind="table", ref="p1"))),
        lambda _: verdict("b1")]
    done = submit_request(app, sid, question)
    packet = last_packet(app.transport.sent, "convert")
    ref = packet["results"][0]["ref"]
    ex = read_execution(app.store, packet["execution_id"])
    assert origin_question(app.store, sid, ex, {}) is None
    assert origin_question(app.store, sid, ex, {ex["inputs"][0]["source_id"]: "source:orders:v2"}) is None
    assert origin_question(app.store, open_session(app), ex, {}) is None
    app.transport.steps[:] = [
        lambda _: tool("read", "inspect", kind="answer", ref=done["answer_id"]),
        lambda _: final(handoff(f"010 原值 900 分，折合 9 元。[{ref}]", dict(kind="table", ref=ref))),
        lambda _: verdict("b1")]
    result = submit_request(app, sid, "在刚才的转换表核对 010 号的金额。")
    assert result["executions"] == 0 and result["review"] == "passed"
    basis = json.loads(app.transport.sent[-1]["body"]["messages"][-1]["content"])
    assert [e.get("origin_question") for e in basis["executions"]] == [question]
