"""A malformed explanation must never turn into approval or a new observation."""
import json

import pytest

from data_kratos.publication.api import apply_verdict, parse_verdict


def candidate():
    return dict(views={}, items=[], file_gaps={}, standalone=[], broken_blocks=[], evidence=[], resolve={},
                incompatible={"E1.zero1": {"observation": "不相关的零值观察"}},
                blocks=[dict(id="b1", refs=[], cites=[], text="合计 45 元"),
                        dict(id="b2", refs=[], cites=[], text="单笔 900 元")])


def test_only_exact_review_index_echo_is_redundant():
    from data_kratos.publication.api import compact_review

    prep = candidate()
    ids = ["b1", "b2"]
    locations = ["b1", "b2"] * 8
    index = dict(expected=ids, targets={"b1": ["E1", 1, "x"]},
                 incompatible={str(i): dict(blocks=locations) for i in range(3)})
    prep["review_index"] = index

    def parse(echo):
        return parse_verdict(json.dumps(dict(keep=["b1"], review_index=echo, missing=[])), prep)

    canonical = parse_verdict(json.dumps(dict(keep=["b1"], missing=[])), prep)
    assert parse(dict(expected=ids)) == parse(dict(reversed(list(index.items())))) == canonical
    assert apply_verdict(prep, canonical)["missing_rulings"] == ["b2"]
    for changed in (dict(expected=ids[::-1]), dict(index, targets={"b1": ["E1", True, "x"]}),
                    dict(index, note="另有风险"), dict(index, incompatible={})):
        assert parse(changed) is None
    messages = [dict(content=json.dumps(dict(review_index=index)))]
    packed = compact_review(messages, prep)
    actual = json.loads(packed[0]["content"])["review_index"]
    assert "block_sets" in actual and parse(actual) == canonical
    assert parse(index) is None
    prep["evidence"] = [dict(number=1, view=dict(ref="parent"))]
    for veto in (dict(reject_evidence=["E1"]), dict(conflicts=dict(reject_evidence=["E1"]))):
        prep["review_exclusions"] = set()
        wrong = dict(keep=ids, review_index=dict(expected=ids[::-1]), missing=[], **veto)
        assert parse_verdict(json.dumps(wrong), prep) is None
        assert prep["review_exclusions"] == {"parent"}


def test_single_missing_open_brace_preserves_explicit_edits_and_requires_full_coverage():
    prep = candidate()
    prep["blocks"][0]["text"] = "总计未知。已知小计 45 元"
    raw = ('{"verdicts":[{"id":"b1","action":"limit","text":"已知小计 45 元","reason":"仅有效记录"},'
           '"id":"b2","action":"remove","reason":"单位错误"}],"missing":["明细未交付"]}')
    assert parse_verdict(raw) is None
    verdict = parse_verdict(raw, prep)
    assert verdict["missing"] == ["明细未交付"]
    assert [b["text"] for b in apply_verdict(prep, verdict)["blocks"]] == ["已知小计 45 元"]
    for invalid in (raw.replace("b2", "b1"), raw.replace("b2", "b3"), raw[:-1], raw + "{}",
                    raw.replace('"action":"remove"', '"action":"remove","action":"keep"'),
                    raw.replace('"action":"remove",', ''), raw.replace('{"id":"b1"', '"id":"b1"')):
        assert parse_verdict(invalid, prep) is None


@pytest.mark.parametrize("annotation", [True, False])
def test_bad_review_field_only_withholds_its_text_target(annotation):
    verdict = dict(verdicts=[{"id": "b1", "action": "keep"},
                             {"id": "b2", "action": "limit" if annotation else "keep", "text": "单笔 9 元"}],
                   missing=[])
    if annotation:
        verdict["conflicts"] = {"E1.zero1": ["b2"], "note": "单位错误"}
    prep = candidate()
    decision = parse_verdict(json.dumps(verdict), prep)
    result = apply_verdict(prep, decision)
    assert [b["text"] for b in result["blocks"]] == ["合计 45 元"]
    assert [w["id"] for w in result["withheld"]] == ["b2"]
    verdict["verdicts"].pop(0)
    assert apply_verdict(prep, parse_verdict(json.dumps(verdict), prep)) is None
    verdict["verdicts"].append({"id": "b2", "action": "keep"})
    assert parse_verdict(json.dumps(verdict), prep) is None


def test_linked_excerpt_without_repeated_reason_preserves_independent_approval():
    prep = candidate()
    prep["blocks"][1]["text"] = "实付金额未知。总计必然更高。"
    prep["blocks"].append(dict(id="b3", refs=[], cites=[], text="全部实付更高。"))
    reply = dict(keep=["b1", "b3"], verdicts=[
        dict(id="b2", action="limit", text="实付金额未知。", also_affects=["b3"])], missing=[])
    for selection in ("实付金额未知。", "审核另写的说法。"):
        reply["verdicts"][0]["text"] = selection
        result = apply_verdict(prep, parse_verdict(json.dumps(reply), prep))
        assert [b["text"] for b in result["blocks"]] == (
            ["合计 45 元", "实付金额未知。"] if selection == "实付金额未知。" else ["合计 45 元"])
        assert "b3" in {item["id"] for item in result["withheld"]}


def test_empty_conflict_list_preserves_gaps_and_explicit_independent_decisions():
    prep = candidate()
    reply = dict(verdicts=[dict(id="b1", action="keep"), dict(id="b2", action="remove", reason="单位不明")],
                 conflicts=[], missing=["缺少渠道和访问量"])
    parsed = parse_verdict(json.dumps(reply), prep)
    assert parsed == {**reply, "conflicts": {}}
    assert [b["id"] for b in apply_verdict(prep, parsed)["blocks"]] == ["b1"]
    reply["verdicts"].pop()
    partial = apply_verdict(prep, parse_verdict(json.dumps(reply), prep))
    assert [b["text"] for b in partial["blocks"]] == ["合计 45 元"]
    assert partial["missing_rulings"] == ["b2"] and "缺少渠道和访问量" in partial["gaps"]
    reply["verdicts"] *= 2
    duplicate = parse_verdict(json.dumps(reply), prep)
    assert duplicate["verdicts"] == [reply["verdicts"][0]]
    assert apply_verdict(prep, duplicate) == partial


@pytest.mark.parametrize("bad", [["E1.zero1"], [{"E1.zero1": ["b2"]}], {"note":"注"}, {"note":123,"E1.zero1":["b2"]},
                                 {"note":"注","unknown":["b1"]}, {"note":"注","E1.zero1":["b3"]}])
def test_annotation_cannot_create_an_edge_or_target_a_file(bad):
    assert parse_verdict(json.dumps(dict(keep=["b1","b2"], missing=[], conflicts=bad)), candidate()) is None


def test_reason_without_replacement_withholds_only_an_explicit_text_block():
    prep = candidate()
    reply = dict(keep=["b1"], verdicts=[dict(id="b2", action="limit", reason="原文自相矛盾")], missing=[])
    assert parse_verdict(json.dumps(reply)) is None
    verdict = parse_verdict(json.dumps(reply), prep)
    assert verdict["verdicts"][0]["action"] == "remove"
    assert [b["id"] for b in apply_verdict(prep, verdict)["blocks"]] == ["b1"]
    reply["verdicts"][0]["id"] = "b3"
    assert parse_verdict(json.dumps(reply), prep) is None
    reply["verdicts"][0].update(id="b2", reason="")
    assert parse_verdict(json.dumps(reply), prep) is None

def test_handoff_never_drops_unscoped_missing_entries():
    from data_kratos.publication.api import parse_candidate

    message = dict(version=2, claim="new", items=[dict(label="表", ref="p1")])
    for gap in (["另需交付工作簿"], None, {}, ""):
        raw = "<!--handoff:" + json.dumps({**message, "missing": gap}) + "-->"
        assert parse_candidate(raw)["handoff_error"]

@pytest.mark.parametrize("omit_last", [True, False])
def test_separate_check_after_ten_paragraphs_requires_its_own_decision(app, omit_last):
    from conftest import verdict
    from data_kratos.runtime.api import open_session, submit_request, upload_source
    from test_v04_investigation import check, draft, total

    sid = open_session(app)
    source = upload_source(app, sid, "orders.csv", b"orders\n5\n")

    def audit(body):
        data = json.loads(body["messages"][-1]["content"])
        index = data["review_index"]
        assert index["expected"] == list(index["block_starts"]) == [f"b{i}" for i in range(1, 12)]
        assert index["block_starts"]["b11"].startswith("**H1")
        assert "最后一项 b11" in body["messages"][0]["content"]
        return verdict(*(index["expected"][:-1] if omit_last else index["expected"]))

    text = "\n\n".join([f"所核第{i}段。" for i in range(1, 10)]+["合计五单。[[p1]]"])
    app.transport.steps[:] = [lambda _: total(source["ref"], "calc"),
                              lambda _: draft(text, [check(support=["p1"])]), audit]
    result = submit_request(app, sid, "核对各店订单")
    assert result["calls"] == 3
    from data_kratos.read.api import request_answer
    answer = request_answer(app, sid, result["request_id"])
    assert "合计五单" in answer["body"]
    assert result["review"] == ("partial" if omit_last else "passed")
    assert ("未收到审核结论" in answer["body"]) == omit_last
    assert bool(answer.get("investigations")) == (not omit_last)
    if omit_last:
        assert answer["delivery"] == "partial"

def test_exact_review_echo_is_one_gap_and_never_hides_another_item():
    from data_kratos.publication.api import _merge_missing_note
    item = dict(id="item3", label="订单级定位", missing="没有明细")
    notes = ["[item3] 没有明细", "[item4] 没有明细", "[item3] 另有期间差异"]
    assert _merge_missing_note(notes, item, [item]) == [*notes[1:], "订单级定位 · 没有明细"]
    assert _merge_missing_note(["订单级定位[item3]：无订单号"], item, [item]) == ["订单级定位 · 没有明细；无订单号"]

@pytest.mark.parametrize("local", [
    [], [dict(id="b2", action="limit", cell="E1", text="单笔 900 元")],
    [dict(id="b2", action="remove", reason="冲突"), dict(id="b2", action="keep")],
])
def test_an_unreviewed_table_cannot_authorize_its_child_but_a_shared_source_is_not_a_veto(local):
    prep = candidate()
    prep["blocks"][1].update(refs=["parent"], cites=["p1"])
    prep["blocks"].append(dict(id="b3", text="派生图 [[p2]]", refs=["chart"], cites=["p2"]))
    prep["items"] = [dict(id="i1", kind="table", ref="parent", block="b2")]
    prep["views"] = {"parent": dict(status="available", parents=[]), "chart": dict(status="available", parents=["parent"])}
    reply = parse_verdict(json.dumps(dict(keep=["b1", "b3"], verdicts=local, missing=[])), prep)
    partial = apply_verdict(prep, reply)
    assert [b["id"] for b in partial["blocks"]] == ["b1"]
    assert set(partial["rejected_refs"]) == {"parent", "chart"}
    prep["items"][0].pop("block")
    assert [b["id"] for b in apply_verdict(prep, reply)["blocks"]] == ["b1"]
    prep["blocks"][0].update(refs=["parent"], cites=["p1"])
    assert [b["id"] for b in apply_verdict(prep, reply)["blocks"]] == ["b1", "b3"]


def test_result_withdrawal_reaches_its_child_and_linked_prose_only():
    prep = candidate()
    prep["blocks"].append(dict(id="b3", text="派生图 [[p2]]", refs=["chart"], cites=["p2"]))
    prep["standalone"] = [dict(id="table", ref="parent", kind="table")]
    prep["items"] = prep["standalone"]
    prep["views"] = {"parent": dict(status="available", parents=[]),
                     "chart": dict(status="available", parents=["parent"])}
    drop = dict(id="b4", action="remove", reason="父表不可用", also_affects=["b1"])
    raw = dict(keep=["b1", "b2", "b3"], verdicts=[drop], missing=[])
    out = apply_verdict(prep, parse_verdict(json.dumps(raw), prep))
    assert [b["id"] for b in out["blocks"]] == ["b2"]
    assert set(out["rejected_refs"]) == {"parent", "chart"}
    assert {b["id"] for b in out["withheld"]} == {"b1", "b3"}
    drop["also_affects"] = ["b99"]
    assert parse_verdict(json.dumps(raw), prep) is None


def test_veto_reaches_unselected_intermediate_and_chart_without_promoting_reads():
    prep = candidate()
    prep["blocks"][0].update(refs=["result:plot:c"], cites=["p2"])
    prep["views"] = {"result:plot:c": dict(meta={"data_ref": "result:t:table"}, parents=["result:t:table"])}
    prep["evidence"] = [dict(number=i, cites=[], view=dict(ref=ref, parents=parents, meta=meta))
        for i, (ref, parents, meta) in enumerate([
            ("result:s:input", [], {}),
            ("result:m:filtered", ["result:s:input"], {}),
            ("result:t:table", ["result:m:filtered"], {}),
            ("result:p:read", ["result:s:input"], {"execution_basis": {"read_before_emit": ["result:s:input"]}}),
            ("result:p:unused", ["result:s:input"], {"execution_basis": {"read_before_emit": []}}),
            ("result:legacy:derived", ["result:s:input"], {}),
        ], 1)]
    ruling = dict(verdicts=[dict(id="b1", action="keep"), dict(id="b2", action="keep")],
                  reject_evidence=["E1"], missing=[])
    result = apply_verdict(prep, ruling)
    assert set(result["rejected_refs"]) == {"result:s:input", "result:m:filtered", "result:t:table",
                                            "result:legacy:derived", "result:plot:c"}
    assert [b["id"] for b in result["blocks"]] == ["b2"]


def test_complete_missing_note_and_null_cell_preserve_only_explicit_decisions():
    prep = candidate()
    prep["blocks"][1]["text"] = "单笔 900 元。原因不详。"
    raw = dict(keep=["b1"], verdicts=[dict(id="b2", action="limit", cell=None, text="原因不详。")],
               missing=[dict(item="下期", reason="尚未观察")])
    canonical = dict(keep=["b1"], verdicts=[dict(id="b2", action="limit", text="原因不详。")],
                     missing=["下期 尚未观察"])
    verdict = parse_verdict(json.dumps(raw), prep)
    assert verdict == parse_verdict(json.dumps(canonical), prep)
    out = apply_verdict(prep, verdict)
    assert [b["text"] for b in out["blocks"]] == ["合计 45 元", "原因不详。"]
    assert "下期 尚未观察" in out["gaps"]
    for bad in ({"item": "下期"}, {"item": " ", "reason": "a"}, {"item": "x", "reason": 3},
                {"item": "x", "reason": "a", "target": "b1"}, {"item": "x", "reason": "[b2] 拒绝"}):
        assert parse_verdict(json.dumps(dict(raw, missing=[bad])), prep) is None
    for edit in (dict(text=""), dict(other=True), dict(action="keep")):
        item = {**raw["verdicts"][0], **edit}
        assert parse_verdict(json.dumps(dict(raw, verdicts=[item])), prep) is None
    invalid = dict(raw["verdicts"][0], cell=False)
    scoped = apply_verdict(prep, parse_verdict(json.dumps(dict(raw, verdicts=[invalid])), prep))
    assert [b["text"] for b in scoped["blocks"]] == ["合计 45 元"]
    assert scoped["missing_rulings"] == ["b2"] and "下期 尚未观察" in scoped["gaps"]
    raw["verdicts"][0]["text"] = "任意新增内容"
    out = apply_verdict(prep, parse_verdict(json.dumps(raw), prep))
    assert [b["id"] for b in out["blocks"]] == ["b1"]


@pytest.mark.parametrize("original,selection,expected", [
    ("待核说法。[[p1]]", "待核说法。[E1]", "[[p1]]"),
    ("待核说法。[[p1]]", "待核说法。", "[[p1]]"),
    ("待核说法。独立观察 [[p1]]。", "独立观察 [E1]。", "独立观察 [[p1]]。"),
])
def test_linked_limit_requires_less_prose_but_keeps_the_attachment(original, selection, expected):
    prep = candidate()
    prep["blocks"][0].update(text=original, refs=["data"], cites=["p1"])
    prep["resolve"] = {"p1": "data"}
    prep["views"] = {"data": dict(kind="table", parents=[])}
    prep["items"] = [dict(id="table", kind="table", ref="data", block="b1")]
    prep["evidence"] = [dict(number=1, cites=["p1"], view=dict(ref="data"))]
    reply = dict(verdicts=[dict(id="b1", action="limit", text=selection),
                           dict(id="b2", action="remove", reason="理由不成立", also_affects=["b1"])], missing=[])
    result = apply_verdict(prep, parse_verdict(json.dumps(reply), prep))
    [kept] = result["blocks"]
    assert kept["text"] == expected and kept["refs"] == ["data"]
    assert {b["id"] for b in result["withheld"]} == ({"b1", "b2"} if expected == "[[p1]]" else {"b2"})
    assert not result["gaps"]


def test_local_conflict_follows_only_explicit_links_even_in_reverse_order():
    prep = candidate()
    prep["blocks"].extend(dict(id=f"b{i}", refs=[], cites=[], text=f"说明{i}") for i in (3, 4))
    chain = [dict(id="b3", action="remove", reason="另有关联", also_affects=["b4"]),
             dict(id="b2", action="remove", reason="明确关联", also_affects=["b3"])]
    raw = dict(keep=["b1", "b2", "b4"], verdicts=chain, missing=[])
    parsed = parse_verdict(json.dumps(raw), prep)
    partial = apply_verdict(prep, parsed)
    assert [b["id"] for b in partial["blocks"]] == ["b1"]
    assert partial["missing_rulings"] == ["b2", "b3", "b4"]
    assert parse_verdict(json.dumps(dict(raw, note="另有风险")), prep) is None
    assert parse_verdict(json.dumps(dict(raw, keep=["b2", "b4"])), prep) is None
    chain[1]["also_affects"] = ["b99"]
    assert parse_verdict(json.dumps(raw), prep) is None
