"""模型工具面：三个稳定入口的定义、派发前校验与执行。方案 B 把方法短提示挂在 inspect 的说明里。"""

from __future__ import annotations

import json
from time import monotonic

from data_kratos.analysis.api import MULTI_ID, MULTI_MAX_INPUTS, PYTHON_ID, python_note
from data_kratos.analysis.api import execute as analysis_execute
from data_kratos.analysis.api import search_methods, signature
from data_kratos.context.api import history_segment
from data_kratos.contracts.clock import now
from data_kratos.contracts.codec import compact
from data_kratos.contracts.errors import Denied, Invalid, KratosError
from data_kratos.contracts.file_refs import file_ref, split_file_ref
from data_kratos.contracts.ids import new_id
from data_kratos.evidence.read_api import answer_view, read_members, read_ref
from data_kratos.llm.api import ToolCall
from data_kratos.read.api import file_page, session_files
from data_kratos.sources.api import query_snapshot
from data_kratos.sources.read_api import inspect_version, list_sources, read_version
from data_kratos.storage.api import find_card

__all__ = ["tool_definitions", "dispatch", "error_packet", "dumps"]

INSPECT_KINDS = ("sources", "source", "method", "result", "answer", "history", "file", "files")


def dumps(payload) -> str:
    return compact(payload)


def tool_definitions(modes: tuple[str, ...], hints: list[dict]) -> list[dict]:
    """工具定义只供短提示；签名、长结果、历史原文和证据按精确身份读取。"""
    method_hint = "；".join(f"{item['id']}（{item['title']}）：{item['hint']}" for item in hints) or "暂无"
    definitions = [
        {"type": "function", "function": {
            "name": "inspect",
            "description": "只读。按身份读取来源、方法资料和工具结果。kind=sources：会话内可读取的来源；"
                           "kind=source：来源详情（列类型、行数、已确认说明），用 limit 和 offset 读预览行；"
                           "kind=method：按 query 找候选，省略 query 查目录，按 ref 读版本签名；"
                           "kind=result：按 ref 读结果，长表用 limit 和零基 offset 分页；"
                           "kind=answer：按 answer:<id> 读回此前的正式答复，沿用其产物，不必重算。"
                           "kind=history：按 query 定位原问题，按 history:<消息位置> 和 offset、max_chars 读原问题或正式答复原文。"
                           "kind=files：枚举当前可读的 UTF-8 文件；kind=file：用返回的 file_ref 或枚举 ref 按字符读，续页携带原 SHA。"
                           f"方法短提示：{method_hint}",
            "parameters": {"type": "object", "properties": {
                "kind": {"type": "string", "enum": list(INSPECT_KINDS)},
                "ref": {"type": "string", "description": "精确引用：source:名称:vN、方法版本 ID、result:...、answer:<answer_id>、history:<消息位置> 或 file:..."},
                "query": {"type": "string", "description": "方法名称、业务关键词或原问题查找词。具体数量填在方法参数中"},
                "limit": {"type": "integer", "minimum": 1,
                          "description": "method 候选数（1—5）、history 候选数（1—10）、source 预览行数（1—50）、result 分页行数（1—200）或 files 枚举数量"},
                "offset": {"type": "integer", "minimum": 0, "description": "候选、source／result 的行或 file／history 字符的零基偏移"},
                "max_chars": {"type": "integer", "minimum": 1, "maximum": 2000, "description": "file 和 history 页大小，默认 2000"},
                "expected_sha256": {"type": "string", "description": "file 下一页沿用首个 SHA-256"},
                "pattern": {"type": "string", "description": "files 的相对逻辑路径匹配式，默认 *"}},
                "required": ["kind"], "additionalProperties": False}}},
        {"type": "function", "function": {
            "name": "run_analysis",
            "description": "对已绑定的输入执行标准方法、本地 Python、原样导出或 SQLite 只读查询，返回短回包：每个结果带 ref"
                           "（稳定身份，可用 inspect 读取完整内容）、product_ref（作者引用，如 p1）、"
                           "必要口径和真实执行状态。标准方法按版本签名的完整示例保留 mode=\"method\"、inputs、method 和 args。"
                           "mode=export 用 inputs 绑定一张已登记的表或精确源版，formats 指定 csv、xlsx、json 中实际所需格式。"
                           "用户明确需要读取已授权 SQLite 时用 mode=sqlite，inputs 仅绑定一个确切数据库版本。"
                           "args 填 {sql, parameters, name} 完成单条 SELECT 或 WITH 并保存快照。parameters 是绑定数组或对象。"
                           "显式更新同名快照时带 expected_version。后续分析和预览复用返回的 snapshot.ref。"
                           "参数不合法或无权读取时在执行前返回具体错误位置，改正后可重试。"
                           + python_note(),
            "parameters": {"type": "object", "properties": {
                "mode": {"type": "string", "enum": [*modes, "sqlite"]},
                "inputs": {"type": "array", "items": {"type": "object", "properties": {
                    "name": {"type": "string", "description": "本次调用内的别名"},
                    "ref": {"type": "string", "description": "确切源版或可读表结果引用，如 source:orders:v1"}},
                    "required": ["name", "ref"], "additionalProperties": False}},
                "method": {"type": "string", "description": "带版本的方法 ID，如 describe.numeric@1"},
                "args": {"type": "object", "description": "方法参数，按签名填写"},
                "code": {"type": "string", "description": "python 模式的代码"},
                "formats": {"type": "array", "items": {"enum": ["csv", "xlsx", "json"]},
                            "description": "export 模式需要的实际文件格式，省略时沿用 CSV"},
                "timeout": {"type": "integer", "minimum": 1, "maximum": 30,
                            "description": "python 模式的超时秒数，默认 30"}},
                "required": ["mode", "inputs"], "additionalProperties": False}}},
        {"type": "function", "function": {
            "name": "ask_user",
            "description": "只有未确认的业务口径会实质改变结果、且用户能裁定时才提问；用户已明确的口径直接执行，"
                            "方法选择和技术问题自行处理。答复后沿同一尝试继续。请明确填写 fixed_subjects："
                            "用户说只用 v1 或有新版也不换时，把该引用同时填入 subjects 和 fixed_subjects，"
                            "例如两项均填 [\"source:orders:v1\"]。用户按当前版做时 fixed_subjects 填空数组。",
            "parameters": {"type": "object", "properties": {
                "subjects": {"type": "array", "minItems": 1, "maxItems": 4, "items": {"type": "string"},
                             "description": "问题涉及的确切来源引用，如 source:orders:v1"},
                "fixed_subjects": {"type": "array", "maxItems": 4, "uniqueItems": True, "items": {"type": "string"},
                                   "description": "用户要求继续用确切源版的 subjects 子集。跟随当前版时为 []"},
                "questions": {"type": "array", "minItems": 1, "maxItems": 4, "items": {
                    "type": "object", "properties": {
                        "id": {"type": "string", "description": "题位标识，答复按它对应"},
                        "kind": {"type": "string", "enum": ["single", "multi", "text"],
                                 "description": "单选（默认）、多选加可选补充、纯文本"},
                        "question": {"type": "string", "description": "具体问题"},
                        "impact": {"type": "string", "description": "不同选择的实际差异"},
                        "options": {"type": "array", "description": "单选和多选至少两个选项，纯文本用空数组", "items": {
                            "type": "object", "properties": {"id": {"type": "string"}, "label": {"type": "string"}},
                            "required": ["id", "label"], "additionalProperties": False}}},
                    "required": ["id", "question", "impact", "options"], "additionalProperties": False}}},
                "required": ["subjects", "questions", "fixed_subjects"], "additionalProperties": False}}},
    ]
    return definitions


def error_packet(error: Exception) -> dict:
    packet = {"error": type(error).__name__, "message": str(error), "not_executed": True}
    for key in ("reason", "path"):
        if getattr(error, key, None):
            packet[key] = getattr(error, key)
    return packet


def is_export(arguments: str) -> bool:
    try:
        args = json.loads(arguments)
    except ValueError:
        return False
    return isinstance(args, dict) and args.get("mode") == "export"


def dispatch(app, attempt: dict, call: ToolCall, call_id: str, cancelled=None, remaining: dict | None = None):
    """返回回包与「是否把业务数值带入了模型视图」。错误回给同一调用，不向外抛。"""
    try:
        args = json.loads(call.arguments)
        if not isinstance(args, dict):
            raise Invalid("工具参数须为 JSON 对象")
        if call.name == "inspect":
            return inspect(app, attempt, args)
        if call.name == "run_analysis":
            if args.get("mode") == "sqlite":
                return _query_sqlite(app, attempt, args, call_id, cancelled, remaining or {})
            if args.get("mode") == "method" and args.get("method") == MULTI_ID:
                cancelled = _query_deadline(cancelled, remaining or {})
            return run_analysis(app, attempt, args, call_id, cancelled, (remaining or {}).get("clock")), True
        if call.name == "ask_user":
            return ask_user(app, attempt, args, call_id, remaining or {}), False
        raise Invalid(f"未知工具：{call.name}")
    except KratosError as error:
        return error_packet(error), False


def ask_user(app, attempt: dict, args: dict, call_id: str, remaining: dict) -> dict:
    """校验题目与实际来源，运行连完整工具组提交待答卡。"""
    saved = find_card(app.store, attempt["attempt_id"], call_id)
    if saved is not None:
        raise Denied("card_already_recorded", "该工具调用的确认卡已经登记，请沿现有确认状态继续")
    if set(args) - {"questions", "subjects", "fixed_subjects"}:
        raise Invalid("确认工具只接受 questions、subjects 和 fixed_subjects")
    questions = _questions(args.get("questions"))
    bindings = _subjects(app, attempt["session_id"], args.get("subjects"), args.get("fixed_subjects", []))
    card = {"card_id": new_id("card"), "session_id": attempt["session_id"], "request_id": attempt["request_id"],
            "attempt_id": attempt["attempt_id"], "call_id": call_id, "questions": questions, "bindings": bindings,
            "frozen": {"remaining_calls": remaining.get("calls", 0), "remaining_seconds": remaining.get("seconds", 0.0)},
            "created_at": now()}
    return {**_waiting(card), "_card": card}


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
        if not isinstance(item, dict) or set(item) - {"id", "kind", "question", "impact", "options"}:
            raise Invalid("每题须为对象，只含 id、kind、question、impact、options", here)
        kind = item.get("kind", "single")
        if kind not in ("single", "multi", "text"):
            raise Invalid("题型须为 single、multi 或 text", here + ["kind"])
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
        if not isinstance(options, list) or (bool(options) if kind == "text" else len(options) < 2):
            raise Invalid("单选和多选须有至少 2 个选项，纯文本的选项须为空", here + ["options"])
        seen = set()
        for option in options:
            if (not isinstance(option, dict) or set(option) != {"id", "label"}
                    or not all(isinstance(option[key], str) and option[key].strip() for key in ("id", "label"))):
                raise Invalid("选项须为含非空 id 与 label 的对象", here + ["options"])
            if option["id"] in seen:
                raise Invalid(f"选项重复：{option['id']}", here + ["options"])
            seen.add(option["id"])
        questions.append(item)
    return questions


def _subjects(app, session_id: str, value, fixed) -> list[dict]:
    """问题涉及的真实对象：会话内当前可读的确切来源版，卡绑定到它。"""
    if not isinstance(value, list) or not 1 <= len(value) <= 4:
        raise Invalid("subjects 须为 1—4 个来源引用", ["subjects"])
    if (not isinstance(fixed, list) or any(not isinstance(ref, str) or ref not in value for ref in fixed)
            or len(set(fixed)) != len(fixed)):
        raise Invalid("fixed_subjects 须为 subjects 中不重复的精确引用", ["fixed_subjects"])
    bindings = []
    for index, ref in enumerate(value):
        if not isinstance(ref, str) or ":v" not in ref:
            raise Invalid("来源引用须带版本，如 source:orders:v1", ["subjects", index])
        try:
            view, source_id = inspect_version(app.store, session_id, ref)
        except KratosError as error:
            error.path = ["subjects", index]
            raise
        bindings.append({"ref": view["ref"], "source_id": source_id, "name": view["name"], "version": view["version"],
                         **({"fixed": True} if ref in fixed else {})})
    return bindings


def inspect(app, attempt: dict, args: dict) -> tuple[dict, bool]:
    """按身份只读。记录浏览的身份，正式复用由精确引用或执行依赖确定。

    返回回包与「是否把业务数值带入了模型视图」。
    """
    session_id = attempt["session_id"]
    kind = args.get("kind")
    if kind not in INSPECT_KINDS:
        raise Invalid(f"kind 须为 {' / '.join(INSPECT_KINDS)}", ["kind"])
    if kind == "files":
        return session_files(app, session_id, args.get("pattern", "*"), args.get("limit")), False
    if kind == "file":
        page = file_page(app, session_id, args.get("ref"), args.get("offset", 0), args.get("max_chars", 2000),
                         args.get("expected_sha256"))
        file_kind, identity = split_file_ref(page["ref"])
        if file_kind == "result":
            _browse_results(attempt, [f"result:{identity}"])
        data_seen = bool(page["content"]) and file_kind != "method"
        if data_seen:
            fact = {key: page[key] for key in ("ref", "sha256", "offset", "returned_chars")}
            pages = attempt["facts"].setdefault("file_pages", [])
            if fact not in pages:
                pages.append(fact)
        return page, data_seen
    if kind == "sources":
        items = list_sources(app.store, session_id)
        return {"sources": [{key: item[key] for key in
                             (("ref", "name", "format") if item["format"] == "sqlite" else
                              ("ref", "name", "row_count", "columns", "format"))}
                            for item in items if item["readable"]]}, False
    if kind == "source":
        ref = args.get("ref")
        if not isinstance(ref, str) or not ref:
            raise Invalid("kind=source 需要 ref", ["ref"])
        limit = args.get("limit")
        offset = args.get("offset", 0)
        if "offset" in args and limit is None:
            limit = 10
        try:
            payload, source_id = inspect_version(app.store, session_id, ref, limit, offset)
        except KratosError as error:
            if not isinstance(error, Invalid):
                _remember_input_failure(attempt, {"ref": ref, "message": str(error)})
            raise
        attempt["facts"].get("input_failures", {}).pop(payload["ref"], None)
        if payload.get("format") == "sqlite":
            return {key: payload[key] for key in ("ref", "name", "format", "sha256", "note")}, False
        _source_preview(attempt, source_id, payload["description"], limit, offset)
        return payload, limit is not None
    if kind == "method":
        return _inspect_method(args), False
    if kind == "history":
        page = history_segment(app.store, session_id, ref=args.get("ref"), query=args.get("query"),
                               limit=args.get("limit"), offset=args.get("offset", 0), max_chars=args.get("max_chars"))
        if "answer_id" in page:
            _browse_answer(attempt, page["answer_id"], [item["ref"] for item in page["products"]], page["citations"])
        return page, False
    ref = args.get("ref")
    if not isinstance(ref, str) or not ref:
        raise Invalid(f"kind={kind} 需要 ref", ["ref"])
    if kind == "answer":
        view = answer_view(app.store, session_id, ref.removeprefix("answer:"))
        _browse_answer(attempt, view["answer_id"], view["products"], view["citations"])
        return {"answer_id": view["answer_id"], "status": view["status"], "delivery": view["delivery"],
                "body": view["body"], "citations": view["citations"], "redacted": view["redacted"],
                "products": [{"ref": item["ref"], "kind": item["kind"],
                              "title": item["meta"].get("title") or item["meta"].get("label")} for item in view["product_views"]],
                "created_at": view["created_at"]}, False
    view = read_ref(app.store, session_id, ref, load=False)
    ref = view["ref"]
    if view["kind"] == "chart":
        _browse_results(attempt, [ref])
        return {key: view[key] for key in ("ref", "kind", "status", "meta")}, False
    _browse_results(attempt, [ref])
    page = read_members(app.store, session_id, ref, args.get("offset", 0), args.get("limit"))
    if page.get("returned"):
        fact = {"ref": ref, "offset": page["offset"], "limit": args.get("limit")}
        pages = attempt["facts"].setdefault("result_pages", [])
        if fact not in pages:
            pages.append(fact)
    return page, True


def _inspect_method(args: dict) -> dict:
    if "ref" in args:
        ref = args["ref"]
        found = signature(ref) if isinstance(ref, str) else None
        if found is None:
            raise Invalid(f"未登记的方法版本：{ref!r}。用 inspect(kind=\"method\") 查看登记目录。", ["ref"])
        return found
    query, offset, limit = args.get("query", ""), args.get("offset", 0), args.get("limit", 5)
    if not isinstance(query, str):
        raise Invalid("query 须为查找词文本", ["query"])
    if type(offset) is not int or offset < 0:
        raise Invalid("offset 须为非负整数", ["offset"])
    if type(limit) is not int or not 1 <= limit <= 5:
        raise Invalid("方法候选 limit 须为 1—5 的整数", ["limit"])
    results = search_methods(query, limit=None)
    page = [{**item, "file_ref": file_ref("method", item["id"])} for item in results[offset:offset + limit]]
    end = offset + len(page)
    return {"candidates": page, "offset": offset, "total": len(results),
            "next_offset": end if end < len(results) else None,
            "has_standard_match": any(item["id"] != PYTHON_ID for item in results),
            "next": '用 inspect(kind="method", ref=<精确 ID>) 读签名，或省略 query 查登记目录。'}


def _carry(attempt: dict, citations: dict) -> None:
    """记下旧答里的作者引用与其实际产物的对应；原样转述旧答时可沿用这些引用。"""
    facts = attempt["facts"]
    carried = facts.setdefault("carried", {})
    conflicts = facts.setdefault("carried_conflicts", [])
    for cite, ref in citations.items():
        if cite in conflicts:
            continue
        if cite in carried and carried[cite] != ref:
            carried.pop(cite)  # 两份旧答的同一作者引用指向不同产物：无法确认对应，按坏引用处理
            conflicts.append(cite)
        else:
            carried.setdefault(cite, ref)


def _browse_results(attempt: dict, refs: list[str]) -> None:
    facts = attempt["facts"]
    seen = facts.setdefault("browsed_results", list(facts.get("reused") or []))
    seen += [ref for ref in refs if ref not in seen]


def _browse_answer(attempt: dict, answer_id: str, products: list[str], citations: dict) -> None:
    answers = attempt["facts"].setdefault("browsed_answers", [])
    if answer_id not in answers:
        answers.append(answer_id)
    _browse_results(attempt, products)
    _carry(attempt, citations)


def _query_sqlite(app, attempt, args, call_id, cancelled, remaining):
    inputs = args.get("inputs")
    params = args.get("args")
    if (not isinstance(inputs, list) or len(inputs) != 1 or not isinstance(inputs[0], dict)
            or set(inputs[0]) != {"name", "ref"}):
        raise Invalid("SQLite 查询须绑定一个已授权数据库引用", ["inputs"])
    if not isinstance(params, dict) or set(params) - {"sql", "parameters", "name", "expected_version", "max_rows", "timeout"}:
        raise Invalid("sqlite 模式使用 args.sql、args.parameters 和 args.name", ["args"])
    snapshot = query_snapshot(app.store, attempt["session_id"], inputs[0]["ref"], params.get("sql"),
                              params.get("parameters", []), params.get("name"), call_id,
                              cancelled=_query_deadline(cancelled, remaining),
                              **{key: params[key] for key in ("expected_version", "max_rows", "timeout") if key in params})
    _source_preview(attempt, snapshot["source_id"], snapshot["description"], 10, 0)
    return {"execution_id": call_id, "status": "completed", "mode": "sqlite", "snapshot": snapshot}, bool(snapshot["rows"])


def _query_deadline(cancelled, remaining):
    seconds = remaining.get("seconds")
    deadline = monotonic() + seconds if seconds is not None else float("inf")

    def stopped():
        return (cancelled and cancelled()) or monotonic() >= deadline

    return stopped


def _source_preview(attempt, source_id, description, limit, offset):
    _bind(attempt, source_id, description)
    inspected = attempt["facts"].setdefault("inspected", [])
    if source_id not in inspected:
        inspected.append(source_id)
    if limit is not None:
        page = {"source_id": source_id, "limit": limit, "offset": offset}
        previews = attempt["facts"].setdefault("previews", [])
        if page not in previews:
            previews.append(page)


def _remember_input_failure(attempt, failure):
    attempt["facts"].setdefault("input_failures", {})[failure["ref"]] = failure


def run_analysis(app, attempt: dict, args: dict, call_id: str, cancelled=None, clock=None) -> dict:
    inputs = args.get("inputs")
    if (not isinstance(inputs, list) or any(
            not isinstance(item, dict) or set(item) != {"name", "ref"} or not isinstance(item["name"], str)
            or not item["name"] or not isinstance(item["ref"], str) for item in inputs)):
        raise Invalid("inputs 须为 {name, ref} 对象的列表", ["inputs"])
    names = [item["name"] for item in inputs]
    if len(set(names)) != len(names):
        raise Invalid("输入别名重复", ["inputs"])
    multiple = args.get("mode") == "method" and args.get("method") == MULTI_ID
    if multiple and not 1 <= len(inputs) <= MULTI_MAX_INPUTS:
        raise Invalid("多源分析须声明 1—16 个输入", ["inputs"])
    bound = []
    for index, item in enumerate(inputs):
        try:
            binding = _input(app, attempt, item["ref"])
            attempt["facts"].get("input_failures", {}).pop(binding["ref"], None)
            bound.append({"name": item["name"], **binding})
        except KratosError as error:
            failure = {**item, "message": str(error)}
            if not isinstance(error, Invalid):
                _remember_input_failure(attempt, failure)
            if multiple:
                bound.append({**item, "binding_error": failure})
                continue
            error.path = ["inputs", index, "ref"]
            raise
    context = {key: attempt[key] for key in ("session_id", "request_id", "attempt_id")}
    context["call_id"] = call_id
    try:
        packet = analysis_execute(app, context, args, bound, cancelled, clock)
        if multiple:
            for failure in packet.get("failed", []):
                if "ref" in failure:
                    _remember_input_failure(attempt, failure)
        return packet
    except KratosError:
        raise
    except Exception as error:  # 已启动的计算在登记等环节意外失败：回给同一调用，整轮仍可完成独立部分
        return {"error": type(error).__name__, "registration_failed": True,
                "message": f"本次计算的结果未能登记：{type(error).__name__}: {error}。没有可用的结果引用，"
                           "可重试或基于已有结果作答。"}


def _bind(attempt: dict, source_id: str, description: dict | None) -> None:
    """记下当前工作实际采用的来源说明修订。"""
    adopted = attempt["facts"].setdefault("descriptions", {})
    adopted[source_id] = description["revision"] if description else None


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
        return {"ref": view["ref"], "result_id": view["ref"], "row_count": view["row_count"], "table": view["data"]}
    view = read_version(app.store, attempt["session_id"], ref, adopted=attempt["facts"].get("descriptions"))
    if view.source_id not in attempt["facts"].get("descriptions", {}):
        _bind(attempt, view.source_id, view.description)
    revision = attempt["facts"]["descriptions"][view.source_id]
    description = view.description
    return {"ref": view.ref, "source_id": view.source_id, "sha256": view.sha256,
            **({"file_id": view.file_id, "file_version_id": view.file_version_id} if view.file_version_id else {}),
            **({"worksheet": view.worksheet} if view.worksheet is not None else {}),
            "row_count": view.row_count, "frame": view.frame, "source_columns": view.columns,
            "description_revision": revision,
            "description": {key: description[key] for key in ("grain", "columns")} if description else None}
