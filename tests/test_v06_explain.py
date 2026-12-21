import itertools

import numpy as np
import pandas as pd
import pytest
from test_v06_model import sample, run

from data_kratos.analysis import _model_methods as mm, _prediction as p
from data_kratos.analysis._model_explain import explain
from data_kratos.runtime import api


@pytest.mark.parametrize(
    "task,alg",
    [
        *(("regression", m) for m in ["ols", "ridge", "lasso", "linear", "elasticnet", "forest", "gbrt"]),
        *(("classification", dict(algorithm="logistic", penalty=m)) for m in ["none", "l1", "l2", "elasticnet"]),
        ("classification", "forest"),
        ("classification", "auto"),
    ],
)
def test_cold_model_and_contributions(task, alg):
    f = sample()
    f["z"] = np.sin(f.amount)
    opts = dict(
        features=["x", "z"],
        task=task,
        target="y" if task == "classification" else "amount",
        split="row",
        candidates=[alg],
    )
    state, _, tables = p.train(f, opts, {"fits": 0})
    state.update(version="v", output="v", training_source="s", source="s")
    cold = mm.unpack(mm.pack(state))
    x = pd.DataFrame(cold["observations"])
    assert p.predict(cold, x)[0] == pytest.approx(tables["predictions"].prediction.to_numpy())
    row = state["rows"][0]
    _, s, t = explain("shap", cold, dict(rows=[row], background_size=8))
    for _, block in t["local"].groupby("label"):
        assert block.base.iloc[0] + block.contribution.sum() == pytest.approx(block.output.iloc[0], abs=1e-5)
    if task == "classification":
        assert set(t["local"].label) == {0, 1, 2}
        assert len(t["overall"]) == 2
    _, _, native = explain("explain", cold, dict(rows=[row]))
    assert "weights" in native or "importance" in native
    if alg == "linear":
        assert type(cold["model"]).__name__ == "ElasticNet"


def test_exact_four_terms():
    f = sample()
    f["z"] = np.sin(f.amount)
    f["q"] = f.y + 1
    a = dict(
        features=["x", "z", "q", "amount"],
        task="classification",
        target="y",
        split="row",
        candidates=["logistic"],
    )
    s, _, _ = p.train(f, a, {"fits": 0})
    s.update(version="v", output="v", training_source="s", source="s")
    opts = dict(rows=s["rows"][:1], label=2, method="exact", background_size=10)
    _, stats, tables = explain("shap", s, opts)
    x = pd.DataFrame(s["background"][:10])
    means = {}
    for i in range(16):
        mixed = x.copy()
        for j, c in enumerate(a["features"]):
            if i & (1 << j):
                mixed[c] = s["observations"][0][c]
        z = (mixed.to_numpy() - s["space"]["mean"]) / s["space"]["scale"]
        means[i] = s["model"].predict_proba(z)[:, 2].mean() * 100
    phi = np.zeros(4)
    for seq in itertools.permutations(range(4)):
        prev = 0
        for j in seq:
            new = prev + 2**j
            phi[j] += (means[new] - means[prev]) / 24
            prev = new
    assert stats["base"][0] == pytest.approx(means[0])
    assert tables["local"].contribution.to_numpy() == pytest.approx(phi)
    _, approx, other = explain("shap", s, dict(opts, method="permutation", rounds=1))
    assert approx["max_error"] < 1e-9
    assert max(abs(other["local"].contribution.to_numpy() - phi)) > 1e-6


def test_ice_interaction_and_permutation():
    f = pd.DataFrame(
        [
            (x, z, 20 + 8 * z + (2 - 4 * z) * x, t)
            for t in ("2025-01-01", "2025-02-01")
            for z in [0, 1]
            for x in [1, 2, 3]
        ],
        columns=["x", "z", "y", "date"],
    )
    s, _, _ = p.train(
        f,
        dict(
            features=["x", "z"],
            task="regression",
            target="y",
            interactions=[["x", "z"]],
            split="time",
            time="date",
            cutoff="2025-02-01",
            candidates=["ols"],
        ),
        {"fits": 0},
    )
    s.update(version="v", output="v", training_source="s", source="s")
    _, _, t = explain("response", s, dict(feature="x", grid=[1, 2, 3]))
    assert t["pdp"]["mean"].tolist() == pytest.approx([24] * 3)
    assert t["ice"].output.tolist() == pytest.approx([22] * 3 + [26] * 3 + [24] * 6 + [26] * 3 + [22] * 3)
    for metric in ("mae", "r2"):
        _, _, t = explain("permutation", s, dict(groups=[["x", "z"]], metric=metric))
        assert t["trials"].loss.min() >= -1e-10


def test_old_output(app):
    sid = api.open_session(app)
    ref = api.upload_source(app, sid, "test.csv", sample().to_csv(index=False).encode())["ref"]
    versions = [
        run(
            app,
            sid,
            mm.TRAIN,
            dict(t=ref),
            target="y",
            features=["x", "amount"],
            task="classification",
            split="row",
            name="demo",
            candidates=[m],
        )["predictions"]["ref"]
        for m in ["logistic", "forest"]
    ]
    result = run(app, sid, mm.SHAP, dict(old=versions[0]), chart=True, label=0, feature="x", background_size=4)
    assert result["model_report"]["stats"]["fits"] == 0
    assert result["model_report"]["stats"]["version"] == versions[0].split(":")[1]
    assert result["dependence_chart"]["data_ref"] == result["dependence"]["ref"]
