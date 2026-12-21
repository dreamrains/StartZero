"""V04-08. Exercise the normal dispatch, correction and publication boundaries."""
import pytest

from conftest import final, handoff, last_packet, tool, verdict
from data_kratos.read.api import request_answer
from data_kratos.runtime import api
from data_kratos.storage.api import list_model_calls
from test_v03_branches import counts
from test_v03_run_control import post, wait_for, web_at


def method(call, name, ref, **args):
    return tool(call, "run_analysis", mode="method", method=name+"@1",
                inputs=[dict(name="t", ref=ref)], args=dict(input="t", **args))


@pytest.mark.parametrize("stop", ["cancel", "revoke", "bad_column"])
def test_rank_after_summary(app, stop):
    sid = api.open_session(app)
    src = api.upload_source(app, sid, "orders.csv", b"shop,amount\nA,8\nA,8\nB,12\n")
    parent = []

    def rank(_):
        table = last_packet(app.transport.sent, "sum")["results"][0]
        assert table["preview"] == [["A", 16], ["B", 12]]
        parent.append(table["ref"])
        if stop == "cancel":
            api.cancel_attempt(app, list_model_calls(app.store, sid)[0]["attempt_id"])
        elif stop == "revoke":
            api.revoke_source(app, sid, src["ref"])
        return method("rank", "rank.top", table["ref"], n=1, save_as="first",
                      sort_by="missing" if stop == "bad_column" else "total")

    def recover(_):
        packet = last_packet(app.transport.sent, "rank")
        assert packet.get("error") or packet.get("failed"), packet
        if stop == "revoke":
            return final("原件不可读，停止核算。<!--claims:none-->")
        return method("retry", "rank.top", parent[0], sort_by="total", n=1, save_as="first")

    def deliver(_):
        table = last_packet(app.transport.sent, "retry")["results"][0]
        assert table["preview"] == [["A", 16]]
        return final(handoff(f"两店汇总 [[p1]]，第一名 A 16。[[{table['product_ref']}]]",
                             dict(kind="table", ref="p1"), dict(kind="table", ref=table["product_ref"])))

    app.transport.steps[:] = [
        lambda _: method("sum", "aggregate.groups", src["ref"], group_by=["shop"],
                         aggregations=[dict(op="SUM", column="amount", name="total")]),
        rank, recover, *([] if stop == "revoke" else [deliver]), lambda _: verdict("b1")]
    with web_at(app) as web:
        req = post(web, f"/api/sessions/{sid}/requests", question="分别给出各店金额汇总、合计第一名两张表")
        expected = "cancelled" if stop == "cancel" else "committed"
        wait_for(web, req["request_id"], expected)
    assert len(parent) == 1
    answer = request_answer(app, sid, req["request_id"])
    _, _, count = counts(app)
    if stop == "cancel":
        assert not answer and count == 1 and len(list_model_calls(app.store, sid)) == 2
    elif stop == "revoke":
        assert count == 1 and (not answer or not answer["products"])
    else:
        assert answer["delivery"] == "full" and parent[0] in answer["products"]
        assert len([v for v in answer["product_views"] if v["kind"] == "table"]) == 2
        assert count == 2


@pytest.mark.parametrize("correct", [False, True])
def test_unrounded_product_before_review(app, correct):
    sid = api.open_session(app)
    src = api.upload_source(app, sid, "ads.csv", b"day,amount,n\n2026-01-01,50240,543771\n2026-01-02,52224,602277\n")
    bad = "广告 543771 × 0.092392 = 50,240。[[p2]]"

    def draft(text):
        return final(handoff("两期对照表。[[p1]]\n\n"+text, dict(kind="table", ref="p1")))

    def repair(wire):
        assert "等式不成立" in str(wire["messages"])
        return draft("[[p2:product1]]" if correct else bad)

    app.transport.steps[:] = [
        lambda _: tool("two", "run_analysis", mode="method", method="compare.periods@2",
                       inputs=[dict(name="t", ref=src["ref"])],
                       args=dict(input="t", date_column="day", metric_column="amount", denominator_column="n",
                                 aggregation="ratio_of_sums", period_a=dict(start="2026-01-01", end="2026-01-01"),
                                 period_b=dict(start="2026-01-02", end="2026-01-02"))),
        lambda _: draft(bad), repair, lambda _: verdict(*(["b1", "b2"] if correct else ["b1"]))]
    out = api.submit_request(app, sid, "两期收入按曝光次数核对乘积。")
    assert out["calls"] == 4 and out["review"] == "passed", out
    answer = request_answer(app, sid, out["request_id"])
    assert "0.092392 =" not in answer["body"] and "两期对照表" in answer["body"]
    assert ("543771 × (50240 / 543771) = 50240" in answer["body"]) == correct

def test_month_level_reconciliation_must_distinguish_unresolved_balance(app):
    from test_v04_reconciliation import tables
    _, _, raw = tables(app, "2026-01,90\n2026-02,40\n2026-02,10", "2026-01,50\n2026-02,90")
    _, stats, _ = raw()
    assert (stats["difference"], stats["explained"], stats["unexplained"]) == (0, 40, -40)
    assert stats["explained"] + stats["unexplained"] == stats["difference"]
    _, _, monthly = tables(app, "2026-01,90\n2026-02,50", "2026-01,50\n2026-02,90")
    rows, stats, _ = monthly()
    assert [r[-2] for r in rows] == [40, -40]
    assert stats["unexplained"] == stats["explained"] == 0


def test_arithmetic_check_respects_exact_approximate_and_unrelated_statements():
    from data_kratos.publication.api import calculation_feedback

    views = [dict(product_ref="p1", status="available", meta=dict(stats={"product_reconciliation": {
        "period_a": dict(scale=3, amount=1), "period_b": dict(scale=4, amount=2)}}))]
    for body in ("3 × (1/3) = 1", "3 × 0.33 ≈ 1", "4 × 0.5 = 2", "2 × 0.3 = 1", "\x603 × 0.33 = 1\x60"):
        assert not calculation_feedback(dict(body=body+" [[p1]]"), views)
    assert calculation_feedback(dict(body="3 × 0.33 = 1 [[p1]]"), views)


@pytest.mark.parametrize("resample", [False, True])
def test_monthly_key_from_registered_calendar_needs_no_script(app, resample):
    from data_kratos.runtime._tools import run_analysis
    from data_kratos.evidence.read_api import read_members

    sid = api.open_session(app)
    ctx = dict(session_id=sid, attempt_id="att_calendar", request_id="req_calendar", facts={})

    def run(name, ref, **args):
        return run_analysis(app, ctx, dict(mode="method", method=name+"@1", inputs=[dict(name="t", ref=ref)],
                                           args=dict(input="t", **args)), name)

    def upload(name, data):
        return api.upload_source(app, sid, name+".csv", data.encode())["ref"]

    daily = upload("daily", "day,x\n2026-01-31,90\n2026-02-01,40\n2026-02-02,10")
    prior = upload("prior", "month,x\n2026-01,50\n2026-02,90")
    if resample:
        monthly = run("resample.calendar", daily, date_column="day", frequency="month", op="SUM", value="x")
    else:
        monthly = run("aggregate.groups", daily, group_by=["day"], calendar=dict(column="day", period="month"),
                      aggregations=[dict(op="SUM", column="x", name="total")])
    assert "derive.features@1" in monthly["continuation"]
    dated = run("derive.features", monthly["results"][0]["ref"],
                formulas=[dict(name="bucket", op="date", column="start" if resample else "day", part="month")])
    result = run_analysis(app, ctx, dict(mode="method", method="reconcile.tables@1",
        inputs=[dict(name="a", ref=dated["results"][0]["ref"]), dict(name="b", ref=prior)],
        args=dict(left="a", right="b", keys=[dict(left="bucket", right="month")],
                  left_value="value" if resample else "total", right_value="x")), "compare")
    summary = result["results"][1]["stats"]
    assert summary["common_keys"] == 2 and summary["unexplained"] == 0
    rows = read_members(app.store, sid, result["results"][0]["ref"])["rows"]
    assert [(row[0], row[-2]) for row in rows] == [("2026-01", 40), ("2026-02", -40)]

def test_filtered_rows_feed_separate_registered_table_and_chart_without_python(app):
    from data_kratos.evidence.read_api import read_members
    from data_kratos.runtime._tools import run_analysis

    sid = api.open_session(app)
    ref = api.upload_source(app, sid, "orders.csv",
                            b"shop,state,x\nA,ok,8\nA,ok,\nB,ok,12\nB,cancel,2\n")["ref"]
    ctx = dict(session_id=sid, attempt_id="att_filter", request_id="req_filter", facts={})

    def run(name, parent, **args):
        return run_analysis(app, ctx, dict(mode="method", method=name+"@1", inputs=[dict(name="t", ref=parent)],
                                           args=dict(input="t", **args)), name)

    filtered = run("transform.table", ref, steps=[
        dict(op="filter", where=dict(column="state", operator="ne", value="cancel"))])
    assert "chart=" in filtered["continuation"]
    parent = filtered["results"][0]["ref"]
    grouped = run("aggregate.groups", parent, group_by=["shop"], aggregations=[dict(op="SIZE", name="n")],
                  chart=dict(kind="bar", x="shop", y="n"))
    results = {item["kind"]: item for item in grouped["results"]}
    assert results["chart"]["product_ref"] != results["table"]["product_ref"]
    assert read_members(app.store, sid, results["table"]["ref"])["rows"] == [["A", 2], ["B", 1]]

def test_ordered_zero_coverage_does_not_establish_maturity_or_tracking_loss(app):
    from data_kratos.runtime._tools import run_analysis

    sid = api.open_session(app)
    ctx = dict(session_id=sid, attempt_id="att_zero", request_id="req_zero", facts={})
    for name, row in (("positive", "0.4,0.2"), ("zeros", "0,0")):
        ref = api.upload_source(app, sid, name+".csv", ("D1,D7\n0.5,0.3\n"+row).encode())["ref"]
        result = run_analysis(app, ctx, dict(mode="method", method="compare.columns@1",
            inputs=[dict(name="t", ref=ref)], args=dict(input="t", metrics=[dict(column="D1"), dict(column="D7")])), name)
        assert result["status"] == "completed"
        if name == "zeros":
            hint = result["continuation"]
            assert "T−D" in hint and "开始越早" in hint and "新增人数=0" in hint and "不能排除漏采" in hint
        else:
            assert "continuation" not in result
