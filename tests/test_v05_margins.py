"""AC-STAT-19/20. Both one-sided tests must agree with the unrounded limits."""
import pytest
from test_v05_comparisons import run
from test_v05_power import plan

from data_kratos.contracts.errors import Invalid


def compare(app, raw, bounds, better="lower", **kwargs):
    return run(app, "g,y\n"+raw, "compare.margins@1", group="g", groups=["A", "B"], outcome="y",
               alpha=.05, bounds=bounds, better=better, **kwargs)[0]


def test_noninferiority_lower_keeps_both_scales(app):
    data = "\n".join(f"A,{i}\nB,{i+1}" for i in range(8, 13))
    r = compare(app, data, [3])
    assert r["difference_direction"] == "B−A" and r["difference"] == 1 and r["bounds"] == [3]
    assert r["improvement_direction"] == "A−B" and r["improvement"] == -1
    assert r["improvement_bounds"] == [-3] and r["improvement_interval"][1] is None
    assert r["improvement_interval"][0] == pytest.approx(-2.85955, abs=.00001)
    assert r["p"] == pytest.approx(.04026, abs=.00001) and r["supported"]
    assert not compare(app, data, [-3])["supported"]


def test_welch_reversal_and_touch(app):
    data = "\n".join(f"A,{i}\nB,{i+1}" for i in range(8, 13))
    r = compare(app, data, [-3, 3])
    assert r["df"] == 8 and r["se"] == 1 and r["improvement"] == -1
    assert r["improvement_interval"] == pytest.approx([-2.85955, .85955], abs=.00001)
    assert [x["p"] for x in r["tests"]] == pytest.approx([.04026, .00197], abs=.00001)
    assert r["supported"] and not compare(app, data, [1])["supported"]
    assert not compare(app, data, [-r["improvement_interval"][0]])["supported"]
    with pytest.raises(Invalid):
        compare(app, data, [])


@pytest.mark.parametrize("second,p,passed", [(200, [.01783, .01783], True), (230, [.00019, .30494], False)])
def test_score_difference(app, second, p, passed):
    data = "\n".join(f"A,{int(i<200)}\nB,{int(i<second)}" for i in range(2000))
    r = compare(app, data, [-.02, .02], "higher", event=1)
    assert [x["p"] for x in r["tests"]] == pytest.approx(p, abs=.00001)
    assert r["supported"] is passed and r["tests"][0]["passed"]
    assert r["improvement_interval"][0] > -.02 and (r["improvement_interval"][1] < .02) is passed


@pytest.mark.parametrize("kind,values", [("independent_mean", dict(sd=[1, 1])), ("independent_rate", dict(baseline=.1))])
@pytest.mark.parametrize("alt,size", [("equivalence", 2), ("noninferiority", 1)])
def test_joint_region_power(app, kind, values, alt, size):
    b = .02 if "baseline" in values else .2
    params = dict(**values, alternative=alt, bounds=[-b, b][:size], better="higher", delta=0)
    r = plan(app, kind, "size", **params, power=.8, ratio=1, daily=[50, 50], loss=[0, 0], followup_days=7)
    assert r["previous_power"] < .8 <= r["power"]
    assert r["observation_days"] == (r["n"][0]+49)//50+7
    assert plan(app, kind, "power", **params, n=r["n"])["power"] == r["power"]

