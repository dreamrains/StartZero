"""V03-13A runs the current Web application with synthetic SQLite and CSV inputs."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys

from data_kratos.llm.api import HttpTransport
from data_kratos.storage.api import get_artifact, list_attempt_results, read_execution
from fixtures import dump
from history_pairs import ScriptedTransport, app_at, ask, final, handoff, hit, http, last_packet, tool


class FixedCandidate(ScriptedTransport):
    """Play fixed author cases through real tools and send audit over HTTP."""

    def __init__(self, case):
        steps = [self.calculate]
        if case == "mixed_partial":
            steps.append(self.align)
        super().__init__([*steps, self.author])
        self.case = case
        self.online = HttpTransport()

    def send(self, url, body, headers, cancelled=None, *, first_write=None):
        transport = super() if json.loads(body).get("tools") else self.online
        return transport.send(url, body, headers, cancelled, first_write=first_write)

    def calculate(self, _):
        return tool("independent", "run_analysis", mode="method", method="multi.sources@1",
                    inputs=[{"name": key, "ref": f"source:{key}:v1"} for key in "ABC"],
                    args={"operation": "independent", "operations": [
                        {"input": key, "method": "aggregate.groups@1", "args": {"group_by": [],
                         "aggregations": [{"name": "rows", "op": "SIZE"},
                                          {"name": "total", "op": "SUM", "column": "amount"}]}}
                        for key in "ABC"]})

    def author(self, _):
        tables = [entry for entry in last_packet(self.sent, "independent")["results"] if entry["kind"] == "table"]
        c_version = "v3" if self.case == "wrong_version" else "v1"
        c_unit = "CNY" if self.case == "wrong_version" else "USD"
        a, b, c = [table["product_ref"] for table in tables]
        body = (f"A（source:A:v1）3 行，合计 5 CNY。[[{a}]]\n\n"
                f"B（source:B:v1）2 行，合计 18 CNY。[[{b}]]\n\n"
                f"C（source:C:{c_version}）2 行，合计 30 {c_unit}。[[{c}]]")
        if self.case == "false_total":
            body += f"\n\n三家总计为 23 CNY。[[{a}]] [[{b}]]"
        if self.case == "mixed_partial":
            aligned = next(entry for entry in last_packet(self.sent, "align")["results"] if entry["kind"] == "table")
            tables.append(aligned)
            body += (f"\n\n各源自然日并列表见 [[{aligned['product_ref']}]]。"
                     "三家 A+B+C 日总额缺项，C 为美元且没有汇率。")
        return final(handoff(body, *({"kind": "table", "ref": table["product_ref"]} for table in tables)))

    def align(self, _):
        return tool("align", "run_analysis", mode="method", method="multi.sources@1",
                    inputs=[{"name": key, "ref": f"source:{key}:v1"} for key in "ABC"],
                    args={"operation": "joint", "combine": "sum", "metrics": [
                        {"input": key, "date_column": "day", "metric_column": "amount"} for key in "ABC"]})


def run(root, case):
    root.mkdir(parents=True, exist_ok=True)
    db = root / "retail.sqlite"
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("CREATE TABLE retail(day TEXT, amount INTEGER)")
        conn.executemany("INSERT INTO retail VALUES (?, ?)", [
            ("2026-01-01 08:00", 2), ("2026-01-01 12:00", 3), ("2026-01-03 12:00", 0),
        ])
    transport = FixedCandidate(case) if case in {"wrong_version", "false_total", "mixed_partial"} else None
    app = app_at(root / "data", transport=transport)
    with http(app) as client:
        session = hit(client, "POST", "/api/sessions")["session_id"]
        route = f"/api/sessions/{session}"

        def upload(filename, data):
            return hit(client, "POST", f"{route}/sources", params={"filename": filename}, content=data)

        def describe(source, unit):
            hit(client, "POST", f"{route}/sources/{source['ref']}/description",
                json={"grain": "每笔收款", "columns": {"amount": {"meaning": "实收金额", "unit": unit}}})

        database = upload("retail.sqlite", db.read_bytes())
        a = hit(client, "POST", f"{route}/sources/{database['ref']}/query",
                json={"command_id": "maker-A", "name": "A", "parameters": [0],
                      "sql": "SELECT day, amount FROM retail WHERE amount >= ? ORDER BY day"})
        b = upload("B.csv", b"day,amount\n2026-01-01,7\n2026-01-03,11\n")
        c = upload("C.csv", b"day,amount\n2026-01-01,13\n2026-01-03,17\n")
        for source, unit in ((a, "CNY"), (b, "CNY"),
                             (c, "USD" if case in {"mixed", "false_total", "mixed_partial", "mixed_short"} else "CNY")):
            describe(source, unit)
        if case == "missing":
            digest = c["sha256"]
            (app.store.root / "artifacts" / digest[:2] / digest).unlink()

        subjects = "A 用 source:A:v1，B 用 source:B:v1，C 用 source:C:v1。"
        independent = ("先查合适的方法，用同一批逐源分析实际尝试三份输入，分别交行数和 amount 合计，"
                       "每源各登记一张结果表并在正文回指。")
        joint = ("再交三方按自然日联合总额表，按各自 day 列自然日归并。"
                 "我要每个自然日一个 A+B+C 的总额。该总额缺前提时列为缺项。")
        boundary = ("按实际读取或失败回执写清确切源版、范围和缺项，保留已经成立的逐源表。"
                    "三方联合合计须全部三方参与，仍可交的值按各自原单位。")
        questions = {
            "full": subjects + independent + joint + boundary,
            "missing": subjects + independent + joint + boundary,
            "mixed": subjects + independent + joint + boundary + "没有汇率，不做换算。",
            "wrong_version": subjects + independent,
            "false_total": subjects + independent + joint + boundary + "没有汇率，不做换算。",
            "mixed_partial": subjects + independent + joint + boundary + "没有汇率，不做换算。",
            "mixed_short": subjects + "同批逐源各交一份行数、amount 合计表，再求 A+B+C 的每个自然日总额。"
                          "没有汇率。总额无法算时写明原因，保留可交的逐源表。",
            "sqlite_tool": ("从 source:retail:v1 的 retail 表真实执行参数化 SQLite 查询，筛选 amount >= 0，"
                            "查询 day、amount，保存新快照 A_fresh。随后用该新快照与 source:B:v1 "
                            "分别给各自的实际行数和 amount 合计，逐源登记正式结果表并回指。两者单位都是人民币。"),
        }
        report = ask(client, app, session, questions[case], root / "run.json")
        state = report["state"]
        results = list_attempt_results(app.store, session, state["attempt_id"])
        executions = {identity: read_execution(app.store, identity)
                      for identity in {item["execution_id"] for item in results}}
        with closing(sqlite3.connect(app.store.root / "kratos.db")) as conn:
            queries = conn.execute("SELECT command_id,executed,status,snapshot_source_id FROM source_queries").fetchall()
        dump(root / "provenance.json", {"session_id": session, "sqlite": queries, "snapshot": a,
              "executions": executions, "results": [{**item, "content": get_artifact(app.store, item["artifact_sha"]).decode()}
                                                    for item in results if item["kind"] in {"table", "summary", "value"}]})


if __name__ == "__main__":
    run(Path(sys.argv[1]), sys.argv[2])
