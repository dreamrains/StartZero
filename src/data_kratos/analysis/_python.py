"""Windows 本地 Python 执行器：每次新建子进程、受限命名空间、独立临时目录与最小启动环境。

宿主在启动前校验参数，掌管时限、进程收口与结果校验；只有已验证的结构化结果才交给证据登记。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from time import monotonic

from data_kratos.contracts.codec import encode
from data_kratos.contracts.errors import Invalid

WORKER = Path(__file__).resolve().parent / "_worker.py"
TIMEOUT_DEFAULT, TIMEOUT_MIN, TIMEOUT_MAX = 30, 1, 30
POLL_SECONDS = 0.05
POLL_CANCEL_SECONDS = 0.1
STDOUT_REF = "stdout"

_ACTIVE: dict[str, threading.Event] = {}
_ACTIVE_GUARD = threading.Lock()


def register(execution_id: str) -> threading.Event:
    with _ACTIVE_GUARD:
        _ACTIVE[execution_id] = threading.Event()
        return _ACTIVE[execution_id]


def unregister(execution_id: str) -> None:
    with _ACTIVE_GUARD:
        _ACTIVE.pop(execution_id, None)


def available() -> bool:
    try:
        import pandas  # noqa: F401
        import numpy  # noqa: F401
    except ImportError:
        return False
    return WORKER.exists() and bool(sys.executable)


CONTRACT_ID = "python@1"
TITLE = "本地 Python 自由计算"
HINT = "仅补标准方法组合的缺口；分组、计数、求和与合计比用 aggregate.groups@1"
NOT_APPLICABLE = ("这是运行环境说明，不是可执行方法：调用时用 mode=\"python\" 且不填 method。"
                  "单列数值分布已有 describe.numeric@1。")
ALIASES = ("自定义", "自由计算", "分组", "计数", "按天", "每日", "逐日", "逐月", "折线图", "柱状图", "柱图", "直方图", "散点图",
           "饼图", "图表", "差值", "相差", "派生", "python")
ENV_HINT = f"运行环境与可用名称见 inspect(kind=\"method\", ref=\"{CONTRACT_ID}\")；输入只经 data('<输入别名>') 取得"
EXAMPLE = {
    "mode": "python", "inputs": [{"name": "daily", "ref": "result:exec_example:grouped"}],
    "code": "# 输入为已登记的每日合计表，仅补洛伦兹曲线与基尼系数。\n"
            "x = sorted(data('daily')['amount'].tolist())\n"
            "if not x or not all(math.isfinite(v) and v >= 0 for v in x) or not sum(x):\n"
            "    raise ValueError('需要完整的非负金额且合计大于零')\n"
            "n = len(x)\n"
            "y = [0.0] + (np.cumsum(x, dtype=float) / sum(x)).tolist()\n"
            "emit_table('curve', {'day_fraction': [i/n for i in range(n+1)], 'share': y}, scope='每日合计升序')\n"
            "emit_chart('lorenz', table='curve', kind='line', x='day_fraction', y='share')\n"
            "emit_value('gini', 1 - (2*sum(y[1:-1])+1)/n, label='每日金额基尼系数', parents=['curve'])"}


def hint() -> dict:
    return {"id": CONTRACT_ID, "title": TITLE, "hint": HINT}


def matched(text: str) -> list[str]:
    return [f"同义名「{alias}」" for alias in ALIASES
            if alias.lower() in text or (len(text) >= 2 and text in alias.lower())]


def contract() -> dict:
    """默认入口的运行环境说明。名称、导入与限制都取自执行器本体的定义，不另维护一份。"""
    from data_kratos.analysis import _worker

    builtins = sorted(name for name in _worker.SAFE_BUILTINS if not name.startswith("__"))
    return {
        "id": CONTRACT_ID, "title": TITLE, "hint": HINT,
        "applicable": "标准方法未覆盖的多步计算与制图，可绑定已登记的结果表继续。",
        "not_applicable": NOT_APPLICABLE,
        "environment": {
            "data": "data('<输入别名>') 返回该输入的 pandas DataFrame；只能取本次 run_analysis.inputs 里绑定的别名。绑定输入后，读取前提交的表和值不登记。以登记表直接作图无需重复读表",
            "names": "已可直接使用：" + ", ".join(sorted(_worker.READY)),
            "imports": "允许 import：" + ", ".join(sorted(_worker.SAFE_MODULES)) + "；其他模块、文件与网络不可用",
            "builtins": "可用内置：" + ", ".join(builtins),
            "emit_table": "emit_table(name, frame, title='', scope='', download='csv') 登记 DataFrame、等长列字典或同列记录，表的输入自动记录，不填 parents",
            "emit_chart": "emit_chart(name, table, kind, x, y, title='', group=None, bin_end=None, unit='') "
                          "table 用本次声明的表名或已登记表结果的输入别名。kind 为 "
                          + " / ".join(_worker.CHART_KINDS) +
                          "。histogram 使用登记好的桶下界 x、上界 bin_end 和频数 y，末桶含右端点。"
                          "unit 写有依据的指标单位。",
            "emit_ratio": "emit_ratio(name, numerator, denominator, label='', scope='') 由程序取本次已登记的两个值名，"
                          "登记分子÷分母的小数及双方引用。例 emit_ratio('share','part','total')，分母为零时不登记。",
            "emit_value": "emit_value(name, value, unit='', label='', scope='', parents=(), denominator=None, *, title='') 登记一个"
                          "有限数值或 ISO 日期时点。value 是最终值。parents 只列本次先前的产物名，输入自动记录。"
                          "denominator 仅标注本次已登记的非零分母名，不执行除法。单位只写来源说明给出的，"
                          "来源没有给出时留空，宿主按未知登记",
            "limits": f"超时默认 {TIMEOUT_DEFAULT} 秒（可设 {TIMEOUT_MIN}—{TIMEOUT_MAX}）；表最多 {_worker.MAX_CELLS}"
                      " 个单元格，含 inf 或 nan 的表不登记；每个结果名只能声明一次，某项声明失败不影响同次其他产物",
            "citations": "按返回的 product_ref（如 p1）用 [[p1]] 引用，登记比率可直接用返回的 inline_facts 键。"},
        "example": EXAMPLE}


def check_timeout(value) -> int:
    """整数 1—30 秒，默认 30。布尔、浮点、字符串与越界值在启动子进程前拒绝。"""
    if value is None:
        return TIMEOUT_DEFAULT
    if type(value) is not int or not TIMEOUT_MIN <= value <= TIMEOUT_MAX:
        raise Invalid(f"timeout 须为 {TIMEOUT_MIN}—{TIMEOUT_MAX} 的整数秒（默认 {TIMEOUT_DEFAULT}），收到 {value!r}",
                      ["timeout"])
    return value


def check_code(value) -> str:
    if not isinstance(value, str) or not value.strip():
        raise Invalid("code 不能为空", ["code"])
    return value


def cancel(execution_id: str) -> dict:
    """向在途执行请求中止；未在运行时如实回报。"""
    with _ACTIVE_GUARD:
        event = _ACTIVE.get(execution_id)
    if event is None:
        return {"execution_id": execution_id, "cancel_requested": False, "reason": "not_running"}
    event.set()
    return {"execution_id": execution_id, "cancel_requested": True}


def environment(workdir: Path) -> dict[str, str]:
    """子进程只拿系统运行必需的变量：没有用户配置，也没有任何凭据。"""
    windows = os.environ.get("SYSTEMROOT", r"C:\Windows")
    keep = ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE")
    env = {name: os.environ[name] for name in keep if name in os.environ}
    env.update(TEMP=str(workdir), TMP=str(workdir),
               PATH=os.pathsep.join([str(Path(sys.executable).parent), os.path.join(windows, "System32"), windows]),
               PYTHONDONTWRITEBYTECODE="1")
    return env


def run_child(frames: dict[str, object], code: str, timeout: int, cancelled=None, *, result_tables=(),
              launch_guard) -> dict:
    """启动一次子进程并收口。返回的 ``status`` 为 completed / failed / timeout / cancelled / protocol_error。"""
    workdir = Path(tempfile.mkdtemp(prefix="kratos-py-"))
    inputs = {}
    try:
        (workdir / "inputs").mkdir()
        for name, frame in frames.items():
            path = Path("inputs") / f"{name}.pickle"
            frame.to_pickle(workdir / path)
            inputs[name] = path.as_posix()
        (workdir / "task.json").write_bytes(encode({"code": code, "inputs": inputs, "result_tables": list(result_tables)}))
        with launch_guard():
            process = subprocess.Popen(
                [sys.executable, "-I", "-X", "utf8", str(WORKER), str(workdir)], cwd=workdir,
                env=environment(workdir), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        outcome = _wait(process, timeout, cancelled)
        result = workdir / "result.json"
        if outcome["status"] == "completed":
            if not result.exists():
                outcome.update(status="protocol_error", error="子进程退出但没有写出结果文件")
            else:
                try:
                    outcome.update(result=json.loads(result.read_text("utf-8")))
                except ValueError:
                    outcome.update(status="protocol_error", error="结果文件不是合法 JSON")
        return outcome
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _wait(process: subprocess.Popen, timeout: int, cancelled) -> dict:
    """轮询到子进程退出、时限到达或收到中止；后两种情况终止并确认进程已收口。"""
    deadline = monotonic() + timeout
    status, error = "completed", None
    while True:
        try:
            out, err = process.communicate(timeout=POLL_CANCEL_SECONDS if cancelled else POLL_SECONDS)
            break
        except subprocess.TimeoutExpired:
            if cancelled and cancelled():
                status, error = "cancelled", "收到中止，子进程已终止"
            elif monotonic() >= deadline:
                status, error = "timeout", f"代码执行超过 {timeout} 秒，子进程已终止"
            else:
                continue
        process.kill()
        out, err = process.communicate(timeout=10)
        break
    closed = process.poll() is not None
    return {"status": status, "error": error, "exit_code": process.returncode, "pid": process.pid,
            "process_closed": closed, "stderr_tail": err[-2000:].decode("utf-8", "replace") if err else "",
            "duration_ms": int((monotonic() - (deadline - timeout)) * 1000)}
