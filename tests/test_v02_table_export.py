"""V02-12 的导出、文件原件和失效出口，经正常请求与 HTTP 读面复验。"""

import csv
import io
import json
import sqlite3
from datetime import datetime
from hashlib import sha256
from urllib.parse import unquote
from zipfile import ZipFile

import pytest
from openpyxl import load_workbook

from conftest import final, handoff, last_packet, tool, verdict
from test_v02_cleaning import SAMPLES, upload, write_receipt
from test_v02_transform import clean_source, table

from data_kratos.app import create_app
from data_kratos.clients.web import Web
from data_kratos.contracts.errors import Invalid
from data_kratos.evidence import _table_exports
from data_kratos.evidence.read_api import execution_receipt
from data_kratos.llm.api import ScriptedTransport
from data_kratos.read.api import read_answer, source_detail
from data_kratos.runtime.api import open_session, revoke_source, submit_request
from data_kratos.storage.api import get_artifact, list_model_calls, read_attempt, read_result, record_legacy_file_review


FORMATS = ["csv", "xlsx", "json"]


def export(app, session, ref, formats=FORMATS, *, question="不要报告，只原样导出这张表"):
    call = f"export_{len(app.transport.sent)}"
    args = {"formats": formats} if formats is not None else {}
    app.transport.steps[:] = [
        lambda body: tool(call, "run_analysis", mode="export", inputs=[{"name": "table", "ref": ref}], **args),
        lambda body: final(handoff("", *({"kind": "file", "ref": "p1", "format": fmt}
                                        for fmt in formats or ["csv"]), claim="none")),
    ]
    request = submit_request(app, session, question)
    packet = last_packet(app.transport.sent, call)
    assert request["state"] == "committed" and request["executions"] == 0
    assert read_attempt(app.store, request["attempt_id"])["facts"]["exports"] == 1
    receipt = execution_receipt(app.store, session, packet["execution_id"])
    answer = read_answer(app, session, request["answer_id"])
    [product] = answer["product_views"]
    assert product["kind"] == "export" and product["ref"] == packet["results"][0]["ref"]
    assert request["calls"] == 2 and answer["review"]["state"] == "none"
    return {"request": request, "receipt": receipt, "answer": answer, "product": product}


def fetch(web, session, ref, fmt, answer_id=None):
    query = {"answer_id": [answer_id]} if answer_id else {}
    return web.handle("GET", f"/api/sessions/{session}/results/{ref}/files/{fmt}", query, b"")


def save_verified_downloads(web, session, record, directory):
    files = {}
    directory.mkdir(exist_ok=True)
    for file in record["product"]["files"]:
        fmt = file["format"]
        if file["status"] != "available":
            continue
        code, raw, headers = fetch(web, session, record["product"]["ref"], fmt, record["answer"]["answer_id"])
        assert code == 200 and sha256(raw).hexdigest() == file["sha256"]
        assert headers["Content-Type"] == file["media_type"]
        assert unquote(headers["Content-Disposition"].split("''", 1)[1]) == file["filename"]
        assert get_artifact(web.app.store, file["sha256"]) == raw
        target = directory / f"download.{fmt}"
        target.write_bytes(raw)
        files[fmt] = {**file, "path": str(target), "bytes": len(raw), "headers": headers}
    return files


def setup_result(app):
    web, session = Web(app), open_session(app)
    source = upload(web, session, "operations.tsv", (SAMPLES / "operations.tsv").read_bytes())
    result = clean_source(app, session, source["ref"])
    return web, session, source, result


def test_export_only_reuses_saved_result_downloads_identical_cells_and_cold_reads(app, monkeypatch, tmp_path):
    web, session, source, seeded = setup_result(app)
    parent = table(seeded)
    original = list(csv.DictReader(io.StringIO((SAMPLES / "operations.tsv").read_text("utf-8-sig")), delimiter="\t"))
    columns = list(original[0])
    expected = [[row["id"], row["group"], int(row["amount"]) if row["amount"].isdecimal() else None,
                 row["stamp"], row["note"] or None] for row in original]
    assert parent["data"]["columns"] == columns and parent["data"]["rows"] == expected
    delivered = export(app, session, parent["ref"])
    assert delivered["answer"]["body"] == "" and delivered["answer"]["delivery"] == "full"
    assert delivered["product"]["parents"] == [parent["ref"]] and delivered["receipt"]["mode"] == "export"
    assert delivered["receipt"]["inputs"] == [{"name": "table", "ref": parent["ref"],
                                                "row_count": 6, "result_id": parent["ref"]}]
    assert all(file["parent_ref"] == parent["ref"] for file in delivered["product"]["files"])
    files = save_verified_downloads(web, session, delivered, tmp_path / "files")
    assert set(files) == set(FORMATS)
    json_path = tmp_path / "files/download.json"
    exported_json = json.loads(json_path.read_bytes())
    assert exported_json["columns"] == columns and exported_json["rows"] == expected
    csv_rows = list(csv.reader(io.StringIO((tmp_path / "files/download.csv").read_bytes().decode("utf-8-sig"), newline="")))
    assert csv_rows == [columns, *[["" if value is None else str(value) for value in row] for row in expected]]
    book = load_workbook(tmp_path / "files/download.xlsx", read_only=True, data_only=False)
    try:
        rows = list(book["数据"].values)
        assert list(rows[0]) == columns
        assert [list(row) for row in rows[1:]] == [row[:3] + [datetime.fromisoformat(row[3]), row[4]] for row in expected]
        assert isinstance(rows[1][3], datetime) and type(rows[1][2]) is int and rows[2][2] is None
    finally:
        book.close()
    imported = upload(web, session, "imported.json", json_path.read_bytes())
    code, page, _ = web.handle("GET", f"/api/sessions/{session}/sources/{imported['ref']}", {}, b"")
    assert code == 200 and page["columns"] == columns and page["rows"] == expected

    def must_not_render(*_):
        raise AssertionError("下载或读回重新格式化了文件")

    monkeypatch.setattr(_table_exports, "render", must_not_render)
    cold = Web(create_app(app.store.root, app.config_dir))
    code, refreshed, _ = cold.handle("GET", f"/api/sessions/{session}/answers/{delivered['answer']['answer_id']}", {}, b"")
    assert code == 200 and refreshed == delivered["answer"]
    for fmt, file in files.items():
        assert sha256(fetch(cold, session, delivered["product"]["ref"], fmt)[1]).hexdigest() == file["sha256"]
    with sqlite3.connect(app.store.root / "kratos.db") as conn:
        execution_modes = conn.execute("SELECT mode FROM executions WHERE session_id=? ORDER BY rowid", (session,)).fetchall()
    assert execution_modes == [("method",), ("export",)]
    write_receipt(tmp_path / "receipt.json", {"source": source, "seeded": seeded, "export": delivered,
                                            "downloads": files, "execution_modes": execution_modes})


def test_export_failures_are_per_format_and_older_files_still_work(app, monkeypatch, tmp_path):
    web, session, _, seeded = setup_result(app)
    ref = table(seeded)["ref"]
    old = export(app, session, ref)
    render, store = _table_exports.render, _table_exports.put_artifact

    def fail_xlsx(fmt, data):
        if fmt == "xlsx":
            raise ValueError("夹具渲染失败")
        return render(fmt, data)

    def fail_json(database, raw):
        if raw.startswith(b'{"format":"data-kratos.table@1"'):
            raise OSError("夹具写失败")
        return store(database, raw)

    monkeypatch.setattr(_table_exports, "render", fail_xlsx)
    monkeypatch.setattr(_table_exports, "put_artifact", fail_json)
    mixed = export(app, session, ref)
    assert mixed["receipt"]["status"] == "partial" and mixed["answer"]["delivery"] == "partial"
    assert "生成 XLSX 失败" in mixed["answer"]["body"] and "保存或校验 JSON 失败" in mixed["answer"]["body"]
    files = {item["format"]: item for item in mixed["product"]["files"]}
    assert {key: value["status"] for key, value in files.items()} == {"csv": "available", "xlsx": "failed", "json": "failed"}
    errors = {}
    for fmt in ("xlsx", "json"):
        code, body, headers = fetch(web, session, mixed["product"]["ref"], fmt)
        assert code == 500 and body["error"] == "ExportFailed" and "Content-Disposition" not in headers
        assert "sha256" not in files[fmt] and fetch(web, session, old["product"]["ref"], fmt)[0] == 200
        errors[fmt] = body
    assert fetch(web, session, ref, "csv")[0] == 200
    write_receipt(tmp_path / "receipt.json", {"old": old, "mixed": mixed, "errors": errors,
                                            "downloads": save_verified_downloads(web, session, mixed, tmp_path / "files")})


def test_current_permissions_corruption_and_lost_notification(app, tmp_path):
    web, session, source, seeded = setup_result(app)
    ref = table(seeded)["ref"]

    def lost(_):
        raise OSError("模拟正式提交后的通知丢失")

    app.hooks["after_commit"] = lost
    delivered = export(app, session, ref)
    app.hooks.clear()
    export_ref = delivered["product"]["ref"]
    files = {item["format"]: item for item in delivered["product"]["files"]}
    assert fetch(web, session, export_ref, "json")[0] == 200
    assert fetch(web, open_session(app), export_ref, "json")[0] == 403
    digest = files["xlsx"]["sha256"]
    artifact = app.store.root / "artifacts" / digest[:2] / digest
    original_xlsx = artifact.read_bytes()
    artifact.write_bytes(b"damaged XLSX")
    corrupt = fetch(web, session, export_ref, "xlsx")
    assert corrupt[0] == 409 and corrupt[1]["error"] == "Corrupt"
    refreshed = read_answer(app, session, delivered["answer"]["answer_id"])
    assert next(file for file in refreshed["product_views"][0]["files"] if file["format"] == "xlsx")["status"] == "corrupt"
    assert fetch(web, session, export_ref, "json")[0] == 200
    artifact.write_bytes(original_xlsx)
    assert fetch(web, session, export_ref, "xlsx")[0] == 200
    revoke_source(app, session, source["ref"])
    retained = {fmt: fetch(web, session, export_ref, fmt)[0] for fmt in FORMATS}
    assert set(retained.values()) == {200}
    assert fetch(web, session, ref, "csv")[0] == 200
    assert export_ref in read_answer(app, session, delivered["answer"]["answer_id"])["products"]
    write_receipt(tmp_path / "receipt.json", {"after_lost_notification": delivered, "corrupt": corrupt[:2],
                                            "corrupt_readback": refreshed, "revoked": retained})


def test_export_direct_source_keeps_literal_text_and_exact_version(app, tmp_path):
    web, session = Web(app), open_session(app)
    raw = b'[{"text":"=1+1","amount":0,"flag":true},{"text":"0008","amount":null,"flag":false}]'
    source = upload(web, session, "typed.json", raw)
    delivered = export(app, session, source["ref"])
    [used] = delivered["receipt"]["inputs"]
    assert used["ref"] == source["ref"] and used["sha256"] == sha256(raw).hexdigest()
    book = load_workbook(io.BytesIO(fetch(web, session, delivered["product"]["ref"], "xlsx")[1]), data_only=False)
    try:
        sheet = book["数据"]
        assert list(sheet.values) == [("text", "amount", "flag"), ("=1+1", 0, True), ("0008", None, False)]
        assert sheet["A2"].data_type == "s" and sheet["B2"].data_type == "n" and sheet["C2"].data_type == "b"
    finally:
        book.close()
    write_receipt(tmp_path / "receipt.json", {"source": source, "export": delivered,
                                            "downloads": save_verified_downloads(web, session, delivered, tmp_path / "files")})


def test_exact_integers_with_missing_values_survive_registered_table_and_export(app):
    web, session = Web(app), open_session(app)
    exact = 9007199254740993
    raw = b"id,value,mixed\nA,9007199254740993,9007199254740993\nB,,0.5\nC,0,0\n"
    source = upload(web, session, "exact.csv", raw)
    rows = [["A", exact, exact], ["B", None, 0.5], ["C", 0, 0]]
    assert source_detail(app, session, source["ref"], 10)["rows"] == rows
    app.transport.steps[:] = [
        lambda _: tool("first", "run_analysis", mode="python", code="emit_table('original', data('t'))",
                       inputs=[{"name": "t", "ref": source["ref"]}]),
        lambda _: final("保真登记。[[p1]]<!--claims:new-->"), lambda _: verdict("b1")]
    submit_request(app, session, "登记原表")
    first = next(item for item in last_packet(app.transport.sent, "first")["results"] if item["kind"] == "table")
    app.transport.steps[:] = [
        lambda _: tool("reuse", "run_analysis", mode="python", code="emit_table('copied', data('t'))",
                       inputs=[{"name": "t", "ref": first["ref"]}]),
        lambda _: final("复用该表。[[p1]]<!--claims:new-->"), lambda _: verdict("b1")]
    submit_request(app, session, "按登记的表原样复用")
    reused = next(item for item in last_packet(app.transport.sent, "reuse")["results"] if item["kind"] == "table")
    assert reused["ref"] != first["ref"]
    delivered = export(app, session, reused["ref"], ["csv", "json"])
    cold = Web(create_app(app.store.root, app.config_dir))
    assert read_answer(cold.app, session, delivered["answer"]["answer_id"]) == delivered["answer"]
    endpoint = f"/api/sessions/{session}/results/{delivered['product']['ref']}/files/"
    query = {"answer_id": [delivered["answer"]["answer_id"]]}
    csv_status, csv_raw, _ = cold.handle("GET", endpoint + "csv", query, b"")
    json_status, json_raw, _ = cold.handle("GET", endpoint + "json", query, b"")
    assert csv_status == json_status == 200
    assert list(csv.reader(io.StringIO(csv_raw.decode("utf-8-sig")))) == [
        ["id", "value", "mixed"], ["A", str(exact), str(exact)], ["B", "", "0.5"], ["C", "0", "0.0"]]
    assert json.loads(json_raw)["rows"] == rows
    assert type(json.loads(json_raw)["rows"][0][1]) is int
    assert fetch(cold, session, export(app, session, source["ref"], ["xlsx", "csv"])["product"]["ref"], "xlsx")[0] == 500


@pytest.mark.parametrize("failed_repair", [False, True])
def test_export_without_a_valid_handoff_is_withheld_after_data_was_read(app, failed_repair):
    web, session = Web(app), open_session(app)
    a = upload(web, session, "a.csv", b"amount\n15\n25\n")
    b = upload(web, session, "b.csv", b"amount\n92\n")

    def broken(_):
        return final("<!--handoff:{\"claim\":\"none\",\"items\":[]}-->")

    def repair(body):
        assert not body.get("tools")
        notice = body["messages"][-1]["content"]
        assert any(key in notice for key in ("交接", "handoff"))
        assert "ref" in notice and "文件" in notice and "格式" in notice
        return final("<!--claims:none-->")

    app.transport.steps[:] = [
        lambda _: tool("preview", "inspect", kind="source", ref=a["ref"], limit=2),
        lambda _: tool("wrong", "run_analysis", mode="export", formats=["csv"],
                       inputs=[{"name": "wrong", "ref": b["ref"]}]),
        broken if failed_repair else lambda _: final("<!--claims:none-->"),
        *([repair] if failed_repair else [])]
    run = submit_request(app, session, "核对 A 的两行数据后只给我 A 的原表 CSV。")
    assert run["executions"] == 0 and last_packet(app.transport.sent, "wrong")["execution_id"]
    [wrong] = last_packet(app.transport.sent, "wrong")["results"]
    leaked_endpoint = f"/api/sessions/{session}/results/{wrong['ref']}/files/csv"
    assert read_attempt(app.store, run["attempt_id"])["facts"]["data_seen"]
    assert last_packet(app.transport.sent, "preview")["rows"] == [[15], [25]]
    calls = list_model_calls(app.store, session, request_id=run["request_id"])
    assert [call["purpose"] for call in calls] == ["analysis"] * (4 if failed_repair else 3)
    cold = Web(create_app(app.store.root, app.config_dir))
    for query in ({"answer_id": [run["answer_id"]]}, {}):
        assert cold.handle("GET", leaked_endpoint, query, b"")[0] == 404
    answer = read_answer(cold.app, session, run["answer_id"])
    assert answer["status"] == "draft_empty" and answer["delivery"] == "none" and answer["products"] == []
    assert "未提供下载" in answer["body"]
    assert len(list_model_calls(cold.app.store, session, request_id=run["request_id"])) == len(calls)


@pytest.mark.parametrize("omit_json_ruling", [False, True])
def test_one_review_separates_file_formats_on_the_same_mixed_answer_result(app, omit_json_ruling):
    web, session = Web(app), open_session(app)
    source = upload(web, session, "orders.csv", b"amount\n15\n25\n")

    def audit(body):
        basis = json.loads(body["messages"][-1]["content"])
        [export] = [entry for entry in basis["evidence"] if entry["kind"] == "export"]
        assert export["sources"] == [source["ref"]]
        assert [entry["format"] for entry in export["formats"]] == ["csv", "json"]
        decisions = []
        for subject in basis["candidate"]:
            file = subject.get("file")
            if file and file["format"] == "json":
                if not omit_json_ruling:
                    decisions.append({"id": subject["id"], "action": "remove", "reason": "JSON 未按金额大于 20 筛选"})
            else:
                decisions.append({"id": subject["id"], "action": "keep", "reason": "与实际原表一致"})
        return final(json.dumps({"verdicts": decisions, "missing": ["JSON 未按金额大于 20 筛选"]}))

    app.transport.steps[:] = [
        lambda _: tool("read", "inspect", kind="source", ref=source["ref"], limit=2),
        lambda _: tool("export", "run_analysis", mode="export", formats=["csv", "json"],
                       inputs=[{"name": "data", "ref": source["ref"]}]),
        lambda _: final(handoff("原表共两行。[[p1]]", {"id": "summary", "kind": "text", "block": "b1"},
                                {"id": "csv", "kind": "file", "ref": "p1", "format": "csv"},
                                {"id": "json", "kind": "file", "ref": "p1", "format": "json"})),
        audit]
    request = submit_request(app, session, "给一行说明、原表 CSV，以及仅保留金额大于 20 的 JSON。")
    cold = Web(create_app(app.store.root, app.config_dir))
    answer = read_answer(cold.app, session, request["answer_id"])
    assert answer["review"]["state"] == "passed" and answer["delivery"] == "partial"
    assert {item["id"]: item["state"] for item in answer["items"]} == {
        "summary": "delivered", "csv": "delivered", "json": "missing"}
    assert answer["body"].count("JSON 未按金额大于 20 筛选") == 1
    [exported] = last_packet(app.transport.sent, "export")["results"]
    [product] = answer["product_views"]
    assert product["ref"] == exported["ref"] and [file["format"] for file in product["files"]] == ["csv"]
    base = f"/api/sessions/{session}/results/{product['ref']}/files/"
    query = {"answer_id": [answer["answer_id"]]}
    status, data, _ = cold.handle("GET", base + "csv", query, b"")
    assert status == 200 and data.decode("utf-8-sig").splitlines() == ["amount", "15", "25"]
    assert cold.handle("GET", base + "json", query, b"")[0] == 404
    assert [call["purpose"] for call in list_model_calls(cold.app.store, session, request_id=request["request_id"])] == [
        "analysis", "analysis", "analysis", "review"]
    revoke_source(app, session, source["ref"])
    assert cold.handle("GET", base + "csv", query, b"")[:2] == (200, data)
    assert cold.handle("GET", base + "json", query, b"")[0] == 404


def test_file_lost_after_review_keeps_the_other_format_in_the_formal_answer(app):
    session = open_session(app)
    source = upload(Web(app), session, "orders.csv", b"amount\n15\n25\n")

    def remove_json(_):
        [exported] = last_packet(app.transport.sent, "export")["results"]
        result = read_result(app.store, exported["ref"])
        digest = result["meta"]["formats"]["json"]["sha256"]
        (app.store.root / "artifacts" / digest[:2] / digest).unlink()

    app.hooks["before_commit"] = remove_json
    app.transport.steps[:] = [
        lambda _: tool("read", "inspect", kind="source", ref=source["ref"], limit=2),
        lambda _: tool("export", "run_analysis", mode="export", formats=["csv", "json"],
                       inputs=[{"name": "data", "ref": source["ref"]}]),
        lambda _: final(handoff("", {"id": "csv", "kind": "file", "ref": "p1", "format": "csv"},
                                {"id": "json", "kind": "file", "ref": "p1", "format": "json"})),
        lambda _: verdict("b1", "b2")]
    run = submit_request(app, session, "只交原表 CSV 和 JSON，正文留空。")
    cold = Web(create_app(app.store.root, app.config_dir))
    answer = read_answer(cold.app, session, run["answer_id"])
    assert run["delivery"] == answer["delivery"] == "partial"
    assert {item["id"]: item["state"] for item in answer["items"]} == {"csv": "delivered", "json": "missing"}
    [ref] = answer["products"]
    url = f"/api/sessions/{session}/results/{ref}/files/"
    query = {"answer_id": [answer["answer_id"]]}
    status, data, _ = cold.handle("GET", url + "csv", query, b"")
    assert status == 200 and data.decode("utf-8-sig").splitlines() == ["amount", "15", "25"]
    assert cold.handle("GET", url + "json", query, b"")[0] == 404
    assert [call["purpose"] for call in list_model_calls(cold.app.store, session)] == [
        "analysis", "analysis", "analysis", "review"]


@pytest.mark.parametrize("old_shape", [
    "failed_json", "exact_failed_reference", "unverified_json", "damaged_json", "no_reviewed_reference", "damaged_csv",
    "unverified_csv_and_failed_json", "confirmed_csv_and_failed_json",
])
def test_legacy_partial_answer_preserves_only_independently_verified_format(app, monkeypatch, old_shape):
    web, session = Web(app), open_session(app)
    source = upload(web, session, "a.csv", b"amount\n15\n25\n")
    failed = old_shape not in ("unverified_json", "damaged_json")
    if failed:
        render = _table_exports.render

        def fail_json(fmt, data):
            if fmt == "json":
                raise ValueError("JSON 测试生成失败")
            return render(fmt, data)

        monkeypatch.setattr(_table_exports, "render", fail_json)

    def audit(body):
        basis = json.loads(body["messages"][-1]["content"])
        export_item = next(item for item in basis["evidence"] if item["kind"] == "export")
        retained = "两行已核对。" if old_shape == "no_reviewed_reference" else f"两行已核对，见 [{export_item['id']}]。"
        gaps = {"unverified_csv_and_failed_json": ["要求筛选的 CSV 未交付。"],
                "confirmed_csv_and_failed_json": ["JSON 未交付。"]}.get(old_shape, [] if failed else ["JSON 未交付"])
        return final(json.dumps({"verdicts": [
            {"id": "b1", "action": "limit", "reason": "说明已核对", "text": retained},
            {"id": "b2", "action": "keep", "reason": "原表 CSV"},
            {"id": "b3", "action": "keep" if failed else "remove", "reason": "以实际登记为准"}],
            "missing": gaps}, ensure_ascii=False))

    app.transport.steps[:] = [
        lambda _: tool("preview", "inspect", kind="source", ref=source["ref"], limit=2),
        lambda _: tool("export", "run_analysis", mode="export", formats=["csv", "json"],
                       inputs=[{"name": "a", "ref": source["ref"]}]),
        lambda _: final(handoff("两行已核对。" if old_shape == "no_reviewed_reference" else "两行已核对，见 [[p1]]。",
                                {"kind": "text", "block": "b1"},
                                {"id": "csv", "kind": "file", "ref": "p1", "format": "csv"},
                                {"id": "json", "kind": "file", "ref": "p1", "format": "json"})),
        audit]
    question = ("核对两行，给 CSV 和 JSON，两种文件都只保留大于 20 的记录。"
                if old_shape == "unverified_csv_and_failed_json" else "核对两行，给原表 CSV 和只保留大于 20 的 JSON。")
    run = submit_request(app, session, question)
    answer_id, attempt_id = run["answer_id"], run["attempt_id"]
    answer = read_answer(app, session, answer_id)
    [product] = answer["product_views"]
    ref = product["ref"]
    assert [f["format"] for f in product["files"]] == ["csv"]
    path = f"/api/sessions/{session}/results/{ref}/files/"
    query = {"answer_id": [answer_id]}
    code, original, _ = web.handle("GET", path + "csv", query, b"")
    assert code == 200 and original.decode("utf-8-sig").splitlines() == ["amount", "15", "25"]
    before = list_model_calls(app.store, session)

    # 降回旧记录的形状。原始跨版本答复另外由冻结候选生成并对照。
    with sqlite3.connect(app.store.root / "kratos.db") as db:
        stored_review = json.loads(db.execute("SELECT review FROM answers WHERE answer_id=?", (answer_id,)).fetchone()[0])
        stored_review.pop("file_scoped_refs")
        db.execute("UPDATE answers SET review=? WHERE answer_id=?", (json.dumps(stored_review), answer_id))
        if not failed or old_shape == "exact_failed_reference":
            facts = json.loads(db.execute("SELECT facts FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()[0])
            if not failed:
                item = next(item for item in facts["delivery_items"] if item["id"] == "json")
                item.pop("missing", None)
                item.update(ref=ref, state="delivered")
            else:
                next(item for item in facts["candidate"]["items"] if item["id"] == "json")["ref"] = ref
            db.execute("UPDATE attempts SET facts=? WHERE attempt_id=?", (json.dumps(facts), attempt_id))
        if old_shape in ("damaged_json", "damaged_csv"):
            meta = json.loads(db.execute("SELECT meta FROM results WHERE result_id=?", (ref,)).fetchone()[0])
            digest = meta["formats"][old_shape.removeprefix("damaged_")]["sha256"]
            (app.store.root / "artifacts" / digest[:2] / digest).write_bytes(b"damaged")

    if old_shape == "confirmed_csv_and_failed_json":
        awaiting_proof = Web(create_app(app.store.root, app.config_dir, transport=ScriptedTransport([])))
        assert awaiting_proof.handle("GET", path + "csv", query, b"")[0] == 404
        [review_call] = [call for call in before if call["purpose"] == "review"]
        receipt = {"answer_id": answer_id, "review_call_id": review_call["call_id"], "item_id": "csv",
                   "review_reply_sha256": sha256(review_call["reply"]["text"].encode()).hexdigest(),
                   "result_ref": ref, "format": "csv", "file_sha256": sha256(original).hexdigest(),
                   "basis": "已核原问、原审核与原表两行"}
        for change in ({"item_id": "json"}, {"review_reply_sha256": "0" * 64}, {"file_sha256": "0" * 64}):
            with pytest.raises(Invalid):
                record_legacy_file_review(app.store, {**receipt, **change})
        assert record_legacy_file_review(app.store, receipt) == "applied"
        assert record_legacy_file_review(app.store, receipt) == "exists"
    cold = Web(create_app(app.store.root, app.config_dir, transport=ScriptedTransport([])))
    assert read_answer(cold.app, session, answer_id)["answer_id"] == answer_id
    csv_status, data, _ = cold.handle("GET", path + "csv", query, b"")
    json_status, error, _ = cold.handle("GET", path + "json", query, b"")
    if old_shape in ("failed_json", "exact_failed_reference", "confirmed_csv_and_failed_json"):
        assert csv_status == 200 and data == original
        assert json_status == 500 and error["error"] == "ExportFailed"
        visible = read_answer(cold.app, session, answer_id)
        assert visible["delivery"] == "partial"
        assert {f["format"]: f["status"] for f in visible["product_views"][0]["files"]} == {
            "csv": "available", "json": "failed"}
    elif old_shape == "damaged_csv":
        assert csv_status == 409 and data["error"] == "Corrupt"
        assert json_status == 500 and error["error"] == "ExportFailed"
    else:
        assert csv_status == 404 and json_status == 404
        if old_shape == "unverified_csv_and_failed_json":
            visible = read_answer(cold.app, session, answer_id)
            assert next(item for item in visible["items"] if item["id"] == "csv")["state"] == "missing"
            assert not visible["product_views"][0]["files"]
            assert "result_legacy_file_unverified" in visible["note_codes"].values()
    assert list_model_calls(cold.app.store, session) == before
    revoke_source(app, session, source["ref"])
    assert cold.handle("GET", path + "csv", query, b"")[0] == csv_status


def three_format_answer(app, monkeypatch, failed_format, decision):
    semantic_gap = decision != "original"
    web, session = Web(app), open_session(app)
    source = upload(web, session, "a.csv", b"amount\n15\n25\n")
    formats = ["csv", "xlsx", "json"]
    render = _table_exports.render

    def selective_failure(fmt, table):
        if fmt == failed_format:
            raise ValueError("测试生成失败")
        return render(fmt, table)

    monkeypatch.setattr(_table_exports, "render", selective_failure)
    items = [{"id": fmt, "kind": "file", "format": fmt, "ref": "p1"} for fmt in formats]

    def audit(packet):
        basis = json.loads(packet["messages"][-1]["content"])
        export_item = next(item for item in basis["evidence"] if item["kind"] == "export")
        assert {f["format"]: f["status"] for f in export_item["formats"]} == {
            fmt: "failed" if fmt == failed_format else "available" for fmt in formats}
        rulings = []
        missing = []
        for subject in basis["candidate"]:
            is_json = subject.get("file", {}).get("format") == "json"
            if is_json and semantic_gap:
                missing.append(f"[{subject['id']}] 未按要求筛选")
            if is_json and decision == "omit":
                continue
            action = "remove" if is_json and decision == "remove" else "keep"
            rulings.append({"id": subject["id"], "action": action,
                            "reason": "未筛选" if action == "remove" else "实际登记"})
        return final(json.dumps({"verdicts": rulings,
                                 "missing": missing}, ensure_ascii=False))

    app.transport.steps[:] = [
        lambda _: tool("reviewed_preview", "inspect", kind="source", ref=source["ref"], limit=2),
        lambda _: tool("export_three", "run_analysis", mode="export", formats=formats,
                       inputs=[{"name": "a", "ref": source["ref"]}]),
        lambda _: final(handoff("A 的原表共有两行，见 [[p1]]。", {"id": "text", "kind": "text", "block": "b1"}, *items)),
        audit]
    question = "核对原表后交付三种格式。" if not semantic_gap else "给原表 CSV 和 XLSX，以及仅保留金额大于 20 的 JSON。"
    run = submit_request(app, session, question)
    answer = read_answer(app, session, run["answer_id"])
    assert answer["delivery"] == "partial" and answer["review"]["state"] == "passed"
    [product] = answer["product_views"]
    path = f"/api/sessions/{session}/results/{product['ref']}/files/"
    query = {"answer_id": [run["answer_id"]]}
    return web, session, source, run, path, query


def assert_amounts(data, fmt):
    if fmt == "csv":
        assert list(csv.reader(io.StringIO(data.decode("utf-8-sig")))) == [["amount"], ["15"], ["25"]]
    elif fmt == "json":
        document = json.loads(data)
        assert document["columns"] == ["amount"] and document["rows"] == [[15], [25]]
    else:
        assert fmt == "xlsx"
        book = load_workbook(io.BytesIO(data), read_only=True)
        try:
            assert list(book["数据"].values) == [("amount",), (15,), (25,)]
        finally:
            book.close()


@pytest.mark.parametrize("decision", ["original", "remove", "omit", "conflicting_keep"])
def test_current_file_decisions_with_failed_xlsx(app, monkeypatch, decision):
    web, session, source, run, path, query = three_format_answer(app, monkeypatch, "xlsx", decision)
    calls = list_model_calls(app.store, session)
    assert [c["purpose"] for c in calls].count("review") == 1
    if decision == "conflicting_keep":
        saved = read_attempt(app.store, run["attempt_id"])["facts"]["delivery_items"]
        item = next(item for item in saved if item["id"] == "json")
        assert item["state"] == "missing" and "ref" not in item
        assert item["missing"] == "JSON 未按要求筛选"
        archive = f"/api/sessions/{session}/answers/{run['answer_id']}/reproduction"
        status, raw, _ = web.handle("GET", archive, {"files": ["1"]}, b"")
        assert status == 200
        with ZipFile(io.BytesIO(raw)) as bundle:
            manifest = json.loads(bundle.read("manifest.json"))
            [delivered] = manifest["files"]
            assert delivered["format"] == "csv"
            assert_amounts(bundle.read(delivered["path"]), "csv")
            assert any(gap.get("format") == "json" and gap["reason"] == "not_delivered"
                       for gap in manifest["missing"])
    cold = Web(create_app(app.store.root, app.config_dir))
    observed = {}
    for phase, reader in (("current", web), ("reopened", cold)):
        answer = read_answer(reader.app, session, run["answer_id"])
        assert answer["delivery"] == "partial"
        if decision != "original":
            assert answer["body"].count("JSON 未按要求筛选") == 1
        states = {item["id"]: item["state"] for item in answer["items"]}
        json_state = states.pop("json")
        assert states == {"text": "delivered", "csv": "delivered", "xlsx": "missing"}
        ok, data, _ = reader.handle("GET", path + "csv", query, b"")
        assert ok == 200
        assert_amounts(data, "csv")
        assert reader.handle("GET", path + "csv", {}, b"")[:2] == (200, data)
        status, data, _ = reader.handle("GET", path + "json", query, b"")
        legacy, raw, headers = reader.handle("GET", path + "json", {}, b"")
        if decision == "original":
            assert status == legacy == 200
            assert_amounts(data, "json")
            assert raw == data
        else:
            assert "Content-Disposition" not in headers
        listed = [f["format"] for f in answer["product_views"][0]["files"]]
        assert "csv" in listed and "xlsx" not in listed
        observed[phase] = (json_state, "json" in listed, status, legacy)
        assert reader.handle("GET", path + "xlsx", query, b"")[0] == 404
        assert reader.handle("GET", path + "xlsx", {}, b"")[0] == 404
    revoke_source(cold.app, session, source["ref"])
    for fmt in FORMATS:
        expected_status = 200 if fmt in listed else 404
        assert cold.handle("GET", path + fmt, query, b"")[0] == expected_status
        assert cold.handle("GET", path + fmt, {}, b"")[0] == expected_status
    assert list_model_calls(cold.app.store, session) == calls
    # 明确指向同一 JSON 的未满足筛选条件，不能因同时给出 keep 就交付未筛选的原表。
    expected = ("delivered", True, 200, 200) if decision == "original" else ("missing", False, 404, 404)
    assert observed == {"current": expected, "reopened": expected}


def test_file_gap_identifies_only_one_of_two_same_label_json_exports(app):
    web, session = Web(app), open_session(app)
    a = upload(web, session, "a.csv", b"amount\n15\n25\n")
    b = upload(web, session, "b.csv", b"amount\n92\n")

    def audit(packet):
        basis = json.loads(packet["messages"][-1]["content"])
        ids = {s["file"]["id"]: s["id"] for s in basis["candidate"]}
        assert ids.keys() == {"original", "filtered"}
        return final(json.dumps({"keep": list(ids.values()),
                                 "missing": [f"[{ids['filtered']}] A 的金额条件未生效"]}))

    app.transport.steps[:] = [
        lambda _: tool("preview", "inspect", kind="source", ref=a["ref"], limit=2),
        lambda _: tool("first", "run_analysis", mode="export", formats=["json"],
                       inputs=[{"name": "a", "ref": a["ref"]}]),
        lambda _: tool("second", "run_analysis", mode="export", formats=["json"],
                       inputs=[{"name": "b", "ref": b["ref"]}]),
        lambda _: final(handoff("", {"id": "original", "kind": "file", "ref": "p2", "format": "json"},
                                {"id": "filtered", "kind": "file", "ref": "p1", "format": "json"})),
        audit]
    run = submit_request(app, session, "分别给我 B 的原表和 A 中金额大于 20 的记录，均用 JSON，正文留空。")
    cold = Web(create_app(app.store.root, app.config_dir))
    answer = read_answer(cold.app, session, run["answer_id"])
    assert answer["delivery"] == "partial" and answer["review"]["state"] == "passed"
    assert {item["id"]: item["state"] for item in answer["items"]} == {"original": "delivered", "filtered": "missing"}
    assert answer["body"].count("A 的金额条件未生效") == 1
    [first] = last_packet(app.transport.sent, "first")["results"]
    [second] = last_packet(app.transport.sent, "second")["results"]
    assert answer["products"] == [second["ref"]]
    query = {"answer_id": [run["answer_id"]]}
    path = f"/api/sessions/{session}/results/"
    assert cold.handle("GET", path + first["ref"] + "/files/json", query, b"")[0] == 404
    status, data, _ = cold.handle("GET", path + second["ref"] + "/files/json", query, b"")
    assert status == 200 and json.loads(data)["rows"] == [[92]]


@pytest.mark.parametrize("semantic_gap", [False, True])
def test_legacy_review_preserves_two_successful_formats_when_the_other_format_failed(app, monkeypatch, semantic_gap):
    failed_format = "xlsx" if semantic_gap else "json"
    web, session, source, run, path, query = three_format_answer(
        app, monkeypatch, failed_format, "conflicting_keep" if semantic_gap else "original")
    # 旧记录只依赖当时生成的文件。当前下载资格由上面的逐格式用例核对。
    product, = last_packet(app.transport.sent, "export_three")["results"]
    generated = read_result(app.store, product["ref"])["meta"]["formats"]
    originals = {}
    for fmt in set(FORMATS) - {failed_format}:
        originals[fmt] = get_artifact(app.store, generated[fmt]["sha256"])
        assert_amounts(originals[fmt], fmt)

    # Simulate the legacy record: export qualification was only stored at result/block level.
    with sqlite3.connect(app.store.root / "kratos.db") as db:
        review = json.loads(db.execute("SELECT review FROM answers WHERE answer_id=?", (run["answer_id"],)).fetchone()[0])
        review.pop("file_scoped_refs")
        db.execute("UPDATE answers SET review=? WHERE answer_id=?", (json.dumps(review), run["answer_id"]))
        if semantic_gap:
            # 旧写入曾把两份成功生成的文件都标为已交付。不能让新写入的缺项替旧读面拒绝 JSON。
            attempt = run["attempt_id"]
            facts = json.loads(db.execute("SELECT facts FROM attempts WHERE attempt_id=?", (attempt,)).fetchone()[0])
            item = next(item for item in facts["delivery_items"] if item["id"] == "json")
            item.pop("missing")
            item.update(ref=product["ref"], state="delivered")
            db.execute("UPDATE attempts SET facts=? WHERE attempt_id=?", (json.dumps(facts), attempt))
    before = list_model_calls(app.store, session)
    cold = Web(create_app(app.store.root, app.config_dir))
    answer = read_answer(cold.app, session, run["answer_id"])
    assert answer["answer_id"] == run["answer_id"] and answer["delivery"] == "partial"
    if semantic_gap:
        assert cold.handle("GET", path + "json", query, b"")[0] == 404
        assert cold.handle("GET", path + "json", {}, b"")[0] == 404
    else:
        for fmt, original in originals.items():
            status, data, _ = cold.handle("GET", path + fmt, query, b"")
            assert status == 200 and data == original
            assert cold.handle("GET", path + fmt, {}, b"")[:2] == (200, original)
        failure, detail, _ = cold.handle("GET", path + "json", query, b"")
        assert (failure, detail["error"]) == (500, "ExportFailed")
        assert {item["id"]: item["state"] for item in answer["items"]} == {
            "text": "delivered", "csv": "delivered", "xlsx": "delivered", "json": "missing"}
    assert list_model_calls(cold.app.store, session) == before
    previous = [cold.handle("GET", path + fmt, query, b"")[:2] for fmt in FORMATS]
    revoke_source(cold.app, session, source["ref"])
    assert [cold.handle("GET", path + fmt, query, b"")[:2] for fmt in FORMATS] == previous


@pytest.mark.parametrize("case", ["direct", "correct", "wrong", "format_failed", "refused_sibling", "unavailable", "repair"])
def test_empty_prose_file_handoff_uses_actual_data_read_for_one_audit(app, monkeypatch, case):
    web, session = Web(app), open_session(app)
    a = upload(web, session, "a.csv", b"amount\n15\n25\n")
    b = upload(web, session, "b.csv", b"amount\n92\n")
    if case == "format_failed":
        render = _table_exports.render

        def fail_json(fmt, table):
            if fmt == "json":
                raise ValueError("JSON 测试失败")
            return render(fmt, table)

        monkeypatch.setattr(_table_exports, "render", fail_json)

    def audited(body):
        basis = json.loads(body["messages"][-1]["content"])
        assert not body.get("tools")
        assert next(entry for entry in basis["evidence"] if entry["kind"] == "preview")["rows"] == [
            {"amount": 15}, {"amount": 25}]
        expected_ref = b["ref"] if case == "wrong" else a["ref"]
        assert next(entry for entry in basis["evidence"] if entry["kind"] == "export")["sources"] == [expected_ref]
        if case == "unavailable":
            return final("无法解析的审核回报")
        assert [subject["file"]["format"] for subject in basis["candidate"]] == (
            ["csv"] if case == "format_failed" else formats)
        if case == "format_failed":
            failed = next(item for item in basis["items"] if item["format"] == "json")
            assert "JSON 测试失败" in failed["missing"] and "ref" not in failed
        rulings = []
        for subject in basis["candidate"]:
            refuse = case == "wrong" or (case == "refused_sibling" and subject["file"]["format"] == "json")
            rulings.append({"id": subject["id"], "action": "remove" if refuse else "keep",
                            "reason": "文件不符合所求" if refuse else "文件可核对"})
        return final(json.dumps({"verdicts": rulings, "missing": ["A 的 CSV 未交付"] if case == "wrong" else []}))

    formats = ["csv", "json"] if case in ("format_failed", "refused_sibling") else ["csv"]
    manifest = tuple({"kind": "file", "ref": "p1", "format": fmt} for fmt in formats)

    def repair(body):
        assert not body.get("tools")
        notice = body["messages"][-1]["content"]
        assert all(word in notice for word in ("b1", "p1", "引用"))
        return final(handoff("", *manifest, claim="none"))

    app.transport.steps[:] = [
        *([] if case == "direct" else [lambda _: tool("preview", "inspect", kind="source", ref=a["ref"], limit=2)]),
        lambda _: tool("export", "run_analysis", mode="export", formats=formats,
                       inputs=[{"name": "f", "ref": (b if case == "wrong" else a)["ref"]}]),
        (lambda _: final(handoff("b1: [orders.csv（p1）] 已交付。", {**manifest[0], "block": "b1"}, claim="none")))
        if case == "repair" else (lambda _: final(handoff("", *manifest, claim="none"))),
        *([repair] if case == "repair" else []),
        *([] if case == "direct" else [audited])]
    request = submit_request(app, session, "给我 A 的两行原数据文件。")
    assert request["executions"] == 0 and last_packet(app.transport.sent, "export")["execution_id"]
    cold = Web(create_app(app.store.root, app.config_dir))
    answer = read_answer(cold.app, session, request["answer_id"])
    assert sum(not step["body"].get("tools") for step in app.transport.sent) == {"direct": 0, "repair": 2}.get(case, 1)
    [result] = last_packet(app.transport.sent, "export")["results"]
    endpoint = f"/api/sessions/{session}/results/{result['ref']}/files/csv"
    query = {"answer_id": [answer["answer_id"]]}
    status, data, _ = cold.handle("GET", endpoint, query, b"")
    if case in ("wrong", "unavailable"):
        assert answer["delivery"] == "none" and status == 404
        assert (answer["review"]["state"] == ("passed" if case == "wrong" else "unavailable"))
        assert ("A 的 CSV 未交付" if case == "wrong" else "审核未完成") in answer["body"]
    else:
        assert answer["review"]["state"] == ("none" if case == "direct" else "passed")
        assert answer["delivery"] == ("partial" if case in ("format_failed", "refused_sibling") else "full") and status == 200
        assert data.decode("utf-8-sig").splitlines() == ["amount", "15", "25"]
        if case == "format_failed":
            assert "JSON 测试失败" in answer["body"]
        if case == "refused_sibling":
            assert "文件不符合所求" in answer["body"]
            assert cold.handle("GET", endpoint.removesuffix("csv") + "json", query, b"")[0] == 404
        revoke_source(app, session, a["ref"])
        assert cold.handle("GET", endpoint, query, b"")[:2] == (200, data)


def test_only_export_without_named_format_uses_existing_csv_default(app, tmp_path):
    web, session, _, seeded = setup_result(app)
    parent = table(seeded)
    delivered = export(app, session, parent["ref"], formats=None, question="不要报告，只导出这张表。")
    assert delivered["receipt"]["spec"]["formats"] == ["csv"]
    assert delivered["answer"]["body"] == "" and delivered["answer"]["delivery"] == "full"
    paths = save_verified_downloads(web, session, delivered, tmp_path / "files")
    assert list(paths) == ["csv"]
    assert paths["csv"]["sha256"] == parent["meta"]["formats"]["csv"]["sha256"]
    write_receipt(tmp_path / "receipt.json", {"export": delivered, "downloads": paths})


def test_old_link_cannot_borrow_a_later_delivery_of_the_same_file(app, monkeypatch):
    web, session, source, first, path, original = three_format_answer(app, monkeypatch, "xlsx", "remove")
    [ref] = read_answer(app, session, first["answer_id"])["products"]
    app.transport.steps[:] = [
        lambda _: tool("preview_again", "inspect", kind="source", ref=source["ref"], limit=2),
        lambda _: final(handoff("", {"kind": "file", "format": "json", "ref": ref})),
        lambda _: verdict("b1")]
    later = submit_request(app, session, "现在给我完整原表的 JSON，不用筛选。")
    assert later["delivery"] == "full" and later["executions"] == 0
    calls = list_model_calls(app.store, session)
    cold = Web(create_app(app.store.root, app.config_dir))
    for reader in (web, cold):
        ok, data, _ = reader.handle("GET", path + "json", {"answer_id": [later["answer_id"]]}, b"")
        assert ok == 200
        assert_amounts(data, "json")
        for query in (original, {}):
            assert reader.handle("GET", path + "json", query, b"")[0] == 404
        assert reader.handle("GET", path + "csv", {"answer_id": ["ans_missing"]}, b"")[0] == 404
        assert reader.handle("GET", path + "csv", {}, b"")[0] == 200
    assert list_model_calls(cold.app.store, session) == calls
