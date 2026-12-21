"""Regression witnesses for the V0.7 independent review."""

from itertools import product
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

from data_kratos.analysis import _model_methods as mm
from data_kratos.analysis import _planning


def run(key, frame, *, prior=None, **args):
    audit = {"fits": 0}
    state, stats, tables = mm.compute(key + "@1", {"t": frame}, dict(input="t", **args), prior, audit)
    return stats, tables, audit, state


@pytest.mark.parametrize("offset,sign", [(10_000_000, 1), (43_000_001, -1), (0, 1)])
def test_integer_bound_and_regret(offset, sign):
    cost = [85, 64, 51, 27, 31, 5, 8, 2, 18, 81, 65, 91, 50, 61]
    net = [97, 73, 63, 54, 56, 93, 28, 81, 67, 1, 40, 85, 55, 4]
    optimum = max(
        sum(w * v for w, v in zip(net, x))
        for x in product(range(2), repeat=len(net))
        if sum(w * v for w, v in zip(cost, x)) <= 255
    )
    assert optimum == 549
    f = pd.DataFrame(dict(cost=cost + [0], net=np.array(net + [offset]) * sign, lo=[0] * 14 + [1], hi=1))
    f["b"] = f.net
    if sign < 0:
        f = f.iloc[::-1]
    expected = (optimum + offset) * sign
    opts = dict(lower="lo", upper="hi", constraints=[dict(column="cost", max=255)])
    direction = "max" if sign > 0 else "min"
    s, t, _, _ = run("plan.mip", f, objective="net", direction=direction, **opts)
    assert s["status"] == "模型内最优" and s["proven"] and s["gap"] == 0
    assert s["objective"] == s["bound"] == expected
    assert s["bound_kind"] == ("最大化的对偶上界" if sign == 1 else "最小化的对偶下界")
    x = t["solution"].quantity.to_numpy()
    assert x @ f.cost <= 255 and x @ f.net == expected
    for name in ["regret", "robust", "stochastic"]:
        s, t, _, _ = run(
            "plan." + name,
            f,
            linear=True,
            scenarios=["net", "b"],
            integer=True,
            direction=direction,
            probabilities=[0.4, 0.6],
            **opts,
        )
        assert s["benchmarks"] == [expected] * 2 and s["max_regret"] == 0
        if name == "regret":
            assert s["common_solve"]["bound_kind"] == "最小化的对偶下界"
            assert s["common_solve"]["bound"] == 0
        assert t["solves"].proven.all() and (t["scenarios"].regret == 0).all()
    s, t, _, _ = run(
        "plan.pareto",
        f,
        linear=True,
        objectives=["net", "b"],
        directions=[direction] * 2,
        integer=True,
        **opts,
    )
    assert s["incomplete"] == 0 and (t["frontier"]["first"] == expected).all()


@pytest.mark.parametrize("status,gap", [(0, 3.1e-6), (0, None), (1, 0.01), (0, 0)])
def test_uncertified_incumbent_preserved_without_exact_regret(monkeypatch, status, gap):
    actual = _planning.milp

    def stopped(*args, **kwargs):
        result = actual(*args, **kwargs)
        result.update(status=status, success=status == 0, mip_gap=gap, mip_dual_bound=result.fun - 10)
        return result

    monkeypatch.setattr(_planning, "milp", stopped)
    f = pd.DataFrame(dict(a=[3, 5], b=[4, 6], hi=[1, 1]))
    s, t, _, _ = run("plan.mip", f, objective="a", upper="hi")
    assert s["feasible"] and not s["proven"] and s["objective"] == 8 and s["bound"] == 18
    assert s["status"] != "模型内最优"
    s, t, _, _ = run("plan.regret", f, scenarios=["a", "b"], linear=True, upper="hi", integer=True)
    assert s["benchmarks"] == [None, None] and s["solves"] == 2 and "max_regret" not in s
    assert t["solves"].feasible.all() and not t["solves"].proven.any()
    s, t, _, _ = run(
        "plan.pareto", f, objectives=["a", "b"], linear=True, directions=["max"] * 2, upper="hi", integer=True
    )
    assert s["incomplete"] == 2 and t["frontier"].empty and "candidate" in t["solves"]
    s, t, _, _ = run(
        "plan.recourse",
        pd.DataFrame(dict(d=[10, 15], p=[0.5, 0.5])),
        demand="d",
        probability="p",
        cost=10,
        extra=12,
        price=18,
        capacity=8,
        salvage=2,
    )
    assert s["perfect_information"] is None and "fixed_first" not in s
    assert not s["recourse"]["proven"] and len(t["recourse"]) == 2


@pytest.mark.parametrize("name", ["regret", "robust", "stochastic"])
def test_scenario_integer_modes(name):
    f = pd.DataFrame(dict(a=[1, 4], b=[2, 2], flag=[1, 1], mixed=[0, 1]))
    for flag, expected in [(True, [0, 1]), ("flag", [0, 1]), (False, [0, 1.5]), ("mixed", [0.5, 1])]:
        # Objective is strictly increasing in b too, to avoid a robust tie.
        data = f.assign(b=[1, 3])
        s, t, _, _ = run(
            "plan." + name,
            data,
            linear=True,
            scenarios=["a", "b"],
            probabilities=[0.5, 0.5],
            constraints=[dict(column=[1, 1], max=1.5)],
            integer=flag,
        )
        assert s["status"] == "模型内最优"
        np.testing.assert_allclose(t["solution"].quantity, expected)


@pytest.mark.parametrize("value", [6, 6000])
@pytest.mark.parametrize(
    "freq,origin,cutoff", [("MS", "2025-02-01", "2025-03-01"), ("ME", "2025-01-31", "2025-02-28")]
)
def test_closed_month_and_future_truth(value, freq, origin, cutoff):
    dates = ["2025-01-01", "2025-01-14", "2025-02-01", "2025-02-25", "2025-03-01"]
    f = pd.DataFrame(dict(day=dates, y=[1, 2, 3, value, 7]))
    for pub in ({}, dict(published="day")):
        s, t, _, _ = run(
            "time.last",
            f,
            date="day",
            y="y",
            freq=freq,
            aggregate="sum",
            origins=[origin],
            cutoff=cutoff,
            **pub,
        )
        assert not s["failed"]
        assert t["training"].rows.iloc[0] == [1, 2]
        assert t["predictions"].prediction.tolist() == [3, value + 3]
        assert t["predictions"].actual.iloc[0] == value + 3
        assert t["predictions"].date.iloc[0].startswith("2025-02-")


def test_release_tie_transactions_and_snapshots():
    dates = ["2025-01-01", "2025-01-02", "2025-01-02", "2025-01-03"]
    f = pd.DataFrame(dict(day=dates, known=dates, y=[1, 2, 20, 30]))
    args = dict(date="day", y="y", published="known", holdout=1)
    for raw in (f, f.iloc[::-1]):
        for opts in ({}, dict(aggregate="last"), dict(aggregate="sum", revision="day")):
            s, t, _, _ = run("time.last", raw, **args, **opts)
            assert s["failed"] and t["predictions"].empty
        assert run("time.last", raw, **args, aggregate="sum")[1]["predictions"].prediction.iloc[0] == 22
    f.loc[2, "known"] = "2025-01-03"
    for raw in (f, f.iloc[::-1]):
        assert run("time.last", raw, **args)[1]["predictions"].prediction.iloc[0] == 2
    f.loc[2, "day"] = "2025-01-02 16:00"
    assert run("time.last", f, date="day", y="y", aggregate="last", holdout=1)[1]["training"].rows.iloc[
        1
    ] == [3]


def test_numeric_strings_and_missing():
    f = pd.DataFrame(dict(day=["2025-02-01"] * 2, y=["10", "20"], d=["50", "25"]))
    for mode, expected in [("sum", 30), ("ratio", 0.4)]:
        a = dict(date="day", y="y", aggregate=mode, numerator="y", denominator="d")
        assert run("time.last", f, **a)[1]["predictions"].prediction.item() == expected
        assert run("time.last", f.assign(y=["10", None]), **a)[0]["failed"] == 1


@pytest.mark.parametrize("column", ["campaign", "lag1", "_lag1", "trend", "weekday", "month"])
def test_calendar_feature_binding(column):
    q = np.random.default_rng(7).integers(1, 6, 36)
    f = pd.DataFrame(
        dict(day=pd.date_range("2025-01-01", periods=36), known="2024-12-01", y=[*(10 * q[:-1]), np.nan])
    )
    f[column] = q
    s, t, audit, state = run("time.calendar", f, date="day", y="y", lags=[1], external={column: "known"})
    assert audit["fits"] == 1 and t["predictions"].prediction.item() == pytest.approx(40)
    assert len(set(t["runs"].features[0])) == 5
    row = t["runs"].iloc[0]
    assert len(row.features) == len(row.levels) == len(row.coef)
    i = row.features.index(column)
    assert row.levels[i] is None and row.coef[i] == pytest.approx(10)
    assert row.intercept == pytest.approx(0)
    state["version"] = "frozen"
    for change, expected in [({}, 0), ({column: 2}, -20)]:
        s, _, audit, _ = run("plan.condition", f, prior=state, changes=change)
        assert s["version"] == "frozen" and audit["fits"] == 0 and s["mean_change"] == pytest.approx(expected)


def test_calendar_equation_matches_forecast_after_indicator_encoding():
    dates = pd.date_range("2025-01-09", periods=50)
    f = pd.DataFrame(dict(day=dates, fixed=12, known="2024-12-01"))
    f["y"] = 17 + np.arange(len(f)) * 0.6 + dates.day_of_week ** 2 - 11 * dates.month
    _, t, _, _ = run("time.calendar", f, date="day", y="y", external={"fixed": "known"},
                     cutoff=str(dates[-2].date()))
    row = t["runs"].iloc[0]
    assert "fixed" not in row.features and row.references == {"weekday": 0, "month": 1}
    values = dict(trend=49, weekday=dates[-1].day_of_week, month=dates[-1].month)
    estimate = row.intercept + sum(
        coef * (values[name] if level is None else int(values[name] == level))
        for name, level, coef in zip(row.features, row.levels, row.coef, strict=True)
    )
    assert estimate == pytest.approx(t["predictions"].prediction.item())
    assert estimate == pytest.approx(f.y.iloc[-1])


@pytest.mark.parametrize(
    "prob", [None, [], [1], [-1, 2], [0.5, 0.4], [np.nan, 0.5], ["0.1", "0.9"], "missing"]
)
def test_scenarios_without_probability_law(prob):
    spec = dict(kind="discrete", values=[-10, 90])
    if prob != "missing":
        spec["probabilities"] = prob
    s, t, _, _ = run(
        "plan.simulate",
        pd.DataFrame(dict(x=[1])),
        plans=dict(A=dict(weights=dict(x=1))),
        distributions=dict(x=spec),
        draws=1000,
        chart=True,
    )
    assert s["draws"] == 0 and "summary" not in s and "risk" not in t
    assert t["scenarios"].net.tolist() == [-10, 90] and "x" in s["missing"]


@pytest.mark.parametrize("prob", [[0.5, 0.5], [0.2, 0.8], [0, 1]])
def test_explicit_probabilities(prob):
    spec = dict(kind="discrete", values=[-10, 90], probabilities=prob)
    s, t, _, _ = run(
        "plan.simulate",
        pd.DataFrame(dict(x=[1])),
        plans=dict(A=dict(weights=dict(x=1))),
        distributions=dict(x=spec),
        draws=1000,
        seed=42,
    )
    assert s["draws"] == 1000
    assert t["risk"].loss.item() == sum(np.random.default_rng(42).random(1000) < prob[0])


def test_named_methods_and_comparison():
    f = pd.DataFrame(
        dict(day=pd.date_range("2025-01-01", periods=8), x=np.arange(8), y=[0, 4, 0, 0, 8, 0, 0, 2])
    )
    for family, name, other, args in [
        ("curve", "logistic", "linear", dict(x="x", y="y")),
        ("time", "croston", "mean", dict(date="day", y="y", horizon=11, alpha=0.5)),
    ]:
        key = family + "." + name
        assert "candidates" not in mm.SPECS[key + "@1"][2]
        with pytest.raises(ValueError, match="compare"):
            run(key, f, candidates=[other], **args)
        _, t, _, _ = run(family + ".compare", f, candidates=[name, other], **args)
        if family == "curve":
            assert t["comparison"].curve.tolist() == [name, other]
        else:
            assert t["runs"].total.tolist() == pytest.approx([16, 19.25])


def test_actual_fit_calls():
    from statsmodels.tsa.holtwinters import ExponentialSmoothing
    from statsmodels.tsa.statespace.sarimax import SARIMAX

    f = pd.DataFrame(dict(day=pd.date_range("2025-01-01", periods=8), y=[0, 4, 0, 0, 8, 0, 0, 2]))
    for name, cls, opts, expected in [
        ("winters", ExponentialSmoothing, dict(period=7), 0),
        ("arima", SARIMAX, dict(orders=[[1, 0, 0], [0, 0, 0]]), 2),
    ]:
        with patch.object(cls, "fit", autospec=True, side_effect=cls.fit) as spy:
            s, t, audit, _ = run("time." + name, f, date="day", y="y", **opts)
            assert audit["fits"] == s["fits"] == t["runs"].fits.sum() == spy.call_count == expected
            assert audit["candidates"] == 1 and not audit["retries"]

    original = SARIMAX.fit

    def fail_first(model, **kw):
        if kw["method"] == "lbfgs":
            raise ValueError("retry")
        return original(model, **kw)

    with patch.object(SARIMAX, "fit", autospec=True, side_effect=fail_first) as spy:
        s, t, audit, _ = run("time.arima", f, date="day", y="y", order=[0, 0, 0])
        assert spy.call_count == s["fits"] == 2 and audit["retries"] == 1


def test_monthly_labels_release_and_calendar():
    labels = pd.date_range("2024-01-01", periods=10, freq="MS")
    raw = pd.DataFrame(dict(day=labels, qty=np.arange(10) + 1, known=labels))
    # The source already contains point observations at month start, not flows.
    args = dict(date="day", y="qty", freq="MS", published="known", cutoff="2024-08-01")
    s, t, _, _ = run("time.last", raw, **args)
    assert not s["failed"] and t["predictions"].prediction.item() == 8
    # A closed month with a month-start label uses the previous month at that same instant.
    raw["event"] = np.arange(10) % 3
    raw["release"] = "2023-12-31"
    args.update(aggregate="sum", external=dict(event="release"))
    s, t, _, _ = run("time.calendar", raw, **args)
    assert not s["failed"] and t["training"].rows.tolist() == [[i] for i in range(1, 8)]
    assert t["predictions"].date.item().startswith("2024-08-01")
    raw.loc[7, "release"] = "2024-08-02"
    assert run("time.calendar", raw, **args)[0]["failed"] == 1
    # An explicit month end can close a leap February for either label.
    for freq in ["MS", "ME"]:
        args.update(freq=freq, cutoff="2024-02-29", external={})
        assert run("time.last", raw, **args)[1]["predictions"].prediction.item() == 2


def test_unfinished_common_and_inconsistent_benchmarks(monkeypatch):
    actual = _planning.milp
    f = pd.DataFrame(dict(a=[2, 5], b=[2, 5], hi=1))
    for corrupt in (False, True):

        def scenario(*args, **kwargs):
            result = actual(*args, **kwargs)
            if len(result.x) == 3 and not corrupt:
                result.update(status=1, success=False, mip_gap=0.01)
            if len(result.x) == 2 and corrupt:
                result.x[0] = 0
                result.update(fun=-5, mip_dual_bound=-5, mip_gap=0)
            return result

        monkeypatch.setattr(_planning, "milp", scenario)
        s, t, _, _ = run("plan.regret", f, scenarios=["a", "b"], linear=True, upper="hi", integer=True)
        assert s["status"] != "模型内最优" and s.get("max_regret") is None
        assert "solution" in t and len(t["solves"]) == 3
        if corrupt:
            assert t["scenarios"].regret.isna().all()
        else:
            assert s["unproven"][0]["problem"] == "common"


def test_unweighted_scenarios_with_multiple_factors():
    spec = dict(x=dict(kind="discrete", values=[1, 2]), y=dict(kind="discrete", values=[3, 4]))
    s, t, _, _ = run(
        "plan.simulate",
        pd.DataFrame(dict(x=[1])),
        plans=dict(A=dict(weights=dict(x=1, y=2))),
        distributions=spec,
        draws=500,
    )
    assert s["draws"] == 0 and set(s["missing"]) == {"x", "y"}
    assert t["scenarios"].net.isna().all()
    assert t["scenarios"].contribution.tolist() == [1, 2, 6, 8]


def test_discrete_without_support():
    s, t, _, _ = run(
        "plan.simulate",
        pd.DataFrame(dict(x=[1])),
        plans=dict(A=dict(weights=dict(x=1))),
        distributions=dict(x=dict(kind="discrete", probabilities=[0.2, 0.8])),
        chart=True,
    )
    assert s["draws"] == 0 and "values" in s["missing"]["x"] and t["scenarios"].empty


@pytest.mark.parametrize("freq", ["MS", "ME"])
@pytest.mark.parametrize("year", [2024, 2025])
@pytest.mark.parametrize("holdout", [1, 2])
def test_monthly_holdout_counts_closed_periods(freq, year, holdout):
    periods = pd.date_range(f"{year - 1}-12-01", periods=4, freq="MS")
    raw = pd.DataFrame(dict(d=periods, y=[1, 2, 3, 4]))
    for day in range(27, 32):
        cutoff = f"{year}-03-{day}"
        stats, tables, _, _ = run(
            "time.last",
            raw,
            date="d",
            y="y",
            freq=freq,
            aggregate="sum",
            holdout=holdout,
            cutoff=cutoff,
            windows=[0, 1],
        )
        closed = 4 if day == 31 else 3
        trained = closed - holdout
        assert stats["failed"] == 0 and stats["common_pairs"] == holdout
        first = tables["predictions"].iloc[:holdout]
        assert first.prediction.tolist() == [trained] * holdout
        assert first.actual.tolist() == list(range(trained + 1, closed + 1))
        assert first.actual_rows.tolist() == [
            [i] for i in range(trained + 1, closed + 1)
        ]
        assert tables["training"].rows[:trained].tolist() == [
            [i] for i in range(1, trained + 1)
        ]
        assert tables["training"].rows.iloc[trained] == [trained]
        assert tables["same_windows"].windows.tolist() == [1, 1]


def test_ms_point_holdout_and_month_end_publication():
    data = pd.DataFrame(dict(d=["2024-01-01", "2024-02-01", "2024-03-01"], y=[1, 2, 3]))
    opts = dict(date="d", y="y", freq="MS", cutoff="2024-03-01", holdout=1)
    _, t, _, _ = run("time.last", data, **opts)
    assert t["predictions"].prediction.tolist() == [2, 3]
    assert t["predictions"].actual.iloc[0] == 3
    # A revision of January released in February can affect truth, not January's close.
    revised = pd.DataFrame(
        dict(
            d=["2024-01-01", "2024-01-01", "2024-02-01"],
            known=["2024-01-31 22:00", "2024-02-01 00:00", "2024-02-29 18:00"],
            y=[1, 10, 2],
        )
    )
    _, t, _, _ = run(
        "time.last", revised, **opts, aggregate="sum", revision="d", published="known"
    )
    assert t["predictions"].prediction.tolist() == [1, 2]
    assert t["training"].rows.tolist() == [[1], [2], [3]]


def test_midnight_is_an_instant_in_training_and_scoring():
    f = pd.DataFrame(
        dict(
            d=["2025-01-01", "2025-01-02", "2025-01-02", "2025-01-03"],
            known=["2025-01-01", "2025-01-02", "2025-01-02 17:30", "2025-01-03"],
            y=[1, 2, 20, 30],
        )
    )
    args = dict(date="d", y="y", published="known")
    for cutoff, value in [
        ("2025-01-02T00:00:00", 2),
        ("2025-01-02 00:00:01", 2),
        ("2025-01-02T17:30", 20),
        ("2025-01-02", 20),
    ]:
        _, t, _, _ = run("time.last", f, cutoff=cutoff, holdout=1, **args)
        assert t["predictions"].actual.iloc[0] == value
        assert t["predictions"].prediction.tolist() == [1, value]
    origins = ["2025-01-02", "2025-01-02T00:00:00"]
    stats, t, _, _ = run("time.last", f, origins=origins, chart=True, **args)
    assert stats["common_pairs"] == 2
    assert t["predictions"].origin.tolist()[:2] == origins[::-1]
    assert t["predictions"].prediction.tolist() == [2, 20, 30]
    assert t["training"].rows.tolist()[:4] == [[1], [2], [1], [3]]
    assert len(t["series"].series.unique()) == 4


@pytest.mark.parametrize("freq", ["D", "MS", "ME"])
def test_midnight_does_not_close_an_aggregate(freq):
    d = ["2024-01-01", "2024-02-29"] if freq != "D" else ["2024-02-28", "2024-02-29"]
    f = pd.DataFrame(dict(d=d, y=[4, 9]))
    _, t, _, _ = run(
        "time.last",
        f,
        date="d",
        y="y",
        freq=freq,
        aggregate="sum",
        cutoff="2024-02-29",
        origins=["2024-02-29T00:00:00"],
    )
    assert t["predictions"].prediction.tolist() == [4, 9]
    assert t["predictions"].actual.iloc[0] == 9
    assert t["training"].rows.tolist() == [[1], [1], [2]]


@pytest.mark.parametrize("name", ["_date", "_row", "_stamp", "_known", "_released"])
def test_internal_names_remain_business_columns(name):
    q = np.random.default_rng(7).integers(1, 6, 36)
    data = pd.DataFrame(
        dict(
            d=pd.date_range("2025-01-01", periods=36),
            y=[*(10 * q[:-1]), np.nan],
            event=q,
            release="2024-12-01",
        )
    )
    for field in data:
        fields = {k: name if k == field else k for k in data}
        s, t, _, state = run(
            "time.calendar",
            data.rename(columns=fields),
            date=fields["d"],
            y=fields["y"],
            published=fields["release"],
            external={fields["event"]: fields["release"]},
            lags=[1],
        )
        assert not s["failed"] and t["predictions"].prediction.item() == pytest.approx(
            40
        )
        assert t["training"].value.tolist() == list(10 * q[:-1])
        assert t["runs"].external_versions[0][fields["event"]][-1]["_row"] == 36
        state["version"] = "original"
        _, out, audit, _ = run(
            "plan.condition", data, prior=state, changes={fields["event"]: 2}
        )
        assert audit["fits"] == 0 and out[
            "conditions"
        ].conditional.item() == pytest.approx(20)


def test_external_revision_at_midnight_is_bound_to_the_conditional_origin():
    q = np.random.default_rng(7).integers(1, 6, 36)
    f = pd.DataFrame(
        dict(
            _stamp=pd.date_range("2025-01-01", periods=36),
            _row=[*(10 * q[:-1]), np.nan],
            _known=q,
            _date="2024-12-01",
        )
    )
    f.loc[35, "_date"] = "2025-02-04 00:00"
    f.loc[36] = [pd.Timestamp("2025-02-05"), np.nan, 2, "2025-02-04 17:30"]
    day, midnight = "2025-02-04", "2025-02-04T00:00:00"
    stats, t, _, state = run(
        "time.calendar",
        f,
        date="_stamp",
        y="_row",
        external={"_known": "_date"},
        cutoff=day,
        origins=[midnight],
        lags=[1],
    )
    assert not stats["failed"]
    np.testing.assert_allclose(t["predictions"].prediction, [40, 20])
    assert [v["_known"][-1]["_row"] for v in t["runs"].external_versions] == [36, 37]
    state["version"] = "frozen"
    for origin, expected in [(midnight, 40), (day, 20)]:
        comparison, out, audit, _ = run(
            "plan.condition", f, prior=state, changes={"_known": 3}, origin=origin
        )
        assert comparison["original_schedule"] == {"_known": expected / 10}
        assert audit["fits"] == 0
        assert out["conditions"].base.item() == pytest.approx(expected)
        assert out["conditions"].conditional.item() == pytest.approx(30)
