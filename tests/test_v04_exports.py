"""V04-14/15 independent lifetimes, no provider or business execution during export."""
from datetime import date, timedelta
from io import BytesIO
from zipfile import ZipFile

import pytest

from conftest import final, handoff, last_packet, tool, verdict
from test_v03_branches import browser_api, counts
from test_v04_reports import command
from test_v04_retention import seed
from data_kratos.app import create_app
from data_kratos.contracts.errors import Conflict, Corrupt, Denied, ExportFailed, Missing, Unavailable
from data_kratos.read import _print, _report_export
from data_kratos.read.api import source_detail, report_detail, report_export, report_source, report_table
from data_kratos.runtime.api import (confirm_source_description, introduce_source, delete_personal_version, delete_report, delete_session, open_session,
                                     remove_source_binding, rename_report, replace_source_version,
                                     revoke_personal_version, save_report, submit_request, upload_source)
from data_kratos.storage.api import read_report, read_source_version


@pytest.mark.parametrize(("prefix", "separator"), [("", " "), ("分店汇总 ", " "), ("", "\n")])
def test_selected_columns_are_rendered_from_the_registered_rows_and_survive_report_save(app, prefix, separator):
    import json
    from data_kratos.read.api import request_answer

    sid = open_session(app)
    raw = "store,paid,unused\n" + "".join(f"shop{i},{i}.25,other\n" for i in range(11))
    src = upload_source(app, sid, "shops.csv", raw.encode())
    confirm_source_description(app, sid, src["ref"], 0, {
        "grain": "分店", "columns": {"paid": {"meaning": "实付", "unit": "元"}}})
    app.transport.steps[:] = [
        lambda _: tool("sum", "run_analysis", mode="method", method="aggregate.groups@1",
                       inputs=[dict(name="t", ref=src["ref"])], args=dict(input="t", group_by=["store"],
                            aggregations=[dict(op="SUM", name="sales", column="paid"), dict(op="SIZE", name="n")])),
        lambda _: final(handoff(prefix + last_packet(app.transport.sent, "sum")["results"][0]["table_cite"]
                                + separator + '["sales","store"]' + ("（实付合计）" if prefix else ""),
                                {"kind":"table","ref":"p1","block":"b1"})),
        lambda _: verdict("b1"),
    ]
    run = submit_request(app, sid, "按分店列实付合计，金额在前")
    assert run["delivery"] == "full", run
    reviewed, = json.loads(app.transport.sent[-1]["body"]["messages"][-1]["content"])["candidate"]
    assert reviewed["table_columns"] == ["sales", "store"]
    assert '["sales","store"]' not in reviewed["text"]
    answer = request_answer(app, sid, run["request_id"])
    body = answer["body"]
    assert "[[p1:table]]" not in body and "前 10 行，共 11 行" in body
    if prefix:
        assert "分店汇总 [[p1]]（实付合计）" in body
    assert "| sales（元） | store |" in body and " | n |" not in body
    rows = [row for row in body.splitlines() if row.startswith("| ")][2:]
    ref = answer["citations"]["p1"]
    from data_kratos.evidence.read_api import read_members
    registered = read_members(app.store, sid, ref)["rows"]
    assert rows == [f"| {row[1]} | {row[0]} |" for row in registered[:10]]
    rid = save_report(app, command(app, sid, run["answer_id"]))["report_id"]
    delete_session(app, sid)
    assert report_detail(app, rid)["content"]["blocks"][0]["text"] == body
    md = report_export(app, rid, "md")["data"].decode()
    assert "| sales（元） | store |" in md and rows[0] in md and "shop10" in md
    html = report_export(app, rid, "html")["data"].decode()
    assert "sales（元）" in html and "shop10" in html
    assert len(app.transport.sent) == 3


@pytest.mark.parametrize("remove_first", [False, True])
def test_only_first_retained_identical_table_selection_expands(app, remove_first, monkeypatch):
    import json
    from data_kratos.llm.api import sse
    from data_kratos.read.api import request_answer
    from data_kratos.publication import api as publication

    pages = []
    original = publication.read_members
    def read(*args, **kwargs):
        pages.append(kwargs.get("limit"))
        return original(*args, **kwargs)
    monkeypatch.setattr(publication, "read_members", read)

    sid = open_session(app)
    src = upload_source(app, sid, "work.csv", b"planned,used\n80,30\n")

    def audit(body):
        parts = json.loads(body["messages"][-1]["content"])["candidate"]
        assert len(parts) == 4
        assert pages == [10, None]  # One display preview and a separate, authorized review read.
        return sse(text=json.dumps({"missing": [], "verdicts": [
            dict(id=part["id"], action="remove" if i == 0 and remove_first else "keep", text="", reason="核对")
            for i, part in enumerate(parts)]}))

    app.transport.steps[:] = [
        lambda _: tool("work", "run_analysis", mode="method", method="derive.columns@1",
                       inputs=[dict(name="t", ref=src["ref"])], args=dict(input="t", formulas=[
                           dict(name="left", op="difference", left="planned", right="used")])),
        lambda _: final(handoff('首次 [[p1:table]]\n\n'
                                '独立解释 [[p1:table]] ["planned","used","left"]\n\n'
                                '反向排列 [[p1:table]] ["left","used","planned"]\n\n'
                                '单列 [[p1:table]] ["left"]', dict(kind="table", ref="p1", block="b2"))),
        audit]
    run = submit_request(app, sid, "按计划和余额列出表格，另外给出倒序和单列")
    answer = request_answer(app, sid, run["request_id"])
    assert answer["delivery"] == "full"  # The required second item survives in both cases.
    assert ("首次" in answer["body"]) == (not remove_first)
    assert answer["body"].count("| 80 | 30 | 50 |") == 1 and "独立解释 [[p1]]" in answer["body"]
    assert answer["body"].count("| 50 | 30 | 80 |") == 1 and "| 50 |" in answer["body"].split("单列")[-1]
    rid = save_report(app, command(app, sid, run["answer_id"]))["report_id"]
    stored = report_detail(app, rid)["content"]["blocks"]
    assert [b["id"] for b in stored if b.get("table_display")] == ["b2" if remove_first else "b1", "b3", "b4"]
    md = report_export(app, rid, "md")["data"].decode()
    assert md.count("| 80 | 30 | 50 |") == md.count("| 50 | 30 | 80 |") == 1


def test_report_keeps_each_missing_item_once_even_with_original_notes():
    items = [dict(state="missing", label="table", missing=reason) for reason in ("no key", "no date")]
    content = dict(answer_id="a", delivery="partial", redacted=False, items=items, blocks=[],
                   product_views=[], notes=["未完成项：\n- table · no key"], sources=[], versions=[], citations={})
    report = dict(title="Rollup", created_at="today", content=content)
    for notes in (content["notes"], []):
        content["notes"] = notes
        text = "\n".join(value for kind, value in _report_export._parts(report, {}, {}) if kind == "quote")
        assert text.count("table · no key") == text.count("table · no date") == 1


def test_dispatched_revision_supplies_only_the_selected_column_unit(app):
    import json
    from data_kratos.evidence.read_api import execution_receipt
    from data_kratos.runtime.api import add_run_input
    from data_kratos.storage.api import request_attempts

    sid = open_session(app)
    ref = upload_source(app, sid, "pay.csv", b"paid,other\n20,3\n25,1\n")["ref"]
    question = "分别给出两列合计。"
    update = "补充，只有 paid 原单位确定为元，other 单位未知。"

    def inspect(_):
        attempt, = request_attempts(app.store, "req_update_unit")
        add_run_input(app, sid, attempt["attempt_id"], "change-unit", update)
        return tool("source", "inspect", kind="source", ref=ref)

    def compute(body):
        assert any(m["content"] == update for m in body["messages"])
        return tool("totals", "run_analysis", mode="method", method="aggregate.groups@1",
                    inputs=[dict(name="s", ref=ref, source_units={"paid": "元"})],
                    args=dict(input="s", group_by=[], aggregations=[
                        dict(op="SUM", column=k, name=k+"_sum") for k in ("paid", "other")]))

    app.transport.steps[:] = [inspect, compute, lambda _: final(handoff("[[p1:table]]", dict(kind="table", ref="p1"))),
                              lambda _: verdict("b1")]
    done = submit_request(app, sid, question, request_id="req_update_unit")
    packet = last_packet(app.transport.sent, "totals")
    assert packet["status"] == "completed", packet
    row = packet["results"][0]
    assert row["column_units"] == {"paid_sum": "元"}
    assert row["preview"] == [[45, 4]]
    bound, = execution_receipt(app.store, sid, packet["execution_id"])["inputs"]
    material = json.loads(app.transport.sent[-1]["body"]["messages"][-1]["content"])
    assert bound["unit_basis"]["question"] == question
    assert bound["unit_basis"]["revisions"] == material["revisions"]
    assert [r["text"] for r in material["revisions"]] == [update]
    assert material["executions"][0]["user_source_units"] == {ref: {"paid": "元"}}
    assert done["delivery"] == "full"


def test_requested_source_unit_follows_scalar_correction_not_the_next_calculation(app):
    import json
    from conftest import last_packet
    from data_kratos.evidence.read_api import execution_receipt
    from data_kratos.read.api import request_answer

    sid = open_session(app)
    ref = upload_source(app, sid, "shop.csv", b"paid\n20\n25\n")["ref"]
    question = "实收 paid 原始单位为元，求合计。"

    def total(**binding):
        return tool("sum", "run_analysis", mode="method", method="aggregate.groups@1",
                    inputs=[dict(name="s", ref=ref, **binding)], args=dict(input="s", group_by=[],
                    aggregations=[dict(op="SUM", column="paid", name="实收")]))

    def audit(body):
        material = json.loads(body["messages"][-1]["content"])
        assert material["executions"][0]["user_source_units"] == {ref: {"paid":"元"}}
        return final(json.dumps(dict(verdicts=[dict(id="b1", action="limit", cell=["E1", 1, "实收"])], missing=[])))

    app.transport.steps[:] = [lambda _: total(source_units={"paid":"元"}),
        lambda _: final(handoff("实收 12 元。[[p1]]", dict(kind="table", ref="p1"))), audit]
    result = submit_request(app, sid, question)
    packet = last_packet(app.transport.sent, "sum")
    bound, = execution_receipt(app.store, sid, packet["execution_id"])["inputs"]
    assert bound["description"] is None and bound["unit_basis"]["question"] == question
    assert "45元" in packet["results"][0]["inline_facts"]["[[p1:calc1]]"]
    answer = request_answer(app, sid, result["request_id"])
    assert "45元" in answer["body"]
    rid = save_report(app, command(app, sid, result["answer_id"]))["report_id"]
    app.transport.steps[:] = [lambda _:total(), lambda _:final(handoff("[[p1:calc1]]", dict(kind="table", ref="p1"))),
                              lambda _:verdict("b1")]
    new = submit_request(app, sid, "独立核对原始合计，未指定单位。")
    later = last_packet(app.transport.sent, "sum")
    assert later["execution_id"] != packet["execution_id"]
    assert not later["results"][0].get("column_units")
    assert "45元" not in request_answer(app, sid, new["request_id"])["body"]
    cold = create_app(app.store.root, app.config_dir)
    for fmt in ("md", "html"):
        report = report_export(cold, rid, fmt)["data"].decode()
        assert "45元" in report and "本次用户明示原单位" in report and "paid（元）" in report


def test_report_uses_the_registered_row_formula_once_without_hiding_other_measures(app):
    sid = open_session(app)
    source = upload_source(app, sid, "runs.csv", b"actual,planned\n8,10\n5,6\n")
    rule = {"op": "if", "name": "basis", "where": dict(column="actual", operator="gt", value=5),
            "then": {"column": "actual"}, "else": {"column": "planned"}}
    app.transport.steps[:] = [
        lambda _: tool("choose", "run_analysis", mode="method", method="derive.features@1",
                       inputs=[dict(name="t", ref=source["ref"])], args=dict(input="t", formulas=[rule])),
        lambda _: final(handoff('[[p1:table]] ["basis"]', dict(kind="table", ref="p1"))),
        lambda _: verdict("b1")]
    turn = submit_request(app, sid, "实际值超过 5 用实际值，否则取计划值")
    rid = save_report(app, command(app, sid, turn["answer_id"]))["report_id"]
    for fmt in ("md", "html"):
        text = report_export(app, rid, fmt)["data"].decode("utf8")
        assert text.count("basis = ") == 1 and "if()" not in text
        assert "then" in text and "else" in text and "有效行 2/2" in text
    # Legacy results can include a calculation note for just one of several measures.
    meta = {"metric_basis": {"grain": "input_row", "measures": [
        dict(name="net", op="difference", left="paid", right="refund"), rule]},
        "calculations": [{"label": "basis", "formula": "selected"}]}
    product, = report_detail(app, rid)["content"]["product_views"]
    assert "net = difference(paid, refund)" in list(_report_export._method({**product, "meta": meta}))


def test_separate_column_totals_keep_their_actual_operands_through_review_and_export(app):
    from data_kratos.read.api import request_answer
    from data_kratos.evidence.read_api import execution_receipt
    from conftest import last_packet
    import json

    sid = open_session(app)
    src = upload_source(app, sid, "shop.csv", b"paid,n\n10,2\n,8\n20,\n")
    def review(body):
        packet = last_packet(app.transport.sent, "sum")
        selected = packet["results"][0]
        assert "30 / 10 = 3" in selected["inline_facts"]["[[p1:calc1]]"]
        details = execution_receipt(app.store, sid, packet["execution_id"])["receipt"]["effects"]
        measure = details["groups"][0]["aggregations"]["rate"]
        assert measure["numerator_excluded_input_rows"] == [2]
        assert measure["denominator_excluded_input_rows"] == [3]
        material = json.loads(body["messages"][-1]["content"])
        entry = next(e for e in material["evidence"] if e["kind"] == "table")
        counts = entry["metric_basis"]["calculations"]["rate"]
        assert (counts["numerator_sum"], counts["denominator_sum"], counts["value"]) == (30, 10, 3)
        assert (counts["paired_numerator_sum"], counts["paired_denominator_sum"], counts["known_ratio"]) == (10, 2, 5)
        return verdict("b1")

    app.transport.steps[:] = [
        lambda _: tool("sum", "run_analysis", mode="method", method="aggregate.groups@1",
            inputs=[dict(name="s", ref=src["ref"])], args=dict(input="s", group_by=[], aggregations=[
                dict(op="RATIO_OF_SUMS", column="paid", denominator="n", ratio_scope="columns", name="rate")])),
        lambda _: final(handoff("[[p1:calc1]]", {"kind":"table","ref":"p1","block":"b1"})), review]
    run = submit_request(app, sid, "按两列各自有效行合计相除")
    answer = request_answer(app, sid, run["request_id"])
    assert "30 / 10 = 3" in answer["body"] and "共同有效 1 行" in answer["body"]
    rid = save_report(app, command(app, sid, run["answer_id"]))["report_id"]
    text = report_export(app, rid, "md")["data"].decode()
    assert "30.0 ÷ 10.0 = 3.0" in text and "10.0 ÷ 2.0 = 5.0" in text


def sample(app):
    sid = open_session(app)
    header = "order_id,day,A,private\n"
    raw = header + "".join(f"ORD-{n+1:04d},{date(2026,1,1)+timedelta(n)},{12+n},PRIVATE-{n}\n" for n in range(56))
    a = upload_source(app, sid, "alpha.csv", raw.encode())
    b = upload_source(app, sid, "beta.csv", ("B\n" + "5\n"*56).encode())
    for source, field in [(a, "A"), (b, "B")]:
        confirm_source_description(app, sid, source["ref"], 0,
                                   {"grain":"每日一笔", "columns":{field: {"meaning":"实付金额", "unit":"元"}}})
    script = """
x = data('a')[['order_id','day','A']].copy()
x['B'] = data('b')['B']
x['AB'] = x['A'] + x['B']
for i in range(1, 15):
    x['M' + str(i)] = x['A'] + i
emit_table('Compact', x, scope='单位 CNY，56 个订单，M 指标为合成示例')
y = x.copy()
for i in range(1, 15):
    y['M' + str(i)] = y['M' + str(i)] + i * 10000000000
emit_table('Expanded', y, scope='假设数据，仅用于宽度对照，单位 CNY')
emit_chart('A', table='Compact', kind='line', x='day', y='A', title='订单趋势', unit='元')
emit_chart('AB', table='Compact', kind='bar', x='day', y='AB', title='订单趋势', unit='元')
"""
    app.transport.steps[:] = [
        lambda _: tool("business", "run_analysis", mode="python", inputs=[
            {"name": "a", "ref": a["ref"]}, {"name": "b", "ref": b["ref"]}], code=script),
        lambda _: final(handoff("1 月 1 日 A 为 12 元，B 为 5 元，合计 17 元。[[p1]]\n\n"
                               "假设示例，宽表 M 列仅用于排版对照。[[p2]]\n\n"
                               "图一为 A 的 56 天记录。[[p3]]\n\n图二为 A+B，不作因果推断。[[p4]]",
                               {"kind":"table","ref":"p1","block":"b1"},
                               {"kind":"table","ref":"p2","block":"b2"},
                               {"kind":"chart","ref":"p3","block":"b3","chart_kind":"line"},
                               {"kind":"chart","ref":"p4","block":"b4","chart_kind":"bar"})),
        lambda _: verdict("b1","b2","b3","b4"),
    ]
    run = submit_request(app, sid, "两份订单表和两张趋势图，列出首日金额")
    assert run["delivery"] == "full", run
    return sid, a, b, run["answer_id"]


def test_denominator_and_unit_survive_switching_definition_and_reopening_reports(app):
    from data_kratos.read.api import request_answer, result_file

    sid = open_session(app)
    source = upload_source(app, sid, "income.csv", b"amount,users,days\n120,8,10\n")
    confirm_source_description(app, sid, source["ref"], 0, {"grain": "期间合计", "columns": {
        "amount": {"unit": "元"}, "users": {"unit": "人", "meaning": "期间去重人数"},
        "days": {"unit": "人日", "meaning": "活跃人日"}}})
    saved = []
    for column, count, unit, expected in (("users", 8, "人", 15), ("days", 10, "人日", 12)):
        text = f"120 ÷ {count} = {expected} 元/{unit}。[[p1]]"
        app.transport.steps[:] = [
            lambda _: tool("calc_" + column, "run_analysis", mode="method", method="derive.columns@1",
                           inputs=[dict(name="t", ref=source["ref"])], args={"input": "t", "formulas": [
                               dict(name="average", op="ratio", left="amount", right=column)]}),
            lambda _: final(handoff(text, {"kind": "table", "ref": "p1"})),
            lambda _: verdict("b1")]
        run = submit_request(app, sid, f"按 {column} 算单位收入，单位元/{unit}。")
        answer = request_answer(app, sid, run["request_id"])
        view, = answer["product_views"]
        formula = f"`amount` / `{column}`"
        data = result_file(app, sid, view["ref"], "csv", run["answer_id"])["data"]
        assert answer["body"] == text and float(data.decode().strip().split(",")[-1]) == expected
        assert view["meta"]["calculations"] == [
            {"label": "average", "formula": formula, "unit": "元/" + unit, "coverage": [1, 1]}]
        rid = save_report(app, command(app, sid, run["answer_id"], key=column))["report_id"]
        saved.append((rid, formula, unit, view["execution_id"], view["ref"]))
    restarted = create_app(app.store.root, app.config_dir)
    for rid, formula, unit, execution, ref in saved:
        exported = report_export(restarted, rid, "html")["data"].decode()
        assert all(part in exported for part in (formula, "元/" + unit, execution, ref, source["ref"]))
        assert "ratio()" not in exported


def test_python_method_uses_checked_operands_and_keeps_unverified_reads_separate(app):
    from data_kratos.read.api import request_answer

    sid = open_session(app)
    ref = upload_source(app, sid, "samples.csv", b"k,secs\na,3\nb,5\n")["ref"]
    confirm_source_description(app, sid, ref, 0, {"grain": "事件", "columns": {
        "secs": {"meaning": "时长", "unit": "秒"}}})
    code = """df = data('t')
emit_value('duration', int(df['secs'].sum()))
emit_value('events', len(df))
emit_table('rows', df)
emit_ratio('mean', 'duration', 'events')
emit_value('example', 4, denominator='events')"""
    app.transport.steps[:] = [
        lambda _: tool("python", "run_analysis", mode="python", inputs=[dict(name="t", ref=ref)], code=code),
        lambda _: final(handoff("时长 8 秒 [[p1]]，共 2 行 [[p2]]。原表 [[p3]]，均值 4 [[p4]]。另例 [[p5]]。",
                                *(dict(kind="table" if i == 3 else "value", ref=f"p{i}") for i in range(1, 6)))),
        lambda _: verdict("b1")]
    run = submit_request(app, sid, "核对时长、事件数、平均和另例。")
    answer = request_answer(app, sid, run["request_id"])
    assert answer["review"]["state"] == "passed" and len(app.transport.sent) == 3
    views = {p["product_ref"]: p for p in answer["product_views"]}
    duration, count, table, mean, example = (views[f"p{i}"] for i in range(1, 6))
    for view in (duration, count, table):
        assert view["execution_inputs"] == [ref] and view["execution_method"].startswith("Python ")
    assert duration["meta"]["calculations"] == [
        {"label": "求和", "formula": "SUM(`secs`) = 8", "unit": "秒", "coverage": [2, 2]}]
    assert count["meta"]["calculations"][0]["formula"] == "SIZE() = 2"
    assert mean["execution_inputs"] == [duration["ref"], count["ref"]]
    assert mean["meta"]["calculations"][0]["formula"] == "8 / 2 = 4.0"
    assert "未核实具体算式" in example["execution_method"]
    assert "calculations" not in example["meta"] and "numerator" not in example["meta"]
    rid = save_report(app, command(app, sid, run["answer_id"]))["report_id"]
    cold = create_app(app.store.root, app.config_dir)
    assert request_answer(cold, sid, run["request_id"])["product_views"] == answer["product_views"]
    delete_session(cold, sid)
    for product in report_detail(cold, rid)["content"]["product_views"]:
        original = next(v for v in views.values() if v["ref"] == product["ref"])
        assert product["execution_inputs"] == original["execution_inputs"]
        assert product["execution_method"] == original["execution_method"]
        assert product["meta"].get("calculations") == original["meta"].get("calculations")
    for fmt in ("md", "html"):
        text = report_export(cold, rid, fmt)["data"].decode()
        if fmt == "md":
            text = text.replace("\\_", "_")
        assert all(term in text for term in ["Python ", "秒", "8 / 2 = 4.0", "未核实具体算式", ref,
                                             duration["ref"], count["ref"]])


def test_source_inspection_uses_exact_version_and_status_without_querying_for_exports(app, monkeypatch):
    sid, src, aid = seed(app)
    rid = save_report(app, command(app, sid, aid, title="CON"))["report_id"]
    source_id = read_source_version(app.store, sid, "refund", 1)["source_id"]
    before = counts(app)
    replace_source_version(app, sid, "refund", "refund.csv", b"order_id,refund,private\nNEW,0,new\n", 1)
    assert report_source(app, rid, source_id)["rows"][0][0] == "ORD-0001"
    with pytest.raises(Unavailable):
        report_source(app, rid, "other")
    digest = src["sha256"]
    path = app.store.root / "artifacts" / digest[:2] / digest
    original = path.read_bytes()
    path.unlink()
    with pytest.raises(Missing):
        report_source(app, rid, source_id)
    assert report_export(app, rid, "md")["filename"] == "_CON.md"
    path.write_bytes(b"damaged")
    with pytest.raises(Corrupt):
        report_source(app, rid, source_id)
    path.write_bytes(original)
    remove_source_binding(app, sid, source_id, "remove")
    assert report_detail(app, rid)["content"]["versions"][0]["status"] == "removed"
    with pytest.raises(Denied, match="移除"):
        report_source(app, rid, source_id)
    again = save_report(app, command(app, sid, aid, "another"))["report_id"]
    delete_personal_version(app, src["file_id"], src["file_version_id"], "delete")
    assert report_detail(app, rid)["content"]["versions"][0]["status"] == "deleted"
    with pytest.raises(Denied, match="已删除"):
        report_source(app, rid, source_id)
    rename_report(app, rid, 'A:/? ![x](http://invalid) <img src="file:///private">')
    html = report_export(app, rid, "html")
    assert b"<img" not in html["data"] and "3.2%" in html["data"].decode()
    assert "/" not in html["filename"] and "![x]" not in report_export(app, rid, "md")["data"].decode()
    make = _report_export._html

    def delete_before_return(parts):
        body = make(parts)
        delete_report(app, rid)
        return body

    monkeypatch.setattr(_report_export, "_html", delete_before_return)
    with pytest.raises(Unavailable):
        report_export(app, rid, "html")
    assert "3.2%" in report_export(app, again, "md")["data"].decode()
    with browser_api(app) as web:
        for fmt in ("html", "pdf", "zip", "md"):
            assert web.get(f"/api/reports/{rid}/exports/{fmt}").status_code == 404
        assert web.get(f"/api/reports/{again}/exports/md").status_code == 200
    assert counts(app) == before


def test_two_parents_old_links_and_format_failure_are_isolated(app, monkeypatch, tmp_path):
    sid, a, b, aid = sample(app)
    rid = save_report(app, command(app, sid, aid))["report_id"]
    before = counts(app)
    row = read_report(app.store, rid)
    table, wide, line, bar = [p["ref"] for p in row["content"]["product_views"]]
    assert report_table(app, rid, table)["rows"][0][2:5] == [12,5,17]
    assert report_table(app, rid, wide, 55)["rows"][0][0] == "ORD-0056"
    assert len(row["content"]["versions"]) == 2
    for p, axis in zip(row["content"]["product_views"][2:], ("A", "AB"), strict=True):
        meta = p["meta"]
        assert meta["chart"]["y"] == axis and meta["data_ref"] == table
        assert meta["unit_declared"] == "元" and "unit" not in meta["chart"]
    other = create_app(tmp_path/"second", app.config_dir)
    with browser_api(app) as web, browser_api(other) as foreign:
        url = "/api/reports/" + rid
        for suffix in ("", "/tables/"+table, "/charts/"+line, "/exports/html"):
            assert foreign.get(url+suffix).status_code == 404
            assert foreign.get(url+suffix, headers={"X-Kratos-Access": web.headers["X-Kratos-Access"]}).status_code == 403
    for src in (b,a):
        revoke_personal_version(app, src["file_id"], src["file_version_id"], "revoke-"+src["file_id"])
        assert report_table(app, rid, table)["rows"][0][2:5] == [12,5,17]
    delete_session(app, sid)
    cold = create_app(app.store.root, app.config_dir)
    with monkeypatch.context() as m:
        from contextlib import nullcontext
        m.setattr(_print, "offline_page", nullcontext)
        def unavailable(*_):
            raise RuntimeError("render failed")
        m.setattr(_print, "render_charts", unavailable)
        with pytest.raises(ExportFailed):
            report_export(cold, rid, "zip")
        m.setattr(_print, "render_charts", lambda page, images: {k: (b"png", []) for k in images})
        with monkeypatch.context() as failure:
            failure.setattr(_report_export, "ZipFile", unavailable)
            with pytest.raises(ExportFailed):
                report_export(cold, rid, "zip")
            assert b"ORD-0056" in report_export(cold, rid, "html")["data"]
        assert ZipFile(BytesIO(report_export(cold, rid, "zip")["data"])).namelist() == [
            "report.md","images/figure-001.png","images/figure-002.png"]
    for ref in (line,bar):
        digest = row["resources"][ref]
        (app.store.root / "artifacts" / digest[:2] / digest).unlink()
    with pytest.raises(Conflict):
        report_export(cold, rid, "zip")
    text = report_export(cold, rid, "md")["data"].decode()
    assert text.count("报告资源缺失") == 2 and "ORD-0056" in text and "PRIVATE-" not in text
    assert counts(cold) == before


def test_remove_then_save_single_and_joint_after_restart_and_revoke_during_download(app, monkeypatch):
    sid, _, b, joint = sample(app)
    other = open_session(app)
    binding = introduce_source(app, other, {**{k:b[k] for k in ("file_id","file_version_id")}, "command_id":"bind"})
    app.transport.steps[:] = [
        lambda _: tool("B", "run_analysis", mode="python", inputs=[{"name":"t","ref":b["ref"]}],
                       code="emit_table('OnlyB', data('t').head(1), scope='仅首日')"),
        lambda _: final(handoff("首日 B 为 5 元。[[p1]]", {"kind":"table", "ref":"p1"})),
        lambda _: verdict("b1")]
    single = submit_request(app, sid, "只列出 B 首日")["answer_id"]
    before = counts(app)
    prior = save_report(app, command(app, sid, joint, "prior"))["report_id"]
    source = read_source_version(app.store, sid, "beta", 1)
    remove_source_binding(app, sid, source["source_id"], "remove-b")
    cold = create_app(app.store.root, app.config_dir)
    after = save_report(cold, command(cold, sid, joint, "after"))["report_id"]
    only = save_report(cold, command(cold, sid, single, "only"))["report_id"]
    assert source_detail(cold, other, binding["ref"], 1)["rows"] == [[5]]
    with pytest.raises(Denied):
        source_detail(cold, sid, b["ref"], 1)
    make = _report_export._html

    def revoke(parts):
        html = make(parts)
        revoke_personal_version(cold, b["file_id"], b["file_version_id"], "revoke")
        return html

    monkeypatch.setattr(_report_export, "_html", revoke)
    assert "首日 B 为 5 元" in report_export(cold, only, "html")["data"].decode()
    with pytest.raises(Denied):
        source_detail(cold, other, binding["ref"], 1)
    for identity in (prior, after):
        first = report_detail(cold, identity)["content"]["product_views"][0]
        assert report_table(cold, identity, first["ref"], 0, 1)["rows"][0][2:5] == [12,5,17]
    assert counts(cold) == before

def test_offline_bytes_ready_before_slow_close_and_cleanup_failure_is_recorded(monkeypatch, caplog):
    from contextlib import contextmanager
    from threading import Event, get_ident

    closing, release, closed = Event(), Event(), Event()
    caller = get_ident()

    logger = _print.logging.getLogger(_print.__name__)
    warn = logger.warning

    def observe_warning(*args, **kwargs):
        warn(*args, **kwargs)
        closed.set()

    monkeypatch.setattr(logger, "warning", observe_warning)

    @contextmanager
    def delayed_close():
        yield get_ident()
        closing.set()
        assert release.wait(5)
        raise OSError("close failed")

    monkeypatch.setattr(_print, "offline_page", delayed_close)
    try:
        assert _print.render_offline(lambda owner: owner == get_ident() != caller)
        assert closing.wait(2) and not closed.is_set()
    finally:
        release.set()
    assert closed.wait(2)
    assert "Offline browser cleanup failed" in caplog.text
