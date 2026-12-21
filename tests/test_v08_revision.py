"""05B independent review regressions."""
import json

import pandas as pd
import pytest

from conftest import final, handoff, tool
from data_kratos.analysis import _features
from data_kratos.read.api import stage_of
from data_kratos.runtime.api import open_session, submit_request, upload_source
from data_kratos.sources.read_api import table_overview
from test_v06_model import run, sample


def fit_args(**kw):
    return dict(input="t", name="重复名称", task="regression", target="amount", features=["x"],
                entity="id", candidates=["ols"], split="row") | kw


@pytest.mark.parametrize("change", ["parent", "twice", "window", "split", "entity"])
def test_review_training_identity(app, change):
    sid = open_session(app)
    ref = upload_source(app, sid, "rows.csv", sample().to_csv(index=False).encode())["ref"]
    packets = []

    def review(body):
        scope = json.loads(body["messages"][-1]["content"])
        packets.append(scope)
        return final(json.dumps(dict(keep=scope["review_index"]["expected"], missing=[])))

    def train(source, **kw):
        return lambda _: tool("fit"+kw.get("split", "row"), "run_analysis", mode="method",
                              method="model.train@1", inputs=[dict(name="t", ref=source)], args=fit_args(**kw))

    def answer(text):
        return [lambda _: final(handoff(text, dict(kind="summary", ref="p4"))), review]

    if change == "parent":
        def filtered(i):
            result = run(app, sid, "derive.features@1", {"t": ref}, input="t", formulas=[
                dict(op="bin", column="x", name="band", cuts=[i], labels=["a", "b"])])
            return next(v["ref"] for v in result.values() if v["kind"] == "table")
        a, b = filtered(0), filtered(1)
    else:
        a = b = ref
    app.transport.steps[:] = [train(a, split="entity" if change == "entity" else "row"), *answer("首次 [[p4]]")]
    assert submit_request(app, sid, "第一次")["review"] == "passed"
    app.transport.steps[:] = [train(b, **({"window": "两周"} if change == "window" else {"split": "entity"}))]
    if change == "entity":
        app.transport.steps[:] = [train(b, split="entity", entity="y")]
    if change == "twice":
        app.transport.steps.append(train(b))
    app.transport.steps.extend(answer("两次 [[p4]] [[p8]]" if change == "twice" else "本次 [[p4]]"))
    assert submit_request(app, sid, "修订")["review"] == "passed"
    assert len(packets) == 2
    previous = [v for v in packets[-1]["evidence"] if v.get("reused") and v["ref"].endswith(":model_report")]
    assert len(previous) == int(change == "split")


def test_compare_registered_models(app):
    sid = open_session(app)
    ref = upload_source(app, sid, "rows.csv", sample().to_csv(index=False).encode())["ref"]
    def train(seed, algo):
        return run(app, sid, "model.train@1", {"t": ref}, **fit_args(seed=seed, candidates=[algo]))
    a, b, c = train(42, "ols"), train(42, "ridge"), train(43, "ridge")
    for other, comparable in [(b, True), (c, False)]:
        result = run(app, sid, "model.explain@1", {"a": a["predictions"]["ref"], "b": other["predictions"]["ref"]},
                     input="a", metrics=True)
        facts = result["model_report"]["stats"]
        assert not facts["fits"] and facts["comparable"] is comparable
        assert result["metrics"]["kind"] == "table"
        metrics = result["metrics"]
        values = [dict(zip(metrics["columns"], row, strict=True)) for row in metrics["preview"]]
        assert [row["mae"] for row in values] == [
            record["model_report"]["stats"][role]["mae"] for record in (a, other) for role in ("prediction", "baseline")]
        assert facts["versions"] == [r["model_report"]["stats"]["version"] for r in (a, other)]


def test_score_alignment_and_class_roles():
    from data_kratos.analysis._prediction import evaluate, registered_metrics
    f = pd.DataFrame(dict(row=[1, 2, 3], identity=[7, 8, 7], actual=[0, 1, None]))
    score = evaluate([0, 1], [1, 1], [1, 0])
    report = dict(prediction=score, baseline=score, holdout=3, train=6, excluded_by_role={}, split_options={},
                  split="row", training_source="source:s:v1", target="x", task="classification", classes=[1, 0],
                  positive=0, version="v1", baseline_rule="训练众数")
    def compare(other, **diff):
        return registered_metrics({"a": f, "b": other}, {"a": report, "b": dict(report, version="v2", **diff)}, "a")
    _, stats, tables = compare(f.iloc[::-1])
    assert stats["comparable"]
    positive = tables["metrics"].query("class_role == '正类'")
    assert len(positive) == 4 and set(positive.label) == {0}
    assert positive.precision.isna().all() and positive.predicted_counts.tolist() == [[1, 0]] * 4
    assert not compare(f.assign(actual=[1, 0, None]))[1]["comparable"]
    assert not compare(f.assign(identity=[4, 8, 7]))[1]["comparable"]
    assert not compare(f, positive=1)[1]["comparable"]
    assert not compare(f, training_source="source:s:v2")[1]["comparable"]


def test_excel_date_and_explicit_midnight(app):
    from io import BytesIO
    from openpyxl import Workbook
    from openpyxl.styles.numbers import BUILTIN_FORMATS
    from data_kratos.evidence.read_api import read_ref

    book = Workbook()
    sheet = book.active
    sheet.append(["stamp", "event", "flag"])
    for value, fmt in [(44562, 14), (44562, 22), (44562.25, 14)]:
        sheet.append([value, 44562.5, "after"])
        sheet.cell(sheet.max_row, 1).number_format = BUILTIN_FORMATS[fmt]
        sheet.cell(sheet.max_row, 2).number_format = BUILTIN_FORMATS[22]
    buf = BytesIO()
    book.save(buf)
    sid = open_session(app)
    src = upload_source(app, sid, "dates.xlsx", buf.getvalue())
    rules = [dict(op="relative_day", basis=k, name=k, column="stamp", event="event",
                  label="flag", before="before", since="after") for k in ("order", "elapsed", "calendar")]
    result = run(app, sid, "derive.features@1", {"t": src["ref"]}, formulas=rules)
    rows = read_ref(app.store, sid, result["features"]["ref"])["data"]["rows"]
    assert [r[2:] for r in rows] == [["after", None, None, 0], ["after", -1, -0.5, 0], ["after", -1, -0.25, 0]]
    effects = read_ref(app.store, sid, result["features_effects"]["ref"])["data"]["effects"]
    assert effects["order"]["mismatched"] == [2, 3] and effects["elapsed"]["unchecked"] == [1]
    original = result["features"]["ref"]
    second = dict(rules[1], name="again")
    reread = run(app, sid, "derive.features@1", {"t": original}, formulas=[second])
    assert [r[-1] for r in reread["features"]["preview"]] == [None, -0.5, -0.25]
    moved = run(app, sid, "transform.table@1", {"t": original}, steps=[
        dict(op="sort", keys=[dict(column="stamp", direction="desc")]),
        dict(op="rename", columns={"stamp":"moved"})])
    changed = next(r["ref"] for r in moved.values() if r["kind"] == "table")
    ordered = run(app, sid, "derive.features@1", {"t": changed}, formulas=[dict(second, column="moved")])
    assert [r[-1] for r in ordered["features"]["preview"]] == [-0.25, None, -0.5]


def test_event_instants_are_not_calendar_dates():
    frame = pd.DataFrame({"e": ["2021-01-01 12:00"] * 5,
                          "r": ["2021-01-01 10:00", "2021-01-01 12:00", "2021-01-02 00:00", "2021-01-01", None],
                          "flag": ["before", "after", "before", "before", "after"]})
    rule = dict(op="relative_day", name="delta", column="r", event="e", basis="elapsed",
                label="flag", before="before", since="after")
    args = _features.validate(dict(input="t", formulas=[rule]), {"t": frame})
    result, stats, effects = _features.derive(args, frame, {"ref": "t"})
    assert result.delta.tolist() == [-2 / 24, 0, 0.5, None, None]
    assert effects["delta"]["unchecked"] == [4, 5]
    assert effects["delta"]["mismatched"] == [3]
    assert effects["delta"]["simultaneous"] == [2]
    assert "采集截止" in str(stats["limits"])
    assert result.flag.equals(frame.flag)
    order = dict(rule, basis="order")
    assert _features.derive(dict(formulas=[order]), frame, {"ref": "t"})[0].delta.tolist() == [-1, 0, 1, None, None]
    dates = dict(rule, basis="calendar")
    assert _features.derive(dict(formulas=[dates]), frame, {"ref": "t"})[0].delta.tolist() == [0, 0, 1, 0, None]


@pytest.mark.parametrize("signal,expected", [({}, False), ({"merged_ranges": ["A1:B2"]}, True),
    ({"sum_matches": [[5,"x"]]}, True), ({"sum_matches": [[2,"x"]]}, False),
    ({"missing_formula_cells": ["A1"]}, True)])
def test_layout_signal(signal, expected):
    layout = dict(coordinate_scope="bounded", merges_unchecked=True, **signal)
    record = dict(format="xlsx", row_count=5, columns=[], table_info=dict(layout=layout))
    assert table_overview(record)["overview"].get("check_layout", False) is expected
    assert layout["merges_unchecked"]


@pytest.mark.parametrize("review,stage", [("passed","processing"), ("partial","processing"),
    ("running","reviewing"), ("failed","review_failed"), (None,"computed")])
def test_post_review_stage(review, stage):
    facts = {"review": {"state": review}, "last_execution": "completed"}
    assert stage_of(dict(state="running", facts=facts)) == stage
    for state in ("committed", "stopped", "failed", "queued"):
        assert stage_of(dict(state=state, facts=facts)) == state
