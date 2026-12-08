"""发布与提交：按事实路由直答或一次审核，经唯一提交入口持久化后再通知。

每条请求至多一次语义审核派发。审核不可用时开放正文留内部，只交已登记且仍可读的产物。
"""

from __future__ import annotations

import sqlite3
from time import time

from data_kratos.contracts.citations import with_refs
from data_kratos.contracts.clock import now
from data_kratos.contracts.codec import encode
from data_kratos.contracts.errors import Conflict, KratosError
from data_kratos.contracts.ids import new_id
from data_kratos.llm.api import ModelRequest, ResolvedConfig, assess_capacity, stream_request
from data_kratos.publication.api import (NO_REVIEW, apply_verdict, compose, direct_delivery, parse_verdict,
                                        prepare_candidate, product_only, resolve_delivery, review_messages)
from data_kratos.read.api import file_page
from data_kratos.runtime import _loop, _run
from data_kratos.storage.api import (append_event, commit_answer, count_model_calls, put_artifact,
                                     read_attempt, read_request_answer, update_attempt, write_model_call)

REVIEW_UNAVAILABLE = "计算已完成，分析审核未完成。以下为本次实际执行并登记的结果；未经审核的答复正文未发布。"
DRAFT_EMPTY = "模型未给出答复正文。以下为本次实际执行并登记的计算结果。"
FILE_REVIEW_UNAVAILABLE = "文件审核未完成，无法确认文件与本次请求相符，未提供下载。"
LATE_REVIEW = "审核回报在整轮运行时间用尽后到达，只归原尝试的内部记录，不进入提交"
FACT_KEYS = ("calls", "executions", "exports", "data_seen", "dispatches", "candidate", "review", "computing",
             "last_execution", "deadline_epoch", "reused", "carried", "config", "descriptions", "late_results", "file_pages")


def _prepare(app, attempt: dict) -> dict:
    session_id = attempt["session_id"]
    verified = []
    for fact in attempt["facts"].get("file_pages", []):
        try:
            page = file_page(app, session_id, fact["ref"], fact["offset"], fact["returned_chars"], fact["sha256"])
        except KratosError:
            continue
        if page["returned_chars"] == fact["returned_chars"]:
            verified.append(page)
    return prepare_candidate(app.store, session_id, attempt, verified)


def publish(app, attempt: dict, config: ResolvedConfig) -> dict:
    """内部候选到正式答复：按实际取证和模型声明决定直提或派发一次审核。"""
    attempt_id = attempt["attempt_id"]
    store = app.store
    prepared, facts = _prepare(app, attempt), attempt["facts"]
    if not prepared["blocks"] and not prepared["file_only"]:
        if not prepared["needs_audit"] and prepared["items"]:
            facts["review"] = NO_REVIEW
            return _commit(app, attempt, prepared, compose(store, direct_delivery(prepared), prepared, "complete", NO_REVIEW))
        if not prepared["deliverable"]:
            return _loop._close(app, attempt, "failed", "empty_draft", "模型返回了空的终稿")
        facts["review"] = NO_REVIEW
        return _commit(app, attempt, prepared,
                       compose(store, product_only(prepared, DRAFT_EMPTY), prepared, "draft_empty", NO_REVIEW))
    if not prepared["needs_audit"]:
        facts["review"] = NO_REVIEW
        return _commit(app, attempt, prepared, compose(store, direct_delivery(prepared), prepared, "complete", NO_REVIEW))
    verdict, review = _review(app, attempt, prepared, config)
    if _run.is_cancelled(app, attempt_id):  # 迟到的审核回报按原尝试记录，但不取得提交资格
        if review.get("call_id"):  # 已发出的审核：中止留在原尝试的审核记录里
            facts["review"] = review
            _save(app, attempt)
        return _loop._close(app, attempt, "cancelled", "cancelled", update=False)
    delivery = None if verdict is None else apply_verdict(prepared, verdict)
    if delivery is None and verdict is not None:
        review = {**review, "state": "unavailable", "reason": "裁决没有覆盖全部候选块"}
    facts["review"] = review
    _save(app, attempt)
    if review.get("hard_stop"):  # 余量在派发前用尽，或裁决在截止后才到：按原尝试记账后走停止出口
        return _loop._close(app, attempt, "stopped", review["reason"], review.get("detail", ""))
    if delivery is None:
        reason = review.get("reason") or review["state"]
        _emit(app, attempt, "progress", {"stage": "review_failed", "reason": reason})
        if not prepared["deliverable"]:
            return _loop._close(app, attempt, "failed", "review_unavailable", reason)
        note = FILE_REVIEW_UNAVAILABLE if prepared["file_only"] else REVIEW_UNAVAILABLE
        return _commit(app, attempt, prepared, compose(store,
            product_only(prepared, note), prepared, "review_incomplete", review), "review_unavailable")
    return _commit(app, attempt, prepared,
                   compose(store, delivery, prepared, "complete", {**review, "withheld": delivery["withheld"]}))


def stopped(app, attempt: dict, reason: str | None) -> bool:
    """硬停后的有限交付：只用停止前已登记、仍有读权的产物，开放正文留内部。没有适格产物时不提交。"""
    prepared = _prepare(app, attempt)
    if not prepared["deliverable"]:
        return False
    note = f"运行已停止（{reason}）。以下为停止前已登记并可核验的计算结果，分析未完成。"
    if prepared["file_only"]:
        note = f"运行已停止（{reason}）。{FILE_REVIEW_UNAVAILABLE}"
    attempt["facts"].setdefault("review", NO_REVIEW)  # 已有的审核记录（未派发、迟到回报）留在尝试里
    composed = compose(app.store, product_only(prepared, note), prepared, "stopped", NO_REVIEW)
    return _commit(app, attempt, prepared, composed, reason)["state"] == "committed"


def _review(app, attempt: dict, prepared: dict, config: ResolvedConfig):
    """派发一次审核并记录物理调用，沿请求固定的配置。返回 (裁决或 None, 审核记录)。"""
    store, session_id, attempt_id, request_id = (app.store, attempt["session_id"], attempt["attempt_id"],
                                                 attempt["request_id"])
    facts, budget = attempt["facts"], attempt["budget"]
    used = count_model_calls(store, session_id, request_id)
    left = budget["max_calls"] - used
    exhausted = _run.exhausted(attempt, left, facts["deadline_epoch"] - time())
    if exhausted:
        return None, {"state": "not_dispatched", "call_id": None, "reason": exhausted[0], "hard_stop": True,
                      "detail": f"整轮余量不足以派发审核：{exhausted[1]}"}
    hook = app.hooks.get("before_review")
    if hook:
        hook(attempt)
    if _run.is_cancelled(app, attempt_id):
        return None, {"state": "not_dispatched", "call_id": None, "reason": "cancelled"}
    if hook or facts.get("file_pages"):
        prepared.update(_prepare(app, attempt))
    messages = review_messages(store, session_id, prepared, attempt)
    effort, max_tokens = config.effective_reasoning("review"), config.output_limit("review")
    capacity = assess_capacity(config, messages, None, effort, max_tokens)
    if capacity["decision"] != "ok":
        return None, {"state": "not_dispatched", "call_id": None, "reason": capacity["decision"],
                      "detail": capacity.get("reason") or f"审核输入 {capacity['input_tokens']} token，可容纳上限 {capacity['limit']}"}
    facts["review"] = {"state": "running", "call_id": None}
    _save(app, attempt)
    _emit(app, attempt, "progress", {"stage": "reviewing"})
    if _run.is_cancelled(app, attempt_id):  # 取消先生效：审核派发为零
        return None, {"state": "not_dispatched", "call_id": None, "reason": "cancelled"}
    exhausted = _run.exhausted(attempt, left, facts["deadline_epoch"] - time())
    if exhausted:  # 审核准备完成、实际派发前余量已用尽：零派发，走停止出口
        return None, {"state": "not_dispatched", "call_id": None, "reason": exhausted[0], "hard_stop": True,
                      "detail": f"审核准备完成时整轮余量已用尽：{exhausted[1]}"}
    started = now()
    reply = stream_request(ModelRequest("review", max_tokens, messages, effort, None), config, app.transport,
                           lambda: time() >= facts["deadline_epoch"] or _run.is_cancelled(app, attempt_id))
    call_id = new_id("call")
    write_model_call(store, {
        "call_id": call_id, "session_id": session_id, "attempt_id": attempt_id, "request_id": request_id,
        "purpose": "review", "step": used + 1, "config_version": config.config_version,
        "credential_version": config.credential_version, "wire": reply.wire.as_dict(),
        "request_sha": put_artifact(store, encode({"messages": messages})), "termination": reply.termination,
        "usage": reply.usage, "returned_model": reply.returned_model, "upstream_id": reply.upstream_id,
        "detail": reply.detail, "capacity": capacity, "reply": {"text": reply.text, "calls": []},
        "started_at": started, "finished_at": now()})
    facts["dispatches"].append(call_id)
    review = {"call_id": call_id, "termination": reply.termination}
    if time() >= facts["deadline_epoch"]:
        if reply.termination == "cancelled":
            return None, {**review, "state": "failed", "reason": "budget_exhausted", "hard_stop": True,
                          "detail": "整轮运行时间用尽，已中止在途审核传输"}
        return None, {**review, "state": "late", "reason": "budget_exhausted", "hard_stop": True, "detail": LATE_REVIEW}
    if not reply.ok:
        return None, {**review, "state": "failed", "reason": reply.detail or reply.termination}
    verdict = parse_verdict(reply.text)
    if verdict is None:
        return None, {**review, "state": "unavailable", "reason": "审核回复里没有可解析的完整裁决"}
    return verdict, {**review, "state": "passed"}


def _commit(app, attempt: dict, prepared: dict, composed: dict, reason: str | None = None) -> dict:
    """先持久化再通知。前置条件已变时按当前状态重新裁决，授权收窄沿同次审核基准。"""
    store, session_id, attempt_id, request_id = (app.store, attempt["session_id"], attempt["attempt_id"],
                                                 attempt["request_id"])
    facts = attempt["facts"]
    answer_id = facts.get("answer_id") or new_id("answer")  # 重核沿用同一身份
    state = None
    for _ in range(3):
        if _loop._set_state(app, attempt, "committing") != "applied":
            break
        hook = app.hooks.get("before_commit")
        if hook:
            hook(attempt)
        composed, sources = resolve_delivery(store, session_id, composed)
        answer = {
            "answer_id": answer_id, "request_id": request_id,
            "attempt_id": attempt_id, "session_id": session_id, "status": composed["status"],
            "delivery": composed["delivery"], "blocks": composed["blocks"], "notes": composed["notes"],
            "products": composed["products"], "review": composed["review"],
            "source_ids": sources,
            "facts": {**{key: facts.get(key) for key in FACT_KEYS}, "delivery_items": composed["delivery_items"]},
            "history": _history_text(composed, prepared), "created_at": now()}
        try:
            state = commit_answer(store, answer, "committing")
        except Conflict:
            state = "exists"  # 同一请求已有另一份正式答复：不覆盖
        except (KratosError, sqlite3.Error) as error:
            if _persisted(store, request_id) is None:
                return _loop._close(app, attempt, "failed", "commit_failed", f"{type(error).__name__}: {error}")
            state = "exists"  # 写入回执缺失，按请求身份查到持久记录
        if state != "changed":
            break
        current = read_attempt(store, attempt_id)
        if current["state"] != "committing":
            return _loop._close(app, current, current["state"], current["stop_reason"], update=False)
    if state != "applied" and state != "exists":
        if state == "changed":
            return _loop._close(app, attempt, "failed", "commit_precondition_changed", "提交期间授权反复变化")
        current = read_attempt(store, attempt_id)
        return _loop._close(app, current, current["state"], current["stop_reason"], update=False)
    committed = read_request_answer(store, request_id)
    update_attempt(store, attempt_id, {"stop_reason": reason})
    attempt["state"], attempt["stop_reason"] = "committed", reason
    attempt["facts"] = read_attempt(store, attempt_id)["facts"]
    _emit(app, attempt, "answer_committed", {"state": "committed", "answer_id": committed["answer_id"],
                                              "request_id": request_id, "attempt_id": attempt_id,
                                              "delivery": committed["delivery"]})
    hook = app.hooks.get("after_commit")
    if hook:
        hook(attempt)
    _emit(app, attempt, "turn_ended", {"state": "committed", "reason": reason,
                                       "answer_id": committed["answer_id"]})
    return _run.summary(app, request_id)


def _persisted(store, request_id: str):
    try:
        return read_request_answer(store, request_id)
    except sqlite3.Error:
        return None


def _history_text(composed: dict, prepared: dict) -> str:
    """进入规范历史的正式答复：作者引用换成实际结果引用，续问可按原身份读取。"""
    resolved = {cite: ref for block in composed["blocks"] for cite, ref in zip(block["cites"], block["refs"])}
    body = "\n\n".join([with_refs(block["text"], resolved) for block in composed["blocks"]] + composed["notes"])
    return body or "（本轮没有可发布的答复正文。）"


def _emit(app, attempt: dict, kind: str, payload: dict) -> None:
    append_event(app.store, attempt["session_id"], attempt["attempt_id"], kind, payload)


def _save(app, attempt: dict) -> None:
    update_attempt(app.store, attempt["attempt_id"], {"facts": attempt["facts"]})
