"""V02-09 经正常登记方法验证行列、分组口径和派生血缘。"""

from contextlib import closing
import csv
import io
import sqlite3

from conftest import final, last_packet, tool
from test_v02_cleaning import SAMPLES, run, upload, write_receipt

from data_kratos.analysis.api import search_methods, signature
from data_kratos.app import create_app
from data_kratos.clients.web import Web
from data_kratos.evidence.read_api import read_ref
from data_kratos.runtime.api import confirm_source_description, open_session, revoke_source, submit_request

TRANSFORM, GROUP, DERIVE = "transform.table@1", "aggregate.groups@1", "derive.columns@1"
METRICS = [{"name": "size", "op": "SIZE"}, {"name": "count", "op": "COUNT", "column": "amount"},
           {"name": "unique", "op": "NUNIQUE", "column": "amount"}, {"name": "total", "op": "SUM", "column": "amount"},
           {"name": "mean", "op": "MEAN", "column": "amount"}, {"name": "minimum", "op": "MIN", "column": "amount"},
           {"name": "maximum", "op": "MAX", "column": "amount"}]


def table(record):
    return record["products"]["table"]


def stats(record):
    return record["products"]["summary"]["data"]


def clean_source(app, session, ref, policy="null"):
    return run(app, session, ref, "convert.types@1", {"conversions": [
        {"column": "amount", "target_type": "numeric", "on_error": policy},
        {"column": "stamp", "target_type": "datetime", "format": "%Y-%m-%dT%H:%M:%S", "on_error": "null"},
    ]})


def test_clean_and_reuse_keep_unit_and_actual_percentage_scale(app):
    web, session = Web(app), open_session(app)
    src = upload(web, session, "payments.csv", b"paid,fee,prior\n20,5,29.9%\n,8,90%\n")["ref"]
    confirm_source_description(app, session, src, 0, {"grain": "订单", "columns": {
        "paid": {"unit": "元"}, "fee": {"unit": "元"}, "prior": {"unit": "%"}}})
    options = {"columns": ["paid"], "strategy": "drop"}
    first = run(app, session, src, "clean.missing@1", options)
    again = run(app, session, src, "clean.missing@1", options)
    assert again["execution"]["receipt"]["reused_from"] == first["execution"]["execution_id"]
    assert table(again)["data"]["column_units"] == {"paid": "元", "fee": "元", "prior": "%"}
    normal = run(app, session, table(again)["ref"], "convert.types@1", {"conversions": [
        {"column": "prior", "target_type": "percentage_to_float", "on_error": "null"}]})
    assert table(normal)["data"]["rows"][0][-1] == 0.299
    assert table(normal)["meta"]["column_units"]["prior"] == "比例小数"
    assert table(normal)["meta"]["calculations"][0]["unit"] == "比例小数"
    computed = run(app, session, table(normal)["ref"], DERIVE, {"formulas": [
        {"name": "net", "left": "paid", "right": "fee", "op": "difference"},
        {"name": "share", "left": "fee", "right": "paid", "op": "percentage"},
        {"name": "full", "left": "paid", "right": "paid", "op": "percentage"}]})
    assert table(computed)["data"]["rows"][0][-3:] == [15, 25, 100]
    assert table(computed)["meta"]["column_units"]["net"] == "元"
    renamed = run(app, session, table(computed)["ref"], TRANSFORM, {"steps": [
        {"op": "rename", "columns": {"share": "ratio_pct"}}]})
    summary = run(app, session, table(renamed)["ref"], GROUP, {"group_by": [], "aggregations": [
        {"name": k, "column": k, "op": "MEAN"} for k in ("prior", "ratio_pct", "full")]})
    points = run(app, session, table(summary)["ref"], DERIVE, {"formulas": [
        {"name": "pp", "left": "full", "right": "ratio_pct", "op": "percentage_points"},
        {"name": "mixed", "left": "ratio_pct", "right": "prior", "op": "percentage_points"}]})
    assert table(points)["data"]["rows"][0][-2:] == [75, -4.9]
    assert [c["formula"] for c in stats(points)["formulas"]] == [
        "`full` - `ratio_pct`", "`ratio_pct` - (`prior` × 100)"]
    ordered = run(app, session, table(summary)["ref"], "compare.columns@1", {"metrics": [
        {"column": k} for k in ("prior", "ratio_pct", "full")]})
    changes = stats(ordered)["adjacent"]
    assert [change["change_pp"] for change in changes] == [-4.9, 75]
    assert [change["difference"] for change in changes] == [-.049, .75]
    assert "75 个百分点" in ordered["products"]["summary"]["meta"]["inline_facts"]["change2"]
    assert "上列均值 × 100" in table(ordered)["meta"]["calculations"][1]["formula"]
    cold = create_app(app.store.root, app.config_dir)
    stored = read_ref(cold.store, session, table(points)["ref"])
    assert stored["meta"]["column_units"]["pp"] == "百分点"
    assert stored["meta"]["calculations"] == points["products"]["summary"]["meta"]["calculations"]


def test_conditional_rates_keep_operands_and_isolate_only_selected_unknowns(app):
    sid = open_session(app)
    ref = upload(Web(app), sid, "batches.csv", b"base,count,target,raw\n200,50,60%,0.8\n200,100,50%,0.5\n200,75,10%,0\n")["ref"]
    converted = run(app, sid, ref, "convert.types@1", {"conversions": [
        dict(column="target", target_type="percentage_to_float", on_error="null")]})
    parent = run(app, sid, table(converted)["ref"], DERIVE, {"formulas": [
        dict(name="share", op="percentage", left="count", right="base")]})
    branches = {"single": {"value": 0}, "mixed": {"column": "target"}, "uncertain": {"column": "raw"},
                "constant": {"value": 50}, "same": {"column": "share"}, "blank": {"value": None}}
    selected = run(app, sid, table(parent)["ref"], "derive.features@1", {"formulas": [
        {"name": name, "op": "if", "where": dict(column="count", operator="eq", value=50),
         "then": {"column": "share"}, "else": other} for name, other in branches.items()]})
    data = table(selected)["data"]
    assert [row[-6:] for row in data["rows"]] == [
        [25, .25, 25, 25, 25, 25], [0, .5, None, None, 50, None], [0, .1, 0, None, 37.5, None]]
    assert data["rate_scales"]["mixed"] == 1 and data["rate_scales"]["single"] == 100
    assert data["column_units"]["mixed"] == "比例小数" and data["column_units"]["uncertain"] == "%"
    assert stats(selected)["effects"]["uncertain"]["unscaled_rows"] == [2]
    gaps = table(selected)["meta"]["table_facts"]["gaps"]
    assert {g["column"]: g["rows_1based"] for g in gaps} == {"uncertain": [2], "constant": [2, 3]}
    assert all("尺度未明" in g["reason"] for g in gaps)
    assert "÷ 100" in stats(selected)["formulas"][1]["formula"]
    assert any("uncertain" in note and "尺度" in note for note in stats(selected)["limits"])
    totals = run(app, sid, table(selected)["ref"], DERIVE, {"formulas": [
        dict(name="amount_" + k, op="product", left="base", right=k) for k in branches]})
    assert [row[-6:] for row in table(totals)["data"]["rows"]] == [
        [50]*6, [0, 100, None, None, 100, None], [0, 20, 0, None, 75, None]]
    assert read_ref(app.store, sid, table(parent)["ref"])["data"]["rows"][0][-1] == 25


def test_registered_rates_scale_once_in_arithmetic_explanations_and_reuse(app):
    web, session = Web(app), open_session(app)
    src = upload(web, session, "cost.csv", b"paid,cost,target\n200,50,50%\n200,0,0%\n")["ref"]
    confirm_source_description(app, session, src, 0, {"grain": "一笔", "columns": {
        "paid": {"unit": "元"}, "cost": {"unit": "元"}}})
    converted = run(app, session, src, "convert.types@1", {"conversions": [
        dict(column="target", target_type="percentage_to_float", on_error="null")]})
    percent = run(app, session, table(converted)["ref"], DERIVE, {"formulas": [
        dict(name="share", left="cost", right="paid", op="percentage")]})
    result = run(app, session, table(percent)["ref"], DERIVE, {"formulas": [
        dict(name=op, op=op, left="share", right="target")
        for op in ("difference", "sum", "percentage_points", "ratio", "percentage", "relative_change")
    ] + [dict(name="amount", op="product", left="paid", right="share"),
         dict(name="inverse", op="ratio", left="target", right="share")]})
    data = table(result)["data"]
    assert data["rows"] == [[200, 50, .5, 25, -.25, .75, -25, .5, 50, -50, 50, 2],
                            [200, 0, 0, 0, 0, 0, 0, None, None, None, 0, None]]
    units = data["column_units"]
    assert [units[k] for k in ("share", "difference", "percentage_points", "ratio", "amount")] == [
        "%", "比例小数", "百分点", "无量纲", "元"]
    assert stats(result)["effects"]["columns"]["inverse"]["denominator_values"] == [.25, 0]
    formulas = {c["label"]: c["formula"] for c in table(result)["meta"]["calculations"]}
    assert formulas["amount"] == "`paid` × (`share` ÷ 100)"
    assert formulas["difference"] == "(`share` ÷ 100) - `target`"
    assert formulas["percentage_points"] == "`share` - (`target` × 100)"
    reused = run(app, session, table(result)["ref"], DERIVE, {"formulas": [
        dict(name="adjusted", op="product", left="sum", right="paid"),
        dict(name="scaled", op="product", left="paid", right="ratio"),
        dict(name="restored", op="ratio", left="cost", right="ratio"),
        dict(name="factor", op="ratio", left="ratio", right="target")]})
    assert table(reused)["data"]["rows"][0][-4:] == [150, 100, 100, 1]
    assert [table(reused)["data"]["column_units"][k] for k in ("adjusted", "scaled", "restored", "factor")] == [
        "元", "元", "元", "无量纲"]
    assert read_ref(app.store, session, table(percent)["ref"])["data"]["rows"][0][-1] == 25


def test_ordered_changes_rank_by_comparable_units_and_keep_original_means(app):
    web, session = Web(app), open_session(app)
    src = upload(web, session, "yield.csv",
                 b"a,b,output,target,last,unscaled,x,y\n80%,60%,6,10,5,70,12,10\n")["ref"]
    confirm_source_description(app, session, src, 0, {"grain": "批次", "columns": {
        "unscaled": {"unit": "%"}, "x": {"unit": "件"}, "y": {"unit": "件"}}})
    clean = run(app, session, src, "convert.types@1", {"conversions": [
        dict(column=k, target_type="percentage_to_float", on_error="null") for k in ("a", "b")]})
    base = run(app, session, table(clean)["ref"], DERIVE, {"formulas": [
        dict(name=k, op="percentage", left=v, right="target") for k, v in (("c", "output"), ("d", "last"))]})

    def compare(*names):
        return run(app, session, table(base)["ref"], "compare.columns@1", {"metrics": [
            {"column": k, "position": 2 * i} for i, k in enumerate(("a", "b", "c", "d", *names))]})

    ordered = compare()
    assert [c["value"] for c in stats(ordered)["columns"]] == [.8, .6, 60, 50]
    changes = stats(ordered)["adjacent"]
    assert [c["change_pp"] for c in changes] == [-20, 0, -10]
    assert [c["difference"] for c in changes] == [-.2, 0, -.1]
    assert [c["drop_rank"] for c in changes] == [1, None, 2]
    assert [c["absolute_rank"] for c in changes] == [1, 3, 2]
    assert [c["change_per_interval_unit"] for c in changes] == [-.1, 0, -.05]
    assert "下降 20 个百分点" in ordered["products"]["summary"]["meta"]["inline_facts"]["drop1"]
    assert "比例小数" in table(ordered)["meta"]["calculations"][3]["formula"]
    for extra in (("unscaled",), ("x", "y")):
        mixed = compare(*extra)
        deltas = stats(mixed)["adjacent"]
        assert deltas[0]["drop"] == .2 and deltas[3]["difference"] is None
        if len(extra) == 2:
            assert deltas[4]["drop"] == 2
        assert all(d["absolute_rank"] is None and d["drop_rank"] is None for d in deltas)
        assert "drop1" not in mixed["products"]["summary"]["meta"]["inline_facts"]
        assert any("不给全序列排名" in line for line in stats(mixed)["limits"])


def test_percentage_labels_do_not_determine_scale_of_raw_numbers(app):
    web, session = Web(app), open_session(app)
    src = upload(web, session, "rates.csv", b"old,new\n80,90\n")["ref"]
    confirm_source_description(app, session, src, 0, {"grain": "批次", "columns": {
        "old": {"unit": "%"}, "new": {"unit": "%"}}})
    mixed = run(app, session, src, DERIVE, {"formulas": [
        {"name": "change", "left": "new", "right": "old", "op": "percentage_points"},
        {"name": "raw", "left": "new", "right": "old", "op": "difference"}]})
    assert table(mixed)["data"]["rows"] == [[80, 90, None, 10]]
    assert stats(mixed)["formulas"][0]["unknown"] == 1
    assert any("尺度" in reason for reason in stats(mixed)["limits"])
    uncertain = run(app, session, src, DERIVE, {"formulas": [
        dict(name=op, op=op, left="new", right="old") for op in ("relative_change", "product", "ratio")]})
    assert table(uncertain)["data"]["rows"] == [[80, 90, None, None, None]]
    assert all("尺度" in note for note in stats(uncertain)["limits"])
    compared = run(app, session, src, "compare.columns@1", {"metrics": [{"column": "old"}, {"column": "new"}]})
    change, = stats(compared)["adjacent"]
    assert change["difference"] == 10 and "change_pp" not in change
    assert any("百分点" in line for line in stats(compared)["limits"])


def test_ordered_filter_sort_select_rename_and_empty_table(app, tmp_path):
    web, session = Web(app), open_session(app)
    raw = (SAMPLES / "operations.tsv").read_bytes()
    source = upload(web, session, "operations.tsv", raw)
    clean = clean_source(app, session, source["ref"], "keep")
    parent = table(clean)["ref"]
    assert search_methods("筛选")[0]["id"] == TRANSFORM and signature(TRANSFORM)["params"]["steps"]
    steps = [{"op": "filter", "where": {"any": [{"column": "group", "operator": "eq", "value": "零"},
              {"all": [{"column": "amount", "operator": "ge", "value": 4},
                       {"column": "stamp", "operator": "ge", "value": "2026-01-05T00:00:00"}]}]}},
             {"op": "sort", "keys": [{"column": "stamp", "direction": "asc"},
                                      {"column": "group", "direction": "desc"}]},
             {"op": "select", "columns": ["stamp", "id", "amount"]},
             {"op": "rename", "columns": {"id": "订单号", "amount": "金额"}}]
    changed = run(app, session, parent, TRANSFORM, {"steps": steps})
    data = table(changed)["data"]
    original = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig")), delimiter="\t"))
    chosen = [row for row in original if row["group"] in ("零", "有效")]
    assert data["columns"] == ["stamp", "订单号", "金额"]
    assert data["rows"] == [[row["stamp"], row["id"], int(row["amount"]) if row["amount"] else None] for row in chosen]
    assert data["rows"][0][0] == data["rows"][1][0] and [row[1] for row in data["rows"][:2]] == ["001", "002"]
    assert stats(changed)["effects"]["column_lineage"] == {"stamp": "stamp", "订单号": "id", "金额": "amount"}
    assert stats(changed)["effects"]["output_input_rows"] == [1, 2, 3, 6]
    assert stats(changed)["effects"]["steps"][0]["unknown_input_rows"] == [4, 5]
    assert table(changed)["parents"] == [parent] and data["window"][0]["input_ref"] == parent
    from_window = run(app, session, table(changed)["ref"], DERIVE, {"formulas": [
        {"name": "sq", "op": "product", "left": "金额", "right": "金额"}]})
    assert stats(from_window)["window"] == data["window"]
    sorted_values = run(app, session, table(changed)["ref"], TRANSFORM, {"steps": [
        {"op": "sort", "keys": [{"column": "金额", "direction": "desc", "nulls": "first"}]}]})
    assert [row[1] for row in table(sorted_values)["data"]["rows"]] == ["002", "006", "001", "003"]
    empty = run(app, session, parent, TRANSFORM, {"steps": [
        {"op": "filter", "where": {"column": "amount", "operator": "lt", "value": -1}}]})
    assert table(empty)["data"]["columns"] == ["id", "group", "amount", "stamp", "note"]
    assert table(empty)["data"]["rows"] == [] and stats(empty)["excluded_rows"] == 6
    selected_numeric = run(app, session, parent, TRANSFORM, {"steps": [
        {"op": "filter", "where": {"column": "amount", "operator": "ge", "value": 0}},
        {"op": "sort", "keys": [{"column": "amount", "direction": "desc"}]}]})
    assert [row[0] for row in table(selected_numeric)["data"]["rows"]] == ["006", "001", "003"]
    for step in ({"op": "rename", "columns": {"id": "amount"}}, {"op": "select", "columns": ["unknown"]},
                 {"op": "filter", "where": {"column": "amount", "operator": "gt", "value": False}}):
        assert run(app, session, parent, TRANSFORM, {"steps": [step]}, invalid=True)["error"] == "Invalid"
    nulls = run(app, session, parent, TRANSFORM,
                {"steps": [{"op": "filter", "where": {"column": "amount", "operator": "is_null"}}]})
    assert [row[0] for row in table(nulls)["data"]["rows"]] == ["002", "004"]
    write_receipt(tmp_path / "receipt.json", {"transform": changed, "derived_window": from_window, "nulls_and_ties": sorted_values,
                                            "empty": empty, "filtered_sort": selected_numeric, "is_null": nulls})


def test_whole_row_distinct_preserves_other_orders_and_records_actual_members(app):
    for second, expected, kept in [("001", 50, [1, 3]), ("003", 80, [1, 2, 3])]:
        sid = open_session(app)
        raw = f"customer,order_id,amount,note\nA,001,30,\nA,{second},30,\nA,002,20,\n"
        ref = upload(Web(app), sid, "orders.csv", raw.encode())["ref"]
        distinct = {"op": "distinct_rows"}
        cleaned = run(app, sid, ref, TRANSFORM, {"steps": [distinct]}, question="仅整行完全相同时去重")
        effects = stats(cleaned)["effects"]
        assert effects["output_input_rows"] == kept
        assert effects["steps"][0]["duplicates"] == (
            [{"input_row": 2, "kept_input_row": 1}] if second == "001" else [])
        grouped = run(app, sid, table(cleaned)["ref"], GROUP, dict(
            group_by=[], aggregations=[METRICS[0], METRICS[3]]))
        assert table(grouped)["data"]["rows"] == [[len(kept), expected]]
        assert table(grouped)["parents"] == [table(cleaned)["ref"]]
        unsafe = [{"op": "select", "columns": ["customer", "amount"]}, distinct]
        assert run(app, sid, ref, TRANSFORM, {"steps": unsafe}, invalid=True)["error"] == "Invalid"


def test_group_counts_all_missing_sum_zero_missing_keys_and_limit(app, tmp_path):
    web, session = Web(app), open_session(app)
    source = upload(web, session, "operations.tsv", (SAMPLES / "operations.tsv").read_bytes())
    parent = table(clean_source(app, session, source["ref"]))["ref"]
    grouped = run(app, session, parent, GROUP, {"group_by": ["group"], "aggregations": METRICS})
    assert table(grouped)["data"]["rows"] == [["零", 3, 2, 1, 0, 0, 0, 0],
        ["全缺", 1, 0, 0, None, None, None, None], ["坏值", 1, 0, 0, None, None, None, None],
        ["有效", 1, 1, 1, 4, 4, 4, 4]]
    assert stats(grouped)["effects"]["groups"][1]["aggregations"]["total"] == {
        "value": None, "valid": 0, "missing": 1, "excluded": 0, "reason": "组内没有有限数值",
        "excluded_input_rows": [4], "formula": "SUM(amount)", "value_scope": "unknown"}
    kept = table(clean_source(app, session, source["ref"], "keep"))["ref"]
    excludes = run(app, session, kept, GROUP, {"group_by": ["group"], "aggregations": METRICS})
    bad_group = stats(excludes)["effects"]["groups"][2]
    assert table(excludes)["data"]["rows"][2][:5] == ["坏值", 1, 1, 1, None]
    assert bad_group["aggregations"]["total"]["excluded"] == 1
    assert bad_group["aggregations"]["total"]["excluded_input_rows"] == [5]

    data = '{"key":null,"amount":0}\n{"key":"缺失","amount":null}\n{"key":0,"amount":1}\n{"key":false,"amount":2}\n'
    typed = upload(web, session, "typed.jsonl", data.encode())
    identities = run(app, session, typed["ref"], GROUP, {"group_by": ["key"], "aggregations": METRICS[:4]})
    rows = table(identities)["data"]["rows"]
    assert rows == [[None, 1, 1, 1, 0], ["缺失", 1, 0, 0, None], [0, 1, 1, 1, 1], [False, 1, 1, 1, 2]]
    assert type(rows[2][0]) is int and rows[3][0] is False
    many = upload(web, session, "groups.csv", (SAMPLES / "groups.csv").read_bytes())
    all_groups = run(app, session, many["ref"], GROUP, {"group_by": ["name"], "aggregations": METRICS[:1]})
    assert table(all_groups)["data"]["rows"][-1] == ["g12", 1] and stats(all_groups)["groups_total"] == 12
    limited = run(app, session, many["ref"], GROUP, {"group_by": ["name"], "aggregations": METRICS[:1],
                  "order_by": [{"column": "name", "direction": "desc"}], "limit": 2})
    assert table(limited)["data"]["rows"] == [["g12", 1], ["g11", 1]] and stats(limited)["groups_omitted"] == 10
    write_receipt(tmp_path / "receipt.json", {"grouped": grouped, "numeric_exclusions": excludes,
                                            "typed_keys": identities, "all_groups": all_groups, "limited": limited})


def test_derived_zero_denominator_rates_units_and_reused_parent(app, tmp_path):
    web, session = Web(app), open_session(app)
    raw = (SAMPLES / "operations.tsv").read_bytes()
    source = upload(web, session, "operations.tsv", raw)
    parent = table(clean_source(app, session, source["ref"]))["ref"]
    formulas = [{"name": "sq", "op": "product", "left": "amount", "right": "amount"},
                {"name": "div", "op": "ratio", "left": "amount", "right": "amount"}]
    derived = run(app, session, parent, DERIVE, {"formulas": formulas})
    assert [row[-2:] for row in table(derived)["data"]["rows"]] == [
        [0, None], [None, None], [0, None], [None, None], [None, None], [16, 1]]
    assert stats(derived)["effects"]["columns"]["div"]["denominator_values"] == [0, None, 0, None, None, 4]
    assert stats(derived)["effects"]["columns"]["div"]["unknown_input_rows"]["分母为零"] == [1, 3]
    assert table(derived)["parents"] == [parent]
    chained = run(app, session, table(derived)["ref"], GROUP, {"group_by": ["group"],
                  "aggregations": [{"name": "total_sq", "op": "SUM", "column": "sq"}]})
    assert table(chained)["data"]["rows"] == [["零", 0], ["全缺", None], ["坏值", None], ["有效", 16]]
    assert table(chained)["parents"] == [table(derived)["ref"]]
    assert chained["execution"]["inputs"][0]["ref"] == table(derived)["ref"]
    upload(web, session, "operations.tsv", raw.replace(b"\t4\t", b"\t9\t"), replace=source)
    restarted = create_app(app.store.root, app.config_dir)
    assert read_ref(restarted.store, session, table(chained)["ref"])["data"] == table(chained)["data"]
    assert read_ref(restarted.store, session, parent)["data"]["rows"][-1][2] == 4

    rates = upload(web, session, "rates.tsv", b"before\tafter\n80%\t90%\n0%\t10%\n-50%\t-25%\n")
    normalized = run(app, session, rates["ref"], "convert.types@1", {"conversions": [
        {"column": col, "target_type": "percentage_to_float", "on_error": "null"} for col in ("before", "after")]})
    changes = run(app, session, table(normalized)["ref"], DERIVE, {"formulas": [
        {"name": name, "op": op, "left": "after", "right": "before"} for name, op in (
            ("pp", "percentage_points"), ("relative", "relative_change"), ("share", "percentage"))]})
    assert table(changes)["data"]["rows"] == [[0.8, 0.9, 10, 12.5, 112.5], [0, 0.1, 10, None, None], [-0.5, -0.25, 25, 50, 50]]
    assert [row["unit"] for row in stats(changes)["formulas"]] == ["百分点", "%", "%"]
    calc = table(changes)["meta"]["calculations"]
    assert "(`after` - `before`) × 100" in calc[0]["formula"]
    assert calc[1]["formula"] == "(`after` - `before`) / abs(`before`) × 100"
    assert calc[1]["coverage"] == [2, 3]
    assert changes["products"]["summary"]["meta"]["calculations"] == calc
    assert stats(changes)["effects"]["columns"]["relative"]["denominator_values"] == [0.8, 0, 0.5]

    values = upload(web, session, "units.tsv", b"day\tbefore\tafter\n2026-01-01\t2\t5\n")
    confirm_source_description(app, session, values["ref"], 0, {"grain": "每天", "columns": {
        "before": {"unit": "元"}, "after": {"unit": "元"}}})
    declared = run(app, session, values["ref"], DERIVE, {"formulas": [
        {"name": "difference", "op": "difference", "left": "after", "right": "before"},
        {"name": "sum", "op": "sum", "left": "after", "right": "before"}]})
    assert table(declared)["data"]["rows"][0][-2:] == [3, 7]
    assert [row["unit"] for row in stats(declared)["formulas"]] == ["元", "元"]
    assert declared["execution"]["inputs"][0]["description_revision"] == 1
    write_receipt(tmp_path / "receipt.json", {"derived": derived, "reused": chained, "rates": changes, "units": declared})


def test_bad_parent_and_failed_registration_leave_no_successful_child(app, tmp_path):
    web, session, other = Web(app), open_session(app), open_session(app)
    source = upload(web, session, "operations.tsv", (SAMPLES / "operations.tsv").read_bytes())
    clean = clean_source(app, session, source["ref"])
    parent = table(clean)["ref"]
    steps = {"steps": [{"op": "select", "columns": ["id", "amount"]}]}
    wrong_session = run(app, other, parent, TRANSFORM, steps, invalid=True)
    assert wrong_session["error"] == "Denied" and wrong_session["reason"] == "other_session"
    prior = run(app, session, parent, TRANSFORM, steps)
    db = app.store.root / "kratos.db"
    with closing(sqlite3.connect(db)) as connection, connection:
        counts = [connection.execute(f"SELECT count(*) FROM {name}").fetchone()[0] for name in ("executions", "results")]
        connection.execute("CREATE TRIGGER fail_effect BEFORE INSERT ON results WHEN NEW.name = 'transformed_effects' "
                           "BEGIN SELECT RAISE(ABORT, 'test write failure'); END")
    app.transport.steps[:] = [lambda body: tool("failed_table", "run_analysis", mode="method", method=TRANSFORM,
        args={"input": "table", **steps}, inputs=[{"name": "table", "ref": parent}]),
        lambda body: final("这次登记失败。<!--claims:none-->")]
    submit_request(app, session, "模拟实际写入失败")
    failed = last_packet(app.transport.sent, "failed_table")
    assert failed["registration_failed"] and "results" not in failed
    with closing(sqlite3.connect(db)) as connection, connection:
        assert [connection.execute(f"SELECT count(*) FROM {name}").fetchone()[0] for name in ("executions", "results")] == counts
    assert read_ref(app.store, session, table(prior)["ref"])["status"] == "available"
    assert read_ref(app.store, session, parent)["status"] == "available"
    assert web.handle("GET", f"/api/sessions/{session}/sources/{source['ref']}", {}, b"")[0] == 200
    revoke_source(app, session, source["ref"])
    revoked = run(app, session, parent, TRANSFORM, steps, invalid=True)
    assert revoked["error"] == "Denied" and revoked["reason"] == "revoked"
    with closing(sqlite3.connect(db)) as connection, connection:
        assert [connection.execute(f"SELECT count(*) FROM {name}").fetchone()[0] for name in ("executions", "results")] == counts
    write_receipt(tmp_path / "receipt.json", {"cross_session": wrong_session, "after_revoke": revoked,
                                            "write_failure": failed, "prior": prior, "persisted_counts": counts})
