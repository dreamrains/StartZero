"""Frozen rulings through publication, persistence, cold read and report export."""
import json

import pytest

from conftest import final, handoff, tool
from data_kratos.app import create_app
from data_kratos.read.api import request_answer, report_detail, report_export
from data_kratos.runtime.api import open_session, save_report, submit_request, upload_source
from test_v04_reports import command


def ruling(*items, **extra):
    return json.dumps(dict(verdicts=list(items), missing=[], **extra), ensure_ascii=False)


A = dict(id="b1", action="keep")
B = dict(id="b2", action="keep")
DROP = dict(id="b2", action="remove", reason="证据不足")
CUT = dict(id="b2", action="limit", text="仅含已完成记录。")
OK = ruling(A, B)
BOTH = ["b1", "b2"]
ONE = ["b1"]
NONE = []


@pytest.mark.parametrize("raw,ids,state", [
    (OK, BOTH, "passed"),
    ('{"keep":["b1","b2"],"missing":[]}', BOTH, "passed"),
    ("\n```json\n" + OK + "\n```", BOTH, "passed"),
    (ruling(A, DROP), ONE, "passed"),
    (ruling(A, CUT), BOTH, "passed"),
    (ruling(A, dict(CUT, cell=None)), BOTH, "passed"),
    (ruling(A, dict(CUT, text="只有 5。")), ONE, "passed"),
    (ruling(A, dict(CUT, text="5。")), ONE, "passed"),
    (ruling(A, dict(CUT, text="已完成记录。")), ONE, "passed"),
    (ruling(A, dict(CUT, text="数值 2.5。仅含已完成记录。")), ONE, "passed"),
    (ruling(A, dict(CUT, cell=["E1", 1, "x"])), ONE, "passed"),
    (ruling(A, dict(CUT, cell=["E1", 1])), ONE, "partial"),
    (ruling(A, dict(id="b2", action="limit", cell=[])), ONE, "partial"),
    (ruling(A, dict(CUT, cell="E1")), ONE, "partial"),
    (ruling(A, dict(CUT, cell={"id": "E1"})), ONE, "partial"),
    (ruling(A, dict(id="b2", action="limit", cell="E1")), ONE, "partial"),
    (ruling(A, dict(id="b2", action="limit", cell={})), ONE, "partial"),
    (ruling(A, dict(CUT, cell=1)), ONE, "partial"),
    (ruling(A, dict(CUT, cell=False)), ONE, "partial"),
    (ruling(A, dict(CUT, cell="E1", also_affects=["b99"])), NONE, "unavailable"),
    (ruling(A, dict(DROP, also_affects=["b99"])), NONE, "unavailable"),
    (ruling(A, dict(B, text="另写结论")), ONE, "passed"),
    (ruling(A), ONE, "partial"),
    (ruling(A, A), ONE, "partial"),
    (ruling(B, DROP), NONE, "unavailable"),
    (ruling(B), ["b2"], "partial"),
    (ruling(A, B, DROP), ONE, "partial"),
    (ruling(DROP, B, A), ONE, "partial"),
    (ruling(A, B, B), BOTH, "passed"),
    (ruling(dict(DROP, id="b1"), DROP), NONE, "passed"),
    (ruling(A, dict(DROP, also_affects=["b1"])), NONE, "passed"),
    (ruling(A, B, reject_evidence=["E999"]), NONE, "unavailable"),
    (ruling(A, B, note="不要发布"), NONE, "unavailable"),
    (ruling(A, B, conflicts={"invalid": ["b1"]}), NONE, "unavailable"),
    (ruling(A, B, dict(B, id="b99")), NONE, "unavailable"),
    (OK + ruling(DROP), NONE, "unavailable"),
    (OK + ' 拒绝 E1', NONE, "unavailable"),
    ('请取消 ' + OK, NONE, "unavailable"),
    (OK[:-1], NONE, "unavailable"),
    (OK.replace('"missing": []', '"missing": [], "missing":[]'), NONE, "unavailable"),
    ('{"keep":["b1","b2"]}', NONE, "unavailable"),
    (ruling(), NONE, "unavailable"),
])
def test_fixed_rulings(app, data_dir, config_dir, raw, ids, state):
    sid = open_session(app)
    ref = upload_source(app, sid, "x.csv", b"x,y\n2.5,2.5\n")["ref"]
    draft = handoff("独立记录 [[p1]]。\n\n数值 2.5。条件未核。仅含已完成记录。 [[p1]]",
                    dict(kind="text", label="独立说明", block="b1"),
                    dict(kind="text", label="范围", block="b2"))
    app.transport.steps[:] = [
        lambda _: tool("two", "run_analysis", mode="method", method="transform.table@1",
                       inputs=[dict(name="t", ref=ref)], args=dict(input="t", steps=[dict(op="select", columns=["x", "y"])])),
        lambda _: final(draft), lambda _: final(raw)]
    run = submit_request(app, sid, "说明两项记录范围")
    assert run["calls"] == 3 and run["executions"] == 1
    answer = request_answer(app, sid, run["request_id"])
    assert answer["review"]["state"] == state
    assert [b["id"] for b in answer["blocks"]] == ids
    assert "另写结论" not in answer["body"]
    if ids != BOTH:
        assert answer["delivery"] != "full"
    if state == "partial":
        assert answer["delivery"] == "partial" and "未收到审核结论" in answer["body"]
    if ids == BOTH and '"limit"' in raw:
        assert answer["blocks"][1]["text"] == "仅含已完成记录。"
    cold = create_app(data_dir, config_dir)
    assert request_answer(cold, sid, run["request_id"])["body"] == answer["body"]
    if ids:
        rid = save_report(app, command(app, sid, run["answer_id"]))["report_id"]
        saved = report_detail(cold, rid)["content"]
        assert len(saved["blocks"]) == len(ids)
        exported = report_export(cold, rid, "md")["data"].decode()
        assert ("独立记录" in exported) == ("b1" in ids)
        assert ("已完成记录" in exported) == ("b2" in ids)

@pytest.mark.parametrize("queue", ["ordered", "move", "priority"])
def test_review_report_is_only_a_prior_comparison_on_same_version(app, monkeypatch, queue):
    from data_kratos.runtime import api as runtime
    from test_v06_model import sample
    from data_kratos.publication.api import prepare_candidate, review_messages
    from data_kratos.runtime.api import replace_source_version, revoke_source
    from data_kratos.storage.api import read_attempt

    sid = open_session(app)
    raw = sample().to_csv(index=False).encode()
    src = upload_source(app, sid, "train.csv", raw)
    packets = []

    def review(body):
        scope = json.loads(body["messages"][-1]["content"])
        packets.append(scope)
        return final(json.dumps(dict(keep=scope["review_index"]["expected"], missing=[])))

    def steps(ref, split):
        params = dict(input="t", name="同名", task="regression", target="amount", features=["x"],
                      entity="id", candidates=["ols"], split=split)
        return [
            lambda _: tool("fit", "run_analysis", mode="method", method="model.train@1",
                           inputs=[dict(name="t", ref=ref)], args=params),
            lambda _: final(handoff("本次模型 [[p4]]", dict(kind="summary", ref="p4"))), review]

    app.transport.steps[:] = steps(src["ref"], "entity")
    first = submit_request(app, sid, "比较 A")
    assert first["review"] == "passed"
    with monkeypatch.context() as hold:
        hold.setattr(runtime, "_wake", lambda *_: None)
        b, c = [runtime.start_request(app, sid, q) for q in ("比较 B", "比较 C")]
        if queue == "move":
            runtime.reorder_request(app, sid, c["attempt_id"], "move", [b["attempt_id"], c["attempt_id"]], 1)
        elif queue == "priority":
            runtime.prioritize_request(app, sid, c["attempt_id"], "priority")
    tail = [b, c] if queue == "ordered" else [c, b]
    app.transport.steps[:] = steps(src["ref"], "row") + steps(src["ref"], "entity")
    final_id = tail[-1]["request_id"]
    turn = submit_request(app, sid, "比较 C" if queue == "ordered" else "比较 B", request_id=final_id)
    assert turn["review"] == "passed" and len(packets) == 3
    attempts = [t["attempt_id"] for t in [first, *tail]]
    refs = [request_answer(app, sid, t["request_id"])["products"][0] for t in [first, *tail]]
    assert len(set(refs)) == 3
    prior, = [v for v in packets[1]["evidence"] if v.get("reused")]
    assert prior["ref"] == refs[0] and prior["stats"]["split"] == "entity"
    assert not prior["used_by"] and not prior["cited"]
    assert all(refs[0] not in v["parents"] for v in packets[1]["evidence"])
    rebuilt = []
    for aid in attempts:
        attempt = read_attempt(app.store, aid)
        candidate = prepare_candidate(app.store, sid, attempt)
        rebuilt.append(json.loads(review_messages(app.store, sid, candidate, attempt)[-1]["content"]))

    def previous(batch):
        return [[v["ref"] for v in item["evidence"] if v.get("reused")] for item in batch]

    expected = [[], [refs[0]], [refs[1]]]
    assert (previous(packets), previous(rebuilt)) == (expected, expected)
    assert [x["evidence"] for x in rebuilt] == [x["evidence"] for x in packets]
    version = replace_source_version(app, sid, "train", "train.csv", raw, 1)
    revoke_source(app, sid, src["ref"])
    app.transport.steps[:] = steps(version["ref"], "entity")
    assert submit_request(app, sid, "比较新版")["review"] == "passed"
    assert not any(v.get("reused") for v in packets[-1]["evidence"])


def test_independent_displays_do_not_prove_coverage_of_unbound_text(app):
    from test_v08_publication import _display_pair

    _, answer, (review,) = _display_pair(app, '[[p1:table]]\n["public"]\n\n[[p2:table]]\n["public"]')
    assert len(review["candidate"]) == 2 and answer["delivery"] == "unknown"
    assert "internal" not in answer["body"]
    assert all(f"| {v} |" in answer["body"] for v in (1, 2))

@pytest.mark.parametrize("question,method,params", [
    ("按唯一订单去重", "aggregate.groups@1", dict(group_by=[], aggregations=[dict(name="n", op="SIZE")])),
    ("加总标价", "aggregate.groups@1", dict(group_by=[], aggregations=[dict(name="s", op="SUM", column="paid")])),
    ("按客户算均值", "aggregate.groups@1", dict(group_by=[], aggregations=[dict(name="m", op="MEAN", column="paid")])),
    ("只要汇总", "transform.table@1", dict(steps=[dict(op="select", columns=["id", "paid"])])),
])
def test_unavailable_review_does_not_authorize_table_on_arithmetic_alone(app, data_dir, config_dir,
                                                                        question, method, params):
    sid = open_session(app)
    ref = upload_source(app, sid, "x.csv", b"id,paid,list_price\n1,8,20\n1,12,12\n2,0,0\n")["ref"]
    app.transport.steps[:] = [
        lambda _: tool("calc", "run_analysis", mode="method", method=method,
                       inputs=[dict(name="t", ref=ref)], args=dict(input="t", **params)),
        lambda _: final(handoff("候选 [[p1]]", dict(kind="table", ref="p1"))),
        lambda _: final("{")]
    turn = submit_request(app, sid, question)
    assert turn["calls"] == 3 and turn["executions"] == 1
    answer = request_answer(create_app(data_dir, config_dir), sid, turn["request_id"])
    assert answer["status"] == "review_incomplete" and answer["delivery"] == "none"
    assert not answer["products"] and not answer["blocks"] and not answer["citations"]
    assert "业务口径和披露范围" in answer["body"] and "候选" not in answer["body"]


@pytest.mark.parametrize("kind", ["text", "file", "table", "summary", "value"])
@pytest.mark.parametrize("required,linked,first", [
    (False, True, A), (True, True, A), (False, False, A), (True, False, A),
    (False, True, dict(A, action="limit", text="待核说法。")),
    (False, False, dict(A, action="limit", text="待核说法。")),
])
def test_linked_withdrawal_across_subjects(app, data_dir, config_dir, kind, required, linked, first):
    from data_kratos.clients.web import Web

    sid = open_session(app)
    raw = b"x,y\n1,3\n2,4\n"
    inputs = [dict(name="t", ref=upload_source(app, sid, "sample.csv", raw)["ref"])]
    items = [dict(kind="text", block="b1"), dict(kind="text", block="b2")]
    body = "待核说法。\n\n独立观察。"
    if kind == "text":
        body += "\n\n已否定说法。"
        items.append(dict(kind="text", block="b3", required=required))
    else:
        items.append(dict(kind=kind, ref="p1", required=required))
    if kind == "file":
        items[-1]["format"] = "json"
        items.append(dict(kind="file", ref="p1", format="csv"))
        calc = dict(mode="export", formats=["json", "csv"])
    elif kind == "value":
        calc = dict(mode="python", code="emit_value('total', int(data('t')['x'].sum()))")
    elif kind == "summary":
        calc = dict(mode="method", method="rank.top@1",
                    args=dict(input="t", sort_by="x", direction="asc", n=1, columns=["x", "y"]))
    else:
        calc = dict(mode="method", method="transform.table@1",
                    args=dict(input="t", steps=[dict(op="select", columns=["x"])]))

    def review(packet):
        scope = json.loads(packet["messages"][-1]["content"])
        assert scope["review_index"]["expected"] == ["b1", "b2", "b3"] + (["b4"] if kind == "file" else [])
        if kind != "text":
            assert ("file" if kind == "file" else "result") in scope["candidate"][2]
        target = dict(DROP, id="b3")
        if linked:
            target["also_affects"] = ["b1"]
        return final(ruling(first, B, target, *([dict(id="b4", action="keep")] if kind == "file" else [])))

    app.transport.steps[:] = [
        lambda _: tool("calc", "run_analysis", inputs=inputs, **calc),
        lambda _: final(handoff(body, *items)), review]
    run = submit_request(app, sid, "核对两项说明和所附成果。")
    assert run["calls"] == 3 and run["review"] == "passed"
    answer = request_answer(app, sid, run["request_id"])
    rid = save_report(app, command(app, sid, answer["answer_id"]))["report_id"]
    cold = create_app(data_dir, config_dir)
    assert request_answer(cold, sid, run["request_id"]) == answer
    report = report_detail(cold, rid)["content"]
    md = report_export(cold, rid, "md")["data"].decode()
    if kind == "file":
        [view] = answer["product_views"]
        assert [f["format"] for f in view["files"]] == ["csv"]
        url = f"/api/sessions/{sid}/results/{view['ref']}/files/"
        query = {"answer_id": [answer["answer_id"]]}
        web = Web(cold)
        assert web.handle("GET", url + "json", query, b"")[0] == 404
        status, data, _ = web.handle("GET", url + "csv", query, b"")
        assert status == 200 and data.decode("utf-8-sig").splitlines() == raw.decode().splitlines()
    else:
        assert not answer["products"]
    assert [b["id"] for b in answer["blocks"]] == (["b2"] if linked else BOTH)
    assert [i["state"] for i in answer["items"]] == [
        "missing" if linked else "delivered", "delivered", "missing", *(["delivered"] if kind == "file" else [])]
    assert answer["delivery"] == ("partial" if required or linked else "full")
    for text in (answer["body"], md, str(report["blocks"])):
        assert "独立观察" in text and "已否定说法" not in text
        assert ("待核说法" in text) == (not linked)


@pytest.mark.parametrize("actions", [
    (A, B, DROP), (DROP, A, B), (A, A), (A, dict(CUT, cell="E1")),
    (A, dict(id="b2", action="limit", cell="E1", also_affects=["b3"]), dict(id="b3", action="keep")),
    (A, B, dict(DROP, also_affects=["b3"]), dict(id="b3", action="keep")),
    (dict(id="b3", action="keep"), dict(DROP, also_affects=["b3"]), B, A),
])
def test_partial_conflict_and_omission_keep_independent_answer(app, data_dir, config_dir, actions):
    from data_kratos.storage.api import read_attempt

    sid = open_session(app)
    ref = upload_source(app, sid, "x.csv", b"x\n1\n")["ref"]
    items = [dict(kind="text", block=f"b{i}") for i in (1, 2, 3)]
    draft = handoff("独立记录。\n\n仅含已完成记录。[[p1]]\n\n遗漏说明。", *items)
    app.transport.steps[:] = [
        lambda _: tool("calc", "run_analysis", mode="method", method="transform.table@1",
                       inputs=[dict(name="t", ref=ref)], args=dict(input="t", steps=[dict(op="select", columns=["x"])])),
        lambda _: final(draft), lambda _: final(ruling(*actions))]
    run = submit_request(app, sid, "交三项说明。")
    cold = create_app(data_dir, config_dir)
    stored = request_answer(cold, sid, run["request_id"])
    assert run["calls"] == 3 and run["review"] == "partial"
    review = read_attempt(app.store, run["attempt_id"])["facts"]["review"]
    assert review["missing_rulings"] == ["b2", "b3"]
    assert stored["delivery"] == "partial" and "未收到审核结论" in stored["body"]
    assert [b["text"] for b in stored["blocks"]] == ["独立记录。"]
    assert [i["state"] for i in stored["items"]] == ["delivered", "missing", "missing"]
    assert not stored["products"] and not stored["citations"]
    rid = save_report(app, command(app, sid, stored["answer_id"]))["report_id"]
    assert [b["id"] for b in report_detail(cold, rid)["content"]["blocks"]] == ["b1"]
    md = report_export(cold, rid, "md")["data"].decode()
    assert "独立记录" in md and "仅含已完成记录" not in md and "遗漏说明" not in md
