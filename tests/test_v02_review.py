"""V02-17 复审的正常入口、实际审核包与正式读回对照。"""

import json
import sqlite3
import threading
from pathlib import Path

import pytest
from conftest import final, handoff, last_packet, tool, verdict

from data_kratos.app import create_app
from data_kratos.clients.web import Web
from data_kratos.context.api import parse_candidate
from data_kratos.evidence.read_api import read_ref
from data_kratos.publication.api import align_handoff
from data_kratos.read.api import request_answer
from data_kratos.runtime import _loop, api as runtime
from data_kratos.storage.api import read_result


def call(app, session, target, method="GET", params=None, data=b""):
    return Web(app).handle(method, f"/api/sessions/{session}/{target}", params or {}, data)[:2]


def upload(app, session, name, data):
    status, payload = call(app, session, "sources", "POST", {"filename": [name]}, data)
    assert status == 200, payload
    return payload


def compute(call_id, source, code, name="t"):
    return lambda body: tool(call_id, "run_analysis", mode="python", code=code,
                             inputs=[{"name": name, "ref": source}])


def review(body):
    assert not body.get("tools")
    return json.loads(body["messages"][-1]["content"])


@pytest.mark.parametrize("version,revoke", [(1, False), (2, False), (1, True)])
def test_review_receives_only_the_exact_source_version_and_adopted_revision(app, version, revoke):
    session = runtime.open_session(app)
    original = upload(app, session, "orders.csv", b"amount\n15\n")
    runtime.confirm_source_description(app, session, original["ref"], 0,
                                       {"grain": "原订单", "columns": {"amount": {"unit": "元"}}})
    status, replacement = call(app, session, "sources/orders/replace", "POST",
                               {"filename": ["orders.csv"], "expected_version": ["1"]}, b"amount\n92\n")
    assert status == 200
    runtime.confirm_source_description(app, session, replacement["ref"], 0,
                                       {"grain": "结算行", "columns": {"amount": {"unit": "分"}}})
    selected = (original, replacement)[version - 1]

    def change_description(_):
        if revoke:
            runtime.revoke_source(app, session, selected["ref"])
        elif version == 2:
            runtime.confirm_source_description(app, session, selected["ref"], 1, {"grain": "计算后修订"})

    def judged(packet):
        basis = review(packet)
        if revoke:
            assert "sources" not in basis and basis["evidence"] == []
            return verdict()
        [source] = basis["sources"]
        assert source["ref"] == selected["ref"] and source["description_revision"] == 1
        assert source["description"]["grain"] == ("原订单", "结算行")[version - 1]
        assert source["description"]["columns"]["amount"]["unit"] == ("元", "分")[version - 1]
        assert basis["evidence"][0]["sources"] == [selected["ref"]]
        return verdict("b1")

    app.hooks["before_review"] = change_description
    app.transport.steps[:] = [compute("table", selected["ref"], "emit_table('amounts', data('t'))"),
                              lambda _: final("实际金额表如下。[[p1]]<!--claims:new-->"), judged]
    run = runtime.submit_request(app, session, f"用订单 v{version} 交付金额表。")
    assert sum(not step["body"].get("tools") for step in app.transport.sent) == 1
    audit = next(step["body"] for step in app.transport.sent if not step["body"].get("tools"))
    judged(audit)
    if not revoke:
        answer = request_answer(app, session, run["request_id"])
        assert answer["review"]["state"] == "passed"


@pytest.mark.parametrize("export_case", ["correct", "wrong_source", "format_failed", "other_item_missing"])
def test_blockless_file_handoff_survives_one_review_only_when_qualified(app, monkeypatch, export_case):
    from data_kratos.evidence import _table_exports

    session = runtime.open_session(app)
    original = upload(app, session, "a.csv", b"amount\n15\n25\n")
    other = upload(app, session, "b.csv", b"amount\n92\n")
    export_source = other if export_case == "wrong_source" else original
    if export_case in ("format_failed", "other_item_missing"):
        render = _table_exports.render
        failed_fmt = "csv" if export_case == "format_failed" else "json"

        def fail_format(fmt, data):
            if fmt == failed_fmt:
                raise ValueError(f"{fmt.upper()} 测试写入失败")
            return render(fmt, data)

        monkeypatch.setattr(_table_exports, "render", fail_format)

    def judged(packet):
        basis = review(packet)
        file = next(item for item in basis["items"] if item["id"] == "csv")
        assert "block" not in file and file["format"] == "csv"
        if export_case == "wrong_source":
            assert any(item["ref"] == file["ref"] and item["sources"] == [other["ref"]]
                       for item in basis["evidence"])
            return file_review(basis, rejected={"csv": "A 的 CSV 未交付，生成的文件来自 B。"})
        if export_case == "other_item_missing":
            export = next(item for item in basis["evidence"] if item["ref"] == file["ref"])
            return file_review(basis, body=f"中位数为 20。[E1] CSV [{export['id']}]")
        return file_review(basis)

    items = [{"kind": "summary", "block": "b1", "ref": "p1"},
             {"id": "csv", "kind": "file", "ref": "p2", "format": "csv"}]
    if export_case == "other_item_missing":
        items.append({"id": "json", "kind": "file", "ref": "p2", "format": "json"})
    app.transport.steps[:] = [
        lambda _: tool("median", "run_analysis", mode="method", method="describe.numeric@1",
                       args={"input": "a", "column": "amount"}, inputs=[{"name": "a", "ref": original["ref"]}]),
        lambda _: tool("export", "run_analysis", mode="export", formats=["csv", "json"],
                       inputs=[{"name": "file", "ref": export_source["ref"]}]),
        lambda _: final(handoff("中位数为 20。[[p1]]", *items)), judged]
    suffix = "及 JSON" if export_case == "other_item_missing" else ""
    run = runtime.submit_request(app, session, f"给 A 的金额中位数及原表 CSV{suffix}。")
    [exported] = last_packet(app.transport.sent, "export")["results"]
    reopened = create_app(app.store.root, app.config_dir)
    answer = request_answer(reopened, session, run["request_id"])
    assert answer["answer_id"] == run["answer_id"] and answer["review"]["state"] == "passed"
    assert sum(not step["body"].get("tools") for step in app.transport.sent) == 1
    status, data = call(reopened, session, f"results/{exported['ref']}/files/csv",
                        params={"answer_id": [answer["answer_id"]]})
    if export_case in ("correct", "other_item_missing"):
        assert answer["delivery"] == ("full" if export_case == "correct" else "partial") and status == 200
        assert data.decode("utf-8-sig").splitlines() == ["amount", "15", "25"]
        if export_case == "other_item_missing":
            assert "JSON 测试写入失败" in answer["body"]
    else:
        assert answer["delivery"] == "partial" and status == 404 and "中位数为 20" in answer["body"]
        assert ("生成的文件来自 B" if export_case == "wrong_source" else "CSV 测试写入失败") in answer["body"]


def file_review(basis, *, rejected=None, body=""):
    rejected = rejected or {}
    decisions = []
    for subject in basis["candidate"]:
        if "file" in subject:
            reason = rejected.get(subject["file"]["id"])
            decisions.append({"id": subject["id"], "action": "remove" if reason else "keep",
                              "reason": reason or "文件符合所求"})
        else:
            decisions.append({"id": subject["id"], "action": "limit" if body else "keep",
                              "reason": "正文可保留", "text": body})
    return final(json.dumps({"verdicts": decisions, "missing": list(rejected.values())}))


def test_history_references_keep_markdown_code_literal_during_publication_and_cold_read(app):
    session = runtime.open_session(app)
    source = upload(app, session, "orders.csv", b"amount\n15\n")
    app.transport.steps[:] = [compute("table", source["ref"], "emit_table('orders', data('t'))"),
                              lambda _: final("订单表。[[p1]]<!--claims:new-->"), lambda _: verdict("b1")]
    previous = runtime.submit_request(app, session, "给订单表。")
    [ref] = request_answer(app, session, previous["request_id"])["products"]
    example = f"行内示例 `[{ref}]` 和 `[[p1]]`。\n\n```text\n[{ref}]\n[E1]\n```"
    app.transport.steps[:] = [lambda _: final(example + "<!--claims:none-->")]
    consulted = runtime.submit_request(app, session, "只说明引用语法。")
    reopened = create_app(app.store.root, app.config_dir)
    cold = request_answer(reopened, session, consulted["request_id"])
    assert cold["body"] == example and cold["review"]["state"] == "none" and cold["products"] == []

    def judged(packet):
        basis = review(packet)
        assert f"`[{ref}]`" in basis["candidate"][0]["text"]
        assert basis["candidate"][-1]["text"] == "实际表 [E1]。"
        return verdict("b1", "b2", "b3")

    app.transport.steps[:] = [lambda _: tool("old", "inspect", kind="result", ref=ref),
                              lambda _: final(f"{example}\n\n实际表 [{ref}]。<!--claims:new-->"), judged]
    run = runtime.submit_request(app, session, "解释语法并用已发布的表给出实际订单结果。")
    answer = request_answer(reopened, session, run["request_id"])
    assert answer["body"] == f"{example}\n\n实际表 [[p1]]。"
    assert answer["citations"] == {"p1": ref}
    assert answer["products"] == [ref] and answer["review"]["state"] == "passed"


def test_excess_tsv_fields_prevent_upload_and_replacement(app):
    session = runtime.open_session(app)
    good = b'id\tamount\tnote\r\n001\t50\t"a\tb\r\nc"\r\n002\t0\t\r\n'
    source = upload(app, session, "sheet.tsv", good)
    runtime.confirm_source_description(app, session, source["ref"], 0, {"columns": {"amount": {"unit": "元"}}})
    bad = b"id\tamount\tnote\r\n001\t50\tok\textra\r\n"
    for target, params in (("sources", {"filename": ["new.tsv"]}),
                           (f"sources/{source['name']}/replace", {"filename": ["sheet.tsv"], "expected_version": ["1"]})):
        status, result = call(app, session, target, "POST", params, bad)
        assert status == 400 and "第 2 行" in result["detail"]
    _, available = call(app, session, "sources")
    assert [record["ref"] for record in available] == [source["ref"]]
    _, original = call(app, session, f"sources/{source['ref']}")
    assert original["rows"] == [["001", 50, "a\tb\r\nc"], ["002", 0, None]]
    assert original["description"]["revision"] == 1 and original["sha256"] == source["sha256"]


def test_cancel_wins_across_the_queued_to_running_transition(app, monkeypatch):
    session = runtime.open_session(app)
    may_run, running, held = threading.Event(), threading.Event(), threading.Event()
    release = threading.Event()
    transition = _loop._set_state
    update = runtime.update_attempt

    def change(app_, attempt, state):
        if state != "running":
            return transition(app_, attempt, state)
        held.set()
        assert may_run.wait(10)
        reply = transition(app_, attempt, state)
        running.set()
        return reply

    def cancel_after_transition(store, attempt, changes, expected_state=None):
        if changes.get("state") == "cancelled":
            may_run.set()
            assert running.wait(10)
        return update(store, attempt, changes, expected_state)

    def late_reply(body):
        assert release.wait(10)
        return final("不能提交的正文。<!--claims:none-->")

    monkeypatch.setattr(_loop, "_set_state", change)
    monkeypatch.setattr(runtime, "update_attempt", cancel_after_transition)
    app.transport.steps[:] = [late_reply]
    _, started = call(app, session, "requests", "POST", data=b'{"question":"hello"}')
    assert held.wait(10)
    try:
        status, cancelled, _ = Web(app).handle("POST", f"/api/attempts/{started['attempt_id']}/cancel", {}, b"")
        assert status == 200 and cancelled["applied"] and cancelled["state"] == "cancelled"
    finally:
        release.set()
    assert not runtime.cancel_attempt(app, started["attempt_id"])["applied"]
    assert request_answer(create_app(app.store.root, app.config_dir), session, started["request_id"]) is None


@pytest.mark.parametrize("revoke_before_audit", [False, True])
def test_file_page_is_revalidated_in_one_audit_and_in_cold_read(app, revoke_before_audit):
    session = runtime.open_session(app)
    first = '{"amount":914259}\r\n'
    source = upload(app, session, "orders.jsonl", (first + '{"amount":893747}\r\n').encode())
    if revoke_before_audit:
        app.hooks["before_review"] = lambda _: runtime.revoke_source(app, session, source["ref"])

    def judged(body):
        basis = review(body)
        if revoke_before_audit:
            assert "914259" not in json.dumps(basis) and basis["evidence"] == []
            return verdict()
        [page] = basis["evidence"]
        assert (page["kind"], page["ref"], page["sha256"], page["offset"], page["end_offset"], page["content"]) == (
            "file_page", source["file_ref"], source["sha256"], 0, len(first), first)
        assert page["sources"] == [source["ref"]] and basis["sources"][0]["ref"] == source["ref"]
        assert "893747" not in json.dumps(basis)
        return verdict("b1")

    app.transport.steps[:] = [
        lambda _: tool("file", "inspect", kind="file", ref=source["file_ref"], max_chars=len(first)),
        lambda _: tool("method", "inspect", kind="file", ref="file:method:python@1", max_chars=30),
        lambda _: final("首笔金额为 914259。<!--claims:new-->"), judged]
    run = runtime.submit_request(app, session, "按原文件报告首笔金额")
    assert sum(not step["body"].get("tools") for step in app.transport.sent) == 1
    answer = request_answer(app, session, run["request_id"])
    if not revoke_before_audit:
        assert "914259" in answer["body"]
        runtime.revoke_source(app, session, source["ref"])
    cold = request_answer(create_app(app.store.root, app.config_dir), session, run["request_id"])
    assert "914259" not in cold["body"] and "文件页当前不可读" in cold["body"]
    assert cold["blocks"] == [] and cold["answer_id"] == answer["answer_id"]
    assert cold["redacted"] is (not revoke_before_audit)


def test_revoking_a_read_file_page_withholds_prose_even_when_it_also_cites_a_table(app):
    session = runtime.open_session(app)
    page = upload(app, session, "original.jsonl", b'{"amount":914259}\n')
    table = upload(app, session, "other.csv", b"amount\n30\n")
    app.transport.steps[:] = [
        lambda _: tool("file", "inspect", kind="file", ref=page["file_ref"]),
        compute("keep", table["ref"], "emit_table('other', data('t'))"),
        lambda _: final(handoff("原件金额为 914259，另一份表如下。[[p1]]",
                                {"kind": "text", "block": "b1"}, {"kind": "table", "ref": "p1"})),
        lambda _: verdict("b1"),
    ]
    run = runtime.submit_request(app, session, "报告原件金额并交另一份表")
    answer = request_answer(app, session, run["request_id"])
    assert "914259" in answer["body"] and answer["delivery"] == "full"
    [ref] = answer["products"]
    runtime.revoke_source(app, session, page["ref"])
    cold = request_answer(create_app(app.store.root, app.config_dir), session, run["request_id"])
    assert cold["delivery"] == "partial" and "914259" not in cold["body"]
    assert not cold["blocks"] and cold["products"] == [ref]
    status, data = call(app, session, f"results/{ref}/files/csv", params={"answer_id": [cold["answer_id"]]})
    assert status == 200 and data.decode("utf-8-sig").splitlines() == ["amount", "30"]


@pytest.mark.parametrize("approve", [False, True])
def test_export_is_readable_from_an_answer_only_when_the_audit_keeps_it(app, approve):
    session = runtime.open_session(app)
    desired = upload(app, session, "a.csv", b"amount\n15\n")
    other = upload(app, session, "b.csv", b"amount\n92\n")
    source = desired if approve else other
    app.transport.steps[:] = [
        lambda _: tool("export", "run_analysis", mode="export", inputs=[{"name": "table", "ref": source["ref"]}], formats=["csv"]),
        lambda _: final(handoff("导出见此。[[p1]]", {"kind": "file", "id": "csv", "ref": "p1", "format": "csv", "block": "b1"})),
        lambda packet: file_review(review(packet), rejected={} if approve else {"csv": "A 的 CSV 尚未交付。"})]
    run = runtime.submit_request(app, session, "给 A 的下载和口径结论")
    [exported] = last_packet(app.transport.sent, "export")["results"]
    answer = request_answer(app, session, run["request_id"])
    status, data = call(app, session, f"results/{exported['ref']}/files/csv", params={"answer_id": [answer["answer_id"]]})
    if approve:
        assert status == 200 and b"15" in data
    else:
        assert status == 404 and answer["products"] == [] and "A 的 CSV 尚未交付" in answer["body"]


@pytest.mark.parametrize("attach", [False, True])
def test_one_audit_resolves_chart_coverage_without_parsing_the_user_language(app, attach):
    session = runtime.open_session(app)
    source = upload(app, session, "series.csv", b"date,amount\na,0\nb,3\n")
    code = "emit_table('values',data('t')); emit_chart('trend','values','line','date','amount',title='Fluxo')"
    question = "Entregue a tabela e um gráfico de linhas."

    def judged(body):
        basis = review(body)
        assert basis["question"] == question
        assert [item["kind"] for item in basis["evidence"]] == ["table", "chart"]
        assert basis["evidence"][1]["cited"] is False
        return (verdict("b1", action="limit", text="Tabela [E1] e gráfico [E2].") if attach
                else verdict("b1", action="limit", text="Tabela [E1].", missing=["O gráfico de linhas está ausente."]))

    app.transport.steps[:] = [compute("both", source["ref"], code),
                              lambda _: final(handoff("Tabela. [[p1]] Gráfico no anexo.",
                                                      {"kind": "table", "block": "b1", "ref": "p1"},
                                                      {"kind": "chart", "block": "b1", "ref": "p2", "chart_kind": "line"})),
                              judged]
    run = runtime.submit_request(app, session, question)
    answer = request_answer(create_app(app.store.root, app.config_dir), session, run["request_id"])
    assert (answer["delivery"], [p["kind"] for p in answer["product_views"]]) == (
        ("full", ["table", "chart"]) if attach else ("partial", ["table"]))
    if attach:
        chart = answer["products"][1]
        assert call(app, session, f"results/{chart}/files/html", params={"answer_id": [answer["answer_id"]]})[0] == 200
    else:
        assert "O gráfico de linhas está ausente." in answer["body"]


@pytest.mark.parametrize("shape", ["unique_reference", "repeated_table", "image_alias", "long_ref", "long_image_alias",
                                   "ambiguous_reference", "malformed", "missing"])
def test_primary_loop_repairs_handoff_once_before_review(app, shape):
    session = runtime.open_session(app)
    source = upload(app, session, "series.csv", b"date,amount\na,0\nb,3\n")
    code = "emit_table('values',data('t')); emit_chart('trend','values','line','date','amount',title='Pedidos')"
    body = "Tabla de pedidos [[p1]].\n\nLos registros indican 0 y 3. [[p2]]"
    table = {"kind": "table", "block": "b1", "ref": "p1"}
    chart = {"kind": "chart", "block": "b2", "ref": "p2", "chart_kind": "line"}
    if shape == "malformed":
        draft = handoff(body, table, chart, {"kind": "text", "block": "b2", "ref": "p1"})
    elif shape == "missing":
        draft = body
    elif shape == "repeated_table":
        body += "\n\nVéase también [[p1]]."
        draft = handoff(body, {**table, "block": "b2"}, chart)
    elif shape in ("image_alias", "long_image_alias"):
        title = "Los registros indican 0 y 3."
        draft = handoff(f"Tabla de pedidos [[p1]].\n\n![{title}](p2)", table, {**chart, "block": "b1"})
    else:
        draft_body = body + "\n\nVéase también [[p2]]." if shape == "ambiguous_reference" else body
        draft = handoff(draft_body, table, {**chart, "block": "b1"})

    def fix(packet):
        assert "tools" not in packet
        assert any(message["content"] == draft for message in packet["messages"] if message["role"] == "assistant")
        feedback = packet["messages"][-1]["content"]
        expected_feedback = {"missing": "尚缺末行交接", "malformed": "文字项只填 block",
                             "ambiguous_reference": "p2 实际出现在 b2、b3"}
        assert expected_feedback[shape] in feedback
        if shape == "missing":
            return final(handoff("", table, chart))
        return final(handoff(body, table, chart))

    def judged(packet):
        submitted = review(packet)
        assert submitted["items"][1]["block"] == "b2"
        if shape == "repeated_table":
            assert "block" not in submitted["items"][0]
        if shape != "missing":
            assert all(draft not in message["content"] for message in packet["messages"])
        return verdict("b1", "b2", "b3") if shape == "repeated_table" else verdict("b1", "b2")

    def author(_):
        if shape in ("long_ref", "long_image_alias"):
            [registered] = [item for item in last_packet(app.transport.sent, "both")["results"] if item["kind"] == "chart"]
            return final(draft.replace('"ref": "p2"', f'"ref": "{registered["ref"]}"'))
        return final(draft)

    needs_repair = shape in ("ambiguous_reference", "malformed", "missing")
    app.transport.steps[:] = [compute("both", source["ref"], code), author,
                              *([fix] if needs_repair else []), judged]
    run = runtime.submit_request(app, session, "Entregue una tabla y una gráfica en español.")
    answer = request_answer(app, session, run["request_id"])
    assert (run["calls"], run["executions"], answer["review"]["state"], answer["delivery"]) == (
        3 + needs_repair, 1, "passed", "full")
    assert answer["body"] == body
    assert answer["items"][1]["block"] == "b2"
    if shape in ("image_alias", "long_ref", "long_image_alias"):
        chart_ref = next(view["ref"] for view in answer["product_views"] if view["kind"] == "chart")
        assert call(app, session, f"results/{chart_ref}/files/html", params={"answer_id": [answer["answer_id"]]})[0] == 200


def test_image_alias_alignment_uses_only_one_exact_declared_chart_marker():
    body = "\n\n".join(("```md\n![示例](p2)\n```", "`![示例](p2)`", "![外链](https://example.com/p2)",
                        "![非图所求项](p1)", "![不同短号](p3)", "![正式图注](p2)"))
    items = ({"kind": "chart", "block": "b1", "ref": "p2", "chart_kind": "line"},
             {"kind": "table", "ref": "p1"})
    aligned, feedback = align_handoff(parse_candidate(handoff(body, *items)))
    assert not feedback and aligned["items"][0]["block"] == "b6"
    assert aligned["body"] == body.replace("![正式图注](p2)", "正式图注 [[p2]]")
    repeated = f"{body}\n\n![另一处图注](p2)"
    aligned, _ = align_handoff(parse_candidate(handoff(repeated, *items)))
    assert aligned["body"] == repeated


def test_terminal_handoff_after_prose_is_parsed_before_the_only_review(app):
    session = runtime.open_session(app)
    source = upload(app, session, "series.csv", b"date,amount\na,0\nb,3\n")
    body = "按原行统计。[[p1]] 折线显示实际两项。[[p2]]"
    text = handoff(body, {"kind": "table", "block": "b1", "ref": "p1"},
                   {"kind": "chart", "block": "b1", "ref": "p2", "chart_kind": "line"})
    inline = text.replace("\n<!--handoff:", "<!--handoff:")

    def audit(packet):
        basis = review(packet)
        assert "<!--handoff:" not in basis["candidate"][0]["text"]
        assert [item["kind"] for item in basis["items"]] == ["table", "chart"]
        return verdict("b1")

    app.transport.steps[:] = [
        compute("both", source["ref"], "emit_table('t',data('t')); emit_chart('c','t','line','date','amount')"),
        lambda _: final(inline), audit]
    run = runtime.submit_request(app, session, "给表和折线图。")
    answer = request_answer(app, session, run["request_id"])
    assert (run["calls"], run["executions"], answer["delivery"], answer["review"]["state"]) == (3, 1, "full", "passed")
    assert answer["body"] == body and answer["items"][1]["block"] == "b1"


@pytest.mark.parametrize("label_kind, expected", [("value", "full"), ("chart", "partial")])
def test_handoff_uses_registered_numeric_evidence_kind_without_substituting_a_chart(app, label_kind, expected):
    session = runtime.open_session(app)
    source = upload(app, session, "amounts.csv", b"amount\n15\n25\n")
    question = "计算金额中位数。" if label_kind == "value" else "给出金额折线图。"
    item = {"kind": label_kind, "ref": "p1", "block": "b1"}

    def audit(packet):
        basis = review(packet)
        assert basis["evidence"][0]["kind"] == "summary"
        assert basis["items"][0]["kind"] == ("summary" if label_kind == "value" else "chart")
        return verdict("b1")

    app.transport.steps[:] = [
        lambda _: tool("stats", "run_analysis", mode="method", method="describe.numeric@1",
                       inputs=[{"name": "a", "ref": source["ref"]}], args={"input": "a", "column": "amount"}),
        lambda _: final(handoff("金额中位数为 20。[[p1]]", item)), audit]
    run = runtime.submit_request(app, session, question)
    answer = request_answer(app, session, run["request_id"])
    assert run["calls"] == 3 and answer["delivery"] == expected
    if label_kind == "value":
        assert answer["items"][0]["kind"] == "summary" and answer["items"][0]["state"] == "delivered"
    else:
        assert answer["items"][0]["state"] == "missing"


def test_handoff_example_in_code_or_before_more_prose_is_not_the_terminal_contract():
    marker = handoff("", {"kind": "text", "block": "b1"}, claim="none").lstrip()
    for body in (f"示例\n```html\n{marker}", f"示例 {marker}\n后续正文。"):
        assert parse_candidate(body) == {"body": body, "claimed_new": None, "items": None}


def test_precise_historical_result_and_new_short_id_do_not_collide(app):
    session = runtime.open_session(app)
    a = upload(app, session, "a.csv", b"amount\n15\n")
    b = upload(app, session, "b.csv", b"amount\n15\n")
    app.transport.steps[:] = [compute("a", a["ref"], "emit_table('a',data('t'))"),
                              lambda _: final("A [[p1]]。<!--claims:new-->"), lambda _: verdict("b1")]
    old = runtime.submit_request(app, session, "Prepare A")
    [a_ref] = request_answer(app, session, old["request_id"])["products"]

    def judged(body):
        basis = review(body)
        chosen = {item["sources"][0]: item for item in basis["evidence"]}
        assert set(chosen) == {a["ref"], b["ref"]} and all(item["cited"] for item in chosen.values())
        assert all(item["rows"] == [{"amount": 15.0}] for item in chosen.values())
        assert chosen[a["ref"]]["ref"] == a_ref and chosen[b["ref"]]["ref"] != a_ref
        assert len(basis["citations"]) == 2 and "[E" in basis["candidate"][0]["text"]
        return verdict("b1")

    app.transport.steps[:] = [lambda _: tool("old", "inspect", kind="answer", ref=f"answer:{old['answer_id']}"),
                              compute("b", b["ref"], "emit_table('b',data('t'))"),
                              lambda _: final(f"A [{a_ref}] 与 B [[p1]]。<!--claims:new-->"), judged]
    run = runtime.submit_request(app, session, "Keep the saved A and add B")
    answer = request_answer(app, session, run["request_id"])
    [b_ref] = [x["ref"] for x in last_packet(app.transport.sent, "b")["results"] if x["kind"] == "table"]
    assert set(answer["products"]) == {a_ref, b_ref}
    runtime.revoke_source(app, session, a["ref"])
    cold = request_answer(app, session, run["request_id"])
    assert cold["products"] == [b_ref] and "与 B" not in cold["body"]


@pytest.mark.parametrize("legacy", [False, True])
def test_denominator_loss_narrows_ratio_and_keeps_independent_value(app, legacy):
    session = runtime.open_session(app)
    src = upload(app, session, "sample.csv", b"n\n2\n")
    code = ("data('t'); emit_value('base',4); emit_value('ratio',0.5,denominator='base'); "
            "emit_value('independent',2)")
    app.transport.steps[:] = [compute("ratio", src["ref"], code),
                              lambda _: final("比率 50%。[[p2]]\n\n独立值为 2。[[p3]]\n<!--claims:new-->"),
                              lambda _: verdict("b1", "b2")]
    run = runtime.submit_request(app, session, "Compare and report both values")
    [base, ratio, independent] = [row for row in last_packet(app.transport.sent, "ratio")["results"] if row["kind"] == "value"]
    assert read_result(app.store, ratio["ref"])["parents"] == [base["ref"]]
    if legacy:
        with sqlite3.connect(app.store.root / "kratos.db") as db:
            db.execute("UPDATE results SET parents = '[]' WHERE result_id = ?", (ratio["ref"],))
    sha = read_result(app.store, base["ref"])["artifact_sha"]
    (app.store.root / "artifacts" / sha[:2] / sha).write_bytes(b"bad fixture")
    assert read_ref(app.store, session, ratio["ref"])["status"] == "corrupt"
    after = request_answer(app, session, run["request_id"])
    assert after["products"] == [independent["ref"]] and "50%" not in after["body"] and "独立值为 2" in after["body"]


def test_repeated_pages_reuse_verified_utf8_but_check_changes_and_rights(app, monkeypatch):
    session = runtime.open_session(app)
    raw = ("\ufeffid,amount\r\n" + "金额,1200\r\n" * 80000).encode()
    src = upload(app, session, "wide.csv", raw)
    sha = src["sha256"]
    original = app.store.root / "artifacts" / sha[:2] / sha
    read = Path.read_bytes
    hits = []

    def counted(path):
        data = read(path)
        if path == original:
            hits.append(len(data))
        return data

    monkeypatch.setattr(Path, "read_bytes", counted)
    assert len(raw) > 1_000_000
    chunks = []
    for i in range(30):
        status, page = call(app, session, "files/page", params={"ref": [src["file_ref"]], "offset": [str(i * 2000)],
                                                                "expected_sha256": [sha]})
        assert status == 200 and page["sha256"] == sha
        chunks.append(page["content"])
    assert hits == [len(raw)] and "".join(chunks) == raw.decode()[:60000]
    original.write_bytes(raw[:-2] + b"xx")
    assert call(app, session, "files/page", params={"ref": [src["file_ref"]]})[1]["error"] == "Corrupt"
    runtime.revoke_source(app, session, src["ref"])
    assert call(app, session, "files/page", params={"ref": [src["file_ref"]]})[0] == 403
