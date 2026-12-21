"""Synthetic data for the V0.3 review browser regression."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys

from openpyxl import Workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from conftest import app as fixture, final, handoff, tool, verdict
from data_kratos.clients.web import Web
from data_kratos.llm._wire import TransportError
from data_kratos.runtime.api import confirm_source_description, create_project, open_session, submit_request, upload_source
from test_t13_confirmation import waiting_for
from test_v03_multi import web_app
from test_v03_join import join_inputs
from test_v03_reproduction import run_formal_join


def seed(app, root):
    main, background, tables, mixed = [open_session(app) for _ in range(4)]
    project = create_project(app, "suite-project", "Review project")["project_id"]
    create_project(app, "suite-project-b", "Second project")
    app.transport.steps[:] = [lambda _: final("**A group** is a collection.\n<!--claims:none-->")]
    pure = submit_request(app, main, "Define a group")
    waiting, request = waiting_for(app)
    plain, plain_request = waiting_for(app)
    with web_app(app) as web:
        parent = f"/api/sessions/{tables}"
        database, left, right = join_inputs(app, web, parent, root / "tables.db")
        joined, _, _ = run_formal_join(app, tables, left, right)

    upload_source(app, main, "rows.csv", b"id\n1\n2\n3\n")
    rows = []
    for day in range(1, 73):
        orders = 12 + (7 * day) % 19
        rows.append(f"D{day:03},{orders},{orders * (20 + day % 6)}\n")
    data = upload_source(app, mixed, "series.csv", ("day,count,revenue\n" + "".join(rows)).encode())
    confirm_source_description(app, mixed, data["ref"], 0, {
        "grain": "每天一行",
        "columns": {"count": {"meaning": "订单量", "unit": "笔"}, "revenue": {"meaning": "收入", "unit": "元"}},
    })
    app.transport.steps[:] = [
        lambda _: tool("mixed", "run_analysis", mode="python", inputs=[{"name": "t", "ref": data["ref"]}],
                       code="emit_table('series', data('t')); "
                            "emit_chart('orders', table='series', kind='line', x='day', y='count', title='每日订单量', unit='笔'); "
                            "emit_chart('income', table='series', kind='bar', x='day', y='revenue', title='每日收入', unit='元')"),
        lambda _: final(handoff("### 每日订单和收入\n\n图一：每日订单量按 **72 天**读取。[[p2]]\n\n"
                                "表：每日明细，订单单位为笔，收入单位为元。[[p1]]\n\n图二：每日收入 [[p3]]",
                                {"kind": "chart", "ref": "p2", "block": "b2", "chart_kind": "line"},
                                {"kind": "table", "ref": "p1", "block": "b3"},
                                {"kind": "chart", "ref": "p3", "block": "b4", "chart_kind": "bar"})),
        lambda _: verdict("b1", "b2", "b3", "b4"),
    ]
    mixed_run = submit_request(app, mixed, "混排的表和图")
    app.transport.steps[:] = [
        lambda _: tool("file", "run_analysis", mode="export", inputs=[{"name": "t", "ref": data["ref"]}], formats=["csv"]),
        lambda _: final(handoff("", {"kind": "file", "ref": "p1", "format": "csv", "label": "原始明细 · CSV"}, claim="none")),
        lambda _: verdict("b1"),
    ]
    file_run = submit_request(app, mixed, "仅交 CSV")
    app.transport.steps[:] = [
        lambda _: tool("preview", "run_analysis", mode="python", inputs=[{"name": "t", "ref": data["ref"]}],
                       code="emit_table('Top 3', data('t').head(3))"),
        lambda _: final(handoff("OUTSIDE-F09：此处只正式交付前三天。[[p1]]",
                                {"kind": "table", "ref": "p1", "block": "b1"})),
        lambda _: verdict("b1"),
    ]
    preview = submit_request(app, mixed, "只交付前三天")
    for run in (pure, joined, mixed_run, file_run, preview):
        assert run["state"] == "committed", run
    assert mixed_run["delivery"] == preview["delivery"] == "full", (mixed_run, preview)
    # Rounds that failed outright, each with another kind of reason: the notice above the composer names the reason
    # in words and offers to ask the question again.
    failed, timed_out, crashed, unexplained = [open_session(app) for _ in range(4)]
    app.transport.steps[:] = [lambda _: final("")]
    failed_run = submit_request(app, failed, "A round that fails")
    app.transport.steps[:] = [lambda _: TransportError("timeout")]
    timed_out_run = submit_request(app, timed_out, "A round that times out")
    app.transport.steps[:] = [lambda _: RuntimeError("scripted crash")]
    crashed_run = submit_request(app, crashed, "A round that crashes")
    app.transport.steps[:] = [lambda _: TransportError("not_a_known_code")]
    unexplained_run = submit_request(app, unexplained, "A round that fails for a reason without wording")
    assert [(run["state"], run["stop_reason"]) for run in (failed_run, timed_out_run, crashed_run, unexplained_run)] == [
        ("failed", "empty_draft"), ("failed", "timeout"), ("failed", "internal_error"), ("failed", "not_a_known_code")]
    sqlite = root / "lookup.db"
    with closing(sqlite3.connect(sqlite)) as conn, conn:
        conn.execute("CREATE TABLE orders(id INTEGER PRIMARY KEY, label TEXT)")
        conn.executemany("INSERT INTO orders VALUES (?, ?)", [(9007199254740992, "even"), (9007199254740993, "odd")])
        conn.execute("CREATE TABLE sample_rows(n INTEGER PRIMARY KEY)")
        conn.executemany("INSERT INTO sample_rows VALUES (?)", ((number,) for number in range(1, 10_002)))
    workbook = Workbook()
    workbook.active.append(["item", "quantity"])
    workbook.active.append(["A", 27])
    workbook.active.append(["B", 31])
    workbook.save(root / "import-orders.xlsx")
    app.transport.steps[:] = [lambda _: final("已办理独立咨询。\n<!--claims:none-->")] * 10
    return {"main": main, "pure": pure["answer_id"], "project": project, "background": background,
            "waiting": waiting, "pending": request["card_id"], "pending_request": request["request_id"],
            "plain": plain, "plain_request": plain_request["request_id"],
            "failed": failed, "failed_request": failed_run["request_id"], "timed_out": timed_out, "crashed": crashed,
            "unexplained": unexplained,
            "tables": tables, "joined": joined["answer_id"], "joined_origin": database, "joined_independent": right,
            "mixed": mixed, "mixed_answer": mixed_run["answer_id"], "only_file": file_run["answer_id"],
            "preview": preview["answer_id"],
            "sqlite": str(sqlite)}


root = Path(sys.argv[1])
app = fixture.__wrapped__(root / "data", root / "config")
data = seed(app, root) if len(sys.argv) == 2 else {}
server, _ = Web(app).listen()
print(json.dumps({"entry": server.entry_url(), **data}), flush=True)
server.serve_forever()
