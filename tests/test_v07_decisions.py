import itertools
import numpy as np
import pandas as pd
import pytest
from data_kratos.analysis import _model_methods as mm


def act(name, f, **kw):
    return mm.compute("plan." + name + "@1", dict(t=f), dict(input="t", **kw), None, dict(fits=0))[1:]


def test_linear():
    f = pd.DataFrame(dict(base=[60, 40], upper=[60, 50], low=[60, 0], unit=[1, 1]))
    old, _ = act("sensitivity", f, value="base", bounds={"1": [0, 0], "2": [0, 25]}, goal=110)
    assert old["status"].startswith("未找到")
    args = dict(lower="low", upper="upper", constraints=[dict(column="unit", min=110)])
    s, t = act("lp", f, **args)
    assert s["feasible"] and list(t["solution"].quantity) == [60, 50]
    assert act("lp", f.assign(upper=[60, 48]), **args)[0]["status"] == "不可行"
    assert act("lp", f, objective="unit")[0]["status"] == "无界"


def test_packs():
    f = pd.DataFrame(dict(cost=[18, 13], net=[10, 7]))
    for exact in (False, True):
        s, t = act(
            "mip", f, objective="net", constraints=[dict(column="cost", max=100, min=100 if exact else 0)]
        )
        feasible = [
            (10 * x + 7 * y, x, y)
            for x, y in itertools.product(range(9), repeat=2)
            if (18 * x + 13 * y == 100 if exact else 18 * x + 13 * y <= 100)
        ]
        if not feasible:
            assert s["status"] == "不可行"
            continue
        assert (s["objective"], *t["solution"].quantity) == max(feasible)
        assert t["constraints"].slack.min() >= 0


def test_mixed():
    f = pd.DataFrame(dict(net=[2, -4, 1, -1], upper=[8, 1, 12, 1], binary=[0, 1, 0, 1]))
    s, t = act(
        "mip",
        f,
        objective="net",
        upper="upper",
        integer="binary",
        constraints=[
            dict(column=x, max=u) for x, u in [([1, -8, 0, 0], 0), ([0, 0, 1, -12], 0), ([0, 1, 0, 1], 1)]
        ],
    )
    assert s["objective"] == 12 and t["solution"].quantity.tolist() == [8, 1, 0, 0]


@pytest.mark.parametrize("exact,value", [(True, 47.79), (False, 55.98)])
def test_saturation(exact, value):
    s, t = act(
        "nonlinear",
        pd.DataFrame(dict(A=[185, 90], B=[40, 60], hi=[100] * 2, net=[-1] * 2)),
        A="A",
        B="B",
        upper="hi",
        objective="net",
        constraints=[dict(column=[1, 1], max=100, min=100 if exact else 0)],
    )
    assert s["feasible"] and s["objective"] == pytest.approx(value, abs=0.01)
    assert s["status"] == "局部候选"


def test_frontier():
    f = pd.DataFrame(dict(a=[0, 4, 10, 4, 100, np.nan], b=[10, 4, 0, 4, 100, 1], ok=[1, 1, 1, 1, 0, 1]))
    s, t = act(
        "pareto",
        f,
        objectives=["a", "b"],
        directions=["max", "max"],
        feasible="ok",
        thresholds=[4, 11],
        weights=[0.5, 0.5],
        tolerance=6,
    )
    assert s["frontier"].tolist() == [1, 2, 3, 4] and s["weighted"].tolist() == [1, 3]
    assert t["thresholds"].choices[0].tolist() == s["priority"].tolist() == [2, 4]
    assert not t["thresholds"].choices[1]


def test_recourse():
    f = pd.DataFrame(dict(d=[60, 100, 160], p=[0.25, 0.5, 0.25], same=[0, 0, 0]))
    a = dict(demand="d", probability="p", cost=10, extra=12, capacity=80, price=18, salvage=2)
    s, t = act("recourse", f, **a)
    assert (
        s["recourse"]["first"],
        s["recourse"]["expected"],
        s["no_recourse"]["expected"],
        s["perfect_information"],
    ) == (80, 740, 640, 840)
    assert t["recourse"].extra.tolist() == [0, 20, 80]
    assert s["fixed_first"]["expected"] == 730
    s, t = act("recourse", f, signal="same", **a)
    assert t["recourse"].extra.nunique() == 1 and s["recourse"]["expected"] == 640


def test_regret():
    f = pd.DataFrame([[20, 40, 50], [10, 55, 80], [-10, 60, 100]], columns=list("abc"))
    for sign, d in [(1, "max"), (-1, "min")]:
        a = dict(direction=d, scenarios=list("abc"))
        s, t = act("regret", sign * f, **a)
        assert s["selected"].tolist() == [2] and t["alternatives"].max_regret.tolist() == [50, 20, 30]
        assert act("robust", sign * f, **a)[0]["selected"].tolist() == [1]
        assert "selected" not in act("stochastic", sign * f, **a)[0]
        assert act("stochastic", sign * f, probabilities=[0.25, 0.5, 0.25], **a)[0]["selected"].tolist() == [
            3
        ]
    f.iloc[1, 1] = np.nan
    assert "selected" not in act("regret", f, scenarios=list("abc"))[0]


def test_arithmetic():
    f = pd.DataFrame(dict(n=[10000], r=[0.35]))
    s, t = act(
        "sensitivity", f, value="n", rate="r", changes=[dict(points=5, cost=4000), dict(relative=0.05)]
    )
    assert t["sensitivity"].delta.tolist() == pytest.approx([500, 175])
    assert t["sensitivity"].break_even[0] == pytest.approx(8)


def test_paired():
    f = pd.DataFrame(dict(d=[-1, 0, 1, 2]))
    a = dict(
        nonnegative=["d"],
        draws=1000,
        plans=dict(base=dict(weights=dict(d=2)), new=dict(weights=dict(d=3), base=-1)),
    )
    s, t = act("simulate", f, **a)
    assert t["draws"].equals(act("simulate", f, **a)[1]["draws"])
    r = s["summary"][1]
    assert r["valid"] == r["paired"] == sum(t["shocks"].d >= 0)
    assert r["loss"] == r["behind"] == sum(t["shocks"].d == 0)


def test_simulation_named_baseline_is_independent_of_object_order():
    f = pd.DataFrame(dict(shock=[-1, 0, 1, 2]))
    plans = dict(alpha=dict(base=-1, weights=dict(shock=3)), zeta=dict(weights=dict(shock=2)))
    for options in (plans, dict(reversed(list(plans.items())))):
        s, tables = act("simulate", f, plans=options, baseline="zeta", draws=10000, seed=42)
        r = tables["risk"].set_index("plan").loc["alpha"]
        paired = tables["shocks"].shock
        assert s["baseline"] == r.compared_to == "zeta"
        assert r.behind == (paired < 1).sum() == 5061
        assert r.ahead == (paired > 1).sum() == 2453
        assert r.behind_rate == 0.5061 and r.paired == 10000
    with pytest.raises(ValueError, match="基准方案"):
        act("simulate", f, plans=plans, baseline="absent")


def test_registered_simulation_numeric_goal_and_chart(app):
    from test_v06_model import run
    from data_kratos.runtime import api
    from data_kratos.evidence.read_api import read_ref

    sid = api.open_session(app)
    ref = api.upload_source(app, sid, "shocks.csv", b"draw_id,x\n3,1\n4,2\n5,3\n")["ref"]
    results = run(
        app, sid, "plan.simulate@1", dict(t=ref), baseline="z", target=2, chart=True,
        plans=dict(a=dict(weights=dict(x=1)), z=dict(weights=dict(x=2))), draws=40,
    )

    def frame(key):
        data = read_ref(app.store, sid, results[key]["ref"])["data"]
        return pd.DataFrame(data["rows"], columns=data["columns"])

    assert "rates_chart" in results
    shocks, draws, rates = map(frame, ["shocks", "draws", "rates"])
    assert shocks._draw_id.tolist() == draws._draw_id.tolist() == list(range(1, 41))
    assert set(shocks.draw_id) <= {3, 4, 5}
    assert (rates.rate == rates["count"] / rates.denominator).all()
    assert rates.query("plan=='a' and event=='未达标'")["count"].item() == sum(shocks.x < 2)
    assert rates.query("plan=='a' and event=='落后基准'").rate.item() == 1


def test_joint_mip_matches_enumeration():
    f = pd.DataFrame(dict(a=[20, 10, -10], b=[40, 55, 60], c=[50, 80, 100], binary=[1] * 3))
    for key, i in [("regret", 1), ("robust", 0), ("stochastic", 2)]:
        s, t = act(
            key,
            f,
            linear=True,
            integer="binary",
            scenarios=list("abc"),
            probabilities=[0.25, 0.5, 0.25],
            constraints=[dict(column=[1, 1, 1], min=1, max=1)],
        )
        assert s["status"] == "模型内最优" and s["solves"] == 4
        assert t["solution"].quantity.tolist() == np.eye(3)[i].tolist()
        assert s["max_regret"] == [50, 20, 30][i]
    spec = dict(
        linear=True,
        scenarios=["a", "b"],
        constraints=[dict(column=[1], min=2, scenario="a"), dict(column=[1], max=1, scenario="b")],
    )
    s, t = act("robust", pd.DataFrame(dict(a=[-2], b=[1])), **spec)
    assert s["status"] == "无共同可行解" and s["benchmarks"] == [-4, 1]
    s, t = act("regret", pd.DataFrame(dict(a=[2], b=[1])), **spec)
    assert s["benchmarks"] == [None, 1] and s["solves"] == 2


def test_grid():
    x = np.arange(0, 101, 5)
    y = 100 - x
    v = 185 * x / (40 + x)
    w = 90 * y / (60 + y)
    m = np.column_stack([0.55 * v + 1.1 * w, v + w, 1.12 * v + 0.5 * w]) - 100
    f = pd.DataFrame(dict(id=x, expected=m @ np.array([0.2, 0.6, 0.2]), worst=m.min(axis=1)))
    s, t = act(
        "pareto",
        f,
        id="id",
        objectives=["expected", "worst"],
        directions=["max", "max"],
        tolerance=0.1,
        thresholds=[0],
    )
    assert list(s["frontier"]) == [50, 55, 60, 65, 70]
    assert list(s["priority"]) == [65] and list(t["thresholds"].choices[0]) == [60]


def test_simulation_support_and_dependency():
    f = pd.DataFrame(dict(a=[1, 2, 3], b=[-1, -2, -3]))
    s, t = act("simulate", f, draws=300, block=2, plans=dict(base=dict(weights=dict(a=1, b=1))))
    assert not t["draws"].base.any()
    specs = dict(
        normal=[0, 1],
        lognormal=[0, 1],
        uniform=[0, 1],
        triangular=[0, 0.5, 1],
        beta=[2, 3],
        binomial=[8, 0.5],
        poisson=[1],
    )
    dist = {k: dict(kind=k, args=v) for k, v in specs.items()}
    dist["d"] = dict(kind="discrete", values=[-1, 2], probabilities=[0.25, 0.75])
    args = dict(distributions=dist, plans=dict(base=dict(weights={"d": 1})), draws=20000)
    with pytest.raises(ValueError):
        act("simulate", f, **args)
    for seed in (42, 17):
        s, t = act("simulate", f, **args, seed=seed, independent=True)
        assert abs(s["summary"][0]["loss_rate"] - 0.25) < 0.02


def test_integer_frontier():
    f = pd.DataFrame(dict(a=[0, 4, 10], b=[10, 4, 0], binary=[1] * 3))
    s, t = act(
        "pareto",
        f,
        linear=True,
        integer="binary",
        objectives=["a", "b"],
        directions=["max", "max"],
        thresholds=[4, 11],
        weights=[0.5, 0.5],
        tolerance=6,
        constraints=[dict(column=[1] * 3, min=1, max=1)],
    )
    assert s["solves"] == 6 and s["incomplete"] == 1
    rows = t["frontier"].set_index("problem")
    assert rows.loc["floor=4", "first"] == rows.loc["priority", "second"] == 4
    assert rows.loc["weighted", "first"] in (0, 10)
