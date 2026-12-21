"""分析执行：只读提供方法目录与签名；``execute`` 执行已获许可的调用并返回回执与短回包。

标准方法在应用进程内执行；本地 Python 每次新建子进程。两个分支共用同一结果登记入口。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from fractions import Fraction
import json
from threading import Lock
from time import monotonic
from hashlib import sha256
from platform import platform, python_version

from data_kratos.analysis import (_explanations, _illustrations, _independent, _join, _methods, _model_methods, _multi, _power, _product, _python, _reconcile,
                                  _source_methods, _source_totals, _stat_charts, _transform, _types, _worker)
from data_kratos.contracts.clock import now
from data_kratos.contracts.codec import encode
from data_kratos.contracts.errors import Denied, Invalid, KratosError
from data_kratos.contracts.ids import new_id, result_ref
from data_kratos.evidence.read_api import read_model, read_ref
from data_kratos.evidence.write_api import check_table_target, prepared_columns, register_export, register_result, reuse_preparation

source_method_candidates = _source_methods.candidates
source_total_changes = _source_totals.definition_changes

__all__ = ["source_method_candidates", "catalog", "standard_method_ids", "signature", "search_methods", "execute", "modes", "cancel_execution", "python_available",
           "python_note", "PYTHON_ID", "MULTI_ID", "MULTI_MAX_INPUTS", "SOURCE_TOTALS_ID", "resume_source_total", "source_total_changes"]

PREVIEW_ROWS = 10
PYTHON_ID = _python.CONTRACT_ID
MULTI_ID = _multi.ID
MULTI_MAX_INPUTS = _multi.MAX_INPUTS
SOURCE_TOTALS_ID = _source_totals.ID


def standard_method_ids() -> list[str]:
    """只列可用于 method 的登记身份，不生成目录或探测自由 Python。"""
    return list(_methods.METHODS)


def catalog(*, include_all: bool = False, allow_python: bool = True) -> list[dict]:
    return _methods.catalog(allow_python and python_available(), include_all=include_all)


def signature(method_id: str, *, allow_python: bool = True) -> dict | None:
    return _methods.signature(method_id, method_id == PYTHON_ID and allow_python and python_available())


def search_methods(query: str, *, limit: int | None = 5, allow_python: bool = True) -> list[dict]:
    return _methods.search(query, allow_python and python_available())[:limit]


def python_note() -> str:
    """工具定义里关于默认入口的一句话约定；完整运行环境与示例按 python@1 读取。"""
    if not python_available():
        return ""
    return ("python 模式：data('<输入别名>') 取表，emit_table('结果名', frame) 登记表，emit_value 登记最终值，denominator 仅作标注。用 emit_ratio(新名,分子名,分母名) 取本次两个登记值相除。"
            "出图用 emit_chart('图名', table='结果名', kind='line', x='日期列', y='数值列')；无需导入绘图库。"
            f"参数及运行环境按 inspect(kind=\"method\", ref=\"{_python.CONTRACT_ID}\") 读取。"
            "仅对标准方法组合仍缺的步骤用代码。已有结果用表的 ref 绑定，从 data 读取实际列计算，不从原表重算或手填结果。"
            "pandas、numpy 的内部导入仍受限制。")


def python_available() -> bool:
    return _python.available()


def modes(*, allow_python: bool = True) -> tuple[str, ...]:
    """运行时实际可用的计算分支，工具声明与之一致。"""
    return ("method", "python", "export") if allow_python and python_available() else ("method", "export")


def cancel_execution(execution_id: str) -> dict:
    """向当前执行请求中止并回报真实状态。"""
    return _python.cancel(execution_id)


def execute(app, context: dict, args: dict, bound: list[dict], cancelled=None, clock=None, *, business_evidence=()) -> dict:
    """``context`` 含会话、请求、尝试与调用身份；``bound`` 是已核读权的确切输入；``cancelled`` 供运行请求中止；
    ``clock`` 与运行的整轮时限同源，登记完成的时刻按它记录。

    方法、真实输入、列与参数在执行前验证；无效调用抛 ``Invalid``，此时没有任何执行被启动或登记。
    """
    mode = args.get("mode")
    if mode == "python" and not app.python_enabled():
        raise Denied("python_disabled", "本机设置已禁用自由 Python；请使用已登记方法。")
    if "recompute" in args and (mode != "method" or type(args["recompute"]) is not bool):
        raise Invalid("recompute 是 method 模式的布尔参数", ["recompute"])
    names = [item["name"] for item in bound]
    if len(set(names)) != len(names):
        raise Invalid("输入别名须唯一", ["inputs"])
    if mode == "export":
        return _run_export(app, context, args, bound, clock)
    if "formats" in args:
        raise Invalid("formats 只用于 export 模式", ["formats"])
    if mode == "method" and args.get("method") == MULTI_ID:
        return _run_multi(app, context, args, bound, cancelled, clock, business_evidence)
    if mode == "method" and args.get("method") == SOURCE_TOTALS_ID:
        return _run_source_totals(app, context, args, bound, cancelled, clock, business_evidence)
    frames = {item["name"]: item["frame"] if "frame" in item else _frame(item["table"]) for item in bound}
    if mode == "method":
        if not bound and args.get("method") not in (_illustrations.EXAMPLE, _power.ID, _product.ID):
            raise Invalid("方法调用至少需要一个输入", ["inputs"])
        if args.get("method") == _join.ID:
            return _run_join(app, context, args, bound, frames, clock)
        return _run_method(app, context, args, bound, frames, clock, cancelled=cancelled, quote_basis=business_evidence)
    if mode == "python":
        if not python_available():
            raise Invalid("本地 Python 执行依赖缺失（需要 pandas 与 numpy），可用分支：method", ["mode"])
        return _run_python(app, context, args, bound, frames, cancelled, clock)
    raise Invalid(f"mode 须为 {' / '.join(modes(allow_python=app.python_enabled()))}", ["mode"])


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


INPUT_KEYS = ("name", "ref", "source_id", "sha256", "row_count", "result_id", "description_revision", "description", "unit_basis",
              "file_id", "file_version_id", "worksheet", "percentage_columns")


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
    for key in ("column_units", "window", "rate_scales", "rate_exclusions", "date_only_rows"):
        if key in table:
            frame.attrs[key] = table[key]
    if "rate_scales" not in table:
        # Older results retain the producing operation. Never infer a scale from values.
        scales = {m["name"]: 100 for m in table.get("metric_basis", {}).get("measures", ())
                  if m.get("op") in ("percentage", "relative_change") and m.get("unit") == "%"}
        for spec in table.get("conversion", {}).get("columns", ()):
            if spec.get("target_type") == "percentage_to_float" and spec.get("converted") and (
                    spec.get("failed") == spec.get("new_missing")):
                scales[spec["column"]] = 1
                frame.attrs["column_units"] = {**frame.attrs.get("column_units", {}), spec["column"]: "比例小数"}
        if scales:
            frame.attrs["rate_scales"] = scales
    return frame


def _sources(bound: list[dict]) -> list[str]:
    """已物化的来源输入就是宿主能证明的访问范围：任意代码的产物保守依赖全部来源输入。"""
    return [item["source_id"] for item in bound if item.get("source_id")]


def _consumed(bound: list[dict]) -> list[str]:
    """本次作为输入消费的登记结果，产物沿原结果保留血缘。"""
    return [item["result_id"] for item in bound if item.get("result_id")]


_PREPARATIONS = frozenset({"prepare.layout@1", "clean.outliers@1", "profile.records@1", "transform.table@1",
                           "profile.table@1", "describe.numeric@1", "describe.numeric@2",
                           "diagnose.types@1", "convert.types@1", "clean.missing@1", "aggregate.groups@1"})
_PREPARATION_LOCKS = [Lock() for _ in range(32)]


def _preparation_key(execution, *, by_column=False, subject=None):
    # Local input aliases do not change the operation. Exact source/result identities,
    # sheet, adopted description, validated parameters and environment do.
    args = {k: v for k, v in execution["spec"]["args"].items() if k not in ("input", "chart")}
    if by_column:
        args.pop("columns")
    source = {k: v for k, v in execution["inputs"][0].items() if k != "name"}
    method = execution["spec"]["method"]
    version = {"clean.missing@1": 3, "convert.types@1": 6, "profile.records@1": 3,
               "aggregate.groups@1": 4, "transform.table@1": 3}.get(method, 2)
    material = [version, method, source, args, execution["receipt"]["environment"]]
    if subject:
        material.append(subject)  # Per-source titles belong to the registered artifacts.
    return sha256(json.dumps(material, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _attempt_key(execution):
    """Ignore only the matching local binding pair in a validated single-table call."""
    inputs, spec, receipt = execution["inputs"], execution["spec"], execution["receipt"]
    params = spec["args"]
    if (spec["method"] != _reconcile.ID and len(inputs) == 1
            and inputs[0]["name"] == params.get("input")):
        inputs = [{k: v for k, v in inputs[0].items() if k != "name"}]
        spec = {**spec, "args": {k: v for k, v in params.items() if k != "input"}}
    material = [execution["attempt_id"], inputs, spec, receipt.get("quote_basis"), receipt["environment"]]
    return sha256(json.dumps(material, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _run_method(app, context: dict, args: dict, bound: list[dict], frames: dict, clock=None, *, subject=None, quote_basis=None, cancelled=None) -> dict:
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
    if "input" in method.params and "input" not in params and len(frames) == 1:
        params = {"input": next(iter(frames)), **params}
    params = method.validate(params, frames)
    if "formats" in params:
        check_table_target(app.store, context["session_id"], params.get("save_as"), params.get("replace_ref"))
    spec = {"method": method.id, "args": params}
    execution = _execution(context, "method", spec, bound, now())
    if quote_basis:
        execution["receipt"]["quote_basis"] = quote_basis
    if args.get("recompute"):
        execution["receipt"]["recompute"] = True
    if method.id in _model_methods.SPECS:
        return _run_model(app, execution, frames, bound, clock, cancelled)
    if method.id in (_reconcile.ID, "derive.columns@1", "rank.top@1", "decompose.change@1"):
        # Only pure, fully bound steps in this attempt. Do not reuse a
        # save operation or infer identity from display names or previews.
        if not params.get("save_as") and not params.get("replace_ref"):
            execution["receipt"]["preparation_key"] = _attempt_key(execution)
            if not args.get("recompute"):
                previous = reuse_preparation(app.store, execution, clock)
                if previous is not None:
                    return previous
        target = frames if method.id == _reconcile.ID else frames[params["input"]]
        return _compute_method(app, execution, method, target, bound, subject, clock)
    name = params["input"]
    if len(bound) == 1 and method.id in _PREPARATIONS and not params.get("save_as"):
        key = _preparation_key(execution, subject=subject)
        execution["receipt"]["preparation_key"] = key
        if method.id in {"profile.table@1", "describe.numeric@2"}:
            key = _preparation_key(execution, by_column=True)
            execution["receipt"]["column_key"] = key
        with _PREPARATION_LOCKS[int(key[:2], 16) % len(_PREPARATION_LOCKS)]:
            if args.get("recompute"):
                execution["receipt"].pop("column_key", None)
            else:
                previous = reuse_preparation(app.store, execution, clock, chart_factory=(
                    lambda parent: _group_chart(params["chart"], parent, bound)) if "chart" in params else None)
                if previous is not None:
                    return previous
            return _compute_method(app, execution, method, frames[name], bound, subject, clock)
    return _compute_method(app, execution, method, frames.get(name), bound, subject, clock, cancelled)


def _group_chart(chart, parent, bound):
    title = " × ".join([chart["x"], *([chart["group"]] if "group" in chart else [])]) + f" · {chart['y']}"
    definition = {"title": title, "data_ref": parent, "chart": chart}
    return {"name": "group_chart", "kind": "chart", "data": encode(definition),
            "depends": _sources(bound), "parents": [parent], "meta": definition}


def _compute_method(app, execution, method, frame, bound, subject, clock, cancelled=None):
    spec = execution["spec"]
    params = spec["args"]
    try:
        adopted = (bound if method.id == _reconcile.ID else
                   next((item for item in bound if item["name"] == params["input"]), {}))
        if "column_key" in execution["receipt"]:
            known = prepared_columns(app.store, execution, params["columns"])
            if known:
                execution["receipt"]["reused_columns"] = [c for c in params["columns"] if c in known]
                adopted = {**adopted, "prepared_columns": known}
        # Structural operations and diagnostics need the original cells, including
        # the values that were deliberately kept on a failed conversion.
        raw = frame
        if (not isinstance(frame, dict) and frame is not None and frame.attrs.get("rate_exclusions")
                and method.id not in {"convert.types@1", "diagnose.types@1", "transform.table@1",
                                      "clean.missing@1", "prepare.layout@1", "profile.records@1"}):
            frame = _types.rate_view(frame)
        if method.id == _product.ID:
            # Interaction rows can number in the tens of thousands. The
            # callback reads persisted state, so poll on elapsed time like
            # the worker and still check unconditionally before registration.
            next_poll = 0.0

            def stopped():
                nonlocal next_poll
                tick = monotonic()
                if tick < next_poll:
                    return False
                next_poll = tick + _python.POLL_CANCEL_SECONDS
                return cancelled()

            result = method.run(params, frame, adopted, stopped if cancelled else None)
        else:
            result = method.run(params, frame, adopted)
        if frame is not raw:
            excluded = raw.attrs["rate_exclusions"]
            result.stats["limits"].extend(
                f"{col} 有 {len(rows)} 行尚未确认为比例小数，计算时按未知处理，原值在输入表中保留。"
                for col, rows in excluded.items())
            if result.name in ("derived", "features"):
                for col in excluded:
                    result.table[col] = raw[col]
                result.table.attrs["rate_exclusions"] = excluded
        statistical = "chart" in params and result.name in (
            "did", "comparison", "multiple", "margins", "regression", "bootstrap", "planning")
        if statistical:
            drawing = _stat_charts.prepare(result, params)
            if drawing is None:
                result.stats["limits"].append("所选图没有可用的对应估计或比较项，未生成。")
            else:
                title, table, axes = drawing
                result = replace(result, table=table, scope=result.scope+" · "+title)
        members = _method_members(result, bound, formats=params.get("formats"))
        if method.id == _product.ID:
            if any(len(m["data"]) > _worker.MAX_MEMBER_BYTES for m in members):
                raise Invalid("分摊产物超过成员字节资源，未登记部分结果，可先比较总量", ["args"])
            if cancelled and cancelled():
                raise InterruptedError("已取消分摊")
        if result.name in ("multiple", "comparison") and result.table is not None:
            members[0]["meta"]["statistical"] = True
        if statistical and drawing is not None:
            parent = result_ref(execution["execution_id"], result.name)
            definition = dict(title=title, scope=result.scope, data_ref=parent, chart={**axes, "statistical": True})
            members[0]["meta"]["statistical"] = True
            members.append(dict(name=result.name+"_chart", kind="chart", data=encode(definition),
                                depends=_sources(bound), parents=[parent], meta=definition))
        if method.id in (_illustrations.EXAMPLE, _illustrations.MECHANISM):
            parent = result_ref(execution["execution_id"], result.name)
            definition = {"title": result.title, "scope": result.scope, "data_ref": parent,
                          "chart": result.stats["illustration"]}
            members.append({"name": result.name + "_chart", "kind": "chart", "data": encode(definition),
                            "depends": _sources(bound), "parents": [parent], "meta": definition})
        if method.id == "aggregate.groups@1" and "chart" in params:
            parent = result_ref(execution["execution_id"], result.name)
            members.append(_group_chart(params["chart"], parent, bound))
        if subject:
            for member in members:
                member["meta"]["title"] = f"{subject} · {member['meta']['title']}"
    except Invalid:
        raise  # 列类型检查与逐列计算共用一次读取，参数不适用时仍按调用前拒绝处理
    except Exception as error:  # 已执行但失败：记录实际范围，不造成功证据
        execution.update(status="failed", finished_at=now(),
                         error={"type": type(error).__name__, "message": str(error)[:300]})
        return register_result(app.store, execution, [], clock=clock)
    execution.update(status="completed", finished_at=now(), receipt={
        **execution["receipt"],
        "method": method.id, "params": spec["args"], "runtime": "in-process",
        "sample": result.sample, "limits": result.stats["limits"],
        **({"effects": result.effects} if result.effects is not None else {})})
    target = None
    if "formats" in params:
        target = {"name": params.get("save_as"), "replace_ref": params.get("replace_ref")}
    return register_result(app.store, execution, members, clock=clock, table_save=target)


def _run_multi(app, context, args, bound, cancelled, clock, source_limits):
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
        return _run_independent(app, context, method.id, by_name, entries, failures, cancelled, clock,
                                args.get("recompute", False))
    if failures:
        return {"mode": "method", "method": method.id, "status": "failed", "results": [],
                "failed": list(failures.values())}
    if cancelled and cancelled():
        return {"mode": "method", "method": method.id, "status": "failed", "results": []}
    frames = {name: item["frame"] if "frame" in item else _frame(item["table"]) for name, item in by_name.items()}
    execution = _execution(context, "method", {"method": method.id, "args": params}, bound, now())
    frame, coverage = method.run(entries, params["combine"], by_name, frames, source_limits)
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


def _run_source_totals(app, context, args, bound, cancelled, clock, business_evidence):
    started = now()
    method = _methods.get(SOURCE_TOTALS_ID)
    if not isinstance(args.get("args"), dict) or {"code", "timeout"} & args.keys():
        raise Invalid("跨来源汇总须按签名声明 inputs 和 args", ["args"])
    params = method.validate(args["args"], None)
    expected = params["sources"]
    actual = {}
    failures, parts, totals, members = [], [], [], []
    parents, files = [], set()
    for item in bound:
        ref = item["ref"]
        if ref not in expected:
            raise Invalid(f"绑定了未列入所求列表的来源：{ref}", ["inputs"])
        if ref in actual:
            failures.append({"name": ref, "message": "同一个来源版本重复绑定"})
        else:
            actual[ref] = item
    for index, ref in enumerate(expected, 1):
        item = actual.get(ref, {})
        if cancelled and cancelled():
            return {"mode": "method", "method": method.id, "status": "failed", "results": []}
        if not item.get("source_id"):
            issue = item.get("binding_error", {}).get("message", "未绑定可读的原始来源版本")
            failures.append({"name": ref, "message": issue})
            continue
        if "table" in item:
            item = {**item, "frame": _frame(item["table"])}
            changed = {c["column"]: c["target_type"] for c in item["table"]["conversion"]["columns"]}
            if (any(params.get(k) in changed for k in ("unit_column", "month_column", "global_key"))
                    or changed.get(params["amount_column"], "numeric") not in ("numeric", "numeric_with_suffix")):
                failures.append({"name": ref, "message": "转换须保留原币种、月份和业务键，仅按数值解析金额"})
                continue
        # The execution read this source even if no subtotal can be emitted.
        # Each successful member still depends only on its own input.
        parents.append(item)
        try:
            if "subtotal" in item:
                part, value = item["subtotal"], Fraction(item["operand"])
            else:
                part, value = _source_totals.subtotal(item, params)
                part, value = _source_totals.apply_source_rounding(part, value, params.get("rounding"))
        except Invalid as error:
            failures.append({"name": ref, "message": str(error)})
            continue
        file_id = item.get("file_id")
        if file_id and file_id in files:
            failures.append({"name": ref, "message": "同一原件的多个版本不能作为独立来源相加"})
        files.add(file_id)
        parts.append(part)
        totals.append(value)
        scope = (f"{part['period']}，{part['currency']}，"
                 f"{part['valid_amounts']}/{part['rows']} 行有效。{' '.join(part['limits'])}")
        result = _methods.MethodResult(f"source_{index}", f"{ref} 小计", scope, part, part)
        members.extend(_method_members(result, [item]))
    key_check = None
    if len(parents) == len(expected):
        # A failed amount conversion does not prevent checking the selected key.
        if params.get("global_key"):
            key_check = _source_totals.check_key(parents, params["global_key"])
        elif business_evidence:
            key_check = business_evidence.get("prior_key_check")
    return _finish_totals(app, context, params, parents, started, parts, totals, members, failures,
                          business_evidence, cancelled, clock, key_check=key_check)


def resume_source_total(app, context, previous, binding, evidence, cancelled, clock, *, free_reply):
    """Resume with the original exact operands, never with rounded previews."""
    receipt = previous["receipt"]
    params = binding["params"]
    parts = receipt["sample"]["sources"]
    if free_reply:
        # Keep the bound choices for later steps, without interpreting text or executing a total.
        limits = []
        conditions, _ = _source_totals.decide(params, parts, evidence, limits, binding.get("key_check"))
        for key, decision in conditions.items():
            if decision["value"] == "ask":
                limits.append(f"待解释答复：{_source_totals.CONDITIONS[key][0]}")
        return {"conditions": conditions, "limits": limits}
    totals = [Fraction(value) for value in receipt["source_operands"]]
    return _finish_totals(app, context, params, previous["inputs"], now(), parts, totals, [], [],
                          evidence, cancelled, clock, binding["refs"], binding.get("key_check"))


def _finish_totals(app, context, params, parents, started, parts, totals, members, failures,
                   business_evidence, cancelled, clock, subtotal_refs=None, key_check=None):
    limits = []
    if len(parts) != len(params["sources"]) or failures:
        limits.append("所求来源缺失、重复或未形成可用小计")
    decisions, questions = _source_totals.decide(params, parts, business_evidence, limits, key_check)
    if subtotal_refs and (limits or questions):
        return {"conditions": decisions, "limits": limits, "message": "未形成总计，沿用各来源小计，不重复询问。"}
    method = _methods.get(SOURCE_TOTALS_ID)
    combined = None
    if not limits and not questions:
        combined, limits = method.run(parts, totals, params.get("rounding"))
    execution = _execution(context, "method", {"method": method.id, "args": params}, parents, started)
    if combined is not None:
        combined["conditions"] = decisions
        if key_check:
            combined["key_check"] = key_check
        result = _methods.MethodResult("grand_total", "各来源总计", f"{combined['period']}，{combined['currency']}",
                                       combined, combined)
        total, = _method_members(result, parents)
        total["parents"] = subtotal_refs or [result_ref(execution["execution_id"], part["name"]) for part in members]
        members.append(total)
    elif not questions:
        failures.append({"name": "所求总计", "message": "；".join(limits)})
    if cancelled and cancelled():
        return {"mode": "method", "method": method.id, "status": "failed", "results": []}
    # A decision request may follow an earlier subtotal-only call. Keep the
    # original local handles and exact operands when the entire scope matches.
    if questions and all("local_summary" in item for item in parents):
        return {"execution_id": parents[0]["local_execution"], "method": method.id, "mode": "method",
                **({"key_check": key_check} if key_check else {}),
                "reused": True, "results": [item["local_summary"] for item in parents],
                "_confirmation": {"questions": questions, "scope": _source_totals.scope_of(params, parts),
                                  "params": params}}
    reusable = bool(members and not combined and len(parts) == len(params["sources"])
                    and all(value is not None for value in totals) and not any(p["limits"] for p in parts))
    execution.update(status="partial" if members and failures else "failed" if failures else "completed", finished_at=now(),
                     receipt={**execution["receipt"], "method": method.id, "params": params, "runtime": "in-process",
                              "sample": {"sources": parts, "total": combined, "conditions": decisions,
                                         **({"key_check": key_check} if key_check else {}),
                                         "independence_evidence": business_evidence},
                              **({"source_operands": [str(value) for value in totals]} if reusable else {}),
                              **({"subtotal_refs": subtotal_refs} if subtotal_refs else {}),
                              "limits": limits, "failed_members": failures})
    packet = register_result(app.store, execution, members, clock=clock)
    if key_check:
        packet["key_check"] = key_check
    if limits and len(parents) == len(params["sources"]):
        issues = [f"{f['name']}：{f['message']}" for f in failures if f["name"] != "所求总计"]
        packet.update(conditions=decisions, limits=[*limits, *issues])
    if questions and len(packet.get("results", [])) == len(parts):
        packet["_confirmation"] = {"questions": questions, "scope": _source_totals.scope_of(params, parts),
                                   "params": params}
    elif reusable and len(packet.get("results", [])) == len(parts):
        packet["_subtotal_refs"] = [item["ref"] for item in packet["results"]]
    return packet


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


def _run_independent(app, context, method_id, bound, entries, failures, cancelled, clock, recompute):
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
            packet = _run_method(app, context, {"method": method, "args": {**params, "input": name}, "recompute": recompute},
                                 [item], {name: frame}, clock, cancelled=cancelled, subject=item["ref"])
            receipts.append({"name": name, "ref": item["ref"], "method": method,
                             "execution_id": packet["execution_id"], "status": packet["status"],
                             **({"reused": True} if packet.get("reused") else {}),
                             **({"reconciled": packet["reconciled"]} if packet.get("reconciled") else {})})
            if packet.get("error"):
                failures[name] = {"name": name, "ref": item["ref"], "message": packet["error"]["message"]}
            for result in packet["results"]:
                results.append({**result, "input_ref": item["ref"], "input": name})
                registered[result["ref"]] = packet["registered_at"]
        except KratosError as error:
            failures[name] = {"name": name, "ref": item["ref"], "message": str(error)}
        except Exception as error:
            failures[name] = {"name": name, "ref": item["ref"], "registration_unknown": True,
                              "message": f"登记状态未确认（{type(error).__name__}），不可直接重发"}
    return {"mode": "method", "method": method_id, "status": ("partial" if results else "failed") if failures else "completed",
            "results": results, "failed": list(failures.values()), "executions": receipts, "result_registered_at": registered,
            **({"execution_id": receipts[0]["execution_id"]} if receipts else {})}


def _method_members(result, bound: list[dict], *, formats=None) -> list[dict]:
    lineage = {"depends": _sources(bound), "parents": _consumed(bound)}
    summary = {"name": result.name, "kind": "summary", "data": encode({**result.stats,
               **({"effects": result.effects} if result.effects is not None else {})}), **lineage,
               "meta": {"title": result.title, "stats": result.stats, "scope": result.scope}}
    explanations = list(_explanations.calculations(result))
    if result.name == "grand_total" or (result.name.startswith("source_") and "formula" in result.stats):
        explanations.append({"label": result.title, "formula": result.stats["formula"], "unit": result.stats["currency"]})
    elif result.name == "resampled":
        explanations.append({"label": result.title, "formula": result.stats["formula"], "unit": result.stats["unit"],
                             "coverage": [result.stats["valid"], result.stats["input_rows"]]})
    for item in bound:
        if basis := item.get("unit_basis"):
            units = "、".join(f"{col}（{unit}）" for col, unit in basis["units"].items())
            explanations.append({"label": "本次用户明示原单位", "formula": f"{item['ref']} · {units}"})
    if explanations:
        summary["meta"]["calculations"] = explanations
    if result.tables:
        members = []
        for role, title, frame in result.tables:
            columns, rows = _worker.jsonable(frame)
            meta = {"columns": columns, "row_count": len(rows), "scope": result.scope,
                    "title": title, "role": role, "download": ["csv"]}
            members.append({"name": role, "kind": "table", "data": encode({**meta, "rows": rows}),
                            **lineage, "meta": {**meta, "preview": rows[:PREVIEW_ROWS]}})
        return [*members, summary]
    if result.table is None:
        return [summary]
    summary["name"] += "_effects"
    summary["meta"]["title"] += " · 执行记录"
    columns, rows = _worker.jsonable(result.table)
    rows = [[_types.preview_value(cell) for cell in row] for row in rows]
    meta = {"columns": columns, "row_count": len(rows), "scope": result.scope,
            "title": result.title, "download": formats or ["csv"]}
    if gaps := list(_explanations.row_gaps(result, columns, rows)):
        meta["table_facts"] = {"gaps": gaps}
    attrs = {key: result.table.attrs[key] for key in ("column_types", "column_units", "window", "row_basis", "date_only_rows")
             if key in result.table.attrs}
    if scales := {col: scale for col, scale in result.table.attrs.get("rate_scales", {}).items() if col in columns}:
        attrs["rate_scales"] = scales
    if exceptions := result.table.attrs.get("rate_exclusions"):
        attrs["rate_exclusions"] = exceptions
        if attrs.get("column_units"):
            attrs["column_units"] = {k: v for k, v in attrs["column_units"].items() if k not in exceptions}
        meta["scope"] += "。保留待确认尺度的原值：" + "、".join(
            f"{k}（{len(v)} 行）" for k, v in exceptions.items())
        if result.name == "converted":
            meta["scope"] += "。可直接用本表派生，未确认格按未知参与计算，保留各行。"
    if attrs.get("column_units"):
        meta["column_units"] = attrs["column_units"]
    if basis := result.table.attrs.get("metric_basis"):
        meta["metric_basis"] = basis
        summary["meta"]["metric_basis"] = basis
    if result.name == "converted":
        meta["conversion"] = {"input": bound[0]["ref"], "input_rows": result.stats["input_rows"],
                              "columns": [{k: report[k] for k in (
                                  "column", "target_type", "original_missing", "failed", "converted", "new_missing",
                                  "format", "format_choices") if k in report}
                                  for report in result.stats["columns"]]}
    if explanations:
        meta["calculations"] = explanations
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
                                    else (lambda: stop.is_set() or cancelled()), result_tables=bound_tables,
                                    launch_guard=app.python_launch)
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
    if result.get("selections"):
        receipt["selections"] = result["selections"]
    execution["status"] = "completed" if result["ok"] else "failed"
    if not result["ok"]:
        execution["error"] = result["error"]
    tables = {}
    declared_refs = {}
    checked = _independent.checked_outputs(code, bound, frames, result["members"]) if result["ok"] else {}
    # The independent checker accepts only a single original source. Other
    # scripts have no verified mapping from their outputs to those columns.
    source_units = _transform.units_for(frames[bound[0]["name"]], bound[0]) if checked else {}
    table_units = {ref: frames[name].attrs.get("column_units", {}) for name, ref in bound_tables.items()}
    values = {member["name"]: member for member in result["members"] if member["kind"] == "value"}
    depends, lineage = _sources(bound), _consumed(bound)
    results = [{"name": "stdout", "kind": "stdout", "data": encode({"text": result["stdout"]}),
                "depends": depends, "parents": lineage,
                "meta": {"note": "print 输出；单值不升级为已核事实", "truncated": result["stdout_truncated"]}}]
    for member in result["members"]:
        name, kind = member["name"], member["kind"]
        access = {"read_before_emit": [item["ref"] for item in bound if item["name"] in member.get("reads", ())],
                  "operation": "custom"}
        check = checked.get(name, {})
        if check:
            access["independent_check"] = check
        if kind == "table":
            tables[name] = result_ref(execution["execution_id"], name)
            units = {}
            if check.get("operation") == "identity" and source_units:
                table_units[tables[name]] = source_units
                units["column_units"] = source_units
                member = {**member, **units}
            results.append({"name": name, "kind": "table", "data": encode(member), "depends": depends,
                            "parents": lineage,
                            "meta": {**units, "execution_basis": access, "columns": member["columns"], "preview": member["rows"][:PREVIEW_ROWS],
                                     "row_count": member["row_count"], "scope": member["scope"],
                                     "title": member["title"], "download": member["download"]}})
        elif kind == "chart":
            data_ref = tables.get(member["table"]) or bound_tables[member["table"]]
            chart = member["chart"]
            if unit := table_units.get(data_ref, {}).get(chart["y"]):
                chart["unit"] = unit
            meta = {"title": member["title"], "data_ref": data_ref, "chart": chart}
            if member["unit"] and member["unit"] != unit:
                meta["unit_declared"] = member["unit"]
            results.append({"name": name, "kind": "chart", "data": encode(member), "depends": depends,
                            "parents": list(dict.fromkeys([*lineage, data_ref])),
                            "meta": meta})
        else:
            cited = [declared_refs[parent] for parent in member["parents"] if parent in declared_refs]
            meta = {key: member[key] for key in ("label", "value", "unit", "scope")}
            meta["execution_basis"] = access
            if member.get("value_type"):
                meta["value_type"] = member["value_type"]
            for key in ("numerator", "denominator"):
                if key in member:
                    meta[key] = {"ref": result_ref(execution["execution_id"], member[key]),
                                 "value": values[member[key]]["value"]}
                    cited.append(meta[key]["ref"])
            if "numerator" in meta:
                access["operation"] = "ratio"
                formula = f"{meta['numerator']['value']} / {meta['denominator']['value']} = {member['value']}"
                meta["calculations"] = [{"label": "登记值之比", "formula": formula}]
                meta["inline_facts"] = {"quotient": formula}
            meta["unit"] = source_units.get(check["column"], "") if check.get("operation") == "sum" else ""
            if member["unit"] and member["unit"] != meta["unit"]:
                meta["unit_declared"] = member["unit"]
            results.append({"name": name, "kind": "value", "data": encode(member), "depends": depends,
                            "parents": list(dict.fromkeys([*lineage, *cited])), "meta": meta})
        if kind in ("table", "value"):
            declared_refs[name] = result_ref(execution["execution_id"], name)
    # A chart selects real columns, even when x is not the leading column.
    # This describes the registered rows, never the author's upstream calculation.
    for table in results:
        if table["kind"] != "table":
            continue
        meta = table["meta"]
        ref = result_ref(execution["execution_id"], table["name"])
        axes = [r["meta"]["chart"] for r in results if r["kind"] == "chart" and r["meta"]["data_ref"] == ref]
        if axes and len({(c["x"], c.get("group")) for c in axes}) == 1:
            axis = axes[0]
            meta["selection"] = {"x": axis["x"], "group": axis.get("group"),
                                 "y": list(dict.fromkeys(c["y"] for c in axes))}
    packet = register_result(app.store, execution, results, artifacts={"code": code.encode("utf-8")}, clock=clock)
    if (execution["error"] or {}).get("type") in ("NameError", "ImportError"):
        packet["hint"] = _python.ENV_HINT  # 名称或导入用错时指回运行环境说明
    return packet


def _run_model(app, execution, frames, bound, clock, cancelled):
    from time import perf_counter
    import sklearn
    from threadpoolctl import threadpool_limits

    mm = _model_methods
    spec = execution["spec"]
    key, a = spec["method"], spec["args"]
    title, _, fields, _ = mm.SPECS[key]
    if extra := set(a)-fields.keys():
        raise Invalid(f"未支持的参数 {sorted(extra)}", ["args"])
    refs = {item["name"]: item["ref"] for item in bound}
    if key in mm._outlook.SPECS or key in (mm.TRAIN, mm.APPLY, mm.KMEANS, mm.RFM, mm.WARD, mm.DBSCAN, mm.PCA):
        adopted = next(item for item in bound if item["name"] == a["input"])
        description = (adopted.get("description") or {}).get("columns", {})
        units = {k:v["unit"] for k,v in description.items() if v.get("unit")}
        units.update(frames[a["input"]].attrs.get("column_units", {}))
        units.update(adopted.get("unit_basis", {}).get("units", {}))
        if units:
            if any(k in units and units[k] != v for k,v in a.get("units",{}).items()):
                raise Invalid("声明单位与已确认单位冲突", ["args","units"])
            a = dict(a,units={**units,**a.get("units",{})})
            spec["args"] = a
    # Reuse only completed, proven, same-attempt solves. An explicit
    # recomputation, a new signal, or an unavailable artifact must not hit.
    solve_key = None
    if key == "plan.recourse@1":
        solve_key = _attempt_key(execution)
        if not execution["receipt"].get("recompute") and not (cancelled and cancelled()):
            previous = reuse_preparation(app.store, {**execution, "receipt": {"preparation_key": solve_key}}, clock)
            if previous is not None:
                return previous
    audit = dict(fits=0, sklearn=sklearn.__version__, method=key, params=a)
    start = perf_counter()
    execution["receipt"].update(method=key, modeling=audit)
    try:
        prior = None
        reports = []
        if key == mm.EXPLAIN and a.get("metrics") is True:
            if set(a) != {"input", "metrics"}:
                raise Invalid("指标对照只给 input 和 metrics=true，局部解释请另用原参数", ["args"])
            prior = {}
            for item in bound:
                ref = item.get("result_id", "")
                if not ref.endswith(":predictions"):
                    raise Invalid("指标表需原留出 predictions 引用", ["inputs", item["name"]])
                report = read_ref(app.store, execution["session_id"], ref.rsplit(":", 1)[0]+":model_report", load=False)
                if report["status"] != "available":
                    raise Invalid("原模型报告已不可用", ["inputs", item["name"]])
                stats = report["meta"]["stats"]
                if stats.get("version") != report["execution_id"] or "holdout" not in stats:
                    raise Invalid("请选择训练版本的留出预测表", ["inputs", item["name"]])
                reports.append(report["ref"])
                prior[item["name"]] = stats
            audit["versions"] = [s["version"] for s in prior.values()]
        elif key in (mm.APPLY, mm.EXPLAIN, mm.SHAP, mm.PERM, mm.RESPONSE, mm.MOVE, "plan.condition@1"):
            names = [a["model"]] if key == mm.APPLY else [a["input"]]
            if key == mm.MOVE:
                names.append(a["after"])
            states = [mm.unpack(read_model(app.store, execution["session_id"], refs[n])) for n in names]
            prior = states if key == mm.MOVE else states[0]
            audit["versions"] = [s["version"] for s in states]
        frames = {n: _types.rate_view(f) if f.attrs.get("rate_exclusions") else f for n, f in frames.items()}
        with threadpool_limits(limits=1):
            state, stats, tables = mm.compute(key, frames, a, prior, audit, cancelled)
        version = execution["execution_id"]
        if state is not None:
            state.setdefault("version", version)
            state.setdefault("training_source", refs[a["input"]])
            state.update(output=version, source=refs[a["input"]])
            stats.update(version=state["version"], source=state["source"], training_source=state["training_source"])
        if (solve_key and stats.get("perfect_information") is not None
                and all(stats[name]["proven"] for name in ("recourse", "no_recourse", "fixed_first") if name in stats)):
            execution["receipt"]["preparation_key"] = solve_key
        stats.update(fits=audit["fits"])
        charts = stats.pop("_charts", [])
        stats = mm.clean(stats)
        scope = " · ".join(str(v) for v in (title, stats.get("target"), stats.get("version", version))
                           if v is not None and v != "")
        result = _methods.MethodResult("model_report", title, scope, stats, {},
            tables=tuple((name, title+" · "+name, mm.display(frame)) for name,frame in tables.items() if len(frame)))
        members = _method_members(result, bound)
        for member in members:
            if reports:
                member["parents"] = [*member["parents"], *reports]
            if member["kind"] == "table":
                meta = member["meta"]
                on_demand = member["name"] in ("folds", "transformation", "stability")
                if key in mm._outlook.SPECS:
                    on_demand = member["name"] in (
                        "runs", "iterations", "training", "included", "draws", "shocks", "solves",
                    )
                # Short series and small decision tables fit the existing
                # page. Never turn the first two rows into a partial policy.
                preview = meta["preview"]
                if on_demand:
                    preview = []
                elif meta["row_count"] > PREVIEW_ROWS:
                    preview = preview[:2]
                meta.update(statistical=True, preview=preview)
        for role, label, axes in charts:
            parent = result_ref(version, role)
            definition = dict(title=label, scope=scope, data_ref=parent, chart=axes)
            members.append(dict(name=role+"_chart", kind="chart", data=encode(definition),
                                depends=_sources(bound), parents=[parent], meta=definition))
        data = mm.pack(state) if state is not None else None
    except KratosError:
        raise
    except Exception as error:
        audit.update(seconds=perf_counter()-start)
        execution.update(status="failed", finished_at=now(),
                         error={"type": type(error).__name__, "message": str(error)[:400]})
        return register_result(app.store, execution, [], clock=clock)
    audit.update(seconds=perf_counter()-start)
    execution["receipt"].update(params=a, limits=stats.get("limits", []), sample={"rows":len(frames[a["input"]])})
    execution.update(status="completed", finished_at=now())
    return register_result(app.store, execution, members, clock=clock, model_data=data)
