import numpy as np
import pandas as pd
import pytest

from data_kratos.analysis import _model_methods as mm, _prediction as p
from data_kratos.contracts.errors import Denied
from data_kratos.evidence.read_api import read_model
from data_kratos.runtime import _tools, api


def run(app, sid, method, inputs, **args):
    attempt = dict(session_id=sid, attempt_id="att_test", request_id="req_test", facts={}, question="")
    packet = _tools.run_analysis(
        app,
        attempt,
        dict(mode="method", method=method, inputs=[dict(name=k, ref=v) for k, v in inputs.items()], args=args),
        "call_test",
    )
    assert packet["status"] == "completed", packet
    return {v["ref"].split(":")[-1]: v for v in packet["results"]}


def sample():
    rng = np.random.default_rng(23)
    i = np.arange(160)
    return pd.DataFrame(
        dict(
            id=i // 4,
            t=pd.date_range("2024-01-01", periods=80).repeat(2),
            x=rng.normal(size=160),
            g=np.where(i < 120, "A", "B"),
            y=i % 3,
            amount=i + 1,
        )
    )


@pytest.mark.parametrize("split", ["row", "entity", "time", "future_new"])
@pytest.mark.parametrize("task", ["classification", "regression"])
def test_holdout(split, task):
    f = sample()
    cls = task == "classification"
    a = dict(
        task=task,
        split=split,
        entity="id",
        time="t",
        cutoff="2024-03-01",
        target="y" if cls else "amount",
        features=["x", "g"],
        categorical=["g"],
        cv=2,
        candidates=["logistic" if cls else "ridge"],
    )
    state, stats, tables = p.train(f, a, {"fits": 0})
    tr = np.array(state["train_rows"]) - 1
    te = tables["predictions"]
    if split in ("time", "future_new"):
        assert max(tr) < 120 <= min(te.index)
        assert stats["unknown"] == {"g": 40}
        f.loc[120:, "x"] = 1e9
        assert p.train(f, a, {"fits": 0})[0]["space"] == state["space"]
    if split in ("entity", "future_new"):
        assert not set(f.id[tr]).intersection(f.id[te.index])
    if cls:
        assert stats["prediction"]["accuracy"] == (te.actual == te.prediction).mean()
    else:
        assert stats["prediction"]["mae"] == pytest.approx(abs(te.actual - te.prediction).mean())
    for row in tables["folds"].itertuples():
        assert not set(row.train).intersection(row.validation)
        assert set(row.train + row.validation) <= set(tr + 1)
        assert row.space["mean"][0] == pytest.approx(f.x[np.array(row.train) - 1].mean())


def test_reuse(app):
    sid = api.open_session(app)
    ref = api.upload_source(app, sid, "train.csv", sample().to_csv(index=False).encode())["ref"]
    new = api.upload_source(app, sid, "new.csv", b"g,x\nC,1\nA,2")["ref"]
    old = run(
        app,
        sid,
        mm.TRAIN,
        dict(t=ref),
        task="regression",
        target="amount",
        features=["x", "g"],
        categorical=["g"],
        split="entity",
        entity="id",
        candidates=["ols"],
    )
    version = old["predictions"]["ref"]
    state = mm.unpack(read_model(app.store, sid, version))
    applied = run(app, sid, mm.APPLY, dict(t=new, m=version), input="t", model="m")
    assert applied["model_report"]["stats"]["fits"] == 0
    expected = p.predict(state, pd.DataFrame(dict(x=[1, 2], g=["C", "A"])))[0]
    assert [
        r[applied["predictions"]["columns"].index("prediction")] for r in applied["predictions"]["preview"]
    ] == pytest.approx(expected)
    api.revoke_source(app, sid, ref)
    with pytest.raises(Denied):
        read_model(app.store, sid, version)


def test_maturity_and_metrics():
    f = sample()
    f["end"] = f.t + pd.Timedelta(days=30)
    a = dict(
        task="regression",
        features=["x"],
        target="amount",
        time="t",
        split="time",
        mature="end",
        cutoff="2024-03-01",
        as_of="2024-04-05",
        candidates=["ols"],
    )
    state, stats, _ = p.train(f, a, {"fits": 0})
    assert max(state["train_rows"]) == 62 and stats["prediction"]["n"] == 12
    for top in (75, 125):
        s = p.evaluate([0, 0, 100, 100], [25, 25, top, top])
        assert s["mae"] == s["rmse"] == 25 and s["r2"] == 0.75 and s["predicted"] == 50 + 2 * top
    assert p.evaluate([1] * 50 + [0] * 950, [1] * 25 + [0] * 25 + [1] * 75 + [0] * 875, [1, 0])["confusion"] == [
        [25, 25],
        [75, 875],
    ]


def test_short_history_keeps_future_new_population():
    f = sample().iloc[:12].copy()
    args = dict(
        split="future_new", task="regression", features=["x"], target="amount",
        entity="id", time="t", candidates=["ols", "ridge"],
    )
    audit = {"fits": 0}
    with pytest.raises(ValueError, match="cutoff"):
        p.train(f, args, audit)
    args["cutoff"] = "2024-01-04"
    with pytest.raises(ValueError, match="3 个时间点.*cv=0"):
        p.train(f, args, audit)
    assert audit["fits"] == 0
    _, stats, tables = p.train(f, dict(args, candidates=["ridge"], cv=0), audit)
    assert stats["train"] == 6 and stats["holdout"] == 4
    assert tables["predictions"].row.tolist() == [9, 10, 11, 12]
    assert audit["fits"] == 1


def future_history():
    rows = np.arange(14)
    frame = pd.DataFrame(
        dict(id=list("ABCDEFAGHIJKLM"), x=rows, y=2 * rows, day=pd.date_range("2025-01-01", periods=14))
    )
    frame["mature"] = frame["seen"] = frame.day
    frame.loc[0, "mature"] = pd.Timestamp("2025-01-31")
    frame.loc[0, ["day", "seen"]] = frame.loc[1, "day"]
    frame.loc[6, "y"] = 22
    args = dict(
        task="regression", target="y", features=["x"], entity="id", id="id", time="day",
        mature="mature", available=dict(x="seen"), as_of="2025-02-01", cutoff="2025-01-13",
        split="future_new", candidates=["ols", "ridge"], cv=2,
    )
    return frame, args


@pytest.mark.parametrize("excluded", ["immature", "missing", "late"])
def test_folds_use_identity_history_independent_of_trainability(excluded):
    f, a = future_history()
    if excluded != "immature":
        f.loc[0, "mature"] = f.loc[0, "day"]
        if excluded == "missing":
            f.loc[0, "y"] = np.nan
        else:
            f.loc[0, "seen"] = f.loc[2, "day"]
    state, stats, tables = p.train(f, a, {"fits": 0})
    for fold in tables["folds"].itertuples():
        end = 6 if fold.fold == 1 else 9
        assert fold.train == list(range(2, end + 1))
        assert fold.validation == ([8, 9] if fold.fold == 1 else [10, 11, 12])
        x = f.x.iloc[1:end].to_numpy()
        y = f.y.iloc[1:end].to_numpy()
        z = (x - x.mean()) / x.std()
        slope = z @ (y - y.mean()) / (z @ z + (fold.candidate == 2))
        v = f.iloc[np.array(fold.validation) - 1]
        assert fold.score == pytest.approx(abs(y.mean() + slope * (v.x - x.mean()) / x.std() - v.y).mean())
    assert stats["selected"]["algorithm"] == "ols"
    assert state["rows"] == [13, 14]
    assert any(a["cutoff"] in item and a["as_of"] in item for item in stats["limits"])
    assert tables["predictions"].prediction.tolist() == pytest.approx([24 + 10 / 11, 26 + 10 / 11])
    _, _, by_time = p.train(f, dict(a, split="time"), {"fits": 0})
    assert by_time["folds"].iloc[0].validation == [7, 8, 9]
    f.loc[[0, 12, 13], "y"] = 1e8
    if excluded == "missing":
        f.loc[0, "y"] = np.nan
    assert p.train(f, a, {"fits": 0})[1]["cv"] == stats["cv"]


def test_apply_respects_frozen_feature_time_and_explains_only_valid_rows(app, monkeypatch):
    f, a = future_history()
    sid = api.open_session(app)
    old = api.upload_source(app, sid, "history.csv", f.to_csv(index=False).encode())["ref"]
    fitted = run(app, sid, mm.TRAIN, dict(t=old), **a)["predictions"]["ref"]
    new = api.upload_source(
        app, sid, "later.csv",
        b"person,value,at,known\nX,10,2025-03-01,2025-02-01\nY,99,2025-03-01,2025-03-08\n"
        b"Z,11,2025-03-01,2025-03-01\nQ,3,,2025-02-01\nW,4,2025-03-01,invalid",
    )["ref"]
    monkeypatch.setattr(p.linear_model.LinearRegression, "fit", lambda *a, **kw: pytest.fail("refit"))
    scored = run(
        app, sid, mm.APPLY, dict(t=new, m=fitted), input="t", model="m", id="person",
        mapping=dict(id="person", x="value", day="at", seen="known"),
    )
    stats = scored["model_report"]["stats"]
    assert (stats["valid"], stats["failed"], stats["fits"]) == (2, 3, 0)
    assert sum(stats["failures"].values()) == 3
    ref = scored["predictions"]["ref"]
    saved = mm.unpack(read_model(app.store, sid, ref))
    assert saved["identities"] == ["X", "Z"] and saved["rows"] == [1, 3]
    explained = run(app, sid, mm.EXPLAIN, dict(t=ref))
    assert explained["model_report"]["stats"]["fits"] == 0
    assert explained["model_report"]["stats"]["n"] == 2
    assert explained["local"]["row_count"] == 2


def test_missing_scoring_times_are_not_training_imputation():
    f, a = future_history()
    fitted, _, _ = p.train(f, a, {"fits": 0})
    for name in ["day", "seen"]:
        saved, stats, tables = p.apply(fitted, f.drop(columns=name), {})
        assert stats["valid"] == 0 and not saved["rows"]
        assert tables["predictions"].reason.str.contains(name).all()
        assert tables["predictions"].prediction.isna().all()
    with pytest.raises(ValueError, match="缺字段"):
        p.apply(fitted, f.drop(columns="x"), {})



@pytest.mark.parametrize("split,params,missing", [
    ("future_new", {"entity": "id"}, "time, cutoff"),
    ("future_new", {"time": "t", "cutoff": "2024-03-01"}, "entity"),
    ("time", {}, "time, cutoff"),
    ("future_new", {"available": {"x": "t"}}, "time, cutoff, entity"),
    ("future_new", {"mature": "t"}, "time, cutoff, entity, as_of"),
    ("future_new", {"available": {"x": "t"}, "mature": "t"}, "time, cutoff, entity, as_of"),
    ("row", {"available": {"x": "t"}, "mature": "t"}, "time, as_of"),
    ("entity", {"mature": "t"}, "entity, as_of"),
    ("entity", {}, "entity"),
])
def test_holdout_reports_missing_inputs_before_fitting(split, params, missing):
    args = dict(task="regression", split=split, features=["x"], target="amount", candidates=["ridge"], **params)
    audit = {"fits": 0}
    with pytest.raises(ValueError, match=f"{split} .*缺少.*{missing}"):
        p.train(sample(), args, audit)
    assert audit["fits"] == 0

def test_feature_and_label_dates_with_future_new():
    f = sample()
    f["visible"] = f.t
    f["label_at"] = f.t + pd.Timedelta(days=1)
    f.loc[120, "visible"] += pd.Timedelta(days=1)
    a = dict(task="regression", target="amount", features=["x"], split="future_new", entity="id",
             time="t", cutoff="2024-03-01", available={"x": "visible"}, mature="label_at",
             as_of="2024-03-21", candidates=["ols"])
    _, stats, tables = p.train(f, a, {"fits": 0})
    te = tables["predictions"]
    assert te.index.tolist() == list(range(121, 160))
    expected = np.polyval(np.polyfit(f.x[:120], f.amount[:120], 1), f.x[121:])
    assert te.prediction.to_numpy() == pytest.approx(expected)
    assert stats["prediction"]["mae"] == pytest.approx(abs(expected - f.amount[121:]).mean())
    del a["cutoff"]
    assert len(list(p.partitions(f, a, 2))) == 2

def test_holdout_tool_reports_all_missing_date_dependencies(app):
    from conftest import final, last_packet, tool

    f = sample()
    f["visible"] = f["label_at"] = f.t
    sid = api.open_session(app)
    src = api.upload_source(app, sid, "sample.csv", f.to_csv(index=False).encode())
    app.transport.steps[:] = [
        lambda _: tool("fit", "run_analysis", mode="method", method="model.train@1",
                       inputs=[dict(name="t", ref=src["ref"])],
                       args=dict(input="t", task="regression", features=["x"], target="y", split="future_new",
                                 mature="label_at", available={"x": "visible"})),
        lambda _: final("未拟合。<!--claims:none-->"),
    ]
    api.submit_request(app, sid, "验证未来新实体的预测。")
    packet = last_packet(app.transport.sent, "fit")
    assert packet["status"] == "failed" and not packet["results"]
    assert "time, cutoff, entity, as_of" in packet["error"]["message"]

