"""AC-REV. Reconcile independently verifiable member lists, never arbitrary pairs."""
import pytest
from conftest import final, handoff, tool, verdict

from data_kratos.app import create_app
from data_kratos.contracts.errors import Denied, Invalid
from data_kratos.evidence.read_api import read_members
from data_kratos.read.api import read_answer
from data_kratos.runtime import _tools, api
from data_kratos.storage.api import read_execution


def test_same_attempt_reconciliation_reuses_only_the_same_completed_scope(app):
    sid, inputs, _ = tables(app, "A,3\nB,4", "A,5")
    attempt = dict(session_id=sid, attempt_id="att_first", request_id="req_first", facts={}, question="")

    def compare(key, scope="matched", **options):
        return _tools.run_analysis(app, attempt, dict(
            mode="method", method="reconcile.tables@1", inputs=inputs,
            args=dict(left="a", right="b", keys=["id"], left_value="x", right_value="x", scope=scope),
            **options), key)

    original = compare("all", "all")
    current = compare("changed")
    assert current["execution_id"] != original["execution_id"]
    repeated = compare("same")
    assert repeated["reused"] and repeated["execution_id"] == current["execution_id"]
    assert repeated["results"] == current["results"]
    explicit = compare("again", recompute=True)
    assert explicit["execution_id"] != current["execution_id"]
    attempt.update(attempt_id="att_second", request_id="req_second")
    assert not compare("new").get("reused")
    api.revoke_source(app, sid, inputs[0]["ref"])
    with pytest.raises(Denied):
        compare("withdrawn")


def tables(app, left, right, columns="id,x", question=""):
    sid = api.open_session(app)
    inputs = [dict(name=name, ref=api.upload_source(app, sid, name+".csv", (columns+"\n"+csv).encode())["ref"])
              for name, csv in zip(["a", "b"], [left, right])]
    attempt = dict(session_id=sid, attempt_id="att_table", request_id="req_table", facts={}, question=question)

    def run(**args):
        call = dict(mode="method", method="reconcile.tables@1", inputs=inputs,
                    args={"left": "a", "right": "b", "keys": ["id"], "left_value": "x", "right_value": "x", **args})
        packet = _tools.run_analysis(app, attempt, call, "call_test")
        table, summary = packet["results"]
        receipt = read_execution(app.store, packet["execution_id"])["receipt"]
        return read_members(app.store, sid, table["ref"])["rows"], summary["stats"], receipt["effects"]

    return sid, inputs, run


@pytest.mark.parametrize("method,params", [
    ("join.tables@1", dict(how="outer", keys=["id"])),
    ("reconcile.tables@1", dict(left_value="x", right_value="x", keys=["id"])),
    ("reconcile.tables@1", dict(left_value="x", right_value="x", keys=[])),
])
def test_two_table_failures_distinguish_roles_from_bound_inputs(app, method, params):
    sid, inputs, _ = tables(app, "A,3", "A,5")
    attempt = dict(session_id=sid, attempt_id="att_roles", request_id="req_roles", facts={}, question="")

    def run(bound, **roles):
        return _tools.run_analysis(app, attempt, dict(mode="method", method=method, inputs=bound,
                                                      args={**params, **roles}), "role_test")

    for roles, field in [({}, "left"), ({"left": "a"}, "right"), ({"left": "c", "right": "b"}, "left"),
                         ({"left": "b", "right": "b"}, "right"),
                         ({"left": "b", "right": "a", "keys": {"left": "id", "right": "id"}}, "keys")]:
        with pytest.raises(Invalid) as error:
            run(inputs, **roles)
        assert error.value.path == ["args", field]
    with pytest.raises(Invalid) as error:
        run(inputs[:1], left="a", right="b")
    assert error.value.path == ["inputs"]
    packet = run(inputs, left="b", right="a")
    assert packet["status"] == "completed"
    if method == "reconcile.tables@1":
        assert packet["results"][1]["stats"]["difference"] == 2


def test_comparable_amounts_then_change_scope_without_rewriting_old_table(app):
    sid, inputs, run = tables(app, "A,100\nB,60\nC,20", "B,55\nA,100\nD,10")
    rows, stats, effects = run()
    assert [r[-2] for r in rows] == [0, 5, 20, -10]
    assert [r[1] for r in rows] == ["equal", "changed", "left_only", "right_only"]
    assert rows[2][5] is None and rows[3][4] is None
    assert stats["left"]["original"] == 180 and stats["right"]["original"] == 165
    assert stats["difference"] == stats["explained"] == 15 and stats["unexplained"] == 0
    assert effects["members"][0] == {"left": [1], "right": [2]}
    _, matched, _ = run(scope="matched")
    assert (matched["original_difference"], matched["excluded_net"], matched["scope_change"]) == (15, 10, -10)
    _, matched, _ = run(direction="right-left", scope="matched")
    assert matched["difference"] == -5 and matched["left"]["compared"] == 160
    api.revoke_source(app, sid, inputs[1]["ref"])
    with pytest.raises(Denied):
        run()


def test_equal_totals_still_compare_members_and_expose_duplicate_expansion(app):
    _, _, run = tables(app, "A,70\nA,30\nB,60", "A,90\nA,10\nC,60")
    rows, stats, _ = run()
    assert stats["difference"] == 0 and stats["left"]["original"] == 160
    assert stats["categories"] == dict(duplicate=1, left_only=1, right_only=1)
    assert rows[0][2:6] == [2, 2, 100, 100] and rows[0][-1] == 4
    assert stats["excess_many_to_many_pairs"] == 2
    assert [r[-2] for r in rows] == [0, 60, -60]


def test_missing_keys_duplicates_and_unknown_amounts_are_not_paired(app):
    _, _, run = tables(app, "A,70\nA,30\n,10", "A,90\n,5")
    rows, stats, _ = run()
    assert len(rows) == 3 and stats["unexplained"] == stats["difference"] == 15
    _, _, run = tables(app, "A,70\nB,", "A,90\nB,5")
    _, stats, _ = run()
    assert stats["difference"] is None and stats["right"]["original"] == 95
    _, _, run = tables(app, "A,70,元", "A,90,USD", "id,x,currency")
    _, stats, _ = run(left_unit="currency", right_unit="currency")
    assert stats["difference"] is stats["unexplained"] is None


@pytest.mark.parametrize(("left_unit", "right_unit", "expected"), [
    ("元", None, None), (None, "元", None), ("元", "美元", None), ("元", "元", 2), (None, None, 2),
])
def test_reconciled_operands_keep_unit_comparability_through_rename_and_derivation(
        app, left_unit, right_unit, expected):
    from data_kratos.evidence.read_api import read_ref

    sid, inputs, _ = tables(app, "A,5,元", "A,3," + (right_unit or "元"), "id,x,u")
    attempt = dict(session_id=sid, attempt_id="att_units", request_id="req_units", facts={}, question="比较账目")
    args = dict(left="a", right="b", keys=["id"], left_value="x", right_value="x")
    for side, unit in [("left", left_unit), ("right", right_unit)]:
        if unit:
            args[side + "_unit"] = "u"

    def run(method, bindings, **options):
        call = dict(mode="method", method=method, inputs=bindings, args=options)
        packet = _tools.run_analysis(app, attempt, call, method)
        table = next(x for x in packet["results"] if x["kind"] == "table")
        return table["ref"], read_ref(app.store, sid, table["ref"])["data"]

    parent, comparison = run("reconcile.tables@1", inputs, **args)
    assert comparison["rows"][0][comparison["columns"].index("difference")] == expected
    renamed, _ = run("transform.table@1", [dict(name="t", ref=parent)], input="t", steps=[
        dict(op="rename", columns=dict(left_value="first", right_value="second"))])
    _, result = run("derive.columns@1", [dict(name="t", ref=renamed)], input="t", formulas=[
        dict(name="delta", op="difference", left="first", right="second"),
        dict(name="inverse", op="difference", left="second", right="first"),
        dict(name="rows", op="sum", left="left_rows", right="right_rows")])
    assert result["rows"][0][-3:] == [expected, None if expected is None else -expected, 2]
    units = result.get("column_units", {})
    assert units.get("first") == left_unit and units.get("second") == right_unit
    assert units.get("delta") == (left_unit if expected is not None else None)


def test_new_unit_basis_resolves_new_comparison_without_reinterpreting_previous_operands(app):
    sid, inputs, _ = tables(app, "A,5", "A,3")
    args = dict(left="a", right="b", keys=["id"], left_value="x", right_value="x")
    old = dict(session_id=sid, request_id="first", attempt_id="first", facts={}, question="只确认甲表的金额为元")
    new = dict(session_id=sid, request_id="next", attempt_id="next", facts={}, question="两表均为元，请重算")

    def comparison(attempt, sources):
        packet = _tools.run_analysis(app, attempt, dict(mode="method", method="reconcile.tables@1",
                                                       inputs=sources, args=args), "compare")
        return packet["results"][0]["ref"]

    a, b = [dict(item, source_units={"x": "元"}) for item in inputs]
    pending = comparison(old, [a, inputs[1]])
    updated = comparison(new, [a, b])
    for ref, delta in [(updated, 2), (pending, None)]:
        call = dict(mode="method", method="derive.columns@1", inputs=[dict(name="t", ref=ref)],
                    args=dict(input="t", formulas=[
                        dict(name="d", op="difference", left="left_value", right="right_value"),
                        dict(name="per", op="ratio", left="left_value", right="left_rows")]))
        packet = _tools.run_analysis(app, new, call, ref)
        result = next(item for item in packet["results"] if item["kind"] == "table")
        assert result["preview"][0][-2:] == [delta, 5]
        assert read_execution(app.store, packet["execution_id"])["inputs"][0]["ref"] == ref


def test_aggregate_only_requires_real_quote_and_never_invents_members(app):
    quote = "确认已解释净差+5元"
    _, _, run = tables(app, "180", "165", columns="x", question=quote)
    rows, stats, _ = run(keys=[], confirmed=dict(net=5, quote=quote))
    assert stats["unexplained"] == 10 and stats["categories"] == {"totals": 1}
    assert len(rows) == 1 and rows[0][0] == "totals"
    for value, text in [(6, quote), (50, "已解释50")]:
        with pytest.raises(Invalid):
            run(keys=[], confirmed=dict(net=value, quote=text))


@pytest.mark.parametrize("same_pair", [True, False])
def test_quote_tracks_matching_cards_by_input_even_when_question_ids_repeat(app, same_pair, monkeypatch):
    import json
    from conftest import last_packet
    from data_kratos.runtime import _tools

    reads = []
    original = _tools.attempt_confirmations
    def track(*args):
        reads.append(args[-1])
        return original(*args)
    monkeypatch.setattr(_tools, "attempt_confirmations", track)

    sid, inputs, _ = tables(app, "180", "165", columns="x")
    other = dict(name="c", ref=api.upload_source(app, sid, "c.csv", b"x\n165\n")["ref"])
    pair = [inputs[0], other]
    quote = "已确认净差+5元"
    reply = [dict(id="net", text=quote)]

    def ask(key, selected):
        return lambda _: tool(key, "ask_user", subjects=[i["ref"] for i in selected], questions=[
            dict(id="net", question="这组已解释多少？", impact="影响余差", options=[], kind="text")])

    def reconcile(key, selected):
        bound = [dict(item, source_units={"x": "元"}) for item in selected]
        return lambda _: tool(key, "run_analysis", mode="method", method="reconcile.tables@1", inputs=bound,
            args=dict(left="a", right=selected[1]["name"], keys=[], left_value="x", right_value="x",
                      confirmed=dict(net=5, quote=quote)))

    app.transport.steps[:] = [ask("first", inputs), ask("next", inputs if same_pair else [other])]
    first = api.submit_request(app, sid, "两份原金额单位元，按答复核对余额。")
    second = api.answer_confirmation(app, sid, first["card_id"], reply)
    app.transport.steps[:] = [reconcile("wrong", pair), reconcile("actual", inputs),
        lambda _: final("未解释余差 10 元 [[p1]]。<!--claims:new-->"), lambda _: verdict("b1")]
    api.answer_confirmation(app, sid, second["card_id"], reply)
    assert reads == [second["attempt_id"]] * 2  # One read per operation, including the failed quote.
    assert last_packet(app.transport.sent, "wrong")["not_executed"]
    packet = last_packet(app.transport.sent, "actual")
    assert packet["results"][1]["stats"]["unexplained"] == 10
    receipt = read_execution(app.store, packet["execution_id"])["receipt"]
    cards = receipt["quote_basis"]["confirmations"]
    assert [c["card_id"] for c in cards] == [first["card_id"]] + ([second["card_id"]] if same_pair else [])
    material = json.loads(app.transport.sent[-1]["body"]["messages"][-1]["content"])
    earlier, = material["earlier_confirmations"]
    assert earlier["card_id"] == first["card_id"] and earlier["reply"][0]["text"] == quote


def test_old_formal_table_vs_new_source_survives_revocation_and_cold_read(app):
    sid, inputs, _ = tables(app, "A,100\nB,60", "A,100\nB,55")
    app.transport.steps[:] = [
        lambda _: tool("prior", "run_analysis", mode="method", method="aggregate.groups@1", inputs=inputs[:1],
                       args=dict(input="a", group_by=["id"], aggregations=[dict(op="SUM", name="amount", column="x")])),
        lambda _: final(handoff("原表逐单金额。[[p1]]", dict(kind="table", ref="p1"))),
        lambda _: verdict("b1")]
    first = api.submit_request(app, sid, "按第一份表逐单汇总")
    old = read_answer(app, sid, first["answer_id"])
    ref = old["products"][0]
    app.transport.steps[:] = [
        lambda _: tool("check", "run_analysis", mode="method", method="reconcile.tables@1",
                       inputs=[dict(name="a", ref=ref), inputs[1]], recompute=True,
                       args=dict(left="a", right="b", keys=["id"], left_value="amount", right_value="x")),
        lambda _: final(handoff("左减右差额 5。[[p1]]", dict(kind="table", ref="p1"))),
        lambda _: verdict("b1")]
    second = api.submit_request(app, sid, "用上轮交付表对第二份表重新核算")
    assert second["delivery"] == "full"
    api.revoke_source(app, sid, inputs[1]["ref"])
    cold = create_app(app.store.root, app.config_dir, transport=app.transport)
    assert read_answer(cold, sid, first["answer_id"])["body"] == old["body"]
    assert "差额 5" in read_answer(cold, sid, second["answer_id"])["body"]

def test_revision_uses_the_delivered_operands_and_keeps_the_old_comparison(app):
    import json
    from conftest import last_packet
    from data_kratos.read.api import report_table
    from test_v04_reports import command

    sid = api.open_session(app)
    src = api.upload_source(app, sid, "hours.csv", b"team,planned,actual,repair,training\nA,90,83,7,3\nB,60,57,5,4\n")
    api.confirm_source_description(app, sid, src["ref"], 0, {
        "grain": "班组", "columns": {k: {"unit": "小时"} for k in ("planned", "actual", "repair", "training")}})

    def packet(key):
        return last_packet(app.transport.sent, key)

    def difference(key, binding, left, right, name):
        return tool(key, "run_analysis", mode="method", method="derive.columns@1", inputs=[binding],
                    args=dict(input=binding["name"], formulas=[dict(name=name, op="difference", left=left, right=right)]))

    app.transport.steps[:] = [
        lambda _: difference("base", dict(name="src", ref=src["ref"]), "planned", "repair", "remaining"),
        lambda _: difference("old", packet("base")["next_input"], "remaining", "training", "original"),
        lambda _: final(handoff('[[p3:table]] ["team","original"]', dict(kind="table", ref="p3"))),
        lambda _: verdict("b1")]
    first = api.submit_request(app, sid, "排班扣检修再扣培训")
    saved = api.save_report(app, command(app, sid, first["answer_id"]))
    ref = read_answer(app, sid, first["answer_id"])["citations"]["p3"]

    def select(_):
        old, = packet("history")["products"]
        assert old["ref"] == ref and "remaining" in old["columns"]
        return tool("detail", "inspect", kind="result", ref=old["ref"], limit=1)

    def change(_):
        detail = packet("detail")
        assert detail["column_units"]["original"] == "小时"
        rule, = detail["metric_basis"]["measures"]
        assert (rule["left"], rule["right"]) == ("remaining", "training")
        return tool("change", "run_analysis", mode="method", method="derive.features@1",
                    inputs=[dict(name="old", ref=detail["ref"])], args=dict(input="old", formulas=[{
                        "name": "updated", "op": "if", "where": dict(column="team", operator="eq", value="B"),
                        "then": dict(column=rule["left"]), "else": dict(column=rule["name"])}]))

    app.transport.steps[:] = [
        lambda _: tool("history", "inspect", kind="answer", ref=first["answer_id"]), select, change,
        lambda _: difference("compare", packet("change")["next_input"], "updated", "original", "delta"),
        lambda _: final(handoff(packet("compare")["results"][0]["table_cite"] + ' ["team","original","updated","delta"]',
                                dict(kind="table", ref="p3"))),
        lambda _: verdict("b1")]
    second = api.submit_request(app, sid, "仅 B 班的培训改在排班外，请对比新旧可用工时并列出变化")
    assert second["delivery"] == "full", second
    assert read_execution(app.store, packet("change")["execution_id"])["inputs"][0]["ref"] == ref
    review = json.loads(app.transport.sent[-1]["body"]["messages"][-1]["content"])
    new = packet("compare")["results"][0]
    evidence = next(e for e in review["evidence"] if e["ref"] == new["ref"])
    assert evidence["metric_basis"]["measures"][0]["formula"] == "`updated` - `original`"
    cold = create_app(app.store.root, app.config_dir, transport=app.transport)
    body = read_answer(cold, sid, second["answer_id"])["body"]
    assert body.count("| A | 80 | 80 | 0 |") == body.count("| B | 51 | 55 | 4 |") == 1
    assert [row[-1] for row in report_table(cold, saved["report_id"], ref, 0)["rows"]] == [80, 51]


def test_rule_change_same_value_recompute_and_saved_answer_isolation(app):
    from conftest import last_packet
    from data_kratos.read.api import report_table
    from test_v04_reports import command

    sid = api.open_session(app)
    src = api.upload_source(app, sid, "orders.csv", b"income,coupon,fee\n120,20,15\n")
    inputs = [dict(name="t", ref=src["ref"])]
    app.transport.steps[:] = [
        lambda _: tool("one", "run_analysis", mode="method", method="derive.columns@1", inputs=inputs,
                       args=dict(input="t", formulas=[dict(name="after", op="difference", left="income", right="coupon")])),
        lambda _: final(handoff("仅扣券得100。[[p1]]", dict(kind="table", ref="p1"))),
        lambda _: verdict("b1")]
    first = api.submit_request(app, sid, "只扣券")
    ref = read_answer(app, sid, first["answer_id"])["products"][0]
    saved = api.save_report(app, command(app, sid, first["answer_id"]))
    refs = []
    for call, text in [("both", "两项都扣，重新计算"), ("again", "照两项都扣的口径再重新计算一次")]:
        app.transport.steps[:] = [
            lambda _, k=call: tool(k, "run_analysis", mode="method", method="derive.columns@1",
                                   inputs=[dict(name="old", ref=ref)], recompute=True,
                                   args=dict(input="old", formulas=[
                                       dict(name="net", op="difference", left="after", right="fee")])),
            lambda _: final(handoff("在原100基础上再扣15得85。[[p1]]", dict(kind="table", ref="p1"))),
            lambda _: verdict("b1")]
        current = api.submit_request(app, sid, text)
        assert current["delivery"] == "full"
        packet = last_packet(app.transport.sent, call)
        execution = read_execution(app.store, packet["execution_id"])
        assert execution["receipt"]["recompute"] and execution["inputs"][0]["ref"] == ref
        new = read_answer(app, sid, current["answer_id"])["products"][0]
        assert read_members(app.store, sid, new)["rows"] == [[120, 20, 15, 100, 85]]
        refs.append(new)
    assert len(set(refs)) == 2
    api.revoke_source(app, sid, src["ref"])
    cold = create_app(app.store.root, app.config_dir, transport=app.transport)
    assert report_table(cold, saved["report_id"], ref, 0)["rows"] == [[120, 20, 15, 100]]
    assert "仅扣券得100" in read_answer(cold, sid, first["answer_id"])["body"]

def test_period_labels_do_not_match_month_start_dates(app):
    _, _, run = tables(app, "2026-01,50\n2026-02,90", "2026-01-01,90\n2026-02-01,40")
    with pytest.raises(Invalid, match="月份标签"):
        run()
    _, _, run = tables(app, "A,50\nB,90", "C,90\nD,40")
    _, stats, _ = run()
    assert stats["common_keys"] == 0 and stats["explained"] == 0 and stats["unexplained"] == 10
    assert "没有共同非空键" in stats["limits"][0]


@pytest.mark.parametrize("replace", [False, True])
def test_review_keeps_user_unit_only_for_the_same_pair_when_scope_changes(app, replace):
    sid, inputs, _ = tables(app, "A,100\nB,60\nC,20", "A,100\nB,55\nD,10")
    first = "对账，实收单位元，按左表减右表。"

    def submit(question, scope):
        app.transport.steps[:] = [
            lambda _: tool("compare", "run_analysis", mode="method", method="reconcile.tables@1",
                           inputs=inputs, args=dict(left="a", right="b", keys=["id"], left_value="x",
                                                   right_value="x", scope=scope)),
            lambda _: final(handoff("逐单差异。[[p1]]", dict(kind="table", ref="p1"))),
            lambda _: verdict("b1")]
        result = api.submit_request(app, sid, question)
        assert result["delivery"] == "full", result

    submit(first, "all")
    if replace:
        api.replace_source_version(app, sid, "b", "b.csv", b"id,x\nA,100\nB,55\nD,11\n", 1)
        inputs[1] = dict(name="b", ref="source:b:v2")
    submit("改成只看两边都有的订单。", "matched")
    review = str(app.transport.sent[-1]["body"]["messages"])
    assert ("previous_scope_question" in review) == (not replace)
    assert (first in review) == (not replace)


@pytest.mark.parametrize("change", ["roles", "keys", "value", "unit"])
def test_prior_scope_tracks_the_fields_of_each_source_across_role_reversal(app, change):
    sid, inputs, _ = tables(app, "A,A,9,9,CNY,CNY", "A,A,5,5,CNY,CNY", "id,other,x,y,u,v")
    first = "比较两表登记金额，先用全部记录。"

    def submit(question, **args):
        app.transport.steps[:] = [
            lambda _: tool("compare", "run_analysis", mode="method", method="reconcile.tables@1",
                           inputs=inputs, args=args),
            lambda _: final(handoff("差异。[[p1]]", dict(kind="table", ref="p1"))),
            lambda _: verdict("b1")]
        assert api.submit_request(app, sid, question)["delivery"] == "full"

    submit(first, left="a", right="b", keys=[dict(left="id", right="other")],
           left_value="x", right_value="y", left_unit="u", right_unit="v", scope="all")
    submit("改为反向，只对共同记录。", left="b", right="a", scope="matched",
           keys=[dict(left="id" if change == "keys" else "other", right="id")],
           left_value="x" if change == "value" else "y", right_value="x",
           left_unit="u" if change == "unit" else "v", right_unit="u")
    review = str(app.transport.sent[-1]["body"]["messages"])
    assert (first in review) == (change == "roles")
