"""模型工具面：三个稳定入口的定义、派发前校验与执行。方案 B 把方法短提示挂在 inspect 的说明里。"""

from __future__ import annotations

import json
from time import monotonic

from data_kratos.analysis.api import MULTI_ID, MULTI_MAX_INPUTS, PYTHON_ID, SOURCE_TOTALS_ID, python_note, resume_source_total
from data_kratos.analysis.api import execute as analysis_execute
from data_kratos.analysis.api import search_methods, signature, source_method_candidates, source_total_changes, standard_method_ids
from data_kratos.context.api import history_segment
from data_kratos.contracts.clock import now
from data_kratos.contracts.codec import compact
from data_kratos.contracts.errors import Denied, Invalid, KratosError
from data_kratos.contracts.file_refs import file_ref, split_file_ref
from data_kratos.contracts.ids import new_id
from data_kratos.contracts.observations import comparison_scope, model_observations
from data_kratos.evidence.read_api import answer_view, attempt_results, execution_receipt, read_members, read_ref, related_limits
from data_kratos.llm.api import ToolCall
from data_kratos.read.api import file_page, session_files
from data_kratos.runtime import _continuation
from data_kratos.sources.api import query_snapshot
from data_kratos.sources.read_api import current_description, inspect_version, list_sources, read_version
from data_kratos.storage.api import attempt_confirmations, find_card

__all__ = ["tool_definitions", "dispatch", "error_packet", "dumps"]

INSPECT_KINDS = ("sources", "source", "method", "result", "answer", "history", "file", "files")


def dumps(payload) -> str:
    return compact(payload)


_RECOMPUTE = {"type": "boolean", "description": "用户明确重算或要求独立复算时，对目标方法填 true，即使条件和值都相同；上游仍有效的准备结果可继续绑定"}


def tool_definitions(modes: tuple[str, ...], hints: list[dict]) -> list[dict]:
    """工具定义只供短提示；签名、长结果、历史原文和证据按精确身份读取。"""
    method_hint = "；".join(f"{item['id']}（{item['title']}）：{item['hint']}" for item in hints) or "暂无"
    python = "python" in modes
    definitions = [
        {"type": "function", "function": {
            "name": "inspect",
            "description": "只读。按身份读取来源、方法资料和工具结果。kind=sources：会话内可读取的来源；"
                           "kind=source：来源详情和已确认说明，dtypes 按返回列序，name 是执行列名，non_null 是整列非空数。"
                           "用 limit、offset 读预览行，columns 按执行列名选列并指定次序，省略读全列，局部样例不能证明全表唯一或有效样本数；"
                           "kind=method：已知 ID 直接用 ref 读签名，无需先搜索。未知按 query 找候选，省略 query 查目录；"
                           "kind=result：按 ref 读登记结果，长表用 limit 和零基 offset 分页，不传 columns；"
                           "kind=answer：按 answer:<id> 读回此前的正式答复，沿用其产物，不必重算。"
                           "kind=history：按 query 定位原问题，按 history:<消息位置> 和 offset、max_chars 读原问题或正式答复原文。"
                           "kind=files：枚举当前可读的 UTF-8 文件；kind=file：用返回的 file_ref 或枚举 ref 按字符读，续页携带原 SHA。"
                           "按步骤组合标准方法，复用已登记的表。未查到或参数错误不代表能力缺口。需要单独筛选时按指定条件保留行，不把某一类的补集当作另一类。"
                           f"方法短提示：{method_hint}",
            "parameters": {"type": "object", "properties": {
                "kind": {"type": "string", "enum": list(INSPECT_KINDS)},
                "ref": {"type": "string", "description": "精确引用：source:名称:vN、方法版本 ID、result:...、answer:<answer_id>、history:<消息位置> 或 file:..."},
                "query": {"type": "string", "description": "方法名称、业务关键词或原问题查找词。具体数量填在方法参数中"},
                "limit": {"type": "integer", "minimum": 1,
                          "description": "method 候选数（1—5）、history 候选数（1—10）、source 预览行数（1—50）、result 分页行数（1—200）或 files 枚举数量"},
                "offset": {"type": "integer", "minimum": 0, "description": "候选、source／result 的行或 file／history 字符的零基偏移"},
                "columns": {"type": "array", "items": {"type": "string"}, "description": "仅 source 预览，非空且不重复"},
                "max_chars": {"type": "integer", "minimum": 1, "maximum": 2000, "description": "file 和 history 页大小，默认 2000"},
                "expected_sha256": {"type": "string", "description": "file 下一页沿用首个 SHA-256"},
                "pattern": {"type": "string", "description": "files 的相对逻辑路径匹配式，默认 *"}},
                "required": ["kind"], "additionalProperties": False}}},
        {"type": "function", "function": {
            "name": "run_analysis",
            "description": "对已绑定的输入执行标准方法、原样导出或 SQLite 只读查询，返回短回包：每个结果带 ref"
                           "（稳定身份，可用 inspect 读取完整内容）、product_ref（作者引用，如 p1）、"
                           "必要口径和真实执行状态。标准方法按版本签名的完整示例保留 mode=\"method\"、inputs、method 和 args。"
                           "ref 放在 inputs 项内，唯一表可省 args.input，填写时引用 name，勿重填 ref。参数不明先 inspect(kind=method,ref=方法ID)。"
                           "mode=export 用 inputs 绑定一张已登记的表或精确源版，formats 指定 csv、xlsx、json 中实际所需格式。"
                           "用户明确需要读取已授权 SQLite 时用 mode=sqlite，inputs 仅绑定一个确切数据库版本。"
                           "args 填 {sql, parameters, name} 完成单条 SELECT 或 WITH 并保存快照。parameters 是绑定数组或对象。"
                           "显式更新同名快照时带 expected_version。后续分析和预览复用返回的 snapshot.ref。"
                           "参数不合法或无权读取时在执行前返回具体错误位置，改正后可重试。"
                           + (python_note() if python else "当前工具不提供自由 Python。"),
            "parameters": {"type": "object", "properties": {
                "mode": {"type": "string", "enum": [*modes, "sqlite"]},
                "inputs": {"type": "array", "items": {"type": "object", "properties": {
                    "name": {"type": "string", "description": "本次调用内的别名"},
                    "ref": {"type": "string", "description": "确切源版或可读表结果引用，如 source:orders:v1"},
                    "source_units": {"type": "object", "additionalProperties": {"type": "string"},
                                     "description": "仅 method 原表。本问、有效修订或同版答卡明示原单位时填所用列名到原单位的映射，"
                                                    "如 {\"实收\":\"元\"}。不填目标单位，不猜测。仅适用于所选列，冲突先 ask_user。"}},
                    "required": ["name", "ref"], "additionalProperties": False}},
                "method": {"type": "string", "description": "mode=method 的登记 ID。来源页的 method_options 可直接绑定，也可按需调整。", "enum": standard_method_ids()},
                "args": {"type": "object", "description": "方法参数，按签名填写"},
                "independent": {"type": "array", "items": {"enum": ["table", "value", "summary", "chart"]},
                                "description": "可选。仅当用户要求独立交付本次调用中该类唯一的完整结果时列出。"
                                               "不含工作明细、禁止项、父表或同类多件。仅用于成文前硬停。"},
                "recompute": _RECOMPUTE,
                "formats": {"type": "array", "items": {"enum": ["csv", "xlsx", "json"]},
                            "description": "export 模式需要的实际文件格式，省略时沿用 CSV"},
                **({"code": {"type": "string", "description": "python 模式的代码"},
                    "timeout": {"type": "integer", "minimum": 1, "maximum": 30,
                                "description": "python 模式的超时秒数，默认 30"}} if python else {})},
                "required": ["mode", "inputs"], "additionalProperties": False}}},
        {"type": "function", "function": {
            "name": "ask_user",
            "description": "只有未确认的业务口径会实质改变结果、且用户能裁定时才提问；用户已明确的口径直接执行，"
                            "用定义差异说明影响，勿展示未登记的试算数字。技术问题自行处理。答后沿同一尝试继续。请明确填写 fixed_subjects："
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
                        "impact": {"type": "string", "description": "说明选择如何改变计算范围或定义，不在提问卡中估算答案"},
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


def delivery_scope(attempt):
    """独立结果与成文交接只适用于同一问题、已生效修订和答卡。"""
    facts = attempt["facts"]
    return {"request": attempt["request_id"], "card": facts.get("card_id"),
            "revisions": [r["input_id"] for r in facts.get("revisions", ())]}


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
            if args.get("mode") == "method" and args.get("method") in (MULTI_ID, SOURCE_TOTALS_ID):
                cancelled = _query_deadline(cancelled, remaining or {})
            independent = args.pop("independent", None)
            packet = run_analysis(app, attempt, args, call_id, cancelled, (remaining or {}).get("clock"))
            if (isinstance(independent, list) and packet.get("status") == "completed"
                    and not packet.get("executions")):
                facts = attempt["facts"]
                for kind in ("table", "value", "summary", "chart"):
                    matches = [r for r in packet.get("results", ()) if r.get("product_ref") and r["kind"] == kind]
                    if kind in independent and len(matches) == 1:
                        facts.setdefault("independent", {})[matches[0]["ref"]] = {
                            "call": call_id, **delivery_scope(attempt)}
            if pending := packet.pop("_confirmation", None):
                request = {"subjects": pending["params"]["sources"], "questions": pending["questions"],
                           "fixed_subjects": pending["params"].get("fixed_subjects", [])}
                waiting = ask_user(app, attempt, request, call_id, remaining or {}, max_subjects=MULTI_MAX_INPUTS)
                attempt["facts"].setdefault("total_cards", {})[waiting["card_id"]] = {
                    "execution_id": packet["execution_id"], "scope": pending["scope"], "params": pending["params"],
                    **({"key_check": packet["key_check"]} if packet.get("key_check") else {}),
                    "refs": [item["ref"] for item in packet["results"]]}
                packet.update(waiting)
            return packet, True
        if call.name == "ask_user":
            return ask_user(app, attempt, args, call_id, remaining or {}), False
        raise Invalid(f"未知工具：{call.name}")
    except KratosError as error:
        packet = error_packet(error)
        path = packet.get("path") or []
        if (isinstance(error, Invalid) and call.name == "run_analysis" and len(path) >= 2
                and path[0] == "args" and isinstance(path[1], str) and isinstance(args, dict)
                and args.get("mode") == "method" and isinstance(args.get("method"), str)):
            method = args["method"]
            field = (_RECOMPUTE if path[1] == "recompute" else
                     (signature(method, allow_python=False) or {}).get("params", {}).get(path[1]))
            if field:
                packet.update(method=method, parameter={path[1]: field})
        return packet, False


def ask_user(app, attempt: dict, args: dict, call_id: str, remaining: dict, *, max_subjects=4) -> dict:
    """校验题目与实际来源，运行连完整工具组提交待答卡。"""
    saved = find_card(app.store, attempt["attempt_id"], call_id)
    if saved is not None:
        raise Denied("card_already_recorded", "该工具调用的确认卡已经登记，请沿现有确认状态继续")
    _check_card_fields(args, ("subjects", "fixed_subjects", "questions"), [])
    questions = _questions(args.get("questions"))
    bindings = _subjects(app, attempt["session_id"], args.get("subjects"), args.get("fixed_subjects", []), max_subjects)
    card = {"card_id": new_id("card"), "session_id": attempt["session_id"], "request_id": attempt["request_id"],
            "attempt_id": attempt["attempt_id"], "call_id": call_id, "questions": questions, "bindings": bindings,
            "frozen": {"remaining_calls": remaining.get("calls", 0), "remaining_seconds": remaining.get("seconds", 0.0)},
            "created_at": now()}
    return {**_waiting(card), "_card": card}


def _waiting(card: dict) -> dict:
    return {"status": "awaiting_confirmation", "card_id": card["card_id"], "questions": card["questions"],
            "message": "已向用户提问。本轮在此等待确认，用户答复后按所选口径继续。"}


def _check_card_fields(item, allowed, path):
    extra = item.keys() - set(allowed)
    if extra:
        location = f"questions[{path[1]}]" if path else "ask_user"
        if len(path) > 2:
            location += ".options[]"
        raise Invalid(
            f"请从 {location} 移除 {dumps(sorted(extra))}，这里仅允许 {', '.join(allowed)}。"
            "按以下层级重新提交，来源只在外层填写一次，核对范围后再填。"
            "ask_user(subjects, fixed_subjects, questions=[{id, kind, question, impact, options=[{id, label}]}])",
            path)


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
        if not isinstance(item, dict):
            raise Invalid("每题须为含 id、question、impact、options 的对象，kind 默认 single", here)
        _check_card_fields(item, ("id", "kind", "question", "impact", "options"), here)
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
            if isinstance(option, dict):
                _check_card_fields(option, ("id", "label"), here + ["options"])
            if not isinstance(option, dict) or not all(
                    isinstance(option.get(key), str) and option[key].strip() for key in ("id", "label")):
                raise Invalid("选项须为含非空 id 与 label 的对象", here + ["options"])
            if option["id"] in seen:
                raise Invalid(f"选项重复：{option['id']}", here + ["options"])
            seen.add(option["id"])
        questions.append(item)
    return questions


def _subjects(app, session_id: str, value, fixed, max_subjects) -> list[dict]:
    """问题涉及的真实对象：会话内当前可读的确切来源版，卡绑定到它。"""
    if not isinstance(value, list) or not 1 <= len(value) <= max_subjects:
        raise Invalid(f"subjects 须为 1—{max_subjects} 个来源引用", ["subjects"])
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


def _source_view(page):
    """Condense the author preview only. The source record and file reader keep their identities."""
    view = {k: v for k, v in page.items() if k not in ("sha256", "file_id", "file_version_id")}
    if page.get("description"):
        view["description"] = {k: v for k, v in page["description"].items() if k != "digest"}
    fields = page["dtypes"]
    if "available_columns" not in page and page["columns"] == [field["name"] for field in fields]:
        del view["columns"]
    view["dtypes"] = [{k: v for k, v in field.items() if k != "label" or v != field["name"]}
                      for field in fields]
    info = dict(page.get("table_info") or {})
    if info.get("header") == [field.get("label", field["name"]) for field in fields]:
        del info["header"]
    if info.get("worksheet") == page.get("worksheet"):
        info.pop("worksheet", None)
    if info:
        view["table_info"] = info
    else:
        view.pop("table_info", None)
    return view


def inspect(app, attempt: dict, args: dict) -> tuple[dict, bool]:
    """按身份只读。记录浏览的身份，正式复用由精确引用或执行依赖确定。

    返回回包与「是否把业务数值带入了模型视图」。
    """
    session_id = attempt["session_id"]
    kind = args.get("kind")
    if kind not in INSPECT_KINDS:
        hint = ""
        if isinstance(args.get("ref"), str) and args["ref"].startswith(("result:", "source:", "answer:")):
            hint = f'。该引用读法为 kind="{args["ref"].partition(":")[0]}" 和 ref。'
        elif "ref" in args:
            hint = '。读方法签名时同时传 kind="method" 和候选 id 原值作 ref，不添加 method: 前缀。'
        elif "query" in args:
            hint = '。查方法时给 query 配 kind="method"，查历史问题时配 kind="history"。'
        raise Invalid(f"kind 须为 {' / '.join(INSPECT_KINDS)}{hint}", ["kind"])
    if "columns" in args and (kind != "source" or args["columns"] is None):
        raise Invalid("columns 仅用于 kind=source，需指定执行列名列表。读取登记表用 kind=result 和 ref，按需给 offset、limit，去掉 columns", ["columns"])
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
        if ("offset" in args or "columns" in args) and limit is None:
            limit = 10
        try:
            payload, source_id = inspect_version(app.store, session_id, ref, limit, offset, columns=args.get("columns"))
        except KratosError as error:
            if not isinstance(error, Invalid):
                _remember_input_failure(attempt, {"ref": ref, "message": str(error)})
            raise
        attempt["facts"].get("input_failures", {}).pop(payload["ref"], None)
        if payload.get("format") == "sqlite":
            return {key: payload[key] for key in ("ref", "name", "format", "note")}, False
        _source_preview(attempt, source_id, payload["description"], limit, offset, args.get("columns"))
        if not payload["description"]:
            payload["unit_note"] = ("本版无已确认说明。若需换算，核原表头和用户明示的原单位。"
                                    "不能用类型、数值或目标单位推断，仍不明先 ask_user。")
        attached = attempt.get("attachments") or []
        member = next((i for i, a in enumerate(attached, 1) if isinstance(a, dict)
                       and a.get("ref") == payload["ref"]), None) if len(attached) > 1 else None
        options = source_method_candidates(payload, member=member)
        if options:
            payload["method_options"] = options
        return _source_view(payload), limit is not None
    if kind == "method":
        return _inspect_method(args, allow_python=app.python_enabled()), False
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
                **({"investigations": view["investigations"]} if view.get("investigations") else {}),
                "products": [{"ref": item["ref"], "kind": item["kind"],
                              "title": item["meta"].get("title") or item["meta"].get("label"),
                              **({"columns": item["meta"]["columns"]} if item["kind"] == "table" else {})}
                             for item in view["product_views"]],
                "created_at": view["created_at"]}, False
    view = read_ref(app.store, session_id, ref, load=False, delivered=True)
    ref = view["ref"]
    if view["status"] != "available":
        raise Denied(view["status"], view["reason"])
    if view["kind"] == "chart":
        _browse_results(attempt, [ref])
        return {key: view[key] for key in ("ref", "kind", "status", "meta")}, False
    _browse_results(attempt, [ref])
    page = read_members(app.store, session_id, ref, args.get("offset", 0), args.get("limit"))
    if page["kind"] == "table":
        page.update({key: view["meta"][key] for key in ("column_units", "metric_basis") if key in view["meta"]})
    if page.get("returned"):
        fact = {"ref": ref, "offset": page["offset"], "limit": args.get("limit")}
        pages = attempt["facts"].setdefault("result_pages", [])
        if fact not in pages:
            pages.append(fact)
    return page, True


def _inspect_method(args: dict, *, allow_python: bool = True) -> dict:
    if "ref" in args:
        ref = args["ref"]
        found = signature(ref, allow_python=allow_python) if isinstance(ref, str) else None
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
    results = search_methods(query, limit=None, allow_python=allow_python)
    page = [{**item, "file_ref": file_ref("method", item["id"])} for item in results[offset:offset + limit]]
    end = offset + len(page)
    found = any(item["id"] != PYTHON_ID for item in results)
    return {"candidates": page, "offset": offset, "total": len(results),
            "next_offset": end if end < len(results) else None,
            "has_standard_match": found,
            "next": ('读签名必须同时传 kind="method" 和 ref，ref 直接复制候选 id（无 method: 前缀）。' if found else
                     "未命中不代表没有。按步骤换词或省略 query 翻查目录，"
                     + ("只在确认缺口后考虑自由计算。" if allow_python else "自由 Python 已禁用。"))}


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
    if "recompute" in args:
        raise Invalid("recompute 只用于 method 模式", ["recompute"])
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


def _source_preview(attempt, source_id, description, limit, offset, columns=None):
    _bind(attempt, source_id, description)
    inspected = attempt["facts"].setdefault("inspected", [])
    if source_id not in inspected:
        inspected.append(source_id)
    if limit is not None:
        page = {"source_id": source_id, "limit": limit, "offset": offset}
        if columns is not None:
            page["columns"] = columns
        previews = attempt["facts"].setdefault("previews", [])
        if page not in previews:
            previews.append(page)


def _remember_input_failure(attempt, failure):
    attempt["facts"].setdefault("input_failures", {})[failure["ref"]] = failure


def run_analysis(app, attempt: dict, args: dict, call_id: str, cancelled=None, clock=None) -> dict:
    inputs = args.get("inputs")
    if (not isinstance(inputs, list) or any(
            not isinstance(item, dict) or set(item) - {"name", "ref", "source_units"} or not isinstance(item.get("name"), str)
            or not item["name"] or not isinstance(item.get("ref"), str) for item in inputs)):
        raise Invalid("inputs 须为 {name, ref} 对象的列表", ["inputs"])
    names = [item["name"] for item in inputs]
    if len(set(names)) != len(names):
        raise Invalid("输入别名重复", ["inputs"])
    if args.get("method") and not args.get("mode"):
        raise Invalid('标准方法须在顶层填写 mode="method"，保留原有 method、inputs 和 args', ["mode"])
    if args.get("mode") == "method" and not args.get("method"):
        raise Invalid('缺少顶层 method，请按签名填写方法 ID。子步骤的方法不能代替本次 method', ["method"])
    multiple = args.get("mode") == "method" and args.get("method") == MULTI_ID
    source_totals = args.get("mode") == "method" and args.get("method") == SOURCE_TOTALS_ID
    partial_binding = multiple or source_totals
    params = args.get("args")
    if args.get("mode") == "method" and isinstance(params, dict) and "recompute" in params:
        raise Invalid("recompute 只放在 run_analysis 顶层，与 method、inputs、args 同级，移除 args 内的同名项",
                      ["args", "recompute"])
    # An unambiguous misspelling of the operation key, never a change of business arguments.
    normalized = (multiple and isinstance(params, dict) and set(params) == {"mode", "operations"}
                  and params["mode"] == "independent")
    if normalized:
        args = {**args, "args": {"operation": "independent", "operations": params["operations"]}}
    if partial_binding and not 1 <= len(inputs) <= MULTI_MAX_INPUTS:
        raise Invalid("多源分析须声明 1—16 个输入", ["inputs"])
    bound = []
    cards = None
    def answered():
        nonlocal cards
        if cards is None:
            cards = _answered_cards(app, attempt)
        return cards

    quote_basis = None
    if args.get("mode") == "method" and isinstance(params, dict):
        quote_basis = _quote_basis(attempt, inputs, args.get("method"), params, answered)
    prepared = {}
    reuse = (_previous_subtotals(app, attempt, params) if source_totals and isinstance(params, dict)
             and not args.get("recompute") else {})
    for index, item in enumerate(inputs):
        try:
            binding = reuse.get(item["ref"]) or _input(app, attempt, item["ref"], for_total=source_totals)
            if source_totals and binding["ref"] != item["ref"]:
                prepared[item["ref"]] = binding["ref"]
            if "subtotal" in binding and params.get("global_key"):
                current = _input(app, attempt, item["ref"])
                binding = {**binding, "frame": current["frame"], "description": current.get("description")}
            if "source_units" in item:
                _bind_units(attempt, binding, item["source_units"], args.get("mode"), index, answered())
            attempt["facts"].get("input_failures", {}).pop(item["ref"], None)
            bound.append({**binding, "name": item["name"]})
        except KratosError as error:
            failure = {**item, "message": str(error)}
            if not isinstance(error, Invalid):
                _remember_input_failure(attempt, failure)
            if partial_binding:
                bound.append({**item, "binding_error": failure})
                continue
            if not isinstance(error, Invalid) or not error.path:
                error.path = ["inputs", index, "ref"]
            raise
    context = {key: attempt[key] for key in ("session_id", "request_id", "attempt_id")}
    context["call_id"] = call_id
    try:
        if source_totals:
            if prepared and isinstance(params, dict):
                params = dict(params)
                for key in ("sources", "fixed_subjects"):
                    if isinstance(params.get(key), list):
                        params[key] = [prepared.get(r, r) if isinstance(r, str) else r for r in params[key]]
                args = {**args, "args": params}
            evidence = _request_evidence(attempt, bound, answered())
            scope = {item["ref"]: item.get("description_revision") for item in bound}
            # Adding sources cannot undo an observed collision. The original
            # members describe exactly what was checked, never the larger set.
            if isinstance(params, dict) and not params.get("global_key"):
                for old in reversed(attempt["facts"].get("source_limits") or ()):
                    if old.get("key_check", {}).get("shared_keys") and old["sources"].items() <= scope.items():
                        evidence["prior_key_check"] = old["key_check"]
                        break
            packet = analysis_execute(app, context, args, bound, cancelled, clock, business_evidence=evidence)
            _remember_limits(attempt, packet, scope, params)
            if refs := packet.pop("_subtotal_refs", None):
                attempt["facts"]["last_subtotals"] = {"execution_id": packet["execution_id"], "refs": refs}
        else:
            evidence = (attempt["facts"].get("source_limits") or ()) if multiple else quote_basis
            packet = analysis_execute(app, context, args, bound, cancelled, clock, business_evidence=evidence)
            if matches := related_limits(app.store, attempt, packet.get("results", ())):
                packet["related_limits"] = matches
        if multiple:
            for failure in packet.get("failed", []):
                if "ref" in failure:
                    _remember_input_failure(attempt, failure)
    except KratosError:
        raise
    except Exception as error:  # 已启动的计算在登记等环节意外失败：回给同一调用，整轮仍可完成独立部分
        return {"error": type(error).__name__, "registration_failed": True, "execution_state": "unknown",
                "message": f"本次计算未取得完整登记回执：{type(error).__name__}: {error}。"
                           "不要直接重发。先核本次已登记结果，未能确认的部分说明缺项。"}
    if multiple:
        if normalized:
            packet["normalized"] = {"args.mode": "args.operation", "value": "independent"}
        steps = args["args"].get("operations") or []
        if steps and all(step.get("method") == "aggregate.groups@1" for step in steps):
            _continuation.grouped(packet)
    elif packet.get("method") == "illustrate.example@1" and not bound and packet.get("results"):
        attempt["facts"].setdefault("synthetic_examples", []).append(packet["execution_id"])
    elif packet.get("method") == "derive.features@1" and packet.get("status") == "completed":
        if any(rule.get("op") == "if" for rule in params["formulas"]):
            packet["continuation"] = ("valid 为新列非空行数。条件成立、不成立、未决见 true_count、false_count、undecided。"
                                      "原列仍在同一表，续算直接用 next_input。")
    elif (packet.get("status") == "completed" and isinstance(params, dict)
          and ((packet.get("method") == "aggregate.groups@1" and isinstance(params.get("calendar"), dict)
                and params["calendar"].get("period") == "month")
               or (packet.get("method") == "resample.calendar@1" and params.get("frequency") == "month"))):
        column = "start" if packet["method"] == "resample.calendar@1" else params["calendar"]["column"]
        formula = dict(name="月份键", op="date", column=column, part="month")
        packet["continuation"] = (
            "月份桶的日期列是月初日期。与 YYYY-MM 键对账时，在本次月汇总结果上用 derive.features@1，"
            f"formulas={json.dumps([formula], ensure_ascii=False)}。"
            "两侧列名不同可用 keys 的 left 和 right 映射，不用自由 Python 截断日期。")
    elif packet.get("method") == "reconcile.tables@1" and packet.get("status") == "completed":
        packet["continuation"] = (
            "表按键列成员。common_keys=0 先核粒度与键映射，如 YYYY-MM 与月初日期先用 derive.features@1 提取 month 再对账。"
            "按月等汇总粒度对账时，先在两侧分别按键汇总为一键一行，再以这两张汇总表对账。"
            "明细中同月多行只说明月份键重复，不能据此断定订单重复。unexplained 非零不可声称已全部解释。"
            "重复或缺键不任意配对。用摘要的 original_difference、difference、"
            "scope_change 分别报告本次输入全表差额、所选差额及后者减前者。excluded_net 是被排除项在全表的净额，"
            "与移除后的变化符号相反。上述核对引用本次摘要，执行 ID 不能当作结果引用。"
            "未解释净额为零也要查是否有抵消或未决重复，不据此判定哪侧正确。"
            "只问能否定位时明确说明能否及依据，已答复的能力边界不列缺项。明确要求定位却无明细才列缺项。")
    elif (packet.get("method") == "compare.columns@1" and packet.get("status") == "completed"
          and any(col.get("zeros") for result in packet["results"]
                  for col in result.get("stats", {}).get("columns", []) if isinstance(col, dict))):
        packet["continuation"] = (
            "零值不是缺失标记。若讨论留存，只有日期是获客日 t 且已知统一截止日 T，才能按 t+D≤T 判断到期。"
            "最后可观测获客日是 T−D，窗口越长，未成熟尾段开始越早。未到期不必然填零。"
            "无新增须核新增人数=0；有新增与已到期均不能排除漏采，须另核事件覆盖和采集日志。"
            "没这些资料则交代无法区分，不虚构检验结果。")
    elif (packet.get("method") == "transform.table@1" and packet.get("status") == "completed"
          and any(step.get("op") == "filter" for step in params.get("steps", []))):
        packet["continuation"] = (
            "按筛选后记录分组时，绑定本次结果表，计行用 SIZE。若还要求单键分组柱状图，"
            '在 aggregate.groups@1 的 args 同传 chart={"kind":"bar","x":"分组键","y":"聚合列名"}，'
            "替换为实际列名。表和图分别引用返回的 table 和 chart，表引用不能充当图片。")
    elif packet.get("method") == "join.tables@1":
        _continuation.joined(packet)
    elif packet.get("method") == "derive.columns@1" and any(
            r.get("metric_basis", {}).get("column_sources") for r in packet["results"]):
        packet["continuation"] = ("column_sources 列出可追溯的分组输入引用，已去重，仅说明列依赖。"
                                  "不证明有效成员相同或可加，核对实际列与计算范围。")
    if not multiple and packet.get("status") == "completed":
        if packet.get("method") in ("aggregate.groups@1", "derive.columns@1", "derive.features@1", "transform.table@1",
                                    "convert.types@1"):
            table = next((r for r in packet["results"] if r["kind"] == "table"), None)
            if table:
                packet["next_input"] = {"name": "t", "ref": table["ref"]}
                if packet["method"] == "convert.types@1":
                    packet["continuation"] = ("续算直接绑定 next_input，沿用表内单位，多表用不同 name。"
                                              "total.sources@1 的 sources 仍列原始版本。")
                elif packet["method"] == "aggregate.groups@1" and "continuation" not in packet:
                    if scope := comparison_scope(table.get("metric_basis", {})):
                        packet["continuation"] = f"{table['product_ref']} {scope}"
        if probe := _continuation.investigation(packet):
            packet["investigation"] = probe
    return packet


def _remember_limits(attempt, packet, sources, params, previous_id=None):
    if not packet.get("limits") and packet.get("status") != "completed":
        return
    facts = attempt["facts"]
    scope = {"sources": sources, "measure": params.get("additive_measure"),
             **{k: params[k] for k in ("amount_column", "month_column", "unit_column")}}
    check = packet.get("key_check") or {}
    resolved = {}
    if (check.get("shared_keys") == 0 and not check["limits"]
            and (packet.get("status") == "completed"
                 or packet.get("conditions", {}).get("disjoint") == {"value": "yes", "origin": "key_check"})):
        resolved = {m["source"]: sources[m["source"]] for m in check["members"]}
    remaining = []
    for item in facts.get("source_limits") or ():
        old_check = item.get("key_check", {})
        if (old_check.get("shared_keys") and resolved
                and all(m["source"] in resolved and resolved[m["source"]] == item["sources"][m["source"]]
                        for m in old_check["members"])):
            # One measurement can be cited under more than one metric or member set.
            # Retire its veto everywhere, keeping unrelated decisions and original receipts.
            if any(item.get(k) != v for k, v in scope.items()):
                other = {k: v for k, v in item["conditions"].items() if k != "disjoint"}
                if any(v["value"] != "yes" for v in other.values()):
                    remaining.append({**item, "conditions": other, "key_check": {},
                                      "limits": ["原业务键冲突已另行核对，仍需核实该指标的可加性。"]})
            continue
        # A successful calculation resolves the same operands even if the earlier label was missing or wrong.
        if any(item.get(k) != v for k, v in scope.items() if k != "measure" or packet.get("limits")):
            remaining.append(item)
        elif old_check.get("shared_keys") and check and not check.get("shared_keys"):
            # An inconclusive check of another key cannot disprove a measured overlap.
            remaining.append(item)
    if packet.get("limits"):
        remaining.append({"execution_id": packet.get("execution_id", previous_id), **scope,
                          "limits": packet["limits"], "conditions": packet["conditions"],
                          **({"key_check": check} if check else {})})
    facts["source_limits"] = remaining


def _answered_cards(app, attempt):
    if not attempt["facts"].get("resume"):
        return ()
    return attempt_confirmations(app.store, attempt["session_id"], attempt["attempt_id"])


def _request_evidence(attempt, inputs, cards, *, per_source=False):
    """Capture the actual request and the matching questions and replies, in order."""
    evidence = {"question": attempt.get("question", ""), "confirmations": []}
    if revisions := attempt["facts"].get("revisions"):
        evidence["revisions"] = revisions
    refs = {item["ref"] for item in inputs}
    resume = attempt["facts"].get("resume") or {}
    if (not per_source and resume.get("previous_total_sources")
            and refs == {binding["ref"] for binding in resume["bindings"]}):
        evidence["changed_sources"] = resume["previous_total_sources"]
    for card in cards:
        covered = set(card["refs"])
        matches = refs <= covered if per_source else refs == covered
        if matches:
            item = {k: card[k] for k in ("card_id", "questions", "reply", "refs")}
            if not per_source and (binding := (attempt["facts"].get("total_cards") or {}).get(card["card_id"])):
                item["calculation"] = binding["scope"]
            evidence["confirmations"].append(item)
    return evidence


def _previous_subtotals(app, attempt, params):
    """Recover unchanged, readable operands for a follow-up decision or a source switch."""
    facts = attempt["facts"]
    binding = (facts.get("resume") or {}).get("previous_total")
    if params.get("disjoint") == "ask" or params.get("additive") == "ask":
        binding = facts.get("last_subtotals") or binding
    if not binding or not isinstance(params.get("sources"), list):
        return {}
    sid = attempt["session_id"]
    try:
        previous = execution_receipt(app.store, sid, binding["execution_id"])
    except KratosError:
        return {}
    receipt = previous["receipt"]
    if previous["request_id"] != attempt["request_id"] or any(
            params.get(k) != receipt["params"].get(k)
            for k in ("amount_column", "month_column", "unit_column", "rounding")):
        return {}
    local = previous["attempt_id"] == attempt["attempt_id"]
    if local and (params["sources"] != receipt["params"]["sources"]
                  or set(binding["refs"]).intersection(facts.get("late_results", ()))):
        return {}
    reusable = {}
    for item, ref, operand in zip(previous["inputs"], binding["refs"], receipt["source_operands"], strict=True):
        if item.get("unit_basis") or item.get("result_id") or item["ref"] not in params["sources"]:
            continue
        try:
            source, identity = inspect_version(app.store, sid, item["ref"])
            part = read_ref(app.store, sid, ref, load=False)
        except KratosError:
            continue
        revision = (source.get("description") or {}).get("revision")
        if (identity != item["source_id"] or item["description_revision"] != revision
                or facts.get("descriptions", {}).get(identity, revision) != revision
                or part["status"] != "available" or part["execution_id"] != previous["execution_id"]):
            continue
        _bind(attempt, identity, source["description"])
        reusable[item["ref"]] = {**item, "result_id": ref, "subtotal": part["meta"]["stats"],
                                 "operand": operand, "source_columns": source["dtypes"]}
        if local:
            reusable[item["ref"]].update(local_execution=previous["execution_id"], local_summary={
                "ref": ref, "product_ref": part["product_ref"], "kind": part["kind"],
                "cite": f"[[{part['product_ref']}]]",
                "title": part["meta"]["title"], "stats": part["meta"]["stats"], "scope": part["meta"]["scope"]})
    return reusable


def resume_calculation(app, attempt, binding, cancelled, clock):
    resume = attempt["facts"]["resume"]
    sid = attempt["session_id"]
    try:
        inputs = resume.get("bindings", ())
        if binding:
            previous = execution_receipt(app.store, sid, binding["execution_id"])
            if previous["attempt_id"] != attempt["attempt_id"] or any(
                    read_ref(app.store, sid, ref, load=False)["status"] != "available"
                    or ref in attempt["facts"].get("late_results", []) for ref in binding["refs"]):
                return {"message": "原小计不可用，未续算。请重新核对可用来源。"}
            inputs = previous["inputs"]
        changed = {}
        for item in inputs:
            identity = item["source_id"]
            current = current_description(app.store, sid, identity)
            revision = (current or {}).get("revision")
            if binding:
                delta = source_total_changes(binding["params"], item.get("description"), current)
                if not delta:
                    continue
            else:
                # No formula is bound yet. Only refresh definitions actually read for this card.
                if attempt["facts"].get("descriptions", {}).get(identity, revision) == revision:
                    continue
                delta = {}
            _bind(attempt, identity, current)
            changed[item["ref"]] = {"revision": revision, **delta}
        if changed:
            resume["changed_definitions"] = changed
            return {"changed_definitions": changed,
                    "message": "待答期间说明已变，未续算。旧结果按原定义保留，先查变更来源的最新说明，再按答复核算。"}
        if not binding:
            return None
        free_reply = any("text" in a for a in resume["reply"]["answers"])
        evidence = _request_evidence(attempt, previous["inputs"], _answered_cards(app, attempt))
        context = {key: attempt[key] for key in ("session_id", "request_id", "attempt_id")}
        context["call_id"] = resume["card_id"]
        packet = resume_source_total(app, context, previous, binding, evidence, cancelled, clock, free_reply=free_reply)
        _remember_limits(attempt, packet, binding["scope"]["sources"], binding["params"], binding["execution_id"])
        return None if free_reply else packet
    except KratosError as error:
        return error_packet(error)


def _quote_basis(attempt, inputs, method, params, answered):
    """Locate the cited text, without choosing between identical statements."""
    if method == "reconcile.tables@1" and "confirmed" in params:
        item = params["confirmed"]
        quote = item.get("quote") if isinstance(item, dict) else None
        field, error = "confirmed", "只接受本问或本次确认中已解释净额的原话"
    elif method == "illustrate.example@1" and "quote" in params:
        quote = params["quote"]
        field, error = "quote", "请逐字引用假设原文，合成示例不填 quote"
    elif method == "compare.followup@1" and "split_request" in params:
        quote = params["split_request"]
        field, error = "split_request", "无条件拆分须引用用户的分组原话。一般定位只需 group。"
    else:
        return None
    if not isinstance(quote, str) or not quote.strip():
        raise Invalid(error, ["args", field])
    evidence = _request_evidence(attempt, inputs, answered())
    original = quote in evidence["question"]
    revisions = [r["input_id"] for r in evidence.get("revisions", ()) if quote in r["text"]]
    cards = [c for c in evidence["confirmations"] if any(quote in text for text in _answer_texts(c))]
    if not (original or revisions or cards):
        raise Invalid(error, ["args", field])
    return {"in_question": original, "revision_ids": revisions, "confirmations": cards}


def _answer_texts(card):
    selections = {question["id"]: {option["id"]: option["label"] for option in question["options"]}
                  for question in card["questions"]}
    for reply in card["reply"]["answers"]:
        if reply.get("text"):
            yield reply["text"]
        if reply.get("option_id"):
            yield selections[reply["id"]][reply["option_id"]]
        for option in reply.get("option_ids", ()):
            yield selections[reply["id"]][option]


def _bind_units(attempt, binding, units, mode, index, cards):
    """The author selects meaning. The host binds only stated units to this request and source version."""
    path = ["inputs", index, "source_units"]
    if mode != "method" or "source_id" not in binding or "table" in binding or not isinstance(units, dict):
        raise Invalid("source_units 仅用于标准方法原表输入，按列名给出原单位。登记表沿用已有单位，请去掉此项", path)
    if not units:
        return
    evidence = _request_evidence(attempt, [binding], cards, per_source=True)
    replies = {card["card_id"]: tuple(_answer_texts(card)) for card in evidence["confirmations"]}
    cited = set()
    confirmed = (binding.get("description") or {}).get("columns", {})
    stated = {}
    columns = {col["name"] for col in binding["source_columns"]} if "subtotal" in binding else binding["frame"].columns
    for column, unit in units.items():
        if column not in columns:
            raise Invalid("原单位必须对应本版实际列名", path + [column])
        if not isinstance(unit, str) or not unit.strip() or unit != unit.strip() or not unit.isprintable():
            raise Invalid("原单位应为用户明示的非空单位文本", path + [column])
        answered = {key for key, texts in replies.items() if any(unit in text for text in texts)}
        prior = confirmed.get(column, {}).get("unit")
        if not answered and unit not in evidence["question"] and not any(
                unit in item["text"] for item in evidence.get("revisions", ())):
            if prior == unit:
                # The source already declares it. Do not claim a user statement or retry the calculation.
                continue
            raise Invalid("本问、有效修订及同版用户回答中没有该原单位，不可从目标单位猜测", path + [column])
        if prior and prior != unit and not answered:
            raise Invalid(f"{column} 的同版已确认单位为 {prior}，与 {unit} 冲突，请先 ask_user 澄清原单位", path + [column])
        stated[column] = unit
        cited.update(answered)
    if stated:
        evidence["confirmations"] = [card for card in evidence["confirmations"] if card["card_id"] in cited]
        binding["unit_basis"] = {**evidence, "units": stated, "request_id": attempt["request_id"]}


def _table_cite(product_ref):
    return f"[[{product_ref}:table]]"


def model_result(packet):
    """Build the first author view after registration and late-result accounting."""
    if "execution_id" not in packet:
        return packet
    view = {k: v for k, v in packet.items() if k not in ("artifact_shas", "registered_at", "result_registered_at")}
    if packet.get("method") == "compare.two_groups@1" and packet.get("results"):
        view["results"] = [{**r, "stats": model_observations(r["stats"])} if "stats" in r else r
                           for r in packet["results"]]
    if packet.get("method") == "correlation.matrix@1" and packet.get("results"):
        items = [dict(item) for item in packet["results"]]
        view["results"] = items
        for item in items:
            if item.get("role") in ("coefficients", "sample_sizes"):
                view["matrix_display"] = item.pop("display")
                # Both members have their own refs. Their axes and scope come from the same execution.
                if item.get("scope") == items[-1].get("scope"):
                    item.pop("scope", None)
                if item["role"] == "sample_sizes" and item.get("columns") == items[0].get("columns"):
                    item.pop("columns")
                    item["same_axes_as"] = items[0]["ref"]
    return view


def delivery_hint(app, attempt, packet, left_after):
    """Give the author actionable identities after errors, including prior successful calls."""
    for result in packet.get("results", ()):
        if result.get("kind") == "table" and result.get("product_ref"):
            result["table_cite"] = _table_cite(result["product_ref"])
    budget = attempt["budget"]
    rounds = max(0, left_after - budget["reserve_calls"] - 1)
    if packet.get("method") == SOURCE_TOTALS_ID and packet.get("failed") and packet.get("results"):
        packet["continuation"] = ("已登记小计直接引用。缺少合计依据时保留限制，不重复计算或改用其他工具补数。"
                                  "需用户决定时只问尚未明确且会改变答案的条件。")
        return
    exports = [item for item in packet.get("results", []) if item.get("kind") == "export"]
    if exports:
        packet["handoff"] = {
            "next": "导出文件逐格式交接，保留实际所求的格式，失败项写缺口。另需展示原表时使用原表自己的引用。",
            "available": [{"kind": "file", "ref": item["product_ref"], "format": file["format"]}
                          for item in exports for file in item.get("formats", []) if file["status"] == "available"]}
        return
    if packet.get("continuation") or packet.get("investigation") or packet.get("failed") or packet.get("error"):
        packet["tool_rounds_left"] = rounds
    if packet.get("parameter") and rounds:
        # Exact field correction needs no dump of unrelated prior tables.
        return
    if packet.get("failed") or packet.get("error") or packet.get("not_executed"):
        late = set(attempt["facts"].get("late_results", ()))
        registered = [item for item in attempt_results(app.store, attempt["session_id"], attempt["attempt_id"])
                      if item["status"] == "available" and item["product_ref"] and item["ref"] not in late]
        if registered:
            tables = [item for item in registered if item["kind"] == "table"][-5:]
            bindings = []
            for index, item in enumerate(reversed(tables)):
                name = "prior" if index == 0 else f"prior{index + 1}"
                meta = item["meta"]
                bindings.append({"input": {"name": name, "ref": item["ref"]}, "load": f"data('{name}')",
                                 "cite": item["product_ref"], "table_cite": _table_cite(item["product_ref"]),
                                 "title": meta.get("title"), "columns": meta["columns"],
                                 "rows": meta["row_count"], "scope": meta.get("scope"),
                                 "parents": item["parents"], "sources": item["depends"]})
            values = [item for item in registered if item["kind"] == "value"][-8:]
            packet["recovery"] = {
                "cite": [item["product_ref"] for item in registered[-16:]],
                "tables": bindings,
                "values": [{"cite": item["product_ref"], **{k: item["meta"].get(k) for k in
                            ("label", "value", "unit", "scope", "denominator")}} for item in values],
                "next": packet.get("continuation") or (
                    "已有结果直接引用。缺项优先核方法签名及参数，选择实际登记表的 input 放进 inputs。"
                    "丢失必要列须回到保留该列的上一步。确需自由计算时新进程用 load 读表。")}
            grouped = [{"input": basis["source"], "keys": basis["group_by"]} for item in tables
                       if (basis := item["meta"].get("metric_basis")) and "group_by" in basis and "source" in basis]
            if len(grouped) > 1 and rounds:
                packet["recovery"]["aggregates"] = grouped
                if not packet.get("continuation"):
                    packet["recovery"]["next"] += "若需跨表对齐，核下列实际分组键。缺键须从原表重做分组。"
    elif any(item.get("kind") in ("table", "chart", "summary", "value") for item in packet.get("results", [])):
        packet["handoff"] = {"calls_left_including_review": left_after}
        if packet.get("method") in ("compare.two_groups@1", "compare.did@1", "design.power@1",
                                    "compare.target@1", "compare.multiple@1", "estimate.bootstrap@1", "compare.margins@1",
                                    "regression.fit@1"):
            packet["handoff"]["display"] = "统计摘要用 cite 引用，交接填 product_ref。只有带 table_cite 的结果才能展开原表。"
        if not rounds:
            packet.pop("investigation", None)
            packet["handoff"]["next"] = "按已有登记交付，列出剩余缺项。"


def _bind(attempt: dict, source_id: str, description: dict | None) -> None:
    """记下当前工作实际采用的来源说明修订。"""
    adopted = attempt["facts"].setdefault("descriptions", {})
    adopted[source_id] = description["revision"] if description else None


def _converted_source(app, attempt, view):
    """Bind a row-preserving conversion to the exact source version it consumed."""
    sid = attempt["session_id"]
    run = execution_receipt(app.store, sid, view["execution_id"])
    conversion = view["data"].get("conversion") or {}
    if run["spec"].get("method") != "convert.types@1" or len(run["inputs"]) != 1:
        raise Invalid("跨来源汇总只接受原表或由原表直接转换的完整明细表")
    original, = run["inputs"]
    if (not original.get("source_id") or original["ref"] != conversion.get("input")
            or original["row_count"] != view["row_count"]):
        raise Invalid("无法由转换表确认原始来源及完整行范围")
    source, identity = inspect_version(app.store, sid, original["ref"])
    revision = (source["description"] or {}).get("revision")
    if (original["source_id"] != identity or original["description_revision"] != revision
            or attempt["facts"].get("descriptions", {}).get(identity, revision) != revision):
        return {"ref": original["ref"], "binding_error": {"message": "转换表采用的来源说明已变，须按当前说明重新转换"}}
    _bind(attempt, identity, source["description"])
    failed = {col: positions["failed_rows"] for col, positions in run["receipt"]["effects"]["columns"].items()
              if positions.get("failed_rows")}
    return {**original, "result_id": view["ref"], "table": view["data"], "conversion_failures": failed}


def _input(app, attempt: dict, ref: str, *, for_total=False) -> dict:
    """来源引用给真实输入；表结果引用让 Python 或方法消费已核的登记产物，并带上父结果身份。

    来源输入同时带上本次采用的已确认说明及其修订，执行回执据此回指口径。
    """
    if ref.startswith("result:"):
        view = read_ref(app.store, attempt["session_id"], ref)
        if view["status"] != "available":
            raise Denied(view["status"], view["reason"] or f"结果当前不可用（{view['status']}）")
        if view["kind"] != "table":
            raise Invalid("只有表结果可以作为计算输入", ["ref"])
        if for_total:
            return _converted_source(app, attempt, view)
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
            "original_header": (view.table_info or {}).get("header"),
            **({"percentage_columns": percentages} if (percentages := (view.table_info or {}).get("percentage_columns")) else {}),
            "description_revision": revision,
            "description": {key: description[key] for key in ("grain", "columns")} if description else None}
