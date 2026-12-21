"""Regression estimates checked against the orthogonal and stratified design examples."""
import math
from itertools import product

import pytest
from test_v05_comparisons import run

from data_kratos.contracts.errors import Invalid


def fit(app, raw, model="ols", **kwargs):
    return run(app, raw, "regression.fit@1", model=model, unit="person",
               **{"features": ["x", "w"], "outcome": "y", **kwargs})


def test_orthogonal_hc3(app):
    data = "x,w,y\n"+"\n".join(f"{x},{w},{10+2*x-w+e}" for x, w, e in product([-1, 1], repeat=3))
    out, details = fit(app, data+"\n1,,3", "factor")
    assert out["n"] == 8 and details["missing"]["w"] == [9]
    model = out["adjusted"]
    _, x, w = model["coefficients"]
    assert model["vif"] == [1., 1.]
    assert x["standardized"] == pytest.approx(2/math.sqrt(6))
    assert w["standardized"] == pytest.approx(-1/math.sqrt(6))
    assert x["standardized_se"] == pytest.approx(math.sqrt(8)/(8-3)/math.sqrt(6))
    assert x["holm"] == pytest.approx(2*x["p"]) and w["holm"] == w["p"]
    assert model["wald"]["chi2"] == pytest.approx(15.625)
    assert details["adjusted"]["leverage"] == pytest.approx([3/8]*8)
    with pytest.raises(Invalid):
        fit(app, data, features=["y"])
    with pytest.raises(Invalid):
        fit(app, data, features=["missing"])
    assert "coefficients" not in fit(app, "x,w,y\n1,1,1\n2,2,2\n3,3,8")[0]["adjusted"]
    assert "adjusted" not in fit(app, "x,w,y\n1,1,1\n2,1,1")[0]


def members(interaction=0):
    rows = ["x,w,y,z"]
    for w, x, n, events in [(0, 0, 1200, 240), (0, 1, 300, 100), (1, 0, 300, 150), (1, 1, 1200, 800)]:
        for i in range(n):
            y = 30+100*w+20*x+interaction*w*x+2*(i%30)-29
            rows.append(f"{x},{w},{y},{int(i<events)}")
    return "\n".join(rows)


def test_same_sample_adjustment(app):
    raw = members()
    s, _ = fit(app, raw)
    assert s["unadjusted"]["contrasts"][0]["difference"] == pytest.approx(80)
    assert s["adjusted"]["contrasts"][0]["difference"] == pytest.approx(20)
    assert s["adjusted"]["coefficients"][1]["ci95"] == pytest.approx([18.45, 21.55], abs=.01)
    for event, sign in [(1, 1), (0, -1)]:
        s, _ = fit(app, raw, "logit", event=event, outcome="z")
        assert s["unadjusted"]["contrasts"][0]["difference"] == pytest.approx(sign*.34)
        assert s["adjusted"]["coefficients"][1]["exp_beta"] == pytest.approx(2**sign)
        assert [v["difference"] for v in s["adjusted"]["contrasts"]] == pytest.approx(
            [sign*.15, sign*2/15, sign/6])


def test_interaction_reference(app):
    for ref in (0, 1):
        s, _ = fit(app, members(10), references={"w": ref}, interactions=[["x", "w"]])
        assert s["adjusted"]["coefficients"][-1]["estimate"] == pytest.approx(10-20*ref)
        assert [v["difference"] for v in s["adjusted"]["contrasts"]] == pytest.approx([25, 20, 30])


@pytest.mark.parametrize("model", ["poisson", "nb2"])
def test_offset_and_counts(app, model):
    data = "g,t,y\n"+"\n".join(f"{g},{t},{k}" for g, t in [("A", 10), ("B", 20)]
                                 for k in [0, 0, 0, 1, 1, 1, 2, 3, 5, 7]*10)
    kw = dict(features=["g"], references={"g": "A"})
    s, _ = fit(app, data+"\nA,0,0", model, **kw, exposure="t", rate_scale=100)
    assert s["n"] == 200 and s["total"] == 400 and s["invalid"]["t"] == 1
    assert s["adjusted"]["coefficients"][1]["exp_beta"] == pytest.approx(.5)
    assert [v["rate"] for v in s["observed"]] == [20, 10]
    if model == "nb2":
        assert s["adjusted"]["alpha"] == pytest.approx(.8721, abs=.0001)
    unscaled, _ = fit(app, data, model, **kw)
    assert unscaled["adjusted"]["coefficients"][1]["exp_beta"] == pytest.approx(1)


def test_separation_and_quantile(app):
    a, _ = fit(app, "x,y\n0,0\n0,0\n1,1\n1,1", "logit", event=1, features=["x"])
    assert a["events"] == 2 and "完全分离" in a["adjusted"]["limits"][0]
    raw = "g,y\n"+"\n".join(f"{g},{20+i+g*max(0,i-50)}" for g in (0, 1) for i in range(101))
    q, _ = fit(app, raw, "quantile", quantiles=[.5, .9], features=["g"])
    assert [m["contrasts"][0]["difference"] for m in q["adjusted"]["quantiles"]] == pytest.approx([0, 40])
    s, _ = fit(app, "g,y\n0,1\n0,2\n1,3\n1,4", "quantile", quantiles=[.5], features=["g"])
    assert s["adjusted"]["quantiles"][0]["nonunique"]



def test_continuous_probability_slope_and_exclusions(app):
    rows = ["id,x,y"]
    for i, count in enumerate([2, 5, 8]):
        rows.extend(f"{i*10+j},{i-1},{int(j<count)}" for j in range(10))
    data = "\n".join(rows+["12,NA,0", "31,,1"])
    out, _ = fit(app, data, "logit", features=["x"], increment=1, id_column="id", event=1)
    assert out["excluded"] == 2
    derivative = out["adjusted"]["average_probability_derivative"]
    assert derivative["estimate"] == pytest.approx(math.log(4)*(.16+.25+.16)/3)
    assert out["adjusted"]["contrasts"][0]["difference"] == pytest.approx((16/17-.2)/3)


def test_reversal_and_rank(app):
    raw = "x,w,y\n"+"\n".join(f"{x},{w},{10*w-x+e}" for x, w, n in
                               [(0, 0, 8), (0, 1, 2), (1, 0, 2), (1, 1, 8)] for e in [-1, 1]*n)
    out, _ = fit(app, raw)
    assert out["unadjusted"]["contrasts"][0]["difference"] == pytest.approx(5)
    assert out["adjusted"]["contrasts"][0]["difference"] == pytest.approx(-1)
    assert any("方向相反" in limit for limit in out["limits"])
    out, _ = fit(app, "x,w,y\n0,0,1\n0,0,3\n1,1,4\n1,1,5")
    assert out["adjusted"]["rank"] == 2 and out["adjusted"]["unstable"] == ["x", "w"]
    assert "coefficients" not in out["adjusted"] and out["unadjusted"]["coefficients"]



def test_unadjusted_does_not_include_missing_controls(app):
    raw = "x,w,y\n0,1,10\n0,2,12\n1,1,14\n1,2,16\n1,,999"
    s, detail = fit(app, raw)
    assert detail["rows"] == [1, 2, 3, 4]
    assert s["unadjusted"]["contrasts"][0]["difference"] == pytest.approx(4)
    assert s["adjusted"]["contrasts"][0]["difference"] == pytest.approx(4)


def test_repeated_unit_is_counted_on_estimation_sample(app):
    raw = "id,x,w,y\n1,0,1,1\n1,1,2,2\n2,1,1,3\n2,1,,99\n3,0,2,4\n4,0,1,6"
    s, _ = fit(app, raw, id_column="id")
    assert s["n"] == 5 and s["repeated_rows"] == 1
    assert any("未作聚类校正" in limit for limit in s["limits"])


def test_time_as_context_or_feature_and_rescaling(app):
    points = list(product([-1, 1], repeat=4))
    def sample(scale):
        return "x,w,t,y\n" + "\n".join(
            f"{x},{w},{t},{scale*(10+2*x-w+3*t+e)}" for x, w, t, e in points)

    context, _ = fit(app, sample(1), time_column="t")
    expanded, _ = fit(app, sample(1), features=["x", "w", "t"], time_column="t")
    scaled, _ = fit(app, sample(100), features=["x", "w", "t"], time_column="t")
    assert context["time"] == {"column": "t", "included": False, "range": [-1, 1], "missing": 0, "invalid": 0}
    assert expanded["time"]["included"] and expanded["adjusted"]["r2"] == pytest.approx(14/15)
    assert context["adjusted"]["r2"] == pytest.approx(5/15)
    assert expanded["adjusted"]["adjusted_r2"] == pytest.approx(11/12)
    assert [c["estimate"] for c in expanded["adjusted"]["coefficients"]] == pytest.approx([10, 2, -1, 3])
    for a, b in zip(expanded["adjusted"]["coefficients"][1:], scaled["adjusted"]["coefficients"][1:], strict=True):
        assert b["estimate"] == pytest.approx(100*a["estimate"])
        assert b["se"] == pytest.approx(100*a["se"])
        assert b["standardized"] == pytest.approx(a["standardized"])


def test_high_leverage_and_sparse_endpoints(app):
    raw = "x,y\n0,0\n0,1\n0,1\n1,1"
    ols, _ = fit(app, raw, features=["x"])
    assert ols["n"] == 4 and ols["adjusted"]["max_leverage"] == pytest.approx(1)
    assert ols["adjusted"]["coefficients"][1]["ci95"] is None
    logits, _ = fit(app, raw, "logit", event=1, features=["x"])
    assert "准完全分离" in logits["adjusted"]["limits"][0]
    for model in ("logit", "poisson", "nb2"):
        options = dict(event=1) if model == "logit" else {}
        s, _ = fit(app, "x,y\n0,0\n1,0", model, features=["x"], **options)
        assert "adjusted" not in s and s["limits"]
    counts, detail = fit(app, raw+"\n0,-2\n1,1.5", "poisson", features=["x"])
    assert counts["n"] == 4 and detail["invalid"]["y"] == [5, 6]


def test_partial_quantile_results_keep_supported_points(app):
    raw = "x,y\n"+"\n".join(f"{i},{j+2*i}" for i in [0, 1] for j in range(31))
    s, _ = fit(app, raw, "quantile", quantiles=[.5, .999], features=["x"])
    median, tail = s["adjusted"]["quantiles"]
    assert median["coefficients"][1]["estimate"] == pytest.approx(2)
    assert median["coefficients"][1]["ci95"] is not None
    assert tail["coefficients"][1]["ci95"] is None and tail["limits"]
    with pytest.raises(Invalid):
        fit(app, raw, "quantile", quantiles=[.5, 1], features=["x"])
