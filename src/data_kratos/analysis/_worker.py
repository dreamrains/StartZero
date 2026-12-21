"""本地 Python 子进程入口。读取工作目录里的任务，在受限命名空间执行一次，写出结构化结果。

本脚本自成一体，由宿主以隔离模式启动；只接受任务文件，不从环境或网络取任何东西。
"""

import io
import inspect
import json
import math
import re
import statistics
import sys
import traceback
from contextlib import redirect_stdout
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import numpy as np
import pandas as pd

MEMBER_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
MAX_CELLS = 200_000
MAX_MEMBER_BYTES = 8_000_000
MAX_STDOUT = 64_000
CHART_KINDS = ("line", "bar", "histogram", "scatter", "pie")
DOWNLOADS = ("csv", "xlsx", "json")
SAFE_MODULES = {"pandas": pd, "numpy": np, "datetime": __import__("datetime"), "math": math, "statistics": statistics,
                "decimal": __import__("decimal"), "fractions": __import__("fractions"),
                "calendar": __import__("calendar"), "json": json}


class MemberError(Exception):
    """产物声明不合法；只影响该成员，已声明的其他结果保留。"""


def _cell(value):
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if hasattr(value, "item"):
        return value.item()
    if isinstance(value, (list, dict)):
        return json.loads(json.dumps(value, ensure_ascii=False, default=str))
    if isinstance(value, (bool, int, float, str)) or value is None:
        return value
    return str(value)


def jsonable(frame: pd.DataFrame) -> tuple[list[str], list[list]]:
    columns = [str(name) for name in frame.columns]
    values = frame.astype(object).where(frame.notna(), None)
    return columns, [[_cell(value) for value in row] for row in values.itertuples(index=False, name=None)]


def datetime_columns(frame):
    found = {}
    for name, values in frame.items():
        kind = pd.api.types.infer_dtype(values, skipna=True)
        if kind in ("datetime64", "datetime", "date"):
            found[str(name)] = "date" if kind == "date" else "datetime"
    return found


def _numeric_column(rows: list[list], index: int) -> bool:
    cells = [row[index] for row in rows if row[index] is not None]
    return bool(cells) and all(type(cell) in (int, float) for cell in cells)


class _InputFrame(pd.DataFrame):
    """Record direct Boolean selections at the call site, never infer a column's formula.

    Derived frames that no longer carry this metadata simply have no observation.
    """
    _metadata = ["_selections"]

    @property
    def _constructor(self):
        return _InputFrame

    def __getitem__(self, key):
        selected = super().__getitem__(key)
        observations = getattr(self, "_selections", None)
        if (observations is not None and isinstance(key, pd.Series) and pd.api.types.is_bool_dtype(key)
                and isinstance(selected, pd.DataFrame)):
            caller = sys._getframe(1)
            if caller.f_code.co_filename == "<sandbox>":
                observation = (caller.f_lineno, len(self), len(selected))
                if observation not in observations and len(observations) < 32:
                    observations.append(observation)
        return selected


class Task:
    """一次执行的任务与已声明产物。"""

    def __init__(self, workdir: Path):
        task = json.loads((workdir / "task.json").read_text("utf-8"))
        self.code = task["code"]
        self.frames = {name: pd.read_pickle(workdir / path) for name, path in task["inputs"].items()}
        # Keep text blanks as null even for row-oriented code. Pandas 3's default
        # str dtype otherwise yields a float NaN for a missing string in to_dict.
        for frame in self.frames.values():
            for name, series in frame.items():
                if isinstance(series.dtype, pd.StringDtype) and series.hasnans:
                    frame[name] = series.astype(object).where(series.notna(), None)
        self.result_tables = set(task.get("result_tables", []))
        self.members: list[dict] = []
        self.failed: list[dict] = []
        self.reads: list[str] = []
        self.selections = []

    def data(self, name):
        if name not in self.frames:
            raise MemberError(f"未绑定的输入：{name!r}；可用：{', '.join(sorted(self.frames)) or '无'}")
        if name not in self.reads:
            self.reads.append(name)
        frame = self.frames[name].copy(deep=True)
        result = _InputFrame(frame)
        result.attrs = frame.attrs
        result._selections = self.selections
        return result

    def _table(self, name):
        for member in self.members:
            if member["name"] == name and member["kind"] == "table":
                return member
        raise MemberError(f"须引用本次已声明的表，收到 {name!r}；可用：{self._names('table') or '无'}")

    def _value(self, name):
        for member in self.members:
            if member["name"] == name and member["kind"] == "value":
                return member
        raise MemberError(f"须引用本次已登记的值，收到 {name!r}；可用：{self._names('value') or '无'}")

    def _declared(self, name, *kinds) -> bool:
        return any(member["name"] == name and member["kind"] in kinds for member in self.members)

    def _names(self, *kinds):
        return ", ".join(member["name"] for member in self.members if member["kind"] in kinds)

    def _claim(self, name, kind):
        if not (isinstance(name, str) and name.strip() and len(name) <= 64 and name.isprintable()):
            raise MemberError(f"结果名须为非空可打印文本（最长 64 字符），收到 {name!r}")
        if name == "stdout" or any(member["name"] == name for member in self.members):
            raise MemberError(f"结果名重复：{name}")
        # Check at emission, before later reads can make an earlier constant look sourced.
        # Charts resolve their registered data table separately in emit_chart.
        if kind in ("value", "table") and self.frames and not self.reads:
            raise MemberError("产出前未读取绑定输入，未登记。已有汇总用结果表引用接续计算，"
                              "同表列运算用 derive.columns@1。确有方法缺口时从 data('输入别名') 取值计算。")
        member = {"name": name, "kind": kind}
        self.members.append(member)
        return member

    def registered_members(self):
        # Preserve declaration-time resolution, including charts bound to an earlier execution.
        reserved = set(self.frames) | {m["name"] for m in self.members}
        aliases, table_aliases, result = {}, {}, []
        next_id = 1
        for member in self.members:
            name = member["name"]
            registered = name
            if not MEMBER_NAME.fullmatch(name):
                while f"member_{next_id}" in reserved:
                    next_id += 1
                registered = f"member_{next_id}"
                reserved.add(registered)
            entry = {**member, "name": registered}
            if member["kind"] == "chart":
                entry["table"] = table_aliases.get(member["table"], member["table"])
            elif member["kind"] == "value":
                entry["parents"] = [aliases.get(p, p) for p in member["parents"]]
                for operand in ("numerator", "denominator"):
                    if operand in member:
                        entry[operand] = aliases[member[operand]]
            if member["kind"] == "table":
                table_aliases[name] = registered
            result.append(entry)
            if member["kind"] in ("table", "value"):
                aliases[name] = registered
        return result

    def emit_table(self, name, frame, download="csv", title="", scope="", *, parents=()):
        # Legacy calls sometimes repeat bound aliases. Never accept a declaration
        # as evidence of a read, or allow it to narrow actual access dependencies.
        if not isinstance(parents, (list, tuple)) or any(not isinstance(p, str) or p not in self.frames for p in parents):
            raise MemberError("表的输入由宿主记录，不接受未绑定的父输入")
        member = self._claim(name, "table")
        if isinstance(frame, dict) and frame:
            if not all(isinstance(k, str) and k and isinstance(v, (list, tuple)) for k, v in frame.items()):
                raise MemberError("列式表须提供列名和等长的列表或元组")
            sizes = {len(v) for v in frame.values()}
            if len(sizes) != 1:
                raise MemberError("各列行数不一致，不能自动补齐")
            if len(frame) * sizes.pop() > MAX_CELLS:
                raise MemberError(f"表超过 {MAX_CELLS} 个单元格，请先聚合或筛选")
            frame = pd.DataFrame(frame, dtype=object)
        elif isinstance(frame, list) and frame and isinstance(frame[0], dict):
            keys = frame[0].keys()
            if (not keys or not all(isinstance(k, str) for k in keys)
                    or any(not isinstance(row, dict) or row.keys() != keys for row in frame)):
                raise MemberError("记录须有相同的非空字段集合，不能自动补列")
            if len(keys) * len(frame) > MAX_CELLS:
                raise MemberError(f"表超过 {MAX_CELLS} 个单元格，请先聚合或筛选")
            frame = pd.DataFrame(frame, dtype=object)
        if not isinstance(frame, pd.DataFrame):
            raise MemberError("emit_table 需要 DataFrame、等长的字典列或列一致的字典行列表")
        if frame.shape[0] * frame.shape[1] > MAX_CELLS:
            raise MemberError(f"表超过 {MAX_CELLS} 个单元格，请先聚合或筛选")
        download = [download] if isinstance(download, str) else list(download)
        if any(item not in DOWNLOADS for item in download):
            raise MemberError(f"download 只支持 {DOWNLOADS}")
        columns, rows = jsonable(frame)
        unbounded = sorted({column for row in rows for cell, column in zip(row, columns)
                            if type(cell) is float and not math.isfinite(cell)})
        if unbounded:  # 非有限值不是可核的观测：该表不登记，同次其他产物不受影响
            raise MemberError(f"表含非有限数值（inf 或 nan），列：{', '.join(unbounded)}；请先处理为缺失或筛选后再登记")
        temporal = datetime_columns(frame)
        member["reads"] = list(self.reads)
        member.update(columns=columns, rows=rows, row_count=len(rows), download=list(dict.fromkeys(download)),
                      title=str(title or name), scope=str(scope or ""))
        if temporal:
            member["column_types"] = temporal
        if len(json.dumps(member, ensure_ascii=False, default=str).encode("utf-8")) > MAX_MEMBER_BYTES:
            raise MemberError("表原件超过 8MB，请先聚合或筛选")

    def emit_chart(self, name, table, kind, x, y, title="", group=None, bin_end=None, unit=""):
        member = self._claim(name, "chart")
        if isinstance(table, str) and table in self.result_tables and not self._declared(table, "table"):
            columns, rows = jsonable(self.frames[table])
            source = {"columns": columns, "rows": rows}
        else:
            source = self._table(table)
        if kind not in CHART_KINDS:
            raise MemberError(f"图种只支持 {CHART_KINDS}")
        if kind == "histogram":
            if group is not None or bin_end is None or len({str(x), str(y), str(bin_end)}) != 3:
                raise MemberError("直方图须声明不同的桶下界 x、桶上界 bin_end 和频数 y")
        elif bin_end is not None:
            raise MemberError("bin_end 只用于分布直方图")
        needed = [x, y] + ([group] if group is not None else []) + ([bin_end] if bin_end is not None else [])
        missing = [axis for axis in needed if axis not in source["columns"]]
        if missing:
            raise MemberError(f"列不在表 {table} 中：{', '.join(map(str, missing))}")
        if any(isinstance(row[source["columns"].index(x)], (dict, list)) for row in source["rows"]):
            raise MemberError("图的 x 轴须为标量列")
        if not _numeric_column(source["rows"], source["columns"].index(y)):
            raise MemberError(f"图的 y 轴 {y!r} 须为数值列（缺失以外的单元格都是数值）")
        if kind == "pie" and any(row[source["columns"].index(y)] is None for row in source["rows"]):
            raise MemberError("有未知组时不能登记完整饼图")
        if group is not None and any(isinstance(row[source["columns"].index(group)], (dict, list))
                                     for row in source["rows"]):
            raise MemberError("分组列须为标量")
        if kind == "histogram":
            start, end, count = [source["columns"].index(axis) for axis in (x, bin_end, y)]
            previous = None
            for row in source["rows"]:
                lo, hi, n = row[start], row[end], row[count]
                if (not all(type(value) in (int, float) and math.isfinite(value) for value in (lo, hi, n))
                        or lo >= hi or n < 0 or int(n) != n or (previous is not None and lo != previous)):
                    raise MemberError("直方图的登记桶须连续递增，频数须为非负整数")
                previous = hi
        member.update(table=table, title=str(title or name), unit=str(unit or ""),
                      chart={"kind": kind, "x": x, "y": y, **({"group": group} if group is not None else {}),
                             **({"bin_end": bin_end} if bin_end is not None else {})})

    def _denominator(self, name):
        try:
            base = self._value(name)
        except MemberError as error:
            raise MemberError(f"分母不可用（{error}），比例未知") from None
        if base.get("value_type"):
            raise MemberError("日期不能用作分母")
        if base["value"] == 0:
            raise MemberError(f"分母 {name!r} 为 0，比例未知，未登记")
        return base["value"]

    def emit_ratio(self, name, numerator, denominator, label="", scope=""):
        top = self._value(numerator)
        if top.get("value_type"):
            raise MemberError("日期不能用作分子")
        bottom = self._denominator(denominator)
        try:
            value = float(Fraction(str(top["value"])) / Fraction(str(bottom)))
        except OverflowError:
            raise MemberError("比率超出有限数值范围") from None
        self.emit_value(name, value, label=label, scope=scope, parents=[numerator, denominator])
        self.members[-1].update(numerator=numerator, denominator=denominator)

    def emit_value(self, name, value, unit="", label="", scope="", parents=(), denominator=None, *, title=""):
        if title and label and title != label:
            raise MemberError("同一数值的 label 和 title 不一致，请选择一个显示名称")
        if denominator is not None:
            self._denominator(denominator)
        if isinstance(value, (np.integer, np.floating)):
            value = value.item()
        temporal = None
        if isinstance(value, date):
            value = value.isoformat()
        if isinstance(value, str) and len(value) >= 10 and value[4:5] == value[7:8] == "-":
            try:
                if len(value) == 10:
                    value, temporal = date.fromisoformat(value).isoformat(), "date"
                elif value[10] in " T":
                    value, temporal = datetime.fromisoformat(value).isoformat(), "datetime"
            except ValueError:
                pass
        if temporal and (unit or denominator is not None):
            raise MemberError("日期不接受数值单位或分母")
        if not temporal and (type(value) not in (int, float) or not math.isfinite(value)):
            raise MemberError("emit_value 接受 ISO 日期、时点或有限数值；"
                              "结果为 inf 或 nan 时该值未知，未登记")
        parents = list(parents)
        for parent in parents:
            if parent not in self.frames and not self._declared(parent, "table", "value"):
                raise MemberError(f"父依据 {parent!r} 须是本次已声明的表、此前已登记的值或已绑定的输入")
        member = self._claim(name, "value")
        if temporal:
            member["value_type"] = temporal
        member["reads"] = list(self.reads)
        member.update(value=value, unit=str(unit or ""), label=str(label or title or name), scope=str(scope or ""),
                      parents=parents)
        if denominator is not None:
            member["denominator"] = denominator


def _guarded(task, emit):
    """产物声明失败只撤回本次声明并记下原因，代码继续执行；此前已声明的同名或异名结果不受影响。"""

    signature = inspect.signature(emit)

    def wrapper(*args, **kwargs):
        before = len(task.members)
        try:
            try:
                signature.bind(*args, **kwargs)
            except TypeError as error:
                raise MemberError(f"{emit.__name__}{signature}: {error}") from None
            return emit(*args, **kwargs)
        except MemberError as error:
            del task.members[before:]
            name = args[0] if args else kwargs.get("name")
            chart = emit.__name__ == "emit_chart"
            if chart and not isinstance(name, str):
                name = repr(name)[:64]
            task.failed.append({"name": name, "message": str(error),
                                **({"kind": "chart"} if chart else {})})
            return None
    return wrapper


def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    # CPython datetime.strptime lazily imports its parser through the caller's builtins.
    if name == "_strptime" and not level and fromlist == []:
        return __import__("_strptime")
    top = str(name or "").split(".", 1)[0]
    if level or name != top or top not in SAFE_MODULES:
        raise ImportError(f"受限环境不允许导入 {name!r}；可用：{', '.join(sorted(SAFE_MODULES))}")
    return SAFE_MODULES[top]


SAFE_BUILTINS = {"ValueError": ValueError, "TypeError": TypeError, "OverflowError": OverflowError,
                 "KeyError": KeyError, "ZeroDivisionError": ZeroDivisionError, "hasattr": hasattr,
                 "__import__": _safe_import, "abs": abs, "all": all, "any": any, "bool": bool, "dict": dict,
                 "enumerate": enumerate, "filter": filter, "float": float, "format": format, "int": int,
                 "isinstance": isinstance, "len": len, "list": list, "map": map, "max": max, "min": min,
                 "print": print, "range": range, "repr": repr, "round": round, "set": set, "sorted": sorted,
                 "str": str, "sum": sum, "tuple": tuple, "type": type, "zip": zip, "True": True, "False": False,
                 "None": None}

READY = {"pd": pd, "np": np, "datetime": datetime, "date": date, "time": time, "timedelta": timedelta,
         "timezone": timezone, "math": math, "statistics": statistics, "Decimal": Decimal, "Fraction": Fraction,
         "json": json}

class _InputNamespace(dict):
    """Resolve only explicitly bound input identifiers, recording the same read as data(name)."""

    def __init__(self, task, initial):
        super().__init__(initial)
        self.task = task

    def __missing__(self, name):
        if name.startswith("_") or name in SAFE_BUILTINS or name not in self.task.frames:
            raise KeyError(name)
        frame = self.task.data(name)
        self[name] = frame
        return frame


def run(task: Task) -> dict:
    """执行一次。代码抛错时保留此前已独立完成的结果；stdout 全量捕获后按上限截断。"""
    stdout = io.StringIO()
    outcome = {"ok": True, "error": None}
    namespace = _InputNamespace(task, {"__builtins__": SAFE_BUILTINS, "__name__": "__sandbox__", **READY, "data": task.data,
                 "emit_table": _guarded(task, task.emit_table), "emit_chart": _guarded(task, task.emit_chart),
                 "emit_value": _guarded(task, task.emit_value), "emit_ratio": _guarded(task, task.emit_ratio)})
    try:
        with redirect_stdout(stdout):
            exec(compile(task.code, "<sandbox>", "exec"), namespace)
    except BaseException as error:
        outcome.update(ok=False, error={"type": type(error).__name__, "message": str(error)[:500],
                                        "traceback": traceback.format_exc(limit=3)[-1500:]})
    text = stdout.getvalue()
    return {**outcome, "stdout": text[:MAX_STDOUT], "stdout_truncated": len(text) > MAX_STDOUT,
            "members": task.registered_members(), "failed": task.failed, "reads": task.reads,
            "selections": [{"line": line, "before": before, "selected": n} for line, before, n in task.selections],
            "versions": {"python": sys.version.split()[0], "pandas": pd.__version__, "numpy": np.__version__}}


if __name__ == "__main__":
    # NumPy 首次调用各数组归约时会延迟加载实现。用公开操作完成初始化，不扩大任务的导入范围。
    sample = np.array([1.0])
    for reduce in (sample.mean, sample.std, sample.var, sample.sum, sample.prod,
                   sample.min, sample.max, sample.any, sample.all):
        reduce()
    result = run(Task(Path(sys.argv[1])))
    Path(sys.argv[1], "result.json").write_text(json.dumps(result, ensure_ascii=False, default=str), encoding="utf-8")
    sys.exit(0 if result["ok"] else 1)
