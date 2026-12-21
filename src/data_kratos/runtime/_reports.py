"""Host-only commands. Retrying a committed command needs no access to its former session."""
import hashlib
import json
import sqlite3

from data_kratos.contracts.errors import Conflict, ExportFailed, Invalid
from data_kratos.evidence.read_api import download, report_snapshot
from data_kratos.storage.api import (commit_report, delete_report as remove, put_artifact,
                                     rename_report as rename, report_retry)


def save_report(app, payload):
    keys = ("command_id", "session_id", "answer_id", "revision")
    if any(not isinstance(payload.get(k), str) or not payload[k].strip() for k in keys):
        raise Invalid("请选择一轮正式答复并确认保存范围")
    command, session, answer, revision = (payload[k] for k in keys)
    include, title = payload.get("include_question", False), payload.get("title", "")
    if type(include) is not bool or not isinstance(title, str):
        raise Invalid("请检查原问选项和标题")
    title = title.strip()
    fingerprint = hashlib.sha256(json.dumps([session, answer, revision, include, title]).encode()).hexdigest()
    prior = report_retry(app.store, command, fingerprint)
    if prior:
        return prior
    preview, resources = report_snapshot(app.store, session, answer)
    if revision != preview.get("revision"):
        raise Conflict("可保存内容已变化，请重新确认预览", reason="preview_changed")
    content = preview["content"]
    if include:
        content["question"] = preview["question"]
    try:
        for product in content["product_views"]:
            if product["kind"] == "chart":
                ref = product["ref"]
                chart = download(app.store, session, ref, "html", answer)
                resources[ref] = put_artifact(app.store, chart["data"])
        return commit_report(app.store, command, fingerprint, session, title, content, resources)
    except (OSError, sqlite3.Error) as error:
        raise ExportFailed("报告写入失败，请重试") from error


def rename_report(app, identity, title):
    if not isinstance(title, str) or not title.strip():
        raise Invalid("请输入报告标题")
    return rename(app.store, identity, title.strip())


def delete_report(app, identity):
    return remove(app.store, identity)
