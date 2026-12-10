"""Read the V04-00 fixtures through a frozen checkout using its replay helpers."""

import argparse
import json
from pathlib import Path
import sys


def record_methods(app, root, expected):
    observed = {}
    for name in ("small", "large", "same-value", "follow-up"):
        data = (root / "e02" / f"{name}.csv").read_bytes()
        case = expected[name]
        observed[name] = []
        for _ in range(2 if name == "same-value" else 1):
            session = open_session(app)
            source = upload(Web(app), session, "sales.csv", data)
            grouped = run(app, session, source["ref"], "aggregate.groups@1", {
                "group_by": ["store"], "aggregations": [{"name": "total", "op": "SUM", "column": "amount"}],
            })
            parent = table(grouped)
            rank_args = {"sort_by": "total", "n": 1, "columns": ["store", "total"], "save_as": "ranking"}
            rank = run(app, session, parent["ref"], "rank.top@1", rank_args)
            if name == "follow-up":
                assert table(rank)["data"]["rows"] == case["top_three"][:1]
                rank = run(app, session, parent["ref"], "rank.top@1", {**rank_args, "n": 3}, question="改问前三名")
            ranked = table(rank)
            wanted = case["top_three"] if name == "follow-up" else [case["total_winner"]]
            assert source["row_count"] == case["orders"]
            assert dict(parent["data"]["rows"]) == case["groups"]
            assert ranked["parents"] == [parent["ref"]]
            assert stats(rank)["input_rows"] == len(case["groups"]) and ranked["data"]["rows"] == wanted
            if "single_winner" in case:
                single = run(app, session, source["ref"], "rank.top@1", {"sort_by": "amount", "n": 1,
                                                                         "columns": ["store", "amount"]})
                assert stats(single)["effects"]["rows"] == [case["single_winner"]]
            if name == "same-value":
                raw = run(app, session, source["ref"], "rank.top@1", {"sort_by": "amount", "n": 1,
                                                                      "columns": ["store", "amount"]})
                assert stats(raw)["effects"]["rows"] == wanted
                assert stats(raw)["input_rows"] == case["orders"] != stats(rank)["input_rows"]
            if name == "small":
                run(app, session, parent["ref"], "rank.top@1", {**rank_args, "sort_by": "missing"}, invalid=True)
                assert read_ref(app.store, session, parent["ref"])["data"]["rows"] == parent["data"]["rows"]
                revoke_source(app, session, source["ref"])
                assert read_ref(app.store, session, parent["ref"])["status"] == "revoked"
            observed[name].append({"session": session, "source": source["ref"], "group_result": parent["ref"],
                                   "rank_result": ranked["ref"], "groups": parent["data"]["rows"], "ranking": wanted})
    return observed


def record_profiles(app, root, expected):
    session = open_session(app)
    web = Web(app)
    source = root / "e10"
    original = upload(web, session, "orders.csv", (source / "original/orders.csv").read_bytes())
    confirm_source_description(app, session, original["ref"], 0, {"grain": "每行一笔订单",
                                                                 "columns": {"amount": {"meaning": "实付", "unit": "分"}}})
    route = f"/api/sessions/{session}/sources/{original['ref']}"
    status, preview, _ = web.handle("GET", route, {"limit": ["10"]}, b"")
    assert status == 200 and preview["rows"][0][0] == "001"
    assert (preview["row_count"], len(preview["rows"])) == (expected["original"]["rows"], expected["original"]["preview_rows"])
    profile = run(app, session, original["ref"], "profile.table@1", {})
    amount = stats(profile)["columns"]["amount"]
    assert [amount[key] for key in ("valid", "missing", "excluded")] == [
        expected["original"][key] for key in ("valid", "missing", "excluded")]
    converted = run(app, session, original["ref"], "convert.types@1", {"conversions": [
        {"column": "amount", "target_type": "numeric", "on_error": "null"},
    ]})
    cleaned = table(run(app, session, table(converted)["ref"], "clean.missing@1",
                        {"columns": ["amount"], "strategy": "drop"}))
    rows = cleaned["data"]["rows"]
    assert (len(rows), sum(row[1] for row in rows) / 100) == (expected["clean"]["rows"], expected["clean"]["subtotal_cny"])
    assert web.handle("GET", route, {}, b"")[1]["row_count"] == expected["clean"]["parent_rows"]
    replacements = []
    current = original
    for name in ("replacement", "same-shape"):
        current = upload(web, session, "orders.csv", (source / name / "orders.csv").read_bytes(), replace=current)
        confirm_source_description(app, session, current["ref"], 0, {"grain": "每行一笔订单",
                                                                     "columns": {"amount": {"meaning": "实付", "unit": "元"}}})
        status, view, _ = web.handle("GET", f"/api/sessions/{session}/sources/{current['ref']}", {"limit": ["50"]}, b"")
        assert status == 200, view
        total = sum(row[1] for row in view["rows"])
        assert (view["row_count"], total) == (expected[name]["rows"], expected[name]["total_cny"])
        replacements.append({"ref": current["ref"], "rows": view["row_count"], "total_cny": total})
    assert web.handle("GET", route, {}, b"")[1]["row_count"] == expected["original"]["rows"]
    return {"session": session, "original": original["ref"], "valid": amount["valid"], "clean": cleaned["ref"],
            "clean_rows": len(rows), "subtotal_cny": sum(row[1] for row in rows) / 100, "replacements": replacements}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path)
    parser.add_argument("fixtures", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    sys.path[:0] = [str((args.checkout / name).resolve()) for name in ("src", "tests")]
    from conftest import app as replay_fixture
    from data_kratos.clients.web import Web
    from data_kratos.evidence.read_api import read_ref
    from data_kratos.runtime.api import confirm_source_description, open_session, revoke_source
    from test_v02_cleaning import run, upload
    from test_v02_transform import stats, table

    expected = json.loads((args.fixtures / "expected.json").read_bytes())
    args.output.mkdir(parents=True, exist_ok=False)
    replay = replay_fixture.__wrapped__(args.output / "data", args.output / "config")
    observed = {"e02": record_methods(replay, args.fixtures, expected["e02"]),
                "e10": record_profiles(replay, args.fixtures, expected["e10"])}
    (args.output / "observed.json").write_text(json.dumps(observed, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
