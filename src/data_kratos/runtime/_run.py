"""尝试生命周期：登记、会话内串行与读回。运行是唯一裁决取消、停止与正式提交的地方。"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass
from time import sleep, time

from data_kratos.contracts.clock import now
from data_kratos.contracts.ids import new_id
from data_kratos.llm.api import Unconfigured, describe, restore
from data_kratos.storage.api import (claim_queued_run, open_attempt, read_attempt, read_attempt_state, read_request,
                                     request_attempts, session_run_lock, settle_interrupted_runs, write_request)

__all__ = ["Budget", "start", "pinned_config", "wake", "summary", "latest", "is_cancelled", "exhausted",
           "readback"]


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
_WORKERS: dict[tuple, threading.Event] = {}


def _lock(registry: dict[str, threading.Lock], key: str) -> threading.Lock:
    with _LOCKS_GUARD:
        return registry.setdefault(key, threading.Lock())


def request_lock(request_id: str) -> threading.Lock:
    """同一请求的并发提交在本进程内串行领取，后到者一定看得到先到者的在途登记。"""
    return _lock(_LOCKS, f"request:{request_id}")


def track(attempt_id: str) -> threading.Event:
    with _LOCKS_GUARD:
        return _INFLIGHT.setdefault(attempt_id, threading.Event())


def start(app, session_id: str, request: dict) -> tuple[dict, bool]:
    """为请求开一个尝试并固定本轮配置与预算。返回 (尝试, 是否本次新开)。

    请求的首个尝试只领取一次：并发同键重送里没领到的调用方拿到已有尝试，读回它的状态。
    """
    attempts = request_attempts(app.store, request["request_id"])
    if attempts:
        open_attempt(app.store, {**attempts[-1], **request, "session_id": session_id})
        return attempts[-1], False
    try:
        attempt = _new_attempt(app, session_id, request)
    except Unconfigured:
        write_request(app.store, session_id, request["request_id"], request["question"], request["attachments"])
        raise
    if open_attempt(app.store, attempt) == "exists":
        return request_attempts(app.store, request["request_id"])[-1], False
    return attempt, True


def successor(app, card: dict, reply: dict) -> dict:
    previous = read_attempt(app.store, card["attempt_id"])
    request = read_request(app.store, card["request_id"])
    attempt = _new_attempt(app, card["session_id"], request, previous)
    attempt["facts"]["resume"] = {"card_id": card["card_id"], "questions": card["questions"],
                                  "reply": reply, "kind": "superseded"}
    attempt["facts"]["resume_pending"] = True
    return attempt


def _new_attempt(app, session_id: str, request: dict, previous: dict | None = None) -> dict:
    descriptor = (previous["facts"].get("config") if previous else None) or describe(app.config())
    return {
        "attempt_id": new_id("attempt"), "session_id": session_id, "request_id": request["request_id"],
        "number": previous["number"] + 1 if previous else 1, "state": "queued", "question": request["question"],
        "attachments": request["attachments"], "config_version": descriptor["config_version"],
        "credential_version": descriptor["credential_version"],
        "budget": previous["budget"] if previous else app.budget.as_dict(),
        "facts": {"calls": 0, "executions": 0, "data_seen": False, "candidate": None, "dispatches": [],
                  "browsed_results": [], "carried": {}, "config": descriptor},
        "stop_reason": None, "created_at": now(), "finished_at": None}


def pinned_config(app, attempt: dict):
    """请求开始时固定的连接、模型、推理设置与凭据版本；整轮的分析、确认恢复和审核都沿用它。"""
    descriptor = attempt["facts"].get("config")
    return restore(descriptor, app.config_dir, app.legacy_env, env_file=app.env_file) if descriptor else app.config()


def wake(app, session_id: str, resume_clock: Callable[[], float] = time) -> None:
    """唤醒会话工人。SQLite 决定领取顺序，线程只负责驱动。"""
    key = (app.store.root, session_id)
    with _LOCKS_GUARD:
        existing = _WORKERS.get(key)
        if existing is not None:
            existing.set()
            return
        signal = _WORKERS[key] = threading.Event()
        threading.Thread(target=_drain, args=(app, session_id, key, signal, resume_clock), daemon=True).start()


def _drain(app, session_id: str, key: tuple, signal: threading.Event, resume_clock) -> None:
    from data_kratos.runtime import _loop

    try:
        with session_run_lock(app.store, session_id):
            settle_interrupted_runs(app.store, session_id)
            while True:
                signal.clear()
                attempt = claim_queued_run(app.store, session_id, resume_clock())
                if attempt is None:
                    with _LOCKS_GUARD:
                        if not signal.is_set():
                            _WORKERS.pop(key)
                            return
                    continue
                identity = attempt["attempt_id"]
                track(identity)
                try:
                    if attempt["state"] == "running":
                        _loop.run(app, attempt)
                except Exception as error:
                    _loop.fail(app, identity, error)
                finally:
                    complete(identity)
    finally:
        with _LOCKS_GUARD:
            if _WORKERS.get(key) is signal:
                _WORKERS.pop(key)


def complete(attempt_id: str) -> None:
    with _LOCKS_GUARD:
        event = _INFLIGHT.pop(attempt_id, None)
        if event is not None:
            event.set()


def readback(app, attempt: dict) -> dict:
    """重送读回：已有尝试仍在本进程运行时等它结束，再按同一身份返回状态。"""
    key = (app.store.root, attempt["session_id"])
    while True:
        with _LOCKS_GUARD:
            event = _INFLIGHT.get(attempt["attempt_id"])
            worker = _WORKERS.get(key)
        current = summary(app, attempt["request_id"])
        if worker is None or (event is None and current["state"] not in ("queued", "running", "drafted", "committing")):
            return current
        if event is not None:
            event.wait(0.05)
        else:
            sleep(0.05)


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
