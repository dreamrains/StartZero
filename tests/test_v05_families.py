"""AC-STAT-15/16. Fixed benchmarks and changes in the set of comparisons."""
import pandas as pd
import pytest
from test_v05_comparisons import run

from data_kratos.analysis import _correlation, _families


def test_one_sample(app):
    out, e = run(app, "y\n8\n10\n12\n14", _families.ONE, outcome="y", unit="person", reference=10)
    assert e["valid_rows"] == [1, 2, 3, 4]
    assert out["statistic"] == pytest.approx(.77459667)
    assert out["df"] == 3 and out["difference"] == 1
    out, _ = run(app, "y\n"+"1\n"*2+"0\n"*8, _families.ONE, outcome="y", unit="person", reference=.5, event=1)
    assert out["p"] == pytest.approx(.109375)
    assert out["difference_ci95"][0] == pytest.approx(-.47478927)
    out, _ = run(app, "y\n1\n2\n3", _families.ONE, outcome="y", unit="person", reference=2, alternative="greater")
    assert out["p"] == .5 and out["ci95"][1] is None


RANK_H = (12/90*(8**2+13**2+24**2)/3-30)/(1-12/720)


@pytest.mark.parametrize("test,f", [("anova", 13), ("welch", 78/7), ("kruskal", RANK_H)])
def test_multiple(app, test, f):
    csv = "g,y\nA,1\nA,2\nA,3\nB,2\nB,3\nB,4\nC,5\nC,6\nC,7"
    kw = dict(unit="person", group="g", groups=list("ABC"), test=test, outcomes=["y"])
    out, e = run(app, csv, _families.MULTI, **kw, contrasts="all")
    assert out["overall"][0]["statistic"] == pytest.approx(f)
    assert e["rows"]["y"] == [[1, 2, 3], [4, 5, 6], [7, 8, 9]]
    assert [r["groups"] for r in out["contrasts"]] == [list(x) for x in ("AB", "AC", "BC")]
    controls, _ = run(app, csv, _families.MULTI, **kw, contrasts="control")
    assert len(controls["contrasts"]) == 2
    for n, rows in [(2, controls["contrasts"]), (3, out["contrasts"])]:
        assert rows[1]["holm"] == pytest.approx(n*rows[1]["p"])


def test_families():
    rows = [{"p": p} for p in (.04, .01, .03)]
    _families.holm(rows)
    assert [x["holm"] for x in rows] == pytest.approx([.06, .03, .06])
    frame = pd.DataFrame({"x": range(6), "y": [0, 1, 3, 2, 4, 5], "z": [1]*6})
    out, _, _ = _correlation.matrices(dict(unit="case", columns=list(frame), correlation_method="pearson",
                                          holm=True), frame)
    assert out["hypotheses"] == 3 and out["tests"][1]["holm"] is None
    assert out["tests"][0]["holm"] == pytest.approx(out["tests"][0]["p"]*3)
    frame["g"] = list("AABBCC")
    out, _ = _families.multiple(dict(groups=list("ABC"), group="g", outcomes=["x", "y"], test="chi2",
                                     unit="case", contrasts="control", event=2), frame)
    assert [t["statistic"] for t in out["overall"]] == pytest.approx([2.4, 2.4])
    assert len(out["contrasts"]) == 4



def test_multigroup_allocation_does_not_drop_missing_outcomes(app):
    raw = "g,y\n"+"\n".join([f"A,{i}" for i in range(15)] + ["B,0", "B,2", "B,3", "C,2", "C,"])
    s, _ = run(app, raw, _families.MULTI, groups=["A", "B", "C"], group="g", unit="user",
               outcomes=["y"], test="welch", planned_shares=[.5, .25, .25])
    assert s["srm"]["allocated"] == [15, 3, 2] and s["overall"][0]["n"] == [15, 3, 1]
    assert s["srm"]["statistic"] == pytest.approx(5.1)
    assert s["overall"][0]["p"] is None
