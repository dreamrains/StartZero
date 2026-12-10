"""分析与审核共用的首写许可、调用记账和在途取消。"""

from __future__ import annotations

from hashlib import sha256

from data_kratos.context.api import prompt_sections
from data_kratos.contracts.clock import now
from data_kratos.contracts.codec import encode
from data_kratos.contracts.ids import new_id
from data_kratos.llm.api import ModelRequest, ResolvedConfig, stream_request
from data_kratos.runtime import _run
from data_kratos.storage.api import count_model_calls, finish_model_call, model_dispatch, put_artifact


class DispatchDeclined(Exception):
    def __init__(self, reason: str, detail: str = ""):
        super().__init__(reason)
        self.reason, self.detail = reason, detail


def check(app, attempt: dict, left: int, clock) -> None:
    if _run.is_cancelled(app, attempt["attempt_id"]):
        raise DispatchDeclined("cancelled")
    exhausted = _run.exhausted(attempt, left, attempt["facts"]["deadline_epoch"] - clock())
    if exhausted:
        raise DispatchDeclined(*exhausted)


def _input_segments(request: ModelRequest, capacity: dict) -> dict:
    """按实际派发消息摘要登记各适用输入段，不另存正文。"""
    system, *messages = request.messages
    segments = dict.fromkeys(("main_prompt", "tools", "context", "handoff", "review_rules"))
    segments["context"] = {"sha256": sha256(encode(messages)).hexdigest()}
    if request.purpose == "review":
        segments["review_rules"] = {"sha256": sha256(system["content"].encode("utf-8")).hexdigest()}
        return segments
    main, handoff, version = prompt_sections(system["content"])
    segments["main_prompt"] = {"sha256": sha256(main.encode("utf-8")).hexdigest()}
    if request.tools:
        segments["tools"] = {"sha256": sha256(encode(request.tools)).hexdigest()}
    if capacity.get("converged"):
        segments["context"]["converged"] = True
    if handoff is not None:
        segments["handoff"] = {"version": version, "sha256": sha256(handoff.encode("utf-8")).hexdigest()}
    return segments


def send(app, attempt: dict, request: ModelRequest, config: ResolvedConfig, capacity: dict, clock, validate, *, revisions=()):
    store, facts = app.store, attempt["facts"]
    session_id, attempt_id, request_id = (attempt[key] for key in ("session_id", "attempt_id", "request_id"))
    call_id = new_id("call")
    is_review = request.purpose == "review"
    material = {"messages": request.messages}
    if not is_review:
        material["tools"] = request.tools
    request_bytes = encode(material)

    def cancelled() -> bool:
        return clock() >= facts["deadline_epoch"] or _run.is_cancelled(app, attempt_id)

    def dispatch(wire, write) -> None:
        # 写入抛错时也已开始，先持久登记，再交传输归类终止。
        error = None
        with model_dispatch(store) as register:
            used = count_model_calls(store, session_id, request_id)
            left = attempt["budget"]["max_calls"] - used
            check(app, attempt, left, clock)
            validate()
            if capacity.get("input_sha256") not in (None, wire.body_sha256):
                raise DispatchDeclined("capacity_unconfirmed", "实际请求与派发前计量的请求不一致")
            request_sha = put_artifact(store, request_bytes)
            check(app, attempt, left, clock)
            dispatched_facts = {**facts, "dispatches": [*facts["dispatches"], call_id]}
            if is_review:
                dispatched_facts["review"] = {"state": "running", "call_id": call_id}
            if revisions:
                dispatched_facts["revisions"] = [*(facts.get("revisions") or []), *[
                    {"input_id": item["input_id"], "text": item["text"], "call_id": call_id} for item in revisions]]
            register({"call_id": call_id, "session_id": session_id, "attempt_id": attempt_id,
                      "request_id": request_id, "purpose": request.purpose, "step": used + 1,
                      "config_version": config.config_version, "credential_version": config.credential_version,
                      "wire": {**wire.as_dict(), "segments": _input_segments(request, capacity)},
                      "request_sha": request_sha, "capacity": capacity,
                      "started_at": now()}, dispatched_facts, revisions)
            check(app, attempt, left, clock)
            try:
                write()
            except Exception as exc:
                error = exc
        facts.update(dispatched_facts)
        if error is not None:
            raise error

    reply = stream_request(request, config, app.transport, cancelled, dispatch=dispatch)
    if not reply.dispatched:
        return reply, None
    calls = [] if is_review else [{"id": call.id, "name": call.name, "arguments": call.arguments,
                                   "complete": call.complete} for call in reply.calls]
    finish_model_call(store, call_id, {"termination": reply.termination, "usage": reply.usage,
                                     "returned_model": reply.returned_model, "upstream_id": reply.upstream_id,
                                     "detail": reply.detail, "reply": {"text": reply.text, "calls": calls},
                                     "finished_at": now()})
    return reply, call_id
