"""V02-09 经正常登记方法验证行列、分组口径和派生血缘。"""

import csv
import io
import sqlite3

from conftest import final, last_packet, tool
from test_v02_cleaning import SAMPLES, run, upload, write_receipt

from data_kratos.analysis.api import search_methods, signature
from data_kratos.app import create_app
from data_kratos.clients.web import Web
from data_kratos.evidence.read_api import read_ref
from data_kratos.runtime.api import confirm_source_description, open_session, revoke_source, submit_request

TRANSFORM, GROUP, DERIVE = "transform.table@1", "aggregate.groups@1", "derive.columns@1"
METRICS = [{"name": "size", "op": "SIZE"}, {"name": "count", "op": "COUNT", "column": "amount"},
           {"name": "unique", "op": "NUNIQUE", "column": "amount"}, {"name": "total", "op": "SUM", "column": "amount"},
           {"name": "mean", "op": "MEAN", "column": "amount"}, {"name": "minimum", "op": "MIN", "column": "amount"},
           {"name": "maximum", "op": "MAX", "column": "amount"}]


def table(record):
    return record["products"]["table"]


def stats(record):
    return record["products"]["summary"]["data"]


def clean_source(app, session, ref, policy="null"):
    return run(app, session, ref, "convert.types@1", {"conversions": [
        {"column": "amount", "target_type": "numeric", "on_error": policy},
        {"column": "stamp", "target_type": "datetime", "format": "%Y-%m-%dT%H:%M:%S", "on_error": "null"},
    ]})


def test_ordered_filter_sort_select_rename_and_empty_table(app, tmp_path):
    web, session = Web(app), open_session(app)
    raw = (SAMPLES / "operations.tsv").read_bytes()
    source = upload(web, session, "operations.tsv", raw)
    clean = clean_source(app, session, source["ref"], "keep")
    parent = table(clean)["ref"]
    assert search_methods("筛选")[0]["id"] == TRANSFORM and signature(TRANSFORM)["params"]["steps"]
    steps = [{"op": "filter", "where": {"any": [{"column": "group", "operator": "eq", "value": "零"},
              {"all": [{"column": "amount", "operator": "ge", "value": 4},
                       {"column": "stamp", "operator": "ge", "value": "2026-01-05T00:00:00"}]}]}},
             {"op": "sort", "keys": [{"column": "stamp", "direction": "asc"},
                                      {"column": "group", "direction": "desc"}]},
             {"op": "select", "columns": ["stamp", "id", "amount"]},
             {"op": "rename", "columns": {"id": "订单号", "amount": "金额"}}]
    changed = run(app, session, parent, TRANSFORM, {"steps": steps})
    data = table(changed)["data"]
    original = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig")), delimiter="\t"))
    chosen = [row for row in original if row["group"] in ("零", "有效")]
    assert data["columns"] == ["stamp", "订单号", "金额"]
    assert data["rows"] == [[row["stamp"], row["id"], int(row["amount"]) if row["amount"] else None] for row in chosen]
    assert data["rows"][0][0] == data["rows"][1][0] and [row[1] for row in data["rows"][:2]] == ["001", "002"]
    assert stats(changed)["effects"]["column_lineage"] == {"stamp": "stamp", "订单号": "id", "金额": "amount"}
    assert stats(changed)["effects"]["output_input_rows"] == [1, 2, 3, 6]
    assert stats(changed)["effects"]["steps"][0]["unknown_input_rows"] == [4, 5]
    assert table(changed)["parents"] == [parent] and data["window"][0]["input_ref"] == parent
    from_window = run(app, session, table(changed)["ref"], DERIVE, {"formulas": [
        {"name": "sq", "op": "product", "left": "金额", "right": "金额"}]})
    assert stats(from_window)["window"] == data["window"]
    sorted_values = run(app, session, table(changed)["ref"], TRANSFORM, {"steps": [
        {"op": "sort", "keys": [{"column": "金额", "direction": "desc", "nulls": "first"}]}]})
    assert [row[1] for row in table(sorted_values)["data"]["rows"]] == ["002", "006", "001", "003"]
    empty = run(app, session, parent, TRANSFORM, {"steps": [
        {"op": "filter", "where": {"column": "amount", "operator": "lt", "value": -1}}]})
    assert table(empty)["data"]["columns"] == ["id", "group", "amount", "stamp", "note"]
    assert table(empty)["data"]["rows"] == [] and stats(empty)["excluded_rows"] == 6
    selected_numeric = run(app, session, parent, TRANSFORM, {"steps": [
        {"op": "filter", "where": {"column": "amount", "operator": "ge", "value": 0}},
        {"op": "sort", "keys": [{"column": "amount", "direction": "desc"}]}]})
    assert [row[0] for row in table(selected_numeric)["data"]["rows"]] == ["006", "001", "003"]
    for step in ({"op": "rename", "columns": {"id": "amount"}}, {"op": "select", "columns": ["unknown"]},
                 {"op": "filter", "where": {"column": "amount", "operator": "gt", "value": False}}):
        assert run(app, session, parent, TRANSFORM, {"steps": [step]}, invalid=True)["error"] == "Invalid"
    nulls = run(app, session, parent, TRANSFORM,
                {"steps": [{"op": "filter", "where": {"column": "amount", "operator": "is_null"}}]})
    assert [row[0] for row in table(nulls)["data"]["rows"]] == ["002", "004"]
    write_receipt(tmp_path / "receipt.json", {"transform": changed, "derived_window": from_window, "nulls_and_ties": sorted_values,
                                            "empty": empty, "filtered_sort": selected_numeric, "is_null": nulls})


def test_group_counts_all_missing_sum_zero_missing_keys_and_limit(app, tmp_path):
    web, session = Web(app), open_session(app)
    source = upload(web, session, "operations.tsv", (SAMPLES / "operations.tsv").read_bytes())
    parent = table(clean_source(app, session, source["ref"]))["ref"]
    grouped = run(app, session, parent, GROUP, {"group_by": ["group"], "aggregations": METRICS})
    assert table(grouped)["data"]["rows"] == [["零", 3, 2, 1, 0, 0, 0, 0],
        ["全缺", 1, 0, 0, None, None, None, None], ["坏值", 1, 0, 0, None, None, None, None],
        ["有效", 1, 1, 1, 4, 4, 4, 4]]
    assert stats(grouped)["effects"]["groups"][1]["aggregations"]["total"] == {
        "value": None, "valid": 0, "missing": 1, "excluded": 0, "reason": "组内没有有限数值"}
    kept = table(clean_source(app, session, source["ref"], "keep"))["ref"]
    excludes = run(app, session, kept, GROUP, {"group_by": ["group"], "aggregations": METRICS})
    bad_group = stats(excludes)["effects"]["groups"][2]
    assert table(excludes)["data"]["rows"][2][:5] == ["坏值", 1, 1, 1, None]
    assert bad_group["aggregations"]["total"]["excluded"] == 1

    data = '{"key":null,"amount":0}\n{"key":"缺失","amount":null}\n{"key":0,"amount":1}\n{"key":false,"amount":2}\n'
    typed = upload(web, session, "typed.jsonl", data.encode())
    identities = run(app, session, typed["ref"], GROUP, {"group_by": ["key"], "aggregations": METRICS[:4]})
    rows = table(identities)["data"]["rows"]
    assert rows == [[None, 1, 1, 1, 0], ["缺失", 1, 0, 0, None], [0, 1, 1, 1, 1], [False, 1, 1, 1, 2]]
    assert type(rows[2][0]) is int and rows[3][0] is False
    many = upload(web, session, "groups.csv", (SAMPLES / "groups.csv").read_bytes())
    all_groups = run(app, session, many["ref"], GROUP, {"group_by": ["name"], "aggregations": METRICS[:1]})
    assert table(all_groups)["data"]["rows"][-1] == ["g12", 1] and stats(all_groups)["groups_total"] == 12
    limited = run(app, session, many["ref"], GROUP, {"group_by": ["name"], "aggregations": METRICS[:1],
                  "order_by": [{"column": "name", "direction": "desc"}], "limit": 2})
    assert table(limited)["data"]["rows"] == [["g12", 1], ["g11", 1]] and stats(limited)["groups_omitted"] == 10
    write_receipt(tmp_path / "receipt.json", {"grouped": grouped, "numeric_exclusions": excludes,
                                            "typed_keys": identities, "all_groups": all_groups, "limited": limited})


def test_derived_zero_denominator_rates_units_and_reused_parent(app, tmp_path):
    web, session = Web(app), open_session(app)
    raw = (SAMPLES / "operations.tsv").read_bytes()
    source = upload(web, session, "operations.tsv", raw)
    parent = table(clean_source(app, session, source["ref"]))["ref"]
    formulas = [{"name": "sq", "op": "product", "left": "amount", "right": "amount"},
                {"name": "div", "op": "ratio", "left": "amount", "right": "amount"}]
    derived = run(app, session, parent, DERIVE, {"formulas": formulas})
    assert [row[-2:] for row in table(derived)["data"]["rows"]] == [
        [0, None], [None, None], [0, None], [None, None], [None, None], [16, 1]]
    assert stats(derived)["effects"]["columns"]["div"]["denominator_values"] == [0, None, 0, None, None, 4]
    assert stats(derived)["effects"]["columns"]["div"]["unknown_input_rows"]["分母为零"] == [1, 3]
    assert table(derived)["parents"] == [parent]
    chained = run(app, session, table(derived)["ref"], GROUP, {"group_by": ["group"],
                  "aggregations": [{"name": "total_sq", "op": "SUM", "column": "sq"}]})
    assert table(chained)["data"]["rows"] == [["零", 0], ["全缺", None], ["坏值", None], ["有效", 16]]
    assert table(chained)["parents"] == [table(derived)["ref"]]
    assert chained["execution"]["inputs"][0]["ref"] == table(derived)["ref"]
    upload(web, session, "operations.tsv", raw.replace(b"\t4\t", b"\t9\t"), replace=source)
    restarted = create_app(app.store.root, app.config_dir)
    assert read_ref(restarted.store, session, table(chained)["ref"])["data"] == table(chained)["data"]
    assert read_ref(restarted.store, session, parent)["data"]["rows"][-1][2] == 4

    rates = upload(web, session, "rates.tsv", b"before\tafter\n80%\t90%\n0%\t10%\n-50%\t-25%\n")
    normalized = run(app, session, rates["ref"], "convert.types@1", {"conversions": [
        {"column": col, "target_type": "percentage_to_float", "on_error": "null"} for col in ("before", "after")]})
    changes = run(app, session, table(normalized)["ref"], DERIVE, {"formulas": [
        {"name": name, "op": op, "left": "after", "right": "before"} for name, op in (
            ("pp", "percentage_points"), ("relative", "relative_change"), ("share", "percentage"))]})
    assert table(changes)["data"]["rows"] == [[0.8, 0.9, 10, 12.5, 112.5], [0, 0.1, 10, None, None], [-0.5, -0.25, 25, 50, 50]]
    assert [row["unit"] for row in stats(changes)["formulas"]] == ["百分点", "%", "%"]
    assert stats(changes)["effects"]["columns"]["relative"]["denominator_values"] == [0.8, 0, 0.5]

    values = upload(web, session, "units.tsv", b"day\tbefore\tafter\n2026-01-01\t2\t5\n")
    confirm_source_description(app, session, values["ref"], 0, {"grain": "每天", "columns": {
        "before": {"unit": "元"}, "after": {"unit": "元"}}})
    declared = run(app, session, values["ref"], DERIVE, {"formulas": [
        {"name": "difference", "op": "difference", "left": "after", "right": "before"},
        {"name": "sum", "op": "sum", "left": "after", "right": "before"}]})
    assert table(declared)["data"]["rows"][0][-2:] == [3, 7]
    assert [row["unit"] for row in stats(declared)["formulas"]] == ["元", "元"]
    assert declared["execution"]["inputs"][0]["description_revision"] == 1
    write_receipt(tmp_path / "receipt.json", {"derived": derived, "reused": chained, "rates": changes, "units": declared})


def test_bad_parent_and_failed_registration_leave_no_successful_child(app, tmp_path):
    web, session, other = Web(app), open_session(app), open_session(app)
    source = upload(web, session, "operations.tsv", (SAMPLES / "operations.tsv").read_bytes())
    clean = clean_source(app, session, source["ref"])
    parent = table(clean)["ref"]
    steps = {"steps": [{"op": "select", "columns": ["id", "amount"]}]}
    wrong_session = run(app, other, parent, TRANSFORM, steps, invalid=True)
    assert wrong_session["error"] == "Denied" and wrong_session["reason"] == "other_session"
    prior = run(app, session, parent, TRANSFORM, steps)
    db = app.store.root / "kratos.db"
    with sqlite3.connect(db) as connection:
        counts = [connection.execute(f"SELECT count(*) FROM {name}").fetchone()[0] for name in ("executions", "results")]
        connection.execute("CREATE TRIGGER fail_effect BEFORE INSERT ON results WHEN NEW.name = 'transformed_effects' "
                           "BEGIN SELECT RAISE(ABORT, 'test write failure'); END")
    app.transport.steps[:] = [lambda body: tool("failed_table", "run_analysis", mode="method", method=TRANSFORM,
        args={"input": "table", **steps}, inputs=[{"name": "table", "ref": parent}]),
        lambda body: final("这次登记失败。<!--claims:none-->")]
    submit_request(app, session, "模拟实际写入失败")
    failed = last_packet(app.transport.sent, "failed_table")
    assert failed["registration_failed"] and "results" not in failed
    with sqlite3.connect(db) as connection:
        assert [connection.execute(f"SELECT count(*) FROM {name}").fetchone()[0] for name in ("executions", "results")] == counts
    assert read_ref(app.store, session, table(prior)["ref"])["status"] == "available"
    assert read_ref(app.store, session, parent)["status"] == "available"
    assert web.handle("GET", f"/api/sessions/{session}/sources/{source['ref']}", {}, b"")[0] == 200
    revoke_source(app, session, source["ref"])
    revoked = run(app, session, parent, TRANSFORM, steps, invalid=True)
    assert revoked["error"] == "Denied" and revoked["reason"] == "revoked"
    with sqlite3.connect(db) as connection:
        assert [connection.execute(f"SELECT count(*) FROM {name}").fetchone()[0] for name in ("executions", "results")] == counts
    write_receipt(tmp_path / "receipt.json", {"cross_session": wrong_session, "after_revoke": revoked,
                                            "write_failure": failed, "prior": prior, "persisted_counts": counts})
