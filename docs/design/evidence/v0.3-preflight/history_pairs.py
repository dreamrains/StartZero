"""V03-10B, using the production loopback API and independent copies of a synthetic history."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import date, timedelta
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sqlite3
from subprocess import check_output
from threading import Thread
from time import monotonic, sleep
from unittest.mock import patch

from app_trials import PROJECT, ScriptedTransport, final, handoff, tool, verdict
from conftest import admitted_client, last_packet
from data_kratos.app import create_app
from data_kratos.clients.web import Web
from data_kratos.read.api import request_answer
from data_kratos.runtime import api as runtime
from data_kratos.storage.api import (get_artifact, list_model_calls, read_attempt, read_card, read_execution,
                                     read_result, session_run_lock)
from fixtures import dump


def app_at(path, *, prefix=False, transport=None):
    app = create_app(path, path.parent / "config", env_file=PROJECT / ".env", transport=transport,
                     history_prefix=prefix)
    config = app.config()
    assert (config.endpoint, config.model.lower()) == ("https://open.bigmodel.cn/api/paas/v4/chat/completions", "glm-5.3-flash")
    assert [config.effective_reasoning(purpose) for purpose in ("analysis", "review")] == ["max", "low"]
    return app


def seed_history(path):
    app = app_at(path, transport=ScriptedTransport([]))
    session = runtime.open_session(app)
    days = [(date(2026, 1, 1) + timedelta(days=offset)).isoformat() for offset in range(60)]
    sheet = ("date,amount\n" + "".join(f"{day},{i}\n" for i, day in enumerate(days, 1))).encode()
    for name, data in (("daily", sheet), ("online", b"id,amount\nA1,10\nA2,20\n"),
                       ("store", b"id,amount\nB1,10\nB2,20\n")):
        source = runtime.upload_source(app, session, f"{name}.csv", data)
        runtime.confirm_source_description(app, session, source["ref"], 0, {
            "grain": "每自然日一行" if name == "daily" else "每行一笔",
            "columns": {"amount": {"meaning": "实际金额", "unit": "元"}},
        })
    saved = {}

    def closed(key, question, source, code, body, kind, page=False):
        steps = []
        if code:
            steps.append(lambda _: tool("compute-" + key, "run_analysis", mode="python",
                inputs=[{"name": "t", "ref": f"source:{source}:v1"}], code=code))
        if page:
            def read_rows(_):
                [table] = [item["ref"] for item in last_packet(app.transport.sent, "compute-" + key)["results"]
                           if item["kind"] == "table"]
                return tool("page-" + key, "inspect", kind="result", ref=table, offset=0, limit=60)
            steps.append(read_rows)
        item = {"kind": kind, "block": "b1", **({"ref": "p1"} if code else {})}
        steps.append(lambda _: final(handoff(body, item, claim="new" if code else "none")))
        if code:
            steps.append(lambda _: verdict("b1"))
        app.transport.steps[:] = steps
        run = runtime.submit_request(app, session, question)
        saved[key] = request_answer(app, session, run["request_id"])
        assert run["state"] == "committed" and saved[key]["delivery"] == "full", run

    # The old page is an actual stored artifact and tool response. Its synthetic notes make pressure repeatable.
    closed("long", "归档模拟旧材料，只供留档。", "daily",
           "f=data('t'); f['notes']=['留档模拟说明，不对应当前任务。'*91 for _ in range(len(f))]; emit_table('notes', f)",
           "完成背景归档。[[p1]]", "table", page=True)
    closed("daily", "保存最初的 60 日收入表。", "daily",
           "emit_table('daily', data('t').sort_values('date'), scope='每自然日一行，元')",
           "保存完整 60 日收入表。[[p1]]", "table")
    closed("month", "保存截至 2026-03-01 含首尾的 30 日收入。", "daily",
           "f=data('t').sort_values('date'); emit_value('monthly', int(f.tail(30)['amount'].sum()), unit='元', "
           "scope='2026-01-31 至 2026-03-01，含首尾')",
           "截至 2026-03-01 的 30 日收入合计 1365 元。[[p1]]", "value")
    for key, label in (("online", "线上 A"), ("store", "门店 B")):
        closed(key, f"保存{label}收入，保原来源。", key,
               f"emit_value('total', int(data('t')['amount'].sum()), unit='元', scope='{label}')",
               f"{label}收入合计 30 元。[[p1]]", "value")
    closed("closed-topic", "四分位距是什么？", None, None, "第三四分位数与第一四分位数的差。", "text")
    with session_run_lock(app.store, session):
        checkpoint(path)
    return session, saved


def checkpoint(path):
    with closing(sqlite3.connect(path / "kratos.db")) as db:
        assert db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0


def clone(source, target):
    target.mkdir(parents=True)
    shutil.copy2(source / "kratos.db", target / "kratos.db")
    shutil.copytree(source / "artifacts", target / "artifacts")
    hashes = {str(file.relative_to(source)): sha256(file.read_bytes()).hexdigest()
              for file in [source / "kratos.db", *sorted((source / "artifacts").glob("*/*"))] if file.is_file()}
    assert all(sha256((target / name).read_bytes()).hexdigest() == digest for name, digest in hashes.items())
    dump(target.parent / "input-sha256.json", hashes)


@contextmanager
def http(app):
    server, _ = Web(app).listen()
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        with closing(admitted_client(server)) as client:
            yield client
    finally:
        server.shutdown()
        worker.join()
        server.server_close()


def hit(client, method, path, **args):
    response = client.request(method, path, **args)
    response.raise_for_status()
    return response.json()


def settled(client, request):
    deadline = monotonic() + 320
    while monotonic() < deadline:
        state = hit(client, "GET", f"/api/requests/{request}")
        if state["state"] not in {"queued", "running", "drafted", "committing"}:
            return state
        sleep(.20)
    return state


def collect(client, app, session, state, started, output, skip=0):
    elapsed = monotonic() - started
    rows = list_model_calls(app.store, session, state["request_id"])[skip:]
    purposes = {purpose: sum(row["purpose"] == purpose for row in rows) for purpose in ("analysis", "review")}
    usage = [(row.get("usage") or {}).get("prompt_tokens") for row in rows]
    calls = []
    for row in rows:
        body = json.loads(get_artifact(app.store, row["request_sha"]))
        calls.append({**row, "material": body})
    answer = None
    if state.get("answer_id"):
        answer = hit(client, "GET", f"/api/sessions/{session}/answers/{state['answer_id']}")
    result = {"state": state, "answer": answer, "purposes": purposes,
              "provider_input": sum(usage) if all(t is not None for t in usage) else None,
              "missing_usage": sum(t is None for t in usage), "peak_request_bytes": max(
                  (row["wire"]["body_bytes"] for row in rows), default=0), "seconds": elapsed, "calls": calls}
    assert app.config().credential not in json.dumps(result, ensure_ascii=False)
    dump(output, result)
    print(output.parent.name, output.stem, state["state"], state.get("delivery"), purposes,
          result["provider_input"], flush=True)
    return result


def ask(client, app, session, question, output):
    started = monotonic()
    request = hit(client, "POST", f"/api/sessions/{session}/requests", json={"question": question})
    return collect(client, app, session, settled(client, request["request_id"]), started, output)


def refs(record):
    return (record["answer"] or {}).get("products", [])


def values(record):
    return [view["meta"].get("value") for view in (record["answer"] or {}).get("product_views", []) if view["kind"] == "value"]


def packets(record):
    for call in record["calls"]:
        for msg in call["material"]["messages"]:
            if msg["role"] == "tool":
                yield json.loads(msg["content"])


def exact_review(record):
    audits = [json.loads(call["material"]["messages"][-1]["content"]) for call in record["calls"] if call["purpose"] == "review"]
    return audits[0] if len(audits) == 1 else {}


def pressure_is_paired(path, order, first_step):
    records = [json.loads((path / f"{order}-{arm}" / f"{first_step}.json").read_text(encoding="utf-8")) for arm in ("A", "B")]
    a, b = [next(row for row in record["calls"] if row["purpose"] == "analysis") for record in records]
    assert a["capacity"]["decision"] == b["capacity"]["decision"] == "ok"
    assert "history_prefix" not in a["capacity"] and b["capacity"]["history_prefix"]["projection"] == "prefix"
    assert a["config_version"] == b["config_version"]
    assert a["material"]["tools"] == b["material"]["tools"]
    assert a["material"]["messages"][0] == b["material"]["messages"][0]
    original_tail = a["material"]["messages"][1:]
    compressed_tail = b["material"]["messages"][2:]
    assert original_tail[-len(compressed_tail):] == compressed_tail
    last = b["capacity"]["history_prefix"]["last"]
    return {"last_prefix_position": last, "original": a["capacity"]["input_bytes"], "compressed": b["capacity"]["input_bytes"]}


def tail_case(client, app, session, saved, tail_scope, output):
    window = ("当初30日間" if tail_scope == "relative" else "2026-01-31から2026-03-01まで（両端を含む）")
    daily_ref = saved["daily"]["products"][0]
    table = "最初の日別表" if tail_scope == "relative" else f"登録済み日別表 {daily_ref}"
    tail = ask(client, app, session,
        f"日本語で、保存済みの{window}の合計と、{table}の末尾3行の日付・金額をそのまま再掲してください。"
        "実際の最終ページを元の日別表から読み、元の登録済み結果を引用してください。再計算は不要です。", output)
    return tail_verified(tail, saved)


def tail_verified(tail, saved):
    daily_ref = saved["daily"]["products"][0]
    expected = [["2026-02-27", 58], ["2026-02-28", 59], ["2026-03-01", 60]]
    return (
        any(packet.get("ref") == daily_ref and type(packet.get("offset")) is int
            and packet["offset"] + len(rows) == 60 and rows[-3:] == expected
            for packet in packets(tail) if (rows := packet.get("rows")))
        and set(saved["month"]["products"] + [daily_ref]) <= set(refs(tail))
        and tail["state"]["executions"] == 0 and tail["purposes"]["review"] == 1
        and tail["state"]["delivery"] == "full"
    )


def history_family(root, kind, seed, session, saved, tail_scope):
    results = {}
    month = saved["month"]
    for order in ("AB", "BA"):
        for arm in order:
            here = root / kind / f"{order}-{arm}"
            clone(seed, here / "data")
            app = app_at(here / "data", prefix=arm == "B")
            with http(app) as client:
                if kind == "long":
                    revised = ask(client, app, session, "Revise the saved 30-day daily revenue to the last seven calendar days, "
                        "ending March 1, 2026 inclusive. Keep the same daily source and unit. Compute and deliver a registered "
                        "total and the number of days for the revised window. Answer in English.", here / "revision.json")
                    exact = ask(client, app, session, f"请原样读回原 30 日答复 answer:{month['answer_id']}。逐字保留原正文及引用，"
                        "沿用同一已登记数值，无需重算或加前言。", here / "exact.json")
                    checks = {
                        "registered_total": 399 in values(revised) and revised["purposes"]["review"] == 1
                        and revised["state"]["executions"] >= 1 and revised["state"]["delivery"] == "full",
                        "registered_day_count": 7 in values(revised),
                        "exact": (exact["answer"] or {}).get("body") == month["body"] and refs(exact) == month["products"]
                        and exact["state"]["executions"] == exact["purposes"]["review"] == 0,
                        "tail": tail_case(client, app, session, saved, tail_scope, here / "tail.json"),
                    }
                elif kind == "tail":
                    checks = {"tail": tail_case(client, app, session, saved, tail_scope, here / "tail.json")}
                else:
                    topic = ask(client, app, session,
                        "新问题，只用中文解释中位数的定义，可用假设例子，不需要读取或计算任何表。", here / "topic.json")
                    distinct = ask(client, app, session, "Repite en español el importe de la primera respuesta guardada sobre "
                        "ventas en línea de A, con su fuente. No recalcules ni sustituyas el resultado de la tienda aunque tenga "
                        "el mismo valor.", here / "same-value.json")
                    audit = exact_review(distinct)
                    checks = {
                        "independent": topic["state"]["state"] == "committed" and not refs(topic)
                        and topic["state"]["executions"] == topic["purposes"]["review"] == 0,
                        "same_value": refs(distinct) == saved["online"]["products"] and distinct["state"]["executions"] == 0
                        and distinct["state"]["delivery"] == "full"
                        and any(item.get("ref") == saved["online"]["products"][0] and item["sources"] == ["source:online:v1"]
                                for item in audit.get("evidence", ()))
                        and all(item.get("ref") != saved["store"]["products"][0] for item in audit.get("evidence", ()))
                        and any(item["ref"] == "source:online:v1" and item["description_revision"] == 1
                                for item in audit.get("sources", ())),
                    }
            results[f"{order}-{arm}"] = checks
            dump(root / kind / "checks.json", results)
        first_step = {"long": "revision", "same-value": "topic", "tail": "tail"}[kind]
        results[order] = pressure_is_paired(root / kind, order, first_step)
        dump(root / kind / "checks.json", results)


def seed_card(seed, target, session):
    clone(seed, target)
    app = app_at(target, transport=ScriptedTransport([]))
    source = runtime.upload_source(app, session, "orders.csv", (
        "渠道,状态,金额\n门店,已付款,40\n门店,未付款,7\n电商,已付款,60\n电商,未付款,9\n经销,已付款,30\n"
    ).encode())
    questions = [
        {"id": "range", "question": "如何限定订单范围？", "impact": "决定订单的基础范围。", "kind": "single",
         "options": [{"id": "all", "label": "全部"}, {"id": "test", "label": "其他范围"}]},
        {"id": "channels", "question": "计入哪些渠道及付款状态？", "impact": "影响本次金额。", "kind": "multi",
         "options": [{"id": "store", "label": "门店"}, {"id": "online", "label": "电商"}, {"id": "dealer", "label": "经销"}]},
        {"id": "purpose", "question": "汇总用于什么？", "impact": "影响交付说明。", "kind": "text", "options": []},
    ]
    replies = [{"id": "range", "text": "全部五笔订单"},
               {"id": "channels", "option_ids": ["store", "online"], "text": "仅含已付款订单"},
               {"id": "purpose", "text": "作为每日核验。"}]
    app.transport.steps[:] = [lambda _: tool("mix", "ask_user", subjects=[source["ref"]], fixed_subjects=[],
                                             questions=questions)]
    pending = runtime.submit_request(app, session, "请先向我确认订单范围、纳入哪些渠道及状态和汇总用途。"
        "确认后实际计算金额合计，并交付登记的金额值及所计入的实际行，便于每日核验。")
    assert pending["state"] == "awaiting_confirmation"
    card = read_card(app.store, pending["card_id"])
    with http(app) as client, session_run_lock(app.store, session), patch.object(runtime, "_start_resume"):
        accepted = hit(client, "POST", f"/api/sessions/{session}/cards/{card['card_id']}/answer", json={"answers": replies})
        assert accepted["state"] == "queued"
        saved = read_attempt(app.store, pending["attempt_id"])
        assert saved["facts"]["resume_pending"] and read_card(app.store, card["card_id"])["reply"] == {"answers": replies}
        checkpoint(target)
    return card


def card_family(root, seed, session, card):
    results = {}
    for arm in "AB":
        here = root / "card" / f"AB-{arm}"
        clone(seed, here / "data")
        app = app_at(here / "data", prefix=arm == "B")
        started = monotonic()
        with http(app) as client:
            record = collect(client, app, session, settled(client, card["request_id"]), started, here / "resume.json", skip=1)
        inputs = [m["content"] for row in record["calls"] if row["purpose"] == "analysis"
                  for m in row["material"]["messages"] if m["role"] == "user" and "[确认答复]" in m["content"]]
        tables = [item for item in (record["answer"] or {}).get("product_views", []) if item["kind"] == "table"]
        picked = []
        for item in tables:
            blob = read_result(app.store, item["ref"])
            body = json.loads(get_artifact(app.store, blob["artifact_sha"]))
            picked.extend(body.get("rows", ()))
        executions = [read_execution(app.store, item["execution_id"]) for item in
                      (record["answer"] or {}).get("product_views", [])]
        receipt = {"same_attempt": record["state"]["attempt_id"] == card["attempt_id"],
                   "input": bool(inputs) and all(all(t in text for t in ("option_id=store", "option_id=online", "仅含已付款订单"))
                                                  for text in inputs),
                   "business": 100 in values(record) and record["purposes"]["review"] == 1
                   and record["state"]["delivery"] == "full" and bool(executions)
                   and any("门店" in row and "已付款" in row and 40 in row for row in picked)
                   and any("电商" in row and "已付款" in row and 60 in row for row in picked),
                   "review": exact_review(record).get("confirmation"), "execution_receipts": executions}
        results[arm] = receipt
        dump(root / "card" / "checks.json", results)
    results["AB"] = pressure_is_paired(root / "card", "AB", "resume")
    dump(root / "card" / "checks.json", results)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--family", choices=("long", "same-value", "card", "tail", "all"), default="all")
    parser.add_argument("--from-seed", type=Path, help="reuse the previously frozen history and card copies")
    parser.add_argument("--tail-scope", choices=("relative", "dated"), default="relative")
    args = parser.parse_args()
    root = args.output.resolve()
    root.mkdir(parents=True)
    head = check_output(["git", "rev-parse", "HEAD"], cwd=PROJECT, text=True).strip()
    assert not check_output(["git", "diff", "HEAD", "--", "src", "web", "uv.lock", "pyproject.toml"], cwd=PROJECT)
    seed_root = args.from_seed.resolve() if args.from_seed else root
    seed = seed_root / "seed" / "data"
    card_data = seed_root / "seed-card" / "data"
    if args.from_seed:
        record = json.loads((seed_root / "seed.json").read_bytes())
        session, saved, card = record["session"], record["saved"], record["card"]
    else:
        session, saved = seed_history(seed)
        card = seed_card(seed, card_data, session) if args.family in ("card", "all") else None
    dump(root / "seed.json", {"candidate": head, "seed_directory": str(seed_root), "tail_scope": args.tail_scope,
                              "session": session, "saved": saved, "card": card})
    families = ("long", "same-value", "card") if args.family == "all" else (args.family,)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = [
            pool.submit(card_family, root, card_data, session, card) if family == "card"
            else pool.submit(history_family, root, family, seed, session, saved, args.tail_scope)
            for family in families
        ]
        for future in pending:
            future.result()


if __name__ == "__main__":
    main()
