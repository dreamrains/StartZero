"""派发前计量：匹配 tokenizer 与官方对话模板渲染完整拟发请求后计数。

已核实的文本路径上这是输入计数的主判据；没有匹配资产时返回 None，由调用方按无法确认处理。
"""

from __future__ import annotations

import json
from copy import deepcopy
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

from data_kratos.contracts.errors import Unavailable
from data_kratos.llm import _wire

ASSETS = Path(__file__).resolve().parent / "assets"
SOFT_TARGET = 65_536
BYTES_TARGET = 196_608  # 请求体的 UTF-8 字节软目标；与 token 软目标分别比较，文本占比高的请求由它先触发
MARGIN_RATIO = 10


@lru_cache(maxsize=None)
def _loader(name: str):
    folder = ASSETS / name
    if not folder.exists():
        return None
    from jinja2.sandbox import ImmutableSandboxedEnvironment
    from tokenizers import Tokenizer

    manifest = json.loads((folder / "manifest.json").read_text("utf-8"))
    for file in ("tokenizer.json", "chat_template.jinja"):
        data = (folder / file).read_bytes()
        if sha256(data).hexdigest() != manifest["files"][file]["sha256"]:
            raise Unavailable(f"计数资产 {name}/{file} 与固定修订的摘要不符")
    environment = ImmutableSandboxedEnvironment(trim_blocks=True, lstrip_blocks=True,
                                                extensions=["jinja2.ext.loopcontrols"])
    environment.filters["tojson"] = json.dumps
    return (environment.from_string((folder / "chat_template.jinja").read_text("utf-8")),
            Tokenizer.from_file(str(folder / "tokenizer.json")), manifest["revision"])


def count_input(tokenizer_name: str | None, messages: list[dict], tools: list[dict] | None,
                reasoning_effort: str | None) -> int | None:
    """API 的字符串工具参数按模板需要解析为对象后再渲染；对完整文本分词，不重复加特殊 token。"""
    loaded = _loader(tokenizer_name) if tokenizer_name else None
    if loaded is None:
        return None
    template, tokenizer, _ = loaded
    renderable = deepcopy(messages)
    for message in renderable:
        for call in message.get("tool_calls") or ():
            try:
                call["function"]["arguments"] = json.loads(call["function"]["arguments"])
            except ValueError:
                pass
    kwargs = {"messages": renderable, "tools": tools or None, "add_generation_prompt": True}
    if reasoning_effort is not None:
        kwargs["reasoning_effort"] = reasoning_effort
    return len(tokenizer.encode(template.render(**kwargs), add_special_tokens=False).ids)


def assess(config, messages: list[dict], tools: list[dict] | None, reasoning_effort: str | None,
           max_tokens: int) -> dict:
    """全请求计量：扣除本次输出预留与 10% 余量后比较窗口。区分已证实超限与无法确认。

    另记实际拟发请求体的 UTF-8 字节数：它与 token 软目标分别比较，任一越过即触发收敛，不与 token 上限相加。
    """
    window = config.profile.context_tokens
    try:
        count = count_input(config.profile.tokenizer, messages, tools, reasoning_effort)
    except (OSError, Unavailable):
        count = None
    wire = _wire.build_body(
        messages, tools, model=config.model, max_tokens=max_tokens, reasoning_effort=reasoning_effort
    )[1]
    margin = window // MARGIN_RATIO if window else None
    report = {"input_tokens": count, "max_tokens": max_tokens, "context_tokens": window,
              "count_source": "tokenizer" if count is not None else "unconfirmed",
              "margin_tokens": margin, "max_input_tokens": config.max_input_tokens,
              "soft_target": SOFT_TARGET, "bytes_target": BYTES_TARGET, "input_bytes": wire.body_bytes,
              "input_sha256": wire.body_sha256, "bytes_exceeded": wire.body_bytes > BYTES_TARGET,
              "soft_exceeded": count is not None and count > SOFT_TARGET}
    if not window or count is None:
        return {**report, "decision": "unconfirmed",
                "reason": "缺少匹配的计数资产或模型窗口资料，无法确认容量"}
    limit = window - margin - max_tokens
    if config.max_input_tokens is not None:
        limit = min(limit, config.max_input_tokens)
    return {**report, "decision": "over" if count > limit else "ok", "limit": limit,
            "near_limit": count > limit - max_tokens}
