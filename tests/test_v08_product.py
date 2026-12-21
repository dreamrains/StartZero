"""AC-EDA-08. Independent replacement oracle and registered receipts."""
from fractions import Fraction
from itertools import permutations
import json
from math import factorial, prod

import pytest

from data_kratos.analysis import _methods, _product, _worker
from data_kratos.contracts.errors import Invalid
from data_kratos.evidence.read_api import read_members
from data_kratos.runtime import _tools, api
from data_kratos.storage.api import read_execution


def params(a, b, **kwargs):
    return dict(periods=["第一期", "第二期"], factors=[dict(name=str(i), before=x, after=y)
                for i, (x, y) in enumerate(zip(a, b, strict=True))], **kwargs)


def run(a, b, **kwargs):
    fn = _methods.get(_product.ID)
    return fn.run(fn.validate(params(a, b, **kwargs), {}), None, {})


@pytest.mark.parametrize("a,b", [
    ([1000, 100], [800, 130]), ([2, 3, 4], [3, 4, 5]), ([0, 2, 3, -4], [-1, 0, 3, 2]),
    ([2, 0], [4, 0]), ([2, 3], [1, 6]), ([1, 2, 3, 4, 5], [2, 2, 3, 4, 5])])
def test_exact_average_of_replacement_orders(a, b):
    n = len(a)
    expected = [0]*n
    for order in permutations(range(n)):
        base = list(a)
        for i in order:
            before = prod(base)
            base[i] = b[i]
            expected[i] += prod(base) - before
    expected = [Fraction(x, factorial(n)) for x in expected]
    result = run(a, b)
    assert list(map(Fraction, result.table.exact_value)) == expected
    assert list(map(Fraction, run(a[::-1], b[::-1]).table.exact_value)) == expected[::-1]
    assert Fraction(result.stats["exact_sum"]) == sum(expected) == prod(b)-prod(a)
    if prod(a) == prod(b):
        assert result.table.contribution_pct.isna().all()


def test_expansion_order_unknown_and_reported_change():
    a, b = [2, 3, 4], [3, 4, 5]
    assert list(run(a, b, method="interactions").table.contribution) == [12, 8, 6, 4, 3, 2, 1]
    assert list(run(a, b, order=["0", "1", "2"]).table.contribution) == [12, 12, 12]
    reverse = run(a, b, order=["2", "1", "0"])
    assert list(reverse.table.contribution) == [6, 10, 20]
    assert [json.loads(x)[0] for x in reverse.table.factors] == ["2", "1", "0"]
    assert run([.1, .2], [.2, .3], scale=100, totals=[2, 6]).stats["exact_sum"] == "4"
    for bad in [dict(order=["0", "0", "2"]), dict(method="ordered"), dict(scale=-1),
                dict(method="shapley", order=["2", "1", "0"]), dict(method="bad")]:
        with pytest.raises(Invalid):
            run(a, b, **bad)
    unknown = run([0, None], [2, 3], totals=[0, 6])
    assert unknown.table is None and unknown.stats["reported_change"] == 6
    assert unknown.stats["products"] == [None, 6] and not unknown.stats["allocated"]
    mismatch = run(a, b, totals=[24, 61])
    assert mismatch.table is None and mismatch.stats["reported_change"] == 37 and mismatch.stats["product_change"] == 36
    assert run(a, b, comparable=False).stats["product_change"] is None


def test_scale_budget_and_cancellation(monkeypatch):
    values = [1]*24
    assert len(run(values, values).table) == 24
    with pytest.raises(Invalid, match="完整交互"):
        run(values, values, method="interactions")
    args = _product.validate(params(values, values), {})
    calls = iter([False, False, True])
    with pytest.raises(InterruptedError):
        _product.decompose(args, None, {}, lambda: next(calls))
    monkeypatch.setattr(_worker, "MAX_MEMBER_BYTES", 20)
    with pytest.raises(Invalid, match="字节"):
        _product.decompose(args, None, {})


@pytest.mark.parametrize("file", [True, False])
def test_author_packet_and_registered_table(app, file):
    sid = api.open_session(app)
    attempt = dict(session_id=sid, attempt_id="att_product", request_id="req_product", facts={}, question="按元核算")
    inputs = []
    args = params([1000, 100], [800, 130], unit="元")
    if file:
        src = api.upload_source(app, sid, "work.csv", b"count,price\n800,130\n1000,100\n")
        inputs.append(dict(name="t", ref=src["ref"]))
        api.confirm_source_description(app, sid, src["ref"], 0, dict(grain="每行一期", columns={
            "price": dict(meaning="单价", unit="元/件")}))
        args.update(rows=[2, 1], factors=["count", "price"])
    packet = _tools.run_analysis(app, attempt, dict(mode="method", method=_product.ID, inputs=inputs, args=args), "product")
    assert packet["status"] == "completed", packet
    table, summary = packet["results"]
    actual = read_members(app.store, sid, table["ref"])
    assert [row[2] for row in actual["rows"]] == [-23000, 27000]
    assert summary["stats"]["exact_sum"] == "4000"
    assert summary["stats"]["unit"] == "元"
    assert "不能证明因果" in str(summary["stats"]["limits"])
    if file:
        assert summary["stats"]["factors"][1]["unit"] == "元/件"
    assert len(read_execution(app.store, packet["execution_id"])["inputs"]) == int(file)


@pytest.mark.parametrize("when", ["during", "before_register", "none"])
def test_large_expansion_polls_by_time_and_rechecks_before_registration(app, monkeypatch, when):
    from data_kratos.analysis import api as analysis

    sid = api.open_session(app)
    attempt = dict(session_id=sid, attempt_id="att_poll", request_id="req_poll", facts={}, question="完整展开")
    args = params([1]*10, [2]*10, method="interactions")
    polls, ticks = [], []

    def tick():
        ticks.append(None)
        return 5.0 if when != "during" or len(ticks) < 100 else 6.0

    def stop():
        polls.append(len(ticks))
        return when != "none" and len(polls) == 2

    monkeypatch.setattr(analysis, "monotonic", tick)
    packet = _tools.run_analysis(app, attempt, dict(mode="method", method=_product.ID, inputs=[], args=args),
                                 "check", cancelled=stop)
    assert len(polls) == 2
    if when == "none":
        assert packet["status"] == "completed"
        table = packet["results"][0]
        assert len(read_members(app.store, sid, table["ref"])["rows"]) == 1023
    else:
        assert (polls[-1] == 100) if when == "during" else (polls[-1] > 1023)
        assert packet["results"] == [] and packet["status"] != "completed"
        assert read_execution(app.store, packet["execution_id"])["error"]["type"] == "InterruptedError"
