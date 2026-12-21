"""Formal delivery survives losing original access. Raw previews and drafts do not."""
import json
from pathlib import Path

import pytest

from conftest import final, handoff, last_packet, tool, verdict
from data_kratos.app import create_app
from data_kratos.contracts.errors import Corrupt, Denied, Missing, Unavailable
from data_kratos.evidence.read_api import authorized_history
from data_kratos.read.api import read_answer, request_answer, result_file, result_view, session_turns, source_detail
from data_kratos.runtime.api import (delete_answer, delete_personal_version, delete_session, fork_session,
                                     introduce_source, open_session, remove_source_binding,
                                     replace_source_version, revoke_personal_version, submit_request, upload_source)
from data_kratos.storage.api import read_history, read_source_version


def seed(app):
    sid = open_session(app)
    content = "order_id,refund,private\n" + "".join(
        f"ORD-{i:04d},{int(i <= 32)},SECRET-{i}\n" for i in range(1, 1001))
    src = upload_source(app, sid, "refund.csv", content.encode())
    inputs = [{"name": "t", "ref": src["ref"]}]
    app.transport.steps[:] = [
        lambda _: tool("peek", "inspect", kind="source", ref=src["ref"], limit=2),
        lambda _: tool("count", "run_analysis", mode="method", method="aggregate.groups@1", inputs=inputs,
                       args={"input":"t","group_by":[],"aggregations":[{"op":"SIZE","name":"支付"},
                           {"op":"SUM","name":"退款","column":"refund"}]}),
        lambda _: final(handoff("退款率 32 ÷ 1,000 = 3.2%。[[p1]]", {"kind":"table","ref":"p1"})),
        lambda _: verdict("b1"),
    ]
    summary = submit_request(app, sid, "只给退款率")
    assert summary["delivery"] == "full", summary
    return sid, src, summary["answer_id"]


def details(app, sid):
    app.transport.steps[:] = [
        lambda _: tool("details", "run_analysis", mode="python", inputs=[{"name":"t","ref":"source:refund:v1"}],
            code="emit_table('明细', data('t')[['order_id','refund']].head(72), scope='仅前72笔'); "
                 "emit_chart('图', table='明细', kind='bar', x='order_id', y='refund', title='订单退款标记')"),
        lambda _: final(handoff("前 72 笔订单的退款明细。[[p1]]\n\n图中 1 表示已退款。[[p2]]",
            {"kind":"table","ref":"p1","block":"b1"}, {"kind":"chart","ref":"p2","block":"b2","chart_kind":"bar"})),
        lambda _: verdict("b1","b2"),
    ]
    run = submit_request(app, sid, "前 72 笔的订单号和退款标记，附图")
    assert run["delivery"] == "full", run
    return read_answer(app, sid, run["answer_id"])


def test_delivered_summary_does_not_restore_raw_history_or_allow_another_query(app, monkeypatch):
    sid, src, aid = seed(app)
    original = read_answer(app, sid, aid)
    other = open_session(app)
    payload = {k:src[k] for k in ("file_id","file_version_id")}
    bound = introduce_source(app, other, {**payload, "command_id":"other"})
    source = read_source_version(app.store, sid, "refund", 1)
    remove_source_binding(app, sid, source["source_id"], "remove")
    assert source_detail(app, other, bound["ref"], 1)["rows"][0][0] == "ORD-0001"
    delete_personal_version(app, **payload, command_id="delete")
    cold = create_app(app.store.root, app.config_dir, transport=app.transport)
    original_read = Path.read_bytes

    def guard(path):
        assert path.name != src["sha256"]
        return original_read(path)

    monkeypatch.setattr(Path, "read_bytes", guard)
    for session in (sid, other):
        with pytest.raises(Denied, match="源文件已删除"):
            source_detail(cold, session, src["ref"])
    assert read_answer(cold, sid, aid)["body"] == original["body"]
    history = authorized_history(cold.store, sid, read_history(cold.store, sid))
    assert "3.2%" in str(history) and "ORD-0001" not in str(history) and "SECRET-" not in str(history)

    def echo(wire):
        assert "ORD-0001" not in str(wire) and "SECRET-" not in str(wire)
        assert last_packet(cold.transport.sent, "old")["body"] == original["body"]
        return final(handoff(original["body"], {"kind":"table","ref":"p1"}, claim="none"))

    cold.transport.steps[:] = [lambda _: tool("old", "inspect", kind="answer", ref="answer:"+aid), echo]
    run = submit_request(cold, sid, "原样复述退款率")
    assert run["executions"] == 0 and request_answer(cold, sid, run["request_id"])["body"] == original["body"]
    cold.transport.steps[:] = [lambda _: tool("original", "inspect", kind="source", ref=src["ref"]),
                               lambda _: final("源文件已删除，补查订单号需要有效来源。\n<!--claims:none-->")]
    run = submit_request(cold, sid, "再查第一笔订单号")
    assert "源文件已删除" in str(last_packet(cold.transport.sent, "original"))
    assert "ORD-0001" not in json.dumps(cold.transport.sent[-1])


def test_inherited_detail_owns_exact_extent_and_can_be_deleted(app):
    sid, src, summary = seed(app)
    original = details(app, sid)
    aid = original["answer_id"]
    table, chart = original["products"]
    files = [(table, "csv"), (chart,"html")]
    saved = [result_file(app, sid, ref, fmt, aid)["data"] for ref, fmt in files]
    child = fork_session(app, sid, "fork", aid, True)["session_id"]
    delete_session(app, sid)
    revoke_personal_version(app, src["file_id"], src["file_version_id"], "version")
    cold = create_app(app.store.root, app.config_dir)
    assert read_answer(cold, child, aid)["body"] == original["body"]
    assert result_view(cold, child, table, 71)["rows"] == [["ORD-0072",0]]
    assert [result_file(cold, child, ref, fmt, aid)["data"] for ref, fmt in files] == saved
    assert b"ORD-0073" not in saved[0]
    delete_answer(cold, child, aid)
    assert [turn["answer_id"] for turn in session_turns(cold, child)] == [summary]
    for ref, fmt in files:
        with pytest.raises(Unavailable):
            result_file(cold, child, ref, fmt, aid)
    with pytest.raises(Unavailable):
        result_view(cold, child, table)
    with pytest.raises(Unavailable):
        read_answer(cold, child, aid)
    assert not any(row["request_id"] == original["request_id"] for row in read_history(cold.store,child))



@pytest.mark.parametrize("loss", ["missing", "corrupt", "revoked", "deleted"])
def test_two_deliveries_survive_losing_exact_v1_without_losing_v2(app, loss):
    sid, src, aid = seed(app)
    other = open_session(app)
    identity = {k: src[k] for k in ("file_id", "file_version_id")}
    bound = introduce_source(app, other, {**identity, "command_id": "bind-v1"})
    second = details(app, other)
    v2 = replace_source_version(app, sid, "refund", "refund.csv", b"order_id,refund,private\nNEW,0,new\n", 1)
    digest = src["sha256"]
    path = app.store.root / "artifacts" / digest[:2] / digest
    if loss == "missing":
        path.unlink()
    elif loss == "corrupt":
        path.write_bytes(b"corrupt")
    else:
        remove_source_binding(app, other, bound["source_id"], "unbind")
        assert source_detail(app, sid, src["ref"], 1)["rows"][0][0] == "ORD-0001"
        assert read_answer(app, other, second["answer_id"])["delivery"] == "full"
        action = delete_personal_version if loss == "deleted" else revoke_personal_version
        action(app, **identity, command_id=loss)
    cold = create_app(app.store.root, app.config_dir)
    for session in (sid, other):
        with pytest.raises({"missing": Missing, "corrupt": Corrupt}.get(loss, Denied)):
            source_detail(cold, session, src["ref"], 1)
    assert source_detail(cold, sid, v2["ref"], 1)["rows"][0][0] == "NEW"
    assert "3.2%" in read_answer(cold, sid, aid)["body"]
    assert read_answer(cold, other, second["answer_id"])["body"] == second["body"]
    assert result_view(cold, other, second["products"][0], 71)["rows"] == [["ORD-0072", 0]]
