"""V02-05 的 Excel 选表、个人文件身份、并发及存量回归。"""

from contextlib import closing
import json
import sqlite3
import sys
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
from xml.etree import ElementTree
from zipfile import ZipFile

from conftest import ORDERS, final, last_packet, tool, verdict
from openpyxl import Workbook

from data_kratos.app import create_app
from data_kratos.clients.web import Web
from data_kratos.evidence.read_api import execution_receipt, read_ref
from data_kratos.read.api import personal_file_list, personal_file_preview, request_answer
from data_kratos.runtime.api import confirm_source_description, open_session, revoke_source, submit_request, upload_source
from data_kratos.sources import _table, _xlsx


def book(amount=30, *, extra=True):
    wb = Workbook()
    orders = wb.active
    orders.title = "订单"
    for row in (["id", "amount", None, "amount"], ["甲", 0, 3, "=SUM(B2:C2)"],
                ["乙", amount, None, "=B3"], ["丙", None, None, None]):
        orders.append(row)
    if extra:
        wb.create_sheet("空表").append(["指标"])
        wb.create_sheet("无表头")
    data = BytesIO()
    wb.save(data)
    return data.getvalue()


def cached_book():
    """独立在 OOXML 中给第二个公式提供 30 的缓存，首条公式保空缓存。"""
    source, target = BytesIO(book()), BytesIO()
    with ZipFile(source) as archive, ZipFile(target, "w") as output:
        for item in archive.infolist():
            data = archive.read(item)
            if item.filename == "xl/worksheets/sheet1.xml":
                root = ElementTree.fromstring(data)
                cell = root.find(".//{*}c[@r='D3']")
                assert cell.find("{*}f").text == "B3"
                cell.find("{*}v").text = "30"
                data = ElementTree.tostring(root, encoding="utf-8")
            output.writestr(item, data)
    return target.getvalue()


def upload(web, session, data, command_id, *, name="订单.xlsx", replace=None, expected=None):
    path = f"/api/sessions/{session}/sources"
    query = {"filename": [name], "command_id": [command_id]}
    if replace is not None:
        path += f"/{replace}/replace"
        query["expected_version"] = [str(expected)]
    code, result, _ = web.handle("POST", path, query, data)
    return code, result


def choose(web, session, ticket, worksheet="订单"):
    code, result, _ = web.handle("POST", f"/api/sessions/{session}/source-imports/{ticket}/select", {},
                                 json.dumps({"worksheet": worksheet}).encode())
    return code, result


def listing(web, session):
    return web.handle("GET", f"/api/sessions/{session}/sources", {}, b"")[1]


def test_workbook_rates_keep_stored_scale_and_isolate_unresolved_cells(app):
    from test_v02_cleaning import run

    wb = Workbook()
    sheet = wb.active
    sheet.title = "订单"
    sheet.append(["id", "rate", "target", "plain", "text", "base"])
    sheet.append(["A", .8, .9, .8, .8, 200])
    sheet.append(["B", "80%", .9, 80, "80%", 100])
    sheet.append(["C", 80, .9, None, None, 10])
    sheet.append(["D", .008, .9, 0, 0, 50])
    for cell in ("B2", "B5", "C2", "C3", "C4", "C5", "E2", "E5"):
        sheet[cell].number_format = "0.00%"
    sheet["D2"].number_format = '0.0"%"'
    sheet["D3"].number_format = r"0.0\%"
    buf = BytesIO()
    wb.save(buf)
    web, session = Web(app), open_session(app)
    code, src = upload(web, session, buf.getvalue(), "rates-1")
    assert code == 200
    formats = src["table_info"]["percentage_columns"]
    assert set(formats) == {"rate", "target", "text"}
    assert formats["rate"] == {"formatted_cells_stored_as": "比例小数", "formatted": 2, "other_unconfirmed": 2}
    assert formats["target"]["formatted"] == 4
    auto = run(app, session, src["ref"], "convert.types@1", {"auto": True, "columns": ["rate", "target", "text"]})
    automatic = auto["products"]["table"]["data"]
    assert [row[4] for row in automatic["rows"]] == [.8, .8, None, 0]
    assert automatic["rows"][1][1] == "80%" and automatic["rows"][2][1] == 80
    assert automatic["rate_exclusions"] == {"rate": [2, 3]}
    assert auto["execution"]["inputs"][0]["percentage_columns"] == formats

    def convert(policy, ref):
        return run(app, session, ref, "convert.types@1", {"conversions": [
            dict(column=c, target_type="percentage_to_float", on_error=policy) for c in ("rate", "target")]})

    fixed = convert("keep", auto["products"]["table"]["ref"])
    table = fixed["products"]["table"]
    assert [row[1] for row in table["data"]["rows"]] == [.8, .8, 80, .008]
    assert table["data"]["rate_exclusions"] == {"rate": [3]}
    assert "rate" not in table["meta"]["column_units"]
    assert "rate" not in table["meta"]["table_facts"].get("columns", {})
    assert table["meta"]["unscaled_preview_rows"] == {"rate": [3]}
    basis = json.loads(app.transport.sent[-1]["body"]["messages"][-1]["content"])
    reviewed = next(e for e in basis["evidence"] if e["ref"] == table["ref"])
    assert reviewed["profile"]["rate"] == {"unscaled_count": 1}
    assert reviewed["unscaled_rows_1based"] == {"rate": [3]}
    assert table["meta"]["column_units"]["target"] == "比例小数"
    assert "直接沿用" in table["meta"]["calculations"][0]["formula"]
    assert "除以 100" not in table["meta"]["calculations"][1]["formula"]
    cols = fixed["products"]["summary"]["data"]["effects"]["columns"]
    assert cols["rate"]["known_scale_rows"] == [1, 4] and cols["rate"]["failed_rows"] == [3]
    assert cols["target"]["known_scale_rows"] == [1, 2, 3, 4]
    cleared = convert("null", table["ref"])["products"]["table"]["data"]
    assert [row[1] for row in cleared["rows"]] == [.8, .8, None, .008]
    renamed = run(app, session, table["ref"], "transform.table@1", {"steps": [
        {"op": "sort", "keys": [{"column": "id", "direction": "desc"}]},
        {"op": "rename", "columns": {"rate": "value"}}]})["products"]["table"]
    assert renamed["data"]["rate_exclusions"] == {"value": [2]}
    result = run(app, session, renamed["ref"], "derive.columns@1", {"formulas": [
        dict(name="pp", op="percentage_points", left="target", right="value"),
        dict(name="growth", op="relative_change", left="target", right="value"),
        dict(name="amount", op="product", left="base", right="value")]})
    rows = result["products"]["table"]["data"]["rows"]
    assert rows[1][1] == 80 and rows[1][-3:] == [None, None, None]
    assert rows[0][-3:] == [89.2, 11150, .4] and rows[-1][-3:] == [10, 12.5, 160]
    grouped = run(app, session, renamed["ref"], "aggregate.groups@1", {"group_by": [], "aggregations": [
        dict(name="avg", op="MEAN", column="value"), dict(name="rows", op="SIZE")]})
    assert grouped["products"]["table"]["data"]["rows"] == [[.536, 4]]
    assert grouped["products"]["table"]["data"]["rate_scales"] == {"avg": 1}
    assert personal_file_preview(app, src["file_id"], src["file_version_id"], "订单")["rows"][1][1] == "80%"
    sheet["B2"].number_format = "General"
    sheet["B5"].number_format = "General"
    replacement = BytesIO()
    wb.save(replacement)
    code, new = upload(web, session, replacement.getvalue(), "rates-2", replace=src["name"], expected=1)
    assert code == 200 and "rate" not in new["table_info"]["percentage_columns"]
    changed = convert("keep", new["ref"])
    assert changed["products"]["table"]["data"]["rate_exclusions"]["rate"] == [1, 3, 4]
    cold = create_app(app.store.root, app.config_dir)
    old = read_ref(cold.store, session, renamed["ref"])
    assert old["data"]["rate_exclusions"] == {"value": [2]}
    assert old["data"]["rows"][1][1] == 80


def test_workbook_ticket_sheet_selection_and_cached_values(app):
    web = Web(app)
    session, other = open_session(app), open_session(app)
    data = cached_book()
    code, ticket = upload(web, session, data, "select-1")
    assert code == 200 and ticket["worksheets"] == ["订单", "空表"]
    assert not listing(web, session) and not personal_file_list(app)
    assert choose(web, other, ticket["ticket_id"])[0] == 404
    assert choose(web, session, ticket["ticket_id"], "无表头")[0] == 400
    assert not personal_file_list(app)
    code, result = choose(web, session, ticket["ticket_id"])
    assert code == 200 and result["sha256"] == sha256(data).hexdigest()
    assert result["worksheet"] == "订单" and result["columns"] == ["id", "amount", "column_3", "amount_2"]
    assert result["table_info"]["header"] == ["id", "amount", None, "amount"]
    assert result["table_info"]["range"]["last_row"] == 4
    assert result["table_info"]["missing_formula_caches"] == 1
    assert choose(web, session, ticket["ticket_id"]) == (200, result)
    assert upload(web, session, data, "select-1") == (200, result)
    assert choose(web, session, ticket["ticket_id"], "空表")[0] == 409
    assert upload(web, session, book(41), "select-1")[0] == 409
    current = personal_file_preview(app, result["file_id"], result["file_version_id"], "订单")
    assert current["rows"] == [["甲", 0, 3, None], ["乙", 30, None, 30], ["丙", None, None, None]]
    empty = personal_file_preview(app, result["file_id"], result["file_version_id"], "空表")
    assert empty["row_count"] == 0 and empty["returned"] == 0 and empty["columns"][0]["name"] == "指标"
    view = web.handle("GET", f"/api/sessions/{session}/sources/{result['ref']}", {}, b"")[1]
    assert view["rows"] == current["rows"] and view["worksheet"] == "订单"

    single = upload(web, session, book(11, extra=False), "auto")[1]
    assert single["worksheet"] == "订单" and single["ref"] != result["ref"]


def test_excel_import_preview_compute_and_audit_share_parse_but_recheck_original(app, monkeypatch):
    monkeypatch.setattr(_table, "_cache", OrderedDict())
    web, session = Web(app), open_session(app)
    raw = cached_book()
    parsed = []
    read = _xlsx.read

    def tracked(data, worksheet):
        parsed.append((sha256(data).hexdigest(), worksheet))
        return read(data, worksheet)

    monkeypatch.setattr(_xlsx, "read", tracked)
    _, ticket = upload(web, session, raw, "preview-v1")
    code, first = choose(web, session, ticket["ticket_id"])
    assert code == 200
    from data_kratos.sources.read_api import read_version
    assert len(read_version(app.store, session, first["ref"]).frame) == 3
    path = f"/api/sessions/{session}/sources/{first['ref']}"
    personal = f"/api/personal-files/{first['file_id']}/versions/{first['file_version_id']}/preview"
    app.transport.steps[:] = [
        lambda _: tool("metadata", "inspect", kind="source", ref=first["ref"]),
        lambda _: final("这是工作簿的列定义。\n<!--claims:none-->"),
    ]
    submit_request(app, session, "只看列定义")
    assert len(app.transport.sent) == 2 and parsed == [(first["sha256"], "订单")]
    assert "rows" not in last_packet(app.transport.sent, "metadata")

    for offset, row in ((0, ["甲", 0, 3, None]), (1, ["乙", 30, None, 30]), (0, ["甲", 0, 3, None])):
        code, page, _ = web.handle("GET", path, {"limit": ["1"], "after": [str(offset)]}, b"")
        assert code == 200 and page["row_count"] == 3 and page["rows"] == [row]
        assert page["next_offset"] == offset + 1 and page["table_info"]["missing_formula_caches"] == 1
    assert web.handle("GET", personal, {"worksheet": ["订单"]}, b"")[1]["rows"][1] == ["乙", 30, None, 30]
    assert parsed == [(first["sha256"], "订单")]

    def audit(body):
        payload = json.loads(body["messages"][-1]["content"])
        [preview] = [item for item in payload["evidence"] if item["kind"] == "preview"]
        assert preview["sources"] == [first["ref"]] and preview["offset"] == 1
        assert preview["rows"] == [{"id": "乙", "amount": 30, "column_3": None, "amount_2": 30}]
        return verdict("b1")

    app.transport.steps[:] = [
        lambda _: tool("second_row", "inspect", kind="source", ref=first["ref"], limit=1, offset=1),
        lambda _: final("第二行是 30。\n<!--claims:new-->"),
        audit,
    ]
    submit_request(app, session, "第二行金额是多少")
    assert len(app.transport.sent) == 5 and not app.transport.steps
    assert parsed == [(first["sha256"], "订单")]

    code, second = upload(web, session, book(90, extra=False), "preview-v2", replace=first["name"], expected=1)
    assert code == 200 and second["file_id"] == first["file_id"] and second["sha256"] != first["sha256"]
    current_path = f"/api/sessions/{session}/sources/{second['ref']}"
    assert web.handle("GET", current_path, {}, b"")[1]["rows"][1][1] == 90
    assert web.handle("GET", path, {}, b"")[1]["rows"][1][1] == 30

    artifact = app.store.root / "artifacts" / first["sha256"][:2] / first["sha256"]
    artifact.write_bytes(b"damaged")
    for endpoint, query in ((path, {}), (personal, {"worksheet": ["订单"]})):
        code, error, _ = web.handle("GET", endpoint, query, b"")
        assert (code, error["error"]) == (400, "Corrupt")
    artifact.unlink()
    assert web.handle("GET", path, {}, b"")[0] == 404
    revoke_source(app, session, first["ref"])
    assert web.handle("GET", path, {}, b"")[0] == 403
    assert web.handle("GET", personal, {"worksheet": ["订单"]}, b"")[0] == 403
    assert web.handle("GET", current_path, {}, b"")[1]["rows"][1][1] == 90


def test_excel_selection_is_actual_execution_input_and_old_answer_survives_replace(app):
    web = Web(app)
    session = open_session(app)
    first = upload(web, session, book(extra=False), "first")[1]
    second = upload(web, session, book(52, extra=False), "second")[1]
    third = upload(web, open_session(app), book(61, extra=False), "third")[1]
    assert len({x["file_id"] for x in (first, second, third)}) == 3
    assert (first["version"], second["version"], third["version"]) == (1, 1, 1)
    confirm_source_description(app, session, first["ref"], 0,
                               {"grain": "每行一笔订单", "columns": {"amount": {"meaning": "实付", "unit": "元"}}})
    app.transport.steps[:] = [
        lambda body: tool("calc", "run_analysis", mode="method", method="describe.numeric@1",
                          args={"input": "orders", "column": "amount"}, inputs=[{"name": "orders", "ref": first["ref"]}]),
        lambda body: final("中位数 15 元。[[p1]]\n<!--claims:new-->"),
        lambda body: verdict("b1"),
    ]
    turn = submit_request(app, session, "统计第一份工作簿金额")
    result = last_packet(app.transport.sent, "calc")
    [entry] = result["results"]
    assert entry["stats"]["median"] == 15 and entry["stats"]["valid"] == 2
    [bound] = execution_receipt(app.store, session, result["execution_id"])["inputs"]
    assert (bound["file_version_id"], bound["worksheet"], bound["description_revision"]) == (
        first["file_version_id"], "订单", 1)
    bad = upload(web, session, b"invalid workbook", "bad", replace=first["name"], expected=1)
    assert bad[0] == 400 and "Excel 工作簿" in bad[1]["detail"]
    assert next(x for x in listing(web, session) if x["name"] == first["name"])["version"] == 1
    replacement_bytes = book(90, extra=False)
    replacement = upload(web, session, replacement_bytes, "replace", replace=first["name"], expected=1)[1]
    assert replacement["file_id"] == first["file_id"] and replacement["version"] == 2
    assert upload(web, session, replacement_bytes, "replace", replace=first["name"], expected=1)[1] == replacement
    after_restart = create_app(app.store.root, app.config_dir)
    files = {item["file_id"]: item for item in personal_file_list(after_restart)}
    assert [item["version"] for item in files[first["file_id"]]["versions"]] == [2, 1]
    assert [item["version"] for item in files[second["file_id"]]["versions"]] == [1]
    assert personal_file_preview(after_restart, first["file_id"], first["file_version_id"])["rows"][1][1] == 30
    assert personal_file_preview(after_restart, replacement["file_id"], replacement["file_version_id"])["rows"][1][1] == 90
    assert personal_file_preview(after_restart, second["file_id"], second["file_version_id"])["rows"][1][1] == 52
    assert request_answer(after_restart, session, turn["request_id"])["answer_id"] == turn["answer_id"]
    assert read_ref(after_restart.store, session, entry["ref"])["data"]["median"] == 15


def test_excel_replace_commit_is_conditional_under_concurrent_selection(app):
    session = open_session(app)
    web = Web(app)
    first = upload(web, session, book(extra=False), "original")[1]
    ids = [upload(web, session, book(value), f"attempt-{value}", replace=first["name"], expected=1)[1]["ticket_id"]
           for value in (80, 90)]
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda ticket: choose(web, session, ticket), ids))
    assert sorted(code for code, _ in results) == [200, 409]
    assert len(personal_file_list(app)[0]["versions"]) == 2


def test_legacy_source_migration_keeps_versions_and_revoked_state(app):
    session = open_session(app)
    old = upload_source(app, session, "orders.csv", ORDERS.read_bytes())
    current = upload_source(app, session, "orders.csv", ORDERS.read_bytes())
    revoke_source(app, session, old["ref"])
    with closing(sqlite3.connect(app.store.root / "kratos.db")) as connection, connection:
        for table in ("source_imports", "source_files", "file_versions", "personal_files"):
            connection.execute(f"DROP TABLE {table}")
    restarted = create_app(app.store.root, app.config_dir)
    [file] = personal_file_list(restarted)
    assert [(v["version"], v["sha256"], v["status"]) for v in file["versions"]] == [
        (2, current["sha256"], "available"), (1, old["sha256"], "revoked")]
    assert personal_file_list(create_app(app.store.root, app.config_dir)) == [file]
    assert listing(Web(restarted), session)[0]["ref"] == current["ref"]


def test_bad_excel_and_missing_engine_register_nothing(app, monkeypatch):
    data = book()
    wb = Workbook()
    wb.active["A2"] = "只有数据没有表头"
    empty_header = BytesIO()
    wb.save(empty_header)
    web = Web(app)
    session = open_session(app)
    assert upload(web, session, empty_header.getvalue(), "bad")[0] == 400
    monkeypatch.setitem(sys.modules, "openpyxl", None)
    code, error = upload(web, session, data, "engine")
    assert code == 404 and "openpyxl" in error["detail"]
    assert not listing(web, session) and not personal_file_list(app)
