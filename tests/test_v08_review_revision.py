"""Post-screen review regressions, with real registered products."""
import json

import pytest

from conftest import final, handoff, tool
from data_kratos.app import create_app
from data_kratos.read.api import request_answer
from data_kratos.runtime.api import open_session, submit_request
from test_v08_product import params


def calculate(**options):
    return tool("split", "run_analysis", mode="method", method="decompose.product@1", inputs=[],
                args=params([2, 3], [4, 5], **options))


@pytest.mark.parametrize("case", ["immediate", "explicit", "absent", "wrong", "unit", "multiple"])
def test_review_previous_allocation(app, case):
    sid = open_session(app)
    packets = []

    def review(body):
        w = json.loads(body["messages"][-1]["content"])
        packets.append(w)
        return final(json.dumps(dict(keep=w["review_index"]["expected"], missing=[])))

    def ask(unit, order=None, marker=""):
        app.transport.steps[:] = [
            lambda _: calculate(unit=unit, **({"order": order} if order else {})),
            lambda _: final(handoff("分摊 [[p1]] " + marker, dict(kind="table", ref="p1"))), review]
        turn = submit_request(app, sid, "对照分摊")
        assert turn["review"] == "passed"
        return request_answer(app, sid, turn["request_id"])

    first = ask("元")
    marker = "[answer:" + first["answer_id"] + "]"
    if case in ("explicit", "absent", "multiple"):
        other = ask("件")
        if case == "multiple":
            marker += "[answer:" + other["answer_id"] + "]"
    if case == "wrong":
        marker = "[answer:ans_unknown]"
    last = ask("件" if case == "unit" else "元", ["0", "1"], "" if case in ("absent", "immediate") else marker)
    current = [e for e in packets[-1]["evidence"] if not e.get("reused") and e["kind"] == "summary"]
    assert len(current) == 1
    assert current[0]["stats"]["products"] == [6, 20]
    assert current[0]["ref"] not in last["products"]
    prior = [e for e in packets[-1]["evidence"] if e.get("reused")]
    assert len(prior) == int(case in ("immediate", "explicit"))
    if prior:
        assert prior[0]["ref"] in first["products"] and prior[0]["ref"] not in last["products"]
        assert "shapley" in json.dumps(packets[-1]["executions"])
        assert "ordered" in json.dumps(packets[-1]["executions"])


@pytest.mark.parametrize("action", ["limit", "reject", "both"])
def test_review_preserves_requested_table_without_wrong_prose(app, data_dir, config_dir, action):
    sid = open_session(app)

    def review(body):
        w = json.loads(body["messages"][-1]["content"])
        assert w["review_index"]["expected"] == ["b1"]
        items = [dict(id="b1", action="keep")]
        evidence = []
        if action == "limit":
            items = [dict(id="b1", action="limit", text="以下为分摊。")]
        else:
            evidence = [e["id"] for e in w["evidence"] if action == "both" or e["kind"] == "summary"]
        return final(json.dumps(dict(verdicts=items, reject_evidence=evidence, missing=[])))

    app.transport.steps[:] = [
        lambda _: calculate(),
        lambda _: final(handoff("以下为分摊。错误解释。[[p1]] [[p2]]", dict(kind="table", ref="p1", block="b1"))),
        review]
    turn = submit_request(app, sid, "只交独立分摊表")
    assert turn["review"] == "passed"
    answer = request_answer(create_app(data_dir, config_dir), sid, turn["request_id"])
    assert "错误解释" not in answer["body"]
    assert bool(answer["products"]) == (action != "both")
    if answer["products"]:
        assert len(answer["products"]) == 1
        assert answer["products"][0].endswith(":product")
        assert answer["delivery"] == "full"

