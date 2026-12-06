"""模型接口：配置解析、实际传输与用量。会话运行决定派发，回放只替换 Transport。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Callable, Iterator, Protocol

from data_kratos.llm import _count, _wire
from data_kratos.llm._config import (GLM_5_3_FLASH, PRESET, PROTOCOL, ModelProfile, ResolvedConfig,
                                     Unconfigured, default_config_dir, describe, profile_for, resolve_config,
                                     restore, settings_status, test_and_save)
from data_kratos.llm._http import HttpTransport
from data_kratos.llm._replay import ScriptedTransport, sse

__all__ = ["Transport", "HttpTransport", "ScriptedTransport", "sse", "ModelRequest", "ModelReply",
           "ToolCall", "WireRecord", "ResolvedConfig", "ModelProfile", "Unconfigured",
           "PRESET", "PROTOCOL", "GLM_5_3_FLASH", "profile_for", "default_config_dir",
           "resolve_config", "describe", "restore", "settings_status", "test_and_save", "stream_request",
           "count_input", "assess_capacity"]


class Transport(Protocol):
    def send(self, url: str, body: bytes, headers: dict, cancelled: Callable[[], bool] | None = None
             ) -> Iterator[bytes]: ...


ToolCall = _wire.ToolCall
WireRecord = _wire.WireRecord


@dataclass(frozen=True)
class ModelRequest:
    purpose: str
    max_tokens: int
    messages: list[dict]
    reasoning_effort: str | None = None
    tools: list[dict] | None = None


@dataclass(frozen=True)
class ModelReply:
    """终止状态如实反映上游回包；``ok`` 只在协议确认完整回复时为真。"""

    termination: str
    text: str = ""
    calls: tuple[_wire.ToolCall, ...] = ()
    reasoning: str = ""
    finish_reason: str | None = None
    usage: dict | None = None
    returned_model: str | None = None
    upstream_id: str | None = None
    detail: str = ""
    wire: _wire.WireRecord | None = None

    @property
    def ok(self) -> bool:
        return self.termination in _wire.COMPLETE_FINISH


def stream_request(request: ModelRequest, config: ResolvedConfig, transport: Transport | None = None,
                   cancelled: Callable[[], bool] | None = None) -> ModelReply:
    """``cancelled`` 是运行给出的中止信号：在途传输收到后关闭，并如实回报为取消。"""
    transport = transport or HttpTransport()
    body, record = _wire.build_body(
        request.messages, request.tools, model=config.model, max_tokens=request.max_tokens,
        reasoning_effort=request.reasoning_effort)
    headers = {"Authorization": f"Bearer {config.credential}", "Content-Type": "application/json",
               "Accept": "text/event-stream"}
    try:
        outcome = _wire.parse_sse(transport.send(config.endpoint, body, headers, cancelled))
    except _wire.HttpStatusError as error:
        return ModelReply(error.kind, detail=f"HTTP {error.status}：{error.detail[:200]}", wire=record)
    except _wire.TransportError as error:
        return ModelReply(error.kind, detail=error.detail, wire=record)
    except ValueError as error:
        return ModelReply("protocol_error", detail=f"事件流含非法 JSON：{error}", wire=record)
    common = dict(calls=tuple(_wire.confirm_calls(outcome)), usage=outcome.usage,
                  returned_model=outcome.returned_model, upstream_id=outcome.upstream_id,
                  wire=record)
    if outcome.stream_error:
        return ModelReply("stream_error", detail=json.dumps(outcome.stream_error, ensure_ascii=False)[:300], **common)
    if outcome.finish_reason is None or not outcome.done:
        return ModelReply("interrupted", text=outcome.text, reasoning=outcome.reasoning,
                          detail="事件流在协议确认完整回复前结束", **common)
    return ModelReply(outcome.finish_reason, text=outcome.text, reasoning=outcome.reasoning,
                      finish_reason=outcome.finish_reason, **common)


count_input = _count.count_input
assess_capacity = _count.assess
