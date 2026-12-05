"""尝试生命周期：登记、会话内串行与读回。运行是唯一裁决取消、停止与正式提交的地方。"""

from __future__ import annotations

import threading
from dataclasses import asdict, dataclass

from data_kratos.contracts.clock import now
from data_kratos.contracts.ids import new_id
from data_kratos.storage.api import (append_event, read_attempt, read_request, request_attempts,
                                     write_attempt, write_request)

__all__ = ["Budget", "start", "execute", "summary", "latest", "is_cancelled", "record_request"]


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


def _session_lock(session_id: str) -> threading.Lock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(session_id, threading.Lock())


def record_request(app, session_id: str, request_id: str, question: str, attachments: list[dict]):
    state = write_request(app.store, session_id, request_id, question, attachments)
    return state, read_request(app.store, request_id)


def start(app, session_id: str, request: dict, number: int | None = None) -> dict:
    """为请求开一个尝试并固定本轮配置与预算。"""
    config = app.config()
    number = number if number is not None else len(request_attempts(app.store, request["request_id"])) + 1
    attempt = {
        "attempt_id": new_id("attempt"), "session_id": session_id, "request_id": request["request_id"],
        "number": number, "state": "queued", "question": request["question"],
        "attachments": request["attachments"], "config_version": config.config_version,
        "credential_version": config.credential_version, "budget": app.budget.as_dict(),
        "facts": {"calls": 0, "executions": 0, "data_seen": False, "candidate": None, "dispatches": [],
                  "reused": [], "carried": {}},
        "stop_reason": None, "created_at": now(), "finished_at": None}
    write_attempt(app.store, attempt)
    append_event(app.store, session_id, attempt["attempt_id"], "progress", {"stage": "queued"})
    return attempt


def execute(app, attempt: dict) -> dict:
    """同一会话内一次只运行一个尝试；其余在此排队。"""
    from data_kratos.runtime import _loop

    with _session_lock(attempt["session_id"]):
        return _loop.run(app, attempt)


def summary(app, request_id: str) -> dict:
    """请求的当前尝试与状态；重送或冷读都从这里取回同一身份。"""
    attempts = request_attempts(app.store, request_id)
    if not attempts:
        return {"request_id": request_id, "attempt_id": None, "state": "recorded"}
    attempt = attempts[-1]
    facts = attempt["facts"]
    return {"request_id": request_id, "attempt_id": attempt["attempt_id"], "state": attempt["state"],
            "stop_reason": attempt["stop_reason"], "number": attempt["number"],
            "calls": len(facts["dispatches"]), "executions": facts["executions"],
            "answer_id": facts.get("answer_id"), "delivery": facts.get("delivery"),
            "card_id": facts.get("card_id") if attempt["state"] == "awaiting_confirmation" else None,
            "review": (facts.get("review") or {}).get("state")}


def latest(app, request_id: str) -> dict | None:
    attempts = request_attempts(app.store, request_id)
    return attempts[-1] if attempts else None


def is_cancelled(app, attempt_id: str) -> bool:
    current = read_attempt(app.store, attempt_id)
    return current is None or current["state"] == "cancelled"
