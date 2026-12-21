"""Preparation through normal registration with independent row and amount checks."""
from data_kratos.clients.web import Web
from data_kratos.runtime.api import confirm_source_description, open_session
from data_kratos.sources.read_api import read_version
from test_v02_cleaning import run, upload
from test_v02_transform import stats, table


def test_first_choice_sees_only_current_authorized_short_definition(app):
    from data_kratos.context.api import context_notes
    from data_kratos.runtime.api import revoke_personal_version
    from data_kratos.storage.api import write_request
    sid = open_session(app)
    source = upload(Web(app), sid, "rows.csv", b"id,amount\n1,42\n")
    confirm_source_description(app, sid, source["ref"], 0, dict(grain="每行一笔支付", columns={"amount": {"unit": "分"}}))
    assert "每行一笔支付" not in context_notes(app, sid)
    write_request(app.store, sid, "req_first", "按金额汇总", [{"ref": source["ref"]}])
    write_request(app.store, open_session(app), "req_other", source["ref"], [{"ref": source["ref"]}])
    assert "每行一笔支付" not in context_notes(app, sid, request_id="req_other")
    before = context_notes(app, sid, request_id="req_first")
    assert "每行一笔支付" in before and '"unit":"分"' in before
    replacement = upload(Web(app), sid, "rows.csv", b"id,amount\n1,97\n", replace=source)
    assert "每行一笔支付" not in context_notes(app, sid, request_id="req_first")
    confirm_source_description(app, sid, replacement["ref"], 0, dict(grain="每行一个月", columns={"amount": {"unit": "元"}}))
    assert "每行一个月" not in context_notes(app, sid, request_id="req_first")
    write_request(app.store, sid, "req_new", "汇总 " + replacement["ref"], [])
    after = context_notes(app, sid, request_id="req_new")
    assert "每行一个月" in after and '"unit":"元"' in after and '"unit":"分"' not in after
    revoke_personal_version(app, replacement["file_id"], replacement["file_version_id"], "drop-version")
    assert "每行一个月" not in context_notes(app, sid, request_id="req_new")


def test_outliers_inspect_flag_clip_and_drop_retain_operands(app):
    sid = open_session(app)
    ref = upload(Web(app), sid, "amount.csv", b"order,amount\n001,10\n002,20\n003,200\n")["ref"]
    confirm_source_description(app, sid, ref, 0, {"columns": {"amount": {"unit": "元"}}})

    def check(source, **args):
        return run(app, sid, source, "clean.outliers@1", {"column": "amount", "upper": 100, **args})

    inspected = check(ref)
    assert set(inspected["products"]) == {"summary"}
    assert stats(inspected)["matched"] == 1
    for action, amounts, total in (("flag", [10, 20, 200], 230), ("clip", [10, 20, 100], 130),
                                   ("drop", [10, 20], 30)):
        result = check(ref, action=action)
        report = stats(result)
        assert report["before_sum"] == 230 and report["after_sum"] == total and report["unit"] == "元"
        assert report["effects"]["matched_input_rows"] == [3]
        rows = table(result)["data"]["rows"]
        assert [r[1] for r in rows] == amounts
        if action == "flag":
            assert [r[2] for r in rows] == [False, False, True]
        assert table(result)["meta"]["calculations"][-1]["coverage"] == [len(rows), len(rows)]
    assert read_version(app.store, sid, ref).frame.amount.tolist() == [10, 20, 200]
    edge = upload(Web(app), sid, "edge.csv", b"id,amount\na,100\nb,0\nc,\nd,bad\ne,-3\n")["ref"]
    result = check(edge, lower=0, action="flag")
    assert [r[2] for r in table(result)["data"]["rows"]] == [False, False, None, None, True]
    assert stats(result)["effects"]["unknown_input_rows"] == [3, 4]
    assert stats(check(edge, lower=0, action="drop"))["output_rows"] == 4


def test_records_check_duplicates_by_key_and_actual_dates_without_removing(app):
    sid = open_session(app)
    raw = (b"id,customer,event,posted,amount\n"
           b"001,x,2026-01-01,2026-01-03,30\n001,x,2026-01-01,2026-01-03,30\n"
           b"002,x,2026-01-03,2026-01-03,20\n002,x,2026-01-03,2026-01-04,25\n"
           b",x,bad,2026-01-04,0\n003,x,2026-01-03T23:00:00-05:00,,4\n")
    ref = upload(Web(app), sid, "events.csv", raw)["ref"]
    args = dict(keys=["id"], event_column="event", reported_column="posted", timezone="UTC",
                start="2026-01-01", end="2026-01-03", cutoff="2026-01-03")
    def check(**options):
        return run(app, sid, ref, "profile.records@1", options)
    result = check(**args)
    report = stats(result)
    assert report["input_rows"] == 6 and report["exact_duplicates"] == 1
    assert report["duplicate_keys"] == 2 and report["missing_keys"] == 1
    assert report["effects"]["duplicates"] == [{"input_row": 2, "kept_input_row": 1}]
    assert report["effects"]["lag_days"] == [2, 2, 0, 1, None, None]
    assert report["effects"]["days_to_cutoff"] == [2, 2, 0, 0, None, None]
    c = report["coverage"]
    assert (c["observed_days"], c["missing_days"], c["late"], c["after_cutoff"]) == (2, 1, 3, 1)
    assert c["followup"] == {"available_rows": 4, "min_days": 0, "max_days": 2}
    assert c["lag_examples"][3] == {"input_row": 4, "lag_days": 1, "days_to_cutoff": 0}
    assert c["first_missing_ranges"] == [["2026-01-02", "2026-01-02"]]
    assert c["reported_after_cutoff"] == 2 and c["outside_window"] == c["invalid_event"] == 1
    assert check(**args)["execution"]["receipt"]["reused_from"] == result["execution"]["execution_id"]
    simple = stats(check(event_column="event"))
    assert simple["coverage"]["late"] is None and simple["coverage"]["after_cutoff"] is None
    assert simple["coverage"]["cutoff"] is None and simple["effects"]["days_to_cutoff"] == [None] * 6
    for invalid in ({"keys": ["missing"]}, {"event_column": "event", "start": "2026-01-01"}):
        run(app, sid, ref, "profile.records@1", invalid, invalid=True)

def test_month_sheet_title_merged_headers_totals_notes_and_formula_locations(app):
    from io import BytesIO
    import openpyxl
    from test_v02_excel import choose, upload as workbook

    web, sid = Web(app), open_session(app)
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "2026-01"
    sheet.append(["销售日报"])
    sheet.merge_cells("A1:C1")
    sheet.append(["订单", "收款"])
    sheet.merge_cells("B2:C2")
    sheet.append(["编号", "金额(元)", "复核值"])
    sheet.append(["001", 30, "=B4"])
    sheet["B4"].fill = openpyxl.styles.PatternFill(patternType="solid", fgColor="FF0000")
    sheet.append(["002", 20, 20])
    sheet.append(["总计", 50, 50])
    sheet.append(["注：颜色含义待核"])
    book.create_sheet("2026-02").append(["销售日报"])
    buf = BytesIO()
    book.save(buf)
    _, ticket = workbook(web, sid, buf.getvalue(), "monthly")
    status, src = choose(web, sid, ticket["ticket_id"], sheet.title)
    assert status == 200 and src["overview"]["check_layout"]
    clues = src["table_info"]["layout"]
    assert clues["possible_month_sheet"] == "2026-01"
    assert set(clues["merged_ranges"]) == {"A1:C1", "B2:C2"}
    assert clues["filled_cells"] == ["B4"] and clues["missing_formula_cells"] == ["C4"]
    assert [5, 2] in clues["sum_matches"] and 6 in clues["single_cell_rows"]
    assert clues["possible_header_rows"] == [1, 2]
    args = dict(header_rows=[1, 2], exclude_rows=[5, 6], fill_upper=True)
    result = run(app, sid, src["ref"], "prepare.layout@1", args)
    t = table(result)
    assert t["data"]["rows"] == [["001", 30, None], ["002", 20, 20]]
    assert t["data"]["column_units"] == {"收款 / 金额(元)": "元"}
    assert stats(result)["effects"]["output_input_rows"] == [3, 4]
    agg = run(app, sid, t["ref"], "aggregate.groups@1", dict(group_by=[], aggregations=[
        dict(op="SUM", column="收款 / 金额(元)", name="实付")]))
    assert table(agg)["data"]["rows"] == [[50]]
    assert len(read_version(app.store, sid, src["ref"]).frame) == 6
    for options in (dict(header_rows=[2]), dict(header_rows=[1, 2], exclude_rows=[2]),
                    dict(header_rows=[0, 2]), dict(exclude_rows=[False]), dict(header_rows=[1])):
        run(app, sid, src["ref"], "prepare.layout@1", options, invalid=True)


def test_sample_arithmetic_is_not_enough_to_call_an_internal_row_a_total(app):
    sid = open_session(app)
    web = Web(app)
    data = upload(web, sid, "events.csv", b"g,id,days\nA,1,30\nA,2,30\nA,3,30\nA,4,30\n")
    assert [3, 2] in data["table_info"]["layout"]["sum_matches"]
    assert not data["overview"].get("check_layout")
    assert data["row_count"] == 4
    end = upload(web, sid, "amounts.csv", b"group,amount\nX,13\nY,17\nZ,30\n")
    assert end["overview"]["check_layout"]


def test_delimited_layout_retains_codes_and_exclusion_members(app):
    sid = open_session(app)
    src = upload(Web(app), sid, "sales.csv", "销售表,\n单号,实付(元)\n001,30\n002,20\n合计,50\n".encode())
    assert [4, 2] in src["table_info"]["layout"]["sum_matches"]
    record = run(app, sid, src["ref"], "prepare.layout@1", dict(header_rows=[1], exclude_rows=[4]))
    assert stats(record)["effects"]["output_input_rows"] == [2, 3]
    assert [row[0] for row in table(record)["data"]["rows"]] == ["001", "002"]
