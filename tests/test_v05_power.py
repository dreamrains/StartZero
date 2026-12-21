"""AC-STAT-06–10 and 12. Planning without uploaded observations."""
import pytest

from data_kratos.contracts.errors import Invalid
from data_kratos.evidence.read_api import read_members
from data_kratos.runtime import _tools, api
from data_kratos.storage.api import read_execution


def plan(app, design, solve, **params):
    sid = api.open_session(app)
    attempt = dict(session_id=sid, attempt_id="att_plan", request_id="req_plan", facts={}, question="")
    args = {"design": design, "solve": solve, "alpha": .05, "alternative": "two-sided", **params}
    packet = _tools.run_analysis(app, attempt, dict(mode="method", method="design.power@1",
                                 inputs=[], args=args), "call_plan")
    assert packet.get("status") == "completed", packet
    result, = packet["results"]
    assert read_execution(app.store, packet["execution_id"])["inputs"] == []
    data = read_members(app.store, sid, result["ref"])["data"]
    assert data == result["stats"] and data["assumptions"] == args
    return data


@pytest.mark.parametrize("design,params,delta,n", [
    ("independent_rate", dict(baseline=.1), .02, [3841, 3841]),
    ("paired_rate", dict(discordance=.14), .1, [114]),
    ("paired_rate", dict(discordance=.4), .1, [329]),
    ("independent_mean", dict(sd=[1, 1]), .5, [64, 64]),
    ("paired_mean", dict(sd=[1]), .5, [34]),
])
def test_first_feasible_and_inverse(app, design, params, delta, n):
    allocation = dict(ratio=1) if len(n) == 2 else {}
    result = plan(app, design, "size", **params, **allocation, power=.8, delta=delta, loss=[.1]*len(n))
    assert result["n"] == n and result["total"] == sum(n)
    assert result["previous_power"] < .8 <= result["power"]
    if len(n) == 1:
        assert result["observations"] == 2*n[0]
    if design == "independent_rate":
        assert result["recruit"] == [4268, 4268]
    mde = plan(app, design, "mde", **params, power=.8, n=n, direction="increase")
    assert 0 < mde["mde"] <= delta
    assert plan(app, design, "power", **params, n=n, delta=mde["mde"])["power"] == pytest.approx(.8)


def test_fixed_traffic_and_unattainable(app):
    n = [1000, 1000]
    assert plan(app, "independent_rate", "power", baseline=.1, n=n, delta=.02)["power"] == pytest.approx(.2981, abs=.0001)
    mde = plan(app, "independent_rate", "mde", baseline=.1, n=n, power=.8, direction="increase")
    assert mde["mde"] == pytest.approx(.04075, abs=.00001)
    assert "mde" not in plan(app, "paired_rate", "mde", discordance=.1, n=[3], power=.8, direction="increase")
    with pytest.raises(Invalid) as exc:
        plan(app, "paired_rate", "size", baseline=.1, delta=.05, power=.8)
    assert exc.value.path == ["args", "discordance"]


def test_unequal_allocation_loss_and_followup(app):
    base = dict(sd=[1, 2], delta=-.5, power=.8, ratio=1.5, alternative="less", daily=[8, 10], followup_days=7)
    complete = plan(app, "independent_mean", "size", loss=[0, 0], **base)
    loss = plan(app, "independent_mean", "size", loss=[.2, .5], **base)
    assert complete["n"] == loss["n"] == complete["recruit"]
    assert loss["previous_power"] < .8 <= loss["power"]
    assert loss["recruit"][1] == 2*loss["n"][1]
    assert loss["recruit_days"] == (2*loss["n"][1]+9)//10
    assert loss["observation_days"] == loss["recruit_days"]+7
    mde = plan(app, "independent_mean", "mde", n=loss["n"], direction="decrease",
               alternative="less", sd=[1, 2], power=.8)
    assert -.5 <= mde["mde"] < 0 and mde["power"] == pytest.approx(.8)
