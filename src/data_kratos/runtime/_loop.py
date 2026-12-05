"""分析循环：构造视图、许可派发、执行工具并把回包送回同一循环，直到终稿或硬停。

每次派发前核对取消、整轮余量与完整拟发请求的容量。硬停后新增模型派发、工具执行和重算均为零。
"""

from __future__ import annotations

from time import time

from data_kratos.analysis.api import catalog, modes
from data_kratos.context.api import build_model_view, parse_candidate, with_notices
from data_kratos.contracts.clock import now
from data_kratos.contracts.codec import compact, encode
from data_kratos.contracts.ids import new_id
from data_kratos.llm.api import ModelRequest, assess_capacity, stream_request
from data_kratos.runtime import _publish, _run, _tools
from data_kratos.storage.api import (append_event, append_history, list_model_calls, put_artifact,
                                     read_attempt, read_card, update_attempt, write_model_call)

PRODUCTS = ("table", "chart", "value", "summary")


def run(app, attempt: dict) -> dict:
    store, session_id, attempt_id, request_id = (app.store, attempt["session_id"], attempt["attempt_id"],
                                                 attempt["request_id"])
    config = app.config()
    facts, budget = attempt["facts"], attempt["budget"]
    facts.setdefault("deadline_epoch", time() + budget["timeout_s"])
    if _set_state(app, attempt, "running") == "changed":
        return _close(app, attempt, attempt["state"], "cancelled", update=False)
    _emit(app, attempt, "progress", {"stage": "processing"})
    view = build_model_view(app, session_id, attempt)
    append_history(store, session_id, attempt_id, request_id, [view["current"]])
    messages = [{"role": "system", "content": view["system"]}, *view["messages"]]
    tools = _tools.tool_definitions(modes(), catalog())
    effort, max_tokens = config.effective_reasoning("analysis"), config.output_limit("analysis")
    notices: list[str] = []
    while True:
        used = len(list_model_calls(store, session_id, request_id=request_id))
        left = budget["max_calls"] - used
        remaining = facts["deadline_epoch"] - time()
        if _run.is_cancelled(app, attempt_id):
            return _close(app, attempt, "cancelled", "cancelled", update=False)
        if left <= 0 or remaining <= 0:
            return _close(app, attempt, "stopped", "budget_exhausted",
                          f"模型调用剩余 {left} 次，运行时间剩余 {remaining:.0f} 秒")
        capacity = assess_capacity(config, messages, tools, effort, max_tokens)
        if capacity["decision"] != "ok":
            reason = "over_capacity" if capacity["decision"] == "over" else "capacity_unconfirmed"
            return _close(app, attempt, "stopped", reason, capacity.get("reason")
                          or f"拟发输入 {capacity['input_tokens']} token，可容纳上限 {capacity['limit']}")
        if remaining < budget["reserve_time_s"]:
            notices.append(f"剩余运行时间约 {remaining:.0f} 秒，请基于已有结果尽快成文。")
        outgoing, notices = with_notices(messages, notices), []
        started = now()
        reply = stream_request(ModelRequest("analysis", max_tokens, outgoing, effort, tools), config, app.transport)
        call_id = new_id("call")
        write_model_call(store, {
            "call_id": call_id, "session_id": session_id, "attempt_id": attempt_id, "request_id": request_id,
            "purpose": "analysis", "step": used + 1, "config_version": config.config_version,
            "credential_version": config.credential_version, "wire": reply.wire.as_dict(),
            "request_sha": put_artifact(store, encode({"messages": outgoing, "tools": tools})),
            "termination": reply.termination, "usage": reply.usage, "returned_model": reply.returned_model,
            "upstream_id": reply.upstream_id, "detail": reply.detail, "capacity": capacity,
            "reply": {"text": reply.text, "calls": [{"id": call.id, "name": call.name,
                                                     "arguments": call.arguments, "complete": call.complete}
                                                    for call in reply.calls]},
            "started_at": started, "finished_at": now()})
        facts["dispatches"].append(call_id)
        left_after = left - 1
        if not reply.ok and reply.termination != "length":
            return _close(app, attempt, "failed", reply.termination, reply.detail)
        if _run.is_cancelled(app, attempt_id):  # 回包已按原尝试记录；取消生效后不再执行工具或成文
            return _close(app, attempt, "cancelled", "cancelled", update=False)
        if reply.calls:
            exhausted = reply.ok and (left_after < budget["reserve_calls"] or time() >= facts["deadline_epoch"])
            if exhausted:
                append_history(store, session_id, attempt_id, request_id,
                               _tool_group(app, attempt, reply, call_id, execute=False))
                return _close(app, attempt, "stopped", "budget_exhausted",
                              "剩余额度或时间不足以在计算后完成成文，本次工具调用未执行")
            group = _tool_group(app, attempt, reply, call_id, execute=left_after >= budget["reserve_calls"] + 1,
                                left_after=left_after, remaining=facts["deadline_epoch"] - time())
            append_history(store, session_id, attempt_id, request_id, group)
            messages += group
            suspended = attempt["facts"].pop("awaiting", None)  # 只在内存里生效，不随事实落盘
            _save(app, attempt)
            if suspended:
                return _suspend(app, attempt)
            if reply.ok and left_after < budget["reserve_calls"] + 1:
                notices.append("刚才的工具调用未执行：剩余模型调用或运行时间只够成文与审核。请直接基于已有结果成文。")
            elif reply.ok and left_after <= budget["warn_calls"]:
                notices.append(f"剩余模型调用 {left_after} 次，只够成文与审核。请基于已有结果成文。")
            continue
        candidate = parse_candidate(reply.text)
        if reply.termination == "length":
            candidate["truncated"] = True
            if left_after >= budget["reserve_calls"]:
                append_history(store, session_id, attempt_id, request_id,
                               [{"role": "assistant", "content": reply.text}])
                messages.append({"role": "assistant", "content": reply.text})
                notices.append("上次终稿被输出长度截断。请根据已有结果重发更短的完整终稿。")
                continue
            facts["candidate"] = {**candidate, "call_id": call_id, "saved_at": now()}
            return _close(app, attempt, "stopped", "draft_truncated")
        facts["candidate"] = {**candidate, "call_id": call_id, "saved_at": now()}
        _save(app, attempt)
        return _publish.publish(app, attempt)


def _tool_group(app, attempt: dict, reply, dispatch_id: str, execute: bool, left_after: int = 0,
                remaining: float = 0.0) -> list[dict]:
    """一次工具调用与其全部回包作为一组：未完整的调用和预算保留的调用都以原调用身份闭合，执行为零。
    提问形成待答后，同一批里其后的调用不再执行。
    """
    ids = [call.id or f"{dispatch_id}_{index}" for index, call in enumerate(reply.calls)]
    assistant = {"role": "assistant", "content": reply.text, "tool_calls": [
        {"id": tool_id, "type": "function", "function": {
            "name": call.name,
            "arguments": call.arguments if call.complete else compact(
                {"_truncated_arguments": call.arguments, "_terminated_by": reply.termination})}}
        for tool_id, call in zip(ids, reply.calls)]}
    group = [assistant]
    waiting = False
    for tool_id, call in zip(ids, reply.calls):
        if waiting:
            packet = {"error": "Denied", "reason": "awaiting_confirmation", "not_executed": True,
                      "message": "本轮已在等待用户确认，同一批里其后的调用未执行。"}
        elif not call.complete:
            packet = {"error": "IncompleteToolCall", "not_executed": True,
                      "message": f"{call.problem}（终止：{reply.termination}），未执行。请重新发出完整的调用。"}
        elif not execute:
            packet = {"error": "ReservedForDraft", "not_executed": True,
                      "message": "剩余模型调用或运行时间只够成文与审核，本次调用未执行。请直接基于已有结果成文。"}
        else:
            packet = _execute(app, attempt, call, tool_id, left_after, remaining)
            waiting = packet.get("status") == "awaiting_confirmation"
        group.append({"role": "tool", "tool_call_id": tool_id, "content": _tools.dumps(packet)})
    return group


def _execute(app, attempt: dict, call, tool_id: str, left_after: int = 0, remaining: float = 0.0) -> dict:
    computing = call.name == "run_analysis"
    if computing:
        attempt["facts"]["computing"] = True
        _save(app, attempt)
        _emit(app, attempt, "progress", {"stage": "computing", "call_id": tool_id})
    packet, data_seen = _tools.dispatch(app, attempt, call, tool_id,
                                        lambda: _run.is_cancelled(app, attempt["attempt_id"]),
                                        remaining={"calls": left_after, "seconds": remaining})
    if packet.get("status") == "awaiting_confirmation":
        attempt["facts"]["awaiting"] = True
    if computing:  # 回包里确有已登记的产物，才算把业务计算结果带入了模型视图
        data_seen = data_seen and any(item.get("kind") in PRODUCTS for item in packet.get("results") or [])
    attempt["facts"]["data_seen"] = attempt["facts"]["data_seen"] or data_seen
    if computing:
        executed = "execution_id" in packet
        attempt["facts"].update(computing=False, executions=attempt["facts"]["executions"] + executed,
                                last_execution=packet.get("status"))
        _save(app, attempt)
        _emit(app, attempt, "progress", {
            "stage": "computed" if packet.get("status") == "completed" else "execution_failed",
            "call_id": tool_id, "execution_id": packet.get("execution_id")})
    return packet


def _suspend(app, attempt: dict) -> dict:
    """合法待答卡已保存：本轮停在等待确认，答复后沿同一尝试和冻结的剩余余量继续。"""
    attempt["state"] = "awaiting_confirmation"
    card = read_card(app.store, attempt["facts"]["card_id"])
    _emit(app, attempt, "progress", {"stage": "awaiting_confirmation"})
    _emit(app, attempt, "confirmation_required", {"card_id": card["card_id"], "questions": card["questions"]})
    return _run.summary(app, attempt["request_id"])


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


def _close(app, attempt: dict, state: str, reason: str | None, detail: str = "", update: bool = True) -> dict:
    """写唯一生效终态并记事件。硬停时只从停止前已登记且仍可读的产物做有限交付。"""
    store, session_id, attempt_id, request_id = (app.store, attempt["session_id"], attempt["attempt_id"],
                                                 attempt["request_id"])
    if update:
        _set_state(app, attempt, state)
        update_attempt(store, attempt_id, {"stop_reason": reason, "finished_at": now()})
        attempt["stop_reason"] = reason
    state = attempt["state"] = read_state(app, attempt_id) or state
    if state == "stopped" and attempt["facts"]["executions"]:
        if _publish.stopped(app, attempt, reason):  # 已发 answer_committed 与 turn_ended
            return _run.summary(app, request_id)
    if state not in ("drafted", "committed"):
        append_history(store, session_id, attempt_id, request_id,
                       [{"role": "assistant", "content": f"[本轮未形成正式答复：{reason or state}]"}])
    _emit(app, attempt, "turn_ended", {"state": state, "reason": reason, "detail": detail})
    return _run.summary(app, request_id)


def read_state(app, attempt_id: str) -> str | None:
    from data_kratos.storage.api import read_attempt

    current = read_attempt(app.store, attempt_id)
    return current["state"] if current else None
