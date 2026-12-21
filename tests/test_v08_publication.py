"""Regression witnesses for the author-to-review boundary."""
import json

import pytest

from conftest import final, handoff, tool, verdict
from data_kratos.publication.api import align_handoff, parse_candidate
from data_kratos.evidence.read_api import read_members
from data_kratos.read.api import request_answer, report_detail, report_export, result_file
from data_kratos.runtime.api import open_session, save_report, submit_request, upload_source
from test_v04_investigation import check
from test_v04_reports import command


def test_extra_scoped_metadata_requires_a_unique_equal_owner():
    link = "ans_abc#H1"
    record = check(prior=link, support=["p1"])
    packet = dict(version=2, claim="new", items=[dict(label="结果", ref="p1")], checks=[record])

    def parse(**fields):
        return parse_candidate("说明 [[p1]]\n<!--handoff:" + json.dumps({**packet, **fields}) + "-->")

    original = parse()
    assert original["items"] and original["investigations"][0]["prior"] == link
    assert parse(prior=link) == parse(metric=record["metric"]) == original
    for invalid in [parse(prior="ans_other#H1"), parse(checks=[], prior=link),
                    parse(checks=[record, record], prior=link), parse(extra=link), parse(missing=["结果"])]:
        assert invalid["handoff_error"] and not invalid["items"]
        assert invalid["extra_fields"][0] in align_handoff(invalid)[1]


@pytest.mark.parametrize("sep", [" 与 ", "\n"])
def test_multiple_tables_one_review_one_paragraph_preserve_selected_columns(app, sep):
    sid = open_session(app)
    src = upload_source(app, sid, "work.csv", b"planned,used\n80,30\n")

    def audit(body):
        [part] = json.loads(body["messages"][-1]["content"])["candidate"]
        assert [x["columns"] for x in part["table_columns"]] == [["planned"], ["left"]]
        assert "比较" in part["text"] and "table]]" not in part["text"]
        return verdict(part["id"])

    app.transport.steps[:] = [
        lambda _: tool("work", "run_analysis", mode="method", method="derive.columns@1",
                       inputs=[dict(name="t", ref=src["ref"])], args=dict(input="t", formulas=[
                           dict(name="left", op="difference", left="planned", right="used")])),
        lambda _: final(handoff('比较 [[p1:table]] ["planned"]' + sep + '[[p1:table]] ["left"]',
                                dict(kind="text", block="b1"))), audit]
    run = submit_request(app, sid, "比较计划和余额，只显示这两列")
    answer = request_answer(app, sid, run["request_id"])
    assert answer["delivery"] == "full" and not answer["products"]
    rid = save_report(app, command(app, sid, run["answer_id"]))["report_id"]
    for text in [answer["body"], report_export(app, rid, "md")["data"].decode()]:
        assert text.count("| 80 |") == text.count("| 50 |") == 1
        assert "| 30 |" not in text and text.count("比较") >= 1


def test_compact_file_format_does_not_imply_delivery_or_change_review():
    def parse(**item):
        return parse_candidate('<!--handoff:' + json.dumps(dict(version=2, claim="none", items=[
            dict(label="清洗副本", **item)])) + '-->')

    assert parse(format="csv", ref="p1") == parse(kind="file", format="csv", ref="p1")
    assert parse(format="csv")["items"][0]["missing"]
    assert parse(format="pdf", ref="p1")["handoff_error"]
    assert parse(kind="text", format="csv", ref="p1")["handoff_error"]


def _display_pair(app, text, *, action="keep", deliver=False):
    sid = open_session(app)
    inputs = [dict(name=name, ref=upload_source(app, sid, name+".csv", raw)["ref"])
              for name, raw in [("one", b"public,internal\n1,777\n"), ("two", b"public,internal\n2,888\n")]]
    items = [dict(kind="text", label="展示")]
    if deliver:
        items.append(dict(label="完整第一表", ref="p1"))
    draft = text + "\n<!--handoff:" + json.dumps(dict(version=2, claim="new", items=items)) + "-->"
    reviews = []

    def review(body):
        packet = json.loads(body["messages"][-1]["content"])
        reviews.append(packet)
        return verdict(*(part["id"] for part in packet["candidate"]), action=action)

    app.transport.steps[:] = [
        lambda _: tool("both", "run_analysis", mode="python", inputs=inputs,
                       code="emit_table('first', data('one'))\nemit_table('second', data('two'))"),
        lambda _: final(draft), review]
    run = submit_request(app, sid, "按所选列展示" + ("，另交完整第一表" if deliver else ""))
    assert run["executions"] == 1 and len(reviews) <= 1
    return sid, request_answer(app, sid, run["request_id"]), reviews


@pytest.mark.parametrize("text,second,columns,values", [
    ('[[p1:table]]\n["public"]\n[[p2:table]]\n["public"]', "p2", ["public"], [1, 2]),
    ('[[p1:table]] ["public"] 与 [[p2:table]]\n  ["internal"]', "p2", ["internal"], [1, 888]),
    ('[[p1:table]]\n["public"] [[p1:table]] ["internal"]', "p1", ["internal"], [1, 777]),
    ('[[p1:table]]\n["public"]\n[[p2:table]]', "p2", ["public", "internal"], [1, 2, 888]),
    ('[[p1:table]]  \r\n  ["public"]\r\n[[p2:table]] ["public"]', "p2", ["public"], [1, 2]),
    ('[[p1:table]]\u3000["public"]\n[[p2:table]]\n\u3000["public"]', "p2", ["public"], [1, 2]),
])
def test_selections_belong_to_their_own_markers(app, text, second, columns, values):
    sid, answer, (review,) = _display_pair(app, text)
    part, = review["candidate"]
    ids = {v["ref"]: v["id"] for v in review["evidence"] if v.get("ref")}
    assert part["id"] == "b1" and '["' not in part["text"]
    assert part["table_columns"] == [
        dict(evidence=ids[answer["citations"][k]], columns=cols)
        for k, cols in [("p1", ["public"]), (second, columns)]]
    assert answer["delivery"] == "full" and not answer["products"]
    assert [block["table_display"]["cite"] for block in answer["blocks"]] == ["p1", second]
    assert read_members(app.store, sid, answer["citations"]["p1"])["rows"] == [[1, 777]]
    rid = save_report(app, command(app, sid, answer["answer_id"]))["report_id"]
    saved = report_detail(app, rid)["content"]["blocks"]
    assert [v for b in saved for v in b["table_display"]["excerpt"]["rows"][0]] == values
    for body in [answer["body"], "\n".join(b["text"] for b in saved),
                 report_export(app, rid, "md")["data"].decode()]:
        assert '["public"]' not in body and "| 1 |" in body
        assert ("| internal |" in body) == ("internal" in columns)
        for v in [2, 777, 888]:
            assert (f"| {v} |" in body) == (v in values)
    html = report_export(app, rid, "html")["data"].decode()
    assert (">internal<" in html) == ("internal" in columns)
    for v in [777, 888]:
        assert (f">{v}<" in html) == (v in values)


@pytest.mark.parametrize("bad", ['["missing"]', '["public","public"]', '[]', '["public"', '[["public"]]',
                                 '["public"] ["internal"]'])
def test_bad_selection_cannot_expand_to_full_table(app, bad):
    _, answer, _ = _display_pair(app, '[[p1:table]]\n["public"]\n[[p2:table]]\n' + bad)
    assert answer["delivery"] != "full" and not answer["products"]
    assert "777" not in answer["body"] and "888" not in answer["body"]


def test_bare_table_before_another_marker_does_not_borrow_its_selection(app):
    _, answer, (review,) = _display_pair(app, '[[p1:table]]\n[[p2:table]]\n["public"]')
    part, = review["candidate"]
    assert [item["columns"] for item in part["table_columns"]] == [["public", "internal"], ["public"]]
    assert answer["delivery"] == "full" and "| 777 |" in answer["body"] and "| 888 |" not in answer["body"]


def test_withdrawn_paragraph_does_not_leave_a_second_display(app):
    _, answer, (review,) = _display_pair(app, '[[p1:table]]\n["public"]\n[[p2:table]]\n["public"]', action="remove")
    assert len(review["candidate"]) == 1 and not answer["blocks"] and not answer["products"]
    assert answer["delivery"] != "full"


def test_separate_table_download_keeps_the_registered_columns(app):
    sid, answer, _ = _display_pair(app, '展示 [[p1:table]]\n["public"]\n[[p2:table]]\n["public"]', deliver=True)
    assert "internal" not in answer["body"]
    ref = answer["citations"]["p1"]
    data = result_file(app, sid, ref, "csv", answer["answer_id"])["data"]
    assert data.decode("utf-8-sig").splitlines() == ["public,internal", "1,777"]


def test_author_default_is_consistent_with_method():
    from data_kratos.context.api import system_prompt

    prompt = system_prompt()
    assert "默认 Shapley" in prompt and "未选定不分配" not in prompt

