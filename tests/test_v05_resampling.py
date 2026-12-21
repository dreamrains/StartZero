"""AC-STAT-17/18. Resample analytical units rather than transactions."""
import pytest
from test_v05_comparisons import run


def ratio(app, text, **options):
    return run(app, "id,x,y\n"+text, "estimate.bootstrap@1", unit="id", target="ratio", numerator="x",
               denominator="y", seed=2, repetitions=400, **options)[0]


def test_different_weights(app):
    r = ratio(app, "1,1,1\n2,0,9")
    assert r["ratio"]["estimate"] == .1 and r["unit_ratio_mean"]["estimate"] == .5
    assert r["ratio"]["delta_variance"] == pytest.approx(.0324)
    assert r["ratio"]["ci95"] == [0, 1] and r["ratio"]["valid"] == 400
    a = ratio(app, "1,1,1\n2,0,0")
    assert 0 < a["ratio"]["invalid"] < 400 and a["ratio"]["ci95"] is None
    assert a["components"][0]["unit_ratio_n"] == 1
    b = ratio(app, "1,1,0\n2,0,0")
    assert b["ratio"]["estimate"] is None and b["ratio"]["invalid"] == 400


def test_split_rows_same_units_and_draws(app):
    single = ratio(app, "\n".join(f"{i},{i%5},10" for i in range(100)))
    split = ratio(app, "\n".join(f"{i},{i%5},5\n{i},0,5" for i in range(100)))
    for k in ["components", "bootstrap", "ratio", "unit_ratio_mean"]:
        assert single[k] == split[k]
    assert single["ratio"]["estimate"] == .2
    assert single["ratio"]["delta_variance"] == pytest.approx(.02/99)


def test_pair_as_one_draw(app):
    csv = "id,g,y\n1,A,1\n1,B,5\n2,B,6\n2,A,2\n3,A,0\n3,B,10\n4,A,2"
    def compute(target):
        return run(app, csv, "estimate.bootstrap@1", target=target, outcome="y", unit="id",
                   group="g", groups=["A", "B"], design="paired", repetitions=500)[0]
    assert compute("median")["median"]["estimate"] == 5
    assert compute("median_difference")["median_difference"]["estimate"] == 4
    s = compute("mean")
    assert s["mean"]["estimate"] == 6 and s["mean"]["ci95"] == [4, 10]
    assert s["unmatched"] == [1, 0]



def test_paired_ratios_split_units_and_zero_denominator_draws(app):
    header = "id,g,x,y\n"
    base = "1,A,1,2\n1,B,0,0\n2,A,0,4\n2,B,1,4\n3,A,1,5"
    split = base.replace("1,A,1,2", "1,A,0,1\n1,A,1,1").replace("2,B,1,4", "2,B,1,2\n2,B,0,2")

    def compute(rows):
        return run(app, header+rows, "estimate.bootstrap@1", design="paired", unit="id", group="g",
                   groups=["A", "B"], target="ratio", numerator="x", denominator="y",
                   seed=2, repetitions=400)[0]

    whole, parts = compute(base), compute(split)
    assert parts["n"] == [2, 2] and parts["unmatched"] == [1, 0]
    assert parts["components"][1]["zero_denominator"] == 1
    assert parts["ratio"]["estimate"] == pytest.approx(1/4-1/6)
    for key in ("ratio", "unit_ratio_mean"):
        assert parts[key] == whole[key]
        assert parts[key]["valid"] + parts[key]["invalid"] == 400
        assert 0 < parts[key]["invalid"] < 400
