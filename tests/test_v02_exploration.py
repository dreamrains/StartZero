"""V02-10 通过正常上传、工具执行和登记读回核对探索口径。"""

import csv
import io
import statistics
from datetime import datetime
from decimal import Decimal

import pytest
from conftest import final, last_packet, tool
from test_v02_cleaning import SAMPLES, run, upload, write_receipt
from test_v02_transform import METRICS, clean_source, stats, table

from data_kratos.analysis.api import search_methods, signature
from data_kratos.clients.web import Web
from data_kratos.evidence.read_api import read_ref
from data_kratos.runtime.api import confirm_source_description, open_session, submit_request

PROFILE, DISTRIBUTION, TOP, PERIODS = "profile.table@1", "describe.numeric@2", "rank.top@1", "compare.periods@2"
QUALITY = b"measure,constant,empty\n0,2,\n1,2,\n2,2,\n3,2,\n4,2,\n100,2,\ninf,,\nbad,,\n,,\n"
FEBRUARY = (b"date,amount,orders\n2026-02-01T09:00:00,0,0\n2026-02-01T10:00:00,,\n2026-02-02,20,0\n"
            b"2026-02-04T09:00:00,30,3\n2026-02-04T10:00:00,bad,2\n2026-02-05,,\n"
            b"2026-02-03,100,10\ninvalid,99,1\n")
WINDOWS = {"date_column": "date", "metric_column": "amount", "aggregation": "sum",
           "period_a": {"start": "2026-02-01", "end": "2026-02-02"},
           "period_b": {"start": "2026-02-04", "end": "2026-02-05"}}


def test_profile_frozen_tsv_types_business_meaning_and_iqr(app, tmp_path):
    web, session = Web(app), open_session(app)
    ref = upload(web, session, "operations.tsv", (SAMPLES / "operations.tsv").read_bytes())["ref"]
    confirm_source_description(app, session, ref, 0, {"grain": "每行一项操作",
                                                       "columns": {"amount": {"meaning": "操作金额", "unit": "元"}}})
    result = run(app, session, ref, PROFILE, {})
    columns = stats(result)["columns"]
    assert list(columns) == ["id", "group", "amount", "stamp", "note"]
    assert columns["amount"]["description"] == {"meaning": "操作金额", "unit": "元"}
    assert columns["amount"]["original_type"] in ("str", "object")
    assert [(col["valid"], col["missing"], col["excluded"]) for col in columns.values()] == [
        (6, 0, 0), (6, 0, 0), (3, 2, 1), (6, 0, 0), (2, 4, 0)]
    assert columns["amount"]["iqr"]["outliers"] == 0 and columns["id"]["iqr"]["status"] == "undetermined"
    assert stats(result)["description_revision"] == result["execution"]["inputs"][0]["description_revision"] == 1
    quality_ref = upload(web, session, "quality.csv", QUALITY)["ref"]
    quality = run(app, session, quality_ref, PROFILE, {})
    items = stats(quality)["columns"]
    measure, constant, empty = (items[key] for key in ("measure", "constant", "empty"))
    values = [Decimal(row["measure"]) for row in csv.DictReader(io.StringIO(QUALITY.decode()))
              if row["measure"].isdigit()]
    q1, _, q3 = statistics.quantiles(values, n=4, method="inclusive")
    lower, upper = q1 - Decimal("1.5") * (q3 - q1), q3 + Decimal("1.5") * (q3 - q1)
    assert (measure["valid"], measure["missing"], measure["excluded"]) == (6, 1, 2)
    iqr = measure["iqr"]
    assert (iqr["q1"], iqr["q3"], iqr["lower"], iqr["upper"], iqr["outliers"]) == (
        q1, q3, lower, upper, sum(not lower <= value <= upper for value in values))
    assert constant["constant"] and constant["iqr"]["iqr"] == 0 and constant["iqr"]["outliers"] is None
    assert not empty["constant"] and empty["iqr"]["outliers"] is None
    jsonl = upload(web, session, "conversion.jsonl", (SAMPLES / "conversion.jsonl").read_bytes())
    status, view, _ = web.handle("GET", f"/api/sessions/{session}/sources/{jsonl['ref']}", {}, b"")
    from_jsonl = run(app, session, jsonl["ref"], PROFILE, {})
    assert status == 200 and {key: item["original_type"] for key, item in stats(from_jsonl)["columns"].items()} == {
        item["name"]: item["dtype"] for item in view["dtypes"]}
    write_receipt(tmp_path / "receipt.json", {"source_profile": result, "iqr_and_constants": quality, "jsonl": from_jsonl})


def test_multicolumn_distribution_in_order_and_invalid_before_execution(app, tmp_path):
    web, session = Web(app), open_session(app)
    ref = upload(web, session, "quality.csv", QUALITY)["ref"]
    result = run(app, session, ref, DISTRIBUTION, {"columns": ["constant", "measure", "empty"]})
    assert search_methods("多列分布")[0]["id"] == DISTRIBUTION
    signed = signature(DISTRIBUTION)
    assert signed["params"]["columns"]["required"] and "column" in signature("describe.numeric@1")["params"]
    items = stats(result)["columns"]
    assert list(items) == ["constant", "measure", "empty"]
    measure, constant, empty = (items[col] for col in ("measure", "constant", "empty"))
    assert (measure["rows_total"], measure["valid"], measure["missing"], measure["non_numeric"],
            measure["nonfinite_excluded"], measure["zeros"]) == (9, 6, 1, 1, 1, 1)
    finite = [0, 1, 2, 3, 4, 100]
    assert measure["std"] == pytest.approx(statistics.pstdev(finite))
    assert measure["mean"] == pytest.approx(statistics.mean(finite))
    assert [measure[key] for key in ("min", "q25", "median", "q75", "max")] == [0, 1.25, 2.5, 3.75, 100]
    assert measure["shapiro"]["n"] == 6 and measure["skew"] is not None and measure["kurtosis"] is not None
    assert constant["std"] == 0 and constant["shapiro"] is constant["skew"] is constant["kurtosis"] is None
    assert empty["valid"] == 0 and all(empty[key] is None for key in ("mean", "std", "median", "shapiro"))
    legacy = run(app, session, ref, "describe.numeric@1", {"column": "measure"})
    assert stats(legacy)["valid"] == 6 and stats(legacy)["median"] == 2.5
    tsv = upload(web, session, "operations.tsv", (SAMPLES / "operations.tsv").read_bytes())["ref"]
    rejected = {col: run(app, session, tsv, DISTRIBUTION, {"columns": ["amount", col]}, invalid=True)
                for col in ("missing", "amount", "group")}
    assert all(item["error"] == "Invalid" for item in rejected.values())
    retention_bytes = (SAMPLES / "retention.csv").read_bytes()
    retention_ref = upload(web, session, "retention.csv", retention_bytes)["ref"]
    retention = run(app, session, retention_ref, DISTRIBUTION, {"columns": ["cohort", "active", "day"]})
    for key, column in stats(retention)["columns"].items():
        observed = [int(row[key]) for row in csv.DictReader(io.StringIO(retention_bytes.decode()))]
        assert (column["valid"], column["missing"], column["non_numeric"], column["nonfinite_excluded"]) == (7, 0, 0, 0)
        assert column["mean"] == pytest.approx(statistics.mean(observed))
        assert column["std"] == pytest.approx(statistics.pstdev(observed))
    boundary_ref = upload(web, session, "boundary.csv", b"v,fence\n0,0\n1e400,0\nbad,1\n,2\n,5\n")["ref"]
    boundary = run(app, session, boundary_ref, PROFILE, {})
    br = stats(boundary)["columns"]
    assert (br["v"]["iqr"]["non_numeric"], br["v"]["iqr"]["nonfinite_excluded"]) == (1, 1)
    assert (br["fence"]["iqr"]["upper"], br["fence"]["iqr"]["outliers"]) == (5, 0)
    write_receipt(tmp_path / "receipt.json", {"distributions": result, "retention": retention, "legacy": legacy,
                                            "rejected": rejected, "finite_range_and_fence": boundary})


def test_top_n_ties_blanks_precision_projection_and_reuse(app, tmp_path):
    web, session = Web(app), open_session(app)
    source = upload(web, session, "operations.tsv", (SAMPLES / "operations.tsv").read_bytes())["ref"]
    confirm_source_description(app, session, source, 0, {"columns": {"amount": {"unit": "元"}, "group": {"unit": "组"}}})
    clean = clean_source(app, session, source)
    parent = table(clean)["ref"]
    ranked = run(app, session, parent, TOP, {"columns": ["amount", "id"]})
    assert set(ranked["products"]) == {"summary"}
    report = stats(ranked)
    assert report["column_units"] == {"amount": "元"}
    assert (report["sort_by"], report["direction"], report["n"], report["input_rows"], report["output_rows"]) == (
        "amount", "desc", 10, 6, 6)
    assert report["effects"]["rows"] == [[4, "006"], [0, "001"], [0, "003"],
                                         [None, "002"], [None, "004"], [None, "005"]]
    assert report["effects"]["output_input_rows"] == [6, 1, 3, 2, 4, 5]
    saved = run(app, session, parent, TOP, {"direction": "asc", "n": 4, "columns": ["id", "amount"], "save_as": "前四条"})
    assert table(saved)["data"]["rows"] == [["001", 0], ["003", 0], ["006", 4], ["002", None]]
    assert stats(saved)["column_units"] == table(saved)["meta"]["column_units"] == report["column_units"]
    assert table(saved)["parents"] == [parent] and table(saved)["data"]["title"] == "前四条"
    reused = run(app, session, table(saved)["ref"], DISTRIBUTION, {"columns": ["amount"]})
    assert stats(reused)["columns"]["amount"]["zeros"] == 2
    assert reused["products"]["summary"]["parents"] == [table(saved)["ref"]]
    precise = upload(web, session, "precision.jsonl", b'{"name":"a","score":0.12345678912343}\n'
        b'{"name":"b","score":0.12345678912345}\n{"name":"c","score":0.12345678912345}\n'
        b'{"name":"d","score":null}\n')["ref"]
    exact = run(app, session, precise, TOP, {})
    assert "column_units" not in stats(exact)
    assert stats(exact)["effects"]["rows"] == [
        ["b", 0.12345678912345], ["c", 0.12345678912345], ["a", 0.12345678912343], ["d", None]]
    bad = run(app, session, parent, TOP, {"n": False}, invalid=True)
    write_receipt(tmp_path / "receipt.json", {"top": ranked, "saved": saved, "reuse": reused, "precision": exact, "invalid": bad})


def test_groups_complete_and_zero_from_existing_samples(app, tmp_path):
    web, session = Web(app), open_session(app)
    group_bytes = (SAMPLES / "groups.csv").read_bytes()
    ref = upload(web, session, "groups.csv", group_bytes)["ref"]
    result = run(app, session, ref, "aggregate.groups@1", {"group_by": ["name"], "aggregations": METRICS})
    expected = [[item["name"], 1, 1, 1, int(item["amount"])] for item in csv.DictReader(io.StringIO(group_bytes.decode()))]
    assert len(expected) == 12
    assert [row[:5] for row in table(result)["data"]["rows"]] == expected
    tsv = upload(web, session, "operations.tsv", (SAMPLES / "operations.tsv").read_bytes())["ref"]
    parent = table(clean_source(app, session, tsv, "keep"))["ref"]
    edge = run(app, session, parent, "aggregate.groups@1", {"group_by": ["group"], "aggregations": METRICS})
    assert [row[:5] for row in table(edge)["data"]["rows"]] == [
        ["零", 3, 2, 1, 0], ["全缺", 1, 0, 0, None], ["坏值", 1, 1, 1, None], ["有效", 1, 1, 1, 4]]
    assert stats(edge)["effects"]["groups"][2]["aggregations"]["total"]["excluded"] == 1
    write_receipt(tmp_path / "receipt.json", {"all_groups": result, "zero_missing_and_bad": edge})


def test_ratio_uses_registered_decimal_totals_for_complete_and_separate_samples():
    from data_kratos.analysis._types import ratio_of_sums

    for scope in ("full", "paired", "columns"):
        value, receipt = ratio_of_sums([(0.1, 0.1), (0.2, 0)], scope)
        assert value == receipt["known_ratio"] == 3
    value, receipt = ratio_of_sums([(0.1, None), (0.2, 0.1)], "columns")
    assert value == 3 and receipt["known_ratio"] == 2


def test_periods_discontinuous_incomplete_ratio_and_zero_base(app, tmp_path):
    web, session = Web(app), open_session(app)
    ref = upload(web, session, "february.csv", FEBRUARY)["ref"]
    incomplete = "后期采样晚于本次提取时间才结束"
    args = {**WINDOWS, "period_b_incomplete": incomplete}
    result = run(app, session, ref, PERIODS, args)
    report = stats(result)
    a, b = (report[key] for key in ("period_a", "period_b"))
    expected = []
    for key in ("period_a", "period_b"):
        start, end = (args[key][bound] for bound in ("start", "end"))
        window = [row for row in csv.DictReader(io.StringIO(FEBRUARY.decode())) if start <= row["date"][:10] <= end]
        amounts = [row["amount"] for row in window]
        valid = [int(amount) for amount in amounts if amount.isdecimal()]
        expected.append((len(window), len(valid), amounts.count(""), amounts.count("bad"), sum(valid),
                         len({datetime.fromisoformat(row["date"]) for row in window}), len({row["date"][:10] for row in window})))
    assert expected == [(3, 2, 1, 0, 20, 3, 2), (3, 1, 1, 1, 30, 3, 2)]
    assert [(p["rows"], p["metric"]["valid"], p["metric"]["missing"], p["metric"]["non_numeric"],
             p["value"], p["distinct_timestamps"], p["observed_days"]) for p in (a, b)] == expected
    assert report["coverage"] == {"window_union_days": 4, "window_span_days": 5, "overlap_days": 0,
                                  "observed_union_days": 4, "overlap_rows": 0, "outside_rows": 1,
                                  "missing_date": 0, "invalid_date": 1}
    assert (report["difference"], report["relative_change"]) == (10, 0.5)
    row = dict(zip(table(result)["data"]["columns"], table(result)["data"]["rows"][1], strict=True))
    assert row["collection_status"] == "incomplete" and incomplete in row["collection_note"]
    assert incomplete in table(result)["data"]["scope"]
    ratio = run(app, session, ref, PERIODS, {**WINDOWS, "aggregation": "ratio_of_sums", "denominator_column": "orders"})
    ra, rb = (stats(ratio)[key] for key in ("period_a", "period_b"))
    assert (ra["metric"]["sum"], ra["denominator"]["sum"], ra["value"]) == (20, 0, None)
    assert "全窗口比率未知" in ra["value_unknown"] and ra["known_ratio"] is None
    assert (rb["metric"]["sum"], rb["denominator"]["sum"], rb["denominator"]["valid"], rb["value"]) == (30, 5, 2, None)
    assert rb["paired_rows"] == 1 and rb["known_ratio"] != 6
    separate = run(app, session, ref, PERIODS, {**WINDOWS, "aggregation": "ratio_of_sums",
                   "denominator_column": "orders", "ratio_scope": "columns"})
    assert stats(separate)["period_b"]["value"] == 6
    assert stats(ratio)["difference"] is None and stats(ratio)["formula"]["value"] == "SUM(amount)/SUM(orders)"
    assert rb["collection_status"] == "unknown"
    zero = run(app, session, ref, PERIODS, {**WINDOWS, "period_a": {"start": "2026-02-01", "end": "2026-02-01"}})
    assert (stats(zero)["period_a"]["value"], stats(zero)["difference"], stats(zero)["relative_change"]) == (0, 30, None)
    empty = run(app, session, ref, PERIODS, {**WINDOWS, "period_a": {"start": "2026-02-05", "end": "2026-02-05"}})
    assert (stats(empty)["period_a"]["value"], stats(empty)["difference"], stats(empty)["relative_change"]) == (None, None, None)
    assert stats(empty)["coverage"]["overlap_days"] == stats(empty)["coverage"]["overlap_rows"] == 1
    edge_ref = upload(web, session, "period_edges.csv", (SAMPLES / "period_edges.csv").read_bytes())["ref"]
    edge = run(app, session, edge_ref, PERIODS, {**WINDOWS, "period_a": {"start": "2026-01-05", "end": "2026-01-06"},
                                               "period_b": {"start": "2026-01-07", "end": "2026-01-08"}})
    ea, eb = (stats(edge)[key] for key in ("period_a", "period_b"))
    assert (ea["value"], eb["value"], eb["metric"]["missing"], eb["metric"]["non_numeric"]) == (0, None, 1, 1)
    assert eb["collection_status"] == "unknown"
    write_receipt(tmp_path / "receipt.json", {"closed_windows": result, "ratio": ratio, "zero_base": zero,
                                            "missing_base": empty, "frozen_period_edges": edge})


def test_periods_compare_multiple_measures_on_the_same_actual_members(app):
    web, session = Web(app), open_session(app)
    csv = b"date,income,n,video\n2026/2/1,94107,12153,0\n2026-02-03,105839,9832,20\n2026-02-05,5000,80,4\n"
    ref = upload(web, session, "channels.csv", csv)["ref"]
    confirm_source_description(app, session, ref, 0, {"grain": "每日一条渠道记录",
        "columns": {"income": {"meaning": "收入", "unit": "元"}, "n": {"meaning": "购买次数", "unit": "次"}}})
    windows = {"date_column": "date", "period_a": {"start": "2026-02-01", "end": "2026-02-01"},
               "period_b": {"start": "2026-02-03", "end": "2026-02-03"}}
    measures = [
        {"name": "收入", "metric_column": "income", "aggregation": "sum"},
        {"name": "次数", "metric_column": "n", "aggregation": "sum"},
        {"name": "次均", "metric_column": "income", "denominator_column": "n", "aggregation": "ratio_of_sums"},
        {"name": "视频", "metric_column": "video", "aggregation": "sum"},
        {"name": "缺少", "metric_column": "missing", "aggregation": "sum"},
    ]
    group = run(app, session, ref, PERIODS, {**windows, "metrics": measures})
    report = stats(group)
    assert "每日一条渠道记录" in table(group)["meta"]["scope"]
    assert "次数及次均值未知" in table(group)["meta"]["scope"]
    assert report["coverage"]["outside_rows"] == 1
    by_name = {metric["name"]: metric for metric in report["metrics"]}
    assert {name: item["status"] for name, item in by_name.items()} == {
        "收入": "computed", "次数": "computed", "次均": "computed", "视频": "computed", "缺少": "unavailable"}
    assert by_name["收入"]["difference"] == 11732
    ratio = by_name["次均"]
    solo = run(app, session, ref, PERIODS, {**windows, "metric_column": "income",
               "denominator_column": "n", "aggregation": "ratio_of_sums"})
    solo_stats = stats(solo)
    assert {key: value for key, value in ratio.items() if key not in {"name", "status"}} == {
        key: value for key, value in solo_stats.items() if key != "effects"}
    assert report["effects"] == solo_stats["effects"]
    assert ratio["period_a"]["value"] == 94107 / 12153 and ratio["period_b"]["value"] == 105839 / 9832
    reconciliation = ratio["product_reconciliation"]
    assert reconciliation["period_a"] == {"scale": 12153, "unit_value_numerator": 94107,
                                          "unit_value_denominator": 12153, "amount": 94107}
    assert reconciliation["net_amount_change"] == 11732 and reconciliation["offset"] == "at_least_full"
    assert reconciliation["break_even"] == {"numerator": 94107, "denominator": 9832, "value": 94107 / 9832}
    inline = group["products"]["summary"]["meta"]["inline_facts"]["product3"]
    assert "94107/9832 ≈ 9.571501" in inline and "至少抵消" in inline
    assert "12153 × (94107 / 12153) = 94107" in inline and "9832 × (105839 / 9832) = 105839" in inline
    calculations = table(group)["meta"]["calculations"]
    assert group["products"]["summary"]["meta"]["calculations"] == calculations
    assert "94107 / 12153" in calculations[2]["formula"] and "105839 / 9832" in calculations[2]["formula"]
    assert calculations[2]["unit"] == "元 / 次" and len(calculations) == 4
    assert by_name["视频"]["difference"] == 20 and by_name["视频"]["relative_change"] is None


def test_entity_sequence_uses_observed_order_and_preserves_unknown_ties(app):
    web, session = Web(app), open_session(app)
    rows = [f"u{i},2026/1/1,A,12" for i in range(7)] + [f"u{i},2026-01-02,B,20" for i in range(7)]
    rows.append("u0,2026-01-03,A,55")
    rows.append("single,2026-01-04,A,100")
    def sequence(name, records):
        source = upload(web, session, name, ("user,day,sku,paid\n" + "\n".join(records) + "\n").encode())
        return run(app, session, source["ref"], "entity.sequence@1",
                   {"entity": "user", "time": "day", "category": "sku", "amount": "paid"})

    ordered = sequence("sequence.csv", list(reversed(rows)))
    report = stats(ordered)
    assert (report["repeated_entities"], report["repeat_rows"], report["exactly_two_entities"]) == (7, 15, 6)
    assert (report["after_first_rows"], report["second_rows"]) == (8, 7)
    assert report["repeat_amount"]["known_sum"] == 279 and report["after_first_amount"]["known_sum"] == 195
    summary = ordered["products"]["summary"]["meta"]
    assert "8 条" in summary["inline_facts"]["after_first"] and "195" in summary["inline_facts"]["after_first"]
    assert summary["calculations"] == table(ordered)["meta"]["calculations"]
    assert "序号 = 2" in summary["calculations"][-2]["formula"]
    matching = [row for row in table(ordered)["data"]["rows"] if row[1] == "u0"]
    assert [row[3:6] for row in matching] == [[1, 0, None], [2, 86400, 86400], [3, 172800, 86400]]
    ambiguous = stats(sequence("tie.csv", [line.replace("u0,2026-01-02", "u0,2026-01-01") for line in rows]))
    assert (ambiguous["repeat_rows"], ambiguous["second_rows"], ambiguous["repeat_rows_with_unknown_order"]) == (15, 6, 3)
    assert ambiguous["repeat_amount"]["known_sum"] == 279 and len(ambiguous["effects"]["ambiguous_input_rows"]) == 3


def test_ordered_columns_compare_true_zero_coverage_weight_and_second_largest_drop(app):
    web, session = Web(app), open_session(app)
    source = upload(web, session, "retention.csv", b"D1,D2,D3,D4\n" + b".7,.5,.37,.30\n"*56 + b"0,0,0,0\n"*6)
    measures = {"metrics": [{"column": col, "position": day} for day, col in
                            enumerate(("D1", "D2", "D3", "D4"), 1)]}
    full = stats(run(app, session, source["ref"], "compare.columns@1", measures))
    sensitivity = stats(run(app, session, source["ref"], "compare.columns@1", {**measures, "zeros": "exclude"}))
    for report, days in ((full, 62), (sensitivity, 56)):
        assert {c["valid_rows"] for c in report["columns"]} == {days}
        second, = [delta for delta in report["adjacent"] if delta["absolute_rank"] == 2]
        assert (second["from"], second["to"], second["interval"]) == ("D2", "D3", 1)
        assert second["drop_rank"] == 2 and second["change_per_interval_unit"] == second["difference"]
        assert second["drop"] == -second["difference"] > 0
    tied = upload(web, session, "decimal.csv", b"a,b,c\n0.3,0.2,0.1\n")
    result = run(app, session, tied["ref"], "compare.columns@1", {
        "metrics": [{"column": c} for c in "abc"], "zeros": "exclude", "membership": "common"})
    assert [a["drop_rank"] for a in stats(result)["adjacent"]] == [1, 1]
    assert [c["included_zeros"] for c in full["columns"]] == [6] * 4
    assert [c["included_zeros"] for c in sensitivity["columns"]] == [0] * 4
    assert stats(result)["same_members_within_run"]
    assert "排零口径，`a` 有效 1 行" in result["products"]["summary"]["meta"]["inline_facts"]["members"]
    assert "降幅 0.1，相邻降幅第 1 名" in result["products"]["summary"]["meta"]["inline_facts"]["drop2"]
    displaced = upload(web, session, "different.csv", b"a,b\n0,1\n1,0\n")
    distinct = stats(run(app, session, displaced["ref"], "compare.columns@1", {
        "metrics": [{"column": "a"}, {"column": "b"}], "zeros": "exclude"}))
    assert not distinct["same_members_within_run"] and distinct["common_rows"] == 0
    assert [col["valid_rows"] for col in distinct["columns"]] == [1, 1]
    assert all("共同有效行，排除零值" in c["formula"] for c in table(result)["meta"]["calculations"])
    weights = upload(web, session, "weights.csv", b"plain,weighted,no_weight,w,z\n.1,.1,.1,1,0\n.3,.3,.3,3,0\n")
    report = stats(run(app, session, weights["ref"], "compare.columns@1", {"metrics": [
        {"column": "plain"}, {"column": "weighted", "weight": "w"}, {"column": "no_weight", "weight": "z"}]}))
    assert report["columns"][0]["value"] == 0.2
    assert report["columns"][1]["value"] == pytest.approx(0.25)
    assert report["columns"][2]["value"] is None and report["columns"][2]["weight_sum"] == 0


def test_ordered_weighted_means_rank_equal_drops_without_rounding_nearby_changes(app):
    web, session = Web(app), open_session(app)
    src = upload(web, session, "levels.csv", b"a,b,c,d,e,w\n0.4,0.3,0.2,0.1,0.00000000000001,3\n")
    report = stats(run(app, session, src["ref"], "compare.columns@1", {
        "metrics": [{"column": k, "weight": "w"} for k in "abcde"]}))
    assert [item["value"] for item in report["columns"]] == [.4, .3, .2, .1, 1e-14]
    assert [delta["drop_rank"] for delta in report["adjacent"]] == [1, 1, 1, 2]


def test_periods_real_instants_timezone_duplicate_and_method_discovery(app, tmp_path):
    web, session = Web(app), open_session(app)
    ref = upload(web, session, "stamp.csv", b"date,amount\n2026-01-31T16:00:00.000000001+00:00,1\n"
        b"2026-02-01T00:00:00.000000001+08:00,2\n2026-02-01T00:00:00.000000002+08:00,3\n"
        b"2026-02-04T12:00:00+08:00,4\n")["ref"]
    app.transport.steps[:] = [lambda body: tool("signature", "inspect", kind="method", ref=PERIODS),
                             lambda body: final("已读方法说明。<!--claims:none-->")]
    submit_request(app, session, "读取版本化两期方法签名")
    assert last_packet(app.transport.sent, "signature") == signature(PERIODS)
    rejected = run(app, session, ref, PERIODS, WINDOWS, invalid=True)
    result = run(app, session, ref, PERIODS, {**WINDOWS, "timezone": "Asia/Shanghai"})
    report = stats(result)
    a = report["period_a"]
    assert (a["rows"], a["value"], a["distinct_timestamps"], a["duplicate_timestamp_rows"], a["observed_days"]) == (3, 6, 2, 1, 1)
    rows = report["effects"]["period_a_rows"]
    assert [row["window_timestamp"] for row in rows] == [
        "2026-02-01T00:00:00.000000001+08:00", "2026-02-01T00:00:00.000000001+08:00",
        "2026-02-01T00:00:00.000000002+08:00"]
    assert rows[0]["timestamp"] == "2026-01-31T16:00:00.000000001+00:00"
    assert read_ref(app.store, session, table(result)["ref"])["data"]["rows"] == table(result)["data"]["rows"]
    write_receipt(tmp_path / "receipt.json", {"selected_timezone": result, "ambiguous_without_timezone": rejected})
