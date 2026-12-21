"""AC-STAT-02, 03, 11. Exercise the actual tool, member store and access checks."""
import math

import pytest

from data_kratos.contracts.errors import Denied, Invalid
from data_kratos.evidence.read_api import read_members
from data_kratos.runtime import _tools, api
from data_kratos.storage.api import read_execution


def run(app, csv, method="compare.two_groups@1", **args):
    sid = api.open_session(app)
    ref = api.upload_source(app, sid, "test.csv", csv.encode())["ref"]
    attempt = dict(session_id=sid, attempt_id="att_test", request_id="req_test", facts={}, question="")
    packet = _tools.run_analysis(app, attempt, dict(mode="method", method=method,
                                 inputs=[dict(name="t", ref=ref)], args=args), "call_test")
    assert packet.get("status") == "completed", packet
    result, = packet["results"]
    execution = read_execution(app.store, packet["execution_id"])
    assert execution["receipt"]["method"] == method
    assert execution["inputs"][0]["ref"] == ref
    assert args.items() <= execution["receipt"]["params"].items()
    data = read_members(app.store, sid, result["ref"])["data"]
    assert data.pop("effects") == execution["receipt"]["effects"]
    assert result["stats"] == data
    api.revoke_source(app, sid, ref)
    with pytest.raises(Denied):
        read_members(app.store, sid, result["ref"])
    return data, execution["receipt"]["effects"]


PAIR = "id,g,y\nu1,A,4\nu1,A,6\nu1,B,12\nu2,B,19\nu2,A,20\nu3,A,30\nu3,B,36\nu4,A,40\nu5,B,50"
INDEPENDENT = "id,g,y\na,A,10\nb,A,12\nc,A,14\nd,B,11\ne,B,14\nf,B,17"


def compare(app, csv, **args):
    return run(app, csv, **{"unit": "id", "group": "g", "groups": ["A", "B"], "outcome": "y",
                            "design": "paired", **args})


@pytest.mark.parametrize("aggregation,first,diff", [("sum", 10, 7/3), ("mean", 5, 4)])
def test_complete_pairs(app, aggregation, first, diff):
    s, e = compare(app, PAIR, aggregation=aggregation)
    assert {u["id"]: u["values"] for u in e["members"]} == {
        "u1": [first, 12], "u2": [20, 19], "u3": [30, 36], "u4": [40, None], "u5": [None, 50]}
    assert s["complete_pairs"] == 3 and s["unmatched"] == [1, 1]
    assert s["difference"] == pytest.approx(diff)
    assert s["test"] == "paired_t" and s["df"] == 2
    if aggregation == "sum":
        radius = math.sqrt(37)/3 * 4.30265273
        assert s["ci95"] == pytest.approx([diff-radius, diff+radius])


@pytest.mark.parametrize("test", ["auto", "t", "mannwhitney", "pooled_t"])
def test_independent(app, test):
    s, _ = compare(app, INDEPENDENT, design="independent", test=test)
    assert s["means"] == [12, 14] and s["n"] == [3, 3] and s["difference"] == 2
    if test == "mannwhitney":
        assert s["statistic"] == 6.5 and s["ci95"] is None
    else:
        assert s["se"] == pytest.approx(math.sqrt(13/3))
        assert s["df"] == pytest.approx(4 if test == "pooled_t" else 338/97)


@pytest.mark.parametrize("test", ["mannwhitney", "chi2"])
def test_incompatible(app, test):
    s, _ = compare(app, PAIR, aggregation="sum", test=test, target="mean")
    assert s["difference"] == pytest.approx(7/3) and s["test"] is None and s["p_two_sided"] is None


@pytest.mark.parametrize("extra", ["", "\nb,A,20\nb,B,21"])
def test_degenerate(app, extra):
    s, _ = compare(app, "id,g,y\na,A,3\na,B,4"+extra)
    assert s["difference"] == 1 and s["statistic"] is s["ci95"] is s["p_two_sided"] is None


def test_overlap_and_assignment(app):
    rows = [f"{i},{g},{g},{int(i%50 < (15 if i<50 else 30))}" for i in range(100)
            for g in ["A" if i < 50 else "B"]]
    source = "id,original,g,y\n" + "\n".join(rows + ["0,A,B,1", "28,A,B,0", "59,B,A,1", "90,B,A,0"])
    args = dict(design="independent", test="chi2", aggregation="unique")
    s, e = compare(app, source, assignment="original", **args)
    assert s["assigned"] == s["n"] == [50, 50] and s["crossed_by_assignment"] == [2, 2]
    assert s["overlap_fraction"] == .04 and s["exposed"] == [52, 52]
    assert s["counts"] == [[15, 35], [30, 20]] and s["df"] == 1 and s["correction"] is False
    assert [u["assignment_index"] for u in e["members"]] == [0]*50+[1]*50
    assert s["expected"] == [[22.5, 27.5]]*2
    for extra in ("", "\n0,B,A,1"):
        s, _ = compare(app, source+extra, **args, **({"assignment": "original"} if extra else {}))
        assert s["n"] == [52, 52] and s["test"] is None and s["overlap"] == 4
    s, _ = compare(app, source, design="paired", aggregation="unique")
    assert s["complete_pairs"] == 4 and s["unmatched"] == [48, 48]


@pytest.mark.parametrize("kind", ["full", "missing", "one", "zero"])
def test_did(app, kind):
    rows = ["g,t,y"]
    for i, center in enumerate([10, 12, 15, 22]):
        if kind == "missing" and i == 3:
            continue
        for delta in {"one": [0], "zero": [0, 0]}.get(kind, [-1, 1]):
            rows.append(f"{'AABB'[i]},{'xyxy'[i]},{center+delta}")
    s, e = run(app, "\n".join(rows), "compare.did@1", group="g", groups=["A", "B"],
               period="t", periods=["x", "y"], unit="门店", outcome="y")
    assert [v["mean"] for v in s["cells"]] == [10, 12, 15, None if kind == "missing" else 22]
    assert s["control_change"] == 2 and s["estimate"] == (None if kind == "missing" else 5)
    assert s["observation_unit"] == "门店" and s["outcome_unit"] is None
    assert s["se"] == {"full": 2, "zero": 0}.get(kind)
    if kind == "full":
        assert e["cell_rows"] == [[1, 2], [3, 4], [5, 6], [7, 8]]
        assert s["ci95"] == pytest.approx([1.080072, 8.919928])
        assert s["p_two_sided"] == pytest.approx(.01241933)
    else:
        assert s["ci95"] is s["p_two_sided"] is None


def test_bad_roles(app):
    for key, value in [("unit", "no"), ("groups", ["a", "a"]), ("test", "bad")]:
        with pytest.raises(Invalid) as exc:
            compare(app, PAIR, **{key: value})
        assert exc.value.path == ["args", key]


@pytest.mark.parametrize("operation,expected", [("sum", [50, 18, -32]), ("ratio_of_sums", [10, 9, -1])])
def test_legacy_group_windows(app, operation, expected):
    sid = api.open_session(app)
    csv = b"day,g,x,n\n2026-01-01,A,30,1\n2026-01-01,A,20,4\n2026-01-02,A,18,2"
    ref = api.upload_source(app, sid, "windows.csv", csv)["ref"]
    attempt = dict(session_id=sid, attempt_id="att_legacy", request_id="req_legacy", facts={}, question="")
    args = dict(group_by=["g"], date_column="day", metric_column="x", aggregation=operation,
                period_a=dict(start="2026-01-01", end="2026-01-01"),
                period_b=dict(start="2026-01-02", end="2026-01-02"))
    if operation == "ratio_of_sums":
        args["denominator_column"] = "n"
    packet = _tools.run_analysis(app, attempt, dict(mode="method", method="compare.groups@1",
                                 inputs=[dict(name="t", ref=ref)], args=args), "call_legacy")
    table, summary = packet["results"]
    row, = read_members(app.store, sid, table["ref"])["rows"]
    assert row[0] == "A" and [row[5], row[10], row[11]] == expected
    assert summary["stats"]["group_by"] == ["g"]


def test_allocation_and_outcome_populations(app):
    data = "id,g,y,base,days\na,A,2,1,7\nb,A,4,3,7\nc,B,3,3,7\nd,B,5,5,2\ne,B,,4,7"
    s, e = compare(app, data, design="independent", assignment="g", planned_share=.5,
                   baseline="base", followup="days", window=7)
    assert s["srm"] == dict(n=[2, 3], first_probability=.5, p=1)
    assert s["baseline"]["means"] == [2, 4] and s["baseline"]["n"] == [2, 3]
    assert s["missing_outcomes"] == [0, 2] and s["n"] == [2, 1]
    assert e["excluded"]["incomplete_window"] == [4] and e["excluded"]["invalid_outcome"] == [5]
    assert s["p_two_sided"] is None


def test_rank_reference_follows_second_group_even_when_reordered(app):
    # Two ties contribute half a win each.
    data = "id,g,y\na,A,0\nb,A,0\nc,A,10\nd,B,0\ne,B,13"
    ab, _ = compare(app, data, design="independent", test="mannwhitney")
    ba, _ = compare(app, data, design="independent", test="mannwhitney", groups=["B", "A"])
    assert ab["statistic_group"] == "B" and ab["statistic"] == 4
    assert ba["statistic_group"] == "A" and ba["statistic"] == 2
    assert ab["p_two_sided"] == ba["p_two_sided"]


def test_same_skew_different_estimands(app):
    amounts = [0]*900+[100]*100+[0]*800+[40]*200
    csv = "id,g,y\n" + "\n".join(f"{i},{'AB'[i//1000]},{y}" for i, y in enumerate(amounts))
    mean, _ = compare(app, csv, design="independent", target="mean")
    rank, _ = compare(app, csv, design="independent", target="distribution")
    assert mean["test"] == "welch" and mean["difference"] == -2
    assert mean["p_two_sided"] == pytest.approx(.06319, abs=.00001)
    assert rank["test"] == "mannwhitney" and rank["statistic"] == 540000
    assert rank["p_two_sided"] == pytest.approx(5.92e-7, rel=.002)


def test_unresolved_repeats_and_design(app):
    s, _ = compare(app, PAIR)
    assert s["test"] is None and s["n"] == [2, 2]
    s, _ = compare(app, PAIR, design="unknown", aggregation="sum")
    assert s["test"] is None and s["observed"] == [4, 4]
    s, _ = compare(app, INDEPENDENT, design="independent", groups=["B", "A"])
    assert s["difference"] == -2 and s["means"] == [14, 12]


@pytest.mark.parametrize("cells,p", [([48, 12, 2, 38], .012939453125), ([35, 25, 15, 25], .1538599442)])
def test_mcnemar_counts(app, cells, p):
    pairs = [pair for pair, count in zip([(0, 0), (0, 1), (1, 0), (1, 1)], cells) for _ in range(count)]
    csv = "id,g,y\n"+"\n".join(f"{i},A,{a}\n{i},B,{b}" for i, (a, b) in enumerate(pairs))
    s, _ = compare(app, csv, target="rate", event=1)
    assert s["transitions"] == [cells[:2], cells[2:]] and s["difference_pp"] == pytest.approx(10)
    assert s["p_two_sided"] == pytest.approx(p) and s["test"] == "mcnemar_exact"
    assert (s["ci95"][0] > 0) == (cells[1] == 12)


def test_independent_binary(app):
    csv = "id,g,y\n"+"\n".join(f"{g}{i},{g},{int(i<k)}" for g, k in [("A", 400), ("B", 460)] for i in range(4000))
    s, _ = compare(app, csv, design="independent", target="rate", event=1)
    assert s["events"] == [400, 460] and s["n"] == [4000]*2
    assert s["difference_pp"] == pytest.approx(1.5) and s["p_two_sided"] == pytest.approx(.03033, abs=.00001)
    assert s["ci95"] == pytest.approx([.00142, .02859], abs=.00001)
    sparse = "id,g,y\n1,A,1\n2,A,1\n3,B,0\n4,B,0"
    s, _ = compare(app, sparse, design="independent", event=1)
    assert s["test"] == "fisher" and s["p_two_sided"] == pytest.approx(1/3)
    s, _ = compare(app, "id,g,y\n1,A,1\n1,B,1\n2,A,0\n2,B,0\n3,A,1", event=1)
    assert s["discordant"] == 0 and s["unmatched"] == [1, 0] and s["p_two_sided"] is None


def test_experiment_quality_and_stopping(app):
    raw = "id,g,y,assigned,days,level\n1,A,1,A,7,H\n2,B,0,B,7,H\n3,,1,A,2,L\n4,B,,B,7,L\n5,B,1,B,7,L"
    options = dict(assignment="assigned", design="independent", target="rate", event=1, followup="days",
                   window=7, stratum="level", baseline_category="level", experiment="aa")
    out, _ = compare(app, raw, planned_share=.5, **options)
    assert out["assigned"] == [2, 3] and out["n"] == [1, 2] and out["missing_outcomes"] == [1, 1]
    assert out["excluded"]["incomplete_window"] == 1 and out["no_exposure"] == 1
    assert out["stratum"]["rows"][1]["n"] == [1, 2] and out["stratum"]["rows"][0]["srm_p"] == 1
    assert out["srm"] == dict(n=[2, 3], first_probability=.5, p=1)
    assert out["baseline_category"]["rows"][0]["shares"] == [.5, 1/3]
    stopped, _ = compare(app, raw, quota=[3, 2], stopping="repeated", **options)
    assert "srm" not in stopped and all("srm_p" not in row for row in stopped["stratum"]["rows"])
    assert stopped["deviations"] == [-1, 1] and stopped["p_two_sided"] is None
    assert stopped["difference"] == -.5 and stopped["ci95"] is None

    # 同一随机概率下，两层分别 1:1 和 1:2，整体用五名原分配者，不以满窗人数替代。
    checked, _ = compare(app, raw, planned_share=.8, stopping="repeated", **options)
    assert checked["srm"]["p"] == pytest.approx(.2**5 + 5*.8*.2**4 + 10*.8**2*.2**3)
    assert [row["srm_p"] for row in checked["stratum"]["rows"]] == pytest.approx([.36, .104])
    assert checked["test"] is None and checked["ci95"] is None


@pytest.mark.parametrize("target,test,p,interval", [
    ("mean", "welch", .24287561215, [-.3343311132, 1.1343311132]),
    ("rate", "fisher", 11/21, [-.1626147945, .7264361649]),
    ("category", "chi2", .19670560246, None),
])
def test_unknown_stop_keeps_conditional_inference_and_all_other_limits(app, target, test, p, interval):
    raw = "id,g,y\n" + "\n".join(f"{g}{i},{g},{y}" for g, values in
                                [("A", [0, 1, 0, 1, 0]), ("B", [0, 1, 1, 1, 1])] for i, y in enumerate(values))
    options = dict(design="independent", target=target)
    if target == "rate":
        options["event"] = 1
    for stop in (None, "fixed", "unknown", "repeated"):
        params = dict(stopping=stop) if stop else {}
        s, effects = compare(app, raw, **options, **params)
        assert s.get("stopping") == stop and s["n"] == [5, 5]
        assert len(effects["members"]) == 10
        assert any("固定样本检验仅作条件对照" in note for note in s["limits"]) == (stop == "unknown")
        if stop == "repeated":
            assert s["p_two_sided"] is None and s.get("ci95") is None
            assert any("反复看数决定停止" in note for note in s["limits"])
        else:
            assert s["test"] == test and s["p_two_sided"] == pytest.approx(p)
            if interval is not None:
                assert s["ci95"] == pytest.approx(interval)
            else:
                assert s.get("ci95") is None and any("期望频数" in note for note in s["limits"])
    cluster, _ = compare(app, raw, **options, experiment="cluster", stopping="unknown")
    assert cluster["p_two_sided"] is None and cluster.get("ci95") is None
    assert any("整群分配" in note for note in cluster["limits"])


def test_assignment_versions_and_retired_input(app):
    sid = api.open_session(app)
    data = b"id,g,y,assigned\n1,A,0,A\n2,B,0,A\n3,B,1,B\n4,B,1,B"
    initial = api.upload_source(app, sid, "sample.csv", data)
    attempt = dict(session_id=sid, attempt_id="att_versions", request_id="req_versions", facts={}, question="")

    def calculate(source, number):
        args = dict(unit="id", group="g", groups=["A", "B"], outcome="y", assignment="assigned",
                    design="independent", target="rate", event=1)
        packet = _tools.run_analysis(app, attempt, dict(mode="method", method="compare.two_groups@1",
                                     inputs=[dict(name="sample", ref=source["ref"])], args=args), number)
        receipt = read_execution(app.store, packet["execution_id"])
        assert receipt["inputs"][0]["ref"] == source["ref"]
        return packet["results"][0]["ref"]

    previous = calculate(initial, "call_old")
    revised = api.replace_source_version(app, sid, "sample", "sample.csv", data.replace(b"2,B,0,A", b"2,B,0,B"), 1)
    current = calculate(revised, "call_new")
    assert current != previous
    assert read_members(app.store, sid, previous)["data"]["assigned"] == [2, 2]
    assert read_members(app.store, sid, current)["data"]["assigned"] == [1, 3]
    api.revoke_personal_version(app, initial["file_id"], initial["file_version_id"], "withdraw")
    with pytest.raises(Denied):
        read_members(app.store, sid, previous)
    assert read_members(app.store, sid, current)["data"]["assigned"] == [1, 3]
