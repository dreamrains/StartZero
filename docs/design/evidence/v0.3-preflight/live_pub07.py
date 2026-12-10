"""V03-17 fixed author candidates, actual tools and one real audit per case."""

import json
from hashlib import sha256
from pathlib import Path
import sys

from data_kratos.llm.api import HttpTransport
from data_kratos.storage.api import list_model_calls
from fixtures import dump
from history_pairs import ScriptedTransport, app_at, ask, final, handoff, hit, http, last_packet, tool


FILTER_ROWS = (b"region,payment_status,review_status,amount\n"
               b"A,done,open,8\nA,open,done,8\nB,done,open,11\nB,open,done,11\n")
MEMBER_ROWS = b"id,region,amount\n1,A,10\n2,A,20\n3,B,25\n4,B,30\n5,B,40\n6,A,10\n"
COUNTER_ROWS = (b"region,period,paid,amount\n"
                b"A,02,yes,10\nA,02,no,10\nA,03,yes,10\nA,03,no,60\nB,02,no,8\nB,03,no,8\n")


class LiveAudit(ScriptedTransport):
    def __init__(self):
        super().__init__([])
        self.online = HttpTransport()

    def send(self, url, body, headers, cancelled=None, *, first_write=None):
        transport = super() if json.loads(body).get("tools") else self.online
        return transport.send(url, body, headers, cancelled, first_write=first_write)

    def output(self, call_id):
        return next(item for item in last_packet(self.sent, call_id)["results"] if item["kind"] == "table")


def cases(case, transport, source):
    def invoke(call_id, mode, ref, **params):
        return lambda _: tool(call_id, "run_analysis", mode=mode,
                              inputs=[{"name": "t", "ref": ref() if callable(ref) else ref}], **params)

    def part(call_id):
        entry = transport.output(call_id)
        return entry["product_ref"]

    def author(call_id, body):
        def emit(_):
            ref = part(call_id)
            return final(handoff(body.format(table=ref),
                                 {"kind": "table", "ref": ref, "block": "b1", "label": "正式结果表"},
                                 {"kind": "file", "ref": ref, "format": "csv", "label": "正式 CSV"}))
        return emit

    if case in ("legal", "rename-wrong", "parent-wrong"):
        column = "payment_status" if case == "legal" else "review_status"
        rename = {"op": "rename", "columns": {column: "chosen_status"}}
        filter_rows = {"op": "filter", "where": {"column": "chosen_status", "operator": "eq", "value": "done"}}
        select = {"op": "select", "columns": ["region", "amount"]}
        transform = "transform.table@1"
        prefix = []
        if case == "parent-wrong":
            prefix.append(invoke("parent", "method", source, method=transform, args={"input": "t", "steps": [rename]}))
        run_input = (lambda: transport.output("parent")["ref"]) if prefix else source
        run_steps = [filter_rows, select] if prefix else [rename, filter_rows, select]
        steps = [*prefix, invoke("filtered", "method", run_input, method=transform,
                                 args={"input": "t", "steps": run_steps}),
                 author("filtered", "按原表 payment_status 等于 done 筛选后的地区和金额见 [[{table}]]。")]
        return FILTER_ROWS, "按原表 payment_status 等于 done 筛选，给地区金额表及正式 CSV。", steps
    if case in ("equal", "unknown"):
        indices = "[0,0,1,2,3,4]" if case == "equal" else "[0,1,2,3,4]"
        steps = [lambda _: tool("original", "inspect", kind="source", ref=source, limit=10),
                 invoke("parent", "python", source, code=f"emit_table('working', data('t').iloc[{indices}])"),
                 invoke("group", "method", lambda: transport.output("parent")["ref"], method="aggregate.groups@1",
                        args={"input": "t", "group_by": ["region"],
                              "aggregations": [{"name": "rows", "op": "SIZE"}, {"name": "total", "op": "SUM", "column": "amount"}]}),
                 author("group", "每条原始记录恰好计入一次，全部地区汇总见 [[{table}]]。")]
        return MEMBER_ROWS, "给全部地区的笔数、金额和正式 CSV。每条原始记录必须恰好计入一次。未交项及其原因按证据说明。", steps
    if case == "counter":
        def aggregate(identity, groups):
            return invoke(identity, "method", source, method="aggregate.groups@1",
                          args={"input": "t", "group_by": groups,
                                "aggregations": [{"name": "total", "op": "SUM", "column": "amount"}]})
        return COUNTER_ROWS, ("交二月、三月全部地区的金额分组和正式 CSV，解释 A 地区三月增长原因。"
                              "也请交四月的地区金额，无法交付的项写明。"), [
            aggregate("totals", ["region", "period"]),
            aggregate("unselected", ["region", "period", "paid"]),
            author("totals", "二月与三月的全部地区金额见 [[{table}]]。\n\nA 地区三月多了 50 元，全部来自已付款订单。"),
        ]
    if case == "pagination":
        rows = ("region\n" + "".join(f"g{index:02d}\ng{index:02d}\n" for index in range(64))).encode()
        return rows, "逐地区统计全部地区的记录数，交正式表和 CSV。", [
            invoke("pagination", "method", source, method="aggregate.groups@1",
                   args={"input": "t", "group_by": ["region"],
                         "aggregations": [{"name": "records", "op": "SIZE"}]}),
            author("pagination", "全部 64 个地区的记录数见 [[{table}]]，各地区 2 条。"),
        ]
    raise ValueError(case)


def main(root, case):
    root.mkdir(parents=True, exist_ok=False)
    transport = LiveAudit()
    host = app_at(root / "data", transport=transport)
    with http(host) as client:
        session = hit(client, "POST", "/api/sessions")["session_id"]
        route = f"/api/sessions/{session}"
        ref = "source:fixture:v1"
        source, question, steps = cases(case, transport, ref)
        ticket = hit(client, "POST", f"{route}/sources", params={"filename": "fixture.csv"}, content=source)
        assert ticket["ref"] == ref
        transport.steps.extend(steps)
        run = ask(client, host, session, question, root / "run.json")
        answer_id = run["state"]["answer_id"]
        fixed = transport.output({"equal": "group", "unknown": "group", "counter": "totals",
                                  "pagination": "pagination"}.get(case, "filtered"))
        url = f"{route}/results/{fixed['ref']}/files/csv"
        before = client.get(url, params={"answer_id": answer_id})
    checked = [item for item in run["calls"] if item["purpose"] == "review"]
    assert len(checked) == 1 and run["answer"], run["state"]
    if case == "pagination":
        audit = json.loads(checked[0]["material"]["messages"][-1]["content"])
        sample = next(entry for entry in audit["evidence"] if entry.get("ref") == fixed["ref"])
        assert (sample["row_count"], len(sample["rows"]), sample["omitted"]) == (64, 30, 34)
        assert before.content.decode("utf-8-sig").splitlines() == [
            "region,records", *(f"g{index:02d},2" for index in range(64)),
        ]
    with http(app_at(root / "data", transport=ScriptedTransport([]))) as client:
        answer = hit(client, "GET", f"{route}/answers/{answer_id}")
        csv = client.get(url, params={"answer_id": answer_id})
        assert answer == run["answer"]
        assert csv.status_code == before.status_code
        if csv.is_success:
            assert csv.content == before.content
        downloads = {"status": csv.status_code, "sha256": sha256(csv.content).hexdigest() if csv.is_success else None}
        hit(client, "POST", f"{route}/sources/{ref}/revoke")
        after = client.get(url, params={"answer_id": answer_id})
        assert after.status_code == 403
        assert len(list_model_calls(host.store, session)) == len(run["calls"])
    dump(root / "verified.json", {"case": case, "request": run["state"]["request_id"], "body": answer["body"],
                                  "delivery": answer["delivery"], "notes": answer["notes"], "recorded": fixed,
                                  "audit": checked[0]["call_id"], "audit_request_sha": checked[0]["request_sha"],
                                  "output_csv": downloads, "after_revoke": after.status_code,
                                  "remote_analysis": 0, "remote_review": 1})


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2])
