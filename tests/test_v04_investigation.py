"""Open investigation lifecycle on the same evidence and publication paths."""
import json

from conftest import final, last_packet, tool, verdict
from data_kratos.app import create_app
from data_kratos.clients.web import Web
from data_kratos.read.api import request_answer
from data_kratos.runtime.api import open_session, submit_request
from test_v02_cleaning import upload


def total(ref, key):
    return tool(key, "run_analysis", mode="method", method="aggregate.groups@1",
                inputs=[dict(name="t", ref=ref)], args=dict(input="t", group_by=[],
                aggregations=[dict(name="total", column="orders", op="SUM")]))


def check(**kw):
    return dict(claim="两店订单都至少五单", type="description", metric="订单量", scope="本期逐店",
                test="分别汇总", signal="逐店达到五单", needs="每店订单量", limit="不推断下期", **kw)


def draft(text, checks, actions=None, ref="p1"):
    packet = dict(version=2, claim="new", items=[dict(label="订单", ref=ref)], checks=checks, actions=actions or [])
    return final(text + "\n<!--handoff:" + json.dumps(packet, ensure_ascii=False) + "-->")


def audit(body):
    review = json.loads(body["messages"][-1]["content"])
    return verdict(*(block["id"] for block in review["candidate"]))


def paired_answer(app, sid):
    source = upload(Web(app), sid, "periods.csv", b"d,x,y\n2026-01-01,1,3\n2026-01-02,11,13\n"
                    b"2026-02-01,2,2\n2026-02-02,12,12\n2026-03-01,3,1\n2026-03-02,13,11\n")

    def aggregate(key, ref, **args):
        return tool(key, "run_analysis", mode="method", method="aggregate.groups@1",
                    inputs=[dict(name="t", ref=ref)], args=dict(input="t", **args))

    def monthly(_):
        table = last_packet(app.transport.sent, "months")["results"][0]
        return aggregate("monthly", table["ref"], group_by=[], aggregations=metrics)

    def author(_):
        packet = last_packet(app.transport.sent, "monthly")
        pair = packet["results"][0]["metric_basis"]
        assert pair["pair_scope"]["grain"] == "month"
        assert next(iter(pair["calculations"].values()))["valid"] == 3
        record = dict(claim="三个观测月的汇总值呈负相关", type="description", metric="Pearson",
                      scope="三个观测月", test="对月收入合计与人数均值配对", signal="系数为负",
                      needs="月表两列", limit="各月仅覆盖两日", support=["p5"], context=["p1"],
                      fact_keys={"p5": ["calc1"], "p1": ["calc1"]})
        return draft("日表结果见下。[[p1]]\n\n月表相关见下。[[p5]]", [record], ref="p5")

    def review(body):
        material = json.loads(body["messages"][-1]["content"])
        checks = [c for c in material["review_index"]["checks"] if c.get("paired_observations")]
        assert len(checks) == 2 and len({c["pair_input"] for c in checks}) == 2
        hypothesis = material["candidate"][-1]
        assert "有效 6 对" in hypothesis["text"] and "有效 3 对" in hypothesis["text"]
        assert all(hypothesis["id"] in c["blocks"] for c in checks)
        assert sum(e.get("expanded_facts") == {"calc1": [hypothesis["id"]]} for e in material["evidence"]) == 2
        return audit(body)

    metrics = [dict(op="PEARSON", column="x", other="y")]
    app.transport.steps[:] = [
        lambda _: aggregate("daily", source["ref"], group_by=[], pair_date="d", aggregations=metrics),
        lambda _: aggregate("months", source["ref"], calendar=dict(column="d", period="month"), aggregations=[
            dict(op="SUM", name="x", column="x"), dict(op="MEAN", name="y", column="y")]),
        monthly, author, review]
    result = submit_request(app, sid, "对照日收入 x 和人数 y 与按月合计收入和人数均值的相关方向。")
    assert result["calls"] == 5 and result["review"] == "passed"
    return request_answer(app, sid, result["request_id"])


def test_pair_facts_survive_review_report_and_restart(app):
    from test_v04_reports import command
    from data_kratos.runtime.api import save_report
    from data_kratos.read.api import report_export
    sid = open_session(app)
    answer = paired_answer(app, sid)
    links = answer["investigations"][0]["links"]
    assert links[0]["ref"] == answer["citations"]["p5"] and "有效 3 对" in links[0]["facts"]["calc1"]
    assert links[1]["role"] == "context" and "有效 6 对" in links[1]["facts"]["calc1"]
    rid = save_report(app, command(app, sid, answer["answer_id"]))["report_id"]
    cold = create_app(app.store.root, app.config_dir, transport=app.transport)
    assert request_answer(cold, sid, answer["request_id"])["investigations"] == answer["investigations"]
    for fmt in ("html", "md"):
        body = report_export(cold, rid, fmt)["data"].decode()
        assert "有效 3 对" in body and "有效 6 对" in body
    assert len(app.transport.sent) == 5


def test_only_the_first_retained_expansion_is_shown_and_sources_stay_distinct(app):
    sid = open_session(app)
    raw = b"x,y\n1,3\n2,2\n3,1\n"
    refs = [upload(Web(app), sid, filename, raw)["ref"] for filename in ("a.csv", "b.csv")]

    def correlation(key, ref):
        return tool(key, "run_analysis", mode="method", method="aggregate.groups@1",
                    inputs=[dict(name="t", ref=ref)], args=dict(input="t", group_by=[],
                    aggregations=[dict(op="PEARSON", column="x", other="y")]))

    def review(body):
        candidate = json.loads(body["messages"][-1]["content"])["candidate"]
        assert all("PEARSON" in str(block) for block in candidate)
        return final(json.dumps(dict(keep=["b2", "b3", "b4"], missing=[],
                                     verdicts=[dict(id="b1", action="remove", reason="unsupported")])))

    text = ("Discard me [[p1:calc1]]\n\nFirst [[p1:calc1]]\n\nIndependent point [[p1:calc1]]"
            "\n\nOther source [[p3:calc1]]\n<!--claims:new-->")
    app.transport.steps[:] = [lambda _: correlation("a", refs[0]), lambda _: correlation("b", refs[1]),
                              lambda _: final(text), review]
    run = submit_request(app, sid, "Compare the two correlations.")
    answer = request_answer(app, sid, run["request_id"])
    assert run["calls"] == 4 and "Discard me" not in answer["body"]
    first, second, other = [b["text"] for b in answer["blocks"]]
    assert "PEARSON" in first and "[[p1]]" in first
    assert second == "Independent point [[p1]]"
    assert "PEARSON" in other and "[[p3]]" in other
    cold = create_app(app.store.root, app.config_dir)
    assert request_answer(cold, sid, run["request_id"])["body"] == answer["body"]


def test_wrong_fact_key_never_falls_back_to_a_table_or_discards_valid_sibling(app):
    sid = open_session(app)
    src = upload(Web(app), sid, "orders.csv", b"orders\n5\n")
    bad = check(support=["p1"], fact_keys={"p1": ["calc2"]})
    good = check(support=["p1"], fact_keys={"p1": ["calc1"]})

    def reply(body):
        assert "fact_keys" in body["messages"][-1]["content"] and not body.get("tools")
        return draft("有五单。[[p1]]", [bad, good])

    app.transport.steps[:] = [lambda _: total(src["ref"], "n"), lambda _: draft("有五单。[[p1]]", [bad, good]),
                              reply, audit]
    result = submit_request(app, sid, "核实订单数。")
    answer = request_answer(app, sid, result["request_id"])
    assert result["calls"] == 4 and answer["delivery"] == "partial"
    assert [r["id"] for r in answer["investigations"]] == ["H2"]
    assert "SUM(orders) = 5" in answer["body"]


def test_fact_selection_must_belong_to_an_explicit_link():
    from data_kratos.publication import _investigation
    good = check(support=["p1"], fact_keys={"p1": ["calc1"]})
    for invalid in ({"p2": ["calc1"]}, {"p1": []}, {"p1": "calc1"}, {"p1": ["[[p1:calc1]]"]}, [], None):
        records, bad = _investigation.validate({"checks": [dict(good, fact_keys=invalid), good]})
        assert bad and [r["id"] for r in records] == ["H2"]
    for status in ("withdrawn", "invalid", "stale"):
        assert _investigation.bind(None, None, [good], {"p1": dict(ref="result:one:table", status=status, meta=dict(
            inline_facts={"calc1": "kept only as history"}))}, {}, [], "req") == [None]


def test_disputed_evidence_replacement_and_prior_revision(app):
    sid = open_session(app)
    first = upload(Web(app), sid, "first.csv", b"orders\n5\n")
    second = upload(Web(app), sid, "second.csv", b"orders\n3\n")
    actions = [dict(target="门店", window="下周", when=["日订单不足五单", "库存充足"], basis="待验证假设",
                    action="小范围试投", verify="与对照店比较", stop=["无改善即停止", "库存不足即停止"], refs=["p1", "p3"])]
    missing = {**check(gap="缺少分渠道记录"), "claim": "渠道构成变化", "metric": "渠道占比",
               "test": "比较两期各渠道占比", "needs": "两期分渠道订单", "signal": "占比是否变化"}
    app.transport.steps[:] = [
        lambda _: total(first["ref"], "a"), lambda _: total(second["ref"], "b"),
        lambda _: draft("首店五单。[[p1]]", [check(support=["p1"], against=["p3"]), missing,
                                 check(tested=["p3"]), check()], actions), audit]
    result = submit_request(app, sid, "各店是否至少五单？核对两种解释并给行动。")
    answer = request_answer(app, sid, result["request_id"])
    assert result["review"] == "passed" and result["calls"] == 4
    assert "日订单不足五单 且 库存充足" in answer["body"] and "无改善即停止；库存不足即停止" in answer["body"]
    assert "缺少分渠道记录" in answer["body"]
    records = answer["investigations"]
    assert [r["current_status"] for r in records] == ["争议", "不可检验", "未决", "未决", "建议"]
    assert records[0]["links"][1]["ref"] == answer["citations"]["p3"]
    assert records[0]["links"][0]["method"] == "aggregate.groups@1"
    new = upload(Web(app), sid, "first.csv", b"orders\n2\n", replace=first)
    cold = create_app(app.store.root, app.config_dir, transport=app.transport)
    after = request_answer(cold, sid, result["request_id"])
    assert after["body"] == answer["body"]
    assert [r["current_status"] for r in after["investigations"]] == ["反驳", "不可检验", "未决", "未决", "失效"]
    assert after["investigations"][0]["stale_refs"] == [answer["citations"]["p1"]]
    old = answer["citations"]["p3"]
    app.transport.steps[:] = [
        lambda _: tool("past", "inspect", kind="answer", ref="answer:" + answer["answer_id"]),
        lambda _: total(new["ref"], "new"),
        lambda _: draft("新版首店两单。[[p1]]", [check(against=["p1", old], prior=records[0]["key"])]), audit]
    revision = submit_request(cold, sid, "换版，重新核实，不要建议")
    view = request_answer(cold, sid, revision["request_id"])
    [change] = view["investigations"]
    assert change["revision"] == 2 and change["origin"] == result["request_id"]
    assert change["status"] == "反驳" and change["links"][1]["ref"] == old
    assert "试投" not in view["body"]
    assert request_answer(cold, sid, result["request_id"])["body"] == answer["body"]


def test_bad_link_and_rewritten_hypothesis_never_become_approved_support(app):
    sid = open_session(app)
    source = upload(Web(app), sid, "orders.csv", b"orders\n4\n")
    def limit(body):
        return final(json.dumps(dict(verdicts=[dict(id="b1", action="keep"),
            dict(id="b2", action="limit", text="**H1 · 描述 · 支持** 只有一家门店的记录。")], missing=[])))
    app.transport.steps[:] = [
        lambda _: total(source["ref"], "count"),
        lambda _: draft("本期四单。[[p1]]", [check(support=["p1"]), check(support=["p99"])]), limit]
    result = submit_request(app, sid, "两店是否够五单？")
    answer = request_answer(app, sid, result["request_id"])
    assert result["review"] == "passed" and answer["delivery"] == "partial"
    assert "investigations" not in answer and "只有一家" not in answer["body"] and "四单" in answer["body"]
    assert "H1" not in answer["body"]

def test_observations_never_establish_causality_and_gaps_survive_as_lists(app):
    sid = open_session(app)
    source = upload(Web(app), sid, "orders.csv", b"orders\n4\n")
    causal = {**check(support=["p1"]), "type": "causal", "claim": "新版导致订单增加"}
    gap = {**causal, "gap": ["随机分组", "历史订单"]}
    app.transport.steps[:] = [
        lambda _: total(source["ref"], "a"),
        lambda _: draft("只观察到四单。[[p1]]", [causal, gap, check(tested=["p1"])]), audit]
    result = submit_request(app, sid, "有证据说明改版带来增长吗？")
    view = request_answer(app, sid, result["request_id"])
    a, b, c = view["investigations"]
    assert a["status"] == "未决" and a["links"][0]["role"] == "context"
    assert b["status"] == "不可检验" and "随机分组、历史订单" in view["body"]
    assert c["status"] == "未决" and "已检验 分别汇总" in view["body"]
    assert "因果 · 支持" not in view["body"] and result["calls"] == 3

def test_incomplete_sibling_does_not_remove_a_valid_hypothesis_or_action():
    from data_kratos.publication.api import parse_candidate
    action = dict(target="店 A", window="下周", when=["库存充足", "连续两周下降"],
                  action="小范围试验", basis="本期观察 [[p1]]", verify=["对比同期", "对照组"],
                  stop=["中断", "库存不足"], refs=["p1"])
    packet = dict(version=2, claim="new", items=[dict(label="结果", ref="p1")], context=["p1"],
                  checks=[dict(claim="信息不足"), check(against=["p1"])], actions=[action])
    def parse():
        return parse_candidate("本期 4 单。[[p1]]\n<!--handoff:" + json.dumps(packet) + "-->")
    candidate = parse()
    assert candidate["invalid_investigation"]
    assert [r["id"] for r in candidate["investigations"]] == ["H2", "A1"]
    assert candidate["investigations"][1]["basis"] == "本期观察"
    action["basis"] = "引用不存在 [[p2]]"
    assert [r["id"] for r in parse()["investigations"]] == ["H2"]
    packet["context"] = ["p2"]
    assert parse()["investigation_context"] == ["p2"]
    packet["context"] = ["invalid"]
    assert parse()["handoff_error"]

def test_one_repair_can_recover_independent_records_after_malformed_json(app):
    sid = open_session(app)
    source = upload(Web(app), sid, "orders.csv", b"orders\n4\n")
    first = '只有一家门店。[[p1]]\n<!--handoff:{"version":2,"checks":[}-->'
    patch = dict(version=2, claim="new", items=[dict(label="订单", ref="p1")],
                 checks=[check(against=["p1"]), dict(claim="缺少检验")], context=["p1"])
    app.transport.steps[:] = [
        lambda _: total(source["ref"], "a"), lambda _: final(first),
        lambda _: final("<!--handoff:" + json.dumps(patch) + "-->"), audit]
    out = submit_request(app, sid, "两店都至少五单吗？")
    assert out["calls"] == 4 and out["review"] == "passed"
    view = request_answer(app, sid, out["request_id"])
    assert view["delivery"] == "partial" and "只有一家" in view["body"]
    assert [r["status"] for r in view["investigations"]] == ["反驳"]

def test_explicit_action_prerequisite_check_remains_missing_after_one_correction(app):
    sid = open_session(app)
    source = upload(Web(app), sid, "orders.csv", b"orders\n4\n")
    action = dict(target="门店", window="下周", when=["库存充足", "连续两周下降"],
                  action="小范围试验", basis="用户要求", verify="对比基线", stop="库存不足", refs=["p1"])
    items = [dict(label="订单", ref="p1"), dict(label="核实库存", missing="缺库存信息")]
    packet = dict(version=2, claim="new", items=items, actions=[action])
    handoff = "<!--handoff:" + json.dumps(packet) + "-->"
    def repair(request):
        assert "未来触发条件" in str(request["messages"])
        return final(handoff)
    app.transport.steps[:] = [
        lambda _: total(source["ref"], "a"),
        lambda _: final("仅有本期订单四单。[[p1]]\n" + handoff), repair, audit]
    out = submit_request(app, sid, "请核实库存是否充足，并在库存充足且连续两周下降时提供试验预案")
    view = request_answer(app, sid, out["request_id"])
    assert out["calls"] == 4 and out["review"] == "passed"
    assert view["delivery"] == "partial" and "核实库存" in view["body"]
    assert view["investigations"][0]["when"] == action["when"]
