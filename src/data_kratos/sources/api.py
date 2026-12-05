"""来源命令：入库、换版、撤权及来源说明确认。版本与指针由同一事务写入。"""

from __future__ import annotations

from pathlib import Path

from data_kratos.contracts.clock import now
from data_kratos.contracts.errors import Conflict, Invalid, Unavailable
from data_kratos.contracts.ids import new_id
from data_kratos.sources import _table
from data_kratos.sources.read_api import resolve_source
from data_kratos.storage.api import (put_artifact, read_pointer, read_source_authorization,
                                     write_source_authorization, write_source_description,
                                     write_source_version)

__all__ = ["upload", "replace_version", "revoke_access", "confirm_description"]


def _register(store, session_id: str, name: str, filename: str, data: bytes, expected_current: int | None):
    """先解析真实文件再登记；解析失败时这里什么都没写，当前指针保持原版。"""
    frame = _table.load_table(data, filename)
    digest = put_artifact(store, data)
    record = {"source_id": new_id("source"), "session_id": session_id, "name": name,
              "version": (expected_current or 0) + 1, "filename": filename, "sha256": digest,
              "columns": _table.column_summary(frame), "row_count": int(len(frame)), "created_at": now()}
    return write_source_version(store, record, expected_current), record


def _brief(record: dict) -> dict:
    return {"ref": f"source:{record['name']}:v{record['version']}", "name": record["name"],
            "version": record["version"], "filename": record["filename"], "row_count": record["row_count"],
            "columns": [column["name"] for column in record["columns"]], "sha256": record["sha256"]}


def upload(store, session_id: str, filename: str, data: bytes) -> dict:
    """上传即入库：新名称得 v1，同名得下一版并切换当前指针。票据只授予本会话读取。"""
    name = Path(filename).stem
    if not name:
        raise Invalid("文件名不能为空", ["filename"])
    for _ in range(3):
        current = read_pointer(store, session_id, name)
        state, record = _register(store, session_id, name, filename, data, current)
        if state == "applied":
            return _brief(record)
    raise Conflict("来源正在被其他操作修改，请重试")


def replace_version(store, session_id: str, name: str, filename: str, data: bytes,
                    expected_version: int | None = None) -> dict:
    """同一业务对象换版。坏文件保旧指针；成功只写一次新版并切换指针。"""
    current = read_pointer(store, session_id, name)
    if current is None:
        raise Unavailable(f"当前会话没有名为 {name} 的来源")
    if expected_version is not None and expected_version != current:
        raise Conflict("目标已换版，请重新打开当前记录")
    state, record = _register(store, session_id, name, filename, data, current)
    if state == "changed":
        raise Conflict("目标已换版，请重新打开当前记录")
    return _brief(record)


def revoke_access(store, session_id: str, ref: str) -> dict:
    """撤权针对确切源版；换当前指针本身不影响旧版权限。重复撤权读回原状态。"""
    record = resolve_source(store, session_id, ref)
    write_source_authorization(store, record["source_id"], now())
    return {"ref": f"source:{record['name']}:v{record['version']}", "revoked": True}


def confirm_description(store, session_id: str, ref: str, expected_revision: int, form: dict) -> dict:
    """为精确源版追加一版已确认说明。表单须针对仍是当前指针的确切源版。"""
    if ":v" not in ref:
        raise Invalid("来源说明须针对确切源版，如 source:orders:v1", ["ref"])
    if type(expected_revision) is not int or expected_revision < 0:
        raise Invalid("预期说明修订须为非负整数（初次为 0）", ["expected_revision"])
    record = resolve_source(store, session_id, ref)
    if read_source_authorization(store, record["source_id"]):
        raise Invalid("该来源版已撤销读取，不能再确认说明", ["ref"])
    if read_pointer(store, session_id, record["name"]) != record["version"]:
        raise Conflict("目标已换版，请重新打开当前记录")
    payload = _description_form(form, record["columns"])
    state = write_source_description(store, record["source_id"], expected_revision, payload)
    if state == "changed":
        raise Conflict("说明已被并发修改，请重新打开后核对")
    return {"ref": ref, "revision": expected_revision + 1, "description": payload}


def _description_form(form, columns: list[dict]) -> dict:
    if not isinstance(form, dict) or not isinstance(form.get("grain", ""), str):
        raise Invalid("来源说明须为对象，grain 为行粒度文本")
    known = {column["name"] for column in columns}
    meanings = {}
    for name, item in (form.get("columns") or {}).items():
        if name not in known:
            raise Invalid(f"未知列：{name}", ["columns", name])
        if not isinstance(item, dict) or not all(isinstance(item.get(key, ""), str) for key in ("meaning", "unit")):
            raise Invalid(f"列 {name} 的说明须含 meaning、unit 文本", ["columns", name])
        if item.get("meaning") or item.get("unit"):
            meanings[name] = {"meaning": item.get("meaning", ""), "unit": item.get("unit", "")}
    return {"grain": form.get("grain", "").strip(), "columns": meanings}
