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
    clean = clean_source(app, session, source)
    parent = table(clean)["ref"]
    ranked = run(app, session, parent, TOP, {"columns": ["amount", "id"]})
    assert set(ranked["products"]) == {"summary"}
    report = stats(ranked)
    assert (report["sort_by"], report["direction"], report["n"], report["input_rows"], report["output_rows"]) == (
        "amount", "desc", 10, 6, 6)
    assert report["effects"]["rows"] == [[4, "006"], [0, "001"], [0, "003"],
                                         [None, "002"], [None, "004"], [None, "005"]]
    assert report["effects"]["output_input_rows"] == [6, 1, 3, 2, 4, 5]
    saved = run(app, session, parent, TOP, {"direction": "asc", "n": 4, "columns": ["id", "amount"], "save_as": "前四条"})
    assert table(saved)["data"]["rows"] == [["001", 0], ["003", 0], ["006", 4], ["002", None]]
    assert table(saved)["parents"] == [parent] and table(saved)["data"]["title"] == "前四条"
    reused = run(app, session, table(saved)["ref"], DISTRIBUTION, {"columns": ["amount"]})
    assert stats(reused)["columns"]["amount"]["zeros"] == 2
    assert reused["products"]["summary"]["parents"] == [table(saved)["ref"]]
    precise = upload(web, session, "precision.jsonl", b'{"name":"a","score":0.12345678912343}\n'
        b'{"name":"b","score":0.12345678912345}\n{"name":"c","score":0.12345678912345}\n'
        b'{"name":"d","score":null}\n')["ref"]
    exact = run(app, session, precise, TOP, {})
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
    assert (ra["metric"]["sum"], ra["denominator"]["sum"], ra["value"], ra["value_unknown"]) == (20, 0, None, "分母合计为零")
    assert (rb["metric"]["sum"], rb["denominator"]["sum"], rb["denominator"]["valid"], rb["value"]) == (30, 5, 2, 6)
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
