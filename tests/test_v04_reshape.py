"""V04-03. Verify cell membership, sparse dates and transactional named children."""

import pandas as pd
import pytest

from data_kratos.analysis import _reshape
from data_kratos.contracts.errors import Conflict, Invalid
from data_kratos.evidence import _table_exports
from data_kratos.evidence.read_api import read_members, read_ref
from data_kratos.runtime import _tools, api
from data_kratos.storage.api import named_table_ref, read_execution


def session(app, csv):
    sid = api.open_session(app)
    source = api.upload_source(app, sid, "orders.csv", csv.encode())
    attempt = dict(session_id=sid, attempt_id="att_table", request_id="req_table", facts={})

    def run(method, parent=None, **args):
        return _tools.run_analysis(app, attempt, dict(
            mode="method", method=method, inputs=[dict(name="t", ref=parent or source["ref"])],
            args=dict(input="t", **args)), "call_" + method)

    return sid, run


@pytest.mark.parametrize("frequency", ["month", "quarter", "year"])
def test_calendar_observations_follow_registered_grain_through_projection_and_derivation(app, frequency):
    start = {"month": ["2025-01-01", "2025-02-01", "2025-03-01"],
             "quarter": ["2025-01-01", "2025-04-01", "2025-07-01"],
             "year": ["2023-01-01", "2024-01-01", "2025-01-01"]}[frequency]
    raw = "day,amount\n" + "".join(f"{day},{amount}\n" for day, amount in zip(start, [10, 7, 8]))
    sid, run = session(app, raw)
    monthly = run(_reshape.RESAMPLE, date_column="day", frequency=frequency, op="SUM", value="amount")["results"][0]
    renamed = run("transform.table@1", monthly["ref"], steps=[
        dict(op="select", columns=["value", "rows", "start"]), dict(op="rename", columns={"start":"period"})])["results"][0]
    derived = run("derive.columns@1", renamed["ref"], formulas=[
        dict(name="rate", op="ratio", left="value", right="rows")])["results"][0]
    for table, key, col in ((monthly, "start", "value"), (renamed, "period", "value"), (derived, "period", "rate")):
        facts = table["table_facts"]
        assert facts["key"] == key and facts["calendar"]["unrepresented_periods"] == 0
        assert facts["columns"][col]["first_rise"] == [start[1], 7, start[2], 8]
        assert facts["columns"][col]["falls"] == facts["columns"][col]["rises"] == 1
        assert read_ref(app.store, sid, table["ref"])["meta"]["table_facts"] == facts


def test_calendar_exposes_real_zeros_missing_days_and_invalid_input_positions(app):
    sid, run = session(app, "day,v\n2024/1/1,2\n2024-01-01,3\n2024-01-03,0\n2024-01-04,\n,8\nbad,9\n")
    for op, expected in [("SUM", [5, None, 0, None]), ("SIZE", [2, 0, 1, 1]),
                         ("COUNT", [2, 0, 1, 0]), ("NUNIQUE", [2, 0, 1, 0])]:
        packet = run(_reshape.RESAMPLE, date_column="day", frequency="day", op=op,
                     **({} if op == "SIZE" else dict(value="v")))
        rows = read_members(app.store, sid, packet["results"][0]["ref"])["rows"]
        assert [r[-1] for r in rows] == expected
        assert [r[2] for r in rows] == [2, 0, 1, 1]
        summary = packet["results"][1]
        assert summary["stats"]["empty_buckets"] == 1
        assert any("4 个日历桶，其中 1 个无输入行" in s for s in summary["inline_facts"].values())
        effect = read_execution(app.store, packet["execution_id"])["receipt"]["effects"]
        assert effect["missing_rows"] == [5] and effect["invalid_rows"] == [6]
        assert [b["input_rows"] for b in effect["buckets"]] == [[1, 2], [], [3], [4]]


@pytest.mark.parametrize("freq,first,end", [
    ("week", "2024-02-26", "2024-03-03"), ("month", "2024-02-01", "2024-02-29"),
    ("quarter", "2024-01-01", "2024-03-31"), ("year", "2024-01-01", "2024-12-31")])
def test_calendar_boundaries_and_distinct(freq, first, end):
    df = pd.DataFrame({"d": ["2025-01-01", "2024-02-29", "2024-02-28"], "v": ["b", "a", "a"]})
    args = dict(date_column="d", frequency=freq, op="NUNIQUE", value="v")
    table, stats, effect = _reshape.resample(args, df, {"ref": "source:x:v1"})
    assert table.iloc[0].tolist() == [first, end, 2, 2, 0, 0, 1]
    assert stats["first"] == "2024-02-28" and stats["last"] == "2025-01-01"
    assert effect["buckets"][-1]["input_rows"] == [1]
    assert all(r == 0 for r in table["rows"][1:-1])


def test_pivot_duplicate_and_sparse_cells_then_melt_and_read_back_named_child(app, monkeypatch):
    sid, run = session(app, "shop,month,paid\nA,Jan,4\nB,Feb,0\nA,Jan,6\nA,Feb,\n")
    pivot = dict(operation="pivot", index=["shop"], key="month", value="paid")
    with pytest.raises(Invalid, match="聚合"):
        run(_reshape.RESHAPE, **pivot)
    pkt = run(_reshape.RESHAPE, **pivot, op="SUM", save_as="门店月表", formats=["csv", "json"])
    wide = pkt["results"][0]["ref"]
    assert named_table_ref(app.store, sid, "门店月表") == wide
    assert read_members(app.store, sid, wide)["rows"] == [["A", 10, None], ["B", None, 0]]
    groups = read_execution(app.store, pkt["execution_id"])["receipt"]["effects"]["cells"]
    assert [c["input_rows"] for c in groups] == [[1, 3], [2], [4]]
    assert "不能还原" in read_ref(app.store, sid, wide)["meta"]["scope"]
    melt = dict(operation="melt", index=["shop"], key="month", value="paid", columns=["Jan", "Feb"])
    child = run(_reshape.RESHAPE, wide, **melt, save_as="还原表")["results"][0]["ref"]
    assert read_members(app.store, sid, child)["rows"] == [
        ["A", "Jan", 10], ["A", "Feb", None], ["B", "Jan", None], ["B", "Feb", 0]]
    assert read_ref(app.store, sid, child)["parents"] == [wide]
    other = run(_reshape.RESHAPE, child, **pivot)["results"][0]["ref"]
    assert read_members(app.store, sid, other)["rows"] == read_members(app.store, sid, wide)["rows"]
    with pytest.raises(Conflict):
        run(_reshape.RESHAPE, **pivot, op="COUNT", save_as="门店月表")

    def fail(*args):
        raise OSError("format failed")

    monkeypatch.setattr(_table_exports, "render", fail)
    failed = run(_reshape.RESHAPE, **pivot, op="COUNT", save_as="门店月表", replace_ref=wide)
    assert failed["status"] == "partial" and named_table_ref(app.store, sid, "门店月表") == wide
    assert read_members(app.store, sid, wide)["rows"][0][1] == 10


def test_ambiguous_labels_dates_and_output_guard():
    df = pd.DataFrame({"i": ["A", "B"], "k": [1, "1"], "v": [1, 2]})
    args = dict(operation="pivot", index=["i"], key="k", value="v")
    with pytest.raises(Invalid, match="重名"):
        _reshape.reshape(args, df, {"ref": "source:x:v1"})
    with pytest.raises(Invalid, match="有效日期"):
        _reshape.resample(dict(date_column="i", frequency="day", op="SIZE"), df, {"ref": "source:x:v1"})
    with pytest.raises(Invalid, match="单元格"):
        _reshape.resample(dict(date_column="d", frequency="day", op="SIZE"),
                          pd.DataFrame({"d": ["1900-01-01", "2026-01-01"]}), {"ref": "source:x:v1"})


@pytest.mark.parametrize("cite_only", [False, True])
def test_one_table_can_back_both_csv_and_workbook_in_a_single_review(app, cite_only):
    import io
    import json

    import openpyxl
    from conftest import final, tool, verdict
    from data_kratos.read.api import result_file

    sid, _ = session(app, "shop,month,paid\nA,Jan,4\nA,Jan,6\nB,Feb,0\n")
    items = [{"label": fmt, "kind": "file", "format": fmt, "ref": "p1"} for fmt in ("csv", "xlsx")]
    if cite_only:
        items = [{"label": "透视表", "ref": "p1"}]
    draft = ("透视表 [[p1]] 可下载 CSV 和 XLSX。\n" if cite_only else "")
    draft += "<!--handoff:" + json.dumps(dict(version=2, claim="new", items=items, missing=[])) + "-->"
    app.transport.steps[:] = [
        lambda _: tool("pivot", "run_analysis", mode="method", method=_reshape.RESHAPE,
                       inputs=[dict(name="t", ref="source:orders:v1")],
                       args=dict(input="t", operation="pivot", index=["shop"], key="month", value="paid",
                                 op="SUM", formats=["csv", "xlsx"])),
        lambda _: final(draft), lambda _: verdict("b1") if cite_only else verdict("b1", "b2")]
    result = api.submit_request(app, sid, "用 CSV 和 XLSX 分别给按店按月求和的透视表。")
    review = json.loads(app.transport.sent[-1]["body"]["messages"][-1]["content"])
    entry = next(e for e in review["evidence"] if e["kind"] == "table")
    assert entry["formats"] == [{"format": fmt, "status": "available"} for fmt in ("csv", "xlsx")]
    assert result["review"] == "passed" and result["delivery"] == "full"
    data = result_file(app, sid, entry["ref"], "xlsx", result["answer_id"])["data"]
    book = openpyxl.load_workbook(io.BytesIO(data), read_only=True)
    try:
        assert list(book.active.values) == [("shop", "Jan", "Feb"), ("A", 10, None), ("B", None, 0)]
    finally:
        book.close()

@pytest.mark.parametrize("frequency", ["day", "week", "month", "quarter", "year"])
@pytest.mark.parametrize("op", ["SIZE", "COUNT", "NUNIQUE", "SUM"])
def test_shuffled_year_boundary_members_and_aggregates(frequency, op):
    """Build the expected calendar independently, including empty intermediate buckets."""
    from datetime import date, timedelta
    from itertools import groupby

    observations = [("2025-04-01", 0), ("2024-12-31", 6), ("2025-01-02", None),
                    ("2024-12-30", 6), ("2025-04-01", 0), ("2025-01-01", 3)]
    def key(day):
        if frequency == "day":
            return day
        if frequency == "week":
            return day.isocalendar()[:2]
        if frequency == "month":
            return day.year, day.month
        if frequency == "quarter":
            return day.year, (day.month - 1) // 3
        return day.year

    calendar = [date(2024, 1, 1) + timedelta(days=i) for i in range(366 + 365)]
    periods = [list(g) for _, g in groupby(calendar, key)]
    relevant = [p for p in periods if p[-1] >= date(2024, 12, 30) and p[0] <= date(2025, 4, 1)]
    for records in [observations, list(reversed(observations))]:
        frame = pd.DataFrame(records, columns=["d", "amount"], dtype=object)
        options = dict(date_column="d", frequency=frequency, op=op)
        if op != "SIZE":
            options["value"] = "amount"
        table, _, effects = _reshape.resample(options, frame, {"ref": "source:x:v1"})
        assert len(effects["buckets"]) == len(relevant) == len(table)
        for days, row, bucket in zip(relevant, table.values.tolist(), effects["buckets"], strict=True):
            members = [i for i, (d, _) in enumerate(records, 1) if date.fromisoformat(d) in days]
            observed = [records[i-1][1] for i in members if records[i-1][1] is not None]
            answer = dict(SIZE=len(members), COUNT=len(observed), NUNIQUE=len(set(observed)),
                          SUM=sum(observed) if observed else None)[op]
            assert row[:3] == [days[0].isoformat(), days[-1].isoformat(), len(members)]
            assert row[-1] == answer
            assert sorted(bucket["input_rows"]) == members
            if op != "SIZE":
                assert row[3:6] == [len(observed), len(members)-len(observed), 0]


def test_named_children_survive_cold_read_with_composite_keys_and_members(app):
    from data_kratos.app import create_app

    sid, run = session(app, "shop,city,month,paid\nA,S,Feb,0\nB,S,Jan,3\nA,N,Feb,9\nA,S,Jan,\n")
    shape = dict(index=["shop", "city"], key="month", value="paid")
    wide = run(_reshape.RESHAPE, operation="pivot", save_as="宽表", **shape)["results"][0]["ref"]
    child = run(_reshape.RESHAPE, wide, operation="melt", save_as="长表",
                columns=["Jan", "Feb"], **shape)["results"][0]["ref"]
    store = create_app(app.store.root, app.config_dir).store
    assert named_table_ref(store, sid, "宽表") == wide and named_table_ref(store, sid, "长表") == child
    assert read_ref(store, sid, child)["parents"] == [wide]
    assert read_members(store, sid, wide)["rows"] == [["A", "S", 0, None], ["B", "S", None, 3], ["A", "N", 9, None]]
    assert read_members(store, sid, child)["rows"] == [
        ["A", "S", "Jan", None], ["A", "S", "Feb", 0], ["B", "S", "Jan", 3],
        ["B", "S", "Feb", None], ["A", "N", "Jan", None], ["A", "N", "Feb", 9]]
    parent = read_ref(store, sid, wide)
    effects = read_execution(store, parent["execution_id"])["receipt"]["effects"]
    assert (effects["unobserved_cells"], effects["all_missing_cells"]) == (2, 1)
    assert "展开时无对应行的格也会生成空值行" in parent["meta"]["scope"]
    source_cells = effects["cells"]
    assert {(r["row"], r["column"]): r["input_rows"] for r in source_cells} == {
        (1, "Feb"): [1], (2, "Jan"): [2], (3, "Feb"): [3], (1, "Jan"): [4]}
