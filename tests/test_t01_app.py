"""T01：干净目录启动、同键幂等、同键异输入冲突、关闭进程后按原身份冷读。"""

import json
import os
import sqlite3
import subprocess
import sys
import threading

from conftest import admitted_client
import pytest

from data_kratos.clients.web import Web
from data_kratos.contracts.errors import Conflict, KratosError
from data_kratos.llm._wire import TransportError
from data_kratos.runtime.api import open_session, read_request_state, submit_request
from data_kratos.storage.api import list_model_calls, list_requests


def cli(*args, stdin=None):
    result = subprocess.run([sys.executable, "-m", "data_kratos", *map(str, args)], input=stdin,
                            env={**os.environ, "PYTHONUTF8": "1"}, capture_output=True, text=True, encoding="utf-8")
    return result.returncode, json.loads(result.stdout)


def test_clean_directory_starts(tmp_path):
    code, status = cli("--data-dir", tmp_path / "data", "--config-dir", tmp_path / "config", "status")
    assert (code, status) == (0, {"data_dir": str(tmp_path / "data"), "sessions": 0})


def test_process_exit_then_cold_read_by_identity(tmp_path):
    base = ("--data-dir", tmp_path / "data", "--config-dir", tmp_path / "config")
    session = cli(*base, "session")[1]["session_id"]
    ask = json.dumps({"question": "每日订单笔数", "request_id": "req_fixed"})
    code, first = cli(*base, "ask", "--session", session, stdin=ask)
    assert (code, first["error"]) == (1, "Unconfigured"), "干净配置目录：请求先登记，派发前才反馈配置缺失"

    _, read = cli(*base, "request", "req_fixed")
    assert (read["question"], read["session_id"], read["run"]["attempt_id"]) == ("每日订单笔数", session, None)
    assert cli(*base, "ask", "--session", session, stdin=ask)[1]["error"] == "Unconfigured"
    code, conflict = cli(*base, "ask", "--session", session,
                         stdin=json.dumps({"question": "换个问题", "request_id": "req_fixed"}))
    assert (code, conflict["error"]) == (1, "Conflict")
    with sqlite3.connect(tmp_path / "data" / "kratos.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 1
    assert cli(*base, "status")[1]["sessions"] == 1


def test_same_key_resend_reads_back_without_rerunning(app):
    session = open_session(app)
    app.transport.steps.append(lambda body: TransportError("timeout"))
    first = submit_request(app, session, "每日订单笔数", [], "req_same")
    assert (first["state"], first["stop_reason"], first["calls"]) == ("failed", "timeout", 1)
    sent = len(app.transport.sent)
    again = submit_request(app, session, "每日订单笔数", [], "req_same")
    assert (again["attempt_id"], again["state"]) == (first["attempt_id"], "failed")
    assert len(app.transport.sent) == sent and len(list_requests(app.store, session)) == 1
    assert list_model_calls(app.store, session)[0]["attempt_id"] == first["attempt_id"]
    with pytest.raises(Conflict):
        submit_request(app, session, "另一个问题", [], "req_same")
    with pytest.raises(KratosError):
        read_request_state(app, "req_missing")


def test_web_starts_on_clean_directory(app):
    server, _ = Web(app).listen(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = admitted_client(server)
    try:
        assert client.get("/api/health").json() == {"ok": True}
        assert client.get("/api/nope").status_code == 404
    finally:
        client.close()
        server.shutdown()
        server.server_close()
