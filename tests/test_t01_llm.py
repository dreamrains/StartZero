"""模型接口离线回放：传参、流解码、终止分类与记录脱敏。"""

import json
from dataclasses import replace

from data_kratos.llm._wire import HttpStatusError, TransportError
from data_kratos.llm.api import GLM_5_3_FLASH, ModelRequest, ResolvedConfig, ScriptedTransport, sse, stream_request

KEY = "sk-secret-KEY-000000000000"
REQUEST = ModelRequest(purpose="analysis", max_tokens=4096, messages=[{"role": "user", "content": "你好"}])


def config(**changes):
    base = ResolvedConfig("saved", "zhipu", "openai-chat-completions", "https://example.test/v4",
                          "glm-5.3-flash", "", KEY, "local-v1", "cred-1", GLM_5_3_FLASH)
    return replace(base, **changes)


def replay(lines, request=REQUEST, **changes):
    transport = ScriptedTransport([lambda body: lines])
    return stream_request(request, config(**changes), transport), transport


def test_text_reply_and_wire_record():
    reply, transport = replay(sse(text="你好", usage={"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}))
    assert (reply.ok, reply.termination, reply.text, reply.usage["prompt_tokens"]) == (True, "stop", "你好", 5)
    sent = transport.sent[0]
    assert sent["url"] == "https://example.test/v4/chat/completions" and sent["authorization_present"]
    assert "reasoning_effort" not in sent["body"], "空设置省略字段"
    assert (sent["body"]["model"], sent["body"]["max_tokens"], sent["body"]["stream"]) == ("glm-5.3-flash", 4096, True)
    assert "tools" not in sent["body"]
    assert KEY not in json.dumps(reply.wire.as_dict())


def test_explicit_and_purpose_default_reasoning():
    assert config().effective_reasoning("analysis") is None
    assert config().effective_reasoning("review") == "low"
    assert config(reasoning_effort="high").effective_reasoning("review") == "high"
    _, transport = replay(sse(text="ok"), replace(REQUEST, reasoning_effort="low"))
    assert transport.sent[0]["body"]["reasoning_effort"] == "low"


def test_complete_tool_calls_are_confirmed():
    reply, _ = replay(sse(calls=[("call_1", "run_analysis", '{"mode":"method"}')], finish="tool_calls"))
    call = reply.calls[0]
    assert reply.termination == "tool_calls" and call.complete
    assert (call.id, call.name, json.loads(call.arguments)) == ("call_1", "run_analysis", {"mode": "method"})


def test_truncated_tool_arguments_are_not_complete():
    reply, _ = replay(sse(calls=[("call_1", "run_analysis", '{"mode":"meth')], finish="length"))
    assert reply.termination == "length" and not reply.ok
    assert not reply.calls[0].complete and "未完整" in reply.calls[0].problem


def test_fragmented_tool_call_deltas_are_merged():
    reply, _ = replay([
        'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"c1","type":"function","function":{"name":"inspect","arguments":""}}]}}]}',
        'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":"{\\"kind\\":"}}]}}]}',
        'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":"\\"source\\"}"}}]}}]}',
        'data: {"choices":[{"delta":{},"finish_reason":"tool_calls"}],"usage":{"prompt_tokens":10}}',
        "data: [DONE]",
    ])
    assert reply.calls[0].complete and json.loads(reply.calls[0].arguments) == {"kind": "source"}
    assert reply.usage == {"prompt_tokens": 10}


def test_interrupted_and_unconfirmed_streams():
    cases = [
        ("interrupted", sse(text="半截", done=False)),
        ("interrupted", ['data: {"choices":[{"delta":{"content":"x"},"finish_reason":null}]}', "data: [DONE]"]),
        ("stream_error", ['data: {"error":{"code":"1210","message":"rate limited"}}']),
        ("protocol_error", ["data: not-json"]),
    ]
    for termination, lines in cases:
        reply, _ = replay(lines)
        assert reply.termination == termination and not reply.ok, termination


def test_transport_and_http_failures_are_classified():
    cases = [
        (HttpStatusError(401, "auth_rejected", "bad key"), "auth_rejected"),
        (HttpStatusError(429, "rate_limited"), "rate_limited"),
        (HttpStatusError(503, "upstream_error"), "upstream_error"),
        (HttpStatusError(200, "protocol_error", "上游未返回事件流"), "protocol_error"),
        (TransportError("timeout"), "timeout"),
        (TransportError("network"), "network"),
        (TransportError("script_exhausted", "回放脚本已用尽"), "script_exhausted"),
    ]
    for error, termination in cases:
        transport = ScriptedTransport([lambda body: error])
        reply = stream_request(REQUEST, config(), transport)
        assert reply.termination == termination and not reply.ok
        assert reply.wire is not None and reply.text == ""
