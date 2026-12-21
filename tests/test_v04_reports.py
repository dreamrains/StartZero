"""Exercise V04-13 with new, formally committed answers and independent report resources."""
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from conftest import final, handoff, tool, verdict
from test_v02_table_export import export
from test_v04_retention import details, seed
from data_kratos.app import create_app
from data_kratos.contracts.errors import Conflict, Corrupt, Denied, ExportFailed, Unavailable
from data_kratos.read.api import (report_export, report_chart, report_detail, report_list, report_preview,
                                  report_table, result_file)
from data_kratos.runtime import _reports
from data_kratos.runtime.api import (delete_answer, delete_report, delete_session, fork_session, open_session,
                                     rename_report, revoke_personal_version, save_report, submit_request)
from data_kratos.storage.api import read_report, read_result


def command(app, session, aid, key="save", **options):
    preview = report_preview(app, session, aid)
    return dict(session_id=session, answer_id=aid, command_id=key, revision=preview["revision"], **options)


def test_two_turns_double_click_and_response_lost_after_session_deletion(app):
    sid, src, first = seed(app)
    second = details(app, sid)
    calls = len(app.transport.sent)
    with pytest.raises(Denied):
        report_preview(app, open_session(app), first)
    request = command(app, sid, first, title="   ")
    revoke_personal_version(app, src["file_id"], src["file_version_id"], "withdraw")
    with ThreadPoolExecutor(2) as pool:
        one, two = pool.map(lambda _: save_report(app, request), range(2))
    assert one == two and one["title"].startswith("分析报告 ")
    with pytest.raises(Conflict):
        save_report(app, dict(request, include_question=True))
    again = save_report(app, dict(request, command_id="again", title=one["title"], include_question=True))
    assert again["report_id"] != one["report_id"]
    assert [r["report_id"] for r in report_list(app)] == [again["report_id"], one["report_id"]]
    child = fork_session(app, sid, "branch", second["answer_id"], True)["session_id"]
    detail = save_report(app, command(app, child, second["answer_id"], "selected", title="  明细  "))
    delete_answer(app, child, second["answer_id"])
    assert report_detail(app, detail["report_id"])["origin"] == "answer_deleted"
    delete_session(app, sid)
    cold = create_app(app.store.root, app.config_dir, transport=app.transport)
    assert save_report(cold, request) == one
    saved = report_detail(cold, one["report_id"])
    assert saved["origin"] == "session_deleted" and saved["answer_id"] == first
    assert "3.2%" in str(saved) and "72 笔" not in str(saved) and "只给退款率" not in str(saved)
    assert saved["content"]["versions"][0]["file_version_id"] == src["file_version_id"]
    assert report_detail(cold, again["report_id"])["content"]["question"] == "只给退款率"
    rid = detail["report_id"]
    table, chart = second["products"]
    assert report_table(cold, rid, table, 71)["rows"] == [["ORD-0072", 0]]
    assert "图中 1 表示已退款" in report_chart(cold, rid, chart)["data"].decode()
    with pytest.raises(Unavailable):
        report_table(cold, one["report_id"], table)
    rename_report(cold, rid, "  改名  ")
    assert report_list(cold, "改名")[0]["title"] == "改名"
    delete_report(cold, rid)
    with pytest.raises(Unavailable):
        report_chart(cold, rid, chart)
    assert len(report_list(cold)) == 2 and len(app.transport.sent) == calls


def test_save_revalidates_preview_and_ignores_undelivered_members(app, monkeypatch):
    sid, _, aid = seed(app)
    second = details(app, sid)
    request = command(app, sid, second["answer_id"])
    table, chart = second["products"]
    with monkeypatch.context() as m:
        def fail(*_):
            raise OSError("write failed")
        m.setattr(_reports, "put_artifact", fail)
        with pytest.raises(ExportFailed):
            save_report(app, request)
    assert report_list(app) == []
    identity = save_report(app, request)["report_id"]
    digest = read_report(app.store, identity)["resources"][chart]
    (app.store.root / "artifacts" / digest[:2] / digest).write_bytes(b"broken")
    assert report_detail(app, identity)["state"] == "partial"
    with pytest.raises(Corrupt):
        report_chart(app, identity, chart)
    assert report_table(app, identity, table)["row_count"] == 72
    original = read_result(app.store, chart)["artifact_sha"]
    (app.store.root / "artifacts" / original[:2] / original).unlink()
    with pytest.raises(Conflict):
        save_report(app, dict(request, command_id="changed"))
    preview = report_preview(app, sid, second["answer_id"])
    assert preview["content"]["redacted"]
    assert [p["ref"] for p in preview["content"]["product_views"]] == [table]
    pending = command(app, sid, aid, "pending")
    commit = _reports.commit_report

    def delete_first(*args):
        delete_session(app, sid)
        return commit(*args)

    monkeypatch.setattr(_reports, "commit_report", delete_first)
    with pytest.raises(Unavailable):
        save_report(app, pending)
    assert len(report_list(app)) == 1


def test_only_files_are_downloads_and_mixed_keeps_text_and_missing_chart(app):
    sid, src, _ = seed(app)
    only = export(app, sid, src["ref"], ["csv", "xlsx"])["answer"]
    assert report_preview(app, sid, only["answer_id"])["reason"] == "files_only"
    assert report_list(app) == []
    app.transport.steps[:] = [
        lambda _: tool("peek", "inspect", kind="source", ref=src["ref"], limit=1),
        lambda _: tool("csv", "run_analysis", mode="export", formats=["csv"],
                       inputs=[{"name": "t", "ref": src["ref"]}]),
        lambda _: final(handoff("共 1,000 笔订单。[[p1]]", {"kind":"text", "block":"b1"},
                                {"kind":"file", "ref":"p1", "format":"csv"},
                                {"kind":"chart", "label":"退款图", "missing":"缺少分组"})),
        lambda body: verdict(*(s["id"] for s in json.loads(body["messages"][-1]["content"])["candidate"]),
                             missing=["退款图尚未交付"]),
    ]
    mixed = submit_request(app, sid, "给总数、CSV 和退款图")
    assert mixed["delivery"] == "partial", mixed
    saved = save_report(app, command(app, sid, mixed["answer_id"]))
    content = report_detail(app, saved["report_id"])["content"]
    assert content["has_files"] and "退款图" in str(content) and "1,000" in str(content)
    assert not content["product_views"] and "SECRET-" not in str(content)
    assert all(item["kind"] != "file" for item in content["items"])
    for fmt in ("md", "html"):
        document = report_export(app, saved["report_id"], fmt)
        assert document["filename"].endswith("." + fmt)
        body = document["data"].decode()
        assert "原答复有缺项" in body and "退款图" in body and "SECRET-" not in body
    before = result_file(app, sid, only["products"][0], "csv", only["answer_id"])
    revoke_personal_version(app, src["file_id"], src["file_version_id"], "withdraw")
    assert result_file(app, sid, only["products"][0], "csv", only["answer_id"])["data"] == before["data"]


def test_text_only_has_no_unselected_question_or_other_rounds(app):
    sid = open_session(app)
    app.transport.steps[:] = [lambda _: final("这是文字答复。<!--claims:none-->")]
    aid = submit_request(app, sid, "私有问题，不进报告")["answer_id"]
    saved = save_report(app, command(app, sid, aid))
    delete_session(app, sid)
    content = report_detail(app, saved["report_id"])["content"]
    assert not content["product_views"] and "这是文字答复" in str(content)
    assert "私有问题" not in str(content) and "question" not in content


def mixed_chart(app, sid, src):
    inputs = [{"name": "t", "ref": src["ref"]}]
    app.transport.steps[:] = [
        lambda _: tool("draw", "run_analysis", mode="python", inputs=inputs,
                       code="emit_table('明细', data('t')[['order_id','refund']].head(3), scope='前三笔'); "
                            "emit_chart('图', table='明细', kind='bar', x='order_id', y='refund', title='订单标记')"),
        lambda _: tool("csv", "run_analysis", mode="export", formats=["csv"], inputs=inputs),
        lambda _: final(handoff("前三笔均为退款订单。[[p1]][[p2]]",
                                {"kind": "table", "ref": "p1", "block": "b1"},
                                {"kind": "chart", "ref": "p2", "chart_kind": "bar", "block": "b1"},
                                {"kind": "file", "ref": "p3", "format": "csv"})),
        lambda body: verdict(*(s["id"] for s in json.loads(body["messages"][-1]["content"])["candidate"])),
    ]
    mixed = submit_request(app, sid, "前三笔的表图和全部原表 CSV")
    assert mixed["delivery"] == "full", mixed
    return mixed["answer_id"]


def test_chart_and_text_survive_without_archiving_the_separate_download(app):
    sid, src, _ = seed(app)
    aid = mixed_chart(app, sid, src)
    preview = report_preview(app, sid, aid)
    assert preview["content"]["has_files"]
    rid = save_report(app, command(app, sid, aid))["report_id"]
    delete_session(app, sid)
    cold = create_app(app.store.root, app.config_dir)
    report = report_detail(cold, rid)
    table, chart = report["content"]["product_views"]
    assert set(read_report(cold.store, rid)["resources"]) == {table["ref"], chart["ref"]}
    assert report_table(cold, rid, table["ref"])["row_count"] == 3
    assert "前三笔均为退款订单" in report_chart(cold, rid, chart["ref"])["data"].decode()
    assert "SECRET-" not in str(report) and "前三笔均为退款订单" in str(report)
