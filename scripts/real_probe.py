"""真实模型探针：沿正常应用接口提交一张表，记录每次物理派发、工具回包、用量、审核依据与正式答复身份。

用法：uv run python scripts/real_probe.py --env-file <项目 .env> --out <报告路径> [--question ...]
      [--upload <CSV>] [--description <来源说明 JSON>] [--follow-up <续问>]
配置沿应用的项目文件、进程环境和已保存连接优先级。默认上传合成订单；真实表的报告只保存在本地。
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
import tempfile
from hashlib import sha256
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))  # 同目录的 freeze_record：候选摘要在各脚本间同一来源

from data_kratos.app import create_app  # noqa: E402
from data_kratos.read.api import read_run, request_answer, result_file  # noqa: E402
from data_kratos.storage.api import get_artifact, list_model_calls, read_attempt, read_events, read_history  # noqa: E402
from freeze_record import work_version  # noqa: E402

QUESTION = "请按项目标准分析这份订单的金额分布，说明有效数、缺失数以及 P25、P50、P75。"
PYTHON_QUESTION = "每行是一笔订单。按天统计订单笔数，给我一张表和一张折线图，再算出 1 月 7 日比 1 月 6 日多几笔。"
ORDERS = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "orders.csv"


def main(argv: list[str] | None = None, *, transport=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", type=Path, help="显式使用本项目模型配置文件")
    parser.add_argument("--config-dir", type=Path, help="已保存的本项目连接目录")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--question", default=QUESTION)
    parser.add_argument("--workdir", type=Path, default=None, help="默认用一次性临时目录，不写入用户配置")
    parser.add_argument("--upload", type=Path, default=ORDERS, help="上传的表（CSV），默认是合成订单")
    parser.add_argument("--description", type=Path, default=None, help="提问前确认的来源说明（JSON：grain、columns）")
    parser.add_argument("--follow-up", default=None, help="首问完成后在同一会话里的续问，用来核冷读零重算")
    options = parser.parse_args(argv)

    root = options.workdir or Path(tempfile.mkdtemp(prefix="data-kratos-probe-"))
    app = create_app(root / "data", options.config_dir, env_file=options.env_file, transport=transport)
    config = app.config()
    from data_kratos.runtime.api import confirm_source_description, open_session, upload_source

    session = open_session(app)
    orders = options.upload.read_bytes()
    ticket = upload_source(app, session, options.upload.name, orders)
    name = "orders" if options.upload == ORDERS else options.upload.stem
    description = None
    if options.description:
        form = json.loads(options.description.read_text(encoding="utf-8"))
        description = confirm_source_description(app, session, ticket["ref"], 0, form)
    budget = app.budget.as_dict()
    first = _request(app, session, options.question, [{"name": name, "ref": ticket["ref"]}])
    report = {
        "purpose": "真实模型沿正常应用接口的闭环见证",
        "work_version": work_version(),  # 见证关联的工作版本：与冻结记录的逐文件摘要同一来源
        "config": {"source": config.source, "provider": config.provider, "protocol": config.protocol,
                   "base_url": config.base_url, "model": config.model,
                   "config_version": config.config_version,
                   "credential_version": config.credential_version[:9] + "…",  # 指纹只留前四位
                   "reasoning_effort_saved": config.reasoning_effort,
                   "output_limits": config.profile.output_limits},
        "budget": budget,
        "input": {"filename": options.upload.name, "sha256": sha256(orders).hexdigest(), "rows": ticket["row_count"],
                  "columns": ticket["columns"], "description": description},
        "question": options.question,
        **first,
    }
    if options.follow_up:
        second = _request(app, session, options.follow_up, [])
        report["follow_up"] = {
            "question": options.follow_up, "request_id": second["identities"]["request_id"],
            "attempt_id": second["identities"]["attempt_id"], "answer_id": second["identities"]["answer_id"],
            "outcome": second["outcome"], "same_products_as_first": second["answer"].get("products")
            == first["answer"].get("products"), "model_calls": second["model_calls"], "answer": second["answer"]}
    options.out.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(report, ensure_ascii=False, indent=2, default=str)
    credential = config.credential
    if credential in text:  # 报告绝不落凭据
        raise SystemExit("报告含凭据，已拒绝写出")
    options.out.write_text(text + "\n", encoding="utf-8")
    summary = {"outcome": report["outcome"], "answer_body": report["answer"].get("body"),
               "answer_products": len(report["answer"].get("products") or []), "files": report["files"],
               "report": str(options.out)}
    if options.follow_up:
        summary["follow_up"] = {key: report["follow_up"][key] for key in (
            "outcome", "same_products_as_first")} | {"answer_body": report["follow_up"]["answer"].get("body")}
    print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    return 0


def _request(app, session: str, question: str, attachments: list[dict]) -> dict:
    """一次请求的完整记录：身份、结果、每次物理派发、工具回执、正式答复、文件与事件。"""
    from data_kratos.evidence.read_api import read_ref
    from data_kratos.runtime.api import submit_request

    result = submit_request(app, session, question, attachments)
    attempt = read_attempt(app.store, result["attempt_id"])
    calls = list_model_calls(app.store, session, request_id=result["request_id"])
    answer = request_answer(app, session, result["request_id"]) or {}
    recorded = [
        {"call_id": call["call_id"], "step": call["step"], "purpose": call["purpose"],
         "wire": call["wire"], "capacity": call["capacity"], "termination": call["termination"],
         "detail": call["detail"], "usage": call["usage"], "returned_model": call["returned_model"],
         "upstream_id": call["upstream_id"], "started_at": call["started_at"],
         "finished_at": call["finished_at"], "reply": call["reply"],
         "request_messages": json.loads(get_artifact(app.store, call["request_sha"]))["messages"]}
        for call in calls]
    return {
        "identities": {"session_id": session, "request_id": result["request_id"],
                       "attempt_id": result["attempt_id"], "answer_id": result["answer_id"]},
        "outcome": {key: result[key] for key in ("state", "stop_reason", "calls", "executions", "answer_id",
                                                 "delivery", "review")},
        "facts": {key: attempt["facts"].get(key) for key in ("data_seen", "executions", "reused", "descriptions")},
        "model_calls": recorded,
        "history": read_history(app.store, session),
        "events": read_events(app.store, session),
        "candidate": attempt["facts"]["candidate"],
        "answer": answer,
        "run": read_run(app, result["attempt_id"]),
        "files": _files(app, session, answer),
        "executions": _executions(app, read_history(app.store, session)),
        "results": [read_ref(app.store, session, ref) for ref in answer.get("products") or []],
        "review_basis": next((call["request_messages"][-1]["content"] for call in recorded
                              if call["purpose"] == "review"), None),
    }


def _files(app, session: str, answer: dict) -> list[dict]:
    """正式答复引用的表与图按授权读面取实际文件：记录字节数、摘要与可独立核对的内容。"""
    files = []
    for view in answer.get("product_views") or []:
        fmt = {"table": "csv", "chart": "html"}.get(view["kind"])
        if not fmt:
            continue
        file = result_file(app, session, view["ref"], fmt)
        item = {"ref": view["ref"], "kind": view["kind"], "format": fmt, "filename": file["filename"],
                "media_type": file["media_type"], "bytes": len(file["data"]),
                "sha256": sha256(file["data"]).hexdigest()}
        if fmt == "csv":
            item["rows"] = list(csv.reader(io.StringIO(file["data"].decode("utf-8-sig"))))
        else:
            item["points"] = _points(file["data"].decode("utf-8"))
        files.append(item)
    return files


def _points(html: str):
    data = html.split("Plotly.newPlot", 1)[1]
    xs = re.search(r'"x":\s*(\[[^\]]*\])', data)
    ys = re.search(r'"y":\s*(\[[^\]]*\])', data)
    return [json.loads(xs.group(1)), json.loads(ys.group(1))] if xs and ys else None


def _executions(app, history) -> list[dict]:
    """工具回包里带执行身份的，读回实际回执：方法版本或代码、参数、输入绑定与结果。"""
    from data_kratos.evidence.read_api import read_ref
    from data_kratos.storage.api import read_execution

    executions = []
    for row in history:
        message = row["message"]
        if message.get("role") != "tool":
            continue
        packet = json.loads(message["content"])
        if "execution_id" not in packet:
            continue
        execution = read_execution(app.store, packet["execution_id"])
        executions.append({"tool_call_id": message["tool_call_id"], "packet": packet, "receipt": execution,
                           "results": [read_ref(app.store, execution["session_id"], item["ref"])
                                       for item in packet["results"]]})
    return executions


if __name__ == "__main__":
    sys.exit(main())
