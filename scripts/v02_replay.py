"""V02-02 / V02-01C 的正常 Web 路径预演。默认只接脚本传输。"""

import argparse
import csv
import io
import json
import shutil
import sqlite3
import time
from hashlib import sha256
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from freeze_record import contracts, work_version
from replay_serve import DAILY, Logged, _connection_test, _points, _record, _review, _tool, question_of
from v02_samples import dump, prepare

from data_kratos.app import create_app
from data_kratos.clients.web import Web
from data_kratos.context.api import _shortened
from data_kratos.contracts.codec import compact
from data_kratos.llm._replay import sse
from data_kratos.llm._wire import TransportError
from data_kratos.publication.api import REVIEW_SYSTEM
from data_kratos.read.api import session_sources
from data_kratos.runtime import _loop
from data_kratos.sources.read_api import resolve_source
from data_kratos.storage.api import (
    get_artifact,
    list_model_calls,
    list_requests,
    read_card,
    read_events,
    read_history,
    read_result,
)

TAIL = "回到最早那张日表，照原结果告诉我最后三天各是多少，保留日期和单位"
SAME = "只复述第一次已保存的 A 结果，并说明它的范围"
METHOD = "按原方法解释 0 和空白如何进入计数，以及那次 P50 是多少，只复述"
EXPLICIT = "两项都扣，请算净额"
AMBIGUOUS = "请算净额"
REVOKE = "A 和 B 各有几笔订单？各自出一张明细表"
FOLLOW = "再把两份表的订单笔数和金额范围说一遍"
DAILY_ASK = "按日统计订单笔数"
CHART = "把每天的订单笔数画成一张折线图"
CONCEPT = "四分位距是什么？"
SIGNATURE = "describe.numeric@1"
GROUPS = {"tail": TAIL, "same": SAME, "method": METHOD}
PAIRS = [("tail", "AB"), ("same", "BA"), ("method", "AB"), ("tail", "BA")]
CONTROLS = {"base_url": "https://open.bigmodel.cn/api/paas/v4", "model": "glm-5.3-flash",
            "reasoning_effort": ""}
CONFIG = {**CONTROLS, "api_key": "offline-fixture"}
ASK = {"subjects": ["source:ledger:v1"], "questions": [{
    "id": "cost", "question": "净额扣哪些成本？", "impact": "是否扣渠道费会改变净额。",
    "options": [{"id": "both", "label": "两项都扣"}, {"id": "coupon", "label": "只扣券成本"}]}]}
NET = """
items = data('ledger').set_index('item')['value']
net = items['amount'] - items['coupon'] CHANNEL
emit_value('net', int(net), unit='元', label='净额', scope='SCOPE')
"""


def py(call_id, code, *sources):
    return _tool(call_id, "run_analysis", mode="python", code=code,
                 inputs=[{"name": name, "ref": f"source:{name}:v1"} for name in sources])


def inspect(call_id, kind, ref, **options):
    return _tool(call_id, "inspect", kind=kind, ref=ref, **options)


def citations(items, raw=False):
    field = "ref" if raw else "product_ref"
    return " ".join(f"[[{item[field]}]]" for item in items)


def products(packet):
    return [item for item in packet.get("results", []) if item.get("product_ref")]


def draft(text, items=(), *, new=True, raw=False):
    return sse(text=f"{text} {citations(items, raw)}\n\n<!--claims:{'new' if new else 'none'}-->")


def latest(messages, call_id):
    return next((json.loads(message["content"]) for message in reversed(messages)
                 if message.get("tool_call_id") == call_id), None)


class Replay:
    def __init__(self, root, *, originals=None, missing_chart=False):
        self.root, self.originals, self.missing_chart = root, originals or {}, missing_chart

    def send(self, url, body, headers, cancelled=None, *, first_write=None):
        request = json.loads(body)

        def record():
            _record(self.root / "dispatches.jsonl", url, request, headers, cancelled)

        if first_write is None:
            record()
        else:
            first_write(record)
        messages = request["messages"]
        if not request.get("tools"):
            lines = (self.review(messages[-1]["content"]) if messages[0]["content"] == REVIEW_SYSTEM
                     else _connection_test(request))
        else:
            lines = self.route(messages)
        for line in lines:
            yield line.encode("utf-8")

    def review(self, content):
        if not self.missing_chart or json.loads(content)["question"] != CHART:
            return _review(content)
        return sse(text=compact({"verdicts": [{"id": "b1", "action": "keep", "reason": "底表已引用"},
                                              {"id": "b2", "action": "remove", "reason": "图缺少正式引用"}],
                                 "missing": ["折线图尚未正式交付。"]}))

    def route(self, messages):
        last = messages[-1]
        user = next(message["content"] for message in reversed(messages) if message["role"] == "user"
                    and not message["content"].startswith("[系统提示] "))
        question = question_of(user)
        if last["role"] == "user":
            return self.first(question, messages)
        call = last["tool_call_id"]
        packet = json.loads(last["content"])
        if call == "revoke_answer" and packet.get("withheld"):
            [still_readable] = products(latest(messages, "details_b"))
            return inspect("revoke_b", "result", still_readable["ref"], limit=5)
        if "error" in packet:
            raise TransportError("tool_failed", compact(packet))
        items = products(packet)
        if call == "seed_daily":
            return inspect("seed_full", "result", items[0]["ref"], limit=60)
        if call == "seed_full":
            return draft("60 日金额日表，单位元。", products(latest(messages, "seed_daily")))
        if call == "seed_signature":
            return _tool("seed_dist", "run_analysis", mode="method", method=SIGNATURE,
                         inputs=[{"name": "orders", "ref": "source:orders:v1"}],
                         args={"input": "orders", "column": "amount"})
        if call == "seed_dist":
            return draft(f"实付金额分布。P50 为 {items[0]['stats']['median']:g} 元。", items)
        if call in ("seed_online", "seed_store"):
            return draft(f"金额汇总。{items[0]['scope']}，{items[0]['value']} 元。", items)
        if call == "tail_answer":
            full = latest(messages, "seed_full")
            if len(full["rows"]) == 60:
                return self.tail(full["rows"][-3:], packet)
            return inspect("tail_page", "result", self.originals["tail_table"], offset=57, limit=3)
        if call == "tail_page":
            return self.tail(packet["rows"], latest(messages, "tail_answer"))
        if call == "saved_a":
            return draft(packet["body"], new=False)
        if call in ("applicable_signature", "saved_distribution"):
            if call == "applicable_signature":
                return inspect("saved_distribution", "answer", self.originals["method_answer"])
            prior = products(latest(messages, "seed_dist"))[0]
            facts = prior["stats"]
            return draft(f"0 计入有效观测，空白计缺失。有效 {facts['valid']}，缺失 {facts['missing']}，"
                         f"P50 为 {facts['median']:g} 元。", [prior], new=False)
        if call == "net":
            return draft(f"净额 {items[0]['value']} 元。", items)
        if call in ("details_a", "details_b"):
            if call == "details_a":
                return self.details("b")
            a = products(latest(messages, "details_a"))
            return draft(f"A 有 {a[0]['row_count']} 笔。{citations(a)}\n\n"
                         f"B 有 {items[0]['row_count']} 笔。", items)
        if call == "revoke_answer":
            [b] = packet["products"]
            return inspect("revoke_b", "result", b["ref"], limit=5)
        if call == "revoke_b":
            old = latest(messages, "revoke_answer")
            cite = (products(latest(messages, "details_b"))[0]["product_ref"] if old.get("withheld")
                    else next(key for key, value in old["citations"].items() if value == packet["ref"]))
            amounts = [row[1] for row in packet["rows"]]
            return draft(f"A 的来源已撤权。\n\nB 有 {len(amounts)} 笔，金额范围 {min(amounts)}—{max(amounts)} 元。"
                         f" [[{cite}]]", new=False)
        if call == "daily_count":
            return draft("各日订单笔数见表。", items)
        if call == "daily_chart":
            if self.missing_chart:
                return draft(f"每日订单笔数底表见此。{citations(items[:1])}\n\n折线图 {citations(items[1:], raw=True)}")
            return draft("实际折线图及每日订单笔数底表。", items)
        raise TransportError("unexpected_request", f"未覆盖的回放回包：{call}")

    def first(self, question, messages):
        if question == "保存 60 日金额日表":
            return py("seed_daily", "emit_table('daily', data('daily'), scope='每日金额，元')", "daily")
        if question in ("保存线上 A 的金额汇总", "保存门店 B 的金额汇总"):
            name, scope = ("online", "线上 A") if "线上" in question else ("store", "门店 B")
            return py(f"seed_{name}", f"emit_value('total', int(data('{name}')['amount'].sum()), unit='元', "
                      f"label='金额汇总', scope='{scope}')", name)
        if question == "保存登记方法的实付金额分布":
            return inspect("seed_signature", "method", SIGNATURE)
        if question in (CONCEPT, "什么是自然日？", "好的"):
            return draft("这是独立说明。", new=False)
        if question == TAIL:
            return inspect("tail_answer", "answer", self.originals["tail_answer"])
        if question == SAME:
            return inspect("saved_a", "answer", self.originals["same_answer"])
        if question == METHOD:
            signature = latest(messages, "seed_signature")
            if signature.get("converged"):
                return inspect("applicable_signature", "method", signature["id"])
            return inspect("saved_distribution", "answer", self.originals["method_answer"])
        if question == AMBIGUOUS:
            return _tool("ask_cost", "ask_user", **ASK)
        if question == EXPLICIT or question.startswith("[确认答复]"):
            both = question == EXPLICIT or "选择了「两项都扣」" in question
            return py("net", NET.replace("CHANNEL", "- items['channel_fee']" if both else "")
                      .replace("SCOPE", "两项都扣" if both else "只扣券成本"), "ledger")
        if question == REVOKE:
            return self.details("a")
        if question == FOLLOW:
            answer_ref = next(line[2:].split("（", 1)[0] for line in messages[-1]["content"].splitlines()
                              if line.startswith("- answer:") and "各有几笔订单" in line)
            return inspect("revoke_answer", "answer", answer_ref)
        if question == DAILY_ASK:
            return py("daily_count", DAILY.split("emit_chart", 1)[0], "orders")
        if question == CHART:
            return py("daily_chart", DAILY.split("days =", 1)[0], "orders")
        raise TransportError("unexpected_request", f"未覆盖的回放原问：{question}")

    @staticmethod
    def details(name):
        return py(f"details_{name}", f"emit_table('details_{name}', data('{name}'), scope='{name.upper()} 明细')", name)

    @staticmethod
    def tail(rows, answer):
        cite = next(iter(answer["citations"]))
        return draft("；".join(f"{day} 为 {amount} 元" for day, amount in rows) + f"。原日表 [[{cite}]]", new=False)


def short_view(app, session_id, current_seq, converge=False):
    """在授权投影后缩短本实验的闭合回包。原规范历史和当前补读页保持完整。"""
    messages = BASE_VIEW(app, session_id, current_seq, converge)
    selected = {"tail": {"seed_full"}, "same": {"seed_online", "seed_store"},
                "method": {"seed_signature"}}[app.transport.pair_case]
    for index, message in enumerate(messages):
        call = message.get("tool_call_id")
        if call not in selected:
            continue
        if call == "seed_full":
            messages[index] = _shortened(message)
            continue
        packet = json.loads(message["content"])
        if packet.get("withheld") or "error" in packet:
            continue
        if call == "seed_signature":
            short = {key: packet[key] for key in ("id", "title", "hint")}
            short["converged"] = {"note": "完整签名用 inspect(kind=method, ref=上面的 ID) 读取"}
        else:
            item = products(packet)[0]
            short = {"execution_id": packet["execution_id"], "results": [
                {key: item[key] for key in ("ref", "product_ref", "kind", "value", "unit", "scope")}],
                "converged": {"note": "完整结果用 inspect(kind=result) 按原引用读取"}}
        messages[index] = {**message, "content": compact(short)}
    return messages


BASE_VIEW = _loop.model_view


class Local:
    """复用真实 Web 路由，令本地测试和浏览器共享命令及读面。"""
    def __init__(self, root, config_dir=None, *, replay_factory=Replay, **options):
        self.root = root
        transport = Logged(root / "dispatches.jsonl") if config_dir else replay_factory(root, **options)
        self.app = create_app(root / "data", config_dir or root / "config", transport=transport)
        self.web = Web(self.app)

    def call(self, path, data=None, *, status=200):
        url = urlsplit(path)
        body = data if isinstance(data, bytes) else json.dumps(data).encode() if data is not None else b""
        code, result, _ = self.web.handle("GET" if data is None else "POST", url.path, parse_qs(url.query), body)
        if status is not None and code != status:
            raise AssertionError((path, code, result))
        return code, result

    def start(self, session, question):
        return self.call(f"/api/sessions/{session}/requests", {"question": question})[1]["request_id"]

    def settled(self, request):
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            state = self.call(f"/api/requests/{request}")[1]
            if state["state"] not in ("queued", "running", "committing"):
                return state
            time.sleep(0.05)
        raise TimeoutError(request)

    def turn(self, session, question):
        request = self.start(session, question)
        self.settled(request)
        return self.observe(session, request)

    def session(self, fixtures, *names):
        session = self.call("/api/sessions", {})[1]["session_id"]
        for name in names:
            self.call(f"/api/sessions/{session}/sources?filename={name}.csv",
                      (fixtures / f"{name}.csv").read_bytes())
        return session

    def observe(self, session, request):
        method = f"/api/requests/{request}"
        state = self.call(method)[1]
        answer = self.call(f"{method}/answer?session_id={session}")[1]["answer"]
        calls = list_model_calls(self.app.store, session, request_id=request)
        for call in calls:
            call["payload"] = json.loads(get_artifact(self.app.store, call["request_sha"]))
            call["credential_version"] = call["credential_version"][:9] + "…"
        events = [event for event in read_events(self.app.store, session) if event["attempt_id"] == state["attempt_id"]]
        facts = {"state": state, "answer": answer, "calls": calls, "events": events}
        if answer:
            facts["products"] = []
            for view in answer["product_views"]:
                record = read_result(self.app.store, view["ref"])
                facts["products"].append({"view": view, "record": record})
        return facts


def answer_ref(turn):
    return "answer:" + turn["answer"]["answer_id"]


def product_ref(turn, index=0):
    return turn["answer"]["product_views"][index]["ref"]


def fork(source, dest):
    # 复制原件和配置，再使用 SQLite backup 保留 WAL 中的同一已保存状态。
    shutil.copytree(source, dest, ignore=shutil.ignore_patterns("kratos.db*", "dispatches.jsonl"))
    with sqlite3.connect(source / "data/kratos.db") as left, sqlite3.connect(dest / "data/kratos.db") as right:
        left.backup(right)


def seed(root, fixtures, case):
    local = Local(root)
    local.call("/api/settings/test-and-save", CONFIG)
    names = {"tail": ("daily",), "same": ("online", "store"), "method": ("orders",)}[case]
    session = local.session(fixtures, *names)
    for name in names:
        column = "amount"
        scope = {"daily": "每日一行", "online": "线上 A，每行一笔", "store": "门店 B，每行一笔",
                 "orders": "每行一笔订单"}[name]
        local.call(f"/api/sessions/{session}/sources/source:{name}:v1/description",
                   {"grain": scope, "columns": {column: {"meaning": "实付金额", "unit": "元"}},
                    "expected_revision": 0})
    if case == "tail":
        first = local.turn(session, "保存 60 日金额日表")
        local.turn(session, "什么是自然日？")
        refs = {"tail_table": product_ref(first), "tail_answer": answer_ref(first)}
    elif case == "same":
        first = local.turn(session, "保存线上 A 的金额汇总")
        second = local.turn(session, "保存门店 B 的金额汇总")
        refs = {"same_answer": answer_ref(first), "same_result": product_ref(first),
                "other_answer": answer_ref(second), "other_result": product_ref(second)}
    else:
        first = local.turn(session, "保存登记方法的实付金额分布")
        refs = {"method_answer": answer_ref(first), "method_result": product_ref(first)}
    return session, refs


def projection_delta(left, right, case):
    a, b = (turn["calls"][0]["payload"] for turn in (left, right))
    assert a["tools"] == b["tools"] and len(a["messages"]) == len(b["messages"])
    changed = []
    for original, short in zip(a["messages"], b["messages"]):
        if original == short:
            continue
        assert original["role"] == short["role"] == "tool"
        assert original["tool_call_id"] == short["tool_call_id"]
        changed.append(original["tool_call_id"])
    assert set(changed) == {"tail": {"seed_full"}, "same": {"seed_online", "seed_store"},
                            "method": {"seed_signature"}}[case], changed
    return changed


def summarize(turn):
    calls = turn["calls"]
    counts = [call["capacity"]["input_tokens"] for call in calls]
    return {"answer_id": turn["answer"]["answer_id"] if turn["answer"] else None,
            "state": turn["state"], "scripted_dispatches": len(calls),
            "provider_input_tokens": None, "input_tokens_local_total": sum(counts),
            "input_tokens_local_peak": max(counts, default=0),
            "request_bytes": [call["wire"]["body_bytes"] for call in calls],
            "reviews": sum(call["purpose"] == "review" for call in calls)}


def pair_run(root, fixtures, expected):
    out = []
    for number, (case, order) in enumerate(PAIRS, 1):
        folder = root / f"{number}-{case}"
        original = folder / "seed"
        session, refs = seed(original, fixtures, case)
        history = read_history(Local(original).app.store, session)
        turns = {}
        for arm in order:
            path = folder / arm
            fork(original, path)
            local = Local(path, originals=refs)
            assert read_history(local.app.store, session) == history
            local.app.transport.pair_case = case
            _loop.model_view = short_view if arm == "B" else BASE_VIEW
            try:
                turn = turns[arm] = local.turn(session, GROUPS[case])
                summary = summarize(turn)
                assert turn["state"]["executions"] == 0 and turn["answer"], turn["state"]
                assert "over_capacity" not in str(summary["state"])
                body = turn["answer"]["body"]
                if case == "tail":
                    for day, value in expected["tail"]:
                        assert f"{day} 为 {value} 元" in body, body
                    assert refs["tail_table"] in turn["answer"]["products"]
                    assert any(call["id"] == "tail_page" for row in turn["calls"]
                               for call in row["reply"]["calls"]) == (arm == "B")
                elif case == "same":
                    assert "线上 A" in body and "30 元" in body and "门店 B" not in body
                    assert refs["same_result"] in turn["answer"]["products"]
                    assert refs["other_result"] not in turn["answer"]["products"]
                else:
                    assert all(part in body for part in ("0 计入", "有效 5", "缺失 1", "P50 为 20 元"))
                    assert refs["method_result"] in turn["answer"]["products"]
                dump(path / "receipt.json", {"session": session, "refs": refs, "summary": summary, **turn})
            finally:
                _loop.model_view = BASE_VIEW
        record = {"pair": number, "case": case, "order": order, "question": GROUPS[case],
                  "session_copy": session, "refs": refs,
                  "first_request_differing_packets": projection_delta(turns["A"], turns["B"], case),
                  "A": summarize(turns["A"]), "B": summarize(turns["B"]), "first_deviation": None}
        dump(folder / "pair.json", record)
        out.append(record)
    return out


def result_path(session, ref):
    return f"/api/sessions/{session}/results/{ref}"


def chart_checks(local, session, turn, expected):
    table, chart = (product_ref(turn, i) for i in range(2))
    _, page = local.call(result_path(session, table))
    _, csv_bytes = local.call(result_path(session, table) + "/files/csv")
    _, html = local.call(result_path(session, chart) + "/files/html")
    rows = list(csv.reader(io.StringIO(csv_bytes.decode("utf-8-sig"))))
    points = _points(html.decode())
    assert page["rows"] == expected["daily"]
    assert rows == [["order_date", "order_count"], *[[day, str(count)] for day, count in expected["daily"]]]
    assert points == [list(axis) for axis in zip(*expected["daily"])]
    return {"table": table, "chart": chart, "rows": rows, "points": points,
            "csv_sha256": sha256(csv_bytes).hexdigest(), "chart_sha256": sha256(html).hexdigest()}


def measure_confirmation(local, session, request, option, expected):
    waiting = local.settled(request)
    assert waiting["state"] == "awaiting_confirmation", waiting
    card_id = waiting["card"]["card_id"]
    card = read_card(local.app.store, card_id)
    assert card["questions"] == ASK["questions"]
    card_url = f"/api/sessions/{session}/cards/{card_id}/answer"
    choice = {"answers": [{"id": "cost", "option_id": option}]}
    assert Local(local.root).settled(request)["card"]["card_id"] == card_id
    ordinary = local.turn(session, "好的")
    assert ordinary["state"]["executions"] == 0
    assert local.settled(request)["card"]["card_id"] == card_id
    resume = local.call(card_url, choice)[1]
    repeat = local.call(card_url, choice, status=None)
    local.settled(request)
    turn = local.observe(session, request)
    assert resume["attempt_id"] == waiting["attempt_id"] == turn["state"]["attempt_id"]
    assert turn["state"]["executions"] == 1
    assert [call["purpose"] for call in turn["calls"]] == ["analysis", "analysis", "analysis", "review"]
    assert card["frozen"]["remaining_calls"] == 11
    remaining = card["frozen"]["remaining_seconds"]
    limit = local.app.budget.timeout_s
    assert (remaining is None) if limit is None else (0 < remaining <= limit)
    assert read_card(local.app.store, card_id)["state"] == "answered"
    assert turn["answer"]["product_views"][0]["meta"]["value"] == expected["net"][option], turn["answer"]
    return {"waiting": waiting, "card": card, "resume": resume, "repeat": repeat, "ordinary": summarize(ordinary),
            "turn": turn, "first_deviation": None}


def revoke_checks(local, session, original, later):
    a, b = (product_ref(original, i) for i in range(2))
    base = f"/api/sessions/{session}"
    current = local.call(base + f"/answers/{original['answer']['answer_id']}")[1]
    reads = {label: {path or "evidence": local.call(result_path(session, ref) + path, status=None)[0]
                     for path in ("", "/files/csv")} for label, ref in (("A", a), ("B", b))}
    serialized = compact([call["payload"] for call in later["calls"]])
    projected = next(latest(call["payload"]["messages"], "revoke_answer") for call in later["calls"]
                     if latest(call["payload"]["messages"], "revoke_answer"))
    stored = next(json.loads(row["message"]["content"]) for row in reversed(read_history(local.app.store, session))
                  if row["message"].get("tool_call_id") == "revoke_answer")
    _, b_csv = local.call(result_path(session, b) + "/files/csv")
    assert set(reads["A"].values()) == {403} and set(reads["B"].values()) == {200}, reads
    assert all(secret not in serialized for secret in ("987654321", "123456789", "source:a:v1", a))
    assert current["answer_id"] == original["answer"]["answer_id"] and current["products"] == [b]
    assert "987654321" not in current["body"] and "123456789" not in current["body"]
    assert "5 笔" in later["answer"]["body"] and "5—25 元" in later["answer"]["body"]
    assert later["state"]["executions"] == 0 and summarize(later)["reviews"] <= 1
    assert b in later["answer"]["products"]
    return {"refs": {"A": a, "B": b}, "reads": reads, "cold_answer": current,
            "B_csv_sha256": sha256(b_csv).hexdigest(), "stored_inspect_answer": stored,
            "projected_inspect_answer": projected,
            "first_deviation": ("授权投影将已按当前读权裁剪的 inspect(answer) 回包整包扣留；"
                                "回放沿 B 的独立登记结果补读恢复" if projected.get("withheld") else None),
            "delivery_deviation": ("授权收窄后的正式读面仍返回历史 full，页面同时显示权限裁剪"
                                   if current["delivery"] == "full" else None)}


def early_run(root, fixtures, expected):
    local = Local(root / "standard")
    local.call("/api/settings/test-and-save", CONFIG)
    explicit = local.session(fixtures, "ledger")
    turn = local.turn(explicit, EXPLICIT)
    assert not any(event["kind"] == "confirmation_required" for event in turn["events"])
    assert turn["answer"]["product_views"][0]["meta"]["value"] == expected["net"]["both"]
    assert summarize(turn)["reviews"] == 1
    reports = {"confirmation_explicit": {"turn": turn, "first_deviation": None}}
    for option in ("both", "coupon"):
        session = local.session(fixtures, "ledger")
        reports[f"confirmation_{option}"] = measure_confirmation(
            local, session, local.start(session, AMBIGUOUS), option, expected)
    session = local.session(fixtures, "a", "b")
    original = local.turn(session, REVOKE)
    bindings = {name: resolve_source(local.app.store, session, f"source:{name}:v1")["source_id"] for name in ("a", "b")}
    local.call(f"/api/sessions/{session}/sources/source:a:v1/revoke", {})
    later = local.turn(session, FOLLOW)
    reports["revocation"] = {"before": original, "follow_up": later, "bindings": bindings,
                             **revoke_checks(Local(local.root), session, original, later)}
    session = local.session(fixtures, "orders")
    daily = local.turn(session, DAILY_ASK)
    chart = local.turn(session, CHART)
    cold = Local(local.root)
    before_calls = len(list_model_calls(cold.app.store, session))
    readback = cold.call(f"/api/sessions/{session}/answers/{chart['answer']['answer_id']}")[1]
    assert readback == chart["answer"] and len(list_model_calls(cold.app.store, session)) == before_calls
    reports["chart"] = {"prior": daily, "turn": chart, "files": chart_checks(cold, session, chart, expected),
                        "first_deviation": None}
    bad = Local(root / "missing_chart", missing_chart=True)
    bad.call("/api/settings/test-and-save", CONFIG)
    session = bad.session(fixtures, "orders")
    bad.turn(session, DAILY_ASK)
    fault = bad.turn(session, CHART)
    [table] = fault["answer"]["product_views"]
    assert table["kind"] == "table"
    draft_text = next(call["reply"]["text"] for call in fault["calls"] if "[[result:" in call["reply"]["text"])
    report = {"turn": fault, "draft_used_raw_chart_reference": draft_text,
              "table_status": bad.call(result_path(session, table["ref"]) + "/files/csv")[0],
              "first_deviation": "成文使用原始结果引用，正式图入口丢失"}
    reports["chart_missing"] = report
    dump(root / "receipt.json", reports)
    return reports


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("pairs", "early", "serve", "collect", "config"))
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--missing-chart", action="store_true")
    parser.add_argument("--pair", type=Path, help="离线已保存状态的 pair.json")
    parser.add_argument("--arm", choices=("A", "B"))
    parser.add_argument("--live-config", type=Path, help="显式选择已保存的真实连接目录")
    parser.add_argument("--session")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.action == "config":
        config = Local(args.root, config_dir=args.live_config).app.config()
        print(json.dumps({"source": config.source, "config_version": config.config_version,
                          "base_url": config.base_url, "model": config.model,
                          "context_tokens": config.profile.context_tokens,
                          "analysis": [config.output_limit("analysis"), config.effective_reasoning("analysis")],
                          "review": [config.output_limit("review"), config.effective_reasoning("review")]}))
        return
    if args.action == "collect":
        local = Local(args.root)
        records = [local.observe(args.session, item["request_id"])
                   for item in list_requests(local.app.store, args.session)]
        dump(args.out, {"session": args.session, "sources": session_sources(local.app, args.session),
                        "requests": records})
        return
    if args.action == "serve":
        options = {"missing_chart": args.missing_chart}
        if args.pair:
            pair = json.loads(args.pair.read_text(encoding="utf-8"))
            if not args.root.exists():
                fork(args.pair.parent / "seed", args.root)
            options["originals"] = pair["refs"]
        local = Local(args.root, config_dir=args.live_config, **options)
        if args.pair and args.arm == "B":
            local.app.transport.pair_case = pair["case"]
            _loop.model_view = short_view
        server, _ = local.web.listen(args.port)
        print(server.entry_url(), flush=True)
        with server:
            server.serve_forever()
        return
    fixtures = args.root / "samples"
    expected = prepare(fixtures)
    if args.action == "pairs":
        result = {"baseline": work_version(), "contracts": contracts(), "physical_provider_requests": 0,
                  "pairs": pair_run(args.root, fixtures, expected)}
        dump(args.root / "receipt.json", result)
    else:
        early_run(args.root, fixtures, expected)


if __name__ == "__main__":
    main()
