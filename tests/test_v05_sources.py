"""The source page is an ordered view of the authorized version, not a new file record."""
from io import BytesIO

from conftest import final, last_packet, tool, verdict
from openpyxl import Workbook

from data_kratos.runtime import _tools, api
from data_kratos.sources.read_api import inspect_version


def pages(app, sid, ref, offset):
    app.transport.steps[:] = [
        lambda _: tool("details", "inspect", kind="source", ref=ref),
        lambda _: tool("first", "inspect", kind="source", ref=ref, limit=1),
        lambda _: tool("tail", "inspect", kind="source", ref=ref, offset=offset),
        lambda _: final("已读取指定记录。<!--claims:new-->"),
        lambda _: verdict("b1"),
    ]
    api.submit_request(app, sid, "查看首行、表尾与字段说明。")
    info, first, tail = (last_packet(app.transport.sent, k) for k in ["details", "first", "tail"])
    assert "rows" not in info and first["next_offset"] == 1
    assert tail["offset"] == offset and tail["requested"] == 10 and tail["next_offset"] is None
    for page in (info, first, tail):
        assert page["ref"] == ref
        assert not {"columns", "sha256", "file_id", "file_version_id"} & page.keys()
        assert page["dtypes"] == info["dtypes"]
    return info, first, tail


def test_preview_keeps_excel_identity_exceptions_and_position(app):
    book = Workbook()
    sheet = book.active
    sheet.title = "样本"
    sheet.append(["组", "率", "率", None, "合并", None])
    sheet.merge_cells("E1:F1")
    sheet.append(["A", .2, 15, "=B2+C2", 1, 5])
    sheet.append(["B", 40, 1, 9, 2, 4])
    sheet["B2"].number_format = "0%"
    raw = BytesIO()
    book.save(raw)
    sid = api.open_session(app)
    src = api.upload_source(app, sid, "rates.xlsx", raw.getvalue())
    full, _ = inspect_version(app.store, sid, src["ref"], 2)
    info, first, tail = pages(app, sid, src["ref"], 1)
    fields = info["dtypes"]
    assert [c["name"] for c in fields] == full["columns"]
    assert [c.get("label", c["name"]) for c in fields] == full["table_info"]["header"]
    assert "label" not in fields[1] and fields[2]["label"] == "率" and fields[3]["label"] is None
    assert full["sha256"] == src["sha256"] and full["file_version_id"] == src["file_version_id"]
    meta = info["table_info"]
    assert "header" not in meta and "worksheet" not in meta and info["worksheet"] == "样本"
    assert meta["missing_formula_caches"] == 1 and meta["layout"]["missing_formula_cells"] == ["D2"]
    assert meta["layout"]["merged_ranges"] == ["E1:F1"]
    assert meta["percentage_columns"]["率"]["other_unconfirmed"] == 1
    assert first["rows"][0][1:4] == [.2, 15, None] and tail["unscaled_rows_1based"] == {"率": [2]}
    assert info["unit_note"] and fields[3]["non_null"] == 1


def test_preview_versions_and_late_overlap(app):
    def compare(source, call):
        args = dict(unit="id", group="arm", groups=["A", "B"], outcome="amount", design="independent")
        request = dict(mode="method", method="compare.two_groups@1",
                       inputs=[dict(name="sample", ref=source["ref"])], args=args)
        attempt = dict(session_id=sid, attempt_id="att_tail", request_id="req_tail", facts={}, question="")
        return _tools.run_analysis(app, attempt, request, call)["results"][0]["stats"]

    sid = api.open_session(app)
    raw = "id,arm,amount\n" + "".join(f"u{i},A,{i}\n" for i in range(12)) + "u1,B,20\n"
    src = api.upload_source(app, sid, "sample.csv", raw.encode())
    api.confirm_source_description(app, sid, src["ref"], 0,
                                   dict(grain="一次接触", columns={"amount": dict(meaning="实付", unit="元")}))
    info, first, tail = pages(app, sid, src["ref"], 12)
    assert first["row_count"] == first["dtypes"][0]["non_null"] == 13
    assert info["description"]["columns"]["amount"]["unit"] == "元" and "unit_note" not in info
    original = inspect_version(app.store, sid, src["ref"], 2)[0]["description"]
    assert original["digest"]
    for page in (info, first, tail):
        assert page["description"] == {k: v for k, v in original.items() if k != "digest"}
    assert tail["rows"] == [["u1", "B", 20]]
    old = compare(src, "first")
    assert old["overlap_fraction"] == 1/12 and old["exposed"] == [12, 1] and old["test"] is None
    revised = api.replace_source_version(app, sid, "sample", "sample.csv", raw.replace("u1,B", "u12,B").encode(), 1)
    info2, _, last = pages(app, sid, revised["ref"], 12)
    assert info2["ref"] != info["ref"] and info2["file_ref"] != info["file_ref"]
    assert info2["description"] is None and info2["unit_note"] and last["rows"] == [["u12", "B", 20]]
    new = compare(revised, "next")
    assert new["overlap"] == 0 and new["exposed_union"] == 13 and new["n"] == [12, 1]

