"""Direct checks for revision evidence, registered facts and actual coverage."""
import json
import sys
import warnings

import pandas as pd
import pytest

from conftest import final, handoff, tool
from data_kratos.analysis import _highs, _quality
from data_kratos.contracts.observations import inline_facts
from data_kratos.publication._facts import retained_sentence
from data_kratos.runtime.api import open_session, submit_request, upload_source


def test_worker_solver_preserves_limits_and_other_warnings():
    original = {"mip_rel_gap": 0.0, "time_limit": 2}

    def solver(*, options):
        warnings.warn("iteration limit", RuntimeWarning)
        return options

    with pytest.warns(RuntimeWarning, match="iteration limit"):
        options = _highs.solve(solver, options=original)
    assert original == {"mip_rel_gap": 0.0, "time_limit": 2}
    assert options == (original | {"threads": 1} if sys.platform == "win32" else original)


@pytest.mark.parametrize("explicit", [None, "model_report", "recourse"])
@pytest.mark.parametrize("change,expected", [({"signal": "s"}, True), ({"cost": 9, "signal": "s"}, False),
                                             ({"signal": "s", "demand": "other"}, False), ({}, False)])
def test_previous_policy_is_only_a_comparison(app, change, expected, explicit):
    sid = open_session(app)
    src = upload_source(app, sid, "scenarios.csv", b"d,p,s,other\n60,0.25,0,60\n100,0.5,0,100\n160,0.25,1,160\n")
    packets = []

    def review(body):
        w = json.loads(body["messages"][-1]["content"])
        packets.append(w)
        return final(json.dumps(dict(keep=w["review_index"]["expected"], missing=[])))

    for i, options in enumerate([{}, change]):
        args = dict(input="t", demand="d", probability="p", cost=10, extra=12, capacity=80, price=18, salvage=2)
        body = "策略 [[p2]] 与指标 [[p5]]"
        if i and explicit:
            prior = next(v["ref"] for v in packets[0]["evidence"] if v["ref"].endswith(":" + explicit))
            body += f"。前次 [{prior}]"
        app.transport.steps[:] = [
            lambda _: tool("solve", "run_analysis", mode="method", method="plan.recourse@1",
                           inputs=[dict(name="t", ref=src["ref"])], args=args | options),
            lambda _: final(handoff(body, dict(kind="table", ref="p2"),
                                    dict(kind="summary", ref="p5"))), review]
        assert submit_request(app, sid, f"策略 {i}")["review"] == "passed"
    old = [v for v in packets[1]["evidence"] if v.get("reused")]
    assert len(old) == (2 if expected else int(bool(explicit)))
    assert [v["ref"] for v in old if v["cited"]] == ([prior] if explicit else [])
    assert all(not v["used_by"] for v in old if not v["cited"])
    if expected:
        assert any(v.get("stats", {}).get("information") == "d" for v in old)
        assert any(v["kind"] == "table" for v in old)
        assert not {v["ref"] for v in old}.intersection(p for v in packets[1]["evidence"] for p in v["parents"])
    assert packets[1]["executions"][0]["model_basis"]["parameters"]["cost"] == options.get("cost", 10)


@pytest.mark.parametrize("units,expected", [
    ({"d": "件", "p": "概率"}, True),
    ({"d": "件"}, True),
    ({"d": "箱"}, False),
    ({"d": "件", "p": "百分数"}, False),
    ({}, False),
])
def test_policy_revision_compares_units_not_request_ids(app, units, expected):
    sid = open_session(app)
    src = upload_source(app, sid, "input.csv", b"d,p,s\n60,0.5,1\n120,0.5,1\n")
    packets = []

    def review(body):
        w = json.loads(body["messages"][-1]["content"])
        packets.append(w)
        return final(json.dumps(dict(keep=w["review_index"]["expected"], missing=[])))

    for i, declared in enumerate([{"d": "件", "p": "概率"}, units]):
        args = dict(input="t", demand="d", probability="p", cost=10, extra=12, capacity=80, price=18, salvage=2)
        if i:
            args["signal"] = "s"
        app.transport.steps[:] = [
            lambda _: tool("solve", "run_analysis", mode="method", method="plan.recourse@1",
                           inputs=[dict(name="t", ref=src["ref"], source_units=declared)], args=args),
            lambda _: final(handoff("策略 [[p2]] 与指标 [[p5]]", dict(kind="table", ref="p2"),
                                    dict(kind="summary", ref="p5"))), review]
        assert submit_request(app, sid, f"求解 {i}，单位 {declared}")["review"] == "passed"
    old = [v for v in packets[1]["evidence"] if v.get("reused")]
    assert len(old) == (2 if expected else 0)
    assert all(not v["cited"] and not v["used_by"] for v in old)


def test_distinct_projection_keeps_source_and_counts_groups():
    frame = pd.DataFrame({"id": [1, 1, 1, 1, 2], "v": [1, 1, 2, 1, 2]})
    before = frame.copy()
    _, s, _ = _quality.records({"keys": ["id"]}, frame, {})
    assert (s["exact_duplicates"], s["exact_groups"], s["distinct_rows"], s["duplicate_keys"]) == (2, 1, 3, 3)
    assert "预计保留 3 行" in inline_facts({"stats": s}, {})["distinct"]
    pd.testing.assert_frame_equal(frame, before)


@pytest.mark.parametrize("body,excerpt,expected", [
    ("- **剩余三行**。未核分类。", "**剩余三行**。", "- **剩余三行**。"),
    ("- **三行**（不含退货）", "**三行**", ""),
    ("1. 不含退货。", "含退货。", ""),
    ("- 只含三行。\n- 只含三行。", "只含三行。", ""),
    ("-3.5 万。", "3.5 万。", ""),
    ("- 若有效，余三行。", "余三行。", ""),
    ("- 余三行 [[p1]]。", "余三行。", ""),
])
def test_list_extract(body, excerpt, expected):
    assert retained_sentence(body, excerpt) == expected


def test_sum_per_input_row_and_top_table():
    from data_kratos.analysis import _aggregate, _transform
    f = pd.DataFrame(dict(g=list("aaabc"), x=[6, None, 3, None, 3]))
    specs = [dict(op=k, column="x", name=k) for k in ["SUM_PER_ROW", "COUNT", "MEAN"]] + [dict(op="SIZE", name="n")]
    args = _aggregate.validate(dict(input="t", group_by=["g"], aggregations=specs), {"t": f})
    table, _, effects = _aggregate.aggregate(args, f, {"ref": "t"})
    assert table.values.tolist() == [["a", 3, 2, 4.5, 3], ["b", None, 0, None, 1], ["c", 3, 1, 3, 1]]
    assert effects["groups"][0]["aggregations"]["SUM_PER_ROW"]["denominator"] == 3
    for ties, names in [(False, ["a"]), (True, ["a", "c"])]:
        key = dict(column="SUM_PER_ROW", direction="desc", nulls="last")
        sort = dict(op="sort", keys=[key], limit=1, ties=ties)
        options = _transform.validate(dict(input="t", steps=[sort]), {"t": table})
        result, _, trace = _transform.transform(options, table, {"ref": "t"})
        assert list(result["g"]) == names
        assert trace["output_input_rows"] == ([1, 3] if ties else [1])


def test_union_and_known_contributions():
    from data_kratos.analysis import _contribution
    frame = pd.DataFrame(dict(key=list("abcdeabdf"), period=list("aaaaabbbb"), x=[1, 2, 3, 4, None, 3, 2, 3, 2]))
    args = dict(input="t", dimension="key", category_column="period", category_a="a", category_b="b",
                metric_column="x", aggregation="sum")
    _, stats, _ = _contribution.decompose(args, frame, {"ref": "t"})
    assert stats["members"] == dict(union=6, both=3, only_a=2, only_b=1, positive=2, negative=2,
                                    zero=1, unknown=1, net=0, absolute=8, residual=0)
    assert stats["total_change"] == 0


def test_event_offsets_and_label_check():
    from data_kratos.analysis import _features
    f = pd.DataFrame({"start": ["2020-01-02"] * 4, "day": ["2020-01-01", "2020-01-02", "2020-01-04", None],
                      "flag": ["before", "after", "before", "after"]})
    rule = dict(op="relative_day", name="offset", column="day", event="start",
                label="flag", before="before", since="after")
    args = _features.validate(dict(input="t", formulas=[rule]), {"t": f})
    result, stats, effects = _features.derive(args, f, {"ref": "t"})
    assert result.offset.tolist() == [-1, 0, 2, None]
    assert effects["offset"]["mismatched"] == [3]
    assert effects["offset"]["unknown_rows"] == [4]
    assert stats["formulas"][0]["mismatched"] == 1


@pytest.mark.parametrize("positive,labels", [(0, [1, 0]), ("no", ["no", "yes"])])
def test_class_role_is_attached_on_read_only(positive, labels):
    from data_kratos.contracts.observations import model_observations
    scores = dict(n=3, accuracy=1, macro_f1=None, classes=[dict(label=k, f1=None) for k in labels])
    stats = dict(task="classification", classes=labels, positive=positive, prediction=scores, baseline=scores,
                 train=8, holdout=3, split_options={}, excluded_by_role={}, unknown={}, unlabelled=0)
    shown = model_observations(stats)
    for row in shown["prediction"]["classes"]:
        assert row["role"] == ("正类" if row["label"] == positive else "负类")
        assert row["f1"] is None
    assert "role" not in scores["classes"][0]
    assert "macro_f1" in inline_facts({"stats": stats}, {})["metrics"]


def test_metrics_table_has_intact_last_row_and_single_citation(app, data_dir, config_dir):
    from data_kratos.app import create_app
    from data_kratos.read.api import request_answer
    from test_v06_model import sample

    sid = open_session(app)
    src = upload_source(app, sid, "cases.csv", sample().to_csv(index=False).encode())

    def review(body):
        w = json.loads(body["messages"][-1]["content"])
        return final(json.dumps(dict(keep=w["review_index"]["expected"], missing=[])))

    app.transport.steps[:] = [
        lambda _: tool("fit", "run_analysis", mode="method", method="model.train@1",
                       inputs=[dict(name="t", ref=src["ref"])],
                       args=dict(input="t", task="regression", features=["x"], target="amount",
                                 candidates=["ols"], entity="id", split="entity")),
        lambda _: final(handoff("[[p4:metrics]]", dict(kind="summary", ref="p4"))), review]
    turn = submit_request(app, sid, "对照基准和模型的误差")
    answer = request_answer(create_app(data_dir, config_dir), sid, turn["request_id"])
    assert answer["delivery"] == "full" and len(answer["citations"]) == 1
    assert "| mae |" in answer["body"] and answer["body"].strip().endswith("|")


@pytest.mark.parametrize("ties", [False, True])
def test_sort_limit_preserves_precision_and_null_order(ties):
    from data_kratos.analysis import _transform
    f = pd.DataFrame({"v": [1, None, 1.000000000001, 1.000000000001, None]})
    for nulls, indices in [("first", [2, 5]), ("last", [3, 4])]:
        key = dict(column="v", direction="desc", nulls=nulls)
        args = dict(input="t", steps=[dict(op="sort", keys=[key], limit=1, ties=ties)])
        _, _, effects = _transform.transform(_transform.validate(args, {"t": f}), f, {"ref": "t"})
        assert effects["output_input_rows"] == (indices if ties else indices[:1])


def test_withdrawal_cannot_leave_a_bare_summary_as_proof(app):
    from data_kratos.read.api import request_answer
    sid = open_session(app)
    ref = upload_source(app, sid, "data.csv", b"item\nA\nA\nB\n")["ref"]
    body = "[[p1]]\n\n有三行。\n\n- **预计保留两行**。未核对象。"
    verdict = dict(verdicts=[dict(id="b1", action="keep"),
                             dict(id="b2", action="remove", reason="本段没有独立引用"),
                             dict(id="b3", action="limit", text="**预计保留两行**。")], missing=[])
    app.transport.steps[:] = [
        lambda _: tool("records", "run_analysis", mode="method", method="profile.records@1",
                       inputs=[dict(name="t", ref=ref)], args=dict(input="t")),
        lambda _: final(handoff(body, dict(kind="summary", ref="p1"))),
        lambda _: final(json.dumps(verdict))]
    turn = submit_request(app, sid, "核行数和整行判重")
    answer = request_answer(app, sid, turn["request_id"])
    assert answer["delivery"] == "unknown" and "- **预计保留两行**。" in answer["body"]
    assert "有三行" not in answer["body"] and "未核对象" not in answer["body"]


def test_cited_product_uses_registered_title_not_secondary_claim(app, data_dir, config_dir):
    from data_kratos.app import create_app
    from data_kratos.read.api import request_answer

    sid = open_session(app)
    ref = upload_source(app, sid, "data.csv", b"item\nA\nA\nB\n")["ref"]
    body = handoff("[[p1:distinct]]", dict(kind="summary", ref="p1", label="总量 1+1=3"))
    app.transport.steps[:] = [
        lambda _: tool("profile", "run_analysis", mode="method", method="profile.records@1",
                       inputs=[dict(name="t", ref=ref)], args=dict(input="t")),
        lambda _: final(body),
        lambda _: final(json.dumps(dict(keep=["b1"], missing=[])))]
    turn = submit_request(app, sid, "核行数和整行判重")
    answer = request_answer(create_app(data_dir, config_dir), sid, turn["request_id"])
    assert answer["delivery"] == "full" and "预计保留 2 行" in answer["body"]
    assert answer["items"][0]["label"] == "重复与时间覆盖检查"


def test_multiclass_cannot_acquire_binary_roles():
    from data_kratos.contracts.observations import model_observations
    labels = ["left", "right", "other"]
    score = dict(n=3, classes=[dict(label=l, f1=None) for l in labels])
    stats = dict(task="classification", classes=labels, prediction=score, baseline=score,
                 train=8, holdout=3, split_options={}, excluded_by_role={}, unknown={}, unlabelled=0)
    assert model_observations(stats)["prediction"] == score
