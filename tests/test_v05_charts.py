"""Statistical chart data must come from the registered statistical execution."""
import pytest

from data_kratos.evidence.read_api import chart_html, read_members, read_ref
from data_kratos.runtime import _tools, api

POWER = dict(design="independent_rate", solve="size", baseline=.1, delta=.02, ratio=1,
             power=.8, alpha=.05, alternative="two-sided")


def draw(app, method, csv=None, **params):
    sid = api.open_session(app)
    inputs = [] if csv is None else [dict(name="t", ref=api.upload_source(app, sid, "test.csv", csv.encode())["ref"])]
    attempt = dict(session_id=sid, attempt_id="att_test", request_id="req_test", facts={}, question="")
    packet = _tools.run_analysis(app, attempt, dict(mode="method", method=method, inputs=inputs,
                                 args=params), "call_test")
    assert packet["status"] == "completed", packet.get("error")
    table, summary, chart = packet["results"]
    assert chart["kind"] == "chart" and chart["data_ref"] == table["ref"]
    data = read_members(app.store, sid, table["ref"])
    assert read_ref(app.store, sid, chart["ref"])["execution_id"] == packet["execution_id"]
    raw = chart_html(data, chart["chart"], chart["title"], table["scope"], table["ref"])
    assert table["ref"] in raw.decode() and b"Plotly.newPlot" in raw
    return data, summary["stats"], chart["chart"], raw


@pytest.mark.parametrize("curve,points", [("power", [1000, 3841]), ("size", [.01, .02])])
def test_power_curve(app, curve, points):
    data, s, _, _ = draw(app, "design.power@1", **POWER, chart=curve, points=points)
    assert data["rows"][-1][1] == pytest.approx(s["power"] if curve == "power" else s["n"][0])
    assert data["rows"][-1][2] == 7682


def test_did_missing_point(app):
    data, s, _, raw = draw(app, "compare.did@1", "g,t,y\nA,a,1\nA,b,2\nB,a,10", group="g", period="t",
                            outcome="y", groups=["A", "B"], periods=["a", "b"], unit="store", chart="trend")
    assert s["estimate"] is None and data["rows"][-1] == ["b", None, "B", 0]
    assert "缺值：b" in raw.decode()


def test_curve_respects_allocation_at_every_point(app):
    args = {**POWER, "solve": "power", "n": [1000, 5000]}
    data, s, _, _ = draw(app, "design.power@1", **args, chart="power", points=[1000, 2000, 3841])
    assert s["n"] == [1000, 5000] and s["power"] == pytest.approx(.4324, abs=.0001)
    assert s["curve_ratio"] == 1 and "5000" in s["limits"][-1]
    assert data["rows"][0][:3] == pytest.approx([1000, .2981, 2000], abs=.0001)
    assert data["rows"][0][data["columns"].index("B组有效人数")] == 1000


def test_interval_with_guides(app):
    raw = "g,y\n"+"\n".join(f"A,{i}\nB,{i+1}" for i in range(8, 13))
    data, s, spec, html = draw(app, "compare.margins@1", raw, group="g", groups=["A", "B"], outcome="y",
                              alpha=.05, better="lower", bounds=[-3, 3], chart="interval")
    assert data["rows"][0][1:4] == [-1, *s["improvement_interval"]]
    assert spec["guides"] == [0, -3, 3] and b"arrayminus" in html


def test_multiple_and_residual(app):
    raw = "g,y\nA,1\nA,2\nA,3\nB,2\nB,3\nB,4\nC,5\nC,6\nC,7"
    data, _, _, _ = draw(app, "compare.multiple@1", raw, unit="user", group="g", groups=list("ABC"),
                         outcomes=["y"], test="welch", contrasts="control", chart="interval")
    assert [r[1] for r in data["rows"]] == [1, 4]
    data, _, _, _ = draw(app, "regression.fit@1", raw, unit="user", features=["g"], references={"g": "A"},
                         outcome="y", model="ols", chart="residual")
    assert data["rows"][-1] == pytest.approx([6, 1, 9])



def test_table_only_projects_numeric_cells_without_a_chart(app):
    raw = "g,y\nA,1\nA,2\nA,3\nB,2\nB,3\nB,4\nC,5\nC,6\nC,7"
    sid = api.open_session(app)
    ref = api.upload_source(app, sid, "three.csv", raw.encode())["ref"]
    call = dict(mode="method", method="compare.multiple@1", inputs=[dict(name="t", ref=ref)],
                args=dict(unit="user", group="g", groups=list("ABC"), outcomes=["y"], test="welch",
                          contrasts="control", table=True))
    packet = _tools.run_analysis(app, dict(session_id=sid, attempt_id="att_test", request_id="req_test",
                                 facts={}, question=""), call, "call_test")
    table, summary = packet["results"]
    assert table["kind"] == "table" and summary["kind"] == "summary"
    full = read_members(app.store, sid, table["ref"])
    assert [r[4] for r in full["rows"]] == [None, 1, 4]
    assert full["rows"][-1][-1] == summary["stats"]["contrasts"][-1]["holm"]



def test_logit_interval_units_are_log_odds(app):
    import math

    raw = "x,y\n" + "\n".join(f"{x},{int(i < 1+x)}" for x in [0, 1] for i in range(4))
    table, _, spec, _ = draw(app, "regression.fit@1", raw, unit="user", features=["x"],
                             outcome="y", event=1, model="logit", chart="interval")
    assert table["rows"][0][1] == pytest.approx(math.log(3))
    assert spec["unit"] == "对数赔率系数"
