"""OpenAI 兼容 Chat Completions 的请求编码与 SSE 解码。传输由 Transport 注入。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Iterable

COMPLETE_FINISH = ("stop", "tool_calls")


class TransportError(Exception):
    """连接、超时、网络或取消类失败。"""

    def __init__(self, kind: str, detail: str = ""):
        super().__init__(detail or kind)
        self.kind = kind
        self.detail = detail


class HttpStatusError(Exception):
    """上游返回非 200，或 200 但不是事件流。``kind`` 是可确认的原因类别。"""

    def __init__(self, status: int, kind: str, detail: str = ""):
        super().__init__(detail or kind)
        self.status = status
        self.kind = kind
        self.detail = detail


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str
    complete: bool
    problem: str = ""


@dataclass(frozen=True)
class WireRecord:
    """序列化传输后的实际字段。凭据与鉴权头不进入记录。"""

    model: str
    max_tokens: int | None
    reasoning_effort: str | None
    tool_count: int
    message_count: int
    body_bytes: int
    body_sha256: str

    def as_dict(self) -> dict:
        return {"model": self.model, "stream": True, "max_tokens": self.max_tokens,
                "reasoning_effort": self.reasoning_effort,
                "reasoning_effort_sent": self.reasoning_effort is not None,
                "tool_count": self.tool_count, "message_count": self.message_count,
                "body_bytes": self.body_bytes, "body_sha256": self.body_sha256}


def build_body(messages: list[dict], tools: list[dict] | None, *, model: str,
               max_tokens: int, reasoning_effort: str | None) -> tuple[bytes, WireRecord]:
    body = {"model": model, "messages": messages, "stream": True, "max_tokens": max_tokens}
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    if reasoning_effort is not None:
        body["reasoning_effort"] = reasoning_effort
    encoded = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return encoded, WireRecord(model, max_tokens, reasoning_effort, len(tools or []),
                               len(messages), len(encoded), sha256(encoded).hexdigest())


@dataclass
class PartialCall:
    id: str = ""
    name: str = ""
    arguments: str = ""


@dataclass
class StreamOutcome:
    text: str = ""
    reasoning: str = ""
    finish_reason: str | None = None
    usage: dict | None = None
    returned_model: str | None = None
    upstream_id: str | None = None
    done: bool = False
    stream_error: dict | None = None
    calls: list[PartialCall] = field(default_factory=list)


def parse_sse(lines: Iterable) -> StreamOutcome:
    """合并流分片。``[DONE]`` 只在这里识别；缺结束标记由调用方按真实状态收口。"""
    out = StreamOutcome()
    slots: dict[int, dict] = {}
    for raw in lines:
        line = (raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw).strip()
        if not line.startswith("data:"):
            continue
        event = line[5:].strip()
        if event == "[DONE]":
            out.done = True
            break
        frame = json.loads(event)
        if frame.get("error"):
            out.stream_error = frame["error"]
            break
        if frame.get("usage"):
            out.usage = frame["usage"]
        if frame.get("model"):
            out.returned_model = frame["model"]
        if frame.get("id"):
            out.upstream_id = frame["id"]
        for choice in frame.get("choices") or ():
            if choice.get("finish_reason") is not None:
                out.finish_reason = choice["finish_reason"]
            delta = choice.get("delta") or {}
            if delta.get("content"):
                out.text += delta["content"]
            if delta.get("reasoning_content"):
                out.reasoning += delta["reasoning_content"]
            for call in delta.get("tool_calls") or ():
                slot = slots.setdefault(call.get("index", 0), {"id": "", "name": "", "arguments": ""})
                function = call.get("function") or {}
                if call.get("id"):
                    slot["id"] = call["id"]
                if function.get("name"):
                    slot["name"] += function["name"]
                if function.get("arguments"):
                    slot["arguments"] += function["arguments"]
    out.calls = [PartialCall(**slots[index]) for index in sorted(slots)]
    return out


def confirm_calls(outcome: StreamOutcome) -> list[ToolCall]:
    """只有协议确认完整且参数是 JSON 对象的调用才算完整。"""
    finished = outcome.done and outcome.finish_reason in COMPLETE_FINISH
    calls = []
    for call in outcome.calls:
        problem = ""
        if not finished:
            problem = "工具参数未完整收到"
        elif not call.id or not call.name:
            problem = "工具调用缺少身份或名称"
        else:
            try:
                if not isinstance(json.loads(call.arguments or "{}"), dict):
                    problem = "工具参数不是 JSON 对象"
            except ValueError:
                problem = "工具参数不是合法 JSON"
        calls.append(ToolCall(call.id, call.name, call.arguments, not problem, problem))
    return calls
