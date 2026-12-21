"""T12：describe.numeric@1 的登记、校验、独立数值、回执与同尝试作者引用。期望值由 tests/test_t01_fixtures 手算给出。"""

from contextlib import closing
import json
import math
import sqlite3

import pytest

from conftest import FIXTURES, bound, context
from data_kratos.analysis.api import catalog, execute, modes, search_methods, signature
from data_kratos.contracts.errors import Invalid
from data_kratos.evidence.read_api import execution_receipt, read_ref
from data_kratos.runtime.api import open_session, upload_source

ARGS = {"mode": "method", "method": "describe.numeric@1", "args": {"input": "orders", "column": "amount"}}


def upload(app, session_id, data=None, name="orders.csv"):
    upload_source(app, session_id, name, FIXTURES.joinpath("orders.csv").read_bytes() if data is None else data)
    return bound(app, session_id, name[:-4])


def stats_of(packet):
    return packet["results"][0]["stats"]


def test_describe_numeric_matches_independent_expectation(app):
    session = open_session(app)
    inputs = upload(app, session)
    packet = execute(app, context(session), ARGS, inputs)
    assert (packet["status"], packet["mode"]) == ("completed", "method")
    [entry] = packet["results"]
    assert (entry["kind"], entry["product_ref"]) == ("summary", "p1")
    assert entry["ref"] == f"result:{packet['execution_id']}:describe_amount"
    stats = entry["stats"]
    assert (stats["rows_total"], stats["valid"], stats["missing"]) == (6, 5, 1)
    assert (stats["nonfinite_excluded"], stats["non_numeric"], stats["zeros"]) == (0, 0, 1), "零计入有效"
    assert (stats["q25"], stats["median"], stats["q75"]) == (10, 20, 30)
    assert (stats["mean"], stats["min"], stats["max"]) == (20, 0, 40)
    assert stats["std"] == pytest.approx(math.sqrt(200), abs=1e-6), "ddof=0 总体标准差"
    # 偏置矩手算：偏差 [-20,-10,0,10,20]，m2=200，m3=0，m4=340000/5=68000 → 偏度 0，超额峰度 68000/200²-3 = -1.3
    assert (stats["skew"], stats["kurtosis"]) == (0, -1.3)
    assert stats["shapiro"]["n"] == 5 and 0 <= stats["shapiro"]["p_value"] <= 1

    receipt = execution_receipt(app.store, session, packet["execution_id"])
    assert (receipt["receipt"]["method"], receipt["receipt"]["params"]) == ("describe.numeric@1", {"input": "orders", "column": "amount"})
    assert receipt["receipt"]["sample"]["valid"] == 5
    assert receipt["inputs"][0]["ref"] == "source:orders:v1" and receipt["inputs"][0]["row_count"] == 6
    view = read_ref(app.store, session, entry["ref"])
    assert view["status"] == "available" and view["data"]["q75"] == 30


def test_edge_samples_report_unknowns_and_exclusions(app):
    session = open_session(app)
    cases = {
        b"id,v\n1,\n2,\n3,\n": ({"valid": 0, "missing": 3}, {"mean", "std", "min", "median", "skew", "kurtosis", "shapiro"}),
        b"id,v\n1,1\n2,2\n3,inf\n4,-inf\n5,\n6,3\n": ({"valid": 3, "nonfinite_excluded": 2, "missing": 1}, set()),
        b"v\n5\n5\n5\n5\n": ({"valid": 4, "std": 0}, {"skew", "kurtosis", "shapiro"}),
        b"v\n1\nx\n2\n": ({"valid": 2, "non_numeric": 1}, set()),
    }
    for index, (data, (expected, unknown)) in enumerate(cases.items()):
        inputs = upload(app, session, data, f"case{index}.csv")
        packet = execute(app, context(session, attempt=f"att_{index}"), {**ARGS, "args": {"input": f"case{index}", "column": "v"}}, inputs)
        stats = stats_of(packet)
        assert packet["status"] == "completed"
        assert {key: stats[key] for key in expected} == expected, data
        assert all(stats[key] is None for key in unknown), data
        assert stats["limits"], data


def test_invalid_calls_are_rejected_before_any_execution(app):
    session = open_session(app)
    inputs = upload(app, session)
    bad_calls = [
        ({**ARGS, "method": "describe.numeric@9"}, ["method"]),
        ({**ARGS, "args": "amount"}, ["args"]),
        ({**ARGS, "args": {"input": "orders", "column": "nope"}}, ["args", "column"]),
        ({**ARGS, "args": {"input": "orders", "column": "order_id"}}, ["args", "column"]),
        ({**ARGS, "args": {"input": "other", "column": "amount"}}, ["args", "input"]),
        ({**ARGS, "args": {"input": "orders", "column": "amount", "ddof": 1}}, ["args", "ddof"]),
        ({**ARGS, "code": "print(1)"}, ["code"]),
        ({"mode": "python", "code": "print(1)", "timeout": "5"}, ["timeout"]),
        ({"mode": "sql"}, ["mode"]),
        ({k: v for k, v in ARGS.items() if k != "method"}, ["method"]),
    ]
    for args, path in bad_calls:
        with pytest.raises(Invalid) as caught:
            execute(app, context(session), args, inputs)
        assert caught.value.path == path, args
    with pytest.raises(Invalid):
        execute(app, context(session), ARGS, [])
    with closing(sqlite3.connect(app.store.root / "kratos.db")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM executions").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM results").fetchone()[0] == 0


def test_catalog_signature_and_search():
    hints = catalog()
    by_id = {item["id"]: item for item in hints}
    assert len(hints) == len(by_id)
    assert {"describe.numeric@1", "compare.periods@1", "python@1", "clean.missing@1", "convert.types@1"} <= by_id.keys()
    assert all(item["title"].strip() and item["hint"].strip() for item in hints)
    grouping_hint = by_id["aggregate.groups@1"]["hint"]
    assert "transform.table@1" in grouping_hint and "result:" in grouping_hint
    full = signature("describe.numeric@1")
    assert set(full["params"]) == {"input", "column"} and full["example"]["method"] == "describe.numeric@1"
    assert full["unknown_rule"] and full["not_applicable"] and "q25" in full["result_shape"]
    assert signature("describe.numeric@9") is None
    for query, method in [("describe.numeric@1", "describe.numeric@1"), ("中位数怎么算", "describe.numeric@1"),
                          ("有效数", "describe.numeric@1"), ("画折线图", "python@1")]:
        hit = search_methods(query)[0]
        assert hit["id"] == method and hit["matched_by"] and hit["not_applicable"], query
    for question in ("排除退货还有多少笔", "把取消的剔除后，各门店还有几笔？"):
        assert {m["id"] for m in search_methods(question)[:3]} >= {"transform.table@1", "aggregate.groups@1"}
    assert not any(hit["id"] != "python@1" for hit in search_methods("zzz_unrelated_topic"))
    assert len(modes()) == 3 and set(modes()) == {"method", "python", "export"}


def test_python_contract_describes_the_real_executor():
    """默认入口的运行环境说明取自执行器本体：模型按说明写出的代码在真实沙盒里成立。"""
    contract = signature("python@1")
    environment = contract["environment"]
    assert "data('<输入别名>')" in environment["data"] and contract["example"]["mode"] == "python"
    for name in ("emit_table", "emit_chart", "emit_value"):
        assert name in environment and name in contract["example"]["code"]
    allowed = set(environment["imports"].split("：", 1)[1].split("；", 1)[0].split(", "))
    assert {"pandas", "numpy"} <= allowed and not {"os", "sys", "subprocess", "pathlib"} & allowed
    assert "len" in environment["builtins"] and "eval" not in environment["builtins"] and "globals" not in environment["builtins"]
    assert "mode=\"python\"" in contract["not_applicable"], "说明本身不是可执行方法"


def test_python_example_runs_as_documented(tmp_path):
    """说明里的示例原样执行：表、图与派生值都实际登记。"""
    from data_kratos.analysis._worker import run, Task

    workdir = tmp_path / "example"
    (workdir / "inputs").mkdir(parents=True)
    import pandas as pd

    pd.DataFrame({"order_date": ["2026-01-05", "2026-01-06", "2026-01-07"],
                  "amount": [30.0, 10.0, 20.0]}).to_pickle(workdir / "inputs" / "daily.pickle")
    (workdir / "task.json").write_text(json.dumps({
        "code": signature("python@1")["example"]["code"], "inputs": {"daily": "inputs/daily.pickle"}}),
        encoding="utf-8")
    result = run(Task(workdir))
    assert result["ok"] and result["failed"] == []
    assert [(member["kind"], member["name"]) for member in result["members"]] == [
        ("table", "curve"), ("chart", "lorenz"), ("value", "gini")]
    curve, chart, value = result["members"]
    assert curve["rows"] == [[0, 0], [1/3, 1/6], [2/3, 1/2], [1, 1]]
    assert chart["table"] == "curve" and value["parents"] == ["curve"]
    assert abs(value["value"] - 2/9) < 1e-12


def test_repeated_computation_keeps_handle_in_attempt_and_rebinds_for_followup(app):
    session = open_session(app)
    inputs = upload(app, session)
    first = execute(app, context(session, "att_a", "call_1"), ARGS, inputs)
    again = execute(app, context(session, "att_a", "call_2"), ARGS, inputs)
    assert again["reused"] and again["execution_id"] == first["execution_id"]
    assert again["results"] == first["results"]
    different = execute(app, context(session, "att_a", "call_3"),
                        {"mode": "method", "method": "profile.table@1", "args": {"input": "orders"}}, inputs)
    other = execute(app, context(session, "att_b", "call_1"), ARGS, inputs)
    assert [v["results"][0]["product_ref"] for v in (first, different, other)] == ["p1", "p2", "p1"]
    assert other["reused"] and other["execution_id"] != first["execution_id"]
    assert stats_of(first) == stats_of(other)
