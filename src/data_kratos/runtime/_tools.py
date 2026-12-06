"""模型工具面：三个稳定入口的定义、派发前校验与执行。方案 B 把方法短提示挂在 inspect 的说明里。"""

from __future__ import annotations

import json

from data_kratos.analysis.api import catalog as method_catalog
from data_kratos.analysis.api import python_note
from data_kratos.analysis.api import execute as analysis_execute
from data_kratos.analysis.api import search_methods, signature
from data_kratos.contracts.clock import now
from data_kratos.contracts.codec import compact
from data_kratos.contracts.errors import Denied, Invalid, KratosError
from data_kratos.contracts.ids import new_id
from data_kratos.evidence.read_api import answer_view, read_members, read_ref
from data_kratos.llm.api import ToolCall
from data_kratos.sources.read_api import detail, list_sources, read_version
from data_kratos.storage.api import find_card, read_source_description, write_card

__all__ = ["tool_definitions", "dispatch", "error_packet", "dumps"]

INSPECT_KINDS = ("sources", "source", "method", "result", "answer")


def dumps(payload) -> str:
    return compact(payload)


def tool_definitions(modes: tuple[str, ...], hints: list[dict]) -> list[dict]:
    """工具定义只供短提示；签名、长结果、历史原文和证据按精确身份读取。"""
    method_hint = "；".join(f"{item['id']}（{item['title']}）：{item['hint']}" for item in hints) or "暂无"
    definitions = [
        {"type": "function", "function": {
            "name": "inspect",
            "description": "只读。按身份读取来源、方法资料和工具结果。kind=sources：会话内可读取的来源；"
                           "kind=source：来源详情（列类型、行数、预览、已确认的来源说明）；"
                           "kind=method：按 query 找候选方法，或按 ref 读完整签名；kind=result：按 ref 读完整结果；"
                           "kind=answer：按 answer:<id> 读回此前的正式答复，沿用其产物，不必重算。"
                           f"方法短提示：{method_hint}",
            "parameters": {"type": "object", "properties": {
                "kind": {"type": "string", "enum": list(INSPECT_KINDS)},
                "ref": {"type": "string", "description": "精确引用：source:名称:vN、方法版本 ID、result:... 或 answer:<answer_id>"},
                "query": {"type": "string", "description": "方法查找词"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200,
                          "description": "source 给了才带预览行（1—50）；result 的分页大小"},
                "offset": {"type": "integer", "minimum": 0, "description": "result 分页起点"}},
                "required": ["kind"], "additionalProperties": False}}},
        {"type": "function", "function": {
            "name": "run_analysis",
            "description": "对已绑定的输入执行已登记的标准方法或本地 Python，返回短回包：每个结果带 ref"
                           "（稳定身份，可用 inspect 读取完整内容）、product_ref（作者引用，如 p1）、"
                           "必要口径和真实执行状态。参数不合法或无权读取时在执行前返回具体错误位置，改正后可重试。"
                           + python_note(),
            "parameters": {"type": "object", "properties": {
                "mode": {"type": "string", "enum": list(modes)},
                "inputs": {"type": "array", "items": {"type": "object", "properties": {
                    "name": {"type": "string", "description": "本次调用内的别名"},
                    "ref": {"type": "string", "description": "来源引用，如 source:orders:v1"}},
                    "required": ["name", "ref"], "additionalProperties": False}},
                "method": {"type": "string", "description": "带版本的方法 ID，如 describe.numeric@1"},
                "args": {"type": "object", "description": "方法参数，按签名填写"},
                "code": {"type": "string", "description": "python 模式的代码"},
                "timeout": {"type": "integer", "minimum": 1, "maximum": 30,
                            "description": "python 模式的超时秒数，默认 30"}},
                "required": ["mode", "inputs"], "additionalProperties": False}}},
        {"type": "function", "function": {
            "name": "ask_user",
            "description": "只有未确认的业务口径会实质改变结果、且用户能裁定时才提问；用户已明确的口径直接执行，"
                           "方法选择和技术问题自行处理。答复后沿同一尝试继续。",
            "parameters": {"type": "object", "properties": {
                "subjects": {"type": "array", "minItems": 1, "maxItems": 4, "items": {"type": "string"},
                             "description": "问题涉及的确切来源引用，如 source:orders:v1"},
                "questions": {"type": "array", "minItems": 1, "maxItems": 4, "items": {
                    "type": "object", "properties": {
                        "id": {"type": "string", "description": "题位标识，答复按它对应"},
                        "question": {"type": "string", "description": "具体问题"},
                        "impact": {"type": "string", "description": "不同选择的实际差异"},
                        "options": {"type": "array", "minItems": 2, "items": {
                            "type": "object", "properties": {"id": {"type": "string"}, "label": {"type": "string"}},
                            "required": ["id", "label"], "additionalProperties": False}}},
                    "required": ["id", "question", "impact", "options"], "additionalProperties": False}}},
                "required": ["subjects", "questions"], "additionalProperties": False}}},
    ]
    return definitions


def error_packet(error: Exception) -> dict:
    packet = {"error": type(error).__name__, "message": str(error), "not_executed": True}
    for key in ("reason", "path"):
        if getattr(error, key, None):
            packet[key] = getattr(error, key)
    return packet


def dispatch(app, attempt: dict, call: ToolCall, call_id: str, cancelled=None, remaining: dict | None = None):
    """返回回包与「是否把业务数值带入了模型视图」。错误回给同一调用，不向外抛。"""
    try:
        args = json.loads(call.arguments)
        if not isinstance(args, dict):
            raise Invalid("工具参数须为 JSON 对象")
        if call.name == "inspect":
            return inspect(app, attempt, args)
        if call.name == "run_analysis":
            return run_analysis(app, attempt, args, call_id, cancelled, (remaining or {}).get("clock")), True
        if call.name == "ask_user":
            return ask_user(app, attempt, args, call_id, remaining or {}), False
        raise Invalid(f"未知工具：{call.name}")
    except KratosError as error:
        return error_packet(error), False


def ask_user(app, attempt: dict, args: dict, call_id: str, remaining: dict) -> dict:
    """结构合法且引用可读才形成待答卡：卡、题目、绑定的来源版、原尝试与剩余余量同一事务保存。

    不合法时抛 ``Invalid``，原调用以具体原因闭合且零卡；同一调用重送读回已保存的卡。
    """
    saved = find_card(app.store, attempt["attempt_id"], call_id)
    if saved is not None:
        return _waiting(saved)
    questions = _questions(args.get("questions"))
    bindings = _subjects(app, attempt["session_id"], args.get("subjects"))
    facts = attempt["facts"]
    facts["card_id"] = new_id("card")
    card = {"card_id": facts["card_id"], "session_id": attempt["session_id"], "request_id": attempt["request_id"],
            "attempt_id": attempt["attempt_id"], "call_id": call_id, "questions": questions, "bindings": bindings,
            "frozen": {"remaining_calls": remaining.get("calls", 0), "remaining_seconds": remaining.get("seconds", 0.0)},
            "created_at": now()}
    if write_card(app.store, card, facts) != "applied":
        facts.pop("card_id", None)
        raise Denied("not_running", "当前尝试已不在运行，未形成待答卡")
    return _waiting(card)


def _waiting(card: dict) -> dict:
    return {"status": "awaiting_confirmation", "card_id": card["card_id"], "questions": card["questions"],
            "message": "已向用户提问。本轮在此等待确认，用户答复后按所选口径继续。"}


def _questions(value) -> list[dict]:
    """宿主只核可验证的结构：1—4 题，题位可唯一定位，问题非空，每题至少两个可区分的选项。

    题位标识的长短、选项的多少没有设计依据，宿主不设额外上限；题义由模型负责。
    """
    path = ["questions"]
    if not isinstance(value, list) or not 1 <= len(value) <= 4:
        raise Invalid("questions 须为 1—4 题", path)
    questions, ids = [], set()
    for index, item in enumerate(value):
        here = path + [index]
        if not isinstance(item, dict) or set(item) - {"id", "question", "impact", "options"}:
            raise Invalid("每题须为对象，只含 id、question、impact、options", here)
        question_id = item.get("id")
        if not isinstance(question_id, str) or not question_id.strip():
            raise Invalid("题位 id 须为非空字符串", here + ["id"])
        if question_id in ids:
            raise Invalid(f"题位重复：{question_id}", here + ["id"])
        ids.add(question_id)
        if not isinstance(item.get("question"), str) or not item["question"].strip():
            raise Invalid("问题不能为空", here + ["question"])
        if not isinstance(item.get("impact"), str):
            raise Invalid("impact 须为文本", here + ["impact"])
        options = item.get("options")
        if not isinstance(options, list) or len(options) < 2:
            raise Invalid("每题须有至少 2 个选项", here + ["options"])
        seen = set()
        for option in options:
            if (not isinstance(option, dict) or set(option) != {"id", "label"}
                    or not all(isinstance(option[key], str) and option[key].strip() for key in ("id", "label"))):
                raise Invalid("选项须为含非空 id 与 label 的对象", here + ["options"])
            if option["id"] in seen:
                raise Invalid(f"选项重复：{option['id']}", here + ["options"])
            seen.add(option["id"])
        questions.append({"id": question_id, "question": item["question"].strip(), "impact": item["impact"].strip(),
                          "options": [{"id": o["id"], "label": o["label"].strip()} for o in options]})
    return questions


def _subjects(app, session_id: str, value) -> list[dict]:
    """问题涉及的真实对象：会话内当前可读的确切来源版，卡绑定到它。"""
    if not isinstance(value, list) or not 1 <= len(value) <= 4:
        raise Invalid("subjects 须为 1—4 个来源引用", ["subjects"])
    bindings = []
    for index, ref in enumerate(value):
        if not isinstance(ref, str) or ":v" not in ref:
            raise Invalid("来源引用须带版本，如 source:orders:v1", ["subjects", index])
        try:
            view = read_version(app.store, session_id, ref)
        except KratosError as error:
            error.path = ["subjects", index]
            raise
        bindings.append({"ref": view.ref, "source_id": view.source_id, "name": view.name, "version": view.version})
    return bindings


def inspect(app, attempt: dict, args: dict) -> tuple[dict, bool]:
    """按身份只读。原样读回已发布的答复或结果不带入新取数，只记下沿用的产物引用。

    返回回包与「是否把业务数值带入了模型视图」。
    """
    session_id = attempt["session_id"]
    kind = args.get("kind")
    if kind not in INSPECT_KINDS:
        raise Invalid(f"kind 须为 {' / '.join(INSPECT_KINDS)}", ["kind"])
    if kind == "sources":
        items = list_sources(app.store, session_id)
        return {"sources": [{key: item[key] for key in ("ref", "name", "row_count", "columns")}
                            for item in items if item["readable"]]}, False
    if kind == "source":
        ref = args.get("ref")
        if not isinstance(ref, str) or not ref:
            raise Invalid("kind=source 需要 ref", ["ref"])
        view = read_version(app.store, session_id, ref)
        _bind(attempt, view)  # 再次读取来源详情即明确采用此刻的已确认说明
        inspected = attempt["facts"].setdefault("inspected", [])
        if view.source_id not in inspected:  # 读过详情的来源，其说明与口径进入本次审核的依据
            inspected.append(view.source_id)
        limit = args.get("limit")
        if limit is not None:  # 读到了真实预览行：记下页的位置，审核按同一位置从仍可读的来源取行
            previews = attempt["facts"].setdefault("previews", [])
            page = {"source_id": view.source_id, "limit": limit}
            if page not in previews:
                previews.append(page)
        return detail(view, limit), limit is not None
    if kind == "method":
        ref, query = args.get("ref"), args.get("query")
        if ref:
            found = signature(ref)
            if found is None:
                raise Invalid(f"未登记的方法版本：{ref}；可用：{', '.join(item['id'] for item in method_catalog())}",
                             ["ref"])
            return found, False
        return {"candidates": search_methods(query if isinstance(query, str) else ""),
                "next": "用 inspect(kind=\"method\", ref=<精确 ID>) 读取完整签名"}, False
    ref = args.get("ref")
    if not isinstance(ref, str) or not ref:
        raise Invalid(f"kind={kind} 需要 ref", ["ref"])
    if kind == "answer":
        view = answer_view(app.store, session_id, ref.removeprefix("answer:"))
        _reused(attempt, view["products"])
        _carry(attempt, view["citations"])
        return {"answer_id": view["answer_id"], "status": view["status"], "delivery": view["delivery"],
                "body": view["body"], "citations": view["citations"], "redacted": view["redacted"],
                "products": [{"ref": item["ref"], "kind": item["kind"],
                              "title": item["meta"].get("title") or item["meta"].get("label")} for item in view["product_views"]],
                "created_at": view["created_at"]}, False
    view = read_ref(app.store, session_id, ref, load=False)
    if view["kind"] == "chart":
        _reused(attempt, [ref])
        return {key: view[key] for key in ("ref", "kind", "status", "meta")}, False
    _reused(attempt, [ref])
    return read_members(app.store, session_id, ref, args.get("offset", 0), args.get("limit")), True


def _carry(attempt: dict, citations: dict) -> None:
    """记下旧答里的作者引用与其实际产物的对应；原样转述旧答时可沿用这些引用。"""
    carried = attempt["facts"].setdefault("carried", {})
    for cite, ref in citations.items():
        if cite in carried and carried[cite] != ref:
            carried.pop(cite)  # 两份旧答的同一作者引用指向不同产物：无法确认对应，按坏引用处理
        else:
            carried.setdefault(cite, ref)


def _reused(attempt: dict, refs: list[str]) -> None:
    """记下本轮按身份读回的已发布产物，正式答复沿用其原引用。"""
    seen = attempt["facts"].setdefault("reused", [])
    seen += [ref for ref in refs if ref not in seen]


def run_analysis(app, attempt: dict, args: dict, call_id: str, cancelled=None, clock=None) -> dict:
    inputs = args.get("inputs")
    if (not isinstance(inputs, list) or any(
            not isinstance(item, dict) or set(item) != {"name", "ref"} or not isinstance(item["name"], str)
            or not item["name"] or not isinstance(item["ref"], str) for item in inputs)):
        raise Invalid("inputs 须为 {name, ref} 对象的列表", ["inputs"])
    names = [item["name"] for item in inputs]
    if len(set(names)) != len(names):
        raise Invalid("输入别名重复", ["inputs"])
    bound = []
    for index, item in enumerate(inputs):
        try:
            bound.append({"name": item["name"], **_input(app, attempt, item["ref"])})
        except KratosError as error:
            error.path = ["inputs", index, "ref"]
            raise
    context = {key: attempt[key] for key in ("session_id", "request_id", "attempt_id")}
    context.update(call_id=call_id, caliber=_caliber(attempt))
    try:
        return analysis_execute(app, context, args, bound, cancelled, clock)
    except KratosError:
        raise
    except Exception as error:  # 已启动的计算在登记等环节意外失败：回给同一调用，整轮仍可完成独立部分
        return {"error": type(error).__name__, "registration_failed": True,
                "message": f"本次计算的结果未能登记：{type(error).__name__}: {error}。没有可用的结果引用，"
                           "可重试或基于已有结果作答。"}


def _caliber(attempt: dict) -> list[dict]:
    """用户在本次请求里明说的口径：原问，以及确认卡上选中的选项或自由回复。"""
    resume = attempt["facts"].get("resume") or {}
    labels = {option["id"]: option["label"] for question in resume.get("questions", []) for option in question["options"]}
    replies = [labels[item["option_id"]] if "option_id" in item else item["text"]
               for item in (resume.get("reply") or {}).get("answers", [])]
    return [{"kind": "question", "text": attempt["question"]},
            *({"kind": "confirmation", "text": text} for text in replies)]


def _bind(attempt: dict, view) -> None:
    """记下当前工作实际采用的来源说明修订：首次使用某个来源时绑定它当时的已确认说明。"""
    adopted = attempt["facts"].setdefault("descriptions", {})
    adopted[view.source_id] = view.description["revision"] if view.description else None


def _input(app, attempt: dict, ref: str) -> dict:
    """来源引用给真实输入；表结果引用让 Python 或方法消费已核的登记产物，并带上父结果身份。

    来源输入同时带上本次采用的已确认说明及其修订，执行回执据此回指口径。
    """
    if ref.startswith("result:"):
        view = read_ref(app.store, attempt["session_id"], ref)
        if view["status"] != "available":
            raise Denied(view["status"], view["reason"] or f"结果当前不可用（{view['status']}）")
        if view["kind"] != "table":
            raise Invalid("只有表结果可以作为计算输入", ["ref"])
        return {"ref": ref, "result_id": ref, "row_count": view["row_count"], "table": view["data"]}
    view = read_version(app.store, attempt["session_id"], ref)
    if view.source_id not in attempt["facts"].get("descriptions", {}):
        _bind(attempt, view)
    revision = attempt["facts"]["descriptions"][view.source_id]
    description = read_source_description(app.store, view.source_id, revision) if revision else None
    return {"ref": view.ref, "source_id": view.source_id, "sha256": view.sha256,
            "row_count": view.row_count, "frame": view.frame, "description_revision": revision,
            "description": {key: description[key] for key in ("grain", "columns")} if description else None}
