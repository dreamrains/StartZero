"""本地 Python 子进程入口。读取工作目录里的任务，在受限命名空间执行一次，写出结构化结果。

本脚本自成一体，由宿主以隔离模式启动；只接受任务文件，不从环境或网络取任何东西。
"""

import io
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
CHART_KINDS = ("line", "bar", "scatter", "pie")
DOWNLOADS = ("csv",)
SAFE_MODULES = {"pandas": pd, "numpy": np, "datetime": datetime, "math": math, "statistics": statistics,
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


def _numeric_column(rows: list[list], index: int) -> bool:
    cells = [row[index] for row in rows if row[index] is not None]
    return bool(cells) and all(type(cell) in (int, float) for cell in cells)


class Task:
    """一次执行的任务与已声明产物。"""

    def __init__(self, workdir: Path):
        task = json.loads((workdir / "task.json").read_text("utf-8"))
        self.code = task["code"]
        self.frames = {name: pd.read_pickle(workdir / path) for name, path in task["inputs"].items()}
        self.members: list[dict] = []
        self.failed: list[dict] = []
        self.reads: list[str] = []

    def data(self, name):
        if name not in self.frames:
            raise MemberError(f"未绑定的输入：{name!r}；可用：{', '.join(sorted(self.frames)) or '无'}")
        if name not in self.reads:
            self.reads.append(name)
        return self.frames[name].copy(deep=True)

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
        if not isinstance(name, str) or not MEMBER_NAME.match(name):
            raise MemberError(f"结果名须为字母开头的标识符（最长 64 字符），收到 {name!r}")
        if any(member["name"] == name for member in self.members):
            raise MemberError(f"结果名重复：{name}")
        member = {"name": name, "kind": kind}
        self.members.append(member)
        return member

    def emit_table(self, name, frame, download=DOWNLOADS, title="", scope=""):
        member = self._claim(name, "table")
        if not isinstance(frame, pd.DataFrame):
            raise MemberError("emit_table 需要 DataFrame")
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
        member.update(columns=columns, rows=rows, row_count=len(rows), download=list(download),
                      title=str(title or name), scope=str(scope or ""))
        if len(json.dumps(member, ensure_ascii=False, default=str).encode("utf-8")) > MAX_MEMBER_BYTES:
            raise MemberError("表原件超过 8MB，请先聚合或筛选")

    def emit_chart(self, name, table, kind, x, y, title="", group=None):
        member = self._claim(name, "chart")
        source = self._table(table)
        if kind not in CHART_KINDS:
            raise MemberError(f"图种只支持 {CHART_KINDS}")
        needed = [x, y] + ([group] if group else [])
        missing = [axis for axis in needed if axis not in source["columns"]]
        if missing:
            raise MemberError(f"列不在表 {table} 中：{', '.join(map(str, missing))}")
        if not _numeric_column(source["rows"], source["columns"].index(y)):
            raise MemberError(f"图的 y 轴 {y!r} 须为数值列（缺失以外的单元格都是数值）")
        member.update(table=table, title=str(title or name),
                      chart={"kind": kind, "x": x, "y": y, **({"group": group} if group else {})})

    def emit_value(self, name, value, unit="", label="", scope="", parents=(), denominator=None):
        member = self._claim(name, "value")
        if denominator is not None:  # 比例的必要分母：须是此前已登记的非零值，缺失或为零时该比例未知
            try:
                base = self._value(denominator)
            except MemberError as error:
                raise MemberError(f"分母不可用（{error}），比例未知") from None
            if base["value"] == 0:
                raise MemberError(f"分母 {denominator!r} 为 0，比例未知，未登记")
            member["denominator"] = denominator
        if type(value) not in (int, float) or not math.isfinite(value):
            raise MemberError("emit_value 只接受有限的 int 或 float（布尔、缺失、文本不算数值）；"
                              "结果为 inf 或 nan 时该值未知，未登记")
        parents = list(parents)
        for parent in parents:
            if parent not in self.frames and not self._declared(parent, "table", "value"):
                raise MemberError(f"父依据 {parent!r} 须是本次已声明的表、此前已登记的值或已绑定的输入")
        member.update(value=value, unit=str(unit or ""), label=str(label or name), scope=str(scope or ""),
                      parents=parents)


def _guarded(task, emit):
    """产物声明失败只撤回本次声明并记下原因，代码继续执行；此前已声明的同名或异名结果不受影响。"""

    def wrapper(*args, **kwargs):
        before = len(task.members)
        try:
            return emit(*args, **kwargs)
        except MemberError as error:
            del task.members[before:]
            name = args[0] if args else kwargs.get("name")
            task.failed.append({"name": name, "message": str(error)})
            return None
    return wrapper


def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    top = str(name or "").split(".", 1)[0]
    if level or name != top or top not in SAFE_MODULES:
        raise ImportError(f"受限环境不允许导入 {name!r}；可用：{', '.join(sorted(SAFE_MODULES))}")
    return SAFE_MODULES[top]


SAFE_BUILTINS = {"__import__": _safe_import, "abs": abs, "all": all, "any": any, "bool": bool, "dict": dict,
                 "enumerate": enumerate, "filter": filter, "float": float, "format": format, "int": int,
                 "isinstance": isinstance, "len": len, "list": list, "map": map, "max": max, "min": min,
                 "print": print, "range": range, "repr": repr, "round": round, "set": set, "sorted": sorted,
                 "str": str, "sum": sum, "tuple": tuple, "type": type, "zip": zip, "True": True, "False": False,
                 "None": None}

READY = {"pd": pd, "np": np, "datetime": datetime, "date": date, "time": time, "timedelta": timedelta,
         "timezone": timezone, "math": math, "statistics": statistics, "Decimal": Decimal, "Fraction": Fraction,
         "json": json}


def run(task: Task) -> dict:
    """执行一次。代码抛错时保留此前已独立完成的结果；stdout 全量捕获后按上限截断。"""
    stdout = io.StringIO()
    outcome = {"ok": True, "error": None}
    namespace = {"__builtins__": SAFE_BUILTINS, "__name__": "__sandbox__", **READY, "data": task.data,
                 "emit_table": _guarded(task, task.emit_table), "emit_chart": _guarded(task, task.emit_chart),
                 "emit_value": _guarded(task, task.emit_value)}
    try:
        with redirect_stdout(stdout):
            exec(compile(task.code, "<sandbox>", "exec"), namespace)
    except BaseException as error:
        outcome.update(ok=False, error={"type": type(error).__name__, "message": str(error)[:500],
                                        "traceback": traceback.format_exc(limit=3)[-1500:]})
    text = stdout.getvalue()
    return {**outcome, "stdout": text[:MAX_STDOUT], "stdout_truncated": len(text) > MAX_STDOUT,
            "members": task.members, "failed": task.failed, "reads": task.reads,
            "versions": {"python": sys.version.split()[0], "pandas": pd.__version__, "numpy": np.__version__}}


if __name__ == "__main__":
    result = run(Task(Path(sys.argv[1])))
    Path(sys.argv[1], "result.json").write_text(json.dumps(result, ensure_ascii=False, default=str), encoding="utf-8")
    sys.exit(0 if result["ok"] else 1)
