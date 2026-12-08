"""本机验收服务：脚本传输驱动的真实 Web 服务，或带请求记录的真实模型服务。

用法：
  uv run python scripts/replay_serve.py serve --root <空目录> --port <端口> [--link <文件>] [--live]
  uv run python scripts/replay_serve.py receipt --root <目录> --session <会话> --out <收据路径>

serve 用 ``root`` 下的数据目录与配置目录启动真实服务。默认回放：模型回包按会话状态确定（连接测试、审核、
新问题、工具回包之后），脚本没有覆盖的派发直接报错，不伪造成功。``--live`` 改用真实模型，配置只来自设置页。
两种模式都把每次实际请求的请求体写入 ``dispatches.jsonl``；不写请求头和凭据。
``--link`` 指向的文件存在期间，页面到服务的连接不通，用于观察断线后的页面状态；删除后恢复。
receipt 从同一数据目录读回设置状态（不含 Key）、各请求的正式身份、固定的配置版本、实际派发、产物与文件，写出收据。
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import socket
import sys
import threading
import time
from hashlib import sha256
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))  # 同目录的 freeze_record：候选摘要在各脚本间同一来源

from data_kratos.app import create_app  # noqa: E402
from data_kratos.llm.api import HttpTransport  # noqa: E402
from data_kratos.llm._replay import ScriptedTransport, sse  # noqa: E402
from data_kratos.llm._wire import TransportError  # noqa: E402
from data_kratos.publication.api import REVIEW_SYSTEM  # noqa: E402
from data_kratos.runtime.api import get_settings_status, read_request_state  # noqa: E402
from freeze_record import work_version  # noqa: E402

TEST_TEXT = "连接测试，请只回复 OK"
ORDERS = "source:orders:v1"
SLOW_SECONDS = 4  # 问题里带“不着急”：每次分析派发前等待，留出断线观察窗口
HOLD_SECONDS = 30  # 问题里带“先别急”：首次派发前等待，留出取消操作窗口

DAILY = """
orders = data('orders')
daily = orders.groupby('order_date').size().reset_index(name='order_count').sort_values('order_date')
emit_table('daily', daily, scope='6 笔订单，按日期计行')
emit_chart('daily_chart', table='daily', kind='line', x='order_date', y='order_count', title='每日订单笔数')
days = dict(zip(daily['order_date'], daily['order_count']))
emit_value('diff', int(days['2026-01-07'] - days['2026-01-06']), unit='笔', label='1 月 7 日比 1 月 6 日多', parents=['daily'])
"""
NET = """
orders = data('orders')
row = orders[orders['order_id'] == 'o5']
emit_value('net', float(row['amount'].iloc[0]), unit='元', label='订单 o5 的净额', scope='1 月 7 日的订单 o5')
"""
ASK = {"subjects": [ORDERS], "questions": [{
    "id": "which", "question": "1 月 7 日有两笔订单（o4 金额缺失、o5 金额 30），净额按哪一笔算？",
    "impact": "按 o5 算净额为 30 元；缺失金额的那笔没有可算的净额",
    "options": [{"id": "o5", "label": "订单 o5（30 元）"}, {"id": "o4", "label": "订单 o4（金额缺失）"}]}]}


def question_of(content: str) -> str:
    """当前消息里的原问：其后是宿主随当前消息给出的来源与答复概况。"""
    return content.split("\n\n[当前可读取的来源]")[0].split("\n\n[可按身份读回的正式答复]")[0]


def route(request: dict) -> list[str]:
    """按实际请求体决定回包；形状与脚本预期不符时报错，这次派发按失败收口。"""
    messages = request["messages"]
    if messages[0]["content"] == REVIEW_SYSTEM:
        return _review(messages[-1]["content"])
    if not request.get("tools"):
        return _connection_test(request)
    return _analysis(messages)


def _review(content: str) -> list[str]:
    basis = json.loads(content)
    body = {"verdicts": [{"id": block["id"], "action": "keep", "reason": "回放裁决", "text": ""}
                         for block in basis["candidate"]], "missing": []}
    return sse(text=json.dumps(body, ensure_ascii=False))


def _connection_test(request: dict) -> list[str]:
    if request["messages"] != [{"role": "user", "content": TEST_TEXT}]:
        raise TransportError("unexpected_request", "连接测试只应携带固定测试文本")
    return sse(text="OK")


def _analysis(messages: list[dict]) -> list[str]:
    last = messages[-1]
    if last["role"] == "user" and last["content"].startswith("[系统提示] "):
        return _analysis(messages[:-1])  # 收尾提示不改路由
    if last["role"] == "user":
        question = question_of(last["content"])
        if question.startswith("[确认答复]"):
            return _run(NET)
        wait = HOLD_SECONDS if "先别急" in question else _wait(messages)
        if "按天" in question:
            return _slow(_run(DAILY), wait)
        if "净额" in question:
            return _tool("c_ask", "ask_user", **ASK)
        if "再给我一次" in question:
            latest = re.findall(r"- (answer:ans_\w+)", last["content"])[0]  # 概况最新在前：读回最近一份正式答复
            return _tool("c_read", "inspect", kind="answer", ref=latest)
        if "四分位距" in question:
            return sse(text="四分位距（IQR）是第三四分位数与第一四分位数之差，衡量中间一半数据的离散程度，"
                            "对极端值不敏感。\n\n<!--claims:none-->")
        raise TransportError("unexpected_request", f"回放脚本没有覆盖这个问题：{question[:40]}")
    if last["role"] != "tool":
        raise TransportError("unexpected_request", f"回放脚本没有覆盖这条消息：{last['role']}")
    call = next(item for message in reversed(messages) if message.get("tool_calls")
                for item in message["tool_calls"] if item["id"] == last["tool_call_id"])
    packet = json.loads(last["content"])
    if "error" in packet:
        raise TransportError("tool_failed", f"工具回包是错误：{packet}")
    cites = [item["product_ref"] for item in packet.get("results", []) if item.get("product_ref")]
    if call["function"]["name"] == "run_analysis":
        values = [f"{item['label']}：{item['value']} {item.get('unit') or ''}".strip()
                  for item in packet["results"] if item.get("kind") == "value"]
        text = "\n\n".join([f"按实际执行并登记的结果作答。{' '.join(f'[[{cite}]]' for cite in cites)}", *values])
        return _slow(sse(text=text + "\n\n<!--claims:new-->"), _wait(messages))
    if call["function"]["name"] == "inspect":
        cites = list(packet["citations"])
        return sse(text=f"上一答复的产物按原身份再给你一次：{' '.join(f'[[{cite}]]' for cite in cites)}"
                        "\n\n没有重新计算。<!--claims:none-->")
    raise TransportError("unexpected_request", f"回放脚本没有覆盖这个工具之后的成文：{call['function']['name']}")


def _wait(messages: list[dict]) -> float:
    """含“不着急”的问题：这次请求的每次分析派发前等待，留出断线观察窗口。"""
    for message in reversed(messages):
        if message["role"] == "user" and not message["content"].startswith("[系统提示] "):
            return SLOW_SECONDS if "不着急" in message["content"] else 0.0
    return 0.0


def _run(code: str) -> list[str]:
    return _tool("c_run", "run_analysis", mode="python", inputs=[{"name": "orders", "ref": ORDERS}], code=code)


def _tool(call_id: str, name: str, **arguments) -> list[str]:
    return sse(calls=[(call_id, name, json.dumps(arguments, ensure_ascii=False))], finish="tool_calls")


def _slow(lines: list[str], seconds: float) -> list[str]:
    time.sleep(seconds)
    return lines


def _record(log: Path, url: str, request: dict, headers: dict, cancelled) -> None:
    """记下一次实际请求：地址、请求体、是否带了凭据与中止信号。凭据本身不落盘。"""
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"at": time.time(), "url": url, "body": request,
                                 "authorization_present": "Authorization" in headers,
                                 "cancel_signal": cancelled is not None}, ensure_ascii=False) + "\n")


class Routed(ScriptedTransport):
    """沿用脚本传输的记录与送达，只把回包换成按会话状态确定的那一条。"""

    def __init__(self, log: Path):
        super().__init__([])
        self.log = log

    def send(self, url, body, headers, cancelled=None, *, first_write=None):
        request = json.loads(body)

        def record(write):
            (first_write or _write)(write)
            self.steps.append(route)
            _record(self.log, url, request, headers, cancelled)

        return super().send(url, body, headers, cancelled, first_write=record)


class Logged(HttpTransport):
    """真实模型传输：请求照常发出，只把请求体记入日志。"""

    def __init__(self, log: Path):
        super().__init__()
        self.log = log

    def send(self, url, body, headers, cancelled=None, *, first_write=None):
        def record(write):
            started = False

            def start():
                nonlocal started
                started = True
                write()

            try:
                (first_write or _write)(start)
            finally:
                if started:
                    _record(self.log, url, json.loads(body), headers, cancelled)

        return super().send(url, body, headers, cancelled, first_write=record)


def _write(write):
    write()


def serve(root: Path, port: int, link: Path | None, live: bool = False) -> int:
    from data_kratos.clients._access import BrowserAccess
    from data_kratos.clients.web import Web

    log = root / "dispatches.jsonl"
    app = create_app(root / "data", root / "config", transport=Logged(log) if live else Routed(log))
    server, back = Web(app).listen(0 if link is not None else port)  # 有前置代理时服务另听一个端口
    if link is not None:
        server.access = BrowserAccess(f"127.0.0.1:{port}")  # 回放以固定回环代理为浏览器同源入口
        threading.Thread(target=_proxy, args=(port, back, link), daemon=True).start()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"{'真实模型' if live else '回放'}服务已启动：{server.entry_url()}（数据目录 {root / 'data'}）", flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
    return 0


def _proxy(front: int, back: int, link: Path) -> None:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", front))
    listener.listen(128)
    while True:
        connection, _ = listener.accept()
        threading.Thread(target=_relay, args=(connection, back, link), daemon=True).start()


def _relay(connection, back: int, link: Path) -> None:
    if link.exists():  # 断线期间：连接当即关闭，等同服务不可达
        connection.close()
        return
    try:
        upstream = socket.create_connection(("127.0.0.1", back), timeout=10)
    except OSError:
        connection.close()
        return
    pair = (connection, upstream)
    for source, target in ((connection, upstream), (upstream, connection)):
        threading.Thread(target=_pump, args=(source, target, link, pair), daemon=True).start()


def _pump(source, target, link: Path, pair) -> None:
    try:
        while not link.exists():  # 断线期间：在途连接也一并切断
            data = source.recv(65536)
            if not data:
                break
            target.sendall(data)
    except OSError:
        pass
    finally:
        for sock in pair:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            sock.close()


def _masked(version: str) -> str:
    """凭据版本是由 Key 派生的指纹：收据只留前四位，够核对同一请求沿用的是同一版本。"""
    return version[:9] + "…" if version.startswith("cred-") else version


def receipt(root: Path, session_id: str, out: Path) -> dict:
    """从持久记录读回冒烟结果：设置、来源、每个请求的身份与实际派发、产物与文件。数据均为合成订单。"""
    from data_kratos.read.api import read_answer, request_answer, result_file, result_view, session_sources
    from data_kratos.storage.api import list_model_calls, list_requests, read_card, read_events

    app = create_app(root / "data", root / "config")
    dispatches = [json.loads(line) for line in (root / "dispatches.jsonl").read_text(encoding="utf-8").splitlines()]
    tests = [item["body"] for item in dispatches if not item["body"].get("tools")
             and item["body"]["messages"][0]["content"] != REVIEW_SYSTEM]
    report = {"purpose": "实际页面在回放传输下的冒烟收据（合成订单，无真实模型调用）",
              "settings": {**get_settings_status(app),
                           "credential_version": _masked(get_settings_status(app).get("credential_version") or "")}, "sources": session_sources(app, session_id),
              "connection_tests": {"count": len(tests), "fixed_text_only": all(
                  test["messages"] == [{"role": "user", "content": TEST_TEXT}] for test in tests)},
              "dispatches": [{"model": item["body"].get("model"), "max_tokens": item["body"].get("max_tokens"),
                              "reasoning_effort": item["body"].get("reasoning_effort"),
                              "tools": len(item["body"].get("tools") or []),
                              "roles": [message["role"] for message in item["body"]["messages"]],
                              "first_user": next((message["content"][:60] for message in item["body"]["messages"]
                                                  if message["role"] == "user"), "")}
                             for item in dispatches],
              "requests": []}
    for request in list_requests(app.store, session_id):
        state = read_request_state(app, request["request_id"])
        attempt, answer = state["attempt"], request_answer(app, session_id, request["request_id"])
        calls = list_model_calls(app.store, session_id, request_id=request["request_id"])
        events = [event for event in read_events(app.store, session_id) if event["attempt_id"] == attempt["attempt_id"]]
        pinned = attempt["facts"].get("config") or {}
        asked = next((event["payload"].get("card_id") for event in events if event["kind"] == "confirmation_required"), None)
        card = read_card(app.store, asked) if asked else None  # 卡上留着用户的答复原话；提交后尝试事实里不再带它
        item = {"question": request["question"], "request_id": request["request_id"],
                "attempt_id": attempt["attempt_id"], "attempt_number": state["run"]["number"],
                "state": attempt["state"], "stop_reason": attempt["stop_reason"],
                "answer_id": attempt["facts"].get("answer_id"), "delivery": answer and answer["delivery"],
                "review": (attempt["facts"].get("review") or {}).get("state"),
                "executions": attempt["facts"]["executions"],
                "calls": {purpose: sum(1 for call in calls if call["purpose"] == purpose)
                          for purpose in ("analysis", "review")},
                "review_basis": review_basis(app, calls),
                "stages": [event["payload"].get("stage") for event in events if event["kind"] == "progress"],
                "card": {key: card[key] for key in ("card_id", "state", "questions", "frozen", "reply", "answered_at")}
                if card else None,
                "config": {key: pinned.get(key) for key in ("source", "provider", "model", "config_version")}
                | {"credential_version": _masked(pinned.get("credential_version") or "")},
                "call_versions": sorted({f"{call['config_version']} / {_masked(call['credential_version'])}"
                                         for call in calls}),
                "products": []}
        if answer:
            item.update(body=answer["body"], citations=answer["citations"], status=answer["status"])
            for view in answer["product_views"]:
                entry = {"ref": view["ref"], "kind": view["kind"], "meta": {key: value for key, value in view["meta"].items()
                                                                           if key != "preview"}}
                if view["kind"] == "table":
                    table = result_view(app, session_id, view["ref"], 0, None)
                    data = result_file(app, session_id, view["ref"], "csv")["data"]
                    entry.update(rows=table["rows"], csv=list(csv.reader(io.StringIO(data.decode("utf-8-sig")))),
                                 csv_sha256=sha256(data).hexdigest(), csv_bytes=len(data))
                if view["kind"] == "chart":
                    html = result_file(app, session_id, view["ref"], "html")["data"].decode("utf-8")
                    entry.update(data_ref=view["meta"].get("data_ref"), points=_points(html))
                item["products"].append(entry)
        report["requests"].append(item)
    report["answers_read_back"] = {item["answer_id"]: read_answer(app, session_id, item["answer_id"]) == request_answer(
        app, session_id, item["request_id"]) for item in report["requests"] if item["answer_id"]}
    report["model_calls"] = [  # 每次实际派发的模型回复、它携带的工具回包、本地计量、Provider 用量与沿用的配置版本
        {**_call_record(app, call),
         "capacity": {"input_tokens": call["capacity"]["input_tokens"], "input_bytes": call["capacity"].get("input_bytes")}}
        for call in list_model_calls(app.store, session_id)]
    report["work_version"] = work_version()  # 收据关联的工作版本：与冻结记录的逐文件摘要同一来源
    text = json.dumps(report, ensure_ascii=False, indent=2, default=str)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text + "\n", encoding="utf-8")
    print(json.dumps({"requests": [{key: item[key] for key in ("question", "state", "answer_id", "calls", "review")}
                                   for item in report["requests"]],
                      "connection_tests": report["connection_tests"], "receipt": str(out)},
                     ensure_ascii=False, indent=2, default=str))
    return report


def _call_record(app, call: dict) -> dict:
    """一次实际派发的记录：模型回复原文（含工具调用与参数）、该次请求携带的工具回包、用量与配置版本。"""
    from data_kratos.storage.api import get_artifact

    messages = json.loads(get_artifact(app.store, call["request_sha"]))["messages"]
    return {"purpose": call["purpose"], "termination": call["termination"], "step": call["step"],
            "attempt_id": call["attempt_id"], "request_id": call["request_id"],
            "reply": call["reply"], "tool_packets": [
                {"tool_call_id": message.get("tool_call_id"), "packet": json.loads(message["content"])}
                for message in messages if message.get("role") == "tool"],
            "usage": call.get("usage"), "config_version": call["config_version"],
            "credential_version": _masked(call["credential_version"])}


def review_basis(app, calls: list) -> str | None:
    """这条请求实际发给审核的依据原文（请求体最后一条消息）；没有审核派发时为 None。"""
    from data_kratos.storage.api import get_artifact

    review = next((call for call in calls if call["purpose"] == "review"), None)
    if review is None:
        return None
    messages = json.loads(get_artifact(app.store, review["request_sha"]))["messages"]
    return messages[-1]["content"]


def _points(html: str):
    data = html.split("Plotly.newPlot", 1)[1]
    xs, ys = (re.search(rf'"{axis}":\s*(\[[^\]]*\])', data) for axis in ("x", "y"))
    return [json.loads(xs.group(1)), json.loads(ys.group(1))] if xs and ys else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="replay_serve", description="本机验收服务（回放或真实模型）与冒烟收据")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("serve", help="启动真实 Web 服务")
    run.add_argument("--root", type=Path, required=True, help="数据目录与配置目录所在的空目录")
    run.add_argument("--port", type=int, default=8765, help="页面访问的端口")
    run.add_argument("--link", type=Path, default=None, help="此文件存在期间页面到服务的连接不通")
    run.add_argument("--live", action="store_true", help="用真实模型（配置只来自设置页），默认按脚本回放")
    collect = commands.add_parser("receipt", help="从持久记录写出冒烟收据")
    collect.add_argument("--root", type=Path, required=True)
    collect.add_argument("--session", required=True)
    collect.add_argument("--out", type=Path, required=True)
    options = parser.parse_args(argv)
    if options.command == "serve":
        return serve(options.root, options.port, options.link, options.live)
    return receipt(options.root, options.session, options.out)


if __name__ == "__main__":
    sys.exit(main())
