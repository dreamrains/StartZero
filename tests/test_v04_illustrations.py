"""Two illustration types share signed data, offline rendering and report ownership."""
import json

from conftest import final, tool, verdict
from test_v04_reports import command
from test_v03_branches import counts
from data_kratos.app import create_app
from data_kratos.read._print import _plot
from data_kratos.read.api import report_chart, report_table, request_answer, result_file
from data_kratos.runtime.api import (delete_session, open_session, revoke_personal_version, save_report,
                                     submit_request, upload_source)


def pair(app):
    sid = open_session(app)
    src = upload_source(app, sid, "orders.csv", b"day,active\nD1,100\nD2,\nD3,90\nD4,0\nD5,110\n")
    inputs = [{"name": "orders", "ref": src["ref"]}]
    shared = dict(input="orders", x="day", y="active")
    items = [dict(label="假设底表", ref="p1"), dict(label="假设图", ref="p3", chart_kind="line"),
             dict(label="机制图", ref="p6", chart_kind="mechanism")]
    draft = ("假设数据示例图按原值增加 10%，非预测。[[p1]] [[p3]]\n\n"
             "机制示意图中仅确认首末观察，策略及流量渠道待查。[[p6]]\n<!--handoff:"
             + json.dumps(dict(version=2, claim="new", items=items), ensure_ascii=False) + "-->")
    app.transport.steps[:] = [
        lambda _: tool("example", "run_analysis", mode="method", method="illustrate.example@1", inputs=inputs,
                       args=dict(**shared, purpose="展示假设变化", direction="increase", percent=10, quote="增加 10%")),
        lambda _: tool("mechanism", "run_analysis", mode="method", method="illustrate.mechanism@1", inputs=inputs,
                       args=dict(**shared, purpose="识别活跃变化", path=["策略", "流量渠道"], needs="渠道曝光与改版分组")),
        lambda _: final(draft), lambda _: verdict("b1", "b2")]
    out = submit_request(app, sid, "假设增加 10%，给示例图和机制示意图")
    assert out["delivery"] == "full" and out["review"] == "passed", out
    return sid, src, request_answer(app, sid, out["request_id"])


def test_basis_points_and_retention(app):
    sid, src, answer = pair(app)
    aid = answer["answer_id"]
    refs = answer["citations"]
    before = counts(app)
    revoke_personal_version(app, src["file_id"], src["file_version_id"], "revoke")
    cold = create_app(app.store.root, app.config_dir)
    charts = {key: result_file(cold, sid, refs[key], "html", aid)["data"] for key in ("p3", "p6")}
    traces, layout, notes = _plot(charts["p3"])
    assert traces[0]["y"] == [110.0, None, 99.0, 0.0, 121.0]
    assert traces[1]["y"] == [100.0, None, 90.0, 0.0, 110.0]
    assert [t["name"] for t in traces] == ["假设值", "观察值"]
    assert all(t["connectgaps"] is False for t in traces)
    assert "假设数据" in layout["title"]["text"] and "用户假设" in notes[0]
    _, layout, notes = _plot(charts["p6"])
    assert layout["meta"]["path"] == ["策略", "流量渠道"]
    assert "D1 为 100" in layout["meta"]["observed"] and "D5 为 110" in notes[0]
    assert sum(bool(v.get("showarrow", True)) for v in layout["annotations"]) == 2
    observed = next(v["text"] for v in layout["annotations"] if "已观察" in v.get("text", ""))
    assert "D2　缺失" in observed and "D4　0" in observed
    assert "渠道曝光与改版分组" in notes[0] and "不能证明因果" in notes[0]
    rid = save_report(cold, command(cold, sid, aid))["report_id"]
    delete_session(cold, sid)
    restarted = create_app(app.store.root, app.config_dir)
    for key, data in charts.items():
        assert report_chart(restarted, rid, refs[key])["data"] == data
    assert report_table(restarted, rid, refs["p1"])["rows"][1] == ["D2", None, None]
    assert counts(restarted) == before


def test_synthetic_points_do_not_claim_observations(app):
    sid = open_session(app)
    app.transport.steps[:] = [
        lambda _: tool("synthetic", "run_analysis", mode="method", method="illustrate.example@1", inputs=[],
                       args=dict(purpose="演示比例", points=[["甲", 1], ["乙", 2]], kind="bar")),
        lambda _: final('合成示例。[[p3]]\n<!--handoff:{"version":2,"claim":"none","items":'
                        '[{"label":"图","ref":"p3","chart_kind":"bar"}]}-->')]
    out = submit_request(app, sid, "给一张假设示例图")
    assert out["delivery"] == "full" and out["review"] == "none" and out["calls"] == 2, out
    answer = request_answer(app, sid, out["request_id"])
    p = answer["product_views"][0]
    assert p["meta"]["chart"]["origin"] == "合成输入" and not p["depends"]

def test_quote_multiplier_and_sequential_path(app):
    from test_v02_cleaning import run
    sid = open_session(app)
    ref = upload_source(app, sid, "orders.csv", b"day,orders\nD1,100\nD2,200\n")["ref"]
    args = dict(x="day", y="orders", purpose="变化")
    for quote, factor in [("增加 10%", 2), ("减少 10%", 1.1), ("增加 20%", 1.2)]:
        run(app, sid, ref, "illustrate.example@1", dict(**args, quote=quote, factor=factor),
            question="分别假设增加 10% 和减少 10%", invalid=True)
    for quoted, spec in [("lower by 12.5%", dict(direction="decrease", percent=12.5)),
                         ("x1.25", dict(factor=1.25))]:
        result = run(app, sid, ref, "illustrate.example@1", dict(**args, quote=quoted, **spec), question=quoted)
        data = result["products"]["table"]["data"]
        column = data["columns"].index("假设值")
        assert [row[column] for row in data["rows"]] == ([87.5, 175] if "percent" in spec else [125, 250])
    run(app, sid, ref, "illustrate.example@1", dict(**args, quote="10%", percent=1, direction="increase"),
        question="10%", invalid=True)
    chain = dict(**args, path=["推送", "访问"], needs="同一人群的曝光与点击", layout="chain")
    r = run(app, sid, ref, "illustrate.mechanism@1", chain)
    meta = r["products"]["chart"]["meta"]["chart"]
    assert meta["layout"] == "chain" and meta["path"] == ["推送", "访问"]
    run(app, sid, ref, "illustrate.mechanism@1", {**chain, "path": ["同一", "同一"]}, invalid=True)

def test_synthetic_example_cannot_suppress_review_of_seen_business_values(app):
    from test_v04_investigation import total, audit
    sid = open_session(app)
    ref = upload_source(app, sid, "orders.csv", b"orders\n7\n")["ref"]
    app.transport.steps[:] = [
        lambda _: total(ref, "business"),
        lambda _: tool("synthetic", "run_analysis", mode="method", method="illustrate.example@1", inputs=[],
                       args=dict(purpose="演示假设", points=[["甲", 1], ["乙", 3]])),
        lambda _: final('假设数据示例图。[[p5]]\n<!--handoff:{"version":2,"claim":"none","items":'
                        '[{"label":"图","ref":"p5","chart_kind":"line"}]}-->'), audit]
    out = submit_request(app, sid, "先核订单，再用假设数据演示")
    assert out["review"] == "passed" and out["calls"] == 4 and out["delivery"] == "full"
