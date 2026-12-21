"""会话运行的公开入口：请求、确认、取消、来源命令，以及委托 ``llm.api`` 的配置命令。"""

from __future__ import annotations

import sqlite3
from time import time

from data_kratos.contracts.clock import now
from data_kratos.contracts.errors import Denied, Invalid, KratosError, Unavailable
from data_kratos.contracts.ids import new_id
from data_kratos.llm.api import settings_status, test_and_save
from data_kratos.runtime import _run
from data_kratos.runtime._reports import delete_report, rename_report, save_report
from data_kratos.runtime._run import Budget, latest, start, summary
from data_kratos.sources.api import (confirm_description, introduce, query_snapshot, remove, replace_version, revoke_access,
                                     revoke_version, select_sheet, start_import, upload)
from data_kratos.storage.api import (answer_card, append_event, cancel_card, count_sessions, create_session, list_requests,
                                     read_attempt, read_card, read_request, require_live_session, supersede_card, unfinished_run_sessions,
                                     update_attempt, write_run_input)
from data_kratos.storage.api import remove_project as store_remove_project, reorder_queued_run
from data_kratos.storage.api import assign_project as store_assign_project, create_project as store_create_project
from data_kratos.storage.api import rename_session as store_rename_session
from data_kratos.storage.api import delete_answer as store_delete_answer, delete_session as store_delete_session, fork_session as store_fork_session
from data_kratos.storage.api import (edit_queued_run as store_edit_queued, prioritize_queued_run as store_prioritize,
                                     retrieve_run_input as store_retrieve_input)

__all__ = ["delete_report", "rename_report", "save_report", "Budget", "app_status", "get_settings_status", "test_and_save_settings", "set_execution_settings", "open_session",
           "fork_session", "rename_session", "delete_session", "delete_answer", "delete_personal_version", "check_session", "query_source_sqlite",
           "submit_request", "start_request", "request_state", "read_request_state", "session_unanswered", "cancel_attempt",
           "add_run_input", "take_run_input", "edit_queued_request", "prioritize_request", "cancel_session_attempt",
           "answer_confirmation", "resume_confirmation",
           "upload_source", "replace_source_version", "revoke_source", "confirm_source_description",
           "start_source_import", "select_source_sheet", "create_project", "assign_project", "remove_project", "reorder_request",
           "introduce_source", "remove_source_binding", "revoke_personal_version", "recover_pending_resumes"]


def app_status(app) -> dict:
    return {"data_dir": str(app.store.root), "sessions": count_sessions(app.store)}


def get_settings_status(app) -> dict:
    return {**settings_status(app.config_dir, app.legacy_env, env_file=app.env_file),
            "python_enabled": app.python_enabled()}


def set_execution_settings(app, body: dict) -> dict:
    if set(body) != {"python_enabled"} or type(body["python_enabled"]) is not bool:
        raise Invalid("python_enabled 须为布尔值", ["python_enabled"])
    try:
        app.set_python_enabled(body["python_enabled"])
    except OSError as error:
        raise Unavailable("无法保存本机执行设置") from error
    return get_settings_status(app)


def test_and_save_settings(app, draft: dict) -> tuple[bool, str, dict]:
    ok, message, _ = test_and_save(app.config_dir, draft, app.transport)
    return ok, message, get_settings_status(app)


def open_session(app, project_id: str | None = None, command_id: str | None = None) -> str:
    if project_id is not None:
        _nonblank(project_id, "project_id", "项目身份须为非空文本")
    if project_id is not None or command_id is not None:
        _project_command_id(command_id)
    return create_session(app.store, project_id, command_id)


def fork_session(app, session_id: str, command_id: str, answer_id: str, include_answer: bool) -> dict:
    _nonblank(command_id, "command_id", "分支操作需要命令身份")
    _nonblank(answer_id, "answer_id", "分支操作需要正式答复身份")
    if not isinstance(include_answer, bool):
        raise Invalid("分支操作需要明确是否包含所选轮次", ["include_answer"])
    return store_fork_session(app.store, session_id, answer_id, include_answer, command_id)


def rename_session(app, session_id: str, title: str) -> dict:
    _nonblank(title, "title", "会话名称不能为空")
    title = title.strip()
    store_rename_session(app.store, session_id, title)
    return {"session_id": session_id, "title": title}


def delete_session(app, session_id: str) -> dict:
    for attempt_id in store_delete_session(app.store, session_id):
        _run.complete(attempt_id)
    return {"session_id": session_id, "deleted": True}


def check_session(app, session_id: str) -> None:
    require_live_session(app.store, session_id)


def create_project(app, command_id: str, name: str) -> dict:
    _project_command_id(command_id)
    if not isinstance(name, str) or not name.strip():
        raise Invalid("项目名称须为非空文本", ["name"])
    return store_create_project(app.store, command_id, name.strip())


def remove_project(app, command_id: str, project_id: str) -> dict:
    _project_command_id(command_id)
    _nonblank(project_id, "project_id", "项目身份须为非空文本")
    return store_remove_project(app.store, command_id, project_id)


def assign_project(app, session_id: str, command_id: str, project_id: str | None,
                   expected_project_id: str | None) -> dict:
    _project_command_id(command_id)
    for field, value in (("project_id", project_id), ("expected_project_id", expected_project_id)):
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise Invalid("项目身份须为非空文本或 null", [field])
    return store_assign_project(app.store, command_id, session_id, project_id, expected_project_id)


def _project_command_id(command_id: str) -> None:
    if not isinstance(command_id, str) or not command_id.strip():
        raise Invalid("项目操作需要命令身份", ["command_id"])


def _claim(app, session_id, question, attachments, request_id) -> dict:
    """受理请求并在本进程登记等待者。"""
    if not session_id:
        raise Invalid("提交原问需要会话身份", ["session_id"])
    request_id = request_id or new_id("request")
    request = {"request_id": request_id, "question": question, "attachments": list(attachments or [])}
    with _run.request_lock(request_id):
        attempt, claimed = start(app, session_id, request)
        if claimed:
            _run.track(attempt["attempt_id"])
    return attempt


def submit_request(app, session_id: str, question: str, attachments: list[dict] | None = None,
                   request_id: str | None = None) -> dict:
    """登记并同步运行到终态。并发同键重送只运行一次：后到的读回同一尝试及其状态；同身份异输入冲突。"""
    attempt = _claim(app, session_id, question, attachments, request_id)
    if attempt["state"] == "queued":
        _wake(app, session_id)
    return _run.readback(app, attempt)


def start_request(app, session_id: str, question: str, attachments: list[dict] | None = None,
                  request_id: str | None = None) -> dict:
    """登记后立即返回，运行在后台线程进行；进度与结果按身份读回。"""
    attempt = _claim(app, session_id, question, attachments, request_id)
    if attempt["state"] == "queued":
        _wake(app, session_id)
    return {"request_id": attempt["request_id"], "attempt_id": attempt["attempt_id"], "state": attempt["state"]}


def request_state(app, request_id: str) -> dict:
    """请求及其当前尝试的状态；通知丢失或断线后从这里读回同一身份。"""
    try:
        request = read_request(app.store, request_id)
        if request is None:
            raise Unavailable(f"请求不存在：{request_id}")
        check_session(app, request["session_id"])
    except sqlite3.Error:
        return _run.unconfirmed(request_id)
    return summary(app, request_id, request=request)


def read_request_state(app, request_id: str) -> dict:
    """请求记录及其当前尝试的运行状态与内部事实。"""
    request = read_request(app.store, request_id)
    if request is None:
        raise KratosError(f"请求不存在：{request_id}")
    check_session(app, request["session_id"])
    state = summary(app, request_id, request=request)
    return {**request, "run": state,
            "attempt": read_attempt(app.store, state["attempt_id"]) if state["attempt_id"] else None}


TERMINAL = ("cancelled", "stopped", "failed", "superseded")


def session_unanswered(app, session_id: str) -> list[dict]:
    """已结束且没有正式答复的原请求，供页面按实际终态冷读。"""
    ended = []
    for request in list_requests(app.store, session_id):
        attempt = latest(app, request["request_id"])
        if attempt and attempt["state"] in TERMINAL and not attempt["facts"].get("answer_id"):
            ended.append({"request_id": request["request_id"], "question": request["question"],
                          "asked_at": request["created_at"], "state": attempt["state"], "stop_reason": attempt["stop_reason"]})
    return ended


def add_run_input(app, session_id: str, attempt_id: str, input_id: str, text: str) -> dict:
    _nonblank(input_id, "input_id", "补充需要消息身份")
    _nonblank(text, "text", "补充须为非空文本")
    return write_run_input(app.store, session_id, attempt_id, input_id, text)


def take_run_input(app, session_id: str, attempt_id: str, input_id: str) -> dict:
    return store_retrieve_input(app.store, session_id, attempt_id, input_id)


def edit_queued_request(app, session_id: str, attempt_id: str, expected: str, question: str) -> dict:
    _nonblank(expected, "expected_question", "编辑需要原问题文本")
    _nonblank(question, "question", "问题须为非空文本")
    return store_edit_queued(app.store, session_id, attempt_id, expected, question)


def reorder_request(app, session_id: str, attempt_id: str, command_id: str,
                    expected: list[str], position: int) -> dict:
    _nonblank(command_id, "command_id", "调整排队顺序需要命令身份")
    if (not isinstance(expected, list) or not all(isinstance(i, str) and i for i in expected)
            or len(set(expected)) != len(expected) or attempt_id not in expected):
        raise Invalid("需要调整前的完整排队顺序", ["expected"])
    if type(position) is not int or not 1 <= position <= len(expected):
        raise Invalid("排队位置超出范围", ["position"])
    return reorder_queued_run(app.store, session_id, attempt_id, command_id, expected, position)


def prioritize_request(app, session_id: str, attempt_id: str, command_id: str) -> dict:
    _nonblank(command_id, "command_id", "立即发送需要命令身份")
    receipt = store_prioritize(app.store, session_id, attempt_id, command_id)
    _wake(app, session_id)
    return receipt


def cancel_session_attempt(app, session_id: str, attempt_id: str) -> dict:
    attempt = read_attempt(app.store, attempt_id)
    if attempt is None or attempt["session_id"] != session_id:
        raise Unavailable("当前会话没有该尝试")
    return cancel_attempt(app, attempt_id)


def _nonblank(value, field: str, detail: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise Invalid(detail, [field])


CARD_REASONS = {
    "revoked": "卡绑定的来源已撤销读取，不能按原绑定继续",
    "source_version_changed": "卡绑定的来源已换到新版本，旧卡不能用于新版；要按当前版本继续请明确选择",
    "source_version_current": "原来源绑定已恢复，请按原卡提交答复",
    "attempt_not_awaiting": "这张卡所属的尝试已不在等待确认",
}


def cancel_attempt(app, attempt_id: str) -> dict:
    """针对明确的尝试取消。已有正式提交则返回同一答复身份；否则经存储写唯一生效的取消状态。

    取消状态持久生效后，在途的模型传输和本地 Python 执行按信号中止，其回报仍归原尝试。
    """
    attempt = read_attempt(app.store, attempt_id)
    if attempt is None:
        raise Unavailable(f"尝试不存在：{attempt_id}")
    check_session(app, attempt["session_id"])
    if attempt["state"] in ("committed", *TERMINAL):
        return {"attempt_id": attempt_id, "state": attempt["state"], "applied": False,
                "answer_id": attempt["facts"].get("answer_id")}
    outcome = update_attempt(app.store, attempt_id,
                             {"state": "cancelled", "stop_reason": "cancelled", "finished_at": now()},
                             expected_state=("queued", "running", "awaiting_confirmation", "drafted", "committing"))
    if outcome == "applied":
        append_event(app.store, attempt["session_id"], attempt_id, "progress", {"stage": "cancelled"})
        cancel_card(app.store, attempt_id)
        if attempt["state"] == "queued":
            _run.complete(attempt_id)
    current = read_attempt(app.store, attempt_id)
    return {"attempt_id": attempt_id, "state": current["state"], "applied": outcome == "applied",
            "answer_id": current["facts"].get("answer_id")}


def answer_confirmation(app, session_id: str, card_id: str, answers: list, adopt_current: bool = False) -> dict:
    """对明确的待答卡提交答复并同步续跑到终态或下一次待答。

    同一答复重送读回原状态，冲突答复不覆盖已保存的选择；合法答复只让原尝试恢复一次。
    卡绑定的来源已换版时，只有用户明确选择按当前版本继续（``adopt_current``）才在同一请求下另开尝试。
    """
    return _answer(app, session_id, card_id, answers, adopt_current, _run_now)


def resume_confirmation(app, session_id: str, card_id: str, answers: list, adopt_current: bool = False) -> dict:
    """同一入口的异步形式：答复落库后立即返回，续跑在后台进行，结果按身份读回。"""
    return _answer(app, session_id, card_id, answers, adopt_current, _run_later)


def _answer(app, session_id, card_id, answers, adopt_current, run) -> dict:
    if type(adopt_current) is not bool:
        raise Invalid("adopt_current 须为布尔值", ["adopt_current"])
    card = read_card(app.store, card_id)
    if card is None:
        raise Unavailable(f"确认卡不存在：{card_id}")
    if card["session_id"] != session_id:
        raise Denied("other_session", "该确认卡属于其他会话")
    reply = _reply(card, answers)
    outcome = answer_card(app.store, card_id, reply)
    if outcome.get("reason") == "source_version_changed" and adopt_current:
        successor = _run.successor(app, card, reply)
        outcome = supersede_card(app.store, card_id, reply, successor)
        if outcome["applied"]:
            return run(app, successor)
    if outcome.get("reason"):
        raise Denied(outcome["reason"], CARD_REASONS.get(outcome["reason"], outcome["reason"]))
    if not outcome["applied"]:  # 同一答复重送，或卡已关闭：读回原状态
        return summary(app, card["request_id"])
    return run(app, read_attempt(app.store, card["attempt_id"]))


def _run_now(app, attempt) -> dict:
    _start_resume(app, attempt)
    return _run.readback(app, attempt)


def _run_later(app, attempt) -> dict:
    _start_resume(app, attempt)
    return {"request_id": attempt["request_id"], "attempt_id": attempt["attempt_id"], "state": "queued"}


def _start_resume(app, attempt):
    _run.track(attempt["attempt_id"])
    _wake(app, attempt["session_id"])


def _wake(app, session_id: str):
    _run.wake(app, session_id, lambda: time())


def recover_pending_resumes(app) -> None:
    """恢复持久队列及已受理但尚未领取的答卡。"""
    for session_id in unfinished_run_sessions(app.store):
        _wake(app, session_id)


def _reply(card: dict, answers) -> dict:
    """Verify complete responses by question ID and preserve the user's original text."""
    if not isinstance(answers, list):
        raise Invalid("answers 须为列表", ["answers"])
    given = {}
    for index, item in enumerate(answers):
        if (not isinstance(item, dict) or not isinstance(item.get("id"), str)
                or set(item) - {"id", "option_id", "option_ids", "text"}):
            raise Invalid("每项答复须含题位 id，并按题型填写选项或原话", ["answers", index])
        if item["id"] in given:
            raise Invalid(f"同一题重复答复：{item['id']}", ["answers", index])
        given[item["id"]] = item
    reply = []
    for question in card["questions"]:
        item = given.pop(question["id"], None)
        if item is None:
            raise Invalid(f"缺少对题 {question['id']} 的答复", ["answers"])
        reply.append(_reply_item(question, item))
    if given:
        raise Invalid(f"答复里有不存在的题位：{', '.join(given)}", ["answers"])
    return {"answers": reply}


def _reply_item(question: dict, item: dict) -> dict:
    identity = question["id"]
    path = ["answers", identity]
    kind = question.get("kind", "single")
    text = item.get("text")
    if text is not None and (not isinstance(text, str) or not text.strip()):
        raise Invalid(f"题 {identity} 的自由回复须为非空文本", path)
    allowed = {option["id"] for option in question["options"]}
    if kind == "multi":
        options = item.get("option_ids")
        if ("option_id" in item or not isinstance(options, list) or (not options and text is None)
                or any(not isinstance(value, str) or value not in allowed for value in options)
                or len(set(options)) != len(options)):
            raise Invalid(f"题 {identity} 需要本题的非重复选项或自由回复", path)
        return {"id": identity, "option_ids": options, **({"text": text} if text is not None else {})}
    option = item.get("option_id")
    if "option_ids" not in item:
        if option is None and text is not None:
            return {"id": identity, "text": text}
        if kind == "single" and isinstance(option, str) and option in allowed and text is None:
            return {"id": identity, "option_id": option}
    raise Invalid(f"题 {identity} 的答复不符合题型或没有匹配选项", path)


def upload_source(app, session_id: str, filename: str, data: bytes) -> dict:
    return upload(app.store, session_id, filename, data)


def start_source_import(app, session_id: str, filename: str, data: bytes, command_id: str | None = None, *,
                        replace_name: str | None = None, expected_version: int | None = None,
                        encoding: str | None = None, delimiter: str | None = None) -> dict:
    return start_import(app.store, session_id, filename, data, command_id, replace_name=replace_name,
                        expected_version=expected_version, encoding=encoding, delimiter=delimiter)


def select_source_sheet(app, session_id: str, ticket_id: str, worksheet: str | None) -> dict:
    return select_sheet(app.store, session_id, ticket_id, worksheet)


def query_source_sqlite(app, session_id: str, ref: str, payload: dict) -> dict:
    return query_snapshot(app.store, session_id, ref, payload.get("sql"), payload.get("parameters", []),
                          payload.get("name"), payload.get("command_id"),
                          **{key: payload[key] for key in ("expected_version", "max_rows", "timeout") if key in payload})


def replace_source_version(app, session_id: str, name: str, filename: str, data: bytes,
                           expected_version: int | None = None) -> dict:
    return replace_version(app.store, session_id, name, filename, data, expected_version)


def revoke_source(app, session_id: str, ref: str) -> dict:
    return revoke_access(app.store, session_id, ref)


def introduce_source(app, session_id: str, payload: dict) -> dict:
    return introduce(app.store, session_id, payload.get("file_id"), payload.get("file_version_id"),
                     payload.get("worksheet"), payload.get("command_id"))


def remove_source_binding(app, session_id: str, source_id: str, command_id: str) -> dict:
    return remove(app.store, session_id, source_id, command_id)


def delete_answer(app, session_id: str, answer_id: str) -> dict:
    return store_delete_answer(app.store, session_id, answer_id)


def delete_personal_version(app, file_id: str, file_version_id: str, command_id: str) -> dict:
    return revoke_version(app.store, file_id, file_version_id, command_id, delete=True)


def revoke_personal_version(app, file_id: str, file_version_id: str, command_id: str) -> dict:
    return revoke_version(app.store, file_id, file_version_id, command_id)


def confirm_source_description(app, session_id: str, ref: str, expected_revision: int, form: dict) -> dict:
    return confirm_description(app.store, session_id, ref, expected_revision, form)
