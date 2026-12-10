"""V03-16 representative real-model runs on the production Web routes."""

from contextlib import closing
from pathlib import Path
import sqlite3
import sys

from data_kratos.storage.api import list_attempt_results, read_execution
from fixtures import dump
from history_pairs import app_at, ask, hit, http


def run(root, missing):
    root.mkdir(parents=True, exist_ok=False)
    db = root / "branch.sqlite"
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("CREATE TABLE ledger(k INTEGER, qty INTEGER, branch TEXT)")
        conn.executemany("INSERT INTO ledger VALUES (?,?,?)", [(1, 0, "西部"), (2, 12, "北区"), (2, 4, "南区")])
    app = app_at(root / "data")
    with http(app) as client:
        session = hit(client, "POST", "/api/sessions")["session_id"]
        base = f"/api/sessions/{session}"
        source = hit(client, "POST", f"{base}/sources", params={"filename": "branch.sqlite"}, content=db.read_bytes())
        left = hit(client, "POST", f"{base}/sources/{source['ref']}/query",
                   json={"command_id": "read-left", "name": "ledger", "sql": "SELECT k, qty, branch FROM ledger ORDER BY rowid"})
        right = hit(client, "POST", f"{base}/sources", params={"filename": "directory.csv"},
                    content="k,region\n2,华北\n3,华东\n".encode())
        if missing:
            digest = right["sha256"]
            (app.store.root / "artifacts" / digest[:2] / digest).unlink()
        question = ("用已登记的 join.tables@1，从 source:ledger:v1 和 source:directory:v1 按共同列 k 做 outer 连接，"
                    "另存为「分支对照」，交新表及 CSV、Excel、JSON 三个实际文件。简要报两侧原始行数、匹配、左右独有和重复键扩展。"
                    "另外单独交一张只依赖 ledger v1 的行数和 qty 合计表。若实际来源读取失败，保留独立表并写明缺项。")
        run = ask(client, app, session, question, root / "run.json")
        results = list_attempt_results(app.store, session, run["state"]["attempt_id"])
        executions = {item["execution_id"]: read_execution(app.store, item["execution_id"]) for item in results}
        downloads = []
        for item in (run["answer"] or {}).get("product_views", []):
            for file in item["files"]:
                response = client.get(f"{base}/results/{item['ref']}/files/{file['format']}",
                                      params={"answer_id": run["state"]["answer_id"]})
                downloads.append({"ref": item["ref"], "format": file["format"], "status": response.status_code,
                                  "bytes": len(response.content)})
        dump(root / "evidence.json", {"session": session, "left": left["ref"], "right": right["ref"],
                                      "executions": executions, "results": results, "downloads": downloads})


if __name__ == "__main__":
    run(Path(sys.argv[1]), len(sys.argv) > 2 and sys.argv[2] == "missing")
