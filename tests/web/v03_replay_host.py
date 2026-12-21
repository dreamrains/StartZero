"""Offline only. Use the original V0.2 questions and scripted transports behind the current Web UI."""
import json
from pathlib import Path
import sys

PROJECT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT / "scripts"))

import v02_replay as base
import v02_language_replay as languages
from data_kratos.read.api import request_answer
from data_kratos.runtime.api import confirm_source_description, submit_request


class HistoryReplay(base.Replay):
    def route(self, messages):
        if messages[-1].get("tool_call_id") == "revoke_answer":
            # With V0.4 retention, both tables are readable. Use B from the original delivery order.
            packet = json.loads(messages[-1]["content"])
            if len(packet.get("products", [])) == 2:
                return base.inspect("revoke_b", "result", packet["products"][1]["ref"], limit=5)
        if messages[-1].get("tool_call_id") == "revoke_b":
            # This is a new request. The prior response's p2 is local to that response.
            page = json.loads(messages[-1]["content"])
            amounts = [row[1] for row in page["rows"]]
            return languages.finish(
                f"A 的来源已撤权。\n\nB 有 {len(amounts)} 笔，金额范围 {min(amounts)}—{max(amounts)} 元。 [{page['ref']}]",
                languages.item("b", "B 明细", "table", ref=page["ref"], block="b2"))
        return super().route(messages)

    def first(self, question, messages):
        if question == base.FOLLOW:
            # After revocation the old question is hidden. Use only the remaining visible answer ID.
            ref, = [line.split("（", 1)[0][2:] for line in messages[-1]["content"].splitlines()
                    if line.startswith("- answer:")]
            return base.inspect("revoke_answer", "answer", ref)
        return super().first(question, messages)


def history(local, samples, sessions):
    # Seed synchronously. The historical polling helper predates the current intermediate states.
    def save(sid, question):
        state = submit_request(local.app, sid, question)
        assert state["state"] == "committed", state["stop_reason"]
        return request_answer(local.app, sid, state["request_id"])

    refs = {}
    sessions["tail"] = local.session(samples, "daily")
    sessions["same"] = local.session(samples, "online", "store")
    sessions["method"] = local.session(samples, "orders")
    for case, name, grain, question in [
        ("tail", "daily", "每日一行", "保存 60 日金额日表"),
        ("same", "online", "线上 A，每行一笔", "保存线上 A 的金额汇总"),
        ("same", "store", "门店 B，每行一笔", "保存门店 B 的金额汇总"),
        ("method", "orders", "每行一笔订单", "保存登记方法的实付金额分布"),
    ]:
        sid = sessions[case]
        confirm_source_description(local.app, sid, f"source:{name}:v1", 0, {
            "grain": grain, "columns": {"amount": {"meaning": "实付金额", "unit": "元"}}})
        answer = save(sid, question)
        key = "other" if name == "store" else case
        refs[key + "_answer"] = "answer:" + answer["answer_id"]
        refs["tail_table" if case == "tail" else key + "_result"] = answer["products"][0]
    save(sessions["tail"], "什么是自然日？")
    local.app.transport.originals = refs
    return refs


def serve(root, mode, port):
    samples = PROJECT / "docs/design/evidence/v0.2-preflight/samples"
    data = {}
    sessions = {}
    if mode == "history":
        local = base.Local(root, replay_factory=HistoryReplay)
        local.call("/api/settings/test-and-save", base.CONFIG)
        refs = history(local, samples, sessions)
        data.update(questions={**base.GROUPS, "explicit": base.EXPLICIT, "confirm": base.AMBIGUOUS,
                               "revoke": base.REVOKE, "follow": base.FOLLOW},
                    refs=refs, card=base.ASK["questions"][0])
        sessions["revoke"] = local.session(samples, "a", "b")
    else:
        local = base.Local(root, replay_factory=languages.LanguageReplay)
        if not port:
            local.call("/api/settings/test-and-save", base.CONFIG)
            sessions["orders"] = local.session(samples, "orders")
            data.update(questions=languages.CASES, card=languages.CARD, free=languages.FREE,
                        ja=[languages.JP_TITLE, languages.JP_CAPTION], es=[languages.ES_TITLE, languages.ES_CAPTION])
    if not port:
        for key in ("explicit", "both", "coupon"):
            sessions[key] = local.session(samples, "ledger")
    server, _ = local.web.listen(port)
    with server:
        print(json.dumps({"entry": server.entry_url(), "sessions": sessions, **data}), flush=True)
        server.serve_forever()


if __name__ == "__main__":
    serve(Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]))
