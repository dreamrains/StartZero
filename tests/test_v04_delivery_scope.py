"""A single review sees both the effective request and the actual delivery.

The replies below exercise existing rulings. Their semantic quality needs a live model.
"""
import json

import pytest
from conftest import final, is_review_packet, tool
from data_kratos.app import create_app
from data_kratos.read import api as read
from data_kratos.runtime import api


def publish(app, data_dir, config_dir, question, source, code, text, items, *, remove=(), gaps=()):
    sid = api.open_session(app)
    ref = api.upload_source(app, sid, "test.csv", source.encode())["ref"]
    sent = []

    def review(packet):
        assert is_review_packet(packet)
        basis = json.loads(packet["messages"][-1]["content"])
        sent.append(basis)
        decisions = [dict(id=i, action="remove", reason="超出所求范围") if i in remove
                     else dict(id=i, action="keep") for i in basis["review_index"]["expected"]]
        return final(json.dumps(dict(verdicts=decisions, missing=gaps), ensure_ascii=False))

    handoff = json.dumps(dict(version=2, claim="new", items=items), ensure_ascii=False)
    app.transport.steps[:] = [
        lambda _: tool("calc", "run_analysis", mode="python", inputs=[dict(name="t", ref=ref)], code=code),
        lambda _: final(text + "\n<!--handoff:" + handoff + "-->"),
        review,
    ]
    result = api.submit_request(app, sid, question)
    assert len(app.transport.sent) == 3 and len(sent) == 1
    # The effective question and draft stay together even with Python execution evidence.
    keys = list(sent[0])
    pos = keys.index("question")
    assert keys[pos:pos + 3] == ["question", "candidate", "items"]
    assert sent[0]["question"] == question and sent[0]["executions"][0]["mode"] == "python"
    cold = create_app(data_dir, config_dir, transport=app.transport)
    rid = result["request_id"]
    answer = read.request_answer(cold, sid, rid)
    assert answer == read.request_answer(app, sid, rid)
    table, = answer["products"]
    csv = read.result_file(cold, sid, table, "csv")["data"].decode("utf-8-sig")
    return answer, csv, sent[0]


@pytest.mark.parametrize("request_text,name_allowed", [
    ("只交汇总。", False),
    ("不展示任何单条记录。", False),
    ("另请在正文点名被剔除的样本。", True),
])
def test_individuals_in_prose(app, data_dir, config_dir, request_text, name_allowed):
    answer, csv, basis = publish(
        app, data_dir, config_dir, "按区合计通过的样本数。" + request_text,
        "区,样本,通过\n北,HJ6,0\n北,VX3,1\n南,L4,1\n",
        "t=data('t'); emit_table('区域', t[t['通过']==1].groupby('区',as_index=False)['通过'].sum())",
        "剔除样本 HJ6。\n\n[[p1:table]]\n\n按区统计通过数。", [dict(label="区域统计", ref="p1")],
        remove=() if name_allowed else ("b1",))
    assert "HJ6" in basis["candidate"][0]["text"]
    assert ("HJ6" in answer["body"]) == name_allowed
    assert "HJ6" not in csv and "北,1" in csv and "南,1" in csv
    assert "按区统计通过数" in answer["body"] and answer["delivery"] == "full"


@pytest.mark.parametrize("request_text,value,gap", [
    ("求每区重量，列明缺口。", "None", "author"),
    ("求每区重量，列明缺口。", "None", "review"),
    ("求每区重量，列明缺口。", "'无法确认'", "review"),
    ("只核查每区重量能否确认。", "None", None),
    ("我改为只要可确认范围，其他区域可留空。", "None", None),
    ("求每区重量，列明缺口。", "3", None),
])
def test_custom_numbers_and_scope(app, data_dir, config_dir, request_text, value, gap):
    label, reason = "南区重量", "原值无法确认"
    rows = "区,重量,备注\n北,0,\n南," + ("3" if value == "3" else "?") + ",\n"
    code = ("t=data('t'); t['重量']=[0," + value + "]; emit_table('分区', t)")
    items = [dict(label="分区表", ref="p1")]
    if gap == "author":
        items.append(dict(label=label, missing=reason))
    answer, csv, basis = publish(
        app, data_dir, config_dir, request_text, rows, code, "按区核对，保留有效零。\n\n[[p1:table]]", items,
        gaps=[label + "：" + reason] if gap else [])
    assert basis["evidence"][0]["rows"][0]["重量"] == 0
    assert "北,0" in csv and "南,0" not in csv
    assert answer["delivery"] == ("partial" if gap else "full")
    assert answer["body"].count(reason) == int(bool(gap))
    if gap:
        assert label in answer["body"]
    if gap == "author":
        assert answer["items"][-1]["state"] == "missing"


@pytest.mark.parametrize("form", ["citation", "display", "both", "removed", "standalone", "optional", "rejected", "scalar"])
def test_working_table_is_not_an_attachment(app, data_dir, config_dir, form):
    from conftest import handoff, last_packet
    from data_kratos.contracts.errors import Denied, Unavailable
    from test_v04_reports import command

    sid = api.open_session(app)
    source = api.upload_source(app, sid, "stock.csv", b"zone,qty,lot\nA,2,private-A\nB,3,private-B\nC,0,private-C\n")
    detail = dict(kind="table", ref="p1", required=form == "both")
    total = dict(kind="table", ref="p3")
    body = "排除零库存后合计五件 [[p1]]。[[p3]]"
    items = [total]
    if form in ("both", "optional"):
        items.append(detail)
    elif form == "display":
        body, items = '[[p1:table]] ["zone","qty"]', [dict(kind="text", block="b1")]
    elif form == "standalone":
        body = ""
    elif form == "scalar":
        body, items = "库存共五件。[[p3]]", [dict(kind="value", ref="p3")]

    def group(_):
        ref = last_packet(app.transport.sent, "keep")["results"][0]["ref"]
        return tool("sum", "run_analysis", mode="method", method="aggregate.groups@1",
                    inputs=[dict(name="t", ref=ref)],
                    args=dict(input="t", group_by=[], aggregations=[dict(op="SUM", name="total", column="qty")]))

    def audit(packet):
        material = json.loads(packet["messages"][-1]["content"])
        evidence = {e["id"]: e for e in material["evidence"]}
        if form in ("citation", "both", "display"):
            assert "private-A" in str(evidence["E1"])
        assert bool(evidence["E1"].get("formats")) == (detail in items)
        action = "remove" if form == "removed" else "keep"
        ruling = dict(id="b1", action=action, reason="解释不成立" if action == "remove" else "可核")
        return final(json.dumps(dict(verdicts=[ruling], missing=[])))

    if form == "rejected":
        # An optional independent supplement can fail without taking down the subtotal.
        body = "有货明细。[[p1]]"
        items = [dict(kind="table", ref="p1"), dict(total, required=False)]

        def audit_extra(packet):
            material = json.loads(packet["messages"][-1]["content"])
            assert material["candidate"][1]["result"]["id"] == "item2"
            return final(json.dumps(dict(verdicts=[dict(id="b1", action="keep"),
                         dict(id="b2", action="remove", reason="补充表不需要")], missing=[])))

    app.transport.steps[:] = [
        lambda _: tool("keep", "run_analysis", mode="method", method="transform.table@1",
                       inputs=[dict(name="t", ref=source["ref"])],
                       args=dict(input="t", steps=[dict(op="filter", where=dict(column="qty", operator="gt", value=0))])),
        group, lambda _: final(handoff(body, *items)), audit_extra if form == "rejected" else audit,
    ]
    result = api.submit_request(app, sid, dict(display="只在正文展示有库存的区号和数量", both="有货明细与合计表",
                                rejected="交有货明细", scalar="只报合计值").get(form, "交有货合计表"))
    assert result["review"] == "passed" and len(app.transport.sent) == 4, result
    answer = read.request_answer(app, sid, result["request_id"])
    ref, summary = [last_packet(app.transport.sent, key)["results"][0]["ref"] for key in ("keep", "sum")]
    expected = [] if form in ("display", "scalar") else [summary]
    if form in ("both", "optional"):
        expected.append(ref)
    if form == "rejected":
        expected = [ref]
    assert answer["products"] == expected
    if form in ("display", "scalar", "standalone", "rejected"):
        assert answer["delivery"] == "full"
    if form == "citation":
        assert answer["citations"]["p1"] == ref and "排除 1 行" in answer["body"]
    if form == "scalar":
        assert "SUM(qty) = 5" in answer["body"]
    if form == "removed":
        assert "排除零库存" not in answer["body"]
    api.revoke_source(app, sid, source["ref"])
    cold = create_app(data_dir, config_dir, transport=app.transport)
    saved = read.read_answer(cold, sid, answer["answer_id"])
    assert saved["body"] == answer["body"] and saved["products"] == expected
    if ref not in expected:
        assert "private-A" not in json.dumps(saved)
        with pytest.raises((Denied, Unavailable)):
            read.result_file(cold, sid, ref, "csv", saved["answer_id"])
        with pytest.raises((Denied, Unavailable)):
            read.result_view(cold, sid, ref)
    else:
        assert b"private-A" in read.result_file(cold, sid, ref, "csv", saved["answer_id"])["data"]
    if form == "display":
        rid = api.save_report(cold, command(cold, sid, saved["answer_id"]))["report_id"]
        md = read.report_export(cold, rid, "md")["data"].decode()
        assert "| A | 2 |" in md and "private-A" not in md and "lot" not in md
    assert len(app.transport.sent) == 4


@pytest.mark.parametrize("revoke_before", [False, True])
def test_prior_delivery_does_not_attach_a_table_to_a_later_citation(app, revoke_before):
    from conftest import handoff, tool, verdict
    from data_kratos.contracts.errors import Unavailable
    from test_v04_reports import command

    sid = api.open_session(app)
    source = api.upload_source(app, sid, "data.csv", b"id,n\nprivate,2\n")
    app.transport.steps[:] = [
        lambda _: tool("original", "run_analysis", mode="python", inputs=[dict(name="t", ref=source["ref"])],
                       code="emit_table('original',data('t'))"),
        lambda _: final(handoff("明细 [[p1]]", dict(kind="table", ref="p1"))), lambda _: verdict("b1")]
    first = api.submit_request(app, sid, "交明细表")
    ref, = read.read_answer(app, sid, first["answer_id"])["products"]
    if revoke_before:
        app.hooks["before_commit"] = lambda _: api.revoke_source(app, sid, source["ref"])
    app.transport.steps[:] = [
        lambda _: tool("prior", "inspect", kind="answer", ref="answer:" + first["answer_id"]),
        lambda _: tool("source", "inspect", kind="source", ref=source["ref"], limit=1),
        lambda _: final(handoff("只有一行。[[p1]]", dict(kind="text", block="b1"))), lambda _: verdict("b1")]
    second = api.submit_request(app, sid, "核对原始数据，只回答总行数")
    if not revoke_before:
        api.revoke_source(app, sid, source["ref"])
    aid = second["answer_id"]
    view = read.read_answer(app, sid, aid)
    assert ("只有一行" in view["body"]) == (not revoke_before)
    assert not view["products"] and b"private" in read.result_file(app, sid, ref, "csv", first["answer_id"])["data"]
    with pytest.raises(Unavailable):
        read.result_file(app, sid, ref, "csv", aid)
    if not revoke_before:
        rid = api.save_report(app, command(app, sid, aid))["report_id"]
        assert not read.report_detail(app, rid)["content"]["product_views"]


@pytest.mark.parametrize("case", ["display", "citation", "withdrawn", "two_texts"])
def test_compact_text_coverage_uses_only_retained_display(app, case):
    from conftest import verdict

    sid = api.open_session(app)
    source = api.upload_source(app, sid, "stock.csv", b"zone,qty,lot\nA,2,private-A\n")
    text = '# 库存\n\n' + ('[[p1]]' if case == "citation" else '[[p1:table]] ["zone","qty"]')
    items = [dict(label="库存展示", kind="text")]
    if case == "two_texts":
        items.append(dict(label="补货日期", kind="text"))
    draft = text + "\n<!--handoff:" + json.dumps(dict(version=2, claim="new", items=items)) + "-->"
    app.transport.steps[:] = [
        lambda _: tool("stock", "run_analysis", mode="method", method="transform.table@1",
                       inputs=[dict(name="t", ref=source["ref"])],
                       args=dict(input="t", steps=[dict(op="filter", where=dict(column="qty", operator="gt", value=0))])),
        lambda _: final(draft),
        lambda _: verdict("b1", "b2") if case != "withdrawn" else final(json.dumps(dict(
            keep=["b1"], verdicts=[dict(id="b2", action="remove", reason="不保留该展示")], missing=[]))),
    ]
    run = api.submit_request(app, sid, "正文展示区号和数量。" + ("另说明补货日期。" if case == "two_texts" else ""))
    answer = read.request_answer(app, sid, run["request_id"])
    assert run["calls"] == 3 and run["executions"] == 1 and run["review"] == "passed"
    assert not answer["products"] and "private-A" not in answer["body"]
    assert ("| A | 2 |" in answer["body"]) == (case in ("display", "two_texts"))
    assert (answer["delivery"] == "full") == (case == "display")
    if case == "display":
        assert answer["items"][0]["state"] == "delivered" and "未完成项" not in answer["body"]
    elif case == "two_texts":
        assert answer["delivery"] == "unknown" and not answer["items"]
    else:
        assert not any(i["label"] == items[-1]["label"] and i["state"] == "delivered" for i in answer["items"])


@pytest.mark.parametrize("case", ["failed", "optional", "unrelated", "standalone"])
def test_summary_citation_does_not_replace_a_failed_display(app, data_dir, config_dir, case):
    sid = api.open_session(app)
    raw = b"zone,qty,lot\nA,2,one\nB,3,two\n"
    source = api.upload_source(app, sid, "stock.csv", raw)
    inputs = [dict(name="t", ref=source["ref"])]
    items = [dict(label="完整原表", kind="file", format="csv", ref="p1"),
             dict(label="首区数量", ref="p2", required=case != "optional")]
    display = '[[p2:table]] ["zone","qty"]' if case != "unrelated" else "另有推测。"
    text = display + "\n\n按区号升序取首区。" + ("" if case == "standalone" else "[[p2]]")
    draft = text + "\n<!--handoff:" + json.dumps(dict(version=2, claim="new", items=items)) + "-->"

    def review(packet):
        data = json.loads(packet["messages"][-1]["content"])
        assert data["items"][1]["kind"] == "summary"
        assert ("b1" in data["review_index"]["expected"]) == (case == "unrelated")
        return final(json.dumps(dict(verdicts=[
            dict(id=i, action="remove", reason="推测无依据") if i == "b1" else dict(id=i, action="keep")
            for i in data["review_index"]["expected"]], missing=[])))

    app.transport.steps[:] = [
        lambda _: tool("file", "run_analysis", mode="export", inputs=inputs, formats=["csv"]),
        lambda _: tool("top", "run_analysis", mode="method", method="rank.top@1", inputs=inputs,
                       args=dict(input="t", sort_by="zone", direction="asc", n=1, columns=["zone", "qty"])),
        lambda _: final(draft), review]
    run = api.submit_request(app, sid, "交完整原表 CSV。" + dict(
        failed="正文展示首区数量。", optional="可附首区数量。", unrelated="另交首区排名摘要。",
        standalone="单独交首区排名摘要。")[case])
    assert run["calls"] == 4 and run["executions"] == 1 and run["review"] == "passed"  # export 不计分析次数
    cold = create_app(data_dir, config_dir, transport=app.transport)
    answer = read.request_answer(cold, sid, run["request_id"])
    assert answer == read.request_answer(app, sid, run["request_id"])
    file, summary = answer["items"]
    assert file["state"] == "delivered" and "按区号升序" in answer["body"]
    assert read.result_file(cold, sid, file["ref"], "csv", answer["answer_id"])["data"].decode(
        "utf-8-sig").splitlines() == raw.decode().splitlines()
    assert answer["delivery"] == ("partial" if case == "failed" else "full")
    if case == "failed":
        assert summary["state"] == "missing" and "展示" in summary["missing"]
        assert "首区数量" in answer["body"] and "p2" in answer["citations"]
    if case in ("unrelated", "standalone"):
        assert summary["state"] == "delivered"
