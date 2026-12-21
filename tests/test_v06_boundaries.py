"""Counterexamples at the training, reuse and population boundaries."""

import numpy as np
import pandas as pd
import pytest

from data_kratos.analysis import _model_methods as mm, _prediction as p, _segments as seg
from data_kratos.contracts.errors import Invalid
from test_v06_model import sample, run
from data_kratos.runtime import api
from data_kratos.evidence.read_api import chart_html, read_ref


def test_temporal_validation_excludes_late_and_returning():
    f = sample()
    f["available"] = f.t
    f.loc[130, "available"] = f.t.iloc[-1]
    f.loc[119, "amount"] = np.nan
    f.loc[120, "id"] = f.id.iloc[119]
    a = dict(
        task="regression",
        target="amount",
        features=["x"],
        available={"x": "available"},
        split="future_new",
        entity="id",
        time="t",
        cutoff="2024-03-01",
        candidates=["ols"],
    )
    state, stats, t = p.train(f, a, {"fits": 0})
    assert t["membership"].loc[120, "role"] == "returning"
    assert t["membership"].loc[130, "role"] == "late feature"
    assert stats["holdout"] == 38 and 120 not in state["train_rows"]
    assert stats["excluded_by_role"] == {"late feature": 1, "returning": 1, "unlabelled": 1}
    assert sum(stats["excluded_by_role"].values()) == stats["excluded"]
    for bad in [dict(entity="missing"), dict(cutoff="2025-01-01"), dict(features=["amount"])]:
        with pytest.raises((KeyError, ValueError)):
            p.train(f, {**a, **bad}, {"fits": 0})


def test_candidate_and_threshold_are_blind_to_holdout():
    f = sample()
    f.y = f.y.map({0: "renew", 1: "other", 2: "other"})
    a = dict(
        task="classification",
        target="y",
        positive="other",
        features=["x", "g"],
        categorical=["g"],
        split="time",
        time="t",
        cutoff="2024-03-01",
        cv=3,
        candidates=[
            dict(algorithm="logistic", alpha=alpha, threshold=threshold)
            for alpha, threshold in [(0.1, 0.2), (1, 0.8)]
        ],
    )
    audit = {"fits": 0}
    s, stats, t = p.train(f, a, audit)
    f.loc[120:, "y"] = "missing class"
    f.loc[120:, "g"] = "brand new"
    s2, stats2, _ = p.train(f, a, {"fits": 0})
    assert stats2["prediction"]["unseen"] == ["missing class"]
    assert audit["fits"] == 7 and s["threshold"] == s2["threshold"] and stats["cv"] == stats2["cv"]
    pred = t["predictions"]
    assert ((pred["P(other)"] >= s["threshold"]) == (pred.prediction == "other")).all()


def test_apply_partial_bad_units_and_full_retrain():
    f = sample()
    a = dict(
        target="amount", task="regression", features=["x"], split="full", candidates=["ols"], units={"x": "m"}
    )
    state, info, _ = p.train(f, a, {"fits": 0})
    assert not info["holdout"] and "prediction" not in info
    new = pd.DataFrame(dict(y=[1, "bad", None]))
    for units in ({}, {"y": "cm"}):
        with pytest.raises(ValueError, match="单位"):
            mm.compute(mm.APPLY, dict(t=new), dict(input="t", mapping={"x": "y"}, units=units), state, {})
    _, stats, t = mm.compute(
        mm.APPLY, dict(t=new), dict(input="t", mapping={"x": "y"}, units={"y": "m"}), state, {}
    )
    assert stats["failed"] == 1
    assert t["predictions"].prediction.isna().tolist() == [False, True, False]


def test_input_never_silently_changes_cluster_population():
    f = pd.DataFrame(dict(x=[0.0, 1.0, 1.0, np.nan], id=list("abcd")))
    a = dict(features=["x"], id="id", k=2)
    state, stats, t = seg.cluster("kmeans", f, a, {"fits": 0})
    assert stats["unassigned"] == 1 and stats["singletons"] == 1
    assert t["profiles"].query("n == 1").sd.isna().all()
    for cols in [["x", "x"], ["absent"], ["id"]]:
        with pytest.raises((ValueError, Invalid)):
            seg.cluster("kmeans", f, dict(a, features=cols), {"fits": 0})
    with pytest.raises(ValueError):
        seg.cluster("kmeans", f.fillna(np.inf), a, {"fits": 0})
    state["version"] = "v"
    state["assignments"][0]["identity"] = "b"
    with pytest.raises(ValueError, match="重复"):
        seg.migrate([state, state], {})


def test_stability_and_projection(app):
    f = sample()
    a = dict(features=["x", "y", "amount"], candidates=[2, 3], repeats=3)
    _, stats, t = seg.cluster("kmeans", f, a, {"fits": 0})
    assert all(row["valid"] == 3 for row in stats["comparison"])
    for entry in t["stability"].itertuples():
        ix = np.array(entry.positions) - 1
        assert entry.space["mean"] == pytest.approx(f.iloc[ix][a["features"]].mean().to_numpy())
    sid = api.open_session(app)
    ref = api.upload_source(app, sid, "train.csv", f.to_csv(index=False).encode())["ref"]
    result = run(app, sid, mm.PCA, dict(t=ref), features=a["features"], pca=3, dimensions=3, chart=True)
    table = read_ref(app.store, sid, result["members"]["ref"])["data"]
    assert b"scatter3d" in chart_html(table, result["members_chart"]["chart"], "projection", "")


def test_fixed_rfm_score_boundaries():
    f = pd.DataFrame(dict(id=list("ABCD"), R=[10, 10, 20, 30], F=[2, 2, 4, 6], M=[9, 9, 50, 60]))
    opts = dict(id="id", bins=3, rules=[["F", "le", 2]])
    state, _, t = seg.rfm(f, opts)
    assert t["members"].group.iloc[0] == t["members"].group.iloc[1]
    cuts = state["cuts"].copy()
    f.loc[1:, "M"] = 5000
    _, info, applied = seg.rfm(f, opts, state)
    assert info["cuts"] == cuts and applied["members"].M_score.tolist() == [1, 3, 3, 3]


def test_compare_density_and_ward_drawing(app):
    from test_v06_segments import XY

    sid = api.open_session(app)
    f = pd.DataFrame(XY, columns=["x", "y"]).assign(id=range(1, 11))
    ref = api.upload_source(app, sid, "points.csv", f.to_csv(index=False).encode())["ref"]
    args = dict(id="id", features=["x", "y"], standardize=False)
    refs = [
        run(app, sid, mm.DBSCAN, dict(t=ref), **args, eps=radius, min_samples=4)["members"]["ref"]
        for radius in (0.57, 0.49)
    ]
    result = run(app, sid, mm.MOVE, dict(a=refs[0], b=refs[1]), input="a", after="b")
    assert result["model_report"]["stats"]["examples"] == [dict(identity=5, role_from="border", role_to="noise")]
    tree = run(app, sid, mm.WARD, dict(t=ref), **args, k=3, chart=True)
    table = read_ref(app.store, sid, tree["branches"]["ref"])["data"]
    chart = tree["branches_chart"]["chart"]
    assert chart["kind"] == "dendrogram"
    assert sorted(map(int, chart["leaves"])) == list(range(1, 11))
    assert b"ticktext" in chart_html(table, chart, "tree", "")
