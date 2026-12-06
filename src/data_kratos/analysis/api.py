"""分析执行：只读提供方法目录与签名；``execute`` 执行已获许可的调用并返回回执与短回包。

标准方法在应用进程内执行；本地 Python 每次新建子进程。两个分支共用同一结果登记入口。
"""

from __future__ import annotations

from hashlib import sha256

from data_kratos.analysis import _methods, _python
from data_kratos.contracts.clock import now
from data_kratos.contracts.codec import encode
from data_kratos.contracts.errors import Invalid
from data_kratos.contracts.ids import new_id, result_ref
from data_kratos.evidence.write_api import register_result

__all__ = ["catalog", "signature", "search_methods", "execute", "modes", "cancel_execution", "python_available",
           "python_note", "PYTHON_ID"]

PREVIEW_ROWS = 10
PYTHON_ID = _python.CONTRACT_ID


def catalog() -> list[dict]:
    return _methods.catalog(python_available())


def signature(method_id: str) -> dict | None:
    return _methods.signature(method_id, python_available())


def search_methods(query: str) -> list[dict]:
    return _methods.search(query, python_available())


def python_note() -> str:
    """工具定义里关于默认入口的一句话约定；完整运行环境与示例按 python@1 读取。"""
    if not python_available():
        return ""
    return ("python 模式：用 data('<输入别名>') 取表，用 emit_table / emit_chart / emit_value 登记产物；"
            f"完整运行环境与示例先按 inspect(kind=\"method\", ref=\"{_python.CONTRACT_ID}\") 读取。")


def python_available() -> bool:
    return _python.available()


def modes() -> tuple[str, ...]:
    """运行时实际可用的计算分支，工具声明与之一致。"""
    return ("method", "python") if python_available() else ("method",)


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
    frames = {item["name"]: item["frame"] if "frame" in item else _frame(item["table"]) for item in bound}
    if mode == "method":
        if not bound:
            raise Invalid("方法调用至少需要一个输入", ["inputs"])
        return _run_method(app, context, args, bound, frames, clock)
    if mode == "python":
        if not python_available():
            raise Invalid("本地 Python 执行依赖缺失（需要 pandas 与 numpy），可用分支：method", ["mode"])
        return _run_python(app, context, args, bound, frames, cancelled, clock)
    raise Invalid(f"mode 须为 {' / '.join(modes())}", ["mode"])


INPUT_KEYS = ("name", "ref", "source_id", "sha256", "row_count", "result_id", "description_revision", "description")


def _execution(context: dict, mode: str, spec: dict, bound: list[dict], started_at: str) -> dict:
    """执行记录：输入带上各自实际采用的已确认来源说明及其修订，回执据此回指口径。"""
    return {"execution_id": new_id("execution"), **context, "mode": mode, "spec": spec,
            "inputs": [{key: item[key] for key in INPUT_KEYS if key in item} for item in bound],
            "status": "running", "started_at": started_at, "finished_at": started_at,
            "receipt": {}, "error": None}


def _frame(table: dict):
    import pandas as pd

    return pd.DataFrame(table["rows"], columns=table["columns"])


def _sources(bound: list[dict]) -> list[str]:
    """已物化的来源输入就是宿主能证明的访问范围：任意代码的产物保守依赖全部来源输入。"""
    return [item["source_id"] for item in bound if item.get("source_id")]


def _consumed(bound: list[dict]) -> list[str]:
    """本次作为输入消费的登记结果，产物沿原结果保留血缘。"""
    return [item["result_id"] for item in bound if item.get("result_id")]


def _run_method(app, context: dict, args: dict, bound: list[dict], frames: dict, clock=None) -> dict:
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
    name, column = method.validate(params, frames)
    spec = {"method": method.id, "args": {"input": name, "column": column}}
    execution = _execution(context, "method", spec, bound, now())
    try:
        stats = method.run(frames[name][column])
    except Exception as error:  # 已执行但失败：记录实际范围，不造成功证据
        execution.update(status="failed", finished_at=now(),
                         error={"type": type(error).__name__, "message": str(error)[:300]})
        return register_result(app.store, execution, [], clock=clock)
    execution.update(status="completed", finished_at=now(), receipt={
        "method": method.id, "params": spec["args"], "runtime": "in-process",
        "sample": {key: stats[key] for key in ("rows_total", "valid", "missing", "non_numeric",
                                                 "nonfinite_excluded", "zeros")},
        "limits": stats["limits"]})
    scope = (f"共 {stats['rows_total']} 行；有效 {stats['valid']}，缺失 {stats['missing']}，"
             f"非数值 {stats['non_numeric']}，非有限排除 {stats['nonfinite_excluded']}；"
             f"观测零计入有效值（本次 {stats['zeros']} 个）")
    return register_result(app.store, execution, [{
        "name": f"{method.id.split('.')[0].split('@')[0]}_{column}", "kind": method.member,
        "data": encode(stats), "depends": _sources(bound), "parents": _consumed(bound),
        "meta": {"title": f"{column} 的数值分布（{method.id}）", "stats": stats, "scope": scope}}], clock=clock)


def _run_python(app, context: dict, args: dict, bound: list[dict], frames: dict, cancelled, clock=None) -> dict:
    timeout = _python.check_timeout(args.get("timeout"))
    code = _python.check_code(args.get("code"))
    for key in ("method", "args"):
        if key in args:
            raise Invalid(f"python 分支不接受 {key}", [key])
    digest = sha256(code.encode("utf-8")).hexdigest()
    execution = _execution(context, "python", {"code": code, "code_sha256": digest, "timeout": timeout},
                           bound, now())
    stop = _python.register(execution["execution_id"])
    try:
        outcome = _python.run_child(frames, code, timeout, stop.is_set if cancelled is None
                                    else (lambda: stop.is_set() or cancelled()))
    finally:
        _python.unregister(execution["execution_id"])
    execution["finished_at"] = now()
    result = outcome.get("result")
    receipt = {key: outcome.get(key) for key in ("pid", "exit_code", "duration_ms", "process_closed")}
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
    tables = {member["name"]: result_ref(execution["execution_id"], member["name"])
              for member in result["members"] if member["kind"] == "table"}
    values = {member["name"]: member for member in result["members"] if member["kind"] == "value"}
    depends, lineage = _sources(bound), _consumed(bound)
    results = [{"name": "stdout", "kind": "stdout", "data": encode({"text": result["stdout"]}),
                "depends": depends, "parents": lineage,
                "meta": {"note": "print 输出；单值不升级为已核事实", "truncated": result["stdout_truncated"]}}]
    for member in result["members"]:
        name, kind = member["name"], member["kind"]
        if kind == "table":
            results.append({"name": name, "kind": "table", "data": encode(member), "depends": depends,
                            "parents": lineage,
                            "meta": {"columns": member["columns"], "preview": member["rows"][:PREVIEW_ROWS],
                                     "row_count": member["row_count"], "scope": member["scope"],
                                     "title": member["title"], "download": member["download"]}})
        elif kind == "chart":
            results.append({"name": name, "kind": "chart", "data": encode(member), "depends": depends,
                            "parents": lineage + [tables[member["table"]]],
                            "meta": {"title": member["title"], "data_ref": tables[member["table"]],
                                     "chart": member["chart"]}})
        else:
            cited = [tables[parent] for parent in member["parents"] if parent in tables]
            cited += [result_ref(execution["execution_id"], parent) for parent in member["parents"] if parent in values]
            meta = {key: member[key] for key in ("label", "value", "unit", "scope")}
            if member.get("denominator"):
                meta["denominator"] = {"ref": result_ref(execution["execution_id"], member["denominator"]),
                                       "value": values[member["denominator"]]["value"]}
            basis = _unit_basis(member["unit"], bound, context.get("caliber") or [])
            if basis in ("question", "confirmation"):
                meta["unit_basis"] = basis  # 用户明说的口径保留出处
            if basis is None:  # 来源说明和用户口径都没有给出的单位不当成已知
                meta.update(unit="", unit_declared=member["unit"])
            results.append({"name": name, "kind": "value", "data": encode(member), "depends": depends,
                            "parents": lineage + cited, "meta": meta})
    packet = register_result(app.store, execution, results, artifacts={"code": code.encode("utf-8")}, clock=clock)
    if (execution["error"] or {}).get("type") in ("NameError", "ImportError"):
        packet["hint"] = _python.ENV_HINT  # 名称或导入用错时指回运行环境说明
    return packet


_LEAD = "是为按用成以计折算"  # 用户明说单位时单位前面紧挨着的引导字；夹在别的词里（分位数、程度）不算
_NUMERAL = "零〇一二两三四五六七八九十"
_SCALE = "百千万亿"  # 位值字只在前面还有数词时才是数量的一部分（一千元）；单独贴着单位是复合单位（万元、千元）


def _quantity(text: str) -> bool:
    """这个位置之前是否是一个数量：以中文数字结尾，或以“数词 + 位值字”结尾（两千、三百万）。"""
    return bool(text) and (text[-1].isdigit() or text[-1] in _NUMERAL
                           or (text[-1] in _SCALE and len(text) > 1 and text[-2] in _NUMERAL))


def _stated_unit(unit: str, text: str) -> bool:
    """用户在这句话里是否明说了这个单位：前面是引导字（单位是元、按元）或数量（120 元、一笔、两千元）。"""
    start = text.find(unit)
    while start >= 0:
        before = text[:start].rstrip()  # 数值与单位之间可以有空白（120 元）
        if before and (before[-1] in _LEAD or _quantity(before)):
            return True
        start = text.find(unit, start + 1)
    return False


def _unit_basis(unit: str, bound: list[dict], caliber: list[dict]) -> str | None:
    """模型声明的单位有什么依据：来源说明的列单位或行粒度（description），或用户在原问、确认答复里说过的话
    （question／confirmation）；没有依据时为 None。没有声明单位按 absent。

    用户“说过”指明说了这个单位：前面是引导字（单位是元、按元）或数字（120 元、一笔）。单位字只是出现在别的词里
    （分位数里的分、程度里的度），或属于更长的单位（美元、万元里的元），都不算。
    """
    if not unit:
        return "absent"
    for item in bound:
        description = item.get("description")
        if description and (unit in {column.get("unit") for column in description["columns"].values()}
                            or unit in description.get("grain", "")):
            return "description"
    for stated in caliber:
        if _stated_unit(unit, stated["text"]):
            return stated["kind"]
    return None
