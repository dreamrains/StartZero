"""来源只读口：按主体与确切版本给有效授权、真实输入及已确认说明。主体就是所属会话。"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from data_kratos.contracts.errors import Denied, Invalid, Unavailable
from data_kratos.contracts.ids import parse_ref, source_ref
from data_kratos.sources._table import check_preview_limit, column_summary, load_table, rows_as_json
from data_kratos.storage.api import (get_artifact, list_session_sources, read_pointer, read_source,
                                     read_source_authorization, read_source_description, read_source_version)

__all__ = ["SourceView", "resolve_source", "check_read_access", "read_version", "current_version",
           "detail", "list_sources"]


@dataclass
class SourceView:
    """一份确切源版的真实输入。``frame`` 只在进程内使用，不进入模型视图或公开读面。"""

    source_id: str
    session_id: str
    name: str
    version: int
    filename: str
    sha256: str
    row_count: int
    columns: list[dict]
    description: dict | None
    frame: pd.DataFrame

    @property
    def ref(self) -> str:
        return source_ref(self.name, self.version)

    def brief(self) -> dict:
        return {"ref": self.ref, "name": self.name, "version": self.version, "filename": self.filename,
                "row_count": self.row_count, "columns": [column["name"] for column in self.columns],
                "sha256": self.sha256}


def _split(ref: str) -> tuple[str, int | None]:
    kind, rest = parse_ref(ref)
    if kind != "source" or not rest:
        raise Invalid(f"不是来源引用：{ref!r}", ["ref"])
    name, separator, tail = rest.rpartition(":")
    if separator and tail[:1] == "v" and tail[1:].isdigit():
        return name, int(tail[1:])
    return rest, None


def resolve_source(store, session_id: str, ref: str) -> dict:
    """``source:orders`` 取当前指针，``source:orders:v1`` 定位确切源版。只在所属会话内可见。"""
    name, exact = _split(ref)
    version = exact if exact is not None else read_pointer(store, session_id, name)
    record = read_source_version(store, session_id, name, version) if version is not None else None
    if record is None:
        raise Unavailable(f"当前会话没有可读来源：{ref}")
    return record


def check_read_access(store, session_id: str, source_id: str) -> dict:
    """按当前授权核对；他会话与已撤权各自给出准确原因。"""
    record = read_source(store, source_id)
    if record is None:
        raise Unavailable(f"来源版不存在：{source_id}")
    if record["session_id"] != session_id:
        raise Denied("other_session", "该来源属于其他会话")
    if read_source_authorization(store, source_id):
        raise Denied("revoked", f"来源 {record['name']} v{record['version']} 已撤销读取")
    return record


def read_version(store, session_id: str, ref: str) -> SourceView:
    record = resolve_source(store, session_id, ref)
    check_read_access(store, session_id, record["source_id"])
    frame = load_table(get_artifact(store, record["sha256"]), record["filename"])
    return SourceView(record["source_id"], record["session_id"], record["name"], record["version"],
                      record["filename"], record["sha256"], record["row_count"], column_summary(frame),
                      read_source_description(store, record["source_id"]), frame)


def detail(view: SourceView, limit: int | None = None, offset: int = 0) -> dict:
    """来源详情：已确认说明、原始类型与行数；给了 ``limit`` 才带真实预览行（1—50，默认 10）。"""
    payload = {**view.brief(), "dtypes": view.columns, "description": view.description}
    if view.row_count == 0:
        payload["note"] = "空表，无可分析记录"
    if limit is not None:
        size = check_preview_limit(limit)
        payload.update(rows=rows_as_json(view.frame, size, offset), offset=offset,
                       returned=min(size, max(view.row_count - offset, 0)))
    return payload


def current_version(store, session_id: str, name: str) -> int | None:
    return read_pointer(store, session_id, name)


def list_sources(store, session_id: str) -> list[dict]:
    """会话内各名称当前版本的短视图。``readable`` 按现行授权给出，模型视图只取可读项。"""
    items = []
    for record in list_session_sources(store, session_id):
        readable = read_source_authorization(store, record["source_id"]) is None
        items.append({"ref": source_ref(record["name"], record["version"]), "name": record["name"],
                      "version": record["version"], "filename": record["filename"],
                      "row_count": record["row_count"],
                      "columns": [column["name"] for column in record["columns"]],
                      "readable": readable})
    return items
