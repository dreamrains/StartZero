"""V0.2 项目配置分组、实际请求参数和 Windows 入口所用的本机监听行为。"""

import re
import socket
import subprocess
import sys
from contextlib import contextmanager
from threading import Event, Thread
from urllib.parse import urlsplit
from urllib.request import urlopen

import httpx
from conftest import ORDERS, final, tool, verdict
from test_fix_checklist import wait_until

from data_kratos.clients import web
from data_kratos.clients._access import EXCHANGE, HEADER
from data_kratos.llm.api import resolve_config
from data_kratos.runtime.api import open_session, submit_request, upload_source


def test_project_file_overrides_environment_and_stays_pinned(app, monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_KRATOS_API_BASE", "https://environment.example/v1")
    monkeypatch.setenv("DATA_KRATOS_API_KEY", "process-key")
    monkeypatch.setenv("DATA_KRATOS_MODEL_ID", "glm-5.3-flash")
    assert resolve_config(app.config_dir).source == "environment"
    app.env_file = tmp_path / "模型 参数.env"
    app.env_file.write_text("DATA_KRATOS_API_BASE=https://file.example/v1\nDATA_KRATOS_API_KEY=file-key\n"
                            "DATA_KRATOS_MODEL_ID=glm-5.3-flash\nDATA_KRATOS_CONTEXT_TOKENS=16384\n"
                            "DATA_KRATOS_REASONING_EFFORT=high\nDATA_KRATOS_REVIEW_REASONING_EFFORT=low\n"
                            "DATA_KRATOS_MAX_INPUT_TOKENS=14000\nDATA_KRATOS_MAX_OUTPUT_TOKENS=512\n", encoding="utf-8")

    session = open_session(app)
    upload_source(app, session, "orders.csv", ORDERS.read_bytes())
    app.transport.steps[:] = [
        lambda body: tool("describe", "run_analysis", mode="method", method="describe.numeric@1",
                          inputs=[{"name": "orders", "ref": "source:orders:v1"}],
                          args={"input": "orders", "column": "amount"}),
        lambda body: final("有效 5，P50 为 20。[[p1]]\n<!--claims:new-->"),
        lambda body: verdict("b1"),
    ]
    app.hooks["before_review"] = lambda attempt: app.env_file.write_text(
        app.env_file.read_text(encoding="utf-8").replace("512", "768").replace("EFFORT=low", "EFFORT=max"),
        encoding="utf-8")
    state = submit_request(app, session, "统计金额")
    assert state["state"] == "committed"
    assert all(call["url"] == "https://file.example/v1/chat/completions" for call in app.transport.sent)
    analysis, review = app.transport.sent[0]["body"], app.transport.sent[-1]["body"]
    assert (analysis["max_tokens"], review["max_tokens"]) == (512, 512)
    assert (analysis["reasoning_effort"], review["reasoning_effort"]) == ("high", "low")
    assert app.config().output_limit("analysis") == 768
    assert app.config().effective_reasoning("review") == "max"


def test_invalid_chosen_file_has_zero_dispatch_and_saved_web_fields_survive(app, monkeypatch, tmp_path):
    app.env_file = tmp_path / "project.env"
    app.env_file.write_text("DATA_KRATOS_MODEL_ID=glm-5.3-flash\n", encoding="utf-8")
    local = web.Web(app)
    code, effective, _ = local.handle("GET", "/api/settings", {}, b"")
    assert (code, effective["source"], effective["reason"]) == (200, "env_file", "project_config_incomplete")
    session = open_session(app)
    code, rejected, _ = local.handle("POST", f"/api/sessions/{session}/requests", {},
                                     '{"question":"概念问题"}'.encode())
    assert code == 400 and rejected["error"] == "Unconfigured"
    assert not app.transport.sent

    app.transport.steps[:] = [lambda body: final("OK")]
    code, saved, _ = local.handle("POST", "/api/settings/test-and-save", {},
                                  b'{"base_url":"https://saved.example/v1","model":"glm-5.3-flash",'
                                  b'"api_key":"saved-test","context_tokens":8192,"max_input_tokens":1000,'
                                  b'"max_output_tokens":1024,"reasoning_effort":"high"}')
    assert code == 200 and saved["settings"]["source"] == "env_file"
    app.env_file = None
    monkeypatch.delenv("DATA_KRATOS_API_BASE", raising=False)
    resolved = app.config()
    assert resolved.source == "saved"
    assert (resolved.profile.context_tokens, resolved.max_input_tokens, resolved.output_limit("analysis")) == (
        8192, 1000, 1024)
    assert resolved.effective_reasoning("review") == "high"
    _, status, _ = local.handle("GET", "/api/settings", {}, b"")
    assert status["editable"]["max_input_tokens"] == 1000
    assert "saved-test" not in repr(status)
    before = len(app.transport.sent)
    submit_request(app, open_session(app), "超过模型输入空间 " * 2000)
    assert len(app.transport.sent) == before

    app.transport.steps[:] = [lambda body: final("OK")]
    code, saved, _ = local.handle("POST", "/api/settings/test-and-save", {},
                                  b'{"base_url":"https://saved.example/v1","model":"glm-5.3-flash",'
                                  b'"reasoning_effort":"max","review_reasoning_effort":"low"}')
    assert code == 200 and saved["ok"]
    assert saved["settings"]["editable"]["review_reasoning_effort"] == "low"
    assert saved["settings"]["fields"]["review_reasoning"] == {"value": "low", "source": "saved"}
    assert app.transport.sent[-1]["body"]["reasoning_effort"] == "max"


def test_browser_opens_only_for_the_successfully_listening_instance(app, monkeypatch, capsys):
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        port = occupied.getsockname()[1]
        opened = []
        monkeypatch.setattr(web.webbrowser, "open", lambda address: opened.append(address) or True)
        assert web.serve(app, port, open_browser=True) == 1
        assert not opened and str(port) in capsys.readouterr().err

    real_listen = web.Web.listen
    ready = Event()
    result = {}

    def listen(web_app, port):
        server, actual = real_listen(web_app, port)
        result["server"] = server
        return server, actual

    def open_address(address):
        with urlopen(address.split("/#", 1)[0] + "/api/health", timeout=3) as response:
            result["status"] = response.status
        result["url"] = address
        ready.set()
        return True

    monkeypatch.setattr(web.Web, "listen", listen)
    monkeypatch.setattr(web.webbrowser, "open", open_address)
    running = Thread(target=web.serve, args=(app, 0), kwargs={"open_browser": True}, daemon=True)
    running.start()
    try:
        assert ready.wait(8)
        assert result["status"] == 200
        assert result["url"].startswith("http://127.0.0.1:") and "/#entry=" in result["url"]
    finally:
        if "server" in result:
            result["server"].shutdown()
        running.join(5)
    assert not running.is_alive()


def test_two_cli_instances_cannot_listen_on_one_port_and_can_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONUTF8", "1")

    @contextmanager
    def instance(name, port):
        path = tmp_path / f"{name}.log"
        args = [sys.executable, "-m", "data_kratos", "--data-dir", str(tmp_path / name / "data"),
                "--config-dir", str(tmp_path / name / "config"), "serve", "--port", str(port)]
        with path.open("wb") as log, subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=log,
                                                        stderr=subprocess.STDOUT) as process:
            try:
                yield process, path
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=5)

    def address(log):
        match = re.search(r"http://127\.0\.0\.1:\d+/#entry=[\w-]+", log.read_text(encoding="utf-8"))
        return urlsplit(match.group()) if match else None

    def exchange(entry):
        with httpx.Client(base_url=f"http://{entry.netloc}", trust_env=False) as client:
            response = client.post(EXCHANGE, json={"entry": entry.fragment.removeprefix("entry=")})
            assert response.status_code == 200
            assert client.get("/api/settings", headers={HEADER: response.json()["access"]}).status_code == 200

    with instance("first", 0) as (first, log):
        assert wait_until(lambda: address(log) is not None or first.poll() is not None, 15)
        first_entry = address(log)
        assert first_entry is not None and first.poll() is None
        with instance("second", first_entry.port) as (second, log):
            assert wait_until(lambda: second.poll() is not None or address(log) is not None, 15)
            second_started = address(log) is not None
            assert not second_started, "第二实例占用已绑定端口却打印了启动入口"
            assert second.wait(timeout=5) == 1
            assert f"无法监听本机回环端口 {first_entry.port}" in log.read_text(encoding="utf-8")
        assert first.poll() is None
        exchange(first_entry)

    with instance("restart", first_entry.port) as (restart, log):
        assert wait_until(lambda: address(log) is not None or restart.poll() is not None, 15)
        restarted = address(log)
        assert restarted is not None and restarted.port == first_entry.port
        exchange(restarted)
