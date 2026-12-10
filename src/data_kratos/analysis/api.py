"""分析执行：只读提供方法目录与签名；``execute`` 执行已获许可的调用并返回回执与短回包。

标准方法在应用进程内执行；本地 Python 每次新建子进程。两个分支共用同一结果登记入口。
"""

from __future__ import annotations

from datetime import datetime
from hashlib import sha256
from platform import platform, python_version

from data_kratos.analysis import _join, _methods, _multi, _python, _types, _worker
from data_kratos.contracts.clock import now
from data_kratos.contracts.codec import encode
from data_kratos.contracts.errors import Invalid, KratosError
from data_kratos.contracts.ids import new_id, result_ref
from data_kratos.evidence.write_api import check_table_target, register_export, register_result

__all__ = ["catalog", "signature", "search_methods", "execute", "modes", "cancel_execution", "python_available",
           "python_note", "PYTHON_ID", "MULTI_ID", "MULTI_MAX_INPUTS"]

PREVIEW_ROWS = 10
PYTHON_ID = _python.CONTRACT_ID
MULTI_ID = _multi.ID
MULTI_MAX_INPUTS = _multi.MAX_INPUTS


def catalog(*, include_all: bool = False) -> list[dict]:
    return _methods.catalog(python_available(), include_all=include_all)


def signature(method_id: str) -> dict | None:
    return _methods.signature(method_id, python_available())


def search_methods(query: str, *, limit: int | None = 5) -> list[dict]:
    return _methods.search(query, python_available())[:limit]


def python_note() -> str:
    """工具定义里关于默认入口的一句话约定；完整运行环境与示例按 python@1 读取。"""
    if not python_available():
        return ""
    return ("python 模式：data('<输入别名>') 取表，emit_table('结果名', frame) 登记表，emit_value 登记数值。"
            "出图用 emit_chart('图名', table='结果名', kind='line', x='日期列', y='数值列')；无需导入绘图库。"
            f"参数及运行环境按 inspect(kind=\"method\", ref=\"{_python.CONTRACT_ID}\") 读取。"
            "只求一个值时，用已读原列值和 Python 内置运算直接登记为 emit_value。"
            "pandas、numpy 的内部导入仍受限制。")


def python_available() -> bool:
    return _python.available()


def modes() -> tuple[str, ...]:
    """运行时实际可用的计算分支，工具声明与之一致。"""
    return ("method", "python", "export") if python_available() else ("method", "export")


def cancel_execution(execution_id: str) -> dict:
    """向当前执行请求中止并回报真实状态。"""
    return _python.cancel(execution_id)


def execute(app, context: dict, args: dict, bound: list[dict], cancelled=None, clock=None) -> dict:
    """``context`` 含会话、请求、尝试与调用身份；``bound`` 是已核读权的确切输入；``cancelled`` 供运行请求中止；
    ``clock`` 与运行的整轮时限同源，登记完成的时刻按它记录。

    方法、真实输入、列与参数在执行前验证；无效调用抛 ``Invalid``，此时没有任何执行被启动或登记。
    """
    mode = args.get("mode")
    names = [item["name"] for item in bound]
    if len(set(names)) != len(names):
        raise Invalid("输入别名须唯一", ["inputs"])
    if mode == "export":
        return _run_export(app, context, args, bound, clock)
    if "formats" in args:
        raise Invalid("formats 只用于 export 模式", ["formats"])
    if mode == "method" and args.get("method") == MULTI_ID:
        return _run_multi(app, context, args, bound, cancelled, clock)
    frames = {item["name"]: item["frame"] if "frame" in item else _frame(item["table"]) for item in bound}
    if mode == "method":
        if not bound:
            raise Invalid("方法调用至少需要一个输入", ["inputs"])
        if args.get("method") == _join.ID:
            return _run_join(app, context, args, bound, frames, clock)
        return _run_method(app, context, args, bound, frames, clock)
    if mode == "python":
        if not python_available():
            raise Invalid("本地 Python 执行依赖缺失（需要 pandas 与 numpy），可用分支：method", ["mode"])
        return _run_python(app, context, args, bound, frames, cancelled, clock)
    raise Invalid(f"mode 须为 {' / '.join(modes())}", ["mode"])


def _run_export(app, context, args, bound, clock):
    if len(bound) != 1:
        raise Invalid("导出须绑定一张已登记的表或一个精确源版", ["inputs"])
    formats = args.get("formats", ["csv"])
    if (not isinstance(formats, list) or not formats
            or not all(isinstance(fmt, str) and fmt in _worker.DOWNLOADS for fmt in formats)):
        raise Invalid("formats 须选 csv、xlsx 或 json", ["formats"])
    if any(key in args for key in ("method", "args", "code", "timeout")):
        raise Invalid("导出只使用 inputs 和 formats", ["mode"])
    [item] = bound
    table = item.get("table")
    if table is None:
        frame = item["frame"]
        columns, rows = _worker.jsonable(frame)
        table = {"columns": columns, "rows": rows, "scope": f"来源 {item['ref']}",
                 "column_types": _worker.datetime_columns(frame),
                 "title": item["ref"].split(":")[1]}
        table["rows"] = [[_types.preview_value(value) for value in row] for row in rows]
    spec = {"ref": item["ref"], "formats": list(dict.fromkeys(formats))}
    execution = _execution(context, "export", spec, bound, now())
    execution.update(finished_at=now(), receipt={**execution["receipt"], "parent_ref": item["ref"],
                                                "rows": len(table["rows"]), "columns": table["columns"]})
    return register_export(app.store, execution, table, table.get("title") or item["name"], item["ref"],
                           depends=_sources(bound), parents=_consumed(bound), clock=clock)


INPUT_KEYS = ("name", "ref", "source_id", "sha256", "row_count", "result_id", "description_revision", "description",
              "file_id", "file_version_id", "worksheet")


def _execution(context: dict, mode: str, spec: dict, bound: list[dict], started_at: str) -> dict:
    """执行记录：输入带上各自实际采用的已确认来源说明及其修订，回执据此回指口径。"""
    return {"execution_id": new_id("execution"), **context, "mode": mode, "spec": spec,
            "inputs": [{key: item[key] for key in INPUT_KEYS if key in item} for item in bound],
            "status": "running", "started_at": started_at, "finished_at": started_at,
            "receipt": {"environment": _environment()}, "error": None}


def _environment():
    return {"python": python_version(), "platform": platform(), "pandas": _worker.pd.__version__,
            "numpy": _worker.np.__version__}


def _frame(table: dict):
    import pandas as pd
    from data_kratos.contracts.numbers import MAX_SAFE_INTEGER

    declared = table.get("column_types")
    rows, columns = table["rows"], table["columns"]
    wide = {index for row in rows for index, value in enumerate(row)
            if type(value) is int and abs(value) > MAX_SAFE_INTEGER} if declared is None else set()
    if wide:
        frame = pd.DataFrame({column: pd.Series([row[index] for row in rows], dtype=object if index in wide else None)
                              for index, column in enumerate(columns)})
    else:
        frame = pd.DataFrame(rows, columns=columns, dtype=object if declared is not None else None)
    if declared is not None:
        for name, kind in declared.items():
            if kind == "datetime":
                frame[name] = frame[name].map(datetime.fromisoformat, na_action="ignore")
        frame.attrs["column_types"] = declared
    for key in ("column_units", "window"):
        if key in table:
            frame.attrs[key] = table[key]
    return frame


def _sources(bound: list[dict]) -> list[str]:
    """已物化的来源输入就是宿主能证明的访问范围：任意代码的产物保守依赖全部来源输入。"""
    return [item["source_id"] for item in bound if item.get("source_id")]


def _consumed(bound: list[dict]) -> list[str]:
    """本次作为输入消费的登记结果，产物沿原结果保留血缘。"""
    return [item["result_id"] for item in bound if item.get("result_id")]


def _run_method(app, context: dict, args: dict, bound: list[dict], frames: dict, clock=None, *, subject=None) -> dict:
    method_id = args.get("method")
    if method_id == _python.CONTRACT_ID:
        raise Invalid(f"{_python.CONTRACT_ID} 是运行环境说明，不是方法；自由计算用 mode=\"python\"", ["mode"])
    method = _methods.get(method_id) if isinstance(method_id, str) else None
    if method is None:
        raise Invalid(f"未登记的方法：{method_id!r}；可用：{', '.join(_methods.METHODS)}", ["method"])
    params = args.get("args")
    if not isinstance(params, dict):
        raise Invalid("方法调用须提供 args 对象", ["args"])
    for key in ("code", "timeout"):
        if key in args:
            raise Invalid(f"method 分支不接受 {key}", [key])
    params = method.validate(params, frames)
    name = params["input"]
    spec = {"method": method.id, "args": params}
    execution = _execution(context, "method", spec, bound, now())
    try:
        adopted = next(item for item in bound if item["name"] == name)
        result = method.run(params, frames[name], adopted)
        members = _method_members(result, bound)
        if subject:
            for member in members:
                member["meta"]["title"] = f"{subject} · {member['meta']['title']}"
    except Exception as error:  # 已执行但失败：记录实际范围，不造成功证据
        execution.update(status="failed", finished_at=now(),
                         error={"type": type(error).__name__, "message": str(error)[:300]})
        return register_result(app.store, execution, [], clock=clock)
    execution.update(status="completed", finished_at=now(), receipt={
        **execution["receipt"],
        "method": method.id, "params": spec["args"], "runtime": "in-process",
        "sample": result.sample, "limits": result.stats["limits"],
        **({"effects": result.effects} if result.effects is not None else {})})
    return register_result(app.store, execution, members, clock=clock)


def _run_multi(app, context, args, bound, cancelled, clock):
    method = _methods.get(MULTI_ID)
    params = args.get("args")
    if not isinstance(params, dict) or "code" in args or "timeout" in args:
        raise Invalid("多源方法按版本签名使用 inputs 和 args", ["args"])
    by_name = {item["name"]: item for item in bound}
    if not 1 <= len(by_name) <= MULTI_MAX_INPUTS or (params.get("operation") == "joint" and len(by_name) < 2):
        raise Invalid("独立分析须有 1—16 个来源，联合分析须有 2—16 个来源", ["inputs"])
    entries = method.validate(params, by_name)
    failures = {name: item["binding_error"] for name, item in by_name.items() if "binding_error" in item}
    if params["operation"] == "independent":
        return _run_independent(app, context, method.id, by_name, entries, failures, cancelled, clock)
    if failures:
        return {"mode": "method", "method": method.id, "status": "failed", "results": [],
                "failed": list(failures.values())}
    if cancelled and cancelled():
        return {"mode": "method", "method": method.id, "status": "failed", "results": []}
    frames = {name: item["frame"] if "frame" in item else _frame(item["table"]) for name, item in by_name.items()}
    execution = _execution(context, "method", {"method": method.id, "args": params}, bound, now())
    frame, coverage = method.run(entries, params["combine"], by_name, frames)
    limits = coverage["limits"]
    goal = {"sum": "全部声明源的自然日总额", "difference": "两源自然日差值"}.get(params["combine"])
    findings = [{"name": goal, "message": "；".join(limits)}] if goal and limits else []
    scope = f"按自然日对齐 {len(entries)} 个源，窗口并集 {len(frame)} 日，空格表示未观测。"
    if "combined" not in frame.columns:
        title = "逐源自然日并列表"
        if findings:
            scope += f"未交付所求{goal}。{findings[0]['message']}。"
    else:
        title = goal
    result = _methods.MethodResult("daily_alignment", title, scope, coverage, coverage, frame)
    execution.update(status="partial" if findings else "completed", finished_at=now(),
                     receipt={**execution["receipt"], "method": method.id, "params": params, "runtime": "in-process",
                              "sample": coverage, "limits": limits, "failed_members": findings})
    return register_result(app.store, execution, _method_members(result, bound), clock=clock)


def _run_join(app, context, args, bound, frames, clock):
    method = _methods.get(_join.ID)
    if not isinstance(args.get("args"), dict) or any(key in args for key in ("code", "timeout")):
        raise Invalid("连接须按方法签名提供 args", ["args"])
    params = method.validate(args["args"], frames)
    name, replace = params.get("save_as"), params.get("replace_ref")
    check_table_target(app.store, context["session_id"], name, replace)
    execution = _execution(context, "method", {"method": method.id, "args": params}, bound, now())
    table, sample, effects = method.run(params, frames, bound)
    scope = (f"{params['how']} 连接，左侧 {sample['left']['input_rows']} 行，右侧 {sample['right']['input_rows']} 行，"
             f"输出 {sample['output_rows']} 行，其中匹配 {sample['matched_rows']}、"
             f"左独有 {sample['left_only_rows']}、右独有 {sample['right_only_rows']}。")
    result = _methods.MethodResult("joined", name or "两表连接结果", scope, sample, sample, table, effects)
    execution.update(status="completed", finished_at=now(),
                     receipt={**execution["receipt"], "method": method.id, "params": params, "runtime": "in-process", "sample": sample,
                              "effects": effects, "limits": sample["limits"]})
    members = _method_members(result, bound, formats=params["formats"])
    return register_result(app.store, execution, members, clock=clock,
                           table_save={"name": name, "replace_ref": replace})


def _run_independent(app, context, method_id, bound, entries, failures, cancelled, clock):
    results, receipts, registered = [], [], {}
    for entry in entries:
        name = entry["input"]
        item = bound[name]
        if name in failures:
            continue
        if cancelled and cancelled():
            failures[name] = {"name": name, "ref": item["ref"], "message": "当前尝试已停止或到达时限"}
            continue
        method, params = entry["method"], entry["args"]
        try:
            if not isinstance(method, str) or method == method_id or not isinstance(params, dict):
                raise Invalid("逐源操作须使用已登记的单表方法及参数对象", ["args", "operations"])
            frame = item["frame"] if "frame" in item else _frame(item["table"])
            packet = _run_method(app, context, {"method": method, "args": {**params, "input": name}},
                                 [item], {name: frame}, clock, subject=item["ref"])
            receipts.append({"name": name, "ref": item["ref"], "method": method,
                             "execution_id": packet["execution_id"], "status": packet["status"]})
            if packet.get("error"):
                failures[name] = {"name": name, "ref": item["ref"], "message": packet["error"]["message"]}
            for result in packet["results"]:
                results.append({**result, "input_ref": item["ref"], "input": name})
                registered[result["ref"]] = packet["registered_at"]
        except KratosError as error:
            failures[name] = {"name": name, "ref": item["ref"], "message": str(error)}
        except Exception as error:
            failures[name] = {"name": name, "ref": item["ref"], "message": f"结果未能登记（{type(error).__name__}）"}
    return {"mode": "method", "method": method_id, "status": ("partial" if results else "failed") if failures else "completed",
            "results": results, "failed": list(failures.values()), "executions": receipts, "result_registered_at": registered,
            **({"execution_id": receipts[0]["execution_id"]} if receipts else {})}


def _method_members(result, bound: list[dict], *, formats=None) -> list[dict]:
    lineage = {"depends": _sources(bound), "parents": _consumed(bound)}
    summary = {"name": result.name, "kind": "summary", "data": encode({**result.stats,
               **({"effects": result.effects} if result.effects is not None else {})}), **lineage,
               "meta": {"title": result.title, "stats": result.stats, "scope": result.scope}}
    if result.table is None:
        return [summary]
    summary["name"] += "_effects"
    summary["meta"]["title"] += " · 执行记录"
    columns, rows = _worker.jsonable(result.table)
    rows = [[_types.preview_value(cell) for cell in row] for row in rows]
    meta = {"columns": columns, "row_count": len(rows), "scope": result.scope,
            "title": result.title, "download": formats or ["csv"]}
    attrs = {key: result.table.attrs[key] for key in ("column_types", "column_units", "window")
             if key in result.table.attrs}
    if attrs.get("column_units"):
        meta["column_units"] = attrs["column_units"]
    table = {**meta, **attrs, "rows": rows}
    return [{"name": result.name, "kind": "table", "data": encode(table), **lineage,
             "meta": {**meta, "preview": rows[:PREVIEW_ROWS]}}, summary]


def _run_python(app, context: dict, args: dict, bound: list[dict], frames: dict, cancelled, clock=None) -> dict:
    timeout = _python.check_timeout(args.get("timeout"))
    code = _python.check_code(args.get("code"))
    for key in ("method", "args"):
        if key in args:
            raise Invalid(f"python 分支不接受 {key}", [key])
    digest = sha256(code.encode("utf-8")).hexdigest()
    execution = _execution(context, "python", {"code": code, "code_sha256": digest, "timeout": timeout},
                           bound, now())
    bound_tables = {item["name"]: item["result_id"] for item in bound if item.get("result_id")}
    stop = _python.register(execution["execution_id"])
    try:
        outcome = _python.run_child(frames, code, timeout, stop.is_set if cancelled is None
                                    else (lambda: stop.is_set() or cancelled()), result_tables=bound_tables)
    finally:
        _python.unregister(execution["execution_id"])
    execution["finished_at"] = now()
    result = outcome.get("result")
    receipt = {**execution["receipt"], **{key: outcome.get(key) for key in ("pid", "exit_code", "duration_ms", "process_closed")}}
    receipt.update(runtime="local-python", timeout_seconds=timeout, code_sha256=digest,
                   stderr_tail=outcome.get("stderr_tail", ""))
    execution["receipt"] = receipt
    if outcome["status"] != "completed":
        execution.update(status=outcome["status"], receipt=receipt, error={"type": outcome["status"], "message": outcome["error"]})
        return register_result(app.store, execution, [], clock=clock)
    receipt.update(reads=result["reads"], versions=result["versions"], failed_members=result["failed"])
    execution["status"] = "completed" if result["ok"] else "failed"
    if not result["ok"]:
        execution["error"] = result["error"]
    tables = {}
    declared_refs = {}
    values = {member["name"]: member for member in result["members"] if member["kind"] == "value"}
    depends, lineage = _sources(bound), _consumed(bound)
    results = [{"name": "stdout", "kind": "stdout", "data": encode({"text": result["stdout"]}),
                "depends": depends, "parents": lineage,
                "meta": {"note": "print 输出；单值不升级为已核事实", "truncated": result["stdout_truncated"]}}]
    for member in result["members"]:
        name, kind = member["name"], member["kind"]
        if kind == "table":
            tables[name] = result_ref(execution["execution_id"], name)
            results.append({"name": name, "kind": "table", "data": encode(member), "depends": depends,
                            "parents": lineage,
                            "meta": {"columns": member["columns"], "preview": member["rows"][:PREVIEW_ROWS],
                                     "row_count": member["row_count"], "scope": member["scope"],
                                     "title": member["title"], "download": member["download"]}})
        elif kind == "chart":
            data_ref = tables.get(member["table"]) or bound_tables[member["table"]]
            chart = member["chart"]
            unit = (frames[member["table"]].attrs.get("column_units", {}).get(chart["y"])
                    if data_ref == bound_tables.get(member["table"]) else None)
            if not unit and _declared_column_unit(member["unit"], bound):
                unit = member["unit"]
            if unit:
                chart["unit"] = unit
            results.append({"name": name, "kind": "chart", "data": encode(member), "depends": depends,
                            "parents": list(dict.fromkeys([*lineage, data_ref])),
                            "meta": {"title": member["title"], "data_ref": data_ref, "chart": chart}})
        else:
            cited = [declared_refs[parent] for parent in member["parents"] if parent in declared_refs]
            meta = {key: member[key] for key in ("label", "value", "unit", "scope")}
            if member.get("denominator"):
                meta["denominator"] = {"ref": result_ref(execution["execution_id"], member["denominator"]),
                                       "value": values[member["denominator"]]["value"]}
                cited.append(meta["denominator"]["ref"])
            if member["unit"] and not _declared_column_unit(member["unit"], bound):
                meta.update(unit="", unit_declared=member["unit"])
            results.append({"name": name, "kind": "value", "data": encode(member), "depends": depends,
                            "parents": list(dict.fromkeys([*lineage, *cited])), "meta": meta})
        if kind in ("table", "value"):
            declared_refs[name] = result_ref(execution["execution_id"], name)
    packet = register_result(app.store, execution, results, artifacts={"code": code.encode("utf-8")}, clock=clock)
    if (execution["error"] or {}).get("type") in ("NameError", "ImportError"):
        packet["hint"] = _python.ENV_HINT  # 名称或导入用错时指回运行环境说明
    return packet


def _declared_column_unit(unit: str, bound: list[dict]) -> bool:
    """产物单位取本次已绑定来源说明中的结构化列单位。"""
    return bool(unit) and any(unit == column.get("unit") for item in bound
                              for column in (item.get("description") or {}).get("columns", {}).values())
