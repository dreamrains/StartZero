"""尝试生命周期：登记、会话内串行与读回。运行是唯一裁决取消、停止与正式提交的地方。"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass
from time import time

from data_kratos.contracts.clock import now
from data_kratos.contracts.ids import new_id
from data_kratos.llm.api import describe, restore
from data_kratos.storage.api import (append_event, claim_resume, open_attempt, read_attempt, read_attempt_state, read_request,
                                     request_attempts, write_attempt, write_request)

__all__ = ["Budget", "start", "pinned_config", "execute", "summary", "latest", "is_cancelled", "exhausted",
           "readback", "record_request"]


@dataclass(frozen=True)
class Budget:
    """整轮硬上限与收尾预留。当前数值是明确记录的联调配置：先验证机制，正式数值待实测确定。"""

    max_calls: int = 12
    timeout_s: float = 300.0
    reserve_calls: int = 2
    warn_calls: int = 3
    reserve_time_s: float = 60.0

    def as_dict(self) -> dict:
        return asdict(self)


_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()
_INFLIGHT: dict[str, threading.Event] = {}


def _lock(registry: dict[str, threading.Lock], key: str) -> threading.Lock:
    with _LOCKS_GUARD:
        return registry.setdefault(key, threading.Lock())


def _session_lock(session_id: str) -> threading.Lock:
    return _lock(_LOCKS, f"session:{session_id}")


def request_lock(request_id: str) -> threading.Lock:
    """同一请求的并发提交在本进程内串行领取，后到者一定看得到先到者的在途登记。"""
    return _lock(_LOCKS, f"request:{request_id}")


def track(attempt_id: str) -> threading.Event:
    with _LOCKS_GUARD:
        return _INFLIGHT.setdefault(attempt_id, threading.Event())


def record_request(app, session_id: str, request_id: str, question: str, attachments: list[dict]):
    state = write_request(app.store, session_id, request_id, question, attachments)
    return state, read_request(app.store, request_id)


def start(app, session_id: str, request: dict, again: bool = False) -> tuple[dict, bool]:
    """为请求开一个尝试并固定本轮配置与预算。返回 (尝试, 是否本次新开)。

    请求的首个尝试只领取一次：并发同键重送里没领到的调用方拿到已有尝试，读回它的状态。
    ``again`` 用于用户明确按当前版本继续：在同一请求下另开一个尝试，沿原请求固定的配置与凭据版本。
    """
    attempts = request_attempts(app.store, request["request_id"])
    if attempts and not again:
        return attempts[-1], False
    descriptor = (attempts[-1]["facts"].get("config") if again and attempts else None) or describe(app.config())
    attempt = {
        "attempt_id": new_id("attempt"), "session_id": session_id, "request_id": request["request_id"],
        "number": len(attempts) + 1, "state": "queued", "question": request["question"],
        "attachments": request["attachments"], "config_version": descriptor["config_version"],
        "credential_version": descriptor["credential_version"], "budget": app.budget.as_dict(),
        "facts": {"calls": 0, "executions": 0, "data_seen": False, "candidate": None, "dispatches": [],
                  "browsed_results": [], "carried": {}, "config": descriptor},
        "stop_reason": None, "created_at": now(), "finished_at": None}
    if again:
        write_attempt(app.store, attempt)
    elif open_attempt(app.store, attempt) == "exists":
        return request_attempts(app.store, request["request_id"])[0], False
    append_event(app.store, session_id, attempt["attempt_id"], "progress", {"stage": "queued"})
    return attempt, True


def pinned_config(app, attempt: dict):
    """请求开始时固定的连接、模型、推理设置与凭据版本；整轮的分析、确认恢复和审核都沿用它。"""
    descriptor = attempt["facts"].get("config")
    return restore(descriptor, app.config_dir, app.legacy_env, env_file=app.env_file) if descriptor else app.config()


def execute(app, attempt: dict, *, resume_clock: Callable[[], float] = time) -> dict:
    """同一会话内一次只运行一个尝试；其余在此排队。未预期的异常也经运行出口留下真实终态。"""
    from data_kratos.runtime import _loop

    event = track(attempt["attempt_id"])
    try:
        with _session_lock(attempt["session_id"]):
            try:
                if attempt["facts"].get("resume_pending"):
                    outcome = claim_resume(app.store, attempt["attempt_id"], resume_clock())
                    if outcome != "claimed":
                        if outcome != "unavailable":
                            append_event(app.store, attempt["session_id"], attempt["attempt_id"], "turn_ended",
                                         {"state": "stopped", "reason": outcome})
                        return summary(app, attempt["request_id"])
                    attempt = read_attempt(app.store, attempt["attempt_id"])
                return _loop.run(app, attempt)
            except Exception as error:
                return _loop.fail(app, attempt["attempt_id"], error)
    finally:
        with _LOCKS_GUARD:
            _INFLIGHT.pop(attempt["attempt_id"], None)
        event.set()


def readback(app, attempt: dict) -> dict:
    """重送读回：已有尝试仍在本进程运行时等它结束，再按同一身份返回状态。"""
    with _LOCKS_GUARD:
        event = _INFLIGHT.get(attempt["attempt_id"])
    if event is not None:
        event.wait()
    return summary(app, attempt["request_id"])


def exhausted(attempt: dict, left: int, remaining: float) -> tuple[str, str] | None:
    """整轮余量：模型调用或运行时间已用尽时给出 (原因, 说明)，否则为 None。"""
    if left <= 0 or remaining <= 0:
        return "budget_exhausted", f"模型调用剩余 {left} 次，运行时间剩余 {remaining:.0f} 秒"
    return None


def summary(app, request_id: str, *, request: dict | None = None) -> dict:
    """请求的当前尝试与状态；重送或冷读都从这里取回同一身份。``asked_at`` 是请求提出的时刻。"""
    attempts = request_attempts(app.store, request_id)
    if not attempts:
        return {"request_id": request_id, "attempt_id": None, "state": "recorded"}
    attempt = attempts[-1]
    facts = attempt["facts"]
    if request is None:
        request = read_request(app.store, request_id)
    return {"request_id": request_id, "attempt_id": attempt["attempt_id"], "state": attempt["state"],
            "stop_reason": attempt["stop_reason"], "number": attempt["number"],
            "asked_at": request["created_at"] if request else None,
            "calls": len(facts["dispatches"]), "executions": facts["executions"],
            "answer_id": facts.get("answer_id"), "delivery": facts.get("delivery"),
            "card_id": facts.get("card_id") if attempt["state"] == "awaiting_confirmation" else None,
            "review": (facts.get("review") or {}).get("state")}


def latest(app, request_id: str) -> dict | None:
    attempts = request_attempts(app.store, request_id)
    return attempts[-1] if attempts else None


def is_cancelled(app, attempt_id: str) -> bool:
    return read_attempt_state(app.store, attempt_id) in (None, "cancelled")
