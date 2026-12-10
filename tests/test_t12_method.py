"""T12：describe.numeric@1 的登记、校验、独立数值、回执与同尝试作者引用。期望值由 tests/test_t01_fixtures 手算给出。"""

import json
import math
import sqlite3

import pytest

from conftest import FIXTURES
from data_kratos.analysis.api import catalog, execute, modes, search_methods, signature
from data_kratos.contracts.errors import Invalid
from data_kratos.evidence.read_api import execution_receipt, read_ref
from data_kratos.runtime.api import open_session, upload_source
from data_kratos.sources.read_api import read_version

ARGS = {"mode": "method", "method": "describe.numeric@1", "args": {"input": "orders", "column": "amount"}}


def context(session_id, attempt="att_1", call="call_1"):
    return {"session_id": session_id, "request_id": "req_1", "attempt_id": attempt, "call_id": call}


def bound(app, session_id, name="orders"):
    view = read_version(app.store, session_id, f"source:{name}")
    return [{"name": name, "ref": view.ref, "source_id": view.source_id, "sha256": view.sha256,
             "row_count": view.row_count, "frame": view.frame}]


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
    with sqlite3.connect(app.store.root / "kratos.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM executions").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM results").fetchone()[0] == 0


def test_catalog_signature_and_search():
    hints = catalog()
    assert hints[:2] == [{"id": "describe.numeric@1", "title": "描述数值分布",
                          "hint": "按项目口径汇报数值分布、有效数、缺失及分位数"},
                         {"id": "compare.periods@1", "title": "两期合计比较",
                          "hint": "比较同一表两个闭自然日窗口的可加指标合计、差和相对变化"}]
    assert hints[-2:] == [{"id": "python@1", "title": "本地 Python 自由计算",
                           "hint": "标准方法未覆盖的计算：分组计数、多列派生、差值比较，以及表和图"},
                          {"id": "clean.missing@1", "title": "缺失值处理", "hint": "保留缺失、按列删行或填补"}]
    grouping_hint = next(item["hint"] for item in hints if item["id"] == "aggregate.groups@1")
    assert "transform.table@1" in grouping_hint and "result:" in grouping_hint
    full = signature("describe.numeric@1")
    assert set(full["params"]) == {"input", "column"} and full["example"]["method"] == "describe.numeric@1"
    assert full["unknown_rule"] and full["not_applicable"] and "q25" in full["result_shape"]
    assert signature("describe.numeric@9") is None
    assert search_methods("describe.numeric@1")[0]["matched_by"] == ["精确 ID"]
    assert "同义名「中位数」" in search_methods("中位数怎么算")[0]["matched_by"]
    assert "适用场景" in search_methods("有效数")[0]["matched_by"]
    assert search_methods("zzz_unrelated_topic")[0]["matched_by"] == ["没有匹配的标准方法，可用默认入口"]
    assert "同义名「折线图」" in search_methods("画折线图")[0]["matched_by"]
    assert modes() == ("method", "python", "export"), "沿现有入口提供登记方法、本地 Python 和导出"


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

    pd.DataFrame({"order_date": ["2026-01-05", "2026-01-05", "2026-01-06"],
                  "amount": [10.0, 20.0, 30.0]}).to_pickle(workdir / "inputs" / "orders.pickle")
    (workdir / "task.json").write_text(json.dumps({
        "code": signature("python@1")["example"]["code"], "inputs": {"orders": "inputs/orders.pickle"}}),
        encoding="utf-8")
    result = run(Task(workdir))
    assert result["ok"] and result["failed"] == []
    assert [(member["kind"], member["name"]) for member in result["members"]] == [
        ("table", "daily"), ("chart", "daily_chart"), ("value", "max_daily")]
    assert result["members"][2]["value"] == 2 and result["members"][2]["parents"] == ["daily"]


def test_product_refs_follow_attempt_order(app):
    session = open_session(app)
    inputs = upload(app, session)
    first = execute(app, context(session, "att_a", "call_1"), ARGS, inputs)
    second = execute(app, context(session, "att_a", "call_2"), ARGS, inputs)
    other = execute(app, context(session, "att_b", "call_1"), ARGS, inputs)
    assert (first["results"][0]["product_ref"], second["results"][0]["product_ref"], other["results"][0]["product_ref"]) == ("p1", "p2", "p1")
    assert len({first["execution_id"], second["execution_id"], other["execution_id"]}) == 3
