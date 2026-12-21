import numpy as np
import pandas as pd
import pytest
from data_kratos.analysis import _model_methods as mm


def compute(key, f, **a):
    return mm.compute(key + "@1", dict(t=f), dict(input="t", **a), None, dict(fits=0))[1:]


@pytest.mark.parametrize(
    "name,point,value",
    [("saturation", 6, 60), ("platform", 4, 0.3), ("logistic", 10, 500), ("gompertz", 10, 1000 / np.e)],
)
def test_known(name, point, value):
    x = np.arange(25)
    y = dict(
        platform=0.1 + 0.4 * 2 ** (-x / 4),
        saturation=120 * x / (6 + x),
        logistic=1000 / (1 + np.exp(0.4 * (10 - x))),
        gompertz=1000 * np.exp(-np.exp(0.4 * (10 - x))),
    )[name]
    s, t = compute("curve." + name, pd.DataFrame(dict(x=x, y=y)), x="x", y="y", chart=True)
    assert s["comparison"][0]["rmse"] < 1e-7
    assert t["points"].estimate[point] == pytest.approx(value)
    assert len(t["series"]) == 50


def test_domain():
    f = pd.DataFrame(dict(x=range(1, 8), y=[0.4, 0.3, 0.25, 0.22, 0.2, 0.18, 0.17]))
    s, t = compute("curve.compare", f, x="x", y="y", retention=True, at=[30])
    assert s["candidates"] == 3 and s["comparison"][2]["first_invalid"]["x"] == 28
    assert t["points"].iloc[-1].estimate == pytest.approx(-0.0119, abs=0.0001)
    f.loc[6, "y"] = 0
    s, t = compute("curve.compare", f, x="x", y="y", retention=True, at=[30], candidates=["mixed", "log"])
    assert s["failed"] == 1 and t["points"].actual.iloc[6] == 0


def test_blind():
    f = pd.DataFrame(
        dict(
            start=["2025-01-01", "2025-02-01", "2025-02-10", "2025-02-11"],
            w=[1, 2, 3, 4],
            d1=[0.4, 0.45, 0.5, 0.55],
            d7=[0.17, 0.19, 0.2, 0.3],
            d30=[0.1, 0.2, 0.2, 0.1],
        )
    )
    metrics = [dict(column="d" + str(n), position=n, weight="w") for n in [1, 7, 30]]
    args = dict(start="start", cutoff="2025-02-12")
    _, t = compute("curve.cohorts", f, metrics=metrics[:2], **args)
    assert list(t["averages"].value[[0, 1, 4, 5]]) == pytest.approx([0.475, 0.18, 0.425, 0.18])
    s, t = compute("curve.cohorts", f, metrics=metrics, blind=[7, 30], **args)
    assert all(len(r) == 2 for r in t["validation"].train)
    assert s["blind_pairs"] == 2


def test_cp15_and_uneven_exclusions():
    f = pd.DataFrame(dict(first=[0.17634, 0.16526], last=[0.05244, 0.04956], size=[1, 3]))
    metrics = [dict(column=c, position=i, weight="size") for i, c in [(1, "first"), (7, "last")]]
    s, t = compute("curve.cohorts", f, metrics=metrics)
    assert t["averages"].value.tolist()[:4] == pytest.approx([0.1708, 0.051, 0.16803, 0.05028])
    assert abs(s["largest"]["delta"]) == pytest.approx(0.00277)
    _, t = compute("curve.cohorts", f.assign(last=[0, 0.04956]), metrics=metrics, zeros="exclude")
    assert t["averages"].valid_rows.tolist() == [2, 1, 2, 1, 1, 1, 1, 1]


def test_saturation_baseline():
    s, _ = compute("curve.saturation", pd.DataFrame(dict(x=range(6), y=range(6))), x="x", y="y")
    assert s["failed"] or s["comparison"][0]["limits"]
    s, _ = compute("curve.saturation", pd.DataFrame(dict(x=range(6), y=range(1, 7))), x="x", y="y")
    assert "自然基线" in str(s)
