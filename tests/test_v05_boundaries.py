"""Inference boundary cases exercising the registered methods and stored results."""
import math

import pytest
from test_v05_charts import draw
from test_v05_comparisons import compare, run
from test_v05_power import plan
from test_v05_regression import fit

from data_kratos.contracts.errors import Invalid


def assigned(status):
    return f"id,g,a,y\n1,A,A,0\n2,A,A,0\n3,{status},A,1\n4,B,B,0\n5,B,B,0\n6,B,B,1"


@pytest.mark.parametrize("status", ["", "未接触", "other", "B"])
def test_original_assignment_population(app, status):
    raw = assigned(status)+"\n7,A,C,0\n3,"+status+",A,1"
    s, detail = compare(app, raw, assignment="a", design="independent", event=1, aggregation="unique",
                        planned_share=.5)
    assert s["assigned"] == s["n"] == s["srm"]["n"] == [3, 3]
    assert s["rates"] == pytest.approx([1/3, 1/3]) and s["difference"] == 0
    assert s["exposed"] == [2, 4 if status == "B" else 3]
    assert s["no_exposure"] == int(status != "B")
    assert s["other_group_only"] == [int(status == "B"), 0]
    assert detail["excluded"]["outside"] == [7]
    assert detail["members"][2]["rows"] == [3, 8] and detail["members"][2]["values"] == [1, None]
    for bounds in ([-.4], [-.4, .4]):
        m, _ = run(app, raw, "compare.margins@1", group="g", groups=["A", "B"], outcome="y",
                   assignment="a", unit="id", aggregation="unique", alpha=.05, better="higher",
                   event=1, bounds=bounds)
        assert m["n"] == [3, 3] and m["improvement"] == 0 and m["rates"] == s["rates"]


def test_unknown_assignment_and_missing_outcome(app):
    for raw in [assigned("B")+"\n3,B,B,1", assigned("B").replace("3,B,A", "3,B,")]:
        r, _ = compare(app, raw, assignment="a", design="independent", aggregation="unique", event=1)
        assert r["unresolved_assignment"] == 1 and not r["test"] and "srm" not in r
    r, _ = compare(app, assigned("other").replace("3,other,A,1", "3,other,A,"),
                   assignment="a", design="independent", event=1)
    assert r["assigned"] == [3, 3] and r["missing_outcomes"] == [1, 0] and r["n"] == [2, 3]


def test_cluster_strata_keep_counts_only(app):
    s, _ = compare(app, assigned("B"), design="independent", assignment="a", experiment="cluster",
                   stratum="g", planned_share=.5)
    assert "srm" not in s and [v["n"] for v in s["stratum"]["rows"]] == [[2, 0], [1, 3]]
    assert all("srm_p" not in v for v in s["stratum"]["rows"]) and s["test"] is None


@pytest.mark.parametrize("design,b,delta,kw", [
    ("independent_rate", .9, .1, dict(n=[100, 100])),
    ("paired_rate", .03, .04, dict(n=[100], discordance=.1)),
])
def test_decimal_domain(app, design, b, delta, kw):
    assert plan(app, design, "power", baseline=b, delta=delta, **kw)["power"] > 0
    beyond = math.nextafter(delta, math.inf if design == "independent_rate" else -math.inf)
    with pytest.raises(Invalid):
        plan(app, design, "power", baseline=b, delta=beyond, **kw)


def test_exact_integer_planning(app):
    s = plan(app, "independent_mean", "size", ratio=1.1, sd=[1, 1], delta=.39, power=.8)
    assert s["n"] == [100, 110] and s["previous_n"] == [99, 109]
    assert s["power"] >= .8 > s["previous_power"]
    p = plan(app, "paired_mean", "power", sd=[1], delta=.5, n=[21], loss=[.3])
    assert p["recruit"] == [30]


def test_factor_location_and_scale(app):
    for base, scale in [(0, 1), (10**8, 1), (10**8, .125), (0, 1e-9)]:
        data = "x,y\n"+"\n".join(f"{base+i*scale},{y}" for i, y in enumerate([5,8,3,9,1,2,7,4], 1))
        s, _ = fit(app, data, "factor", features=["x"])
        model = s["adjusted"]
        assert model["rank"] == 2
        x = model["coefficients"][1]
        assert x["standardized"] == pytest.approx(-.231264, abs=1e-6)
        assert x["p"] == pytest.approx(.455012, abs=1e-6)


def test_one_requested_contrast(app):
    data = "x,w,y\n"+"\n".join(f"{i//10},{i%2},{i%10//2+1.6*(i//10)}" for i in range(20))
    s, _ = fit(app, data)
    effect, = s["adjusted"]["contrasts"]
    assert effect["difference"] == pytest.approx(1.6)
    assert effect["holm"] == effect["p"] == pytest.approx(.03153, abs=1e-5)


def test_descriptive_columns_not_filters(app):
    data = "x,y,id,t\n0,1,,\n0,2,b,bad\n1,3,b,2025-01-01\n1,2,c,2025-02-02\n1,,d,2026-02-02"
    s, _ = fit(app, data, features=["x"], id_column="id", time_column="t")
    assert s["n"] == 4 and s["repeated_rows"] == 1 and s["id_missing"] == 1
    assert s["time"]["missing"] == s["time"]["invalid"] == 1
    assert s["time"]["range"] == ["2025-01-01", "2025-02-02"]


@pytest.mark.parametrize("model", ["poisson", "nb2"])
def test_exposure_cannot_be_target(app, model):
    with pytest.raises(Invalid) as e:
        fit(app, "x,y\n1,1\n2,2\n3,4", model, features=["x"], exposure="y")
    assert e.value.path == ["args", "exposure"]


def test_rank_chart_uses_actual_estimand(app):
    raw = "g,y\n"+"\n".join(f"{g},{x}" for g, values in zip("ABC", [[1]*4+[10000],[4,5,6,7,8],[3,6,2,9,1]])
                              for x in values)
    table, s, spec, _ = draw(app, "compare.multiple@1", raw, group="g", groups=list("ABC"),
                              unit="人", outcomes=["y"], test="kruskal", contrasts="control", chart="interval")
    item = s["contrasts"][0]
    assert item["statistic"] == 20 and item["difference"] == pytest.approx(-1994.8)
    assert item["rank_biserial"] == pytest.approx(.6) and item["superiority"] == .8
    assert table["rows"][0][table["columns"].index(spec["y"])] == pytest.approx(.6)
    assert spec["unit"] == "秩双列相关"


@pytest.mark.parametrize("q,delta,first", [(.2, .02, 4016), (.2, .005, 63180)])
def test_exact_first_attainment(app, q, delta, first):
    s = plan(app, "paired_rate", "size", power=.8, discordance=q, delta=delta)
    assert s["n"] == [first] and s["previous_n"] == [first-1]
    assert s["previous_power"] < .8 <= s["power"]
    assert plan(app, "paired_rate", "power", n=[first], discordance=q, delta=delta)["power"] == s["power"]


def test_oscillating_exact_power(app):
    # Every pair is discordant, so the exact test has sharp odd/even jumps.
    def exact(n):
        mass = [math.comb(n, i) for i in range(n+1)]
        return sum(m*.8**i*.2**(n-i) for i, m in enumerate(mass)
                   if 2*sum(mass[:min(i, n-i)+1]) <= .05*2**n)

    values = [exact(n) for n in range(1, 61)]
    assert any(b < a for a, b in zip(values, values[1:]))
    s = plan(app, "paired_rate", "size", power=.8, discordance=1, delta=.6)
    first = next(n for n, v in enumerate(values, 1) if v >= .8)
    assert s["n"] == [first] and s["power"] == pytest.approx(values[first-1])


def test_curve_uses_integer_allocation_and_paired_power(app):
    data, s, _, _ = draw(app, "design.power@1", design="independent_mean", solve="size", power=.8,
                         alpha=.05, alternative="two-sided", ratio=1.1, sd=[1, 1], delta=.39,
                         chart="power", points=[99, 100])
    assert data["rows"][1] == pytest.approx([100, s["power"], 210, .39, 110])
    data, s, _, _ = draw(app, "design.power@1", design="paired_rate", solve="size", power=.8, delta=.02,
                         alpha=.05, alternative="two-sided", discordance=.2, chart="size", points=[.005, .02])
    assert [x[1] for x in data["rows"]] == [63180, 4016]


def test_sparse_logit_keeps_uncertainty_and_descriptive_coverage(app):
    raw = "x,y,t,id\n"+"\n".join(f"{x},{int(i < 1+8*x)},," for x in (0, 1) for i in range(10))
    s, _ = fit(app, raw, "logit", features=["x"], event=1, id_column="id", time_column="t")
    c = s["adjusted"]["coefficients"][1]
    assert c["exp_beta"] == pytest.approx(81)
    radius = 1.95996398454*math.sqrt(2+2/9)
    assert c["exp_ci95"] == pytest.approx([81*math.exp(-radius), 81*math.exp(radius)])
    assert s["time"]["missing"] == s["id_missing"] == 20 and s["time"]["range"] is None
    assert s["repeated_rows"] == 0
    assert [(r["events"], r["non_events"]) for r in s["observed"]] == [(1, 9), (9, 1)]


def test_collinear_factor_and_named_control_differ(app):
    data = "x,w,z,y\n"+"\n".join(f"{x},{x},{z},{x+z+e}" for x in (1, 2) for z in (0, 1) for e in range(3))
    factor, _ = fit(app, data, "factor", features=["x", "w", "z"])
    ols, _ = fit(app, data, "ols", features=["x", "w", "z"])
    assert factor["adjusted"]["fitted_terms"] == ["z"] and factor["adjusted"]["rank"] == 2
    assert "coefficients" not in ols["adjusted"] and ols["adjusted"]["rank"] == 3


@pytest.mark.parametrize("design", ["independent", "paired"])
@pytest.mark.parametrize("chart,table", [(False, True), (True, False), (True, True)])
def test_rank_delivery(app, design, chart, table):
    from data_kratos.evidence.read_api import read_members
    from data_kratos.runtime import _tools, api

    raw = "id,g,y\n"+"\n".join(f"{i+(5 if design=='independent' and g=='B' else 0)},{g},{x}"
                                 for g, values in zip("AB", [[1]*4+[10000], [4,5,6,7,8]])
                                 for i, x in enumerate(values))
    sid = api.open_session(app)
    src = api.upload_source(app, sid, "two.csv", raw.encode())
    args = dict(group="g", groups=["A", "B"], unit="id", outcome="y", design=design,
                target="distribution", table=table)
    if chart:
        args["chart"] = "interval"
    request = dict(mode="method", method="compare.two_groups@1", inputs=[dict(name="t", ref=src["ref"])], args=args)
    packet = _tools.run_analysis(app, dict(session_id=sid, attempt_id="att_two", request_id="req_two", facts={}),
                                 request, "call_rank")
    backing, summary, *plots = packet["results"]
    data = read_members(app.store, sid, backing["ref"])
    row = dict(zip(data["columns"], data["rows"][0]))
    assert row["方法"] == ("wilcoxon" if design == "paired" else "mannwhitney · 正态近似（并列与连续性校正）")
    assert row["描述性均值差"] == pytest.approx(-1994.8)
    assert row["秩双列相关"] == pytest.approx(1/3 if design == "paired" else .6)
    assert row["原始p"] == summary["stats"]["p_two_sided"] and "未估" in row["区间"]
    assert bool(plots) == chart
    if chart:
        assert plots[0]["chart"]["y"] == "秩双列相关" and plots[0]["data_ref"] == backing["ref"]


@pytest.mark.parametrize("sizes", [(4, 6), (6, 4)])
def test_reversed_chart_group_identity(app, sizes):
    raw = "g,y\n"+"\n".join(f"{g},{i}" for g, n in zip("AB", sizes) for i in range(n))
    data, s, spec, _ = draw(app, "compare.margins@1", raw, group="g", groups=["A","B"], outcome="y",
                            alpha=.05, better="lower", bounds=[-3, 3], chart="interval")
    row = data["rows"][0]
    assert row[0].endswith("A−B") and row[1] == s["improvement"] == (sizes[0]-sizes[1])/2
    assert row[4] == f"A={sizes[0]}、B={sizes[1]}"
    assert "90.0%" in row[-1] and row[-2] == spec["unit"]
    assert ("B高于A" if sizes[0] < sizes[1] else "B低于A") in s["point_direction"]
    assert s["point_direction"] in row[-1] and "正表示B优于A" in row[-1]


def test_binary_controls_do_not_create_hypotheses(app):
    raw = "x,w,z,y\n"+"\n".join(
        f"{x},{w},{z},{int(i < 1+x+w+z)}" for x in (0, 1) for w in (0, 1) for z in (0, 1) for i in range(5))
    s, _ = fit(app, raw, "logit", event=1, features=["x", "w", "z"])
    effect, = s["adjusted"]["contrasts"]
    assert effect["difference"] == pytest.approx(.2, abs=.02)
    assert effect["p"] == effect["holm"]


def test_same_numeric_interaction_keeps_distinct_hypotheses(app):
    raw = "x,w,y\n"+"\n".join(f"{x},{w},{x+w+e}" for x in (0, 1) for w in (0, 1) for e in (-1,0,1))
    s, _ = fit(app, raw, interactions=[["x", "w"]])
    c = s["adjusted"]["contrasts"]
    assert [r["fixed"] for r in c] == [{}, {"w": 0}, {"w": 1}]
    assert [r["difference"] for r in c] == pytest.approx([1, 1, 1])
    assert all(r["holm"] is not None for r in c)
