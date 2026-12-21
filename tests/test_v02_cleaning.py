"""V02-08 的正常分析入口、留证、原件与父结果读回。"""

import csv
import io
import json
from hashlib import sha256
from pathlib import Path

import pytest
from conftest import final, handoff, last_packet, tool, verdict

from data_kratos.analysis.api import search_methods, signature
from data_kratos.app import create_app
from data_kratos.clients.web import Web
from data_kratos.evidence.read_api import execution_receipt, read_ref
from data_kratos.read.api import request_answer
from data_kratos.runtime.api import open_session, submit_request
from data_kratos.sources import _table

SAMPLES = Path(__file__).resolve().parents[1] / "docs/design/evidence/v0.2-preflight/samples"


def upload(web, session, filename, raw, replace=None):
    route = f"/api/sessions/{session}/sources"
    query = {"filename": [filename]}
    if replace:
        route += f"/{replace['name']}/replace"
        query["expected_version"] = [str(replace["version"])]
    status, source, _ = web.handle("POST", route, query, raw)
    assert status == 200, source
    return source


def run(app, session, ref, method, rules, *, question=None, invalid=False):
    call_id = f"clean_{len(app.transport.sent)}"
    args = {"input": "table", **rules}
    app.transport.steps[:] = [lambda body: tool(call_id, "run_analysis", mode="method", method=method, args=args,
        inputs=[{"name": "table", "ref": ref}]),
        lambda body: final("该参数无法执行。<!--claims:none-->" if invalid else handoff("已按请求核对。[[p1]]", dict(kind="table", ref="p1"))),
        *([] if invalid else [lambda body: verdict("b1")])]
    reply = submit_request(app, session, question or f"执行 {method}")
    packet = last_packet(app.transport.sent, call_id)
    if invalid:
        assert packet["not_executed"] and "execution_id" not in packet
        return packet
    assert packet["status"] == "completed" and reply["answer_id"], packet
    receipt = execution_receipt(app.store, session, packet["execution_id"])
    results = {item["kind"]: read_ref(app.store, session, item["ref"]) for item in packet["results"]}
    return {"answer_id": reply["answer_id"], "execution": receipt, "products": results}


@pytest.mark.parametrize("extra,failed", [("", 0), ("unknown\n", 1)])
def test_conversion_fact_keeps_method_and_coverage_through_publication(app, extra, failed):
    session = open_session(app)
    ref = upload(Web(app), session, "rates.csv", ("rate\n12.5%\n" + extra).encode())["ref"]
    rule = dict(column="rate", target_type="percentage_to_float", on_error="keep")
    app.transport.steps[:] = [
        lambda _: tool("convert", "run_analysis", mode="method", method="convert.types@1",
                       inputs=[{"name": "t", "ref": ref}], args={"input": "t", "conversions": [rule]}),
        lambda _: final("[[p2:conversion1]]\n<!--claims:new-->"), lambda _: verdict("b1")]
    reply = submit_request(app, session, "说明百分数文本的转换方式和处理范围。")
    table, summary = last_packet(app.transport.sent, "convert")["results"]
    assert table["preview"][0] == [0.125]
    if failed:
        assert table["preview"][1] == ["unknown"]
    fact = summary["inline_facts"]["[[p2:conversion1]]"]
    formula = read_ref(app.store, session, table["ref"])["meta"]["calculations"][0]["formula"]
    assert formula in fact and "去掉百分号后除以 100" in formula
    assert f"转换成功 1 行，失败 {failed} 行" in fact
    answer = request_answer(app, session, reply["request_id"])
    assert fact in answer["body"]


def write_receipt(path, result):
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def amount_rows(result):
    table = result["products"]["table"]["data"]
    col = table["columns"].index("amount")
    return [row[col] for row in table["rows"]]


def test_regional_text_stays_original_until_a_number_or_date_format_is_declared(app):
    web, session = Web(app), open_session(app)
    source = upload(web, session, "regional.jsonl", b'{"amount":"1,234","rate":"16,25 %","date":"01/02/2026"}\n')
    auto = run(app, session, source["ref"], "convert.types@1", {"auto": True})
    assert auto["products"]["table"]["data"]["rows"] == [["1,234", "16,25 %", "01/02/2026"]]
    assert all("歧义" in row["reason"] for row in auto["products"]["summary"]["data"]["skipped"])
    implicit = run(app, session, source["ref"], "convert.types@1", {"conversions": [
        {"column": "amount", "target_type": "numeric", "on_error": "null"},
        {"column": "rate", "target_type": "percentage_to_float", "on_error": "null"}]})
    assert implicit["products"]["table"]["data"]["rows"] == [["1,234", "16,25 %", "01/02/2026"]]
    for number_format, date_format, amount, date in (("decimal_point", "%m/%d/%Y", 1234, "2026-01-02"),
                                                    ("decimal_comma", "%d/%m/%Y", 1.234, "2026-02-01")):
        declared = run(app, session, source["ref"], "convert.types@1", {"conversions": [
            {"column": "amount", "target_type": "numeric", "on_error": "keep", "format": number_format},
            {"column": "rate", "target_type": "percentage_to_float", "on_error": "keep", "format": "decimal_comma"},
            {"column": "date", "target_type": "datetime", "on_error": "keep", "format": date_format}]})
        [[actual, rate, stamp]] = declared["products"]["table"]["data"]["rows"]
        assert actual == amount and rate == pytest.approx(0.1625) and stamp.startswith(date)


def test_delimited_regional_numbers_and_missing_text_survive_upload_analysis_and_replacement(app, monkeypatch):
    web, session = Web(app), open_session(app)
    raw = b'amount;note\n"1.234";"NA"\n"2.345";"N/A"\n0;\n'
    parser = _table.import_parser
    settings = {"filename": ["regional.csv"], "delimiter": ["semicolon"]}
    route = f"/api/sessions/{session}/sources"
    with monkeypatch.context() as patch:
        patch.setattr(_table, "import_parser", lambda *args: "delimited@3:utf-8:semicolon")
        status, original, _ = web.handle("POST", route, settings, raw)
    assert status == 200
    status, source, _ = web.handle("POST", route + "/regional/replace",
                                   {**settings, "expected_version": ["1"]}, raw)
    assert status == 200 and source["version"] == 2
    cold = Web(create_app(app.store.root, app.config_dir))
    assert cold.handle("GET", f"{route}/{original['ref']}", {}, b"")[1]["rows"] == [[1.234, None], [2.345, None], [0, None]]
    rows = [["1.234", "NA"], ["2.345", "N/A"], [0, None]]
    assert cold.handle("GET", f"{route}/{source['ref']}", {}, b"")[1]["rows"] == rows
    assert parser("csv", "utf-8", "semicolon") == "delimited@5:utf-8:semicolon"

    _, structured, _ = web.handle("POST", route, {"filename": ["amounts.json"]}, b'{"amount":["1.234","2.345",0]}')
    for raw_source in (source, structured):
        assert raw_source["overview"]["number_format_choice"] == ["amount"]
        for method, columns in (("describe.numeric@1", {"column": "amount"}),
                                ("describe.numeric@2", {"columns": ["amount"]})):
            rejected = run(app, session, raw_source["ref"], method, columns, invalid=True)
            assert "格式有歧义" in rejected["message"]
    auto = run(app, session, source["ref"], "convert.types@1", {"auto": True})
    assert auto["products"]["table"]["data"]["rows"] == rows
    assert "歧义" in auto["products"]["summary"]["data"]["skipped"][0]["reason"]
    for fmt, expected, median in (("decimal_point", [1.234, 2.345, 0], 1.234),
                                  ("decimal_comma", [1234, 2345, 0], 1234)):
        converted = run(app, session, source["ref"], "convert.types@1", {"conversions": [
            {"column": "amount", "target_type": "numeric", "on_error": "keep", "format": fmt}]})
        assert amount_rows(converted) == expected
        meta = converted["products"]["table"]["meta"]
        assert meta["conversion"]["columns"][0]["format_choices"] == 2
        assert meta["conversion"]["columns"][0]["format"] == fmt
        assert "2 行原文" in meta["scope"]
        assert "number_formats" in json.dumps(app.transport.sent[-1], ensure_ascii=False)
        result = run(app, session, converted["products"]["table"]["ref"], "describe.numeric@1", {"column": "amount"})
        stats = result["products"]["summary"]["data"]
        assert (stats["median"], stats["zeros"]) == (median, 1)


def test_explicit_conversion_error_identifies_mode_and_format_field(app):
    session = open_session(app)
    ref = upload(Web(app), session, "units.csv", b"n\n1.234\n0\n")["ref"]
    method = "convert.types@1"
    spec = {"column": "n", "target_type": "numeric", "on_error": "keep"}
    conflict = run(app, session, ref, method, {"columns": ["n"], "conversions": [spec]}, invalid=True)
    assert conflict["path"] == ["args", "columns"] and "conversions" in conflict["message"]
    assert "auto" in signature(method)["params"]["columns"]["description"]
    error = run(app, session, ref, method, {"conversions": [dict(spec, decimal_point=".")]}, invalid=True)
    assert error["path"] == ["args", "conversions", 0, "decimal_point"]
    assert all(key in error["message"] for key in ("format", "decimal_point", "decimal_comma"))
    converted = run(app, session, ref, method, {"conversions": [dict(spec, format="decimal_comma")]})
    assert converted["products"]["table"]["data"]["rows"] == [[1234], [0]]


def test_declared_jsonl_conversion_separates_zero_bad_and_missing(app, tmp_path):
    web, session = Web(app), open_session(app)
    raw = (SAMPLES / "conversion.jsonl").read_bytes()
    source = upload(web, session, "conversion.jsonl", raw)
    choices = [("n", "numeric", "null"), ("pct", "percentage_to_float", "keep"),
               ("date", "date_int_to_datetime", "null"), ("suffix", "numeric_with_suffix", "keep"),
               ("flag", "bool", "keep")]
    specs = [{"column": col, "target_type": kind, "on_error": policy} for col, kind, policy in choices]
    found = run(app, session, source["ref"], "convert.types@1", {"conversions": specs})
    products = found["products"]
    assert products["table"]["data"]["rows"] == [[0, 0, "2024-02-29T00:00:00", 15000, False],
                                                 [None, 0.25, None, None, True]]
    assert products["table"]["data"]["rows"][0][-1] is False and type(products["table"]["data"]["rows"][0][0]) is int
    report = products["summary"]["data"]
    counts = lambda row: (row["original_missing"], row["converted"], row["failed"], row["new_missing"])
    assert [(row["column"], counts(row)) for row in report["columns"]] == [
        ("n", (0, 1, 1, 1)), ("pct", (0, 2, 0, 0)), ("date", (0, 1, 1, 1)), ("suffix", (1, 1, 0, 0)),
        ("flag", (0, 2, 0, 0))]
    assert report["effects"]["columns"]["date"]["failed_rows"] == [2]
    assert report["effects"]["columns"]["suffix"]["original_missing_rows"] == [2]
    assert report["effects"]["input_file_lines"] == [1, 2]
    [bound] = found["execution"]["inputs"]
    assert bound["file_version_id"] == source["file_version_id"] and bound["sha256"] == sha256(raw).hexdigest()
    assert products["summary"]["depends"] == [bound["source_id"]]
    type_details = products["table"]["data"]["column_types"]
    assert type_details == {"n": "numeric", "pct": "numeric", "date": "datetime", "suffix": "numeric", "flag": "bool"}
    after = create_app(app.store.root, app.config_dir)
    code, original, _ = Web(after).handle("GET", f"/api/sessions/{session}/sources/{source['ref']}", {}, b"")
    assert code == 200 and original["rows"][1] == ["bad", "25%", 20230229, None, True]
    assert original["file_version_id"] == source["file_version_id"]
    write_receipt(tmp_path / "receipt.json", {"conversion": found, "original_cold_read": original})


def test_automatic_diagnosis_and_application_keep_codes_and_ambiguous_values(app, tmp_path):
    web, session = Web(app), open_session(app)
    first = upload(web, session, "operations.tsv", (SAMPLES / "operations.tsv").read_bytes())
    second = upload(web, session, "conversion.jsonl", (SAMPLES / "conversion.jsonl").read_bytes())
    ambiguous = upload(web, session, "ambiguous.jsonl", b'{"date":"01/02/2026"}\n{"date":"02/01/2026"}\n')
    assert search_methods("类型诊断")[0]["id"] == "diagnose.types@1"
    assert signature("convert.types@1")["params"]["conversions"]["items"]["properties"]["target_type"]["enum"]
    diag = run(app, session, first["ref"], "diagnose.types@1", {})
    assert set(diag["products"]) == {"summary"}
    items = {row["column"]: row for row in diag["products"]["summary"]["data"]["columns"]}
    assert items["id"]["sample"][0] == "001" and not items["id"]["eligible"]
    assert items["amount"]["matched"] == 3 and items["amount"]["unmatched"] == 1 and not items["amount"]["eligible"]
    assert items["stamp"]["eligible"]
    auto_tsv = run(app, session, first["ref"], "convert.types@1", {"auto": True})
    assert [col["column"] for col in auto_tsv["products"]["summary"]["data"]["columns"]] == ["stamp"]
    assert auto_tsv["products"]["table"]["data"]["rows"][4][:3] == ["005", "坏值", "bad"]
    auto_jsonl = run(app, session, second["ref"], "convert.types@1", {"auto": True})
    auto_record = auto_jsonl["products"]["summary"]["data"]
    assert [col["column"] for col in auto_record["columns"]] == ["pct", "suffix"]
    assert auto_jsonl["products"]["table"]["data"]["rows"][1] == ["bad", 0.25, 20230229, None, True]
    auto_ambiguous = run(app, session, ambiguous["ref"], "convert.types@1", {"auto": True})
    assert "歧义" in auto_ambiguous["products"]["summary"]["data"]["skipped"][0]["reason"]
    assert auto_ambiguous["products"]["table"]["data"]["rows"] == [["01/02/2026"], ["02/01/2026"]]
    write_receipt(tmp_path / "receipt.json", {"diagnosis": diag, "auto_tsv": auto_tsv, "auto_jsonl": auto_jsonl,
                                            "ambiguous": auto_ambiguous})


def test_tsv_missing_and_conversion_results_have_actual_effects(app, tmp_path):
    web, session = Web(app), open_session(app)
    raw = (SAMPLES / "operations.tsv").read_bytes()
    source = upload(web, session, "operations.tsv", raw)
    source_rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig")), delimiter="\t"))
    independent = [row["amount"] or None for row in source_rows]
    keep = run(app, session, source["ref"], "clean.missing@1", {"columns": ["amount"], "strategy": "keep"})
    assert amount_rows(keep) == independent
    assert keep["products"]["summary"]["data"]["columns"][0]["remaining_missing"] == 2
    drop = run(app, session, source["ref"], "clean.missing@1", {"columns": ["amount"], "strategy": "drop"})
    assert amount_rows(drop) == [value for value in independent if value is not None] and "bad" in amount_rows(drop)
    assert drop["execution"]["receipt"]["effects"]["deleted_rows"] == [2, 4]
    specs = [{"column": "amount", "target_type": "numeric", "on_error": "keep"},
             {"column": "stamp", "target_type": "datetime", "on_error": "null", "format": "%Y-%m-%dT%H:%M:%S"},
             {"column": "group", "target_type": "category", "on_error": "keep"}]
    convert = run(app, session, source["ref"], "convert.types@1", {"conversions": specs})
    assert amount_rows(convert) == [0, None, 0, None, "bad", 4]
    reported = convert["products"]["summary"]["data"]["columns"]
    assert (reported[0]["converted"], reported[0]["failed"], reported[0]["new_missing"]) == (3, 1, 0)
    assert reported[1]["converted"] == 6 and reported[2]["categories"] == ["零", "全缺", "坏值", "有效"]
    parent = convert["products"]["table"]["ref"]
    mean = run(app, session, parent, "clean.missing@1", {"columns": ["amount"], "strategy": "fill_mean"})
    assert amount_rows(mean) == [0, 4 / 3, 0, 4 / 3, "bad", 4]
    mean_stats = mean["products"]["summary"]["data"]
    assert mean_stats["filled"] == 2 and mean_stats["deleted_rows"] == 0 and mean_stats["columns"][0]["excluded"] == 1
    assert mean["execution"]["receipt"]["effects"]["columns"]["amount"]["filled_rows"] == [2, 4]
    assert mean["products"]["table"]["parents"] == [parent] and mean["execution"]["inputs"][0]["ref"] == parent
    export = Web(app).handle("GET", f"/api/sessions/{session}/results/{mean['products']['table']['ref']}/files/csv", {}, b"")
    assert export[0] == 200
    by_key = {row["id"]: row["amount"] for row in csv.DictReader(io.StringIO(export[1].decode("utf-8-sig")))}
    assert float(by_key["002"]) == 4 / 3 and by_key["005"] == "bad" and by_key["001"] == "0"
    write_receipt(tmp_path / "receipt.json", {"keep": keep, "drop": drop, "convert": convert, "fill_mean": mean,
                                            "independent_raw_amounts": independent})


@pytest.mark.parametrize("strategy,expect", [("fill_mean", 2), ("fill_median", 2), ("fill_mode", 0), ("fill_constant", 0)])
def test_fill_strategies_keep_a_real_zero_and_report_unusable_columns(app, tmp_path, strategy, expect):
    web, session = Web(app), open_session(app)
    raw = b'{"amount":0,"flag":false,"empty":null,"bad":"x"}\n{"amount":4,"flag":true,"empty":null,"bad":null}\n{}\n'
    source = upload(web, session, "fill.jsonl", raw)
    options = {"strategy": strategy, "columns": ["amount", "flag", "empty", "bad"]}
    if strategy == "fill_constant":
        options["value"] = 0
    result = run(app, session, source["ref"], "clean.missing@1", options)
    outcome = result["products"]["summary"]["data"]
    rows = result["products"]["table"]["data"]["rows"]
    assert rows[0][:2] == [0, False] and rows[0][1] is False and rows[2][0] == expect
    measured = {item["column"]: item for item in outcome["columns"]}
    assert measured["amount"]["filled"] == 1
    if strategy == "fill_mode":
        assert rows[2][1] is False and "最先出现" in outcome["tie_rule"]
        assert measured["empty"]["status"] == "skipped"
    elif strategy == "fill_constant":
        assert measured["flag"]["status"] == "skipped" and "列类型" in measured["flag"]["reason"]
        assert measured["bad"]["status"] == "skipped" and rows[2][2] == 0
    else:
        assert rows[2][1:] == [None, None, None]
        assert [measured[col]["filled"] for col in ("flag", "empty", "bad")] == [0, 0, 0]
    write_receipt(tmp_path / "receipt.json", {strategy: result})


def test_invalid_rules_leave_no_execution_and_old_parser_reads_original(app, monkeypatch, tmp_path):
    web, session = Web(app), open_session(app)
    raw = (SAMPLES / "operations.tsv").read_bytes()
    with monkeypatch.context() as old:
        old.setattr(_table, "import_parser", lambda *_: "delimited@1")
        previous = upload(web, session, "operations.tsv", raw)
    current = upload(web, session, "operations.tsv", raw, replace=previous)
    for params in ({"conversions": [{"column": "absent", "target_type": "numeric", "on_error": "null"}]},
                   {"conversions": [{"column": "stamp", "target_type": "datetime", "format": "%Q", "on_error": "null"}]}):
        result = run(app, session, current["ref"], "convert.types@1", params, invalid=True)
        assert result["error"] == "Invalid"
    reopened = Web(create_app(app.store.root, app.config_dir))
    old_view = reopened.handle("GET", f"/api/sessions/{session}/sources/{previous['ref']}", {}, b"")[1]
    current_view = reopened.handle("GET", f"/api/sessions/{session}/sources/{current['ref']}", {}, b"")[1]
    assert old_view["rows"][0][0] == 1 and current_view["rows"][0][0] == "001"
    assert old_view["sha256"] == current_view["sha256"] == sha256(raw).hexdigest()
    assert old_view["file_version_id"] != current_view["file_version_id"]
    write_receipt(tmp_path / "receipt.json", {"delimited_at_1": old_view, "delimited_at_2": current_view})


def test_each_declared_conversion_keeps_bad_policy_and_category_types(app, tmp_path):
    web, session = Web(app), open_session(app)
    sample = [{"n": "0", "pct": "7%", "stamp": "2024-02-29", "code": 20240229,
               "suffix": "1.5万", "flag": "是", "category": 0},
              {"n": "Infinity", "pct": 0.25, "stamp": "2023-02-29", "code": 20230229,
               "suffix": "1谜", "flag": "保留", "category": False}, {"category": []}]
    raw = "\n".join(json.dumps(row, ensure_ascii=False) for row in sample).encode()
    source = upload(web, session, "validation.jsonl", raw)
    targets = ("numeric", "percentage_to_float", "datetime", "date_int_to_datetime", "numeric_with_suffix", "bool", "category")
    rules = [{"column": column, "target_type": target, "on_error": "keep" if column in ("pct", "flag") else "null",
              **({"format": "%Y-%m-%d"} if target == "datetime" else {})} for column, target in zip(sample[0], targets)]
    result = run(app, session, source["ref"], "convert.types@1", {"conversions": rules})
    rows = result["products"]["table"]["data"]["rows"]
    assert rows[0] == [0, 7 / 100, "2024-02-29T00:00:00", "2024-02-29T00:00:00", 15000, True, 0]
    assert rows[1] == [None, 0.25, None, None, None, "保留", False] and rows[1][-1] is False
    report = result["products"]["summary"]["data"]
    assert [row["failed"] for row in report["columns"]] == [1] * 7
    assert [row["new_missing"] for row in report["columns"]] == [1, 0, 1, 1, 1, 0, 1]
    category = report["columns"][-1]
    assert type(category["categories"][0]) is int and category["categories"][1] is False
    write_receipt(tmp_path / "receipt.json", result)
