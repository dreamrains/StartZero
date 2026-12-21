"""分析循环：构造视图、许可派发、执行工具并把回包送回同一循环，直到终稿或硬停。

每次派发都按当前授权重新投影历史，核对取消、整轮余量与完整拟发请求的容量，计量之后再核一次才发出。
硬停后新增模型派发、工具执行和重算均为零；截止后才到达的回包只按原尝试记账。
"""

from __future__ import annotations

import sqlite3
from time import time

from data_kratos.analysis.api import catalog, modes
from data_kratos.context.api import build_model_view, model_view, with_notices
from data_kratos.contracts.citations import RESULT_REFERENCE, citations, marker_values
from data_kratos.contracts.clock import now
from data_kratos.contracts.codec import compact
from data_kratos.evidence.read_api import attempt_results, author_basis
from data_kratos.llm.api import ModelRequest, Unconfigured, assess_capacity
from data_kratos.publication.api import (align_handoff, calculation_feedback, display_feedback,
                                         parse_candidate, selection_feedback)
from data_kratos.runtime import _dispatch, _history, _publish, _run, _tools
from data_kratos.storage.api import (append_event, append_history, cancel_card, count_model_calls,
                                     read_attempt, read_card, run_inputs, seal_draft, session_revocation_count,
                                     update_attempt, write_card)

PRODUCTS = ("table", "chart", "value", "summary")
LATE = "回包在整轮运行时间用尽后到达，只按原尝试记录，未进入工具执行或提交"


def run(app, attempt: dict) -> dict:
    store, session_id, attempt_id, request_id = (app.store, attempt["session_id"], attempt["attempt_id"],
                                                 attempt["request_id"])
    facts, budget = attempt["facts"], attempt["budget"]
    if budget.get("timeout_s") is not None:
        facts.setdefault("deadline_epoch", time() + budget["timeout_s"])
    deadline = _run.deadline(attempt)
    if _set_state(app, attempt, "running") == "changed":
        return _close(app, attempt, attempt["state"], "cancelled", update=False)
    _emit(app, attempt, "progress", {"stage": "processing"})
    try:
        config = _run.pinned_config(app, attempt)  # 请求开始时固定的配置，整轮沿用它
    except Unconfigured as error:
        return _close(app, attempt, "failed", error.reason, error.detail)
    view = build_model_view(app, session_id, attempt)
    resume = facts.get("resume") or {}
    if resume.get("kind") == "resume":
        binding = (facts.get("total_cards") or {}).get(resume["card_id"])
        left = budget["max_calls"] - count_model_calls(store, session_id, request_id)
        if not run_inputs(store, attempt_id, pending=True) and not _refused(app, attempt, left):
            packet = _tools.resume_calculation(
                app, attempt, binding, lambda: _run.is_cancelled(app, attempt_id) or time() >= deadline, time)
            if packet:
                if packet.get("execution_id"):
                    _record_execution(app, attempt, packet, resume["card_id"], left)
                refs = [item["ref"] for item in packet.get("results", [])]
                if not set(refs).intersection(facts.get("late_results", ())):
                    resume["result_refs"] = refs
                    title = "计算定义变更" if packet.get("changed_definitions") else "程序按选择续算的回执"
                    view["current"]["content"] += f"\n【{title}】" + _tools.dumps(_tools.model_result(packet))
    current_seq = append_history(store, session_id, attempt_id, request_id, [view["current"]])[0]
    system = {"role": "system", "content": view["system"]}
    tool_modes, tools = (), []
    effort, max_tokens = config.effective_reasoning("analysis"), config.output_limit("analysis")
    notices: list[str] = []
    repairing = False
    history_retry = None
    while True:
        available = modes(allow_python=app.python_enabled())
        if available != tool_modes:
            tool_modes = available
            tools = _tools.tool_definitions(tool_modes, catalog(allow_python="python" in tool_modes))
        used = count_model_calls(store, session_id, request_id)
        left = budget["max_calls"] - used
        refused = _refused(app, attempt, left)
        if refused:
            return _close(app, attempt, *refused)
        revisions = run_inputs(store, attempt_id, pending=True)
        if revisions and repairing:
            repairing = False
            notices = []
        added = [{"role": "user", "content": item["text"]} for item in revisions]
        outgoing_notices = notices.copy()
        if deadline - time() < budget["reserve_time_s"]:
            outgoing_notices.append(f"剩余运行时间约 {deadline - time():.0f} 秒，请基于已有结果尽快成文。")
        revocations = session_revocation_count(store, session_id)
        verify_prefix = None

        def validate():
            if session_revocation_count(store, session_id) != revocations:
                raise _dispatch.DispatchDeclined("analysis_view_changed", "revocation_changed")
            if run_inputs(store, attempt_id, pending=True) != revisions:
                raise _dispatch.DispatchDeclined("analysis_view_changed", "revision_changed")
            if verify_prefix is not None:
                verify_prefix()

        view = [system, *model_view(app, session_id, current_seq), *added]
        draft_only = left <= budget["reserve_calls"] + 1
        if draft_only and not repairing:
            outgoing_notices.append(f"剩余模型调用 {left} 次，已预留给正文与审核，按已登记结果交付并说明实际缺项。")
        offered_tools = None if repairing or draft_only else tools

        def measure(messages):
            return assess_capacity(config, messages, offered_tools, effort, max_tokens)

        def render(messages):
            return with_notices([system, *messages, *added], outgoing_notices)

        capacity = measure(with_notices(view, outgoing_notices))
        cause = _history.pressure(capacity)
        if cause:
            shorter = [system, *model_view(app, session_id, current_seq, converge=True), *added]
            rechecked = measure(with_notices(shorter, outgoing_notices))
            if _history.improves(rechecked, capacity, cause):
                capacity = {**rechecked, "converged": {
                    "reason": cause,
                    "input_tokens_before": capacity["input_tokens"], "input_bytes_before": capacity["input_bytes"],
                    "packets": sum(1 for was, now in zip(view, shorter)
                                   if was["role"] == "tool" and was["content"] != now["content"])}}
                view = shorter
        outgoing = with_notices(view, outgoing_notices)
        if facts.get("history_prefix_enabled", app.history_prefix) and (_history.pressure(capacity) or history_retry):
            outgoing, capacity, verify_prefix = _history.select_prefix(
                app, session_id, current_seq, render, measure, outgoing, capacity, history_retry)
        try:
            if capacity["decision"] != "ok":
                validate()
                if repairing:
                    delivery = _seal_and_publish(app, attempt, config)
                    if delivery is not None:
                        return delivery
                    continue
                reason = {"over": "over_capacity", "unsafe_history": "history_unavailable"}.get(
                    capacity["decision"], "capacity_unconfirmed")
                _emit(app, attempt, "capacity_refused", {"reason": reason, "capacity": capacity})
                return _close(app, attempt, "stopped", reason, capacity.get("reason")
                              or f"拟发输入 {capacity['input_tokens']} token，可容纳上限 {capacity['limit']}")
            reply, call_id = _dispatch.send(app, attempt, ModelRequest("analysis", max_tokens, outgoing, effort,
                                                                     offered_tools), config, capacity, time, validate,
                                             revisions=revisions)
        except _dispatch.DispatchDeclined as error:
            if error.reason == "analysis_view_changed":
                history_retry = error.detail
                continue
            if error.reason == "cancelled":
                return _close(app, attempt, "cancelled", "cancelled", update=False)
            return _close(app, attempt, "stopped", error.reason, error.detail)
        history_retry = None
        notices = []
        left_after = left - int(call_id is not None)
        if _run.is_cancelled(app, attempt_id):  # 回包已按原尝试记录；取消生效后不再执行工具或成文
            return _close(app, attempt, "cancelled", "cancelled", update=False)
        if time() >= deadline:  # 迟到回包：工具调用不执行，正文不进入提交
            if reply.calls:
                _tool_group(app, attempt, reply, call_id, left_after, execute=False)
            detail = "整轮运行时间用尽，模型请求未派发" if call_id is None else (
                "整轮运行时间用尽，已中止在途模型传输" if reply.termination == "cancelled" else LATE)
            return _close(app, attempt, "stopped", "budget_exhausted", detail)
        if repairing:
            repaired = parse_candidate(reply.text)
            reuses_body = not repaired["body"] and any(
                item["kind"] != "file" or item.get("block") for item in repaired["items"] or []
            )
            if reuses_body:
                repaired["body"] = facts["candidate"]["body"]
            repaired, feedback = align_handoff(repaired)
            # A well-formed replacement handoff can recover independent records
            # even if a different check is still incomplete. Keep the saved body,
            # surface the remaining gap and never retry the repair.
            partial = (reuses_body and facts["candidate"].get("handoff_error")
                       and repaired.get("invalid_investigation") and repaired.get("investigations"))
            if reply.ok and not reply.calls and repaired["items"] and (not feedback or partial):
                previous = facts["candidate"].get("input_basis") if reuses_body else None
                facts["candidate"] = {**repaired, **_draft_identity(attempt, call_id),
                                      "input_basis": author_basis(store, session_id, outgoing, original=previous,
                                                                  resume=facts.get("resume"))}
            delivery = _seal_and_publish(app, attempt, config)
            if delivery is not None:
                return delivery
            repairing = False
            continue
        if not reply.ok and reply.termination != "length":
            return _close(app, attempt, "failed", reply.termination, reply.detail)
        if reply.calls:
            if reply.ok and (left_after < budget["reserve_calls"] or time() >= deadline):
                _tool_group(app, attempt, reply, call_id, left_after, execute=False)
                return _close(app, attempt, "stopped", "budget_exhausted",
                              "剩余额度或时间不足以在计算后完成成文，本次工具调用未执行")
            suspended = _tool_group(app, attempt, reply, call_id, left_after,
                                    execute=left_after >= budget["reserve_calls"] + 1)
            if suspended:
                return _suspend(app, attempt)
            _save(app, attempt)
            if reply.ok and reply.text and (citations(reply.text) or "<!--handoff:" in reply.text or "[[p" in reply.text):
                notices.append("上一条同时有工具调用和引用或交接，其中的文字没有进入终稿。"
                               "按工具实际结果核对，收尾时在无工具调用的一条消息内重发完整正文、限制和交接。"
                               "勿只解释刚才的调用，也不要为提交正文调用工具。")
            if reply.ok and left_after < budget["reserve_calls"] + 1:
                notices.append("刚才的工具调用未执行。")
            elif reply.ok and budget["reserve_calls"] + 1 < left_after <= budget["warn_calls"]:
                notices.append(f"剩余模型调用 {left_after} 次，优先完成尚缺的所求并预留成文与审核。")
            continue
        candidate = parse_candidate(reply.text)
        if reply.termination == "length":
            candidate["truncated"] = True
            if left_after >= budget["reserve_calls"]:
                append_history(store, session_id, attempt_id, request_id,
                               [{"role": "assistant", "content": reply.text, "draft": True}])
                notices.append("上次终稿被输出长度截断。请根据已有结果重发更短的完整终稿。")
                continue
            facts["candidate"] = {**candidate, **_draft_identity(attempt, call_id)}
            return _close(app, attempt, "stopped", "draft_truncated")
        candidate, feedback = align_handoff(candidate)
        if not feedback and any(r.get("fact_keys") for r in candidate.get("investigations", ())):
            feedback = selection_feedback(candidate, attempt_results(store, session_id, attempt_id))
        if not feedback and facts.get("executions") and ("![" in candidate["body"] or
                "<inline_facts" in candidate["body"] or any(i["kind"] == "chart" for i in candidate.get("items") or ())):
            registered = [r for r in attempt_results(store, session_id, attempt_id)
                          if r["product_ref"] and r["status"] == "available"]
            if "![" in candidate["body"]:
                candidate, feedback = align_handoff(
                    candidate, ref_aliases={r["ref"]: r["product_ref"] for r in registered})
            feedback = feedback or display_feedback(candidate, {r["product_ref"]: r["kind"] for r in registered})
        if not feedback and facts.get("executions") and "×" in candidate["body"]:
            feedback = calculation_feedback(candidate, attempt_results(store, session_id, attempt_id))
        if (not feedback and any("action" in r for r in candidate.get("investigations", []))
                and any(i.get("missing") and i["required"] for i in candidate.get("items") or [])):
            feedback = ("交接同时有条件行动和必交缺项。请对照原问校对 items：如果仅要求预案，"
                        "未来触发条件的材料缺口在行动里保留，不能自行新增当下核验任务。"
                        "用户确实要求核实、计算或交付的缺项必须原样保留。返回完整交接，保留 checks 与 actions。")
        old_result_only = facts.get("browsed_results") and not (facts["executions"] or facts.get("previews") or facts.get("file_pages"))
        if (not feedback and candidate["items"] is None and candidate["claimed_new"] is None and facts.get("data_seen")
                and (old_result_only or citations(candidate["body"]) or marker_values(candidate["body"], RESULT_REFERENCE))):
            feedback = "已读到实际业务结果，尚缺末行交接。明确选择实际采用的结果，按精确身份关联正文与所求项。"
        facts["candidate"] = {**candidate, **_draft_identity(attempt, call_id),
                              "input_basis": author_basis(store, session_id, outgoing, resume=facts.get("resume"))}
        # A previous turn's short product numbers are local to its answer. Never
        # silently bind one by position, even when only one earlier result is visible.
        if (not feedback and not facts["executions"] and not facts.get("carried")
                and candidate.get("handoff_version") == 2
                and any(ref.startswith("result:") for ref in facts["candidate"]["input_basis"].get("refs", []))):
            local = set(citations(candidate["body"]))
            if any(item.get("ref") in local for item in candidate.get("items") or []):
                feedback = ("本轮没有登记或读回这个短号。请同时改正文与交接，正文用历史可核的 [result:完整身份]，"
                            "交接 ref 填相同完整身份。不能凭 p 编号猜测，依据不足请明确缺项。")
        _save(app, attempt)
        if (feedback and left_after >= max(2, budget["reserve_calls"])
                and deadline - time() > budget["reserve_time_s"]):
            append_history(store, session_id, attempt_id, request_id,
                           [{"role": "assistant", "content": reply.text, "draft": True}])
            notices.append(f"终稿交接需校对。{feedback} 沿用原问、有效修订、已核数据和答复用语。"
                           "若只改正文或结果的交接结构，就只返回末行交接，宿主沿用保存的正文。"
                           "纯文件交接沿原问保留空正文。"
                           "若正文需改动，返回调整后的正文和末行交接。无需新增计算。"
                           "只补结构时沿用原声明的实际业务依据。概念说明中的假设举例不属于新业务主张。")
            repairing = True
            continue
        delivery = _seal_and_publish(app, attempt, config)
        if delivery is not None:
            return delivery


def _draft_identity(attempt, call_id):
    return {"call_id": call_id, "saved_at": now(), "scope": _tools.delivery_scope(attempt)}


def _seal_and_publish(app, attempt, config) -> dict | None:
    outcome = seal_draft(app.store, attempt["attempt_id"], attempt["facts"])
    if outcome == "pending":
        return None
    if outcome == "changed":
        return _close(app, attempt, "cancelled", "cancelled", update=False)
    attempt["state"] = "drafted"
    return _publish.publish(app, attempt, config)


def _refused(app, attempt: dict, left: int) -> tuple | None:
    """派发点裁决：按当前状态、整轮硬截止与剩余额度决定是否关闭本轮，允许时为 None。"""
    if _run.is_cancelled(app, attempt["attempt_id"]):
        return "cancelled", "cancelled", "", False
    exhausted = _run.exhausted(attempt, left, _run.deadline(attempt) - time())
    if exhausted:
        return "stopped", exhausted[0], exhausted[1], True
    return None


def _tool_group(app, attempt: dict, reply, dispatch_id: str, left_after: int, execute: bool) -> bool:
    """一次工具调用与其全部回包作为一组：未完整的调用和预算保留的调用都以原调用身份闭合，执行为零。

    同一批里每个调用在实际执行前各核一次取消与截止。提问形成待答后，其后的调用不再执行。
    """
    ids = [call.id or f"{dispatch_id}_{index}" for index, call in enumerate(reply.calls)]
    assistant = {"role": "assistant", "content": reply.text, "tool_calls": [
        {"id": tool_id, "type": "function", "function": {
            "name": call.name,
            "arguments": call.arguments if call.complete else compact(
                {"_truncated_arguments": call.arguments, "_terminated_by": reply.termination})}}
        for tool_id, call in zip(ids, reply.calls)]}
    group = [assistant]
    card = None
    for tool_id, call in zip(ids, reply.calls):
        if card:
            packet = {"error": "Denied", "reason": "awaiting_confirmation", "not_executed": True,
                      "message": "本轮已在等待用户确认，同一批里其后的调用未执行。"}
        elif not call.complete:
            packet = {"error": "IncompleteToolCall", "not_executed": True,
                      "message": f"{call.problem}（终止：{reply.termination}），未执行。请重新发出完整的调用。"}
        elif not execute:
            packet = {"error": "ReservedForDraft", "not_executed": True,
                      "message": "剩余模型调用或运行时间只够成文与审核，本次调用未执行。请直接基于已有结果成文。"}
        elif _run.is_cancelled(app, attempt["attempt_id"]):
            packet = {"error": "Denied", "reason": "cancelled", "not_executed": True, "message": "尝试已取消，本次调用未执行。"}
        elif time() >= _run.deadline(attempt):
            packet = {"error": "Denied", "reason": "budget_exhausted", "not_executed": True,
                      "message": "整轮运行时间已用尽，本次调用未执行。"}
        else:
            packet = _execute(app, attempt, call, tool_id, left_after)
            card = packet.pop("_card", None)
        group.append({"role": "tool", "tool_call_id": tool_id, "content": _tools.dumps(_tools.model_result(packet))})
    if card:
        facts = {**attempt["facts"], "card_id": card["card_id"]}
        if write_card(app.store, card, facts, group) == "applied":
            attempt["facts"].update(facts)
            return True
        waiting = next(message for message in group[1:] if message["tool_call_id"] == card["call_id"])
        waiting["content"] = _tools.dumps({"error": "Denied", "reason": "not_running", "not_executed": True,
                                          "message": "当前尝试已不在运行，未形成待答卡。"})
    append_history(app.store, attempt["session_id"], attempt["attempt_id"], attempt["request_id"], group)
    return False


def _execute(app, attempt: dict, call, tool_id: str, left_after: int) -> dict:
    computing = call.name == "run_analysis"
    exporting = computing and _tools.is_export(call.arguments)
    operation = "exporting" if exporting else "computing"
    if computing:
        attempt["facts"][operation] = True
        _save(app, attempt)
        _emit(app, attempt, "progress", {"stage": operation, "call_id": tool_id})
    packet, data_seen = _tools.dispatch(app, attempt, call, tool_id,
                                        lambda: _run.is_cancelled(app, attempt["attempt_id"]),
                                        remaining={"calls": left_after,
                                                   "seconds": (attempt["facts"]["deadline_epoch"] - time()
                                                               if attempt["facts"].get("deadline_epoch") is not None else None),
                                                   "clock": time})  # 登记时刻与整轮时限同一时钟
    if computing:
        return _record_execution(app, attempt, packet, tool_id, left_after, exporting, data_seen)
    if "_card" not in packet:
        attempt["facts"]["data_seen"] |= data_seen
        _save(app, attempt)
    return packet


def _record_execution(app, attempt, packet, tool_id, left_after, exporting=False, data_seen=True):
    operation = "exporting" if exporting else "computing"
    if packet.get("not_executed") and packet.get("error") == "Invalid":
        attempt["facts"].setdefault("parameter_rejections", []).append(
            {"tool_call_id": tool_id, "path": packet.get("path"), "message": packet["message"],
             "not_executed": True})
    products = packet.get("results") or []
    data_seen = data_seen and ("snapshot" in packet or any(item.get("kind") in PRODUCTS for item in products))
    facts = attempt["facts"]
    facts[operation] = False
    if packet.get("execution_id") in facts.get("synthetic_examples", ()):
        # Synthetic point collections contain no business observations. Do
        # not clear evidence seen earlier or suppress review of a new claim.
        data_seen = False
    if exporting:
        facts["exports"] = facts.get("exports", 0) + ("execution_id" in packet)
    else:
        facts.update(executions=facts["executions"] + ("execution_id" in packet and not packet.get("reused", False)),
                     last_execution=packet.get("status") or ("registration_failed" if packet.get("registration_failed") else None))
    registered = packet.get("result_registered_at", {})
    late = [item["ref"] for item in products if
            registered.get(item["ref"], packet.get("registered_at", 0)) >= _run.deadline(attempt)]
    if late:
        # 登记事务完成时整轮时限已过：结果留在原尝试，不进入此后的有限交付（按登记时点裁决，不看回包何时返回）
        attempt["facts"]["late_results"] = [*attempt["facts"].get("late_results", []), *late]
    if not late and "_card" not in packet:
        _tools.delivery_hint(app, attempt, packet, left_after)
    attempt["facts"]["data_seen"] = attempt["facts"]["data_seen"] or data_seen
    _save(app, attempt)  # 本轮读到的来源说明修订、带入视图的业务值等随这次调用落盘
    if "_card" not in packet:
        if exporting:
            stage = {"completed": "exported", "partial": "export_partial"}.get(packet.get("status"), "export_failed")
        else:
            stage = "computed" if packet.get("status") == "completed" else "execution_failed"
        _emit(app, attempt, "progress", {
            "stage": stage,
            "call_id": tool_id, "execution_id": packet.get("execution_id")})
    return packet


def _suspend(app, attempt: dict) -> dict:
    """合法待答卡已保存：本轮停在等待确认，答复后沿同一尝试和冻结的剩余余量继续。"""
    attempt["state"] = "awaiting_confirmation"
    card = read_card(app.store, attempt["facts"]["card_id"])
    if card["state"] == "pending":
        _emit(app, attempt, "progress", {"stage": "awaiting_confirmation"})
        _emit(app, attempt, "confirmation_required", {"card_id": card["card_id"], "questions": card["questions"]})
    return _run.summary(app, attempt["request_id"])


def fail(app, attempt_id: str, error: Exception) -> dict:
    """未预期异常的真实终态：已有持久终态（含正式提交）时补记终态事件并按原身份读回，否则记为失败并保留原因。"""
    current = read_attempt(app.store, attempt_id)
    if current is None:
        raise error
    detail = f"{type(error).__name__}: {error}"
    if current["state"] not in ("queued", "running", "drafted", "committing", "awaiting_confirmation"):
        _emit(app, current, "turn_ended", {"state": current["state"], "reason": current["stop_reason"], "detail": detail})
        return _run.summary(app, current["request_id"])
    cancel_card(app.store, attempt_id)
    return _close(app, current, "failed", "internal_error", detail)


def _emit(app, attempt: dict, kind: str, payload: dict) -> None:
    append_event(app.store, attempt["session_id"], attempt["attempt_id"], kind, payload)


def _set_state(app, attempt: dict, state: str) -> str:
    outcome = update_attempt(app.store, attempt["attempt_id"], {"state": state, "facts": attempt["facts"]},
                             expected_state=attempt["state"])
    if outcome == "applied":
        attempt["state"] = state
    return outcome


def _save(app, attempt: dict) -> None:
    update_attempt(app.store, attempt["attempt_id"], {"facts": attempt["facts"]})


def _close(app, attempt: dict, state: str, reason: str | None, detail: str = "", update: bool = True, *, settle=True) -> dict:
    """写唯一生效终态并记事件。硬停时只从停止前已登记且仍可读的产物做有限交付。"""
    store, session_id, attempt_id, request_id = (app.store, attempt["session_id"], attempt["attempt_id"],
                                                 attempt["request_id"])
    if update:
        outcome = update_attempt(store, attempt_id, {"state": state, "facts": attempt["facts"],
                                 "stop_reason": reason, "finished_at": now()}, expected_state=attempt["state"])
        if outcome == "applied":
            attempt["stop_reason"] = reason
    try:
        current = read_attempt(store, attempt_id)
    except sqlite3.Error:
        if reason != "commit_failed":
            raise
        # The write and its conditional fallback have both run. Never repeat either.
        return _run.summary(app, request_id)
    if current is not None:
        if reason == "commit_failed" and current["state"] == "committed":
            # Receipt and first reads failed, but the conditional write lost to the actual commit.
            return _publish.notify_committed(app, current, current["facts"])
        state, reason = current["state"], current["stop_reason"]
    attempt["state"] = state
    if settle and state == "stopped" and (attempt["facts"]["executions"] or attempt["facts"].get("exports")
                               or attempt["facts"].get("independent")):
        scope = None if run_inputs(store, attempt_id, pending=True) else _tools.delivery_scope(attempt)
        if settled := _publish.stopped(app, attempt, reason, scope):
            return settled
    if state not in ("drafted", "committed"):
        append_history(store, session_id, attempt_id, request_id,
                       [{"role": "assistant", "content": f"[本轮未形成正式答复：{reason or state}]"}])
    _emit(app, attempt, "turn_ended", {"state": state, "reason": reason, "detail": detail})
    return _run.summary(app, request_id)
