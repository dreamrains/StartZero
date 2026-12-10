"""T04：Windows 本地 Python。默认入口实际执行并登记；时限、取消与进程收口；参数在启动前校验。"""

import json
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from conftest import ORDERS, final, last_packet, packet, tool, verdict
from data_kratos.analysis import _python, api as analysis
from data_kratos.analysis.api import catalog, modes
from data_kratos.evidence.read_api import read_ref
from data_kratos.runtime import _loop
from data_kratos.runtime._tools import tool_definitions
from data_kratos.runtime.api import (confirm_source_description, open_session, revoke_source, submit_request,
                                     upload_source)
from data_kratos.sources.read_api import read_version
from data_kratos.storage.api import get_artifact, read_execution, read_history, read_result

ORDERS_INPUT = [{"name": "orders", "ref": "source:orders:v1"}]
DAILY = """
orders = data('orders')
daily = orders.groupby('order_date').size().reset_index(name='order_count').sort_values('order_date')
emit_table('daily', daily, download='csv', title='每日订单笔数')
emit_chart('daily_chart', table='daily', kind='line', x='order_date', y='order_count', title='每日订单笔数')
jan7 = daily[daily['order_date'] == '2026-01-07']['order_count'].iloc[0]
jan6 = daily[daily['order_date'] == '2026-01-06']['order_count'].iloc[0]
emit_value('diff', int(jan7 - jan6), unit='笔', label='1 月 7 日比 6 日多的订单笔数', scope='日计数差', parents=['daily'])
print('rows', len(daily))
"""


def orders(app):
    session = open_session(app)
    upload_source(app, session, "orders.csv", ORDERS.read_bytes())
    return session


def run_python(call_id="c1", code=DAILY, inputs=ORDERS_INPUT, **extra):
    return lambda body: tool(call_id, "run_analysis", mode="python", inputs=inputs, code=code, **extra)


def pid_alive(pid: int) -> bool:
    listing = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True).stdout
    return str(pid) in listing.decode("mbcs", "replace")


def test_default_entry_executes_local_python_and_registers(app):
    assert analysis.modes() == ("method", "python", "export"), "工具声明与运行能力一致"
    session = orders(app)
    # 行粒度和金额列单位分别作为实际采用的说明，订单计数的单位仍可按用户口径写入正文。
    confirm_source_description(app, session, "source:orders:v1", 0, {
        "grain": "每行一笔订单", "columns": {"amount": {"meaning": "实付金额", "unit": "元"}}})
    app.transport.steps[:] = [run_python(),
                              lambda body: final("四天为 2、1、2、1，5 日和 7 日并列。[[p1]] 7 日比 6 日多 1 笔 [[p3]]\n<!--claims:new-->"),
                              lambda body: verdict("b1")]
    result = submit_request(app, session, "每行是一笔订单。给我每日订单笔数的表和折线图。")
    assert (result["state"], result["executions"]) == ("committed", 1)
    assert app.transport.sent[0]["body"]["tools"][1]["function"]["parameters"]["properties"]["mode"]["enum"] == [
        "method", "python", "export", "sqlite"]
    run = packet(app.transport.sent, 1, "c1")
    assert (run["status"], run["mode"]) == ("completed", "python")
    stdout, table, chart, value = run["results"]
    assert (table["kind"], table["product_ref"], table["preview"]) == ("table", "p1", [
        ["2026-01-05", 2], ["2026-01-06", 1], ["2026-01-07", 2], ["2026-01-08", 1]])
    assert (chart["kind"], chart["data_ref"], chart["product_ref"]) == ("chart", table["ref"], "p2")
    assert (value["kind"], value["value"], value["unit"], value["label"]) == ("value", 1, "", "1 月 7 日比 6 日多的订单笔数")
    assert value["unit_declared"] == "笔"
    assert "not_executed" not in run and "failed" not in run

    execution = read_execution(app.store, run["execution_id"])
    receipt = execution["receipt"]
    assert (receipt["runtime"], receipt["process_closed"], receipt["timeout_seconds"]) == ("local-python", True, 30)
    assert receipt["pid"] > 0 and receipt["versions"]["pandas"] and receipt["reads"] == ["orders"]
    assert receipt["code_sha256"] == execution["spec"]["code_sha256"]
    assert get_artifact(app.store, run["artifact_shas"]["code"]).decode("utf-8") == DAILY, "实际代码原件可读"
    source_id = read_version(app.store, session, "source:orders:v1").source_id
    table_record = read_result(app.store, table["ref"])
    value_record = read_result(app.store, value["ref"])
    chart_record = read_result(app.store, chart["ref"])
    assert table_record["depends"] == [source_id] and table_record["parents"] == []
    assert value_record["parents"] == [table["ref"]] and value_record["depends"] == [source_id], "派生值回指依据"
    assert chart_record["parents"] == [table["ref"]]
    stdout_view = read_ref(app.store, session, stdout["ref"])
    assert (stdout_view["kind"], stdout_view["product_ref"], stdout_view["data"]["text"]) == ("stdout", None, "rows 4\n")


def test_python_entry_is_discoverable_and_wrong_names_point_back(app):
    """真实模型曾因不知道 data('<别名>') 而连续猜错变量名：约定必须可发现，错误回包指回说明。"""
    session = orders(app)
    inspect, compute = [item["function"] for item in tool_definitions(modes(), catalog())
                        if item["function"]["name"] != "ask_user"]
    assert "python@1" in inspect["description"] and "data('<输入别名>')" in compute["description"]
    app.transport.steps[:] = [lambda body: tool("c0", "inspect", kind="method", ref="python@1"),
                              run_python(call_id="c1", code="emit_table('t', daily_orders)"),
                              run_python(call_id="c2", code=DAILY),
                              lambda body: final("四天为 2、1、2、1。[[p1]]" + chr(92) + "n<!--claims:new-->"),
                              lambda body: verdict("b1")]
    result = submit_request(app, session, "给我每日订单笔数的表和折线图")
    contract = packet(app.transport.sent, 1, "c0")
    assert (contract["id"], contract["example"]["mode"]) == ("python@1", "python")
    assert contract["environment"]["data"].startswith("data('<输入别名>')") and "signature" not in contract
    failed = packet(app.transport.sent, 2, "c1")
    assert (failed["status"], failed["error"]["type"]) == ("failed", "NameError")
    assert "python@1" in failed["hint"], "名称用错时指回运行环境说明"
    assert (result["state"], result["executions"]) == ("committed", 2)
    app.transport.steps[:] = [
        lambda body: tool("c9", "run_analysis", mode="method", method="python@1", inputs=ORDERS_INPUT),
        lambda body: final("无法执行。<!--claims:none-->")]
    submit_request(app, session, "把 python 当方法调用")
    closed = last_packet(app.transport.sent, "c9")
    assert (closed["error"], closed["path"], closed["not_executed"]) == ("Invalid", ["mode"], True)
    assert 'mode="python"' in closed["message"]


def test_invalid_parameters_never_start_a_process(app, monkeypatch):
    started = []
    real = _python.run_child
    monkeypatch.setattr(_python, "run_child", lambda *args, **kwargs: started.append(args) or real(*args, **kwargs))
    session = orders(app)
    bad_calls = [(dict(timeout=value), ["timeout"]) for value in (True, 30.0, "5", 0, 31, -1)]
    bad_calls += [(dict(code="   "), ["code"]), (dict(method="describe.numeric@1"), ["method"]),
                  (dict(args={"x": 1}), ["args"])]
    for index, (extra, path) in enumerate(bad_calls):
        app.transport.steps[:] = [run_python(f"c{index}", **extra), lambda body: final("无法执行。<!--claims:none-->")]
        submit_request(app, session, f"非法参数 {index}")
        closed = packet(app.transport.sent, -1, f"c{index}")
        assert (closed["error"], closed["path"], closed["not_executed"]) == ("Invalid", path, True), extra
    assert started == []


def test_timeout_closes_the_process(app):
    session = orders(app)
    app.transport.steps[:] = [run_python(code="while True: pass", timeout=1),
                              lambda body: final("超时。<!--claims:none-->")]
    began = time.monotonic()
    submit_request(app, session, "死循环")
    assert 0.9 <= time.monotonic() - began <= 20
    run = packet(app.transport.sent, 1, "c1")
    assert (run["status"], run["results"]) == ("timeout", [])
    assert "1 秒" in run["error"]["message"]
    receipt = read_execution(app.store, run["execution_id"])["receipt"]
    assert receipt["process_closed"] is True and not pid_alive(receipt["pid"]), "进程实际收口"


def test_cancel_closes_the_process_and_reports_real_state(app, monkeypatch):
    session = orders(app)
    captured = []
    original = analysis._execution
    monkeypatch.setattr(analysis, "_execution", lambda *a, **k: captured.append(original(*a, **k)) or captured[-1])
    view = read_version(app.store, session, "source:orders:v1")
    bound = [{"name": "orders", "ref": view.ref, "source_id": view.source_id, "sha256": view.sha256,
              "row_count": 6, "frame": view.frame}]
    outcome = {}
    worker = threading.Thread(target=lambda: outcome.update(packet=analysis.execute(
        app, {"session_id": session, "request_id": "req_cancel", "attempt_id": "att_cancel", "call_id": "c"},
        {"mode": "python", "inputs": ORDERS_INPUT, "code": "while True: pass"}, bound)))
    worker.start()
    while not captured:
        time.sleep(0.02)
    time.sleep(0.8)
    assert analysis.cancel_execution(captured[0]["execution_id"])["cancel_requested"] is True
    worker.join(20)
    packet = outcome["packet"]
    assert (packet["status"], packet["results"]) == ("cancelled", [])
    receipt = read_execution(app.store, packet["execution_id"])["receipt"]
    assert receipt["process_closed"] is True and not pid_alive(receipt["pid"])
    assert analysis.cancel_execution("exec_missing") == {"execution_id": "exec_missing", "cancel_requested": False,
                                                        "reason": "not_running"}


def test_member_failures_keep_independent_results(app):
    session = orders(app)
    code = ("orders = data('orders')\nemit_table('t', orders.head(2), title='前两行')\n"
            "emit_chart('bad', table='t', kind='line', x='nope', y='amount')\n"
            "emit_value('flag', True)\nemit_value('ratio', float('nan'))\nemit_table('t', orders)\n")
    app.transport.steps[:] = [run_python(code=code), lambda body: final("部分完成。<!--claims:new-->"),
                              lambda body: verdict("b1")]
    submit_request(app, session, "部分产物")
    run = packet(app.transport.sent, 1, "c1")
    assert run["status"] == "completed"
    assert [item["kind"] for item in run["results"]] == ["stdout", "table"]
    assert [item["name"] for item in run["failed"]] == ["bad", "flag", "ratio", "t"]
    assert "列不在表" in run["failed"][0]["message"] and "有限" in run["failed"][1]["message"] and "重复" in run["failed"][3]["message"]

    app.transport.steps[:] = [run_python(call_id="c2", code="emit_table('t', data('orders').head(2))\nimport os\n"),
                              lambda body: final("失败。<!--claims:none-->"), lambda body: verdict("b1")]
    submit_request(app, session, "代码报错")
    failed = last_packet(app.transport.sent, "c2")  # 已登记的表进入了模型视图，所以仍走一次审核
    assert (failed["status"], failed["error"]["type"]) == ("failed", "ImportError")
    assert [item["kind"] for item in failed["results"]] == ["stdout", "table"], "已完成且独立有效的表可保留"
    assert "受限环境" in failed["error"]["message"]
    app.transport.steps[:] = [run_python(call_id="c3", code="emit_table('x', data('other'))"),
                              lambda body: final("未绑定。<!--claims:none-->")]
    submit_request(app, session, "未绑定输入")
    assert "未绑定的输入" in last_packet(app.transport.sent, "c3")["error"]["message"]


def test_child_environment_carries_no_credentials_or_user_config():
    env = _python.environment(Path(tempfile.gettempdir()))
    assert not any("KEY" in name.upper() or "TOKEN" in name.upper() or "SECRET" in name.upper() for name in env)
    assert set(env) <= {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
                        "TEMP", "TMP", "PATH", "PYTHONDONTWRITEBYTECODE"}
    assert env["TEMP"] == env["TMP"] and "PATH" in env


def test_python_consumes_a_registered_table_result(app):
    session = orders(app)
    simple = "daily = data('orders').groupby('order_date').size().reset_index(name='order_count')\nemit_table('daily', daily)\n"

    def second(body):
        first = json.loads([m for m in body["messages"] if m.get("tool_call_id") == "c1"][-1]["content"])
        table = next(item for item in first["results"] if item["kind"] == "table")
        return run_python("c2", inputs=[{"name": "prev", "ref": table["ref"]}],
                          code="prev = data('prev')\nemit_table('doubled', prev.assign(order_count=prev['order_count'] * 2))\n")(body)

    app.transport.steps[:] = [run_python(code=simple), second, lambda body: final("翻倍。[[p2]]\n<!--claims:new-->"),
                              lambda body: verdict("b1")]
    submit_request(app, session, "先计数再翻倍")
    first, second_run = packet(app.transport.sent, 1, "c1"), packet(app.transport.sent, 2, "c2")
    daily_ref = next(item for item in first["results"] if item["kind"] == "table")["ref"]
    doubled = read_result(app.store, second_run["results"][1]["ref"])
    assert doubled["parents"] == [daily_ref] and doubled["depends"] == [], "再加工只直接依赖父结果"
    assert second_run["results"][1]["preview"][0] == ["2026-01-05", 4]
    execution = read_execution(app.store, second_run["execution_id"])
    assert execution["inputs"] == [{"name": "prev", "ref": daily_ref, "result_id": daily_ref, "row_count": 4}]
    revoke_source(app, session, "source:orders:v1")
    assert read_ref(app.store, session, doubled["result_id"])["status"] == "revoked", "血缘链上源版撤权后再加工产物一并收回"


def test_deadline_during_model_call_prevents_tool_execution(app, monkeypatch):
    session = orders(app)
    offset = [0.0]
    monkeypatch.setattr(_loop, "time", lambda: time.monotonic() + offset[0])

    def late_tool_call(body):
        offset[0] += 1000  # 模型回包到达时整轮时限已过
        return run_python(code="print(1)")(body)

    app.transport.steps[:] = [late_tool_call, lambda body: final("不应发出")]
    result = submit_request(app, session, "过期预算")
    assert (result["state"], result["stop_reason"], result["executions"]) == ("stopped", "budget_exhausted", 0)
    closed = next(row["message"] for row in reversed(read_history(app.store, session))
                  if row["message"]["role"] == "tool")
    assert json.loads(closed["content"])["not_executed"]
    assert len(app.transport.sent) == 1, "停止生效后没有新增派发"
