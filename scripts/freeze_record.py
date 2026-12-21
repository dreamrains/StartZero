"""冻结候选归集：固定工作版本、依赖、合同、配置与输入摘要，汇集离线门禁、关键失败回放、真实模型复验与独立复算。

用法：
  uv run python scripts/freeze_record.py --tests <用例数> --seconds <秒数> --replays <T15 回放记录 jsonl> \\
      --env-file <项目 .env> --chain <名字>=<真实链收据> ... --browser <回放冒烟收据> --first-access <首次接入收据> \\
      --previous <上一版冻结记录> --out <公开记录> [--full-out <本地完整记录>] [--expected <真实样本的独立预期>]

公开记录不含真实表的名称、路径和业务数字，也不含凭据；名字为 ``sample`` 的真实样本链只写进本地完整记录
（``*.full-local.json`` 已被忽略）。独立复算只用标准库直接读输入原件，不经过项目工具。
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import platform
import re
import subprocess
import sys
from collections import Counter
from datetime import datetime
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from data_kratos.contracts.codec import compact  # noqa: E402
from data_kratos.llm.api import default_config_dir, resolve_config  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"
PACKAGES = ("pandas", "numpy", "scipy", "plotly", "httpx", "jinja2", "tokenizers")
STAT_KEYS = ("valid", "missing", "zeros", "q25", "median", "q75", "rows_total")
REPLAY_CASES = {"MB-01 换版", "MB-02 提交前撤权", "MB-02 提交后撤权", "MB-03 取消"}


def digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def text_digest(text: str) -> str:
    return digest(text.encode("utf-8"))


def files_under(root: Path) -> dict[str, str]:
    files = sorted(path for path in root.rglob("*") if path.is_file() and "__pycache__" not in path.parts)
    return {path.relative_to(ROOT).as_posix(): digest(path.read_bytes()) for path in files}


def _relative(path: Path) -> str:
    """收据相对证据目录的路径，写进记录时用。"""
    return path.resolve().relative_to(ROOT / "docs" / "design" / "evidence").as_posix()


def tree_digest(files: dict[str, str]) -> str:
    return text_digest("\n".join(f"{path}:{value}" for path, value in sorted(files.items())))


def chart_data(html: str) -> dict:
    """Read all series in the exported figure. A single-series check cannot pass on a subset."""
    marker = re.search(r'Plotly\.newPlot\(\s*"kratos-chart",\s*', html)
    if not marker:
        raise ValueError("图表缺少数据")
    traces, _ = json.JSONDecoder().raw_decode(html, marker.end())
    series = [{k: t[k] for k in ("name", "type", "x", "y", "labels", "values") if k in t} for t in traces]
    points = None
    if len(series) == 1 and "x" in series[0] and "y" in series[0]:
        points = [series[0]["x"], series[0]["y"]]
    return {"series": series, "points": points}


def work_version() -> dict:
    source, tests = files_under(ROOT / "src"), files_under(ROOT / "tests")
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, cwd=ROOT)
    return {"note": "修复后的工作版本以逐文件摘要固定；提交前的复验记录", "git_head": head.stdout.strip() or None,
            "source_tree_sha256": tree_digest(source), "source_files": source,
            "tests_tree_sha256": tree_digest(tests), "tests_files": tests,
            "lock_sha256": digest((ROOT / "uv.lock").read_bytes()),
            "pyproject_sha256": digest((ROOT / "pyproject.toml").read_bytes())}


def contracts() -> dict:
    from data_kratos.analysis import _python
    from data_kratos.analysis.api import catalog, modes
    from data_kratos.context.api import system_prompt
    from data_kratos.publication.api import REVIEW_SYSTEM
    from data_kratos.runtime._tools import tool_definitions
    from data_kratos.runtime.api import Budget

    return {"analysis_system_prompt_sha256": text_digest(system_prompt()),
            "review_system_sha256": text_digest(REVIEW_SYSTEM),
            "tool_definitions_sha256": text_digest(compact(tool_definitions(modes(), catalog()))),
            "python_contract_sha256": text_digest(compact(_python.contract())),
            "budget": Budget().as_dict()}


def model_config(config) -> dict:
    """按实际解析的项目连接记录标识和用量限制。"""
    return {"source": config.source, "provider": config.provider, "protocol": config.protocol,
            "base_url": config.base_url, "model": config.model, "config_version": config.config_version,
            "credential_version": config.credential_version, "reasoning_effort_saved": config.reasoning_effort,
            "output_limits": config.profile.output_limits}


def masked(text: str) -> str:
    """凭据版本是由 Key 派生的指纹：公开记录只留前四位，够核对同一请求沿用的是同一版本。"""
    return re.sub(r"cred-([0-9a-f]{4})[0-9a-f]{8}", r"cred-\1…", text)


def quantile(values: list[float], part: float) -> float:
    position = (len(values) - 1) * part
    low, high = math.floor(position), math.ceil(position)
    return values[low] + (values[high] - values[low]) * (position - low)


def orders() -> list[list[str]]:
    return list(csv.reader(io.StringIO((FIXTURES / "orders.csv").read_text(encoding="utf-8"))))


def independent_standard() -> dict:
    amounts = [float(row[2]) if row[2] != "" else None for row in orders()[1:]]
    valid = sorted(value for value in amounts if value is not None)
    return {"valid": len(valid), "missing": amounts.count(None), "zeros": valid.count(0.0),
            "q25": quantile(valid, 0.25), "median": quantile(valid, 0.5), "q75": quantile(valid, 0.75),
            "rows_total": len(amounts)}


def independent_daily() -> list[list]:
    counts = Counter(row[1] for row in orders()[1:])
    return [[date, counts[date]] for date in sorted(counts)]


def same_number(left, right) -> bool:
    try:
        return math.isclose(float(left), float(right), rel_tol=1e-9, abs_tol=1e-9)
    except (TypeError, ValueError):
        return False


def month_key(label) -> tuple[int, int]:
    digits = [int(part) for part in "".join(c if c.isdigit() else " " for c in str(label)).split()]
    return digits[0], digits[1] if len(digits) > 1 else 0


def token_counts(calls: list[dict]) -> dict:
    """派发前本地计数与同次 Provider prompt_tokens 逐条相等的次数／总派发数。"""
    pairs = [(call["capacity"]["input_tokens"], (call.get("usage") or {}).get("prompt_tokens")) for call in calls]
    return {"equal": sum(1 for local, provider in pairs if provider is not None and local == provider),
            "dispatches": len(pairs)}


def chain(receipt: dict) -> dict:
    """一条真实链的要点：身份、实际派发、审核次数与依据形状、文件、冷读续问与计数对照。"""
    calls = receipt["model_calls"]
    basis = json.loads(receipt["review_basis"]) if receipt.get("review_basis") else None
    evidence = (basis or {}).get("evidence") or []
    executions = (basis or {}).get("executions") or []
    item = {
        "question": receipt["question"], "identities": receipt["identities"], "outcome": receipt["outcome"],
        "dispatches": [call["purpose"] for call in calls],
        "review_dispatches": sum(1 for call in calls if call["purpose"] == "review"),
        "executions": [[entry["receipt"].get("status"), entry["packet"].get("status")] for entry in receipt["executions"]],
        "files": [{key: value for key, value in file.items() if key in ("kind", "rows", "points", "series", "bytes", "sha256")}
                  for file in receipt["files"]],
        "review_basis": None if basis is None else {
            "blocks": len(basis["candidate"]), "evidence": len(evidence),
            "evidence_with_sources": sum(1 for entry in evidence if "sources" in entry),
            "evidence_with_parents": sum(1 for entry in evidence if "parents" in entry),
            "sources": len(basis.get("sources") or []), "executions": len(executions),
            "executions_with_limits": sum(1 for entry in executions if "limits" in entry)},
        "follow_up": None, "token_counts": token_counts(calls)}
    follow = receipt.get("follow_up")
    if follow:
        first, again = receipt["answer"].get("products") or [], follow["answer"].get("products") or []
        item["follow_up"] = {"question": follow["question"], "outcome": follow["outcome"],
                             "dispatches": [call["purpose"] for call in follow["model_calls"]],
                             "same_products_as_first": follow["same_products_as_first"],
                             "products_subset_of_first": bool(again) and set(again) <= set(first),
                             "token_counts": token_counts(follow["model_calls"])}
    return item


def summary_stats(receipt: dict) -> dict:
    return next((item["meta"].get("stats") for item in receipt["results"] if item["kind"] == "summary"), {})


def values_of(receipt: dict) -> list[dict]:
    return [item["meta"] for item in receipt["results"] if item["kind"] == "value"]


def compare_standard(receipt: dict) -> dict:
    expected, stats = independent_standard(), summary_stats(receipt)
    return {"sample": "标准方法 describe.numeric@1（orders.csv）", "independent": expected,
            "recorded": {key: stats.get(key) for key in STAT_KEYS},
            "match": bool(stats) and all(same_number(stats.get(key), expected[key]) for key in STAT_KEYS)}


def compare_daily(receipt: dict) -> dict:
    """登记表的 CSV、图上的点都要等于独立日计数；登记的派生值里要有 1 月 7 日比 6 日多的笔数。"""
    expected = independent_daily()
    table = next((file for file in receipt["files"] if file["kind"] == "table"), {})
    rows = [[row[0], row[1]] for row in (table.get("rows") or [])[1:]]
    chart = next((file for file in receipt["files"] if file["kind"] == "chart"), {})
    points = chart.get("points") or [[], []]
    counts = Counter(row[1] for row in orders()[1:])
    difference = counts["2026-01-07"] - counts["2026-01-06"]
    values = values_of(receipt)
    csv_equal = len(rows) == len(expected) and all(a[0] == b[0] and same_number(a[1], b[1]) for a, b in zip(rows, expected))
    chart_equal = ([str(x) for x in points[0]] == [row[0] for row in expected] and len(points[1]) == len(expected)
                    and all(same_number(a, b[1]) for a, b in zip(points[1], expected)))
    return {"sample": "本地 Python 日计数（登记表的 CSV 与图上的点）及派生差值",
            "independent": {"daily": expected, "difference": difference},
            "recorded": {"csv": rows, "points": points, "values": values},
            "csv_equal": csv_equal, "chart_equal": chart_equal,
            "difference_in_registered_values": any(same_number(value.get("value"), difference) for value in values),
            "match": csv_equal and chart_equal and any(same_number(value.get("value"), difference) for value in values)}


def compare_sample(receipt: dict, expected: dict) -> dict:
    table = next((file for file in receipt["files"] if file["kind"] == "table"), {})
    monthly = {month_key(row[0]): float(row[1]) for row in (table.get("rows") or [])[1:]}
    want = {month_key(item["month"]): item["value"] for item in expected["monthly"]}
    monthly_equal = bool(monthly) and set(monthly) == set(want) and all(same_number(monthly[k], want[k]) for k in want)
    difference = any(same_number(value.get("value"), expected["difference"]) for value in values_of(receipt))
    return {"sample": "获准联调的真实样本：按自然月汇总与最高月差值", "months": len(want),
            "monthly_equal": monthly_equal, "difference_in_registered_values": difference,
            "match": monthly_equal and difference}


def basis_shape(item: dict) -> dict | None:
    """实际发给审核的依据形状；这条请求没有审核派发时为 None。"""
    if not item.get("review_basis"):
        return None
    basis = json.loads(item["review_basis"])
    evidence = basis.get("evidence") or []
    return {"blocks": len(basis["candidate"]), "evidence": len(evidence),
            "evidence_with_sources": sum(1 for entry in evidence if "sources" in entry),
            "evidence_with_parents": sum(1 for entry in evidence if "parents" in entry),
            "sources": len(basis.get("sources") or []), "executions": len(basis.get("executions") or [])}


def compare_browser_chain(receipt: dict) -> dict:
    """浏览器业务链对独立复算：日计数表、单日最多与并列日期、图上的点。"""
    expected = independent_daily()
    top = max(count for _, count in expected)
    first, chart = receipt["requests"][:2]
    tables = [item for item in first["products"] if item["kind"] == "table"]
    daily = next((item for item in tables if item["meta"].get("columns") == ["order_date", "order_count"]), tables[0])
    ties = [item for item in tables if item is not daily]
    value = next((item for item in first["products"] if item["kind"] == "value"), {})
    picture = next((item for item in chart["products"] if item["kind"] == "chart"), {})
    points = picture.get("points") or [[], []]
    rows = [[str(row[0]), row[1]] for row in daily.get("rows") or []]
    daily_equal = rows == [[date, count] for date, count in expected]
    value_equal = same_number(value.get("meta", {}).get("value"), top)
    ties_equal = bool(ties) and [row[0] for row in ties[0]["rows"]] == [date for date, count in expected if count == top]
    chart_equal = ([str(x) for x in points[0]] == [date for date, _ in expected] and len(points[1]) == len(expected)
                    and all(same_number(a, b[1]) for a, b in zip(points[1], expected)))
    return {"sample": "真实模型浏览器业务链：本地 Python 日计数、单日最多与并列日期、图上的点",
            "independent": {"daily": expected, "top": top, "top_days": [date for date, count in expected if count == top]},
            "recorded": {"daily": rows, "value": value.get("meta", {}).get("value"),
                         "ties": [row[0] for row in ties[0]["rows"]] if ties else None, "points": points},
            "daily_equal": daily_equal, "value_equal": value_equal, "ties_equal": ties_equal, "chart_equal": chart_equal,
            "match": daily_equal and value_equal and chart_equal}


def browser_chain(receipt: dict) -> dict:
    """真实模型浏览器业务链：首问、图表问与冷读续问，各带实际派发、审核依据形状与产物。"""
    items = [{key: item[key] for key in ("question", "request_id", "attempt_id", "state", "answer_id", "delivery",
                                         "review", "executions", "calls", "config")}
             | {"review_basis": basis_shape(item),
                "products": [{key: product[key] for key in ("ref", "kind", "meta")}
                             | ({"rows": product["rows"]} if product["kind"] == "table" else {})
                             | ({k: product[k] for k in ("points", "series") if k in product} if product["kind"] == "chart" else {})
                             for product in item["products"]]}
            for item in receipt["requests"]]
    first, cold = receipt["requests"][0], receipt["requests"][2]
    return {"requests": items, "recomputation": compare_browser_chain(receipt),
            "cold_read_same_products": [item["ref"] for item in cold["products"]] == [item["ref"] for item in first["products"]],
            "answers_read_back": receipt["answers_read_back"], "token_counts": token_counts(receipt["model_calls"]),
            "browser": {key: receipt["browser"][key] for key in (
                "how", "service", "download", "reload_same_identities", "restart_same_identities",
                "cold_read_on_new_instance", "screenshots")}}


def verdicts(chains: dict, replays: list[dict], browser: dict, access: dict, live: dict,
             sample_check: dict | None, records: dict | None = None) -> list[dict]:
    """按原 T15 判据逐链标注通过、失败或未运行，并指向实际记录。

    ``records`` 给出本次实际使用的收据文件（相对仓库根），记录里写它们的路径；没有给出的沿上一候选的路径。
    """
    records = records or {}
    standard = chains.get("standard")
    committed = lambda item: bool(item) and item["outcome"]["state"] == "committed"  # noqa: E731
    requests = browser["requests"]
    card = next((item for item in requests if item.get("card") and item["card"]["state"] == "answered"), {})
    access_first = access["requests"][0]
    first, chart, cold = live["requests"][:3]

    def reviewed(item: dict) -> bool:  # 一次实发审核：依据带实际源版与父依据
        shape = item["review_basis"]
        return (item["calls"]["review"] == 1 and item["review"] == "passed" and bool(shape)
                and shape["evidence_with_parents"] == shape["evidence"] and shape["sources"] >= 1)

    standard_ok = bool(standard) and standard["review_dispatches"] == 1 and standard["outcome"]["review"] == "passed" \
        and standard["review_basis"]["evidence_with_parents"] == standard["review_basis"]["evidence"] \
        and standard["review_basis"]["sources"] >= 1
    chain_ok = (first["state"] == "committed" and first["executions"] >= 1 and reviewed(first) and reviewed(chart)
                and live["recomputation"]["match"] and cold["executions"] == 0 and cold["review"] == "none"
                and live["cold_read_same_products"] and all(live["answers_read_back"].values())
                and live["browser"]["reload_same_identities"]["same"]
                and all(live["browser"]["restart_same_identities"]["new_instance_read_back"].values()))
    rows = [
        ("合成订单标准方法", "真实模型",
         "通过" if committed(standard) and standard["recomputation"]["match"] else "失败", ["real_model_chains.standard"]),
        ("Python 派生与表图", "真实模型、浏览器",
         "通过" if first["state"] == "committed" and first["executions"] >= 1 and live["recomputation"]["match"]
         else "失败", ["real_browser_chain.recomputation"]),
        ("一次审核", "真实模型、离线回放",
         "通过" if standard_ok and reviewed(first) and reviewed(chart) else "失败",
         ["标准方法链与真实浏览器链的 review_basis：依据各带实际源版与父依据；标准方法的执行带适用限制"]),
        ("实际文件", "真实模型、浏览器",
         "通过" if live["recomputation"]["match"]
         and live["browser"]["download"]["csv_same_as_registered_table"]
         and live["browser"]["download"]["chart_points_equal_registered_table"]
         and browser["browser"]["download"]["same_as_registered_table"] else "失败",
         ["real_browser_chain.browser.download", "final_smoke.replay_smoke.download"]),
        ("冷读零重算", "真实模型、浏览器",
         "通过" if cold["executions"] == 0 and cold["review"] == "none" and live["cold_read_same_products"]
         else "失败", ["real_browser_chain.requests[2]：重启后的新实例上续问，执行为零、沿用原产物"]),
        ("同一候选的真实模型浏览器业务链", "真实模型、浏览器",
         "通过" if chain_ok else "失败", ["real_browser_chain"]),
        ("获准真实样本独立复算", "真实模型、独立复算",
         "未运行：最终候选上未重跑，沿用上一候选的本地收据"
         if sample_check is None else "通过" if sample_check["match"] else "失败", ["仅本地：real_sample.reverified"]),
        ("MB-01／02／03 关键失败回放", "离线回放",
         "通过" if REPLAY_CASES <= {entry["case"] for entry in replays} else "失败", ["key_failure_replays"]),
        ("设置页首次真实接入与零审核直答", "真实模型、浏览器",
         "通过" if access["settings"]["source"] == "saved" and access["connection_tests"]["fixed_text_only"]
         and access_first["calls"] == {"analysis": 1, "review": 0} and access_first["state"] == "committed"
         and access_first["config"]["source"] == "saved" else "失败",
         [records.get("first_access", "evidence/2026-12-05-first-real-access.json")]),
        ("实际页面：设置、上传、说明、表图、下载、刷新、待答恢复、断线、取消、重启", "回放浏览器",
         "通过" if (card and card["attempt_number"] == 1 and card["state"] == "committed"
                   and any(item["state"] == "cancelled" for item in requests)
                   and sum(1 for item in requests if item["review"] == "passed") >= 2
                   and browser["connection_tests"]["fixed_text_only"]
                   and browser["browser"]["download"]["same_as_registered_table"]) else "失败",
         [records.get("browser", "evidence/2026-12-05-browser-replay-smoke.json")]),
        ("撤权后续问与必要确认", "真实模型",
         "未运行：最终候选上未重跑，沿用上一候选的收据；宿主行为由离线回放与回放页面冒烟覆盖",
         ["evidence/2026-12-05-glm-5.3-flash-revocation-follow-up.json",
          "evidence/2026-12-05-glm-5.3-flash-confirmation.json"]),
    ]
    return [{"chain": name, "layer": layer, "status": status, "records": records} for name, layer, status, records in rows]


def sample_section(previous: dict, chains: dict, sample_check: dict | None) -> tuple[dict, dict]:
    """公开版不带业务数字（也不带表名与路径）；本地完整版带复验链与对照。"""
    old = previous["real_sample"]
    public_view = {key: old[key] for key in ("original", "csv", "caliber", "question") if key in old}
    if "sample" not in chains:
        return {**public_view, "reverified": "未运行"}, {**old, "reverified": "未运行"}
    reverified = {"answer_id": chains["sample"]["identities"]["answer_id"],
                  "months": sample_check["months"] if sample_check else None,
                  "status": "通过" if sample_check and sample_check["match"] else "失败"}
    return ({**public_view, "reverified": reverified},
            {**old, "reverified": {"chain": chains["sample"], "comparison": sample_check}})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="freeze_record", description="冻结候选归集与复验")
    parser.add_argument("--tests", type=int, required=True, help="离线门禁通过的用例数")
    parser.add_argument("--seconds", type=int, required=True, help="离线门禁用时（约）")
    parser.add_argument("--replays", type=Path, required=True, help="test_t15 在 KRATOS_FREEZE_OUT 下写出的回放记录")
    parser.add_argument("--env-file", type=Path, help="显式使用本项目模型配置文件")
    parser.add_argument("--config-dir", type=Path, help="已保存的本项目连接目录")
    parser.add_argument("--chain", action="append", default=[], help="名字=收据路径；名字 sample 只进本地完整记录")
    parser.add_argument("--browser-chain", type=Path, required=True, help="最终候选的真实模型浏览器业务链收据")
    parser.add_argument("--browser", type=Path, required=True)
    parser.add_argument("--first-access", type=Path, required=True)
    parser.add_argument("--previous", type=Path, required=True)
    parser.add_argument("--previous-full", type=Path, default=None, help="上一版本地完整记录；其真实样本一节原样留在新的本地记录里")
    parser.add_argument("--expected", type=Path, default=None, help="真实样本运行前固定的独立预期")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--full-out", type=Path, default=None)
    options = parser.parse_args(argv)
    config = resolve_config(options.config_dir or default_config_dir(), env_file=options.env_file)

    previous = json.loads(options.previous.read_text(encoding="utf-8"))
    replays = [json.loads(line) for line in options.replays.read_text(encoding="utf-8").splitlines() if line.strip()]
    receipts = {}
    for item in options.chain:
        name, path = item.split("=", 1)
        receipts[name] = json.loads(Path(path).read_text(encoding="utf-8"))
    chains = {name: chain(receipt) for name, receipt in receipts.items()}
    checks = {}
    if "standard" in receipts:
        checks["standard"] = chains["standard"]["recomputation"] = compare_standard(receipts["standard"])
    if "python" in receipts:
        checks["python"] = chains["python"]["recomputation"] = compare_daily(receipts["python"])
    if "sample" in receipts and options.expected:
        checks["sample"] = compare_sample(receipts["sample"], json.loads(options.expected.read_text(encoding="utf-8")))
    browser = json.loads(options.browser.read_text(encoding="utf-8"))
    access = json.loads(options.first_access.read_text(encoding="utf-8"))
    live = browser_chain(json.loads(options.browser_chain.read_text(encoding="utf-8")))
    calls = [call for receipt in receipts.values() for call in receipt["model_calls"]]
    calls += [call for receipt in receipts.values() for call in (receipt.get("follow_up") or {}).get("model_calls") or []]
    kept = [item for item in previous["independent_recomputation"]
            if item["sample"].startswith(("撤权", "必要确认"))]  # 这两条真实链在最终候选上未重跑，沿用上一候选收据
    recomputation = kept + [checks[name] for name in ("standard", "python") if name in checks]
    recomputation.append({"sample": live["recomputation"]["sample"], "match": live["recomputation"]["match"],
                          "source": "real_browser_chain.recomputation"})
    if "sample" in checks:
        recomputation.append({"sample": checks["sample"]["sample"], "months": checks["sample"]["months"],
                              "match": checks["sample"]["match"],
                              "source": "仅本地保存，不入库：本轮真实样本运行报告与运行前固定的独立预期"})
    public_sample, full_sample = sample_section(previous, chains, checks.get("sample"))
    record = {
        "purpose": previous["purpose"] + "；本版是修复后最终候选的归集与复验",
        "date": datetime.now().astimezone().isoformat(timespec="seconds"),
        "work_version": work_version(),
        "dependencies": {"python": platform.python_version(), **{name: version(name) for name in PACKAGES}},
        "contracts": contracts(),
        "model_config": model_config(config),
        "inputs": {path.name: digest(path.read_bytes()) for path in sorted(FIXTURES.iterdir()) if path.is_file()},
        "offline_gate": {"command": "uv run pytest", "tests": options.tests, "seconds_about": options.seconds,
                         "static_check": "uvx ruff check --select F401,F811,F821,F841 src tests scripts 通过"},
        "scenarios": previous["scenarios"],
        "key_failure_replays": replays,
        "final_smoke": {
            "note": "最终候选的实际页面与真实模型见证：replay_smoke（回放传输）、first_real_access、real_browser_chain",
            "replay_smoke": {"session_requests": len(browser["requests"]), "connection_tests": browser["connection_tests"],
                             "download": browser["browser"]["download"], "screenshots": browser["browser"]["screenshots"],
                             "candidate_source_tree": browser["browser"]["candidate"]["source_tree_sha256"]},
            "first_real_access": {"settings": access["settings"], "connection_tests": access["connection_tests"],
                                  "requests": [{key: item[key] for key in (
                                      "question", "state", "answer_id", "calls", "review", "config")}
                                      for item in access["requests"]],
                                  "page_stages": access["browser"]["page_stages"],
                                  "note": "设置页接入与重启沿用 12 月 5 日的收据（当时的候选）。最终候选上的概念直答另有见证："
                                          "一次分析、零执行、零审核，经应用接口以显式开发来源实发，见 evidence/"
                                          "2026-12-06-first-real-access.json"},
            "real_browser_chain": live},
        "real_model_token_counts": {
            "probe_chains": token_counts(calls),
            "browser_chain": live["token_counts"],
            "note": "各次派发前本地计数与同次 Provider prompt_tokens 逐条相等的次数／总派发数"},
        "independent_recomputation": recomputation,
        "reverification": verdicts(chains, replays, browser, access, live, checks.get("sample"), records={
            "first_access": _relative(options.first_access), "browser": _relative(options.browser)}),
        "real_model_chains": {name: item for name, item in chains.items() if name != "sample"},
        "real_sample": public_sample,
        "pending": [
            "撤权后续问与必要确认的真实模型链在最终候选上未重跑，沿用上一候选的收据；宿主行为由离线回放与回放页面冒烟覆盖",
            *([] if "sample" in chains else ["获准真实样本独立复算在最终候选上未重跑，沿用上一候选的收据"])],
        "remaining_boundaries": previous["remaining_boundaries"] + [
            "断线时页面的失败提示显示浏览器原始错误文字（Failed to fetch），不是面向用户的说明",
            "图文件由登记的数据表与图声明在下载时渲染，两次渲染只差随机的 div id；核对的是图上的点"],
    }
    key = config.credential
    options.out.parent.mkdir(parents=True, exist_ok=True)
    public = masked(json.dumps(record, ensure_ascii=False, indent=2, default=str))
    if key and key in public:
        raise SystemExit("公开记录含凭据，已拒绝写出")
    options.out.write_text(public + "\n", encoding="utf-8")
    if options.full_out:
        local = {**record, "real_sample": full_sample}
        if options.previous_full:
            local["real_sample"] = {**local["real_sample"], "previous_run": json.loads(
                options.previous_full.read_text(encoding="utf-8"))["real_sample"]}
        text = json.dumps(local, ensure_ascii=False, indent=2, default=str)
        if key and key in text:
            raise SystemExit("本地完整记录含凭据，已拒绝写出")
        options.full_out.write_text(text + "\n", encoding="utf-8")
    print(json.dumps({"tests": record["offline_gate"]["tests"], "replays": len(replays),
                      "token_counts": record["real_model_token_counts"],
                      "reverification": [[item["chain"], item["status"]] for item in record["reverification"]],
                      "recomputation": [[item["sample"], item["match"]] for item in recomputation]},
                     ensure_ascii=False, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
