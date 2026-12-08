"""回放传输：按顺序执行脚本，脚本看到的是实际请求体。真实接入与回放共用 ``stream_request``。"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from typing import Callable

from data_kratos.llm._wire import TransportError

Step = Callable[[dict], Iterable[str] | Exception]


class ScriptedTransport:
    def __init__(self, steps: list[Step]):
        self.steps = list(steps)
        self.sent: list[dict] = []

    def send(self, url: str, body: bytes, headers: dict, cancelled=None, *, first_write=None) -> Iterator[bytes]:
        """脚本回包一律完整送达（包括取消之后才到的迟到回包）；``cancel_signal`` 记下运行是否给了中止信号。"""
        request = json.loads(body)
        def record():
            self.sent.append({"url": url, "body": request, "authorization_present": "Authorization" in headers,
                              "cancel_signal": cancelled is not None})

        if first_write is None:
            record()
        else:
            first_write(record)
        if not self.steps:
            raise TransportError("script_exhausted", "回放脚本已用尽，仍有模型派发")
        outcome = self.steps.pop(0)(request)
        if isinstance(outcome, Exception):
            raise outcome
        for line in outcome:
            yield line.encode("utf-8")


def sse(text: str = "", calls: Iterable[tuple[str, str, str]] = (), finish: str = "stop",
        usage: dict | None = None, done: bool = True) -> list[str]:
    """生成一段事件流。``calls`` 为 ``(id, name, arguments_json)``。"""
    frames = [{"choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}}]}]
    for index, (call_id, name, arguments) in enumerate(calls):
        frames.append({"choices": [{"index": 0, "delta": {"tool_calls": [{
            "index": index, "id": call_id, "type": "function",
            "function": {"name": name, "arguments": arguments}}]}}]})
    if text:
        frames.append({"choices": [{"index": 0, "delta": {"content": text}}]})
    final = {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}
    if usage is not None:
        final["usage"] = usage
    frames.append(final)
    lines = ["data: " + json.dumps(frame, ensure_ascii=False, separators=(",", ":")) for frame in frames]
    return lines + (["data: [DONE]"] if done else [])
