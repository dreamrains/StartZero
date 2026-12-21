import json

import pandas as pd

from data_kratos.analysis import _aggregate, _explore, _source_methods, _worker
from data_kratos.publication import api as publication
from data_kratos.runtime.api import open_session, submit_request, upload_source
from data_kratos.read.api import request_answer
from conftest import final, handoff, last_packet, tool, verdict
import pytest


def test_row_count_and_single_sort_key_are_normalized_before_execution():
    frames = {"t": pd.DataFrame({"x": [1, 3, None]})}
    size = dict(op="SIZE", name="rows")
    args = _aggregate.validate(dict(input="t", group_by=[], aggregations=[dict(size, column=None)]), frames)
    assert args["aggregations"] == [size]
    assert _aggregate.aggregate(args, frames["t"], {"ref": "s"})[0].values.tolist() == [[3]]
    sort = dict(input="t", n=2, order_by=[dict(column="x", direction="desc")])
    assert _explore.validate_top(sort, frames) == _explore.validate_top(
        dict(input="t", n=2, sort_by="x", direction="desc"), frames)


def test_period_end_membership_gaps_duplicates_and_paired_sums():
    df = pd.DataFrame({"d": ["2024/03/03", "2024/02/29", "2024/02/25", "2024/02/27", "2024/02/27"],
                       "x": [6, 1, 99, 3, 8], "n": [0, 2, 0, 3, None]})
    args = dict(input="t", group_by=["d"], calendar=dict(column="d", period="month", last_days=3),
                aggregations=[dict(name="avg", op="MEAN", column="x"),
                              dict(name="rate", op="RATIO_OF_SUMS", column="x", denominator="n")])
    t, stats, effects = _aggregate.aggregate(_aggregate.validate(args, {"t": df}), df, {"ref": "source:x:v1"})
    assert t.values.tolist() == [["2024-02-27", "2024-02-29", 3, 2, 3, 4, None],
                                 ["2024-03-29", "2024-03-31", 3, 0, 0, None, None]]
    assert stats["excluded_rows"] == 2 and effects["outside_window"] == [1, 3]
    assert effects["groups"][0]["input_rows"] == [2, 4, 5]
    ratio = effects["groups"][0]["aggregations"]["rate"]
    assert (ratio["valid"], ratio["known_ratio"], ratio["full_denominator_sum"]) == (2, .8, None)
    standard = df.assign(d=df["d"].str.replace("/", "-"))
    assert _aggregate.aggregate(args, standard, {"ref": "source:x:v1"})[2] == effects
    args["calendar"] = {"column": "d", "period": "day"}
    t, _, _ = _aggregate.aggregate(args, df, {"ref": "source:x:v1"})
    assert t.iloc[-1]["rate"] is None


def test_imported_and_preloaded_datetimes_use_the_same_parser(tmp_path):
    (tmp_path / "task.json").write_text(json.dumps({"inputs": {}, "code": """
print(datetime.strptime('2024-02-29','%Y-%m-%d').day)
import datetime
print(datetime.datetime.strptime('2024-02-29','%Y-%m-%d').day)
from datetime import datetime
print(datetime.strptime('2024-02-29','%Y-%m-%d').day)
"""}), encoding="utf8")
    result = _worker.run(_worker.Task(tmp_path))
    assert result["ok"] and result["stdout"].splitlines() == ["29"] * 3, result["error"]


def test_python_selection_samples_are_execution_observations_not_column_proof(app):
    session = open_session(app)
    upload_source(app, session, "points.csv", b"x,n\n1,2\n1,3\n2,4\n")
    code = "df = data('t')\nsub = df[df['x']==1]\nemit_table('sample', sub, scope='custom')"
    sample = {"line": 2, "before": 3, "selected": 2}

    def author(_):
        packet = last_packet(app.transport.sent, "select")
        assert packet["selections"] == [sample]
        return final(handoff("Two records [[p1]]", {"kind": "table", "ref": "p1"}))

    def audit(request):
        material = json.loads(request["messages"][-1]["content"])
        assert material["review_index"]["selections"] == [
            {"same_execution": ["E1"], "samples": [{**sample, "expression": code.splitlines()[1]}]}]
        assert "metric_basis" not in material["evidence"][0]
        assert "coverage" not in material["executions"][0]
        assert code.splitlines()[2] not in request["messages"][-1]["content"]
        return verdict("b1")

    app.transport.steps[:] = [lambda _: tool("select", "run_analysis", mode="python",
                              inputs=[{"name": "t", "ref": "source:points:v1"}], code=code), author, audit]
    run = submit_request(app, session, "Filter rows where x is 1")
    assert request_answer(app, session, run["request_id"])["delivery"] == "full"


def test_shared_observation_and_multiline_items_keep_independent_scope():
    body = "[[p1:trend2]]\n\n- separate X\n- separate Y\n\n[[p1:trend2]] [[p2]]\n\nother period [[p1]]"
    candidate = publication.parse_candidate(handoff(body, {"kind": "chart", "ref": "p2"}))
    draft, feedback = publication.align_handoff(candidate)
    assert not feedback and draft["items"][0]["block"] == "b1"
    assert draft["body"].split("\n\n") == ["[[p1:trend2]] [[p2]]", "- separate X", "- separate Y", "other period [[p1]]"]
    assert publication.align_handoff(draft)[0] == draft


def test_complete_replacement_needs_no_duplicate_explanation_but_cannot_clear_other_items():
    item = dict(id="b1", action="limit", text="Only two days were observed.")
    def read(**changes):
        return publication.parse_verdict(json.dumps({"verdicts": [{**item, **changes}], "missing": []}))
    assert read()["verdicts"] == [item]
    assert read(action="keep") is None and read(action="remove") is None
    assert read(text=" ") is None and read(reason=1) is None
    drafted = {"evidence": [], "views": {}, "blocks": [dict(id="b1", text="All month", cites=[], refs=[])],
               "items": [], "standalone": [], "broken_blocks": [], "file_gaps": {}, "resolve": {}}
    assert not publication.apply_verdict(drafted, read())["blocks"], "审核不能另写正文"
    drafted["blocks"][0]["text"] = "All month. Only two days were observed."
    assert publication.apply_verdict(drafted, read())["blocks"][0]["text"] == item["text"]
    drafted["blocks"].append(dict(id="b2", text="Unrelated", cites=[], refs=[]))
    partial = publication.apply_verdict(drafted, read())
    assert [b["text"] for b in partial["blocks"]] == [item["text"]]
    assert partial["missing_rulings"] == ["b2"]
    linked = publication.apply_verdict(drafted, read(also_affects=["b2"]))
    assert [b["text"] for b in linked["blocks"]] == [item["text"]]
    assert linked["missing_rulings"] == ["b2"]


def test_unbound_compact_item_cannot_discard_real_chart_or_create_fake_coverage():
    items = [dict(label="findings", kind="summary"),
             dict(label="plot", kind="chart", required=False, ref="p2")]
    text = "Data [[p2]]\n<!--handoff:" + json.dumps(dict(version=2, claim="new", items=items)) + "-->"
    draft, feedback = publication.align_handoff(publication.parse_candidate(text))
    missing, bound = draft["items"]
    assert not feedback and not draft.get("handoff_error")
    assert missing["missing"] and missing["required"] and "ref" not in missing
    assert bound["block"] == "b1" and bound["ref"] == "p2" and not bound["required"]


def test_calendar_grouping_through_delivery_one_finding_and_chart(app):
    session = open_session(app)
    upload_source(app, session, "days.csv", b"date,x,n\n2026/03/01,5,1\n2026/03/02,3,2\n2026/03/05,1,3\n")
    args = dict(input="t", group_by=["date"], calendar=dict(column="date", period="week", last_days=4),
                aggregations=[dict(name="ratio", op="RATIO_OF_SUMS", column="x", denominator="n")],
                chart=dict(kind="line", x="date", y="ratio"))
    def author(_):
        result = last_packet(app.transport.sent, "period")["results"]
        table, chart = result[0], result[-1]
        assert table["preview"] == [["2026-02-26", "2026-03-01", 4, 1, 1, 5],
                                    ["2026-03-05", "2026-03-08", 4, 1, 1, 1/3]]
        assert table["metric_basis"]["calendar"]["period"] == "week"
        assert chart["kind"] == "chart"
        items = [{"kind": "chart", "label": "weekly", "ref": chart["product_ref"], "required": True}]
        return final("Trend [[p3]]\n\n![weekly [[p3]]]\n<!--handoff:" +
                     json.dumps(dict(version=2, claim="new", items=items)) + "-->")

    def audit(request):
        material = json.loads(request["messages"][-1]["content"])
        assert material["items"][0]["block"] == "b2"
        assert material["executions"][0]["coverage"]["excluded_rows"] == 1
        assert material["review_index"]["charts"][1]["first_fall"][1::2] == [5, 1/3]
        return final(json.dumps({"verdicts": [dict(id="b1", action="keep", reason="valid"),
                                              dict(id="b2", action="remove", reason="redundant")], "missing": []}))

    app.transport.steps[:] = [lambda _: tool("period", "run_analysis", mode="method", method="aggregate.groups@1",
                              inputs=[{"name": "t", "ref": "source:days:v1"}], args=args), author, audit]
    run = submit_request(app, session, "Compare the last four days of each week.")
    answer = request_answer(app, session, run["request_id"])
    assert run["calls"] == 3 and answer["items"][0]["block"] == "b1"
    assert answer["items"][0]["chart_kind"] == "line"


def test_selected_unplaced_chart_is_reviewed_once_but_unselected_charts_stay_private(app):
    _counts_chart(app, False)


def test_chart_with_separately_requested_data(app):
    _counts_chart(app, True)


def _counts_chart(app, include_table):
    from data_kratos.read.api import result_file

    session = open_session(app)
    upload_source(app, session, "counts.csv", b"group,n\na,3\nb,2\n")
    code = """emit_table('counts', data('t'))
emit_chart('first','counts','bar','group','n')
emit_chart('other','counts','bar','group','n')"""
    items = [dict(kind="chart", label="counts", ref="p2")]
    if include_table:
        items.append(dict(label="counts table", ref="p1"))
    draft = "Observed counts [[p1]].\n<!--handoff:" + json.dumps(dict(version=2, claim="new", items=items)) + "-->"

    def audit(request):
        material = json.loads(request["messages"][-1]["content"])
        assert material["items"][0]["block"] == "b2"
        assert material["candidate"][1]["text"] == "[E2]"
        return verdict("b1", "b2")

    app.transport.steps[:] = [lambda _: tool("plots", "run_analysis", mode="python",
                              inputs=[{"name": "t", "ref": "source:counts:v1"}], code=code), lambda _: final(draft), audit]
    run = submit_request(app, session, "Show counts with a chart" + (" and the data table" if include_table else ""))
    answer = request_answer(app, session, run["request_id"])
    assert run["calls"] == 3 and answer["delivery"] == "full"
    assert [ref.split(":")[-1] for ref in answer["products"]] == (["first", "counts"] if include_table else ["first"])
    assert b"plotly" in result_file(app, session, answer["products"][0], "html", answer["answer_id"])["data"]
    if include_table:
        assert b"b,2" in result_file(app, session, answer["products"][1], "csv", answer["answer_id"])["data"]


def test_count_contract_and_entity_paths_handle_extra_categories_and_unknown_order():
    source = pd.DataFrame({"who": [1, 1, 2, 2, 3, 3, None], "kind": ["x", "y", "z", None, "z", "z", "x"],
                           "time": ["2024-02-02", "2024-02-01", "bad", None, "2024-02-03", "2024-02-03", None]})
    metrics = [{"name": "rows", "op": "SIZE"}, {"name": "observed", "op": "COUNT", "column": "kind"},
               {"name": "matches", "op": "COUNT_EQ", "column": "kind", "value": "x"}]
    args = _aggregate.validate({"input": "s", "group_by": [], "aggregations": metrics}, {"s": source})
    grouped, _, _ = _aggregate.aggregate(args, source, {"ref": "source:s:v1"})
    assert grouped.values.tolist() == [[7, 6, 2]]
    assert grouped.attrs["metric_basis"]["measures"] == metrics
    args = _aggregate.validate_frequency({"input": "s", "entity": "who", "category": "kind", "time": "time"}, {"s": source})
    table, summary = _aggregate.entity_frequency(args, source, {"ref": "source:s:v1"})
    assert table.values.tolist() == [[2, 3]]
    assert (summary["repeated_entities"], summary["rows_of_repeated_entities"], summary["rows_after_first_per_entity"]) == (3, 6, 3)
    assert summary["observed_multi_category_entities"] == summary["missing_entity_rows"] == summary["unknown_membership"] == 1
    assert summary["ambiguous_order_entities"] == 2
    assert summary["repeat_paths"] == [{"path": ["y", "x"], "entities": 1}]

    for ids, expected in [([None, 1, 2], (0, 0, 0)), ([1, 2, 2, 3, 3, 3, None], (2, 5, 3))]:
        _, counts = _aggregate.entity_frequency({"entity": "who"}, pd.DataFrame({"who": ids}), {"ref": "source:s:v2"})
        assert (counts["repeated_entities"], counts["rows_of_repeated_entities"], counts["rows_after_first_per_entity"]) == expected


def test_unicode_declarations_survive_partial_execution_and_preserve_exact_parents(tmp_path):
    (tmp_path / "task.json").write_text(json.dumps({"inputs": {}, "code": """
emit_table("数表", pd.DataFrame({"x":[1], "y":[2]}))
emit_chart("图", "数表", "bar", "x", "y")
emit_value("计数", np.int64(2), parents=["数表"])
emit_value("份额", 0.5, denominator="计数")
emit_chart("bad", "数表", "bar", "x", "missing")
emit_value("member_1", 1)
"""}), encoding="utf8")
    outcome = _worker.run(_worker.Task(tmp_path))
    table, chart, count, share, collision = outcome["members"]
    assert [m["name"] for m in outcome["failed"]] == ["bad"]
    assert table["title"] == "数表" and chart["title"] == "图"
    assert chart["table"] == table["name"] == count["parents"][0]
    assert share["denominator"] == count["name"] and table["name"] != collision["name"]


def test_failed_plot_can_reuse_registered_table_without_another_source_read(app):
    session = open_session(app)
    upload_source(app, session, "counts.csv", b"x,y\na,4\nb,6\n")
    first = "emit_table('合计',data('t'))\nemit_chart('图','合计','bar','x','missing')"

    def retry(_):
        partial = last_packet(app.transport.sent, "calc")
        assert len(partial["failed"]) == 1 and partial["recovery"]["cite"] == ["p1"]
        table = partial["recovery"]["tables"][0]
        assert table["columns"] == ["x", "y"]
        return tool("retry", "run_analysis", mode="python", inputs=[table["input"]],
                    code="emit_chart('图','prior','bar','x','y')")

    app.transport.steps[:] = [
        lambda _: tool("calc", "run_analysis", mode="python", inputs=[{"name": "t", "ref": "source:counts:v1"}], code=first),
        retry, lambda _: final("分组分布 [[p1]] [[p2]]\n<!--claims:new-->"), lambda _: verdict("b1")]
    answer = submit_request(app, session, "给我表和分布图。")
    prior = last_packet(app.transport.sent, "calc")["recovery"]["tables"][0]["input"]
    chart = next(p for p in last_packet(app.transport.sent, "retry")["results"] if p["kind"] == "chart")
    assert chart["data_ref"] == prior["ref"] and answer["executions"] == 2


@pytest.mark.parametrize("nested", (False, True, None))
def test_veto_keeps_independent_facts_on_the_formal_read_surface(app, nested):
    from data_kratos.app import create_app
    from data_kratos.contracts.errors import Unavailable
    from data_kratos.read.api import result_file
    from data_kratos.storage.api import read_history

    session = open_session(app)
    upload_source(app, session, "counts.csv", b"date,events\n2026-01-01,200\n2026-02-01,200\n")
    good = nested is None
    code = """t=data('t')
monthly = t.copy()
monthly['date'] = monthly['date'].str[:7]
""" + ("" if good else "monthly['events'] = [201, 199]\n") + """
emit_table('monthly', monthly)
emit_chart('fig','monthly','bar','date','events')
emit_value('total', int(t.events.sum()))
emit_table('daily', t)"""
    draft = handoff("月表 [[p1]]\n\n月图 [[p2]]\n\n合计 400 [[p3]]\n\n日表 [[p4]]",
                    {"kind": "table", "ref": "p1"}, {"kind": "chart", "ref": "p2", "chart_kind": "bar", "block": "b2"},
                    {"kind": "value", "ref": "p3"}, {"kind": "table", "ref": "p4"})

    def review(request):
        material = json.loads(request["messages"][-1]["content"])
        table = next(e for e in material["evidence"] if e.get("used_by") == ["b1"])
        assert table["kind"] == "table" and table["id"] in material["executions"][0]["registered_evidence"]
        assert [row["events"] for row in table["rows"]] == ([200, 200] if good else [201, 199])
        veto = {} if good else {"reject_evidence": [table["id"]]}
        return final(json.dumps({**({"conflicts": veto, "review_index": material["review_index"]} if nested else veto),
                                 "missing": [],
                                 "verdicts": [{"id": b["id"], "action": "keep", "reason": "reviewed"}
                                              for b in material["candidate"]]}))

    app.transport.steps[:] = [
        lambda _: tool("compute", "run_analysis", mode="python", inputs=[{"name":"t","ref":"source:counts:v1"}], code=code),
        lambda _: final(draft), review]
    run = submit_request(app, session, "给月表、月图、总量和独立日表。")
    results = last_packet(app.transport.sent, "compute")["results"]
    month, chart, total, daily = [p["ref"] for p in results if p.get("product_ref")]
    restarted = create_app(app.store.root, app.config_dir)
    stored = request_answer(restarted, session, run["request_id"])
    expected = [month, chart, total, daily] if good else [total, daily]
    assert set(stored["products"]) == set(expected)
    assert [b["id"] for b in stored["blocks"]] == (["b1", "b2", "b3", "b4"] if good else ["b3", "b4"])
    assert stored["delivery"] == ("full" if good else "partial")
    formal = read_history(restarted.store, session)[-1]["message"]["content"]
    assert "400" in formal and daily in formal
    for ref, fmt in ((month, "csv"), (chart, "html"), (daily, "csv")):
        assert (ref in formal) == (ref in expected)
        for answer in (stored["answer_id"], None):
            if ref in expected:
                assert result_file(restarted, session, ref, fmt, answer)["data"]
            else:
                with pytest.raises(Unavailable):
                    result_file(restarted, session, ref, fmt, answer)


@pytest.mark.parametrize("case", ["registered", "unknown_veto", "local_conflict"])
def test_selected_observation_and_refuted_claim_use_the_same_registered_population(app, case):
    session = open_session(app)
    upload_source(app, session, "visits.csv", b"site,team,day\na,x,2024-01-02\nb,z,2024-01-01\na,y,2024-01-01\nb,z,2024-01-02\nc,x,2024-01-01\n")

    def author(_):
        result = last_packet(app.transport.sent, "group")["results"][1]
        assert "1/2" in result["inline_facts"]["[[p2:cross]]"]
        assert "1/3" in result["inline_facts"]["[[p2:crossAll]]"]
        assert "`y` → `x`" in result["inline_facts"]["[[p2:paths]]"]
        phrase = result["inline_facts"]["[[p2:paths]]"]
        body = f"[[p2:cross]]。\n\n重复站点均未换组。\n\n路径\n{phrase}[[p2:paths]]。\n\n另一个地区的样本中均未换组。"
        return final(handoff(body,
                             {"kind": "summary", "ref": "p2"}, {"kind": "text", "block": "b2"}))

    def audit(request):
        material = json.loads(request["messages"][-1]["content"])
        ref = next(entry for entry in material["evidence"] if entry.get("expanded_facts"))
        assert ref["expanded_facts"] == {"cross": ["b1"], "paths": ["b3"]}
        assert "1/2" in material["candidate"][0]["text"]
        assert material["candidate"][2]["text"].count("`y` → `x`") == 1
        meaning = ref["id"] + ".same"
        assert meaning in material["review_index"]["incompatible"]
        conflicts = {meaning: ["b2"]}
        decisions = [{"id": block["id"], "action": "keep", "reason": "checked"}
                     for block in material["candidate"]]
        if case == "unknown_veto":
            conflicts["E99.same"] = ["b4"]
        elif case == "local_conflict":
            decisions.append(dict(id="b2", action="remove", reason="与记录矛盾"))
        return final(json.dumps(dict(conflicts=conflicts, missing=[], verdicts=decisions)))

    app.transport.steps[:] = [lambda _: tool("group", "run_analysis", mode="method", method="aggregate.frequency@1",
                              inputs=[{"name": "t", "ref": "source:visits:v1"}],
                              args={"input": "t", "entity": "site", "category": "team", "time": "day"}), author, audit]
    run = submit_request(app, session, "比较站点的分组。")
    stored = request_answer(app, session, run["request_id"])
    assert len(app.transport.sent) == 3
    if case == "unknown_veto":
        assert stored["review"]["state"] == "unavailable" and stored["status"] == "review_incomplete"
        assert not stored["blocks"] and not stored["citations"] and not stored["products"]
        assert stored["delivery"] == "none" and "均未换组" not in stored["body"]
        return
    assert stored["review"]["state"] == ("partial" if case == "local_conflict" else "passed")
    assert [block["id"] for block in stored["blocks"]] == ["b1", "b3", "b4"]
    assert stored["delivery"] == "partial" and "重复站点均未换组" not in stored["body"]
    assert "另一个地区" in stored["body"] and "p2" in stored["citations"]
    assert "1/2" in stored["blocks"][0]["text"]
    assert stored["body"].count("`y` → `x`") == 1


def test_missing_chart_suffix_does_not_hide_a_complete_cited_comparison(app):
    session = open_session(app)
    upload_source(app, session, "rates.csv", b"start,end\n0.8,0.5\n0.6,0.4\n")
    body = "前后均值 0.7 和 0.45 [[p1]]。折线：[[p7]]\n\n未核实的标注 [[p8]]"
    draft = handoff(body, {"kind": "table", "ref": "p1"},
                    {"kind": "chart", "ref": "p7", "chart_kind": "line", "block": "b1"})

    def audit(request):
        material = json.loads(request["messages"][-1]["content"])
        assert "[E1]" in material["candidate"][0]["text"] and "[[p7]]" not in material["candidate"][0]["text"]
        assert "折线" in material["candidate"][0]["text"]
        return verdict("b1", action="limit", text="前后均值 0.7 和 0.45 [E1]。", missing=["折线图未生成"])

    app.transport.steps[:] = [
        lambda _: tool("calc", "run_analysis", mode="method", method="compare.columns@1",
                       inputs=[{"name": "t", "ref": "source:rates:v1"}],
                       args={"input": "t", "metrics": [{"column": c} for c in ("start", "end")]}),
        lambda _: final(draft), audit]
    run = submit_request(app, session, "比较各列均值并给图。")
    stored = request_answer(app, session, run["request_id"])
    assert stored["delivery"] == "partial"
    assert "0.7 和 0.45" in stored["body"] and "[[p7]]" not in stored["body"]
    assert "未核实的标注" not in stored["body"]


def test_zero_scope_and_bad_anchor_only_affect_their_own_claims(app):
    session = open_session(app)
    upload_source(app, session, "observations.csv", b"measure\n2\n0\n4\n")

    def audit(request):
        material = json.loads(request["messages"][-1]["content"])
        assert [item["id"] for item in material["candidate"]] == ["b1", "b2", "b4"]
        assert "含零等权均值为 2，2 个非零值的均值为 3" in material["candidate"][0]["text"]
        assert "E1.zero1" in material["review_index"]["incompatible"]
        return final(json.dumps({"conflicts": {"E1.zero1": ["b2"]}, "missing": [],
                                 "verdicts": [{"id": block["id"], "action": "keep", "reason": "checked"}
                                              for block in material["candidate"]]}))

    draft = handoff("[[p1:zeros1]]\n\n零值证明设备已经关机。\n\n[[p1:zeros99]]\n\n可能需要核对设备日志。",
                    {"kind": "summary", "ref": "p1"})
    app.transport.steps[:] = [lambda _: tool("dist", "run_analysis", mode="method", method="describe.numeric@2",
                              inputs=[{"name": "t", "ref": "source:observations:v1"}],
                              args={"input": "t", "columns": ["measure"]}), lambda _: final(draft), audit]
    run = submit_request(app, session, "分析观测结果。")
    stored = request_answer(app, session, run["request_id"])
    assert [block["id"] for block in stored["blocks"]] == ["b1", "b4"]
    assert stored["delivery"] == "full"


def test_conflict_never_substitutes_an_unbound_observation_and_retains_independent_plot(app):
    session = open_session(app)
    upload_source(app, session, "samples.csv", b"day,reading\n2025-10-01,2\n2025-10-02,0\n2025-10-03,4\n")
    code = """t=data('t')
emit_table('samples',t)
emit_chart('plot','samples','line','day','reading')
emit_value('sample_count',len(t))"""
    draft = handoff("零值证明当天未开机。[[p1]] [[p2]]\n\n所以当天未开机。\n\n3 行 [[p3:sample_count]]\n\n3 行 [[p3:wrong]]",
                    {"kind": "table", "ref": "p1"}, {"kind": "chart", "ref": "p2", "chart_kind": "line", "block": "b1"},
                    {"kind": "value", "ref": "p3"})

    def audit(request):
        material = json.loads(request["messages"][-1]["content"])
        assert [item["id"] for item in material["candidate"]] == ["b1", "b2", "b3"]
        assert "2025-10-02" in material["review_index"]["incompatible"]["E1.zero1"]["observation"]
        assert material["candidate"][2]["text"] == "3 行 [E3]"
        return final(json.dumps({"conflicts": {"E1.zero1": ["b1", "b2"]}, "missing": [], "verdicts": [
            {"id": "b1", "action": "limit", "reason": "unknown cause", "text": "整月为零"},
            {"id": "b2", "action": "limit", "reason": "same cause"},
            {"id": "b3", "action": "keep", "reason": "count"}]}))

    app.transport.steps[:] = [lambda _: tool("measure", "run_analysis", mode="python",
                              inputs=[{"name": "t", "ref": "source:samples:v1"}], code=code), lambda _: final(draft), audit]
    run = submit_request(app, session, "分析一下这份数据")
    stored = request_answer(app, session, run["request_id"])
    assert [block["id"] for block in stored["blocks"]] == ["b1", "b3"]
    assert stored["blocks"][0]["text"] == "[[p1]] [[p2]]"
    assert "整月" not in stored["blocks"][0]["text"]
    assert len(stored["products"]) == 3 and stored["delivery"] == "partial"


def test_counterexamples_require_matching_inputs_and_observed_exceptions():
    basis = {"source": "source:visits:v1", "category": "kind", "entity": "site"}
    freq = {"kind": "summary", "id": "E1", "metric_basis": basis, "sources": ["s"], "parents": []}
    groups = {"source": basis["source"], "group_by": ["kind"],
              "measures": [{"name": "n", "column": "site", "op": "NUNIQUE"}]}
    table = {**freq, "kind": "table", "id": "E2", "metric_basis": groups, "rows": [{"kind": "X", "n": 3}]}
    assert publication._category_bases(freq, [table]) == [["X", 3]]
    for change in ({"sources": ["elsewhere"]}, {"parents": ["restricted"]}, {"omitted": 1},
                   {"metric_basis": {**groups, "source": "source:visits:v2"}},
                   {"metric_basis": {**groups, "group_by": ["kind", "week"]}}):
        assert publication._category_bases(freq, [{**table, **change}]) == []
    _, stats = _aggregate.entity_frequency({"entity": "site", "category": "kind"},
                                          pd.DataFrame({"site": [1, 1, 2, 2], "kind": ["a", "a", "b", "b"]}),
                                          {"ref": basis["source"]})
    assert not publication._review_index([], [{**freq, "stats": stats}])["incompatible"]


def test_preview_candidates_keep_measures_and_do_not_infer_identity_from_labels():
    page = {"ref": "source:s:v1", "columns": ["day", "region_id", "distance"],
            "rows": [["2024-01-01", "a", 1], ["2024-01-02", "a", 2], ["2024-01-03", "b", 3]]}

    def roles(columns):
        found = set()
        for option in _source_methods.candidates(dict(page, columns=columns)):
            call = option["call"]
            assert call["mode"] == "method" and call["inputs"] == [{"name": "t", "ref": page["ref"]}]
            args = call["args"]
            assert args["input"] == "t"
            if call["method"] == "describe.numeric@2":
                found.add(("distribution", tuple(map(columns.index, args["columns"]))))
            elif call["method"] == "aggregate.groups@1":
                found.add(("group", tuple(map(columns.index, args["group_by"]))))
            elif call["method"] == "aggregate.frequency@1":
                assert option["scope"].strip() and not option.get("confirmed")
                found.add(("possible_entity", (columns.index(args["entity"]), columns.index(args["category"]))))
        return found

    original = roles(page["columns"])
    assert {("distribution", (2,)), ("group", (1,))} <= original
    assert roles(["day", "region", "customer_id"]) == roles(["day", "customer_id", "amount"]) == original
    empty = dict(page, rows=[[None, None, None]])
    assert not _source_methods.candidates(empty)


def test_redundant_item_approvals_cannot_override_block_decisions():
    decision = {"verdicts": [{"id": "b1", "action": "remove", "reason": "unsupported"}], "missing": ["table"]}
    duplicate = {"id": "table", "action": "keep", "reason": "listed"}
    assert publication.parse_verdict(json.dumps({**decision, "items": [duplicate]})) == decision
    assert publication.parse_verdict(json.dumps({**decision, "items": [{**duplicate, "action": "remove"}]})) is None
    assert publication.parse_verdict(json.dumps({"items": [duplicate], "missing": []})) is None
