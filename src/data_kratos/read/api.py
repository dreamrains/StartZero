"""授权读面：由当前授权和运行／正式记录生成客户端读面。各客户端共用同一内容。"""

from __future__ import annotations

from data_kratos.contracts.errors import KratosError, Unavailable
from data_kratos.evidence.read_api import (answer_usage, answer_view, download, read_members, request_answer_view,
                                          session_answers as _session_answers)
from data_kratos.read import _reproduction
from data_kratos.read._report_export import report_export
from data_kratos.read._reports import report_source, report_chart, report_detail, report_list, report_preview, report_table
from data_kratos.read._files import file_page, session_files
from data_kratos.sources.read_api import check_read_access, inspect_version, list_sources, personal_files, preview_file_version
from data_kratos.storage.api import (list_projects, list_sessions, read_attempt, read_card, read_events,
                                     require_live_session, session_turn_records)

__all__ = ["report_export", "report_source", "report_chart", "report_detail", "report_list", "report_preview", "report_table",
           "session_sources", "source_detail", "result_file", "result_view", "read_run", "session_events",
           "read_answer", "request_answer", "session_answers", "pending_card", "personal_file_list",
           "personal_file_preview", "file_page", "session_files", "sessions", "session_turns", "projects",
           "reproduction_file", "read_answer_usage"]

STAGES = ("queued", "processing", "computing", "computed", "execution_failed", "exporting", "exported",
          "export_partial", "export_failed", "awaiting_confirmation",
          "reviewing", "review_failed", "committed", "stopped", "cancelled", "failed", "superseded")


def sessions(app) -> list[dict]:
    return list_sessions(app.store)


def projects(app) -> list[dict]:
    return list_projects(app.store)


def session_turns(app, session_id: str) -> list[dict]:
    """List durable request identities and their latest public status, including pending cards."""
    require_live_session(app.store, session_id)
    inherited = _session_answers(app.store, session_id, -1, inherited=True)
    local, positions, inputs, revisions = session_turn_records(app.store, session_id, inherited)
    turns = [
        {**answer, "session_id": session_id, "state": "committed", "stage": "committed",
         "inherited": True, "card": None, "queue_position": None, "queue_editable": False,
         "answer_revision": revisions[answer["session_id"]],
         "inputs": [item for item in inputs.get(answer["attempt_id"], []) if item["state"] == "applied"]}
        for answer in inherited
    ]
    for attempt, question, asked_at in local:
        run = _run_view(attempt)
        editable = run["state"] == "queued" and attempt["number"] == 1 and not attempt["facts"].get("resume")
        turns.append({**run, "question": question, "asked_at": asked_at, "answer_revision": revisions[session_id],
                      "queue_position": positions.get(run["attempt_id"]) if run["state"] == "queued" else None,
                      "queue_editable": editable,
                      "inputs": inputs.get(run["attempt_id"], []),
                      "card": _pending_card(app, attempt) if run["state"] == "awaiting_confirmation" else None})
    return turns


def session_sources(app, session_id: str) -> list[dict]:
    return list_sources(app.store, session_id)


def source_detail(app, session_id: str, ref: str, limit: int | None = None, offset: int = 0) -> dict:
    return inspect_version(app.store, session_id, ref, limit, offset)[0]


def personal_file_list(app) -> list[dict]:
    return personal_files(app.store)


def personal_file_preview(app, file_id: str, file_version_id: str, worksheet: str | None = None,
                          limit: int = 10) -> dict:
    return preview_file_version(app.store, file_id, file_version_id, worksheet, limit)


def result_file(app, session_id: str, ref: str, fmt: str, answer_id: str | None = None) -> dict:
    """实际文件只经这一处授权读面取得；旧链接或文件引用只负责定位。"""
    require_live_session(app.store, session_id)
    return download(app.store, session_id, ref, fmt, answer_id)


def result_view(app, session_id: str, ref: str, offset: int = 0, limit: int | None = None) -> dict:
    require_live_session(app.store, session_id)
    return read_members(app.store, session_id, ref, offset, limit)


def reproduction_file(app, session_id, answer_id, selected=None, include_files=False):
    return _reproduction.build(app.store, session_id, answer_id, selected, include_files)


def read_answer_usage(app, session_id, answer_id):
    return answer_usage(app.store, session_id, answer_id)


def read_run(app, attempt_id: str) -> dict:
    """固定步骤进度：由持久状态与已登记事实投影，通知只负责刷新。"""
    attempt = read_attempt(app.store, attempt_id)
    if attempt is None:
        raise Unavailable(f"尝试不存在：{attempt_id}")
    require_live_session(app.store, attempt["session_id"])
    return _run_view(attempt)


def _run_view(attempt: dict) -> dict:
    facts = attempt["facts"]
    review = facts.get("review") or {}
    return {"attempt_id": attempt["attempt_id"], "request_id": attempt["request_id"], "session_id": attempt["session_id"],
            "state": attempt["state"], "stage": stage_of(attempt), "stop_reason": attempt["stop_reason"],
            "executions": facts["executions"], "dispatches": len(facts["dispatches"]),
            "answer_id": facts.get("answer_id"), "delivery": facts.get("delivery"),
            "card_id": facts.get("card_id"), "review": review.get("state"), "budget": attempt["budget"]}


def stage_of(attempt: dict) -> str:
    state, facts = attempt["state"], attempt["facts"]
    if state in ("queued", "awaiting_confirmation", "committed", "cancelled", "failed", "stopped",
                 "superseded"):
        return state
    if facts.get("computing"):
        return "computing"
    if facts.get("exporting"):
        return "exporting"
    review = facts.get("review") or {}
    if review.get("state") == "running":
        return "reviewing"
    if review.get("state") in ("failed", "unavailable"):
        return "review_failed"
    if review.get("state") in ("passed", "partial"):
        return "processing"
    last = facts.get("last_execution")
    if last == "completed":
        return "computed"
    if last:
        return "execution_failed"
    return "processing"


def read_answer(app, session_id: str, answer_id: str) -> dict:
    require_live_session(app.store, session_id)
    return answer_view(app.store, session_id, answer_id)


def request_answer(app, session_id: str, request_id: str) -> dict | None:
    require_live_session(app.store, session_id)
    return request_answer_view(app.store, session_id, request_id)


def session_answers(app, session_id: str) -> list[dict]:
    return _session_answers(app.store, session_id)


def pending_card(app, attempt_id: str) -> dict | None:
    """仍待答的卡的公开内容：题目、选项与绑定的来源版；没有待答卡时为 None。

    卡上的题目与选项是模型据数据写的。绑定的来源版已撤销读取时不再披露它们，只给卡身份、真实状态与原因。
    """
    attempt = read_attempt(app.store, attempt_id)
    if attempt is None:
        raise Unavailable(f"尝试不存在：{attempt_id}")
    require_live_session(app.store, attempt["session_id"])
    return _pending_card(app, attempt)


def _pending_card(app, attempt: dict) -> dict | None:
    card_id = attempt["facts"].get("card_id")
    card = read_card(app.store, card_id) if card_id else None
    if card is None or card["state"] != "pending":
        return None
    return {**card_public(app, card, attempt["session_id"]), "attempt_id": card["attempt_id"],
            "request_id": card["request_id"], "created_at": card["created_at"]}


def card_public(app, card: dict, session_id: str) -> dict:
    """卡按绑定来源的当前授权给出的公开内容：仍可读时是题目、选项与来源引用，否则是定位信息与不可用原因。"""
    try:
        for binding in card["bindings"]:
            check_read_access(app.store, session_id, binding["source_id"])
    except KratosError as error:
        return {"card_id": card["card_id"], "available": False,
                "reason": getattr(error, "reason", None) or "unavailable"}
    return {"card_id": card["card_id"], "available": True, "questions": card["questions"],
            "subjects": [item["ref"] for item in card["bindings"]]}


def session_events(app, session_id: str, after_seq: int = 0) -> list[dict]:
    events = read_events(app.store, session_id, after_seq)
    for event in events:
        if event["kind"] != "confirmation_required":
            continue
        payload = event["payload"]
        card = read_card(app.store, payload["card_id"])
        if not card or not card_public(app, card, session_id)["available"]:
            event["payload"] = {"card_id": payload["card_id"], "available": False}
    return events
