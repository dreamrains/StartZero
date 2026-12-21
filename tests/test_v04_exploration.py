"""Fourth batch. Exercise registered methods, receipts and reusable children."""
import pandas as pd
import pytest

from test_v04_reshape import session
from data_kratos.analysis import _methods
from data_kratos.contracts.errors import Invalid
from data_kratos.evidence.read_api import read_members
from data_kratos.storage.api import read_execution


def compute(method, data, **params):
    frame = pd.DataFrame(data, dtype=object)
    fn = _methods.get(method)
    args = fn.validate(dict(input="t", **params), {"t": frame})
    return fn.run(args, frame, {"ref": "source:t:v1"})


def test_save_and_reuse_features_and_rank_before_cut(app):
    sid, run = session(app, "date,area,store,x\n2026-01-01,E,A,8\n2026-01-02,E,A,8\n2026-01-01,E,B,12\n2026-01-02,E,C,12\nbad,W,,\n")
    packet = run("derive.features@1", formulas=[
        dict(name="month", op="date", part="month", column="date"),
        dict(name="tier", op="bin", column="x", cuts=[8, 12], labels=["low", "mid", "high"]),
        {"name": "paid", "op": "if", "where": {"column": "x", "operator": "ge", "value": 8},
         "then": {"column": "x"}, "else": {"value": 0}}], save_as="指标")
    ref = packet["results"][0]["ref"]
    rows = read_members(app.store, sid, ref)["rows"]
    assert [r[-3:] for r in rows] == [["2026-01", "mid", 8]]*2 + [["2026-01", "high", 12]]*2 + [[None]*3]
    for args in [{}, dict(limit=1)]:
        p = run("aggregate.groups@1", ref, group_by=["area", "store"],
                aggregations=[dict(name="total", op="SUM", column="paid"), dict(op="SIZE")],
                share=dict(measure="total", within=["area"]), order_by=[dict(column="rank")], **args)
        rows = read_members(app.store, sid, p["results"][0]["ref"])["rows"]
        assert rows[0] == ["E", "A", 16, 2, 40, .4, 1]
        if not args:
            assert [r[-1] for r in rows] == [1, 2, 2, None]
            assert rows[-1][1:4] == [None, None, 1]
        effects = read_execution(app.store, p["execution_id"])["receipt"]["effects"]
        assert effects["partitions"][0]["input_rows"] == [1, 2, 3, 4]


@pytest.mark.parametrize("op", ["MEAN", "NUNIQUE", "RATIO_OF_SUMS"])
def test_share_rejects_nonadditive(op):
    spec = dict(name="amount", op=op, column="x")
    if op == "RATIO_OF_SUMS":
        spec["denominator"] = "qty"
    with pytest.raises(Invalid):
        compute("aggregate.groups@1", {"x": [30, 20], "qty": [1, 4]}, group_by=[],
                aggregations=[spec], share=dict(measure="amount", within=[]))

def series(values, days=None, **args):
    days = days or list(range(1, len(values)+1))
    return compute("analyze.series@1", dict(day=[f"2026-01-{d:02d}" for d in days], value=values),
                   date_column="day", value_column="value", **args)


def test_series_original_scan_precision_lag_and_sorted_members():
    result = series(list(range(15, 0, -1)), list(range(15, 0, -1)))
    s = result.stats["series"][0]
    assert s["slope"] == 1 and s["r_squared"] == 1
    assert s["autocorrelation"][0] == {"lag": 1, "pairs": 14, "correlation": 1}
    assert s["statistics"] == dict(min=1, max=15, mean=8, std=4.3205)
    assert result.effects["ordered_input_rows"] == list(range(15, 0, -1))
    assert result.table["change"].tolist() == [None]*3 + [3]*9 + [None]*3
    assert result.table["lag_value"].tolist() == [None] + list(range(1, 15))
    assert result.table["rolling_mean"].tolist() == [None, None] + list(range(2, 15))


def test_sparse_days_are_not_observation_lags_and_zero_is_real():
    args = ([3, 5, 7], [1, 2, 5])
    observations = series(*args, window=2)
    days = series(*args, window=2, window_unit="days")
    assert observations.stats["series"][0]["slope"] == 2
    assert observations.stats["series"][0]["equal_intervals"] is False
    assert observations.table.iloc[-1]["rolling_mean"] == 6
    assert days.table.iloc[-1]["rolling_mean"] is None
    assert days.table.iloc[-1]["rolling_n"] == 1
    zero = series([0, 0, 1, 3], window=2).table.iloc[2]
    assert zero["change"] == 2 and zero["change_pct"] is zero["over_10pct"] is None
    constant = series([9]*15).stats["series"][0]
    assert constant["slope"] == 0 and constant["p_value"] is constant["candidate_lag"] is None
    assert series([1, None, 2]).stats["series"][0]["slope"] is None
    assert series([2, 3], [1, 1]).stats["series"][0]["duplicate_timestamps"] == 1
    with pytest.raises(Invalid):
        series([2, 3], [1, 1], window_unit="days")


def test_series_keeps_entity_boundaries_and_unknown_unit():
    data = dict(who=["a", "b", "a", None, "b"], day=["2026-01-01"]*4+["bad"],
                val=[1, 10, 3, 100, None], currency=["元", "元", "USD", "元", "元"])
    r = compute("analyze.series@1", data, entity="who", date_column="day", value_column="val",
                unit_column="currency", window=2)
    assert r.table["lag_value"].tolist() == [None, 1, None]
    assert r.table["rolling_mean"].isna().all() and r.stats["statistics_unit"] is None
    assert r.stats["excluded"] == 2 and "statistics" not in r.stats["series"][0]

def test_funnel_adjacent_not_cumulative_order_and_independent_groups():
    data = dict(u=["a", "a", "b", "b", "c", "c", "a", "a"], e=list("ABBAABAC"),
                d=[f"2026-01-0{i}" for i in [1, 2, 1, 2, 1, 3, 1, 3]], g=list("xxxxxxxy"))
    args = dict(entity="u", event="e", steps=list("ABC"), group="g")
    ordered = compute("analyze.funnel@1", data, **args, time="d", window_hours=24)
    assert ordered.table["count"].tolist() == [3, 1, 1, 3, 1, None, None, None, None]
    assert [s["input_rows"] for s in ordered.effects["steps"][:3]] == [[1, 4, 5], [2], [8]]
    unordered = compute("analyze.funnel@1", data, **args)
    assert unordered.table["count"].tolist()[:3] == [3, 3, 1]
    with pytest.raises(Invalid):
        compute("analyze.funnel@1", data, **args, window_hours=24)


def test_funnel_missing_zero_counts_and_column_means():
    counts = compute("analyze.funnel@1", dict(step=list("BAA"), n=[4, 6, 4]), event="step", count="n")
    assert counts.stats["inferred_order"] and counts.table["count"].tolist() == [10, 4]
    assert counts.table.iloc[1]["step_ratio"] == .4
    zeros = compute("analyze.funnel@1", dict(step=list("AB"), n=[0, 0]), event="step", count="n", steps=list("ABC"))
    assert zeros.table["count"].tolist() == [0, 0, None] and zeros.table["from_first"].isna().all()
    rates = compute("analyze.funnel@1", dict(A=[1, .8], B=[.45, None]), rates=["A", "B"])
    assert rates.table["count"].isna().all() and rates.table["valid"].tolist() == [2, 1]
    assert rates.table.iloc[1]["step_ratio"] == .5
    for invalid in [-.1, .9, 1.1]:
        with pytest.raises(Invalid):
            compute("analyze.funnel@1", dict(A=[.8], B=[invalid]), rates=["A", "B"])


def test_shared_numeric_columns_retain_positions_and_each_methods_missing_policy():
    # The same input rows may be excluded, rejected, or paired depending on the method.
    raw = ["0", None, "bad", "inf", "4"]
    trend = series(raw)
    assert trend.effects["ordered_input_rows"] == [1, 5]
    assert trend.effects["excluded"]["invalid_or_missing_value"] == [2, 3, 4]
    for bad in ("inf", "bad"):
        with pytest.raises(Invalid, match="非数值或非有限值"):
            compute("analyze.funnel@1", dict(step=list("AB"), n=[3, bad]), event="step", count="n")
    with pytest.raises(Invalid, match="不是数值列"):
        series(["001", "002"])

    window = dict(start="2026-01-01", end="2026-01-01")
    metrics = [dict(name=s, metric_column="a", denominator_column="b", aggregation="ratio_of_sums",
                    ratio_scope=s) for s in ("full", "paired", "columns")]
    results = compute("compare.periods@2", dict(day=["2026-01-01"] * 5, a=raw, b=[2, 3, 0, 5, None]),
                      date_column="day", period_a=window, period_b=window, metrics=metrics)
    full, paired, separate = [m["period_a"] for m in results.stats["metrics"]]
    assert full["metric"] == dict(rows_total=5, valid=2, missing=1, non_numeric=1, nonfinite_excluded=1,
                                  zeros=1, sum=4)
    assert full["value"] is None
    assert (paired["paired_rows"], paired["value"], paired["denominator_sum"]) == (1, 0, 2)
    assert (separate["value"], separate["denominator_sum"], separate["known_ratio"]) == (.4, 10, 0)


def test_cohort_maturity_exclusion_union_and_event_scope():
    data = dict(u=["a", "a", "a", "b", None, "b"], e=["x", "y", None, "z", "x", "z"],
                d=["2025-12-01", "2025-12-01", "2026-02-01", "2026-01-01", None, "bad"])
    r = compute("analyze.cohort@1", data, entity="u", time="d", event="e")
    assert r.table["active"].tolist() == [1, 0, 1, 1, 0, None]
    assert r.table["mature"].tolist() == [True]*5 + [False]
    assert r.effects["cells"][0] == [dict(entity="a", input_rows=[1, 2])]
    assert r.stats["excluded"] == 2 and r.stats["reasons"] == dict(missing_entity=1, invalid_time=2)
    with pytest.raises(Invalid):
        compute("analyze.cohort@1", data, entity="u", time="d", event="absent")

def contribution(values, groups, dates, op="sum", **extras):
    data = dict(x=values, g=groups, d=[f"2026-01-{i:02d}" for i in dates])
    if "units" in extras:
        data["u"] = extras.pop("units")
        extras["unit_column"] = "u"
    params = dict(date_column="d", metric_column="x", dimension="g", aggregation=op,
                  period_a=dict(start="2026-01-01", end="2026-01-01"),
                  period_b=dict(start="2026-01-02", end="2026-01-02"))
    return compute("decompose.change@1", data, **{**params, **extras})


def test_mix_changes_overall_mean_while_both_group_means_stay_flat():
    r = contribution([10, 10, 40, 10, 40, 40], list("AABABB"), [1]*3+[2]*3, "mean")
    assert r.stats["period_a"]["value"] == 20 and r.stats["period_b"]["value"] == 30
    assert r.stats["total_change"] == 10 and r.stats["total_change_pct"] == 50
    assert r.table["contribution"].tolist() == pytest.approx([10/3, 20/3])
    assert r.table["weight_a"].tolist() == [2/3, 1/3]
    lost = contribution([10, 20, 10], list("ABA"), [1, 1, 2], "mean")
    assert lost.table.iloc[1]["state"] == "lost" and lost.table.iloc[1]["value_b"] is None
    assert lost.table.iloc[1]["weight_b"] == 0 and lost.table.iloc[1]["contribution"] == -2.5
    assert sum(lost.table["contribution"]) == -5


def test_total_overlap_members_and_unit_proof_limited_to_change():
    r = contribution([40, 20, 40, 100, None], list("ABACC"), [1, 1, 2, 4, 2],
                     period_b=dict(start="2026-01-02", end="2026-01-03"), units=["元"]*3+["USD", None])
    # Keep every observed member in the union, including the member with
    # an unavailable amount. Its outside-window amount cannot fill the gap.
    assert r.table["contribution"].tolist() == [0, -20, None]
    assert r.table.iloc[2]["state"] == "unknown"
    assert r.stats["members"]["unknown"] == 1 and r.stats["members"]["residual"] == 0
    assert r.stats["daily_change"] == -40 and r.stats["total_change"] == -20
    assert r.stats["period_b"]["excluded"] == 1 and r.effects["outside"] == [4]
    assert [c.get("unit") for c in r.stats["calculations"]] == ["元", None, None]
    mixed = contribution([10, 5], ["a", "b"], [1, 2], units=["元", "美元"])
    assert mixed.stats["total_change"] is None and mixed.table["contribution"].isna().all()
    overlap = contribution([0, 1, -1], list("ABC"), [1, 2, 2],
                           period_b=dict(start="2026-01-01", end="2026-01-02"))
    assert overlap.effects["overlap"] == [1] and overlap.stats["total_change"] == 0
    assert overlap.stats["total_change_pct"] is None and overlap.table["contribution_pct"].isna().all()
    assert overlap.table["contribution"].tolist() == [0, 1, -1]
    empty = contribution([3, None], list("AB"), [1, 2])
    assert empty.stats["total_change"] is None and empty.table.iloc[0]["state"] == "unknown"

def test_group_period_identity_and_global_currency_check():
    data = dict(d=["2026-01-01", "2026-01-01", "2026-01-02", "2026-01-02", "2026-01-03"],
                store=["A", "A", "A", None, "B"], cost=[30, 20, 18, 0, 100], orders=[1, 4, 2, 0, 10],
                currency=["元", "元", "元", "元", "USD"], other=["元"]*5)
    args = dict(group_by=["store"], date_column="d", metric_column="cost",
                period_a=dict(start="2026-01-01", end="2026-01-01"),
                period_b=dict(start="2026-01-02", end="2026-01-02"))
    result = compute("compare.groups@1", data, **args, aggregation="ratio_of_sums", denominator_column="orders")
    assert result.table.iloc[0].tolist() == ["A", 2, 2, 50, 5, 10, 1, 1, 18, 2, 9, -1, -.1]
    assert result.table.iloc[1]["b_value"] is None and result.effects["outside"] == [5]
    money = dict(aggregation="sum", source_unit_columns={"cost": "currency"})
    assert compute("compare.groups@1", data, **args, **money).stats["unit"] == "元"
    ratio = dict(aggregation="ratio_of_sums", denominator_column="orders",
                 formula_unit_columns={"cost": "currency", "orders": "other"})
    assert compute("compare.groups@1", data, **args, **ratio).stats["unit"] == "无量纲"
    data["currency"][3] = "USD"
    for rule in [money, ratio]:
        result = compute("compare.groups@1", data, **args, **rule)
        assert result.table["a_value"].isna().all() and result.table["b_rows"].tolist() == [1, 1]
    with pytest.raises(Invalid):
        compute("compare.groups@1", data, **args, aggregation="sum", source_unit_columns={"other": "currency"})


def test_registered_daily_parent_entity_windows_and_download_are_reusable(app):
    sid, run = session(app, "day,x\n2026-01-03,9\n2026-01-01,1\n2026-01-01,2\n2026-01-04,7\n")
    parent = run("resample.calendar@1", frequency="day", op="SUM", date_column="day", value="x")["results"][0]["ref"]
    packet = run("analyze.series@1", parent, date_column="start", value_column="value", window_unit="days",
                 window=2, save_as="两日均值", formats=["csv","xlsx"])
    ref = packet["results"][0]["ref"]
    rows = read_members(app.store, sid, ref)["rows"]
    assert [r[6] for r in rows] == [None, None, 8]
    group = run("aggregate.groups@1", ref, group_by=[], aggregations=[dict(op="MEAN", column="rolling_mean")])
    assert read_members(app.store, sid, group["results"][0]["ref"])["rows"] == [[8]]

def test_conditional_null_is_not_else_and_numeric_zero_is_preserved():
    rule = {"name": "offset", "op": "if", "where": {"all": [
        dict(column="paid", operator="eq", value=True), dict(column="n", operator="gt", value=0)]},
        "then": {"column": "fee"}, "else": {"value": 0}}
    r = compute("derive.features@1", dict(paid=[True, False, None, True], n=[1, 2, 1, 1],
                                         fee=[0, 12, 10, None]), formulas=[rule])
    assert r.table["offset"].tolist() == [0, 0, None, None]
    f = r.stats["formulas"][0]
    assert [f[k] for k in ("true_count", "false_count", "undecided", "valid")] == [2, 1, 1, 2]
    assert r.effects["offset"]["undecided_rows"] == [3]


def test_feature_selection_keeps_grouped_operands_through_equal_values_and_replacement(app):
    from data_kratos.runtime.api import replace_source_version

    sid, run = session(app, "team,planned,actual,loss\na,12,12,2\nb,10,10,1\n")
    for version in (1, 2):
        if version == 2:
            replace_source_version(app, sid, "orders", "orders.csv",
                                   b"team,planned,actual,loss\nb,17,10,1\na,12,7,2\n", 1)
        origin = f"source:orders:v{version}"
        grouped = run("aggregate.groups@1", origin, group_by=["team"], aggregations=[
            dict(op="SUM", name=c, column=c) for c in ("actual", "planned", "loss")])["results"][0]
        rule = {"op": "if", "name": "chosen", "where": dict(column="team", operator="eq", value="b"),
                "then": {"column": "planned"}, "else": {"column": "actual"}}
        selected = run("derive.features@1", grouped["ref"], formulas=[rule])["results"][0]
        basis = selected["metric_basis"]
        assert basis["measures"][0]["then"] == {"column": "planned"}
        assert basis["measures"][0]["else"] == {"column": "actual"}
        assert basis["column_sources"]["actual"] == basis["column_sources"]["planned"] == [origin]
        assert basis["column_sources"]["chosen"] == [origin]
        assert "team" not in basis["column_sources"]
        final = run("derive.columns@1", selected["ref"], formulas=[
            dict(name="net", op="difference", left="chosen", right="loss"),
            dict(name="old", op="difference", left="actual", right="loss")])["results"][0]
        rows = read_members(app.store, sid, final["ref"])["rows"]
        assert {r[0]: r[-2:] for r in rows} == (
            {"a": [10, 10], "b": [9, 9]} if version == 1 else {"a": [5, 5], "b": [16, 9]})
        assert final["metric_basis"]["column_sources"]["old"] == [origin]
        assert final["metric_basis"]["column_sources"]["net"] == [origin]


def test_conditional_sources_include_both_branches_but_row_choices_follow_the_predicate(app):
    from data_kratos.runtime import _tools, api

    sid, run = session(app, "team,amount\na,10\nb,10\n")
    source = "source:orders:v1"
    second = api.upload_source(app, sid, "other.csv", b"team,amount\na,10\nb,11\n")["ref"]
    gate = api.upload_source(app, sid, "gate.csv", b"team,amount\na,0\nb,1\n")["ref"]
    attempt = dict(session_id=sid, attempt_id="att_table", request_id="req_table", facts={})
    parent = None
    for name, ref in (("original", source), ("replacement", second), ("flag", gate)):
        grouped = run("aggregate.groups@1", ref, group_by=["team"], aggregations=[
            dict(op="SUM", name=name, column="amount")])["results"][0]["ref"]
        if parent is None:
            parent = grouped
            continue
        joined = _tools.run_analysis(app, attempt, dict(mode="method", method="join.tables@1",
            inputs=[dict(name="x", ref=parent), dict(name="y", ref=grouped)],
            args=dict(left="x", right="y", how="inner", keys=["team"])), "join_" + name)
        parent = joined["results"][0]["ref"]

    rule = {"name": "chosen", "op": "if", "where": dict(column="flag", operator="eq", value=1),
            "then": {"column": "replacement"}, "else": {"column": "original"}}
    packet = run("derive.features@1", parent, formulas=[
        rule, {**rule, "name": "zero", "else": {"value": 0}},
        {**rule, "name": "always", "where": dict(column="flag", operator="ge", value=0)}])
    selected = packet["results"][0]
    sources = selected["metric_basis"]["column_sources"]
    assert sources["chosen"] == sources["always"] == [gate, second, source]
    assert sources["zero"] == [gate, second]
    rows = read_members(app.store, sid, selected["ref"])["rows"]
    assert {r[0]: r[-3:] for r in rows} == {"a": [10, 0, 10], "b": [11, 11, 11]}
    effects = read_execution(app.store, packet["execution_id"])["receipt"]["effects"]
    assert [rows[i-1][0] for i in effects["chosen"]["true_rows"]] == ["b"]
    assert len(effects["always"]["true_rows"]) == 2
    # A label made by binning has no registered grouped input of its own.
    bins = run("derive.features@1", parent, formulas=[
        dict(name="tier", op="bin", column="flag", cuts=[1], labels=["low", "high"])])["results"][0]
    unknown = run("derive.features@1", bins["ref"], formulas=[
        {**rule, "where": dict(column="tier", operator="eq", value="high")}])["results"][0]
    basis = unknown["metric_basis"]
    assert "chosen" not in basis["column_sources"] and basis["measures"][0]["where"]["column"] == "tier"
    assert basis["source"] == bins["ref"] and basis["column_sources"]["original"] == [source]


def test_gap_locations_follow_group_keys_and_keep_zero_separate(app):
    sid, run = session(app, "area,day,n,d\nb,1,4,0\na,2,0,5\nb,1,3,0\na,1,1,2\n")
    grouped = run("aggregate.groups@1", group_by=["area", "day"], aggregations=[
        dict(op="SUM", name="num", column="n"), dict(op="SUM", name="den", column="d")])
    result = run("derive.columns@1", grouped["results"][0]["ref"],
                 formulas=[dict(name="rate", op="percentage", left="num", right="den")])["results"][0]
    rows = read_members(app.store, sid, result["ref"])["rows"]
    gap, = result["table_facts"]["gaps"]
    assert gap["groups"] == [{"area": "b", "day": 1}]
    assert gap["rows_1based"] == [rows.index(["b", 1, 7, 0, None]) + 1]
    assert ["a", 2, 0, 5, 0] in rows and "分母为零" in gap["reason"]


def test_condition_gaps_distinguish_unknown_predicate_unavailable_column_and_intentional_null(app):
    sid, run = session(app, "code,n,qty\na,0,22\nb,,14\nc,1,\nd,1,0\n")
    result = run("derive.features@1", formulas=[{
        "name": "selected", "op": "if", "where": dict(column="n", operator="eq", value=1),
        "then": dict(column="qty"), "else": dict(value=None)}])["results"][0]
    assert [r[-1] for r in read_members(app.store, sid, result["ref"])["rows"]] == [None, None, None, 0]
    assert "分箱" not in result["scope"] and "星期" not in result["scope"]
    gaps = result["table_facts"]["gaps"]
    assert [g["rows_1based"] for g in gaps] == [[2], [3]]
    assert "条件" in gaps[0]["reason"] and "qty" in gaps[1]["reason"]
    assert all("groups" not in g for g in gaps)


def test_derived_gap_past_preview_is_citable_reviewable_and_reopens(app):
    import json
    from conftest import final, handoff, last_packet, tool, verdict
    from data_kratos.app import create_app
    from data_kratos.read.api import read_answer
    from data_kratos.runtime import api

    sid = api.open_session(app)
    raw = "ref,n,d\n" + "same,5,10\n"*36 + "same,2,0\n"*4 + "same,,1\n"
    ref = api.upload_source(app, sid, "ratios.csv", raw.encode())["ref"]

    def answer(_):
        table, summary = last_packet(app.transport.sent, "calc")["results"]
        assert table["returned"] < 37
        zero, absent = table["table_facts"]["gaps"]
        assert zero["rows_1based"] == [37, 38, 39] and zero["count"] == 4
        assert absent["rows_1based"] == [41] and "n" in absent["reason"]
        detail = read_members(app.store, sid, summary["ref"])["data"]["effects"]
        assert detail["columns"]["share"]["unknown_input_rows"]["分母为零"] == [37, 38, 39, 40]
        keys = [k for k in table["inline_facts"] if ":gap" in k]
        return final(handoff("\n\n".join(keys), dict(kind="table", ref="p1")))

    app.transport.steps[:] = [
        lambda _: tool("calc", "run_analysis", mode="method", method="derive.columns@1",
                       inputs=[dict(name="t", ref=ref)], args=dict(input="t", formulas=[
                           dict(name="share", op="percentage", left="n", right="d")])),
        answer, lambda _: verdict("b1", "b2")]
    turn = api.submit_request(app, sid, "计算占比，说明没法算的行及原因")
    assert turn["delivery"] == "full", turn
    review = json.loads(app.transport.sent[-1]["body"]["messages"][-1]["content"])
    table = next(e for e in review["evidence"] if e["kind"] == "table")
    assert set(table["expanded_facts"]) == {"gap1", "gap2"}
    assert table["table_facts"]["gaps"][1]["rows_1based"] == [41]
    cold = create_app(app.store.root, app.config_dir, transport=app.transport)
    body = read_answer(cold, sid, turn["answer_id"])["body"]
    assert "第 41 行" in body and "4 行" in body and "例如" in body and "分母为零" in body


def test_incomplete_condition_reports_the_actual_fields_without_choosing_a_branch():
    rule = {"name": "selected", "op": "if", "column": "id", "then": {"column": "n"},
            "where": {"column": "id", "operator": "eq", "value": 1}}
    data = dict(id=[1, 2], n=[4, 8])
    with pytest.raises(Invalid, match="缺少 else，多出 column"):
        compute("derive.features@1", data, formulas=[rule])
    rule.pop("column")
    with pytest.raises(Invalid, match="缺少 else"):
        compute("derive.features@1", data, formulas=[rule])
    rule["else"] = {"value": None}
    with pytest.raises(Invalid) as error:
        compute("derive.features@1", data, formulas=[{k: v for k, v in rule.items() if k != "op"}])
    assert error.value.path == ["args", "formulas", 0, "op"]
    assert compute("derive.features@1", data, formulas=[rule]).table["selected"].tolist() == [4, None]


def test_nested_business_formula_preserves_missing_refund_and_parent_positions(app):
    sid, run = session(app, "gross,refund,fee\n100,10,5\n100,,5\n100,0,5\n")
    subtotal = run("derive.columns@1", formulas=[dict(name="after", op="difference", left="gross", right="refund")])
    net = run("derive.columns@1", subtotal["results"][0]["ref"],
              formulas=[dict(name="net", op="difference", left="after", right="fee")])
    assert [r[-1] for r in read_members(app.store, sid, net["results"][0]["ref"])["rows"]] == [85, None, 95]


def test_lag_with_entity_download_reopens_in_same_order_after_restart(app):
    import csv
    import io

    import openpyxl
    from conftest import final, handoff, tool, verdict
    from data_kratos.app import create_app
    from data_kratos.read.api import read_answer, result_file
    from data_kratos.runtime import api

    sid = api.open_session(app)
    src = api.upload_source(app, sid, "stores.csv", b"day,store,x\n2026-02-02,A,8\n2026-02-01,B,6\n2026-02-01,A,2\n")
    app.transport.steps[:] = [
        lambda _: tool("rolling", "run_analysis", mode="method", method="analyze.series@1",
                       inputs=[dict(name="t", ref=src["ref"])],
                       args=dict(input="t", date_column="day", value_column="x", entity="store", window=2,
                                 formats=["csv", "xlsx"], save_as="移动均值")),
        lambda _: final(handoff("分店移动均值表。[[p1]]", dict(kind="table", ref="p1"))),
        lambda _: verdict("b1")]
    result = api.submit_request(app, sid, "按门店做滞后和两条移动均值。")
    aid = result["answer_id"]
    cold = create_app(app.store.root, app.config_dir)
    ref = read_answer(cold, sid, aid)["products"][0]
    csv_data = result_file(cold, sid, ref, "csv", aid)["data"].decode("utf-8-sig")
    assert [r["input_row"] for r in csv.DictReader(io.StringIO(csv_data))] == ["3", "1", "2"]
    xlsx = result_file(cold, sid, ref, "xlsx", aid)["data"]
    book = openpyxl.load_workbook(io.BytesIO(xlsx), read_only=True)
    try:
        rows = list(book.active.values)[1:]
        assert [(r[0], r[1], r[4], r[6]) for r in rows] == [("A", 3, None, None), ("A", 1, 2, 5), ("B", 2, None, None)]
    finally:
        book.close()


def test_date_extrema_and_single_observation_correlations(app):
    data = {"day": ["2025/01/02", None, "2025/01/01"], "x": [3, 4, 2]}
    for op in ("MIN", "MAX"):
        with pytest.raises(Invalid, match="resample.calendar"):
            compute("aggregate.groups@1", data, group_by=[], aggregations=[dict(op=op, column="day")])
    _, run = session(app, "day,x,y\n2025/01/02,3,7\n2025/01/01,2,4\n")
    metrics = [dict(op="PEARSON", column="x", other="y")]
    daily = run("aggregate.groups@1", calendar=dict(column="day", period="day"), aggregations=metrics)
    table, summary = daily["results"]
    assert all(row[-1] is None for row in table["preview"])
    assert any("最多 1 对" in text for text in table["inline_facts"].values())
    assert "group_by=[]" in summary["stats"]["limits"][0]
    total = run("aggregate.groups@1", group_by=[], aggregations=metrics)["results"][0]
    assert "undefined_measures" not in total["metric_basis"]
    assert total["preview"][0][0] == pytest.approx(1)


def test_pearson_uses_its_own_input_pairs_and_parent_calendar(app):
    sid, run = session(app, "d,x,y\n2026-01-01,1,3\n2026-01-02,11,13\n2026-02-01,2,2\n"
                       "2026-02-02,12,12\n2026-03-01,3,1\n2026-03-02,13,11\n")
    method = "aggregate.groups@1"
    metrics = [dict(op="PEARSON", column="x", other="y")]
    daily = run(method, group_by=[], aggregations=metrics, pair_date="d")["results"][0]
    assert daily["preview"][0][0] == pytest.approx(73 / 77)
    daily_calc, = daily["metric_basis"]["calculations"].values()
    assert daily_calc["centered_products"] == dict(means=["7", "7"], positive=6, negative=0, zero=0, sum="146")
    assert "6 个不同日期" in next(iter(daily["inline_facts"].values()))
    assert "同一行两列组成一对" in daily["inline_facts"]["[[p1:calc1]]"]
    monthly = run(method, calendar=dict(period="month", column="d"), aggregations=[
        dict(name="x", op="SUM", column="x"), dict(name="y", op="MEAN", column="y")])["results"][0]
    packet = run(method, monthly["ref"], group_by=[], aggregations=metrics)
    table = packet["results"][0]
    assert table["preview"] == [[-1]]
    fact = next(iter(table["inline_facts"].values()))
    assert sum(fact in r.get("inline_facts", {}).values() for r in packet["results"]) == 1
    assert "按月汇总表" in fact and "有效 3 对" in fact and "PEARSON(SUM(x), MEAN(y))" in fact
    assert "同一条直线" in fact and "同一月窗口" in fact
    monthly_calc, = table["metric_basis"]["calculations"].values()
    assert monthly_calc["centered_products"] == dict(means=["14", "7"], positive=0, negative=2, zero=1, sum="-4")
    assert "不改变 Pearson 相关" in fact
    assert table["metric_basis"]["pair_scope"]["constant_valid_counts"] == {"x": 2, "y": 2}
    assert "日期不全" in fact
    basis = table["metric_basis"]
    assert basis["source"] == monthly["ref"]
    assert basis["pair_scope"]["coverage"]["included_dates"] == ["2026-01-01", "2026-03-02"]
    assert read_execution(app.store, packet["execution_id"])["receipt"]["effects"]["groups"][0]["input_rows"] == [1, 2, 3]
    transformed = run("transform.table@1", monthly["ref"], steps=[
        dict(op="rename", columns={"d": "period", "x": "revenue"}),
        dict(op="filter", where=dict(column="revenue", operator="ge", value=14))])["results"][0]
    derived = run("derive.columns@1", transformed["ref"], formulas=[
        dict(op="sum", left="revenue", right="y", name="added")])["results"][0]
    child = run(method, derived["ref"], group_by=[], aggregations=[
        dict(op="PEARSON", column="revenue", other="added")])["results"][0]
    scope = child["metric_basis"]["pair_scope"]
    assert scope["origin"] == monthly["ref"] and scope["subset"] and scope["date_column"] == "period"
    assert child["metric_basis"]["source"] == derived["ref"]
    assert "SUM(x)" in next(iter(child["inline_facts"].values()))


def test_pair_direction_uses_only_jointly_valid_values_and_each_columns_own_mean(app):
    _, run = session(app, "x,y\n0.1,400\n0.2,600\n0.3,500\n,5000\n88,\n")
    packet = run("aggregate.groups@1", group_by=[], aggregations=[dict(op="PEARSON", column="x", other="y")])
    table = packet["results"][0]
    calc, = table["metric_basis"]["calculations"].values()
    assert calc["valid"] == 3 and calc["missing"] == 2
    assert calc["centered_products"] == dict(means=["1/5", "500"], positive=1, negative=0, zero=2, sum="10")
    assert "离均差乘积之和为 10" in table["inline_facts"]["[[p1:centered1]]"]


def test_equal_row_counts_do_not_justify_equal_denominators(app):
    _, run = session(app, "g,x,y\na,1,1\na,2,3\nb,3,4\nb,4,\nc,5,3\nc,6,9\n")
    method = "aggregate.groups@1"
    grouped = run(method, group_by=["g"], aggregations=[
        dict(name="sx", op="SUM", column="x"), dict(name="my", op="MEAN", column="y")])["results"][0]
    paired = run(method, grouped["ref"], group_by=[], aggregations=[
        dict(op="PEARSON", column="sx", other="my")])["results"][0]
    assert paired["metric_basis"]["pair_scope"]["constant_valid_counts"] == {"sx": 2}
    observation = next(iter(paired["inline_facts"].values()))
    assert "PEARSON" in observation and "不改变" not in observation


def test_resampled_and_multi_key_parent_do_not_invent_single_month_members(app):
    _, run = session(app, "d,g,x,y\n2026-01-01,A,1,3\n2026-01-02,B,2,4\n2026-03-01,A,3,5\n")
    table = run("resample.calendar@1", date_column="d", frequency="month", op="SUM", value="x")["results"][0]
    pairs = run("aggregate.groups@1", table["ref"], group_by=[], aggregations=[
        dict(op="PEARSON", column="value", other="rows")])["results"][0]
    assert pairs["metric_basis"]["pair_scope"]["grain"] == "month"
    assert "1 个无记录桶" in next(iter(pairs["inline_facts"].values()))
    grouped = run("aggregate.groups@1", group_by=["g"], calendar=dict(column="d", period="month"),
                  aggregations=[dict(name=c, column=c, op="SUM") for c in ("x","y")])["results"][0]
    for parent, expected in [(grouped["ref"], "group"), (run("transform.table@1", grouped["ref"],
            steps=[dict(op="select", columns=["d", "x", "y"])])["results"][0]["ref"], "row")]:
        result = run("aggregate.groups@1", parent, group_by=[], aggregations=[
            dict(op="PEARSON", column="x", other="y")])["results"][0]
        assert result["metric_basis"]["pair_scope"]["grain"] == expected
        unit = "同一组的两个值" if expected == "group" else "同一行两列"
        assert unit in next(iter(result["inline_facts"].values()))


def test_equal_group_correlations_do_not_imply_one_common_line(app):
    _, run = session(app, "g,x,y\na,0,3\na,1,4\nb,0,1\nb,1,2\nc,0,2\nc,1,4\n")
    packet = run("aggregate.groups@1", group_by=["g"], aggregations=[dict(op="PEARSON", column="x", other="y")],
                 order_by=[dict(column="g", direction="desc")])
    table, summary = packet["results"]
    assert table["preview"] == [["c", 1], ["b", 1], ["a", 1]]
    observation = summary["stats"]["limits"][0]
    assert "2 种斜率、3 种截距" in observation
    assert "（2，2）（1，1）（1，3）" in observation


def test_pearson_preserves_unit_steps_above_float_integer_precision():
    for offset in (10**16, 10**17):
        report = compute("aggregate.groups@1", dict(x=[offset + i for i in range(3)], y=[1, 2, 3]),
                         group_by=[], aggregations=[dict(op="PEARSON", column="x", other="y")])
        calc = report.table.attrs["metric_basis"]["calculations"]["PEARSON(x, y)"]
        assert calc["value"] == 1
        assert calc["observed_line"] == dict(slope="1", intercept=str(1 - offset))
        assert calc["centered_products"] == dict(means=[str(offset + 1), "2"], positive=2,
                                                 negative=0, zero=1, sum="2")


def test_strict_reverse_order_does_not_establish_perfect_pearson():
    def paired(y):
        report = compute("aggregate.groups@1", dict(x=[1, 2, 3], y=y), group_by=[],
                         aggregations=[dict(op="PEARSON", column="x", other="y")])
        return report.table.attrs["metric_basis"]["calculations"]["PEARSON(x, y)"]
    assert paired([3, 2, 0])["value"] > -1
    assert paired([3, 2, 1])["exact_linear"] is True
    assert paired([3, 2, 1])["observed_line"] == {"slope": "-1", "intercept": "4"}
    assert paired([2, 2.25, 2.5])["observed_line"] == {"slope": "1/4", "intercept": "7/4"}
    assert "observed_line" not in paired([3, 2, 1.000000001])
    assert paired([3, 2, 1.000000001])["exact_linear"] is False


def test_pair_scope_excludes_invalid_operands_without_dropping_undated_pairs():
    data = dict(day=["2026-01-01", "2026-01-02", "2026-01-02", None], x=[None, 1, 1, 1], y=[5, 4, 3, 2])
    report = compute("aggregate.groups@1", data, group_by=[], pair_date="day",
                     aggregations=[dict(op="PEARSON", column="x", other="y")])
    calc = report.table.attrs["metric_basis"]["calculations"]["PEARSON(x, y)"]
    assert calc["valid"] == 3 and calc["value"] is None and "常量" in calc["reason"]
    assert calc["pair_dates"] == dict(distinct=1, undated=1, range=["2026-01-02"] * 2)
    assert report.effects["groups"][0]["aggregations"]["PEARSON(x, y)"]["excluded_input_rows"] == [1]
    with pytest.raises(Invalid, match="pair_date"):
        compute("aggregate.groups@1", data, group_by=[], pair_date="day", aggregations=[dict(op="SIZE")])


def test_equal_column_means_do_not_imply_equal_adjacent_members(app):
    for csv, expected in [("0.8,0.6,0\n0,0,0.4", [1, 0]), ("0.8,0,0\n0,0.6,0.4", [0, 1])]:
        _, run = session(app, "d1,d2,d3\n" + csv + "\n")
        result = run("compare.columns@1", metrics=[dict(column=c) for c in ("d1", "d2", "d3")], zeros="exclude")
        summary = result["results"][1]
        stats = summary["stats"]
        assert stats["common_rows"] == 0
        assert [row["value"] for row in stats["columns"]] == [.8, .6, .4]
        for i, (change, n) in enumerate(zip(stats["adjacent"], expected, strict=True), 1):
            assert change["common_rows"] == n and change["same_members"] == bool(n)
            assert change["left_only"] == change["right_only"] == 1 - n
            assert f"共同入选 {n} 行" in summary["inline_facts"][f"[[{summary['product_ref']}:members{i}]]"]


def category_change(**override):
    data = dict(side=[1, 1, 2, 2, 3], g=list("甲乙甲丙外"), x=[10, 3, 7, 2, 99], u=["元"]*4+["角"])
    args = dict(category_column="side", category_a=1, category_b=2, metric_column="x",
                aggregation="sum", dimension="g", unit_column="u")
    data.update(override.pop("data", {}))
    return compute("decompose.change@1", data, **{**args, **override})


def test_category_change_union_and_direction(app):
    result = category_change()
    a, b = (result.stats[k] for k in ("period_a", "period_b"))
    assert (a["category"], a["value"], b["category"], b["value"]) == (1, 13, 2, 9)
    assert result.stats["total_change"] == -4 and result.stats["contribution_denominator"] == 4
    assert "daily_change" not in result.stats and "overlap_days" not in result.stats["coverage"]
    assert result.table["contribution_pct"].tolist() == [-75, -75, 50]
    assert result.effects["groups"] == [dict(a=[1], b=[3]), dict(a=[2], b=[]), dict(a=[], b=[4])]
    assert result.effects["outside"] == [5]
    reverse = category_change(category_a=2, category_b=1)
    assert reverse.table.set_index("group")["contribution"].to_dict() == {"甲": 3, "乙": 3, "丙": -2}
    sid, run = session(app, "side,g,x\nA,a,10\nA,b,3\nB,a,7\nB,c,2\nC,z,99\n")
    pack = run("decompose.change@1", category_column="side", category_a="A", category_b="B",
               metric_column="x", aggregation="sum", dimension="g")
    rows = read_members(app.store, sid, pack["results"][0]["ref"])["rows"]
    assert [row[-2] for row in rows] == [-3, -3, 2]
    assert read_execution(app.store, pack["execution_id"])["receipt"]["effects"]["outside"] == [5]


def test_category_change_unknown_and_true_zero():
    zero = category_change(data=dict(x=[10, 0, 7, 3, 9]))
    assert zero.stats["total_change"] == 0 and zero.table["contribution_pct"].isna().all()
    assert zero.table["contribution"].tolist() == [-3, 0, 3]
    partial = category_change(data=dict(g=list("甲乙甲丙外"), x=[None, 3, 7, 2, 99]))
    member = partial.table.set_index("group").loc["甲"]
    assert member["state"] == "unknown" and member["value_a"] is None and member["contribution"] is None
    assert partial.effects["excluded_a"] == [1]
    for data in (dict(x=[10, 3, None, None, 99]), dict(u=["元", "元", "角", "元", "元"])):
        bad = category_change(data=data)
        assert bad.stats["total_change"] is None and bad.table["contribution"].isna().all()


@pytest.mark.parametrize("args", [dict(category_a=True), dict(category_b=1), dict(category_b="2"),
                                   dict(category_a=None), dict(period_a={}), dict(date_column="g"),
                                   dict(aggregation="mean"), dict(category_a=[])])
def test_category_change_rejects_ambiguous_sides(args):
    with pytest.raises(Invalid):
        category_change(**args)


def test_whole_row_distinct_preserves_typed_values_and_nulls():
    result = compute("transform.table@1", dict(order=["a"]*5, x=[1, True, "1", 1, None], note=[None]*5),
                     steps=[dict(op="distinct_rows")])
    assert result.effects["output_input_rows"] == [1, 2, 3, 5]
    assert result.effects["steps"][0]["duplicates"] == [dict(input_row=4, kept_input_row=1)]
    assert list(result.table.columns) == ["order", "x", "note"]
