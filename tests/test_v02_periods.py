"""V02-03 的独立复算、正常派发及精确源版留证。"""

import csv
import sqlite3
from contextlib import closing
from datetime import date
from decimal import Decimal
from hashlib import sha256

from conftest import ORDERS, final, last_packet, tool, verdict
from data_kratos.analysis.api import search_methods, signature
from data_kratos.evidence.read_api import execution_receipt, read_ref
from data_kratos.read.api import request_answer
from data_kratos.runtime.api import confirm_source_description, open_session, submit_request, upload_source

METHOD = "compare.periods@1"
REF = "source:orders:v1"
SPECS = {"input": "orders", "date_column": "order_date", "metric_column": "amount",
         "period_a": {"start": "2026-01-05", "end": "2026-01-06"},
         "period_b": {"start": "2026-01-07", "end": "2026-01-08"}, "aggregation": "sum"}


def _run_packet(app, session, args, ref=REF):
    return lambda body: tool("compare", "run_analysis", mode="method", method=METHOD, args=args,
                             inputs=[{"name": "orders", "ref": ref}])


def test_periods_normal_entry_matches_independent_recomputation(app):
    with ORDERS.open(encoding="utf-8", newline="") as source:
        rows = list(csv.DictReader(source))
    expected = []
    for window in ("period_a", "period_b"):
        start, end = (date.fromisoformat(SPECS[window][key]) for key in ("start", "end"))
        sample = [row["amount"] for row in rows if start <= date.fromisoformat(row["order_date"]) <= end]
        valid = [Decimal(value) for value in sample if value]
        expected.append((sum(valid), len(valid), sample.count("")))
    assert expected == [(30, 3, 0), (70, 2, 1)]

    session = open_session(app)
    upload_source(app, session, "orders.csv", ORDERS.read_bytes())
    confirm_source_description(app, session, REF, 0, {"grain": "每行一笔订单",
                                                       "columns": {"amount": {"meaning": "实付金额", "unit": "元"}}})
    app.transport.steps[:] = [
        lambda body: tool("period_sign", "inspect", kind="method", ref=METHOD),
        _run_packet(app, session, SPECS),
        lambda body: final("前期 30 元，后期 70 元，相差 40 元。[[p1]]\n<!--claims:new-->"),
        lambda body: verdict("b1"),
    ]
    state = submit_request(app, session, "按登记方法比较两期实付")
    assert state["executions"] == 1
    assert state["state"] == "committed"
    signed = last_packet(app.transport.sent, "period_sign")
    assert signed == signature(METHOD)
    assert search_methods("两期比较")[0]["id"] == METHOD
    assert signed["example"]["args"] == SPECS
    packet = last_packet(app.transport.sent, "compare")
    [result] = packet["results"]
    stats = result["stats"]
    assert [(stats[key]["sum"], stats[key]["valid"], stats[key]["missing"])
            for key in ("period_a", "period_b")] == expected
    assert stats["difference"] == 40 and stats["relative_change"] == 40 / 30
    assert stats["relative_denominator"] == 30
    assert (stats["unit"], stats["description_revision"]) == ("元", 1)
    assert stats["coverage"] == {"window_union_days": 4, "window_span_days": 4, "overlap_days": 0,
                                 "overlap_rows": 0, "outside_rows": 0, "missing_date": 0,
                                 "invalid_date": 0}
    assert request_answer(app, session, state["request_id"])["citations"] == {"p1": result["ref"]}
    assert read_ref(app.store, session, result["ref"])["data"] == stats
    receipt = execution_receipt(app.store, session, packet["execution_id"])
    assert receipt["receipt"]["params"] == SPECS
    [adopted] = receipt["inputs"]
    assert (adopted["ref"], adopted["sha256"], adopted["description_revision"]) == (
        REF, sha256(ORDERS.read_bytes()).hexdigest(), 1)


def test_periods_distinguishes_zero_bad_missing_and_window_coverage(app):
    session = open_session(app)
    upload_source(app, session, "orders.csv", b"order_date,amount\n"
                  b"2026-01-05T09:00:00,0\n2026-01-05T09:00:00,\n"
                  b"2026-01-07T10:00:00,bad\n2026-01-08,6\n"
                  b"2026-01-08T23:01:00,inf\n2026-01-09,10\ninvalid,99\n,88\n")
    app.transport.steps[:] = [_run_packet(app, session, SPECS),
                              lambda body: final("结果见原件。[[p1]]\n<!--claims:new-->"),
                              lambda body: verdict("b1")]
    submit_request(app, session, "比较这两期")
    stats = last_packet(app.transport.sent, "compare")["results"][0]["stats"]
    a, b = stats["period_a"], stats["period_b"]
    assert (a["sum"], a["zeros"], a["missing"], a["duplicate_timestamp_rows"]) == (0, 1, 1, 1)
    assert (b["sum"], b["valid"], b["non_numeric"], b["nonfinite_excluded"], b["distinct_timestamps"]) == (6, 1, 1, 1, 3)
    assert (stats["difference"], stats["relative_change"], stats["unit"]) == (6, None, None)
    assert [stats["coverage"][key] for key in ("outside_rows", "invalid_date", "missing_date")] == [1, 1, 1]

    windows = {**SPECS, "period_a": {"start": "2026-01-06", "end": "2026-01-06"}}
    app.transport.steps[:] = [_run_packet(app, session, windows),
                              lambda body: final("结果见原件。[[p1]]\n<!--claims:new-->"),
                              lambda body: verdict("b1")]
    submit_request(app, session, "比较空窗和后期")
    stats = last_packet(app.transport.sent, "compare")["results"][0]["stats"]
    assert stats["period_a"]["rows"] == 0 and stats["period_a"]["sum"] is None
    assert stats["difference"] is None


def test_invalid_window_column_and_source_do_not_execute(app):
    session = open_session(app)
    upload_source(app, session, "orders.csv", ORDERS.read_bytes())
    cases = [({**SPECS, "period_a": {"start": "2026-02-30", "end": "2026-03-01"}}, REF),
             ({**SPECS, "metric_column": "order_id"}, REF), (SPECS, "source:orders:v9")]
    for index, (args, ref) in enumerate(cases):
        app.transport.steps[:] = [_run_packet(app, session, args, ref),
                                  lambda body: final("本次参数未通过。\n<!--claims:none-->")]
        result = submit_request(app, session, f"比较测试 {index}")
        assert result["executions"] == 0
        assert last_packet(app.transport.sent, "compare")["not_executed"]
    with closing(sqlite3.connect(app.store.root / "kratos.db")) as database:
        assert database.execute("SELECT COUNT(*) FROM executions").fetchone()[0] == 0
