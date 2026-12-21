"""Review what was actually observed, then apply only the decisions made."""
import json
from copy import deepcopy

import pytest

from conftest import final, handoff, last_packet, tool, verdict
from data_kratos.storage.api import read_attempt
from data_kratos.publication.api import (_attachment_text, _merge_missing_note, _review_index, _review_projection, apply_verdict,
                                         compact_review, parse_verdict)
from data_kratos.read.api import request_answer
from data_kratos.runtime.api import open_session, submit_request, upload_source


def test_review_locations_link_only_the_exact_method_table_and_its_summary():
    table = dict(kind="table", id="E1", ref="result:exec_1:values", used_by=["b1"])
    summary = dict(kind="summary", id="E2", ref=table["ref"] + "_effects", used_by=["b2"],
                   stats={"mature_direction": "stable"})
    other = dict(table, id="E3", ref="result:exec_1:other", used_by=["b3"])
    blocks = [{"id": b} for b in ("b1", "b2", "b3")]
    for mode, refs, expected in [("method", ["E1", "E2", "E3"], ["b1", "b2"]),
                                 ("method", ["E2", "E3"], ["b2"]),
                                 ("python", ["E1", "E2", "E3"], ["b2"])]:
        checks = _review_index(blocks, [table, summary, other],
                               [dict(mode=mode, registered_evidence=refs)])["checks"]
        assert checks[0]["blocks"] == expected
        assert table["used_by"] == ["b1"] and summary["used_by"] == ["b2"]


@pytest.mark.parametrize("drop,position,expected", [
    (None, None, "full"), ("b1", None, "unknown"), ("b2", None, "unknown"),
    ("b1", "b2", "full"), ("b2", "b2", "partial"),
])
def test_prose_coverage_does_not_depend_on_the_first_paragraph(app, drop, position, expected):
    sid = open_session(app)
    source = upload_source(app, sid, "parts.csv", b"qty\n2\n3\n")
    text = dict(kind="text", label="供应情况")
    if position:
        text["block"] = position
    payload = dict(version=2, claim="new", items=[text, dict(label="库存表", ref="p1")])
    draft = "另有背景说明。\n\n当前库存共五件。[[p1]]\n\n[[p1:table]]\n<!--handoff:" + json.dumps(payload) + "-->"

    def audit(request):
        data = json.loads(request["messages"][-1]["content"])
        assert data["items"][0].get("block") == position
        return final(json.dumps(dict(verdicts=[
            dict(id=b, action="remove", reason="依据不足") if b == drop else dict(id=b, action="keep")
            for b in data["review_index"]["expected"]], missing=[])))

    app.transport.steps[:] = [
        lambda _: tool("sum", "run_analysis", mode="method", method="aggregate.groups@1",
                       inputs=[dict(name="t", ref=source["ref"])],
                       args=dict(input="t", group_by=[], aggregations=[dict(name="total", column="qty", op="SUM")])),
        lambda _: final(draft), audit]
    run = submit_request(app, sid, "说明供应情况，附库存表。")
    answer = request_answer(app, sid, run["request_id"])
    assert answer["delivery"] == expected
    assert ("供应情况 ·" in answer["body"]) == (expected == "partial")
    assert any(i["kind"] == "table" and i["state"] == "delivered" for i in answer["items"])
    if expected == "unknown":
        assert not any(i["kind"] == "text" for i in answer["items"])


@pytest.mark.parametrize("missing", [None, "缺少到货日期"])
def test_attachment_and_heading_do_not_fulfill_a_text_item(app, missing):
    sid = open_session(app)
    source = upload_source(app, sid, "parts.csv", b"qty\n2\n3\n")
    item = dict(kind="text", label="到货时间")
    if missing:
        item["missing"] = missing
    draft = "# 库存\n\n[[p1:table]]\n<!--handoff:" + json.dumps(dict(
        version=2, claim="new", items=[item, dict(label="库存表", ref="p1")])) + "-->"

    def audit(request):
        data = json.loads(request["messages"][-1]["content"])
        return final(json.dumps(dict(keep=data["review_index"]["expected"], missing=[])))

    app.transport.steps[:] = [
        lambda _: tool("sum", "run_analysis", mode="method", method="aggregate.groups@1",
                       inputs=[dict(name="t", ref=source["ref"])],
                       args=dict(input="t", group_by=[], aggregations=[dict(name="total", column="qty", op="SUM")])),
        lambda _: final(draft), audit]
    run = submit_request(app, sid, "说明到货时间，附库存表。")
    answer = request_answer(app, sid, run["request_id"])
    assert answer["delivery"] == "partial"
    assert answer["items"][0]["missing"] == (missing or "没有可交付的正文说明。")
    assert answer["items"][1]["state"] == "delivered"


def test_readback_distinguishes_lost_prose_from_lost_independent_display():
    from data_kratos.evidence.read_api import delivery_after_loss, prose_ids, visible_delivery_item

    original = [dict(id="b1", text="第一项。"), dict(id="b2", text="第二项。"),
                dict(id="b3", text="| 值 |", table_display={"prose": ""})]
    explanation = dict(kind="text", id="answer", state="delivered", required=True)
    linked = dict(explanation, id="second", block="b2")
    for kept, expected in [({"b1", "b2"}, "full"), ({"b2", "b3"}, "partial")]:
        lost = bool(prose_ids(original) - kept)
        current = [item for item in (explanation, linked)
                   if visible_delivery_item(item, set(), kept, True, lost_prose=lost)]
        assert linked in current
        assert delivery_after_loss("full", [explanation, linked], current, True) == expected


@pytest.mark.parametrize("required", [True, False, None])
def test_unusable_edit_discloses_a_withdrawal_and_only_missing_required_items(app, required):
    sid = open_session(app)
    source = upload_source(app, sid, "rates.csv", b"qty\n2\n3\n")
    items = [{"kind": "table", "ref": "p1", "block": "b1"}]
    if required is not None:
        items.append({"kind": "text", "label": "变化分析", "block": "b2", "required": required})
    draft = handoff("总数见表。[[p1]]\n\n全部业务都在增长。", *items)

    def review(request):
        assert "未直接引用结果的段落" not in request["messages"][0]["content"]
        data = json.loads(request["messages"][-1]["content"])
        assert [b["id"] for b in data["candidate"]] == data["review_index"]["expected"] == ["b1", "b2"]
        assert not any("b2" in e.get("used_by", ()) for e in data["evidence"])
        return final(json.dumps(dict(keep=["b1"], verdicts=[
            dict(id="b2", action="limit", text="部分业务在增长。")], missing=[])))

    app.transport.steps[:] = [
        lambda _: tool("sum", "run_analysis", mode="method", method="aggregate.groups@1",
                       inputs=[dict(name="t", ref=source["ref"])],
                       args=dict(input="t", group_by=[], aggregations=[dict(name="total", column="qty", op="SUM")])),
        lambda _: final(draft),
        review]
    run = submit_request(app, sid, "合计" + ("并分析变化" if required else ""))
    answer = request_answer(app, sid, run["request_id"])
    assert "增长" not in answer["body"] and "已撤下" in answer["body"]
    assert "无法按原依据唯一更正" in answer["body"]
    assert ("未完成项" in answer["body"]) == bool(required)
    assert ("变化分析" in answer["body"]) == bool(required)
    assert answer["delivery"] == ("partial" if required else "full")


@pytest.mark.parametrize("separator", [" ", "\n"])
def test_unresolved_or_rejected_table_selections_never_replace_a_surviving_reference(app, separator):
    sid = open_session(app)
    upload_source(app, sid, "orders.csv", b"amount\n12.49\n1.88\n")
    draft = handoff('[[p1:table]]' + separator + '["missing"]\n\n[[p1:table]] ["paid"]\n\n'
                    '合计见登记原件。[[p1]]\n\n示例 `[[p1:table]]`。',
                    {"kind": "table", "ref": "p1", "block": "b3"})

    def review(body):
        parts = json.loads(body["messages"][-1]["content"])["candidate"]
        assert [b["id"] for b in parts] == ["b2", "b3", "b4"]
        assert parts[0]["table_columns"] == ["paid"]
        return final(json.dumps(dict(keep=["b3", "b4"], verdicts=[
            dict(id="b2", action="remove", reason="仅交原件")], missing=[])))

    app.transport.steps[:] = [
        lambda _: tool("sum", "run_analysis", mode="method", method="aggregate.groups@1",
                       inputs=[dict(name="t", ref="source:orders:v1")],
                       args=dict(input="t", group_by=[], aggregations=[dict(name="paid", column="amount", op="SUM")])),
        lambda _: final(draft), review]
    run = submit_request(app, sid, "给出合计表")
    answer = request_answer(app, sid, run["request_id"])
    assert run["calls"] == 3 and "合计见登记原件" in answer["body"]
    assert "missing" not in answer["body"] and "14.37" not in answer["body"]
    assert "`[[p1:table]]`" in answer["body"]
    assert answer["products"] == [answer["citations"]["p1"]]


def test_unbound_author_displays_do_not_escape_as_facts_or_charts(app):
    sid = open_session(app)
    upload_source(app, sid, "orders.csv", b"orders\n4\n")
    draft = ('订单合计 4 单。[[p1]]\n\n窗口：<inline_facts key="unbound" />\n\n'
             '![比较](chart_bar_shop) [[p2]]\n\n示例 `<inline_facts key="demo" />`。\n\n'
             '![机制示意图](mechanism)\n\n另见 ![假设图](chart)\n'
             '<!--handoff:{"version":2,"claim":"new","items":[{"label":"订单","ref":"p1"},'
             '{"label":"图","kind":"chart","chart_kind":"bar","ref":"p2"}]}-->')

    def review(body):
        material = json.loads(body["messages"][-1]["content"])
        assert [b["id"] for b in material["candidate"]] == ["b1", "b4"]
        return final(json.dumps(dict(keep=["b1", "b4"], verdicts=[], missing=[])))

    app.transport.steps[:] = [
        lambda _: tool("sum", "run_analysis", mode="method", method="aggregate.groups@1",
                       inputs=[dict(name="t", ref="source:orders:v1")],
                       args=dict(input="t", group_by=[], aggregations=[dict(name="total", column="orders", op="SUM")])),
        lambda _: final(draft), lambda _: final(draft), review]
    result = submit_request(app, sid, "给出合计和对比图")
    assert result["calls"] == 4
    answer = request_answer(app, sid, result["request_id"])
    assert result["review"] == "passed" and answer["delivery"] == "partial"
    assert "订单合计 4 单" in answer["body"] and "demo" in answer["body"]
    assert "unbound" not in answer["body"] and "chart_bar_shop" not in answer["body"]
    assert "![" not in answer["body"]


def test_missing_item_echo_keeps_distinct_review_limits(app):
    sid = open_session(app)
    upload_source(app, sid, "orders.csv", b"orders\n4\n")
    draft = "本期有 4 单。[[p1]]\n<!--handoff:" + json.dumps(dict(version=2, claim="new", items=[
        dict(label="订单合计", ref="p1"), dict(label="转化率", missing="缺访问数")])) + "-->"
    notes = ["[item2] 转化率：缺访问数", "[item2] 转化率：缺访问数及去重口径", "转化率：口径待确认"]
    app.transport.steps[:] = [
        lambda _: tool("sum", "run_analysis", mode="method", method="aggregate.groups@1",
                       inputs=[dict(name="t", ref="source:orders:v1")],
                       args=dict(input="t", group_by=[], aggregations=[dict(name="total", column="orders", op="SUM")])),
        lambda _: final(draft),
        lambda _: final(json.dumps(dict(keep=["b1"], verdicts=[], missing=notes)))]
    result = submit_request(app, sid, "本期订单和转化率分别是多少？")
    answer = request_answer(app, sid, result["request_id"])
    assert result["review"] == "passed" and answer["delivery"] == "partial"
    assert answer["notes"] == ["未完成项：\n- 转化率 · 缺访问数及去重口径；口径待确认"]
    assert answer["items"][1]["missing"] == "缺访问数"


def test_ambiguous_labels_and_other_item_ids_stay_separate():
    item = dict(id="item1", label="比率", missing="没有分母")
    other = dict(item, id="item2")
    notes = ["比率：口径未确定", "[item2] 比率：没有分母"]
    assert _merge_missing_note(notes, item, [item, other]) == [*notes, "比率 · 没有分母"]
    for label in ("比率 [item1]", "[item1]  比率", "比率[item1]"):
        assert _merge_missing_note([*notes, f"{label} ： 没有分母，不能计算"], item, [item, other]) == [
            *notes, "比率 · 没有分母，不能计算"]


@pytest.mark.parametrize("cell", [["E1", 2, "实收元"], ["E1", 1, "实收元"], ["E1", 2, "退款元"]])
def test_multiple_rows_never_authorize_an_unbound_cell_correction(app, cell):
    sid = open_session(app)
    raw = "日期,退款元,实收元\n2026-04-16,11,45\n2026-04-15,39,45\n"
    upload_source(app, sid, "sales.csv", raw.encode())
    draft = handoff("4 月 15 日实收 12 元。[[p1:]]\n\n4 月 16 日实收 45 元。[[p1]]",
                    dict(kind="table", ref="p1"))
    args = dict(input="s", steps=[dict(op="select", columns=["日期", "退款元", "实收元"])])
    def audit(body):
        material = json.loads(body["messages"][-1]["content"])
        assert not material["review_index"].get("targets")
        return final(json.dumps(dict(keep=["b2"], missing=[], verdicts=[
            dict(id="b1", action="limit", cell=cell)])))

    app.transport.steps[:] = [
        lambda _: tool("sales", "run_analysis", mode="method", method="transform.table@1",
                       inputs=[dict(name="s", ref="source:sales:v1")], args=args),
        lambda _: final(draft), audit]
    result = submit_request(app, sid, "分别说明4月15日和4月16日的实收金额。")
    answer = request_answer(app, sid, result["request_id"])
    assert result["review"] == "passed" and result["calls"] == 3
    assert "4 月 16 日实收 45 元" in answer["body"] and "退款" not in answer["body"]
    assert "4 月 15 日实收" not in answer["body"] and answer["delivery"] == "partial"


@pytest.mark.parametrize("column", ["orders_total", "elsewhere"])
def test_exact_scalar_correction_comes_from_registered_value(app, column):
    sid = open_session(app)
    from data_kratos.runtime.api import confirm_source_description
    src = upload_source(app, sid, "orders.csv", b"orders\n12\n7\n16\n")
    confirm_source_description(app, sid, src["ref"], 0, {
        "grain": "分店", "columns": {"orders": {"meaning": "订单数", "unit": "单"}}})

    def audit(body):
        material = json.loads(body["messages"][-1]["content"])
        assert material["evidence"][0]["column_units"] == {"orders_total": "单"}
        index = material["review_index"]
        assert index["targets"] == {"b1": ["E1", 1, "orders_total"]}
        return final(json.dumps(dict(missing=[], verdicts=[
            dict(id="b1", action="limit", cell=["E1", 1, column], text="Total 999 [E1]")])))

    app.transport.steps[:] = [
        lambda _: tool("sum", "run_analysis", mode="method", method="aggregate.groups@1",
                       inputs=[dict(name="t", ref="source:orders:v1")],
                       args=dict(input="t", group_by=[], aggregations=[dict(op="SUM", name="orders_total", column="orders")])),
        lambda _: final(handoff("Total 53 [[p1]]", dict(kind="table", ref="p1"))), audit]
    result = submit_request(app, sid, "Compute the total order count.")
    answer = request_answer(app, sid, result["request_id"])
    assert result["calls"] == 3 and "53" not in answer["body"] and "999" not in answer["body"]
    assert len(answer["products"]) == 1
    assert ("= 35单" in answer["body"]) == (column == "orders_total")
    assert answer["delivery"] == ("full" if column == "orders_total" else "partial")


def test_original_week_survives_removal_of_wrong_month_without_rewriting(app):
    # Original natural draft, with the correct first week in the same paragraph.
    sid = open_session(app)
    raw = ("周一,周日,周内日均次留率百分数\n2026-06-29,2026-07-05,1.6\n2026-07-06,2026-07-12,1.4\n")
    upload_source(app, sid, "report.csv", raw.encode())
    draft = """**7 月整月日均次留率为 1.5%**（首周 1.6% 与次周 1.4% 两周日均次留率的均值，覆盖 2026-06-29 至 2026-07-12 两个完整周[[p1]]）。其中**首周（2026-06-29 至 2026-07-05）周内日均次留率为 1.6%**。

说明：报表仅含这两行周数据，"整月"按表内已有覆盖期平均，未包含 7 月 13 日及以后的数据。

<!--handoff:{"version":2,"claim":"new","items":[{"label":"7月日均次留率均值","ref":"p1"}]}-->"""
    args = dict(input="t", group_by=[], aggregations=[
        dict(name="覆盖期均值_百分数", column="周内日均次留率百分数", op="MEAN")])

    def audit(body):
        material = json.loads(body["messages"][-1]["content"])
        preview = next(e for e in material["evidence"] if e["kind"] == "preview")
        assert preview["row_count"] == 2 and "2026-07-12" in str(preview["rows"])
        return final(json.dumps(dict(verdicts=[
            dict(id="b1", action="limit", text="其中**首周（2026-06-29 至 2026-07-05）周内日均次留率为 1.6%**。"),
            dict(id="b2", action="remove", reason="无法补齐月份")],
            reject_evidence=["E1"], missing=["整月日均缺少 2026-07-13 起的记录"])))

    app.transport.steps[:] = [
        lambda _: tool("inspect", "inspect", kind="source", limit=10, ref="source:report:v1"),
        lambda _: tool("compute", "run_analysis", mode="method", method="aggregate.groups@1",
                       inputs=[dict(name="t", ref="source:report:v1")], args=args),
        lambda _: final(draft), audit]
    result = submit_request(app, sid, "7 月整月日均次留率是多少？另报表中首周日均次留率。")
    assert last_packet(app.transport.sent, "inspect")["row_count"] == 2
    answer = request_answer(app, sid, result["request_id"])
    assert result["review"] == "passed" and result["calls"] == 4
    assert "1.5%" not in answer["body"] and "1.6%" in answer["body"] and "覆盖期平均" not in answer["body"]
    assert "2026-07-13" in answer["body"] and answer["delivery"] == "partial"


def test_interruption_cannot_verify_table_scope_even_for_a_full_sum(app):
    for rows, expected in (("8\n8\n12", True), ("8\n8\n\"\"", False)):
        sid = open_session(app)
        upload_source(app, sid, "payments.csv", ("元\n" + rows + "\n").encode())
        args = dict(input="x", group_by=[], aggregations=[dict(name="实收元", column="元", op="SUM")])
        app.transport.steps[:] = [
            lambda _: tool("compute", "run_analysis", mode="method", method="aggregate.groups@1",
                           inputs=[dict(name="x", ref="source:payments:v1")], args=args),
            lambda _: final(handoff("未审正文 [[p1]]", dict(kind="table", ref="p1", label="全部实收"))),
            lambda _: final("{")]
        result = submit_request(app, sid, "每行一笔，单位元，全部实收合计多少？")
        answer = request_answer(app, sid, result["request_id"])
        assert result["calls"] == 3 and result["executions"] == 1
        assert not answer["blocks"] and "未审正文" not in answer["body"]
        assert not answer["products"] and answer["items"][0]["state"] == "missing"
        assert "业务口径和披露范围" in answer["body"]
        # Arithmetic completeness remains independently verifiable.
        packet = last_packet(app.transport.sent, "compute")
        assert (packet["results"][0]["preview"][0][0] == 28) == expected


def test_redundant_table_cannot_supply_a_missing_or_contradictory_ruling():
    prepared = dict(blocks=[dict(id="b1"), dict(id="b2")], broken_blocks=[], standalone=[],
                    items=[dict(id="item1", kind="table", ref="a")], views={"a": dict(status="available")})
    for keep, actions in [
            (["b2", "item1"], []), (["b1", "b2", "item2"], []),
            (["b1", "b2", "item1", "item1"], []),
            (["b1", "b2", "item1"], [dict(id="item1", action="remove", reason="wrong")])]:
        assert parse_verdict(json.dumps(dict(keep=keep, verdicts=actions, missing=[])), prepared) is None


def test_partial_review_keeps_approved_text_and_its_products_only(app, data_dir, config_dir):
    from data_kratos.app import create_app
    sid = open_session(app)
    upload_source(app, sid, "data.csv", b"month,n\n1,8\n1,12\n2,20\n")
    code = """t = data('t')
emit_value('total', int(t['n'].sum()))
emit_table('daily', t)
wrong = pd.DataFrame({'month':[1,2], 'n':[21,19]})
emit_table('monthly', wrong)
emit_chart('fig', 'monthly', 'bar', 'month', 'n')
emit_value('copied', 40)"""
    items = [dict(kind=k, label=label, ref=f"p{i}") for i, (k, label) in enumerate(
        [("value", "合计"), ("table", "明细"), ("table", "月合计"), ("chart", "月图"), ("value", "另一合计")], 1)]
    items[3].update(block="b4", chart_kind="bar")
    draft = "\n\n".join(("已审独立说明" if j < 2 else "未审核说明") + "[[" + i["ref"] + "]]" for j, i in enumerate(items))
    draft += "\n<!--handoff:" + json.dumps(dict(version=2, claim="new", items=[
        *items, {"label": "另一所求", "missing": "未审核说明"}])) + "-->"
    app.transport.steps[:] = [
        lambda _: tool("compute", "run_analysis", mode="python", inputs=[dict(name="t", ref="source:data:v1")], code=code),
        lambda _: final(draft), lambda _: final('{"keep":["b1","b2"],"missing":[]}')]
    result = submit_request(app, sid, "给出合计、明细、月合计和图、另一合计。")
    answer = request_answer(app, sid, result["request_id"])
    assert result["calls"] == 3 and result["executions"] == 1
    assert answer["delivery"] == "partial" and answer["review"]["state"] == "partial"
    assert "未收到审核结论" in answer["body"] and "未审核说明" not in answer["body"]
    assert answer["body"].count("已审独立说明") == 2
    review = read_attempt(app.store, result["attempt_id"])["facts"]["review"]
    assert review["missing_rulings"] == ["b3", "b4", "b5"]
    assert [r.rsplit(":", 1)[1] for r in answer["products"]] == ["total", "daily"]
    assert [i["state"] for i in answer["items"]] == ["delivered"] * 2 + ["missing"] * 4
    assert "另一所求" in answer["body"] and "未审核说明" not in str(answer["items"])
    cold = request_answer(create_app(data_dir, config_dir), sid, result["request_id"])
    for field in ("body", "items", "products", "review", "delivery"):
        assert cold[field] == answer[field]


def test_conflicts_in_two_places_have_one_effect_and_preserve_scoped_comparison():
    issues = {"E1.down1": {"observation": "All periods: one increase [E1]"}}
    v = parse_verdict(json.dumps({
        "conflicts": {"E1.down1": ["b1", "b2"]},
        "keep": ["b2", "b3"], "missing": [],
        "verdicts": [{"id": "b1", "action": "limit", "conflicts": ["E1.down1"],
                      "text": "First three months: mixed [E1]. Yield doubled [E2]."}]}))
    assert v["conflicts"] == {"E1.down1": ["b1", "b2"]}
    prep = dict(views={}, items=[], file_gaps={}, standalone=[], broken_blocks=[], incompatible=issues,
                resolve={"p1": "volume", "p2": "yield"},
                evidence=[dict(number=i, cites=[f"p{i}"], view=dict(ref=r))
                          for i, r in enumerate(("volume", "yield"), 1)],
                blocks=[dict(id="b1", refs=["volume", "yield"], cites=["p1", "p2"], text="Down. First three months: mixed [[p1]]. Yield doubled [[p2]]."),
                        dict(id="b2", refs=[], cites=[], text="Down every month."),
                        dict(id="b3", refs=["volume"], cites=["p1"], text="Last month down.")])
    delivered = apply_verdict(prep, v)
    assert [b["text"] for b in delivered["blocks"]] == [
        "First three months: mixed [[p1]]. Yield doubled [[p2]].", "Last month down."]
    assert [b["id"] for b in delivered["withheld"]] == ["b2"]
    v["verdicts"] = [r for r in v["verdicts"] if r["id"] != "b1"]
    partial = apply_verdict(prep, v)
    assert [b["id"] for b in partial["blocks"]] == ["b3"]
    assert partial["missing_rulings"] == ["b1"]


@pytest.mark.parametrize("invalid", [
    dict(keep=["b1"], verdicts=[dict(id="b1", action="remove", reason="conflicting action")], missing=[]),
    dict(keep=["b1"], verdicts=[dict(id="b2", action="limit", conflicts="E1", text="x")], missing=[]),
    dict(keep=["b1"]), dict(keep="b1", missing=[]),
])
def test_repeated_edges_never_authorize_ambiguous_decisions(invalid):
    assert parse_verdict(json.dumps(invalid)) is None


def test_missing_file_prefix_requires_one_exact_target_across_all_requested_files():
    items = [dict(id=key, kind="file", format=fmt, ref=ref, label="orders")
             for key, fmt, ref in (("a", "json", "p1"), ("b", "json", "p2"), ("c", "csv", "p2"))]
    prepared = dict(items=items, file_gaps={"a": "生成失败"}, evidence=[], blocks=[], broken_blocks=[], standalone=[])
    # b1 未送审，仍占原编号。仅按 JSON 无法区分两份订单，正文中提及 CSV 也不表示 CSV 缺交。
    notes = ["JSON 缺少条件", "缺少 CSV 的字段说明", "CSVX 校验缺失", "CSV 和 JSON 的差异未说明"]
    verdict = parse_verdict(json.dumps({"keep": ["b2", "b3"], "missing": notes}))
    result = apply_verdict(prepared, verdict)
    assert result["file_rulings"] == {"b": None, "c": None}
    assert result["gaps"] == notes
    verdict["missing"] = ["[b2] 未按要求导出", "[b3] missing rows"]
    assert apply_verdict(prepared, verdict)["file_rulings"] == {
        "b": "JSON 未按要求导出", "c": "CSV missing rows"}


def test_unselected_parent_and_exact_chart_link_are_hints_not_verdicts():
    draft = [dict(id=k, text="Identical prose") for k in ("b1", "b2", "b3")]
    tab = dict(id="E1", ref="source-result", kind="table", used_by=[],
               table_facts={"columns": {"metric": {"first_rise": [1, 3, 2, 4]}}})
    child = dict(id="E2", ref="projected", used_by=["b1"], parents=["source-result"])
    plot = dict(id="E3", data_ref="source-result", used_by=["b2"], chart={"y": "metric"})
    unrelated = dict(id="E4", ref="other", used_by=["b3"], table_facts=tab["table_facts"])
    index = _review_index(draft, [tab, child, plot, unrelated])
    assert index["incompatible"]["E1.down1"]["blocks"] == ["b1", "b2"]
    assert index["incompatible"]["E4.down1"]["blocks"] == ["b3"]
    assert "conflicts" not in index


def test_projection_keeps_all_fields_rows_and_order_without_aliasing():
    rows = [dict(a=i, b=None, c="text", d=i / 3) for i in range(14)]
    cols = ["c", "d", "a", "b"]
    full = dict(id="E1", kind="table", columns=cols, rows=rows)
    sparse = dict(full, id="E2", rows=[*rows, {"a": 2}])
    expected = deepcopy([full, sparse])
    _review_projection([full, sparse], [])
    assert full["columns"] == expected[0]["columns"]
    assert [dict(zip(full["columns"], row, strict=True)) for row in full["rows"]] == expected[0]["rows"]
    assert sparse == expected[1]
    assert rows == expected[0]["rows"]


@pytest.mark.parametrize("coverage,remove", [("complete", False), ("all", False), ("all", True)])
def test_actual_week_bounds_and_explicit_chart_survive_caption_correction(app, coverage, remove):
    sid = open_session(app)
    dates = [f"2025-10-{i:02}" for i in range(1, 14)]
    upload_source(app, sid, "series.csv", ("day,n\n" + "".join(f"{d},2\n" for d in dates)).encode())
    calendar = dict(column="day", period="week")
    if coverage == "complete":
        calendar["coverage"] = "complete"
    args = dict(input="t", group_by=["day"], calendar=calendar,
                aggregations=[dict(name="total", op="SUM", column="n")],
                chart=dict(kind="line", x="day", y="total"))
    items = [dict(label="table", ref="p1"), dict(label="plot", ref="p3")]
    draft = "Table [[p1]]\n\nIncorrect caption [[p3]]. Observed weeks.\n<!--handoff:" + json.dumps(
        dict(version=2, claim="new", items=items)) + "-->"

    def audit(request):
        material = json.loads(request["messages"][-1]["content"])
        scope = material["executions"][0]["coverage"]
        assert scope["source_dates"] == [dates[0], dates[-1]]
        table = material["evidence"][0]
        assert table["observed_dates"]["included_dates"] == scope["included_dates"]
        if coverage == "complete":
            assert scope["incomplete_groups_excluded"] == 2
            assert scope["excluded_rows"] == 6 and scope["included_dates"] == [dates[5], dates[-2]]
        else:
            assert scope["late_starts"][0]["observed"] == [dates[0], dates[4]]
        assert [i["kind"] for i in material["items"]] == ["table", "chart"]
        return final(json.dumps(dict(keep=["b1"], missing=[], verdicts=[
            dict(id="b2", action="remove", reason="Wrong caption") if remove else
            dict(id="b2", action="limit", text="Observed weeks.")])))

    app.transport.steps[:] = [lambda _: tool("series", "run_analysis", mode="method", method="aggregate.groups@1",
                              inputs=[{"name": "t", "ref": "source:series:v1"}], args=args), lambda _: final(draft), audit]
    run = submit_request(app, sid, "Show the weekly totals.")
    answer = request_answer(app, sid, run["request_id"])
    assert run["calls"] == 3 and answer["delivery"] == "full"
    assert len(answer["products"]) == 2 and "Incorrect" not in answer["body"]
    assert ("Observed weeks" in answer["body"]) == (not remove)


def test_retained_table_overrides_only_the_named_gap_and_keeps_original_review(app):
    from data_kratos.storage.api import list_model_calls

    sid = open_session(app)
    upload_source(app, sid, "orders.csv", b"orders\n12\n7\n16\n")
    note = "[b1] 表格和总数均未交付"
    app.transport.steps[:] = [
        lambda _: tool("sum", "run_analysis", mode="method", method="aggregate.groups@1",
                       inputs=[dict(name="t", ref="source:orders:v1")],
                       args=dict(input="t", group_by=[], aggregations=[dict(op="SUM", name="total", column="orders")])),
        lambda _: final(handoff("操作说明。[[p1]]", dict(kind="table", ref="p1"))),
        lambda _: verdict("b1", action="remove", missing=[note, "没有运费资料"])]
    run = submit_request(app, sid, "请给出订单总数、表格和运费。")
    answer = request_answer(app, sid, run["request_id"])
    assert answer["delivery"] == "partial" and len(answer["products"]) == 1
    assert "表格 [[p1]]" in answer["body"] and "该段文字已撤下" in answer["body"]
    assert "没有运费资料" in answer["body"] and "均未交付" not in answer["body"]
    assert note in list_model_calls(app.store, sid)[-1]["reply"]["text"]


def test_over_capacity_keeps_actual_rows_witnesses_and_resolves_locations_once():
    evidence = [{"columns": ["long field", "other"], "rows": [
        {"long field": n, "other": None} for n in range(20)]}]
    blocks = ["b1", "b2", "b7", "b10"]
    # Two distinct repeated locations reveal witnesses bound to the wrong group.
    issues = {f"E1.down{i}": {"blocks": blocks if i < 4 else ["b2", "b9"], "claim": str(i)}
              for i in range(7)}
    original = json.dumps({"evidence": evidence, "review_index": {"incompatible": issues}}, separators=(",", ":"))
    messages = [{"role": "user", "content": original}]
    compact = compact_review(messages)
    assert messages[0]["content"] == original
    assert len(compact[0]["content"]) < len(original)
    content = json.loads(compact[0]["content"])
    table, = content["evidence"]
    assert table["columns"] == evidence[0]["columns"]
    assert [dict(zip(table["columns"], row, strict=True)) for row in table["rows"]] == evidence[0]["rows"]
    index = content["review_index"]
    actual = index["incompatible"]
    assert actual.keys() == issues.keys()
    assert len(index["block_sets"]) == 2
    for name, expected in issues.items():
        issue = actual[name]
        assert index["block_sets"][issue["block_set"]] == expected["blocks"], name
        assert issue["claim"] == expected["claim"], name


@pytest.mark.parametrize(("markup", "expected"), [
    ("![Series [[p1]]](Observed values)", "Series Observed values [[p1]]"),
    ("![Series](Observed values) [[p1]]", "Series Observed values [[p1]]"),
    ("![[p1]]", "[[p1]]"),
    ("![Series](p1) [[p1]]", "Series [[p1]]"),
    ("| X | Y |\n|---|---|\n[[p2]]", "X · Y [[p2]]"),
    ("![Series](p3) [[p1]]", None),
    ("![Series](p2) [[p2]]", None),
    ("![Series](https://example.org/) [[p1]]", None),
    ("![Series](note) [[p1]] [[p2]]", None),
    ("| X | Y |\n|---|---|\n| 9 | 1 |\n[[p2]]", None),
    ("An unbound finding. [[p1]]", None),
])
def test_exact_registered_attachment_preserves_all_caption_words_for_review(markup, expected):
    assert _attachment_text(markup, {"p1": "chart", "p2": "table"}) == (expected or markup)


def test_explicit_retention_has_same_meaning_in_either_list():
    reply = {"keep": ["b1"], "verdicts": [{"id": "b2", "action": "keep"}], "missing": []}
    assert parse_verdict(json.dumps(reply))["verdicts"] == [
        {"id": "b2", "action": "keep"}, {"id": "b1", "action": "keep"}]
    assert parse_verdict(json.dumps({**reply, "keep": ["b2"]})) is None
    reply["verdicts"][0]["action"] = "remove"
    assert parse_verdict(json.dumps(reply)) is None

def test_missing_display_correction_keeps_real_result_with_one_review(app):
    sid = open_session(app)
    upload_source(app, sid, "orders.csv", b"orders\n4\n")
    handover = ('\n<!--handoff:{"version":2,"claim":"new","items":[{"label":"合计","ref":"p1"}]}-->')
    body = "合计为 4。[[p1]]"
    def repair(request):
        assert "未绑定" in str(request["messages"]) and not request.get("tools")
        return final(body + handover)
    app.transport.steps[:] = [
        lambda _: tool("sum", "run_analysis", mode="method", method="aggregate.groups@1",
                       inputs=[dict(name="t", ref="source:orders:v1")],
                       args=dict(input="t", group_by=[], aggregations=[dict(name="total", column="orders", op="SUM")])),
        lambda _: final(body + "\n\n![合计](chart)" + handover), repair,
        lambda _: final('{"verdicts":[{"id":"b1","action":"keep"}],"missing":[]}')]
    result = submit_request(app, sid, "仅求合计")
    assert result["calls"] == 4 and result["executions"] == 1 and result["review"] == "passed"
    assert request_answer(app, sid, result["request_id"])["body"] == body
