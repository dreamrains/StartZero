"""V02-06 正常导入、预览、分析与换版的回归见证。"""

import json
from hashlib import sha256
from pathlib import Path

import pytest
from conftest import final, last_packet, tool, verdict

from data_kratos.app import create_app
from data_kratos.clients.web import Web
from data_kratos.evidence.read_api import execution_receipt
from data_kratos.read.api import personal_file_list, personal_file_preview, request_answer, source_detail
from data_kratos.runtime.api import open_session, submit_request
from data_kratos.storage.api import get_artifact

SAMPLES = Path(__file__).resolve().parents[1] / "docs/design/evidence/v0.2-preflight/samples"
CASES = (
    ("operations.tsv", "amount", [6, 3, 2, 1, 2, 0], b"group\tamount\n\xff", "无法按所选 UTF-8 解码"),
    ("records.json", "amount", [3, 1, 2, 0, 1, 0], b'[{"amount":0},1]', "第 2 条记录须为对象"),
    ("columns.json", "amount", [2, 1, 1, 0, 1, 0], b'{"name":[1],"amount":[0,1]}', "无法确定共同索引"),
    ("conversion.jsonl", "date", [2, 2, 0, 0, 0, 20235229], (SAMPLES / "bad-record.jsonl").read_bytes(),
     "JSONL 第 2 行：重复键 'amount'"),
)


def _upload(web, session, filename, data, command, *, previous=None, **settings):
    base = f"/api/sessions/{session}/sources"
    query = {"filename": [filename], "command_id": [command], **{key: [value] for key, value in settings.items()}}
    if previous is not None:
        base += f"/{previous['name']}/replace"
        query["expected_version"] = [str(previous["version"])]
    return web.handle("POST", base, query, data)[:2]


@pytest.mark.parametrize("filename,column,expected,bad,reason", CASES, ids=[case[0] for case in CASES])
def test_normal_text_import_analysis_and_replacement(app, tmp_path, filename, column, expected, bad, reason):
    web, session = Web(app), open_session(app)
    data = (SAMPLES / filename).read_bytes()
    code, source = _upload(web, session, filename, data, "original")
    assert code == 200
    base = f"/api/sessions/{session}/sources"
    code, before, _ = web.handle("GET", f"{base}/{source['ref']}", {}, b"")
    assert (code, before["requested"], before["returned"], before["row_count"]) == (200, 10, expected[0], expected[0])
    assert get_artifact(app.store, before["sha256"]) == data
    assert before["sha256"] == sha256(data).hexdigest()
    revisions = {"grain": "原始记录", "columns": {column: {"meaning": "选定列"}}, "expected_revision": 0}
    assert web.handle("POST", f"{base}/{source['ref']}/description", {}, json.dumps(revisions).encode())[0] == 200
    if filename.endswith(".tsv"):
        assert before["columns"] == ["id", "group", "amount", "stamp", "note"]
        assert [row[-1] for row in before["rows"]] == ["制表\t符", "跨\n行", None, None, None, None]
    elif filename == "records.json":
        assert before["columns"] == ["name", "amount", "flag"]
        assert before["rows"] == [["线上", 0, False], ["门店", None, None], ["其它", None, None]]
        assert type(before["rows"][0][1]) is int and before["rows"][0][2] is False
    elif filename == "columns.json":
        assert before["columns"] == ["name", "amount"] and before["rows"] == [["线上", 0], ["门店", None]]
    else:
        assert before["rows"] == [["0", "0%", 20240229, "1.5万", False],
                                  ["bad", "25%", 20230229, None, True]]
        assert before["line_numbers"] == [1, 2]

    app.transport.steps[:] = [
        lambda body: tool("calc", "run_analysis", mode="method", method="describe.numeric@1",
                          args={"input": "data", "column": column}, inputs=[{"name": "data", "ref": source["ref"]}]),
        lambda body: final(f"所选列的中位数为 {expected[-1]}。[[p1]]\n<!--claims:new-->"),
        lambda body: verdict("b1"),
    ]
    question = submit_request(app, session, f"请计算 {filename} 的 {column} 中位数")
    packet = last_packet(app.transport.sent, "calc")
    [result] = packet["results"]
    stats = result["stats"]
    assert [stats[key] for key in ("rows_total", "valid", "missing", "non_numeric", "zeros", "median")] == expected
    execution = execution_receipt(app.store, session, packet["execution_id"])
    [bound] = execution["inputs"]
    assert (bound["file_version_id"], bound["sha256"], bound["description_revision"]) == (
        source["file_version_id"], source["sha256"], 1)

    code, error = _upload(web, session, filename, bad, "bad-replacement", previous=source)
    assert code == 400 and reason in error["detail"]
    assert web.handle("GET", base, {}, b"")[1][0]["ref"] == source["ref"]
    [personal] = personal_file_list(app)
    assert [version["version"] for version in personal["versions"]] == [1]
    parser = personal["versions"][0]["parser"]
    assert parser == {"tsv": "delimited@5:utf-8:extension", "json": "json@1", "jsonl": "jsonl@1"}[Path(filename).suffix[1:]]
    code, current, _ = web.handle("GET", f"{base}/source:{source['name']}", {}, b"")
    assert code == 200 and current["description"]["revision"] == 1 and current["rows"] == before["rows"]

    old, new = {"operations.tsv": (b"\t0\t", b"\t2\t"), "records.json": (b'"amount":0', b'"amount":2'),
                "columns.json": (b"[0,null]", b"[2,null]"), "conversion.jsonl": (b"20240229", b"20240228")}[filename]
    replacement = data.replace(old, new, 1)
    code, updated = _upload(web, session, filename, replacement, "valid-replacement", previous=source)
    assert code == 200 and updated["version"] == 2 and updated["file_id"] == source["file_id"]
    restarted = create_app(app.store.root, app.config_dir)
    after_restart = personal_file_preview(restarted, source["file_id"], source["file_version_id"])
    assert after_restart["rows"] == before["rows"]
    assert request_answer(restarted, session, question["request_id"])["answer_id"] == question["answer_id"]
    (tmp_path / "receipt.json").write_text(json.dumps({"original": source, "preview": before, "parser": parser,
        "execution": execution, "stats": stats, "answer_id": question["answer_id"], "failed_replace_status": 400,
        "error": error, "pointer_after_failure": current["ref"], "successful_replace": updated,
        "original_after_restart": after_restart, "provider_calls": 0}, ensure_ascii=False, indent=2), encoding="utf-8")


def test_bom_gb18030_and_jsonl_physical_lines(app):
    web, session = Web(app), open_session(app)
    term = '地区\tamount\t备注\n深圳\t0\t"内\t制表"\n广州\t\t\n'
    for encoding in ("utf-8-sig", "gb18030"):
        setting = {"encoding": "gb18030"} if encoding == "gb18030" else {}
        code, row = _upload(web, session, encoding + ".tsv", term.encode(encoding), encoding, **setting)
        assert code == 200
        assert source_detail(app, session, row["ref"], 10)["rows"] == [["深圳", 0, "内\t制表"], ["广州", None, None]]
    lines = '\r\n{"甲":"一\u2028二","amount":0}\r\n \t\r\n{"amount":null,"乙":false}\r\n'
    code, source = _upload(web, session, "lines.jsonl", lines.encode("utf-8-sig"), "lines")
    assert code == 200 and source["columns"] == ["甲", "amount", "乙"]
    first = source_detail(app, session, source["ref"], 1)
    second = source_detail(app, session, source["ref"], 1, offset=1)
    assert (first["line_numbers"], first["rows"]) == ([2], [["一\u2028二", 0, None]])
    assert (second["line_numbers"], second["rows"]) == ([4], [[None, None, False]])
    code, error = _upload(web, session, "lines.jsonl", b'\xef\xbb\xbf\n{}\n\xff', "bad-encoding")
    assert code == 400 and "JSONL 第 3 行不是有效的 UTF-8" in error["detail"]


def test_declared_format_preserves_source_bytes_and_failed_replacement(app):
    web, session = Web(app), open_session(app)
    code, original = _upload(web, session, "orders.csv", b"amount\n0\n", "original")
    assert code == 200 and source_detail(app, session, original["ref"], 1)["rows"] == [[0]]
    mislabeled = "name,amount\r\ncafé£,0\r\n".encode("cp1252")
    assert mislabeled.decode("gb18030") != mislabeled.decode("cp1252")
    code, error = _upload(web, session, "orders.csv", mislabeled, "cp1252", previous=original)
    assert code == 400 and "编码" in error["detail"]
    code, error = _upload(web, session, "orders.csv", b"name;amount\nshop;0\n", "separator", previous=original)
    assert code == 400 and "分隔符" in error["detail"]
    assert source_detail(app, session, "source:orders", 1)["ref"] == original["ref"]

    data = "地区;amount\r\n深圳;0\r\n广州;5\r\n".encode("gb18030")
    code, replacement = _upload(web, session, "orders.csv", data, "new", previous=original,
                                encoding="gb18030", delimiter="semicolon")
    assert code == 200 and replacement["version"] == 2
    assert replacement["table_info"] == {"encoding": "gb18030", "delimiter": "semicolon"}
    assert get_artifact(app.store, replacement["sha256"]) == data
    assert _upload(web, session, "orders.csv", data, "new", previous=original,
                   encoding="gb18030", delimiter="comma")[0] == 409
    reopened = create_app(app.store.root, app.config_dir)
    preview = personal_file_preview(reopened, replacement["file_id"], replacement["file_version_id"])
    assert preview["rows"] == [["深圳", 0], ["广州", 5]] and source_detail(reopened, session, original["ref"], 1)["rows"] == [[0]]
    app.transport.steps[:] = [
        lambda _: tool("check", "run_analysis", mode="method", method="describe.numeric@1",
                       args={"input": "data", "column": "amount"}, inputs=[{"name": "data", "ref": replacement["ref"]}]),
        lambda _: final("已核登记结果。[[p1]]\n<!--claims:new-->"), lambda _: verdict("b1")]
    done = submit_request(app, session, "请复算已确认格式的金额中位数")
    assert done["state"] == "committed"
    [result] = last_packet(app.transport.sent, "check")["results"]
    assert result["stats"]["median"] == 2.5


def test_two_rectangular_layouts_require_explicit_delimiter_before_replacement(app):
    web, session = Web(app), open_session(app)
    _, original = _upload(web, session, "region.csv", b"date,region\n2026-11-30,West\n", "base")
    ambiguous = b"date;store,region\n2026-12-01;Shanghai,East\n2026-12-02;Beijing,North\n"
    status, failure = _upload(web, session, "region.csv", ambiguous, "ambiguous", previous=original)
    assert status == 400 and "分隔符" in failure["detail"]
    assert source_detail(app, session, "source:region", 10)["ref"] == original["ref"]
    assert len(personal_file_list(app)[0]["versions"]) == 1
    status, saved = _upload(web, session, "region.csv", ambiguous, "semicolon", previous=original, delimiter="semicolon")
    assert status == 200 and saved["version"] == 2
    assert saved["columns"] == ["date", "store,region"]
    assert source_detail(app, session, saved["ref"], 10)["rows"][0] == ["2026-12-01", "Shanghai,East"]
    status, comma = _upload(web, session, "region.csv", ambiguous, "comma", previous=saved, delimiter="comma")
    assert status == 200 and comma["columns"] == ["date;store", "region"]
    reopened = create_app(app.store.root, app.config_dir)
    assert source_detail(reopened, session, original["ref"], 10)["rows"] == [["2026-11-30", "West"]]


def test_quoted_delimiters_and_multiline_fields_keep_the_default_layout(app):
    web, session = Web(app), open_session(app)
    raw = b'id,"label;extra"\nA,"one;two\nthree"\nB,"four;five"\n'
    status, source = _upload(web, session, "quoted.csv", raw, "quoted")
    assert status == 200, source
    assert source_detail(app, session, source["ref"], 10)["rows"] == [["A", "one;two\nthree"], ["B", "four;five"]]
    status, source = _upload(web, session, "single.csv", b'name\n"Shanghai;East"\n"Beijing;North"\n', "single")
    assert status == 200
    assert source_detail(app, session, source["ref"], 10)["rows"] == [["Shanghai;East"], ["Beijing;North"]]


@pytest.mark.parametrize("filename,data,reason", [
    ("bad.json", b'[{"meta":{"x":1,"x":2}}]', "重复键 'x'"),
    ("bad.json", b'[{"amount":0}', "第 1 行、第 14 列语法错误"),
    ("bad.json", b'{"amount":0}', "列 'amount' 须为数组"),
    ("bad.json", b'{"amount":[0,NaN]}', "非有限值"),
    ("bad.json", b'[{"text":"\\ud800"}]', "无效 Unicode"),
    ("bad.json", b'\xff', "不是有效的 UTF-8"),
    ("bad.json", b'[]', "没有可识别的列"),
    ("bad.jsonl", b'{}\n\n[1]\n', "JSONL 第 3 行须为对象"),
    ("bad.jsonl", b'{}\n\n{"amount":', "JSONL 第 3 行"),
    ("bad.jsonl", b'{}\n\n{}\n', "没有可识别的列"),
    ("bad.tsv", b'amount\tnote\n0\t"unfinished\n', "TSV 表格"),
])
def test_invalid_text_has_location_and_registers_no_source(app, filename, data, reason):
    web, session = Web(app), open_session(app)
    code, error = _upload(web, session, filename, data, "bad")
    assert code == 400 and reason in error["detail"]
    assert web.handle("GET", f"/api/sessions/{session}/sources", {}, b"")[1] == []
    assert personal_file_list(app) == []


def test_empty_defined_table_and_nested_values_have_distinct_outcomes(app):
    web, session = Web(app), open_session(app)
    code, empty = _upload(web, session, "empty.json", b'{"amount":[],"name":[]}', "empty")
    assert code == 200 and empty["columns"] == ["amount", "name"]
    assert source_detail(app, session, empty["ref"], 10)["note"] == "空表，无可分析记录"
    source_bytes = b'[{"meta":{"x":0},"":1,"column_2":3},{"meta":7},{"meta":[false,null]}]'
    code, source = _upload(web, session, "nested.json", source_bytes, "nested")
    assert code == 200 and source["columns"] == ["meta", "column_2_2", "column_2"]
    assert source_detail(app, session, source["ref"], 1)["rows"] == [[{"x": 0}, 1, 3]]
    assert source_detail(app, session, source["ref"], 3)["rows"][2][0] == [False, None]
    app.transport.steps[:] = [
        lambda body: tool("nested", "run_analysis", mode="method", method="describe.numeric@1",
                          args={"input": "data", "column": "meta"}, inputs=[{"name": "data", "ref": source["ref"]}]),
        lambda body: final("请先明确要取哪个字段。<!--claims:none-->"),
    ]
    submit_request(app, session, "对 meta 直接做数值分析")
    packet = last_packet(app.transport.sent, "nested")
    assert "含结构值" in packet["message"] and "execution_id" not in packet
