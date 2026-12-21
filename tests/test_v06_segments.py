import numpy as np
import pandas as pd
import pytest
from scipy.spatial.distance import pdist
from test_v06_model import run

from data_kratos.analysis import _segments as seg, _model_methods as mm
from data_kratos.runtime import api
from data_kratos.evidence.read_api import chart_html, read_ref

XY = [(0, 0), (0, 0.2), (0.2, 0), (0.2, 0.2), (0.75, 0.2), (3, 3), (3.2, 3), (3, 3.2), (3.2, 3.2), (10, 10)]


@pytest.mark.parametrize("eps,n,noise", [(0.57, 2, 1), (0.49, 2, 2), (0.05, 0, 10), (20, 1, 0)])
def test_dbscan(app, eps, n, noise):
    sid = api.open_session(app)
    f = pd.DataFrame(XY, columns=["x", "y"])
    ref = api.upload_source(app, sid, "xy.csv", f.to_csv(index=False).encode())["ref"]
    res = run(
        app,
        sid,
        mm.DBSCAN,
        dict(xy=ref),
        features=["x", "y"],
        standardize=False,
        eps=eps,
        min_samples=4,
        chart=True,
    )
    stats = res["model_report"]["stats"]
    assert (stats["clusters"], stats["noise"]) == (n, noise)
    coords = f.to_numpy()
    d = np.linalg.norm(coords[:, None] - coords, axis=2)
    table = read_ref(app.store, sid, res["members"]["ref"])["data"]
    for i, row in enumerate(table["rows"]):
        assert row[table["columns"].index("neighbors")] == sum(d[i] <= eps)
    if eps == 0.57:
        assert stats["core"] == 8 and stats["border"] == 1
        v = read_ref(app.store, sid, res["sizes"]["ref"])["data"]
        assert b"Plotly" in chart_html(v, res["sizes_chart"]["chart"], "sizes", "")


def test_ward_projection():
    f = pd.DataFrame(dict(x=[0, 1, 10, 11], y=[0, 1, 2, 1]))
    _, _, t = seg.cluster("ward", f, dict(features=["x"], standardize=False, k=2, chart=True), {"fits": 0})
    assert t["members"].group.tolist() == [0, 0, 1, 1]
    assert t["merges"].height.tolist() == pytest.approx([1, 1, 10 * np.sqrt(2)])
    _, _, t = seg.cluster("pca", f, dict(features=["x", "y"], standardize=False, pca=2), {"fits": 0})
    assert pdist(t["members"][["PC1", "PC2"]]) == pytest.approx(pdist(f))


def test_rfm():
    f = pd.DataFrame(
        dict(
            id=list("AAABC"),
            order=[1, 1, 1, 2, 3],
            amt=[80, 40, -20, 10, 20],
            date=["2025-01-01"] * 3 + ["2024-01-01", "2025-01-01"],
        )
    )
    roster = pd.DataFrame(dict(id=list("ABCD")))
    a = dict(
        id="id",
        order="order",
        date="date",
        amount="amt",
        start="2025-01-01",
        cutoff="2025-01-31",
        complete=True,
        bins=3,
        rules=[["R", "le", 30], ["F", "le", 2], ["M", "ge", 100]],
    )
    _, stats, t = seg.rfm(f, a, roster=roster)
    assert stats["hits"] == 1 and t["hits"].identity.tolist() == ["A"]
    assert t["members"].M.tolist() == [100, 0, 20, 0]
    assert t["members"].R.isna().tolist() == [False, True, False, True]


def test_fixed_kmeans_migration(app):
    sid = api.open_session(app)
    refs = [
        api.upload_source(app, sid, n + ".csv", s)["ref"]
        for n, s in [("a", b"id,x\nA,0\nB,1\nC,10\nD,11"), ("b", b"id,x\nA,0\nB,9\nC,10\nE,11")]
    ]
    first = run(app, sid, mm.KMEANS, dict(t=refs[0]), features=["x"], id="id", k=2, repeats=2)["members"]["ref"]
    second = run(app, sid, mm.APPLY, dict(t=refs[1], m=first), input="t", model="m", id="id")
    assert second["model_report"]["stats"]["fits"] == 0
    moved = run(app, sid, mm.MOVE, dict(t=first, u=second["members"]["ref"]), input="t", after="u")
    assert moved["model_report"]["stats"]["coverage"] == dict(common=3, exit=1, new=1)
    assert sorted(r[2] for r in read_ref(app.store, sid, moved["migration"]["ref"])["data"]["rows"]) == [
        0,
        1,
        1,
        1,
    ]


@pytest.mark.parametrize("offset", [0, 1e8, 1e9])
def test_density_is_translation_invariant(offset):
    f = pd.DataFrame(dict(x=np.array([0, 1, 9, 10]) + offset))
    _, stats, tables = seg.cluster(
        "dbscan", f, dict(features=["x"], standardize=False, eps=0.5, min_samples=2, chart=True), {"fits": 0}
    )
    assert (stats["clusters"], stats["core"], stats["noise"]) == (0, 0, 4)
    assert tables["members"].neighbors.tolist() == [1] * 4
    assert tables["members"].role.tolist() == ["noise"] * 4
    assert tables["members"].group.tolist() == [-1] * 4
    assert not stats["_charts"]


def test_density_closed_radius_reordering_and_shared_border(monkeypatch):
    for delta, count in [(0.5, 2), (np.nextafter(0.5, 0), 2), (np.nextafter(0.5, 1), 1)]:
        _, neighbors, core = seg.density(np.array([[0.0], [delta]]), 0.5, 2)
        assert neighbors.tolist() == [count, count]
        assert core.all() == (count == 2)
    # Zero borders two disconnected core components. Only the first can claim it.
    x = np.array([-1.4, -1.3, -1.2, -1, 0, 1, 1.2, 1.3, 1.4])
    for coordinates in [x, x[::-1], x * 100]:
        scale = 100 if abs(coordinates[0]) > 5 else 1
        labels, neighbors, core = seg.density(coordinates[:, None], scale, 4)
        assert labels.tolist() == [0] * 5 + [1] * 4
        assert neighbors[4] == 3 and core.sum() == 8 and not core[4]
        assert np.array_equal(neighbors, (abs(coordinates[:, None] - coordinates) <= scale).sum(axis=1))
    monkeypatch.setattr(seg.psutil, "virtual_memory", lambda: type("Memory", (), {"available": 1})())
    with pytest.raises(ValueError, match="超出可用内存"):
        seg.density(x[:, None], 1, 4)


def test_fixed_centers_do_not_require_old_profile(monkeypatch):
    f = pd.DataFrame(dict(id=list("ABCD"), x=[0, 1, 9, 10], revenue=[1, 2, 3, 4]))
    a = dict(features=["x"], k=2, id="id", profile=["revenue"], units=dict(x="m"))
    state, _, old = seg.cluster("kmeans", f, a, {"fits": 0})
    state["version"] = "original"
    monkeypatch.setattr(seg.KMeans, "fit", lambda *a, **kw: pytest.fail("refit"))
    new = f.drop(columns="revenue").rename(columns={"x": "value"}).iloc[::-1]
    args = dict(input="t", mapping={"x": "value"}, units={"value": "m"})
    audit = {"fits": 0}
    applied, stats, tables = mm.compute(mm.APPLY, {"t": new}, args, state, audit)
    assert stats["missing_profile"] == ["revenue"] and audit["fits"] == 0
    assert tables["profiles"].feature.unique().tolist() == ["x"]
    assert tables["members"].group.tolist() == old["members"].group.tolist()[::-1]
    assert applied["space"] == state["space"] and applied["centers"] == state["centers"]
    with pytest.raises(ValueError, match="单位"):
        mm.compute(mm.APPLY, {"t": new}, dict(args, units={"value": "cm"}), state, audit)
    with pytest.raises(ValueError, match="不存在"):
        mm.compute(mm.APPLY, {"t": new.drop(columns="value")}, args, state, audit)


def test_rfm_roster_does_not_carry_over_and_controls_membership_inference():
    jan = pd.DataFrame(dict(id=list("AB"), order=[1, 2], amt=[5, 8], date=["2025-01-16"] * 2))
    feb = jan.assign(date="2025-02-16")
    roster = pd.DataFrame(dict(id=list("ABC")))
    opts = dict(
        input="t", id="id", order="order", date="date", amount="amt", start="2025-01-01",
        cutoff="2025-01-31", complete=True, roster="people", rules=[["F", "eq", 0]],
    )
    old, _, first = mm.compute(mm.RFM, dict(t=jan, people=roster), opts, None, {})
    assert first["hits"].identity.tolist() == ["C"]
    old["version"] = "v1"
    args = dict(input="t", start="2025-02-01", cutoff="2025-02-28")
    frames = dict(t=feb, people=roster)
    with pytest.raises(ValueError, match="名单表别名不存在"):
        mm.compute(mm.RFM, dict(t=jan), opts, None, {})
    with pytest.raises(ValueError, match="名单表别名不存在"):
        mm.compute(mm.APPLY, frames, dict(args, roster="other"), old, {})
    with pytest.raises(ValueError, match="唯一"):
        mm.compute(mm.APPLY, dict(t=feb, people=roster.assign(id=list("AAB"))), dict(args, roster="people"), old, {})
    new, stats, _ = mm.compute(mm.APPLY, frames, args, old, {})
    assert stats["population"] == "transactions"
    _, moved, t = seg.migrate([old, new], {})
    assert moved["coverage"] == {"common": 2, "unknown": 1}
    assert t["changes"].set_index("identity").loc["C", "status"] == "unknown"
    assert seg.migrate([new, old], {})[1]["coverage"] == moved["coverage"]
    new, stats, t = mm.compute(mm.APPLY, frames, dict(args, roster="people"), old, {})
    assert pd.isna(t["members"].F.iloc[2]) and stats["unknown"] == 1
    assert seg.migrate([old, new], {})[1]["coverage"] == {"common": 2, "missing": 1}
    complete = dict(args, roster="people", complete=True)
    new, stats, t = mm.compute(mm.APPLY, frames, complete, old, {})
    assert stats["hits"] == 1 and seg.migrate([old, new], {})[1]["comparable"] == 3
    frames["people"] = roster.assign(id=list("ABD"))
    new, stats, t = mm.compute(mm.APPLY, frames, complete, old, {})
    _, moved, tables = seg.migrate([old, new], {})
    assert moved["coverage"] == {"common": 2, "new": 1, "exit": 1}
    assert tables["migration"].denominator.tolist() == [2]
    assert t["hits"].identity.tolist() == ["D"]



@pytest.mark.parametrize("explicit_id", [True, False])
@pytest.mark.parametrize("unrelated_id", [True, False])
def test_fixed_rfm_maps_the_same_identity_in_orders_and_roster(app, explicit_id, unrelated_id):
    sid = api.open_session(app)

    def upload(name, frame):
        return api.upload_source(app, sid, name + ".csv", frame.to_csv(index=False).encode())["ref"]

    jan = pd.DataFrame(dict(id=["A", "B"], ord=[1, 2], d=["2025-01-03", "2025-01-10"], amt=[120, 500]))
    people = pd.DataFrame(dict(id=list("ABC")))
    old = run(
        app, sid, mm.RFM, dict(t=upload("jan", jan), people=upload("people", people)),
        input="t", id="id", order="ord", date="d", amount="amt", start="2025-01-01",
        cutoff="2025-01-31", complete=True, roster="people", rules=[["F", "eq", 0]],
    )["members"]["ref"]
    feb = jan.rename(columns={"id": "person", "amt": "net"}).assign(d=["2025-02-03", "2025-02-10"])
    current = people.rename(columns={"id": "person"})
    if unrelated_id:
        current["id"] = list("DEF")
    applied = run(
        app, sid, mm.APPLY, dict(t=upload("feb", feb), old=old, roster2=upload("current", current)),
        input="t", model="old", start="2025-02-01", cutoff="2025-02-28", roster="roster2", complete=True,
        mapping={"id": "person", "amt": "net"}, **({"id": "person"} if explicit_id else {}),
    )
    assert applied["model_report"]["stats"]["fits"] == 0
    ref = applied["members"]["ref"]
    data = read_ref(app.store, sid, ref)["data"]
    table = pd.DataFrame(data["rows"], columns=data["columns"])
    assert table.identity.tolist() == list("ABC")
    assert table.F.tolist() == [1, 1, 0] and table.M.tolist() == [120, 500, 0]
    assert table.loc[table.hit, "identity"].tolist() == ["C"]
    moved = run(app, sid, mm.MOVE, dict(a=old, b=ref), input="a", after="b")
    stats = moved["model_report"]["stats"]
    assert stats["same_version"] and stats["fits"] == 0
    assert stats["coverage"] == {"common": 3} and stats["comparable"] == 3
    data = read_ref(app.store, sid, moved["migration"]["ref"])["data"]
    grid = pd.DataFrame(data["rows"], columns=data["columns"])
    assert grid.groupby("group_from").denominator.first().to_dict() == {"hit": 1, "other": 2}
    assert grid.query("group_from != group_to")["count"].sum() == 0


def test_fixed_rfm_missing_mapped_key_cannot_use_the_old_name():
    f = pd.DataFrame(dict(id=["A"], ord=[1], d=["2025-01-03"], amt=[120]))
    args = dict(
        id="id", order="ord", date="d", amount="amt", start="2025-01-01",
        cutoff="2025-01-31", complete=True, rules=[["F", "eq", 0]],
    )
    old, _, _ = seg.rfm(f, args, roster=pd.DataFrame(dict(id=list("AC"))))
    old["version"] = "original"
    current = dict(input="t", model="old", start="2025-02-01", cutoff="2025-02-28", mapping={"id": "person"})
    feb = f.assign(person="A", id="D", d="2025-02-03")
    with pytest.raises(ValueError, match="名单缺少身份列 person"):
        mm.compute(mm.APPLY, dict(t=feb, r=f[["id"]]), dict(current, roster="r"), old, {})
    with pytest.raises(ValueError, match="person"):
        mm.compute(mm.APPLY, dict(t=feb.drop(columns="person")), current, old, {})
    limited, _, _ = mm.compute(mm.APPLY, dict(t=feb), current, old, {})
    assert seg.migrate([old, limited], {})[1]["coverage"] == {"common": 1, "unknown": 1}
    people = pd.DataFrame(dict(person=list("AG"), id=list("CD")))
    full, _, result = mm.compute(mm.APPLY, dict(t=feb, r=people), dict(current, roster="r", complete=True), old, {})
    assert result["hits"].identity.tolist() == ["G"]
    assert seg.migrate([old, full], {})[1]["coverage"] == {"common": 1, "exit": 1, "new": 1}

