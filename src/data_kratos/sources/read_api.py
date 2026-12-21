"""来源只读口：按主体与确切版本给有效授权、真实输入及已确认说明。主体就是所属会话。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from data_kratos.contracts.errors import Corrupt, Denied, Invalid, Missing, Unavailable
from data_kratos.contracts.codec import TABLE_JSON_FORMAT, encode
from data_kratos.contracts.file_refs import file_ref, logical_path
from data_kratos.contracts.ids import parse_ref, source_ref
from data_kratos.sources._table import (check_preview_limit, column_summary, declared_encoding,
                                        parse_table, rows_as_json)
from data_kratos.storage.api import (exact_source_binding, get_artifact, get_artifact_text, list_personal_files, list_session_sources, read_file_version,
                                     read_pointer, read_source, read_source_authorization, read_source_description,
                                     read_source_import, read_source_version)

__all__ = ["SourceView", "resolve_source", "check_read_access", "read_version", "inspect_version", "current_version",
           "table_overview", "definition_hint", "current_description",
           "detail", "list_sources", "personal_files", "preview_file_version", "read_source_file", "upload_source_id",
           "reproduction_source"]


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
    frame: pd.DataFrame | None
    file_id: str | None = None
    file_version_id: str | None = None
    worksheet: str | None = None
    table_info: dict | None = None
    format: str | None = None

    @property
    def ref(self) -> str:
        return source_ref(self.name, self.version)

    def brief(self) -> dict:
        return {"ref": self.ref, "name": self.name, "version": self.version, "filename": self.filename,
                "row_count": self.row_count, "columns": [column["name"] for column in self.columns],
                "sha256": self.sha256, "file_id": self.file_id, "file_version_id": self.file_version_id,
                "worksheet": self.worksheet, "table_info": self.table_info or {}, "format": self.format}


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
    _require_read_access(store, session_id, record)
    return record


def _require_read_access(store, session_id: str, record: dict) -> None:
    if record["session_id"] != session_id:
        raise Denied("other_session", "该来源属于其他会话")
    denied = read_source_authorization(store, record["source_id"])
    if denied and denied.get("deleted"):
        raise Denied("source_deleted", "源文件已删除")
    if denied:
        raise Denied("revoked", f"来源 {record['name']} v{record['version']} 已撤销读取")


def read_version(store, session_id: str, ref: str, *, adopted: dict | None = None) -> SourceView:
    return _read_version(store, session_id, ref, _full_input, adopted=adopted)


def inspect_version(store, session_id: str, ref: str, limit: int | None = None, offset: int = 0, *, columns=None) -> tuple[dict, str]:
    """读登记的元信息或一页真实行，每次检查确切源版授权及原件状态，变更则重核摘要。"""
    if columns is not None and limit is None:
        limit = 10
    view = _read_version(store, session_id, ref, _preview_input if limit is not None else None)
    page = detail(view, limit, offset, columns=columns)
    check_read_access(store, session_id, view.source_id)
    return page, view.source_id


def _read_version(store, session_id: str, ref: str, load, *, adopted: dict | None = None) -> SourceView:
    record = resolve_source(store, session_id, ref)
    _require_read_access(store, session_id, record)
    data = get_artifact(store, record["sha256"], reuse=True)
    frame = load(data, record) if load is not None else None
    source_id = record["source_id"]
    if adopted is not None and source_id in adopted:
        revision = adopted[source_id]
        description = read_source_description(store, source_id, revision) if revision is not None else None
    else:
        description = read_source_description(store, source_id)
    return SourceView(record["source_id"], record["session_id"], record["name"], record["version"],
                      record["filename"], record["sha256"], record["row_count"], record["columns"],
                      description, frame, record["file_id"],
                      record["file_version_id"], record["worksheet"], record["table_info"], record["format"])


def _full_input(data: bytes, record: dict) -> pd.DataFrame:
    return parse_table(data, record["filename"], record["worksheet"], record["parser"])[0]


def _preview_input(data: bytes, record: dict) -> pd.DataFrame | None:
    if record["format"] == "sqlite":
        return None
    return _full_input(data, record)


def upload_source_id(store, session_id: str, ticket_id: str) -> str:
    ticket = read_source_import(store, session_id, ticket_id)
    source_id = ticket["result_source_id"]
    if source_id is None:
        if ticket["format"] == "xlsx":
            raise Invalid("Excel 原件为二进制，请先选择工作表并使用预览", ["ref"])
        raise Unavailable("上传票据尚无可读取的登记文件")
    return source_id


def read_source_file(store, session_id: str, source_id: str, *, text: bool = False) -> tuple[dict, bytes | tuple[str, int]]:
    record = check_read_access(store, session_id, source_id)
    if record["format"] == "sqlite":
        raise Invalid("SQLite 数据库为二进制，请先执行只读查询", ["ref"])
    if Path(record["filename"]).suffix.lower() == ".xlsx":
        raise Invalid("Excel 原件为二进制，请使用工作表预览或合法下载", ["ref"])
    logical_path(record["filename"], "ref")
    if text and declared_encoding(record["parser"]) == "gb18030":
        raw = get_artifact(store, record["sha256"])
        try:
            data = raw.decode("gb18030"), len(raw)
        except UnicodeDecodeError as error:
            raise Invalid("登记文件不能按已确认的 GB18030 编码读取", ["ref"]) from error
    else:
        read = get_artifact_text if text else get_artifact
        data = read(store, record["sha256"])
    check_read_access(store, session_id, source_id)
    return record, data


def reproduction_source(store, session_id: str, source_id: str) -> tuple[dict, bytes, str, str]:
    """Return the exact authorized original, or the selected sheet rather than a whole workbook."""
    record = read_source(store, source_id)
    if record is None:
        raise Unavailable(f"来源版不存在：{source_id}")
    _require_read_access(store, record["session_id"], record)
    binding = record if record["session_id"] == session_id else exact_source_binding(store, session_id, record)
    if binding is None:
        raise Denied("other_session", "当前会话未引入该精确来源版")
    if record["format"] != "xlsx":
        _, data = read_source_file(store, session_id, binding["source_id"])
        representation = "original"
    else:
        view = read_version(store, session_id, source_ref(binding["name"], binding["version"]))
        data = encode({"format": TABLE_JSON_FORMAT, "columns": list(view.frame.columns),
                       "rows": rows_as_json(view.frame), "worksheet": view.worksheet})
        check_read_access(store, session_id, binding["source_id"])
        representation = "worksheet"
    return record, data, representation, binding["source_id"]


def detail(view: SourceView, limit: int | None = None, offset: int = 0, *, columns=None) -> dict:
    """来源详情，以及选定位置的真实预览行。"""
    if type(offset) is not int or offset < 0:
        raise Invalid("offset 须为非负整数", ["offset"])
    payload = {**view.brief(), "dtypes": view.columns, "description": view.description}
    if columns is not None:
        if view.format == "sqlite":
            raise Invalid("请先查询 SQLite，再从查询快照选择预览列", ["columns"])
        available = payload["columns"]
        if (not isinstance(columns, list) or not columns or not all(isinstance(c, str) for c in columns)
                or len(set(columns)) != len(columns) or not set(columns) <= set(available)):
            raise Invalid("columns 须为本版不重复的执行列名列表，省略 columns 可查全部列", ["columns"])
        # Retain the complete description and layout warnings, including
        # cross-column constraints. Only the preview cells are projected.
        fields = {f["name"]: {**f, "position_1based": i} for i, f in enumerate(view.columns, 1)}
        if view.frame is not None and (header := view.frame.attrs.get("original_header")):
            for name, label in zip(available, header, strict=True):
                fields[name]["label"] = label
        payload.update(available_columns=available, columns=columns, dtypes=[fields[c] for c in columns])
    if view.format == "sqlite":
        return {**payload, "note": "SQLite 数据库，执行查询后可查看快照", "rows": [], "returned": 0}
    if Path(view.filename).suffix.lower() != ".xlsx":
        payload["file_ref"] = file_ref("source", view.source_id)
    if view.row_count == 0:
        payload["note"] = "空表，无可分析记录"
    if limit is not None:
        assert view.frame is not None
        size = check_preview_limit(limit)
        page = _preview(view.frame, size, offset, columns)
        end = offset + page["returned"]
        payload.update(page, offset=offset, next_offset=end if end < view.row_count else None)
    return payload


def _preview(frame: pd.DataFrame, size: int, offset: int = 0, columns=None) -> dict:
    if columns is None:
        rows = rows_as_json(frame, size, offset)
    else:
        rows = rows_as_json(frame.iloc[offset:offset + size].loc[:, columns])
    page = {"rows": rows, "requested": size, "returned": len(rows)}
    if pending := frame.attrs.get("rate_exclusions"):
        page["unscaled_rows_1based"] = {c: [i for i in positions if offset < i <= offset + len(rows)]
                                        for c, positions in pending.items() if columns is None or c in columns}
    if "line_numbers" in frame.attrs:
        page["line_numbers"] = frame.attrs["line_numbers"][offset:offset + size]
    return page


def current_version(store, session_id: str, name: str) -> int | None:
    return read_pointer(store, session_id, name)


def table_overview(record: dict) -> dict:
    """Use import statistics only. The blank count follows the source parser."""
    if record["format"] in ("sqlite", "sqlite-snapshot"):
        return {}
    rows = record["row_count"]
    columns = record["columns"]
    blanks = [{"column": c["name"], "count": rows - c["non_null"]} for c in columns
              if type(c.get("non_null")) is int and 0 <= c["non_null"] < rows]
    info = record.get("table_info") or {}
    formulas = info.get("missing_formula_caches")
    layout = info.get("layout") or {}
    # An arithmetic coincidence inside the sample (e.g. consecutive IDs) is
    # still inspectable. On its own it is not a table boundary.
    check_layout = bool(formulas or layout.keys() - {"scope", "sum_matches", "coordinate_scope", "merges_unchecked"}) or any(
        row == rows for row, _ in layout.get("sum_matches", ()))
    formats = [c["name"] for c in columns if c.get("number_format_choice")]
    return {"overview": {"blanks": blanks, **({"check_layout": True} if check_layout else {}),
                         **({"number_format_choice": formats} if formats else {}),
                         **({"missing_formula_caches": formulas} if formulas else {})}}


def current_description(store, session_id: str, source_id: str) -> dict | None:
    """Check a bound source revision without opening the file or its rows."""
    check_read_access(store, session_id, source_id)
    return read_source_description(store, source_id)


def definition_hint(store, session_id: str, source_id: str, revision: int) -> dict:
    """Never open source bytes or truncate a definition into a different rule."""
    check_read_access(store, session_id, source_id)
    desc = read_source_description(store, source_id, revision)
    hint = {}
    if desc:
        if desc.get("grain") and len(desc["grain"]) <= 100:
            hint["grain"] = desc["grain"]
        columns = desc.get("columns", {})
        if columns and len(columns) <= 4 and len(str(columns)) <= 360:
            hint["columns"] = columns
    return hint


def list_sources(store, session_id: str) -> list[dict]:
    """会话内各名称当前版本的短视图。``readable`` 按现行授权给出，模型视图只取可读项。"""
    items = []
    for record in list_session_sources(store, session_id):
        readable = read_source_authorization(store, record["source_id"]) is None
        items.append({"ref": source_ref(record["name"], record["version"]), "source_id": record["source_id"], "name": record["name"],
                      "version": record["version"], "filename": record["filename"],
                      "row_count": record["row_count"],
                      "columns": [column["name"] for column in record["columns"]],
                      "readable": readable, "format": record["format"], "file_id": record["file_id"],
                      "file_version_id": record["file_version_id"], "worksheet": record["worksheet"],
                      **({"description_revision": record["description_revision"]}
                         if readable and record.get("description_revision") else {}),
                      **(table_overview(record) if readable else {})})
    return items


def personal_files(store) -> list[dict]:
    """当前本机数据目录中的个人文件及精确版本，保留原件的真实可读状态。"""
    files = list_personal_files(store)
    checked = {}
    for item in files:
        for version in item["versions"]:
            if version.get("deleted"):
                version["status"] = "deleted"
                continue
            if version["revoked"]:
                version["status"] = "revoked"
                continue
            digest = version["sha256"]
            if digest not in checked:
                try:
                    get_artifact(store, digest)
                    checked[digest] = "available"
                except Missing:
                    checked[digest] = "missing"
                except Corrupt:
                    checked[digest] = "corrupt"
            version["status"] = checked[digest]
    return files


def preview_file_version(store, file_id: str, file_version_id: str, worksheet: str | None = None,
                         limit: int = 10) -> dict:
    size = check_preview_limit(limit)
    version = _readable_file_version(store, file_id, file_version_id)
    if version["format"] == "sqlite":
        get_artifact(store, version["sha256"])
        _readable_file_version(store, file_id, file_version_id)
        return {"file_id": file_id, "file_version_id": file_version_id, "sha256": version["sha256"],
                "worksheet": None, "table_info": {}, "columns": [], "rows": [], "row_count": 0,
                "returned": 0, "note": "将数据库引入会话后执行只读查询"}
    sheets = version["worksheets"]
    if worksheet is None and len(sheets) == 1:
        worksheet = sheets[0]
    if (sheets and worksheet not in sheets) or (not sheets and worksheet is not None):
        raise Invalid("请提供该文件版本的工作表", ["worksheet"])
    frame, table_info = parse_table(get_artifact(store, version["sha256"], reuse=True), version["filename"], worksheet, version["parser"])
    columns = column_summary(frame, infer_values=version["format"] in ("json", "jsonl"))
    result = {"file_id": file_id, "file_version_id": file_version_id, "sha256": version["sha256"],
              "worksheet": worksheet, "table_info": table_info, "columns": columns,
              "row_count": len(frame), **_preview(frame, size)}
    if frame.empty:
        result["note"] = "空表，无可分析记录"
    _readable_file_version(store, file_id, file_version_id)
    return result


def _readable_file_version(store, file_id: str, file_version_id: str) -> dict:
    version = read_file_version(store, file_id, file_version_id)
    if version is None:
        raise Unavailable("没有这个文件版本")
    if version.get("deleted"):
        raise Denied("source_deleted", "源文件已删除")
    if version["revoked"]:
        raise Denied("revoked", "文件版本已撤销读取")
    return version
