"""Controlled reuse is scoped to an authorized, complete, proven result."""
import pytest

from data_kratos.analysis import _decisions
from data_kratos.analysis import api as analysis
from data_kratos.contracts.errors import KratosError
from data_kratos.evidence.read_api import read_members
from data_kratos.runtime import api, _tools
from data_kratos.storage.api import read_execution


def test_recourse_reads_actual_policy_and_reuses_proven_solves_only(app, monkeypatch):
    sid = api.open_session(app)
    src = api.upload_source(app, sid, "cases.csv", b"d,p,same\n60,0.25,0\n100,0.5,0\n160,0.25,0\n")
    attempt = dict(session_id=sid, request_id="req_policy", attempt_id="att_policy", facts={}, question="")
    original = _decisions.order
    solves = []

    def order(*args):
        solves.append(1)
        return original(*args)

    monkeypatch.setattr(_decisions, "order", order)

    def call(i, *, alias="a", recompute=False, **params):
        args = dict(demand="d", probability="p", cost=10, extra=12, capacity=80, price=18, salvage=2, **params)
        return _tools.run_analysis(app, attempt, dict(mode="method", method="plan.recourse@1",
            inputs=[dict(name=alias, ref=src["ref"])], args=dict(input=alias, **args), recompute=recompute), str(i))

    first = call(1)
    assert len(solves) == 6
    policy = next(r for r in first["results"] if r.get("role") == "recourse")
    assert policy["returned"] == policy["row_count"] == 3 and policy["next_offset"] is None
    again = call(2)
    assert again["reused"] and first["execution_id"] == again["execution_id"] and len(solves) == 6
    renamed = call("alias", alias="t")
    assert renamed["reused"] and renamed["execution_id"] == first["execution_id"] and len(solves) == 6
    assert renamed["results"] == first["results"]
    assert [row[-1] for row in read_members(app.store, sid, policy["ref"])["rows"]] == [320, 760, 1120]
    revised = call(3, signal="same")
    assert len(solves) == 12 and not revised.get("reused")
    stats = next(r["stats"] for r in revised["results"] if r["kind"] == "summary")
    assert stats["distinct_signals"] == 1 and stats["recourse"]["expected"] == 640
    assert call(4, signal="same", recompute=True)["execution_id"] != revised["execution_id"]
    assert len(solves) == 18
    attempt.update(attempt_id="att_other", request_id="req_other")
    assert not call("new", alias="t").get("reused") and len(solves) == 24
    api.revoke_source(app, sid, src["ref"])
    with pytest.raises(KratosError):
        call(5)
    assert len(solves) == 24


def test_unproven_recourse_does_not_seed_alias_reuse(app, monkeypatch):
    sid = api.open_session(app)
    ref = api.upload_source(app, sid, "cases.csv", b"d,p\n60,0.25\n100,0.5\n160,0.25\n")["ref"]
    attempt = dict(session_id=sid, request_id="req_policy", attempt_id="att_policy", facts={}, question="")
    original = _decisions.order
    solves = []

    def order(*args):
        result, table = original(*args)
        solves.append(1)
        if len(solves) == 2:
            return {**result, "proven": False}, None
        return result, table

    monkeypatch.setattr(_decisions, "order", order)
    for alias, expected in [("a", 6), ("t", 12), ("u", 12)]:
        packet = _tools.run_analysis(app, attempt, dict(mode="method", method="plan.recourse@1",
            inputs=[dict(name=alias, ref=ref)], args=dict(input=alias, demand="d", probability="p",
            cost=10, extra=12, capacity=80, price=18, salvage=2)), alias)
        assert len(solves) == expected and bool(packet.get("reused")) == (alias == "u")
        receipt = read_execution(app.store, packet["execution_id"])["receipt"]
        assert ("preparation_key" in receipt) == (alias != "a")


def test_rank_alias_keeps_the_stated_unit_evidence(app):
    sid = api.open_session(app)
    ref = api.upload_source(app, sid, "prices.csv", b"a,t\n7,1\n2,8\n")["ref"]
    attempt = dict(session_id=sid, request_id="req_unit", attempt_id="att_unit", facts={}, question="a 列单位为元")

    def call(name, **binding):
        return _tools.run_analysis(app, attempt, dict(mode="method", method="rank.top@1",
            inputs=[dict(name=name, ref=ref, **binding)], args=dict(input=name, sort_by="a", n=1)), name)

    first = call("a")
    stated = call("t", source_units={"a": "元"})
    assert stated["execution_id"] != first["execution_id"] and not stated.get("reused")
    assert read_execution(app.store, stated["execution_id"])["inputs"][0]["unit_basis"]["units"] == {"a": "元"}
    assert call("u", source_units={"a": "元"})["execution_id"] == stated["execution_id"]


def test_rank_alias_preserves_description_revision_and_separate_save(app):
    sid = api.open_session(app)
    ref = api.upload_source(app, sid, "prices.csv", b"a,t\n7,1\n2,8\n")["ref"]
    attempt = dict(session_id=sid, request_id="req_rank", attempt_id="att_rank", facts={}, question="")

    def call(key, **options):
        return _tools.run_analysis(app, attempt, dict(mode="method", method="rank.top@1",
            inputs=[dict(name=key, ref=ref)], args=dict(input=key, sort_by="a", n=1, **options)), key)

    first = call("a")
    api.confirm_source_description(app, sid, ref, 0, dict(grain="每行一笔", columns={
        "a": dict(meaning="实付", unit="元")}))
    # A later edit does not change the revision already adopted by this attempt.
    assert call("t")["execution_id"] == first["execution_id"]
    original, = read_execution(app.store, first["execution_id"])["inputs"]
    assert original["description_revision"] is None
    # Isolate the adopted revision in the key, holding attempt and source constant.
    attempt["facts"]["descriptions"][original["source_id"]] = 1
    revised = call("r")
    assert not revised.get("reused") and revised["execution_id"] != first["execution_id"]
    assert read_execution(app.store, revised["execution_id"])["inputs"][0]["description_revision"] == 1
    assert call("u")["execution_id"] == revised["execution_id"]
    saved = call("v", save_as="排名")
    assert not saved.get("reused") and saved["results"][0]["kind"] == "table"
    assert read_members(app.store, sid, saved["results"][0]["ref"])["rows"] == [[7, 1]]


@pytest.mark.parametrize("method,params,changed,expected,other", [
    ("derive.columns@1", dict(formulas=[dict(name="delta", op="difference", left="a", right="t")]),
     dict(formulas=[dict(name="delta", op="difference", left="t", right="a")]), [5, -6, 1], [-5, 6, -1]),
    ("rank.top@1", dict(sort_by="a", n=1), dict(sort_by="t"), [7], [3]),
    ("decompose.change@1", dict(metric_column="a", dimension="store", date_column="day", aggregation="sum",
                               period_a=dict(start="2026-01-05", end="2026-01-06"),
                               period_b=dict(start="2026-01-07", end="2026-01-08")),
     dict(metric_column="t"), {"m": -4, "n": 4}, {"m": 7, "n": 3}),
])
def test_alias_reuses_only_one_bound_input_not_a_real_column(app, monkeypatch, method, params, changed, expected, other):
    sid = api.open_session(app)
    raw = b"a,t,store,day\n7,2,m,2026-01-05\n3,9,m,2026-01-08\n4,3,n,2026-01-08\n"
    source = api.upload_source(app, sid, "x.csv", raw)
    attempt = dict(session_id=sid, request_id="req_calc", attempt_id="att_calc", facts={}, question="")
    computed = []
    original = analysis._compute_method

    def observe(app, execution, *args, **kwargs):
        computed.append(execution["execution_id"])
        return original(app, execution, *args, **kwargs)

    monkeypatch.setattr(analysis, "_compute_method", observe)

    def call(key, alias, *, recompute=False, **overrides):
        packet = _tools.run_analysis(app, attempt, dict(mode="method", method=method, recompute=recompute,
            inputs=[dict(name=alias, ref=source["ref"])], args={**params, "input": alias, **overrides}), key)
        assert packet["status"] == "completed"
        return packet

    def actual(packet):
        obj = read_members(app.store, sid, packet["results"][0]["ref"])
        if method == "rank.top@1":
            return [r[0] for r in obj["data"]["preview"]]
        if method == "decompose.change@1":
            return {r[0]: r[obj["columns"].index("contribution")] for r in obj["rows"]}
        return [r[-1] for r in obj["rows"]]

    first = call("one", "a")
    assert actual(first) == expected
    for key, alias in [("same", "a"), ("alias", "t")]:
        again = call(key, alias)
        assert again["reused"] and again["execution_id"] == first["execution_id"]
        assert again["results"] == first["results"] and actual(again) == expected
    assert computed == [first["execution_id"]]
    execution = read_execution(app.store, first["execution_id"])
    assert execution["inputs"][0]["name"] == execution["spec"]["args"]["input"] == "a"
    assert actual(call("column", "t", **changed)) == other
    assert not call("explicit", "t", recompute=True).get("reused")
    source = api.replace_source_version(app, sid, "x", "x.csv", raw, 1)
    assert not call("version", "a").get("reused")
    attempt.update(attempt_id="att_next", request_id="req_next")
    assert not call("attempt", "t").get("reused")
    assert len(set(computed)) == 5
    api.revoke_source(app, sid, source["ref"])
    with pytest.raises(KratosError):
        call("withdrawn", "a")
    assert len(computed) == 5


def test_changed_pair_key_replaces_members_estimate_and_interval(app):
    from statistics import mean, stdev

    sid = api.open_session(app)
    raw = b"id,alternate,g,y\na,a,A,1\nb,b,A,4\nc,c,A,9\nd,d,A,15\na,a,B,3\nb,c,B,7\nc,d,B,14\ne,e,B,17\n"
    ref = api.upload_source(app, sid, "pairs.csv", raw)["ref"]
    readings = []
    for key, expected in [("id", {"a": 2, "b": 3, "c": 5}), ("alternate", {"a": 2, "c": -2, "d": -1})]:
        attempt = dict(session_id=sid, request_id="req_"+key, attempt_id="att_"+key, facts={}, question="")
        packet = _tools.run_analysis(app, attempt, dict(mode="method", method="compare.two_groups@1",
            inputs=[dict(name="t", ref=ref)], args=dict(unit=key, group="g", groups=["A", "B"],
            outcome="y", design="paired", aggregation="sum")), "call_"+key)
        result, = packet["results"]
        readings.append(result["ref"])
        stats = read_members(app.store, sid, result["ref"])["data"]
        actual = {m["id"]: m["values"][1]-m["values"][0] for m in stats["effects"]["members"]
                  if None not in m["values"]}
        assert actual == expected
        avg = mean(expected.values())
        half = 4.30265273*stdev(expected.values()) / 3**.5
        assert stats["difference"] == pytest.approx(avg)
        assert stats["ci95"] == pytest.approx([avg-half, avg+half])
    assert readings[0] != readings[1]
    assert read_members(app.store, sid, readings[0])["data"]["difference"] == pytest.approx(10/3)


def test_revised_cutoff_and_weights_are_actual_computations(app):
    sid = api.open_session(app)
    ref = api.upload_source(app, sid, "series.csv",
        b"start,first,last,w,v\n2025-01-01,0.2,0.1,1,3\n2025-01-11,0.8,0.5,3,1\n")["ref"]
    refs = []
    for i, (cutoff, weight, value) in enumerate([
        ("2025-01-09", "w", .1), ("2025-01-20", "w", .4), ("2025-01-20", "v", .2)]):
        attempt = dict(session_id=sid, request_id=f"req_{i}", attempt_id=f"att_{i}", facts={}, question="")
        metrics = [dict(column=c, position=n, weight=weight) for n, c in [(1, "first"), (7, "last")]]
        packet = _tools.run_analysis(app, attempt, dict(mode="method", method="curve.cohorts@1",
            inputs=[dict(name="t", ref=ref)], args=dict(start="start", cutoff=cutoff, metrics=metrics)), f"c{i}")
        item = next(r for r in packet["results"] if r.get("role") == "averages")
        page = read_members(app.store, sid, item["ref"])
        assert page["rows"][3][page["columns"].index("value")] == pytest.approx(value)
        refs.append(item["ref"])
    assert len(set(refs)) == 3


@pytest.mark.parametrize("save", [False, True])
def test_ranking_summary_and_saved_table_have_different_delivery_options(app, save):
    from conftest import final, last_packet, tool, verdict

    sid = api.open_session(app)
    ref = api.upload_source(app, sid, "scores.csv", b"id,x\na,3\nb,7\nc,7\n")["ref"]
    args = dict(input="t", sort_by="x", n=1)
    if save:
        args["save_as"] = "最高分"
    app.transport.steps[:] = [
        lambda _: tool("rank", "run_analysis", mode="method", method="rank.top@1",
                       inputs=[dict(name="t", ref=ref)], args=args),
        lambda _: final("已计算。<!--claims:none-->"),
        lambda _: verdict("b1"),
    ]
    api.submit_request(app, sid, "按原序取最高的一行" + ("，另存为最高分。" if save else "。"))
    packet = last_packet(app.transport.sent, "rank")
    tables = [v for v in packet["results"] if v["kind"] == "table"]
    if save:
        table, = tables
        assert table["table_cite"] and read_members(app.store, sid, table["ref"])["rows"] == [["b", 7]]
        assert table["ref"] == table["file_ref"].removeprefix("file:")
    else:
        assert not tables and all("table_cite" not in v for v in packet["results"])
        summary, = packet["results"]
        assert summary["kind"] == "summary" and summary["ref"]

