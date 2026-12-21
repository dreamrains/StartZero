import numpy as np
import pandas as pd
import pytest
from data_kratos.analysis._forecasting import forecast, scores


def run(name="compare", y=None, **kw):
    if y is None:
        y = np.tile(np.arange(10, 17), 10)
    f = pd.DataFrame(dict(day=pd.date_range("2025-01-01", periods=len(y)), qty=y))
    f["event"] = np.arange(len(y)) % 3
    f["known"] = "2024-12-01"
    a = dict(date="day", y="qty", freq="D", period=7, horizon=7)
    return forecast(f, {**a, **kw}, dict(fits=0), name, None)


def test_windows():
    _, s, t = run(candidates=["seasonal", "last"], origins=["2025-02-18", "2025-02-25"], windows=[0, 21])
    assert not s["failed"] and len(t["predictions"]) == 84
    assert t["errors"].query("method=='seasonal'").mae.max() == 0
    assert t["training"].query("window==21").groupby("origin").size().tolist() == [21] * 3
    assert t["errors"].query("method=='last'").mae.max() > 0


def test_croston():
    _, s, t = run("croston", [0, 4, 0, 0, 8, 0, 0, 2], horizon=11, alpha=0.5)
    assert s["examples"][0]["total"] == pytest.approx(16)
    assert t["runs"].events[0][-1] == [8, 4, 2.75]
    assert run("croston", [0, 4, np.nan, 0, 2])[1]["failed"]
    assert run("croston", [0, 0, 0])[1]["failed"]


def test_error():
    b = pd.DataFrame(
        dict(actual=[10, 20], prediction=[15, 15], low=[8, 17], high=[16, 18], scale=[0, 0], error=[5, -5])
    )
    r = scores(b, 2)
    assert (r["mae"], r["total_error"], r["coverage"]) == (5, 0, 0.5)
    assert np.isnan(r["mase"])


def test_late():
    args = dict(
        candidates=["calendar", "sarimax", "last"],
        external=dict(event="known"),
        cutoff="2025-03-04",
        lags=[1],
        order=[0, 0, 0],
    )
    y = np.random.default_rng(5).normal(30, 1, 70)
    st, s, t = run(y=y, **args)
    assert st and not s["failed"]
    y[-7:] = 999999
    assert run(y=y, **args)[2]["predictions"].equals(t["predictions"])
    assert run(**dict(args, external=dict(event="day")))[1]["failed"] == 2


@pytest.mark.parametrize(
    "name", "moving acf pacf kpss adf stl ljung ses holt damped winters arima sarima".split()
)
def test_models(name):
    _, s, t = run(name, np.random.default_rng(5).normal(30, 1, 70))
    assert not s["failed"], s
    if name == "stl":
        d = t["diagnostics"]
        np.testing.assert_allclose(d.trend + d.seasonal + d.residual, t["training"].value)


def test_holdout():
    for n in (1, 2):
        _, s, t = run("last", holdout=n, interval="heuristic")
        assert not s["failed"]
        assert t["predictions"].low.tail(7).notna().all() == (n == 2)


def test_registered_calendar_and_mip(app):
    from test_v06_model import run
    from data_kratos.runtime import api
    from data_kratos.evidence.read_api import read_ref

    sid = api.open_session(app)
    f = pd.DataFrame(
        dict(
            t=pd.date_range("2024-01-01", periods=35),
            y=np.arange(35) % 5,
            event=np.arange(35) % 5,
            published="2023-01-01",
        )
    )
    ref = api.upload_source(app, sid, "daily.csv", f.to_csv(index=False).encode())["ref"]
    r = run(
        app,
        sid,
        "time.calendar@1",
        dict(t=ref),
        date="t",
        y="y",
        cutoff="2024-01-28",
        horizon=7,
        external={"event": "published"},
        chart=True,
    )
    assert "series_chart" in r
    for changes in [{}, {"event": 3}]:
        q = run(app, sid, "plan.condition@1", dict(t=r["predictions"]["ref"]), changes=changes)
        stats = read_ref(app.store, sid, q["model_report"]["ref"])["data"]
        assert not stats["fits"]
        t = read_ref(app.store, sid, q["conditions"]["ref"])["data"]
        table = pd.DataFrame(t["rows"], columns=t["columns"])
        np.testing.assert_allclose(table.conditional, 3 if changes else table.base, atol=1e-9)
    ref = api.upload_source(app, sid, "pack.csv", b"cost,net\n18,10\n13,7")["ref"]
    q = run(app, sid, "plan.mip@1", dict(t=ref), objective="net", constraints=[dict(column="cost", max=100)])
    assert read_ref(app.store, sid, q["model_report"]["ref"])["data"]["objective"] == 54


def test_month_and_group():
    f = pd.DataFrame(
        dict(
            t=["2024-01-31", "2024-02-29", "2024-03-31", "2024-03-31"],
            q=[3, 4, 2, 7],
            group=["a", "a", "a", "b"],
        )
    )
    a = dict(
        date="t", y="q", freq="ME", group="group", aggregate="sum", horizon=2, candidates=["trend", "last"]
    )
    _, s, t = forecast(f, a, dict(fits=0), "compare", None)
    assert s["failed"] == 1
    assert set(t["predictions"].date.str[:10]) == {"2024-04-30", "2024-05-31"}
    assert t["subtotal"].groupby("method").complete.all().to_dict() == dict(last=True, trend=False)


def test_revisions():
    f = pd.DataFrame(
        dict(
            t=["2024-01-01", "2024-01-01", "2024-01-02", "2024-01-03"],
            known=["2024-01-01", "2024-01-03", "2024-01-02", "2024-01-03"],
            q=[3, 300, 5, 10],
        )
    )
    a = dict(
        date="t", y="q", published="known", origins=["2024-01-02"], horizon=2, candidates=["mean", "last"]
    )
    _, s, t = forecast(f, a, dict(fits=0), "compare", None)
    assert t["predictions"].prediction.tolist() == [4, 4, 5, 5, 105, 105, 10, 10]
    assert t["same_windows"].n.tolist() == [1, 1] and not t["same_windows"].windows.any()


def test_prior_errors_only():
    _, s, t = run(
        "last",
        np.arange(16),
        horizon=3,
        interval="empirical",
        origins=["2025-01-03", "2025-01-05", "2025-01-08", "2025-01-12"],
    )
    assert not s["failed"]
    assert t["runs"].calibration.tolist() == [[0, 0, 0], [1, 1, 0], [2, 2, 2], [3, 3, 3], [4, 4, 4]]
    assert t["runs"].total_calibration.tolist() == [0, 0, 2, 3, 4]
    assert t["runs"].total_band.iloc[-1].tolist() == [51, 51]
    assert t["errors"].query("step==1").iloc[0].coverage == 1


def test_input_status_and_ratio():
    f = pd.DataFrame(
        dict(day=["2024-01-01", "2024-01-01", "2024-01-02"], ok=["ok"] * 3, n=[1, 1, 1], d=[2, 8, 10])
    )
    a = dict(date="day", y="rate", status="ok", aggregate="ratio", numerator="n", denominator="d", horizon=2)
    _, s, t = forecast(f, a, dict(fits=0), "mean", None)
    assert t["predictions"].prediction[0] == pytest.approx(0.15)
    f.loc[2, "ok"] = "not_settled"
    assert forecast(f, a, dict(fits=0), "mean", None)[1]["failed"] == 1
