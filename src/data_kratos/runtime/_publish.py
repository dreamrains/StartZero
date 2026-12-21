"""发布与提交：按事实路由直答或一次审核，经唯一提交入口持久化后再通知。

每条请求至多一次语义审核派发。审核不可用时开放正文留内部，只交已登记且仍可读的产物。
"""

from __future__ import annotations

import sqlite3
from time import time

from data_kratos.contracts.citations import with_refs
from data_kratos.contracts.clock import now
from data_kratos.contracts.errors import Conflict, KratosError
from data_kratos.contracts.ids import new_id
from data_kratos.evidence.read_api import audit_basis, audit_sources, file_page_available
from data_kratos.llm.api import ModelRequest, ResolvedConfig, assess_capacity
from data_kratos.publication.api import (NO_REVIEW, apply_verdict, compact_review, compose, direct_delivery, has_review_subjects, parse_verdict,
                                        prepare_candidate, product_only, resolve_delivery, review_messages, withhold_author)
from data_kratos.read.api import file_page
from data_kratos.runtime import _dispatch, _loop, _run
from data_kratos.storage.api import (append_event, commit_answer, count_model_calls,
                                     read_attempt, read_request_answer, update_attempt)

REVIEW_UNAVAILABLE = "计算已完成，分析审核未完成。以下为本次实际执行并登记的结果；未经审核的答复正文未发布。"
DRAFT_EMPTY = "模型未给出答复正文。以下为本次实际执行并登记的计算结果。"
FILE_REVIEW_UNAVAILABLE = "文件审核未完成，无法确认文件与本次请求相符，未提供下载。"
LATE_REVIEW = "审核回报在整轮运行时间用尽后到达，只归原尝试的内部记录，不进入提交"
FACT_KEYS = ("independent", "calls", "executions", "exports", "data_seen", "dispatches", "candidate", "review", "computing",
             "last_execution", "deadline_epoch", "browsed_results", "browsed_answers", "reused", "carried",
             "config", "history_prefix_enabled", "descriptions", "late_results", "file_pages", "revisions", "resume", "total_cards", "source_limits")


def _not_dispatched(reason: str, **details) -> dict:
    return {"state": "not_dispatched", "call_id": None, "reason": reason, **details}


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
    if not prepared["blocks"] and not prepared["file_only"] and not prepared["standalone"]:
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
    if review.get("reason") == "no_eligible_candidate":
        facts["review"] = review
        return _commit(app, attempt, prepared,
                       compose(store, direct_delivery(prepared), prepared, "complete", review))
    delivery = None if verdict is None else apply_verdict(prepared, verdict)
    if delivery and delivery.get("missing_rulings"):
        review = {**review, "state": "partial", "missing_rulings": delivery["missing_rulings"]}
    if delivery is None and verdict is not None:
        review = {**review, "state": "unavailable", "reason": "裁决没有覆盖全部候选块",
                  "missing_rulings": prepared.get("missing_rulings", [])}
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


def stopped(app, attempt: dict, reason: str | None, scope: dict | None) -> dict | None:
    """硬停后的有限交付：只用停止前已登记、仍有读权的产物，开放正文留内部。没有适格产物时不提交。"""
    facts = attempt["facts"]
    candidate = facts.get("candidate")
    # Keep the superseded draft internally. Its selections and gap labels no longer apply.
    current = candidate if scope and candidate and candidate.get("scope") == scope else None
    prepared = _prepare(app, {**attempt, "facts": {**facts, "candidate": current}})
    if not prepared["deliverable"]:
        return None
    note = f"运行已停止（{reason}）。以下为停止前已登记并可核验的计算结果，分析未完成。"
    if prepared["file_only"]:
        note = f"运行已停止（{reason}）。{FILE_REVIEW_UNAVAILABLE}"
    attempt["facts"].setdefault("review", NO_REVIEW)  # 已有的审核记录（未派发、迟到回报）留在尝试里
    eligible = set()
    if prepared["items"] is None:
        eligible = {ref for ref, use in (facts.get("independent") or {}).items()
                    if scope and all(use.get(k) == v for k, v in scope.items())}
        # Standalone scalar receipts and single summaries retain their existing eligibility.
        tables = {v["execution_id"] for v in prepared["products"].values() if v["kind"] == "table"}
        eligible.update(v["ref"] for v in prepared["products"].values() if v["kind"] == "value"
                        or v["kind"] == "summary" and v["execution_id"] not in tables)
    delivery = {**product_only(prepared, note), "eligible": eligible}
    composed = compose(app.store, delivery, prepared, "stopped", NO_REVIEW)
    if not composed["products"]:
        return None
    return _commit(app, attempt, prepared, composed, reason)


def _review(app, attempt: dict, prepared: dict, config: ResolvedConfig):
    """派发一次审核并记录物理调用，沿请求固定的配置。返回 (裁决或 None, 审核记录)。"""
    store, session_id, attempt_id, request_id = (app.store, attempt["session_id"], attempt["attempt_id"],
                                                 attempt["request_id"])
    facts, budget = attempt["facts"], attempt["budget"]
    used = count_model_calls(store, session_id, request_id)
    left = budget["max_calls"] - used
    try:
        _dispatch.check(app, attempt, left, time)
    except _dispatch.DispatchDeclined as error:
        return None, _not_dispatched(error.reason, detail=error.detail, hard_stop=error.reason == "budget_exhausted")
    hook = app.hooks.get("before_review")
    if hook:
        hook(attempt)
    if _run.is_cancelled(app, attempt_id):
        return None, _not_dispatched("cancelled")
    author = prepared.get("author_basis")
    if hook or facts.get("file_pages"):
        prepared.update(_prepare(app, attempt))
    effort, max_tokens = config.effective_reasoning("review"), config.output_limit("review")

    def page_usable(page):
        return file_page_available(store, session_id, page)

    def validate():
        remaining_author = [author] if author and not prepared.get("author_withheld") else []
        if audit_sources(store, session_id, page_usable, basis, *remaining_author) is None:
            raise _dispatch.DispatchDeclined("review_basis_unavailable")

    declined_candidate = None
    while True:
        if not has_review_subjects(prepared):
            return None, _not_dispatched("no_eligible_candidate")
        messages = review_messages(store, session_id, prepared, attempt)
        capacity = assess_capacity(config, messages, None, effort, max_tokens)
        if capacity["decision"] == "over":
            # Keep every row and source binding when a more compact JSON encoding fits.
            compact = compact_review(messages, prepared)
            if compact is not messages:
                messages = compact
                capacity = assess_capacity(config, messages, None, effort, max_tokens)
        candidate = (prepared.get("author_withheld"), messages)
        if candidate == declined_candidate:
            return None, _not_dispatched("review_basis_unavailable")
        basis = audit_basis(messages)
        try:
            if capacity["decision"] != "ok":
                _dispatch.check(app, attempt, left, time)
                validate()  # 失权材料收窄后按实际请求重新判定容量
                detail = capacity.get("reason") or f"审核输入 {capacity['input_tokens']} token，可容纳上限 {capacity['limit']}"
                return None, _not_dispatched(capacity["decision"], detail=detail)
            reply, call_id = _dispatch.send(app, attempt, ModelRequest("review", max_tokens, messages, effort),
                                            config, capacity, time, validate)
        except _dispatch.DispatchDeclined as error:
            if error.reason != "review_basis_unavailable":
                return None, _not_dispatched(error.reason, detail=error.detail,
                                             hard_stop=error.reason == "budget_exhausted")
            declined_candidate = candidate
            prepared.update(_prepare(app, attempt))
            if author and audit_sources(store, session_id, page_usable, author) is None:
                withhold_author(store, prepared)
        else:
            break
    if call_id is None:
        if time() >= _run.deadline(attempt):
            return None, _not_dispatched("budget_exhausted", detail="整轮运行时间用尽，审核请求未派发", hard_stop=True)
        return None, _not_dispatched(reply.termination, detail=reply.detail)
    review = {"call_id": call_id, "termination": reply.termination}
    if time() >= _run.deadline(attempt):
        if reply.termination == "cancelled":
            return None, {**review, "state": "failed", "reason": "budget_exhausted", "hard_stop": True,
                          "detail": "整轮运行时间用尽，已中止在途审核传输"}
        return None, {**review, "state": "late", "reason": "budget_exhausted", "hard_stop": True, "detail": LATE_REVIEW}
    if not reply.ok:
        return None, {**review, "state": "failed", "reason": reply.detail or reply.termination}
    verdict = parse_verdict(reply.text, prepared)
    if verdict is None:
        return None, {**review, "state": "unavailable", "reason": "审核回复里没有可解析的完整裁决"}
    return verdict, {**review, "state": "passed", "basis": basis}


def _commit(app, attempt: dict, prepared: dict, composed: dict, reason: str | None = None) -> dict:
    """先持久化再通知。前置条件已变时按当前状态重新裁决，授权收窄沿同次审核基准。"""
    store, session_id, attempt_id, request_id = (app.store, attempt["session_id"], attempt["attempt_id"],
                                                 attempt["request_id"])
    facts = attempt["facts"]
    answer_id = facts.get("answer_id") or new_id("answer")  # 重核沿用同一身份
    state = committed = None
    changes = 0
    while changes < 3:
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
            timed = composed["status"] != "stopped" and facts.get("deadline_epoch") is not None
            if timed:
                state = commit_answer(store, answer, "committing", lambda: time() >= _run.deadline(attempt))
                if state == "expired":
                    reason = "budget_exhausted"
                    if composed["review"]["state"] not in ("passed", "partial") and composed["status"] != "review_incomplete":
                        return _loop._close(app, attempt, "stopped", reason)
                    composed = _reviewed_stop(composed)
                    if not composed["products"]:
                        return _loop._close(app, attempt, "stopped", reason,
                                            "运行已停止，暂无可交付的已审结果。", settle=False)
                    continue
            else:
                state = commit_answer(store, answer, "committing")
        except Conflict:
            state = "exists"  # 同一请求已有另一份正式答复：不覆盖
        except (KratosError, sqlite3.Error) as error:
            try:
                committed = read_request_answer(store, request_id)
            except sqlite3.Error:
                # This second identity is written in the same transaction as answer + history.
                try:
                    current = read_attempt(store, attempt_id)
                except sqlite3.Error:
                    # The conditional transition below can only win if no answer was written.
                    current = None
                if current and current["state"] == "committed":
                    committed = current["facts"]
            if committed is None:
                return _loop._close(app, attempt, "failed", "commit_failed", f"{type(error).__name__}: {error}")
            state = "exists"  # 写入回执缺失，按请求身份查到持久记录
        if state != "changed":
            break
        changes += 1
        current = read_attempt(store, attempt_id)
        if current["state"] != "committing":
            return _loop._close(app, current, current["state"], current["stop_reason"], update=False)
    if state != "applied" and state != "exists":
        if state == "changed":
            return _loop._close(app, attempt, "failed", "commit_precondition_changed", "提交期间授权反复变化")
        current = read_attempt(store, attempt_id)
        return _loop._close(app, current, current["state"], current["stop_reason"], update=False)
    committed = committed or (answer if state == "applied" else read_request_answer(store, request_id))
    update_attempt(store, attempt_id, {"stop_reason": reason})
    attempt["state"], attempt["stop_reason"] = "committed", reason
    attempt["facts"] = read_attempt(store, attempt_id)["facts"]
    return notify_committed(app, attempt, committed)


def notify_committed(app, attempt, committed):
    request_id, attempt_id = attempt["request_id"], attempt["attempt_id"]
    reason = attempt["stop_reason"]
    _emit(app, attempt, "answer_committed", {"state": "committed", "answer_id": committed["answer_id"],
                                              "request_id": request_id, "attempt_id": attempt_id,
                                              "delivery": committed["delivery"]})
    hook = app.hooks.get("after_commit")
    if hook:
        hook(attempt)
    _emit(app, attempt, "turn_ended", {"state": "committed", "reason": reason,
                                       "answer_id": committed["answer_id"]})
    return _run.summary(app, request_id)


def _reviewed_stop(composed):
    """Only narrow the resolved decision. Never rebuild from all registered artifacts."""
    items, missing = [], []
    for original in composed["delivery_items"]:
        item = {k: v for k, v in original.items() if k != "block"}
        if not item.get("ref") and item["state"] == "delivered":
            item.update(state="missing", missing="运行停止，正文未发布。")
            if item["required"]:
                missing.append(f"{item['label']} · {item['missing']}")
        items.append(item)
    selected = {i.get("ref") for i in items if i["state"] == "delivered"}
    products = [r for r in composed["products"] if r in selected or composed["status"] == "review_incomplete"]
    notes = ["运行已停止（budget_exhausted）。仅保留仍可交付的结果。", *composed["notes"]]
    notes.extend(dict.fromkeys(missing))
    complete = composed["delivery"] == "full" and not missing and any(i["required"] for i in items)
    return {**composed, "status": "stopped", "blocks": [], "notes": notes, "products": products,
            "delivery": "full" if complete else "partial", "delivery_items": items}


def _history_text(composed: dict, prepared: dict) -> str:
    """进入规范历史的正式答复：作者引用换成实际结果引用，续问可按原身份读取。"""
    resolved = {cite: ref for block in composed["blocks"] for cite, ref in zip(block["cites"], block["refs"])}
    body = "\n\n".join([with_refs(block["text"], resolved) for block in composed["blocks"]] + composed["notes"])
    return body or "（本轮没有可发布的答复正文。）"


def _emit(app, attempt: dict, kind: str, payload: dict) -> None:
    append_event(app.store, attempt["session_id"], attempt["attempt_id"], kind, payload)


def _save(app, attempt: dict) -> None:
    update_attempt(app.store, attempt["attempt_id"], {"facts": attempt["facts"]})
