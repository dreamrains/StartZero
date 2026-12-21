"""V0.2 开放语言回放。正常 Web 路由，两种运行方式都只使用本地固定回包。"""

import argparse
import csv
import io
import json
from collections import Counter
from hashlib import sha256
from pathlib import Path

from data_kratos.contracts.codec import TABLE_JSON_FORMAT, compact
from data_kratos.evidence.read_api import execution_receipt
from data_kratos.llm._replay import sse
from data_kratos.llm._wire import TransportError
from data_kratos.storage.api import list_model_calls, list_requests, read_attempt, read_card
from replay_serve import _points, _tool, question_of
from v02_replay import CONFIG, Local, Replay, latest, products, py, result_path
from v02_samples import dump

FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "fixtures"
CASES = {
    "explicit": "  クーポン費とチャネル手数料を両方引いた純額を計算してください。  ",
    "confirm": "純額を計算してください。",
    "chart": "order_date ごとの注文数を表と折れ線グラフで示してください。",
    "spanish": "같은 주문 데이터를 분석해서 일별 표와 선그래프를 보여 주세요. 답변과 그림 제목 및 설명은 스페인어로 써 주세요.",
    "withdraw": "선그래프는 빼고 일별 표만 보여 주세요. 스페인어로 답해 주세요.",
    "optional": "Compara los pedidos por día.",
    "optional_drop": "Compara los pedidos por día y entrega la tabla. Si ayuda, añade un gráfico.",
    "missing": "日別件数の表と折れ線グラフをください。",
    "raw": "日別件数を表と折れ線グラフの両方で見せてください。",
    "repair": "表と折れ線グラフの結果をお願いします。",
    "no_handoff": "日別件数の折れ線グラフを作成してください。",
    "misclassified": "日別注文数を折れ線グラフにしてください。",
    "invalid": "日別注文の折れ線グラフが必要です。",
    "timeout": "일별 주문 표와 선그래프를 스페인어로 설명해 주세요.",
    "concept": "折れ線グラフの意味を教えてください。",
    "readback": "上の正式な表と図をそのまま読み出してください。",
    "translate": "처음 만든 그래프를 그대로 사용해서 설명만 스페인어로 다시 써 주세요.",
    "alternative": "日別注文件数を折れ線グラフでお願いします。",
    "file": "日別表をCSV、XLSX、JSONにしてください。",
    "file_gap": "日別表をCSVとJSONでダウンロードしたいです。",
    "missing_only": "手元のファイルがなくても私の注文を折れ線グラフにできますか。",
}
CARD = {"id": "cost", "question": "純額の計算では何を差し引きますか？", "impact": "手数料を差し引くかどうかで純額が変わります。",
        "options": [{"id": "both", "label": "クーポン費とチャネル手数料の両方"},
                    {"id": "coupon", "label": "クーポン費だけ"}]}
FREE = "  Resta solo el cupón.\nResponde en español, por favor.  "
NET = """
items = data('ledger').set_index('item')['value']
net = items['amount'] - items['coupon']{fee}
emit_value('net', int(net), label={label!r})
"""
DAILY = """
daily = data('orders').groupby('order_date', sort=True).size().reset_index(name='order_count')
emit_table('daily', daily, title={table!r}, scope={scope!r})
{chart}
"""
JP_CAPTION = "orders.csv の order_date ごとに全行を集計。チャネル列がないため、日ごとの注文数の比較まで。"
ES_CAPTION = "El recuento usa todas las filas de orders.csv por order_date. Falta el canal; solo se observan diferencias entre días."
JP_TITLE, ES_TITLE = "日別の注文数", "Pedidos diarios"


def item(identity, label, kind, *, required=True, **details):
    return {"id": identity, "label": label, "kind": kind, "required": required, **details}


def finish(text, *items, claim="new"):
    return sse(text=f"{text}\n<!--handoff:{compact({'claim': claim, 'items': items})}-->")


def verdict(basis, *, action="keep", text="", missing=()):
    return sse(text=compact({"verdicts": [{"id": block["id"], "action": action, "text": text, "reason": "fixture"}
                                         for block in basis["candidate"]], "missing": list(missing)}))


class LanguageReplay(Replay):
    def route(self, messages):
        last = messages[-1]
        if last["role"] == "user":
            question = question_of(last["content"])
            if question == CASES["confirm"]:
                return _tool("ask", "ask_user", questions=[CARD], subjects=["source:ledger:v1"])
            if question == CASES["explicit"] or question.startswith("[确认答复]"):
                coupon_only = FREE in question
                if question.startswith("[确认答复]") and not coupon_only and "option_id=both" not in question:
                    raise TransportError("unexpected_request", "确认原文或所选 ID 未到达脚本传输")
                return py("net_es" if coupon_only else "net_ja", NET.format(
                    fee="" if coupon_only else " - items['channel_fee']",
                    label="Importe neto" if coupon_only else "純額"), "ledger")
            case = next((name for name, text in CASES.items() if text == question), None)
            if case in ("concept", "misclassified") or question == "はい":
                return finish("折れ線グラフは値の変化を時系列で示します。",
                              item("definition", "折れ線グラフの説明", "text", block="b1"), claim="none")
            if case == "no_handoff":
                return sse(text="折れ線グラフは値の変化を時系列で示します。\n<!--claims:none-->")
            if case == "invalid":
                return sse(text='図の一般説明。\n<!--handoff:{"claim":"none","items":[{}]}-->')
            if case == "missing_only":
                return finish("", item("trend", "日別注文の折れ線グラフ", "chart", chart_kind="line",
                                       missing="注文データが提供されていません。"), claim="none")
            if case in ("readback", "translate", "file", "file_gap"):
                [_, available] = last["content"].split("[可按身份读回的正式答复]", 1)
                ref = next(line[2:].split("（", 1)[0] for line in available.splitlines()
                           if line.startswith("- answer:") and CASES["chart"][:40] in line)
                return _tool(f"read_{case}", "inspect", kind="answer", ref=ref)
            if case is not None:
                spanish = case in ("spanish", "withdraw", "optional", "optional_drop", "timeout")
                title, caption = (ES_TITLE, ES_CAPTION) if spanish else (JP_TITLE, JP_CAPTION)
                chart = ""
                if case == "withdraw":
                    chart = "emit_chart('trial', 'daily', 'line', 'missing_axis', 'order_count')"
                elif case != "missing":
                    chart = ("emit_chart('trend', 'daily', "
                             f"{'bar' if case == 'alternative' else 'line'!r}, 'order_date', 'order_count', title={title!r})")
                return py(f"daily_{case}", DAILY.format(table=title, scope=caption, chart=chart), "orders")
            raise TransportError("unexpected_request", f"未覆盖的回放原问：{question!r}")

        call = last["tool_call_id"]
        packet = json.loads(last["content"])
        if call in ("net_ja", "net_es"):
            value = products(packet)[0]["value"]
            label = "純額" if call == "net_ja" else "Importe neto"
            return finish(f"{label} {value}。 [[p1]]", item("net", label, "value", block="b1", ref="p1"))
        if call in ("read_readback", "read_translate"):
            table, chart = (product["ref"] for product in packet["products"])
            translate = call == "read_translate"
            caption = ES_CAPTION if translate else JP_CAPTION
            return finish(f"[{table}]\n\n{caption} [{chart}]",
                          item("table", JP_TITLE, "table", block="b1", ref=table),
                          item("trend", JP_TITLE, "chart", block="b2", ref=chart, chart_kind="line"),
                          claim="new" if translate else "none")
        if call in ("read_file", "read_file_gap"):
            return _tool(call.removeprefix("read_"), "run_analysis", mode="export",
                         inputs=[{"name": "table", "ref": packet["products"][0]["ref"]}],
                         formats=["csv", "xlsx", "json"] if call == "read_file" else ["csv"])
        if call in ("file", "file_gap"):
            formats = ("csv", "xlsx", "json") if call == "file" else ("csv", "json")
            return finish("", *(item(fmt, fmt.upper(), "file", ref="p1", format=fmt) for fmt in formats), claim="none")

        case = call.removeprefix("daily_")
        spanish = case in ("spanish", "withdraw", "optional", "optional_drop", "timeout")
        title, caption = (ES_TITLE, ES_CAPTION) if spanish else (JP_TITLE, JP_CAPTION)
        table_text = f"{title} [[p1]]"
        table = item("table", title, "table", block="b1", ref="p1", required=case != "optional")
        if case == "withdraw":
            return finish(table_text, table)
        if case == "missing":
            return finish(table_text, table, item("trend", "折れ線グラフ", "chart", chart_kind="line",
                                                  missing="折れ線グラフを作成できませんでした。"))
        chart = item("trend", title, "chart", ref="p2", block="b2", chart_kind="line",
                     required=case not in ("optional", "optional_drop"))
        marker = "[[p2]]"
        if case == "raw":
            marker = f"`{products(packet)[1]['ref']}`"
        if case == "repair":
            marker = "グラフは添付を参照。"
        if case == "alternative":
            return finish(f"{table_text}\n\n{caption} [[p2]]", table, chart,
                          item("alternative", title, "chart", ref="p2", block="b2", chart_kind="bar", required=False))
        take = [table, chart]
        if case == "optional":
            take.insert(0, item("compare", title, "text", block="b2"))
        return finish(f"{table_text}\n\n{caption} {marker}", *take)

    def review(self, content):
        basis = json.loads(content)
        if basis["question"] == CASES["timeout"]:
            raise TransportError("timeout", "fixture timeout")
        if basis["question"] == CASES["optional_drop"]:
            return sse(text=compact({"verdicts": [{"id": "b1", "action": "keep", "reason": "fixture"},
                                                 {"id": "b2", "action": "remove", "reason": "fixture"}]}))
        repair = basis["question"] == CASES["repair"]
        if not repair and basis["question"] != CASES["spanish"]:
            return verdict(basis)
        match = next(entry["id"] for entry in basis["evidence"] if entry["kind"] == "chart")
        return sse(text=compact({"verdicts": [{"id": "b1", "action": "keep", "reason": "fixture"},
                                             {"id": "b2", "action": "limit", "reason": "fixture",
                                              "text": f"{JP_CAPTION if repair else ES_CAPTION} [{match}]"}], "missing": []}))


def no_language(value):
    if isinstance(value, dict):
        assert "language" not in value, value.keys()
        for member in value.values():
            no_language(member)
    elif isinstance(value, list):
        for member in value:
            no_language(member)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("offline", "serve", "collect"))
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--session")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    local = Local(args.root, replay_factory=LanguageReplay)
    if args.action == "serve":
        server, _ = local.web.listen(args.port)
        print(server.entry_url(), flush=True)
        with server:
            server.serve_forever()
    elif args.action == "collect":
        dump(args.out, checked_turns(local, args.session))
    else:
        offline(local)


def checked_turns(local, session):
    turns = []
    for request in list_requests(local.app.store, session):
        turn = local.observe(session, request["request_id"])
        turn["request"] = request
        facts = read_attempt(local.app.store, turn["state"]["attempt_id"])["facts"]
        turn["handoff"] = facts.get("candidate")
        card = next((event["payload"]["card_id"] for event in turn["events"]
                     if event["kind"] == "confirmation_required"), None)
        turn["card"] = read_card(local.app.store, card) if card else None
        for key in ("request", "state", "handoff", "card", "answer"):
            no_language(turn[key])
        reviews = []
        for call in turn["calls"]:
            if call["purpose"] == "review":
                assert "tools" not in call["payload"]
                basis = json.loads(call["payload"]["messages"][-1]["content"])
                assert basis["question"] == request["question"]
                no_language(basis)
                if call["reply"]["text"]:
                    no_language(json.loads(call["reply"]["text"]))
                reviews.append(basis)
        turn["review_inputs"] = reviews
        assert len(reviews) <= 1
        turns.append(turn)
    return turns


def offline(local):
    local.call("/api/settings/test-and-save", CONFIG)
    with (FIXTURES / "ledger.csv").open(encoding="utf-8", newline="") as source:
        ledger = {row["item"]: int(row["value"]) for row in csv.DictReader(source)}
    with (FIXTURES / "orders.csv").open(encoding="utf-8", newline="") as source:
        rows = sorted(Counter(row["order_date"] for row in csv.DictReader(source)).items())
    coupon = ledger["amount"] - ledger["coupon"]
    net = {"both": coupon - ledger["channel_fee"], "coupon": coupon}
    assert list(net.values()) == [85, 100] and [count for _, count in rows] == [2, 1, 2, 1]
    dump(local.root / "inputs.json", {"cases": CASES, "card": CARD, "free": FREE, "net": net, "rows": rows,
                                      "captions": [JP_CAPTION, ES_CAPTION], "titles": [JP_TITLE, ES_TITLE]})
    results = {}
    for name in ("explicit", "both", "coupon"):
        session = local.session(FIXTURES, "ledger")
        original = CASES["explicit" if name == "explicit" else "confirm"]
        request = local.start(session, original)
        pending = local.settled(request)
        if name != "explicit":
            assert pending["state"] == "awaiting_confirmation" and pending["card"]["questions"] == [CARD]
            cold = Local(local.root, replay_factory=LanguageReplay)
            assert pending["card"] == cold.settled(request)["card"]
            ordinary = cold.turn(session, "はい")
            assert ordinary["state"]["review"] == "none" and cold.settled(request)["card"] == pending["card"]
            card_path = f"/api/sessions/{session}/cards/{pending['card']['card_id']}/answer"
            reply = {"answers": [{"id": "cost", **({"text": FREE} if name == "coupon" else {"option_id": "both"})}]}
            first = cold.call(card_path, reply)[1]
            local.settled(request)
            second = cold.call(card_path, reply, status=None)
            assert first["attempt_id"] == pending["attempt_id"]
            assert second[0] == 200 and second[1]["attempt_id"] == first["attempt_id"]
        turns = checked_turns(local, session)
        turn = next(turn for turn in turns if turn["request"]["request_id"] == request)
        assert turn["answer"]["delivery"] == "full" and len(turn["review_inputs"]) == 1
        assert turn["answer"]["product_views"][0]["meta"]["value"] == net["coupon" if name == "coupon" else "both"]
        assert turn["request"]["question"] == original and turn["calls"][0]["payload"]["messages"][-1]["content"].startswith(original)
        assert turn["state"]["executions"] == 1
        if name != "explicit":
            assert turn["card"]["frozen"]["remaining_calls"] == 11
            remaining = turn["card"]["frozen"]["remaining_seconds"]
            limit = local.app.budget.timeout_s
            assert (remaining is None) if limit is None else (0 < remaining <= limit)
            assert turn["card"]["reply"] == reply and turn["review_inputs"][0]["confirmation"]["card_id"] == turn["card"]["card_id"]
            assert len(turn["calls"]) == 4 and all(call["attempt_id"] == pending["attempt_id"] for call in turn["calls"])
        results[name] = {"passed": True, "first_deviation": None, "turns": turns}

    session = local.session(FIXTURES, "orders")
    order = ("chart", "readback", "translate", "file", "file_gap", "spanish", "withdraw", "optional", "optional_drop", "missing", "raw", "repair",
             "no_handoff", "misclassified", "invalid", "timeout", "concept", "alternative", "missing_only")
    drafts = {name: local.turn(session, CASES[name]) for name in order}
    turns = {turn["request"]["question"]: turn for turn in checked_turns(local, session)}
    cold = Local(local.root, replay_factory=LanguageReplay)
    before = len(list_model_calls(cold.app.store, session))
    expectation = {"chart": ("full", 1), "readback": ("full", 0), "translate": ("full", 1), "file": ("full", 0),
                   "file_gap": ("partial", 0), "spanish": ("full", 1), "withdraw": ("full", 1), "optional": ("full", 1),
                   "optional_drop": ("full", 1), "missing": ("partial", 1),
                   "raw": ("partial", 1), "repair": ("full", 1), "no_handoff": ("unknown", 0),
                   "misclassified": ("full", 0), "invalid": ("unknown", 0), "timeout": ("partial", 1),
                   "concept": ("full", 0), "alternative": ("partial", 1), "missing_only": ("none", 0)}
    for name in order:
        turn = turns[CASES[name]]
        answer = drafts[name]["answer"]
        failure = "主模型把明确要图误报为咨询" if name == "misclassified" else None
        assert (answer["delivery"], len(turn["review_inputs"])) == expectation[name], (name, turn["state"], answer)
        path = f"/api/sessions/{session}/answers/{answer['answer_id']}"
        assert cold.call(path)[1] == answer
        files = {}
        if name in ("chart", "spanish", "repair", "readback", "translate", "optional"):
            table, chart = answer["products"]
            for ref, fmt in ((table, "csv"), (chart, "html")):
                url = result_path(session, ref) + f"/files/{fmt}?answer_id={answer['answer_id']}"
                _, data = cold.call(url)
                target = local.root / f"{name}.{fmt}"
                target.write_bytes(data)
                files[fmt] = {"path": target.name, "sha256": sha256(data).hexdigest(), "ref": ref, "url": url}
                if fmt == "html":
                    assert _points(data.decode()) == [list(axis) for axis in zip(*rows)]
                    assert (ES_CAPTION if name in ("spanish", "translate", "optional") else JP_CAPTION) in data.decode()
                else:
                    assert list(csv.reader(io.StringIO(data.decode("utf-8-sig")))) == [
                        ["order_date", "order_count"], *[[date, str(count)] for date, count in rows]]
            assert chart in answer["blocks"][1]["refs"]
        if name in ("file", "file_gap"):
            files = check_exports(cold, session, name, answer, rows)
        if name in ("withdraw", "optional_drop", "raw", "missing", "misclassified", "no_handoff", "invalid"):
            assert not any(view["kind"] == "chart" for view in answer["product_views"])
        if name in ("readback", "translate"):
            assert answer["products"] == drafts["chart"]["answer"]["products"] and turn["state"]["executions"] == 0
            assert answer["product_views"][1]["meta"]["title"] == JP_TITLE
        if name == "timeout":
            assert answer["blocks"] == [] and answer["review"]["state"] == "failed"
        if name == "withdraw":
            execution = latest(turn["calls"][1]["payload"]["messages"], "daily_withdraw")["execution_id"]
            failed = execution_receipt(cold.app.store, session, execution)["receipt"]["failed_members"]
            assert [member["name"] for member in failed] == ["trial"] and "trial" not in answer["body"]
        results[name] = {"passed": failure is None, "first_deviation": failure, "turn": turn, "files": files}

    original = drafts["chart"]["answer"]
    paths = [result_path(session, ref) + f"/files/{fmt}?answer_id={original['answer_id']}"
             for ref, fmt in zip(original["products"], ("csv", "html"))]
    cold.call(f"/api/sessions/{session}/sources/source:orders:v1/revoke", {})
    denied = [cold.call(path, status=None)[0] for path in paths]
    revoked = cold.call(f"/api/sessions/{session}/answers/{original['answer_id']}")[1]
    assert denied == [403, 403] and revoked["answer_id"] == original["answer_id"]
    assert revoked["delivery"] == "none" and not revoked["products"] and not revoked["items"]
    assert len(list_model_calls(cold.app.store, session)) == before
    dump(local.root / "receipt.json", {"provider_calls": 0, "net": net, "rows": rows, "cases": results,
                                       "revoked": {"http": denied, "answer": revoked}, "readback_dispatch_delta": 0})


def check_exports(local, session, name, answer, expected):
    from openpyxl import load_workbook

    [ref] = answer["products"]
    files = {}
    readers = {"csv": lambda data: list(csv.reader(io.StringIO(data.decode("utf-8-sig")))),
               "xlsx": lambda data: list(load_workbook(io.BytesIO(data), read_only=True).active.values),
               "json": lambda data: json.loads(data)}
    for fmt, reader in readers.items():
        url = result_path(session, ref) + f"/files/{fmt}?answer_id={answer['answer_id']}"
        status, file = local.call(url, status=None)
        if fmt != "csv" and name == "file_gap":
            assert status == 400
            continue
        assert status == 200
        target = local.root / f"{name}.{fmt}"
        target.write_bytes(file)
        values = reader(file)
        if fmt == "json":
            assert values == {"format": TABLE_JSON_FORMAT, "columns": ["order_date", "order_count"],
                              "rows": [list(row) for row in expected], "scope": JP_CAPTION}
        else:
            assert [[str(value) for value in row] for row in values] == [["order_date", "order_count"], *[
                [day, str(count)] for day, count in expected]]
        files[fmt] = {"path": target.name, "sha256": sha256(file).hexdigest(), "ref": ref, "url": url}
    return files


if __name__ == "__main__":
    main()
