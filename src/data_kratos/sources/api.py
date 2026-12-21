"""来源命令：入库、换版、撤权及来源说明确认。版本与指针由同一事务写入。"""

from __future__ import annotations

from pathlib import Path
from hashlib import sha256

from data_kratos.contracts.clock import now
from data_kratos.contracts.codec import encode
from data_kratos.contracts.errors import Conflict, Denied, Invalid, KratosError, Unavailable
from data_kratos.contracts.file_refs import file_ref
from data_kratos.contracts.ids import new_id
from data_kratos.sources import _sqlite, _table
from data_kratos.sources.read_api import check_read_access, inspect_version, resolve_source, table_overview
from data_kratos.storage.api import (begin_sqlite_query, bind_source, bound_source, finish_sqlite_query,
                                     finish_source_import, get_artifact, mark_sqlite_query, migrate_source_files, put_artifact,
                                     read_file_version, remove_binding, revoke_file_version,
                                     read_pointer, read_source, read_source_authorization, read_source_import,
                                     write_source_authorization, write_source_description, write_source_import,
                                     write_source_version)

__all__ = ["upload", "replace_version", "revoke_access", "confirm_description",
           "initialize_files", "start_import", "select_sheet", "introduce", "remove", "revoke_version",
           "query_snapshot"]


def initialize_files(store) -> None:
    if (store.root / "kratos.db").is_file():
        migrate_source_files(store)


def _record(session_id, filename, data, digest, fmt, sheets, parser, worksheet=None):
    if fmt == "sqlite":
        _sqlite.check_file(data)
        columns, row_count, table_info = [], 0, {}
    else:
        frame, table_info = _table.parse_table(data, filename, worksheet, parser)
        columns = _table.column_summary(frame, infer_values=fmt in ("json", "jsonl"))
        for column, label in zip(columns, table_info.get("header", [])):
            column["label"] = label
        row_count = len(frame)
    return {"source_id": new_id("source"), "session_id": session_id, "filename": filename, "sha256": digest,
            "columns": columns, "row_count": row_count, "created_at": now(), "format": fmt,
            "parser": parser,
            "worksheets": sheets, "worksheet": worksheet, "table_info": table_info}


def _register(store, session_id: str, name: str, filename: str, data: bytes, expected_current: int | None):
    """保留旧调用入口的入库及换版行为。"""
    digest = put_artifact(store, data)
    fmt = _table.file_format(filename)
    record = _record(session_id, filename, get_artifact(store, digest, reuse=True), digest, fmt, [], _table.import_parser(fmt))
    record.update(name=name, version=(expected_current or 0) + 1)
    return write_source_version(store, record, expected_current), record


def _brief(record: dict, *, readable: bool = True) -> dict:
    return {"ref": f"source:{record['name']}:v{record['version']}", "name": record["name"],
            "version": record["version"], "filename": record["filename"], "row_count": record["row_count"],
            "columns": [column["name"] for column in record["columns"]], "sha256": record["sha256"],
            "file_id": record["file_id"], "file_version_id": record["file_version_id"],
            **({"file_ref": file_ref("source", record["source_id"])} if record["format"] not in ("sqlite", "xlsx") else {}),
            "format": record["format"], "worksheet": record["worksheet"], "table_info": record["table_info"],
            **(table_overview(record) if readable else {})}


def query_snapshot(store, session_id: str, ref, sql, parameters, name, command_id, *,
                   expected_version=None, max_rows=_sqlite.MAX_ROWS, timeout=_sqlite.MAX_SECONDS,
                   cancelled=None) -> dict:
    """Read one authorized database version and atomically publish the resulting source version."""
    for field, value in (("ref", ref), ("command_id", command_id)):
        _require_identity(value, field)
    if (not isinstance(name, str) or not 1 <= len(name) <= 128
            or name != name.strip() or any(ch in name for ch in ':\\/\x00')):
        raise Invalid("快照名称须为 1—128 个字符，且不含路径或引用分隔符", ["name"], reason="sqlite_snapshot_name")
    if expected_version is not None and (type(expected_version) is not int or expected_version < 1):
        raise Invalid("刷新快照须指定现有快照版号", ["expected_version"])
    _sqlite.query_parameters(sql, parameters, max_rows, timeout)
    parent = resolve_source(store, session_id, ref)
    source_id = parent["source_id"]
    check_read_access(store, session_id, source_id)
    if parent["format"] != "sqlite":
        raise Unavailable("此来源不是受支持的 SQLite 数据库")
    inputs = {"session_id": session_id, "source_id": source_id, "name": name, "sql": sql,
              "parameters": parameters, "expected_version": expected_version, "max_rows": max_rows, "timeout": timeout}
    prior = begin_sqlite_query(store, command_id, inputs, source_id, expected_version)
    if prior is not None:
        return _snapshot_page(store, session_id, prior)

    def stopped():
        return bool(cancelled and cancelled()) or read_source_authorization(store, source_id) is not None

    try:
        data = get_artifact(store, parent["sha256"])
        _sqlite.check_file(data)
        started = now()
        output = _sqlite.read(data, sql, parameters, max_rows, timeout, stopped,
                              lambda: mark_sqlite_query(store, command_id))
        query = {"command_id": command_id, "database_ref": f"source:{parent['name']}:v{parent['version']}",
                 "database_sha256": parent["sha256"], "sql": sql, "parameters": parameters,
                 "started_at": started, "finished_at": now(), "engine": output.pop("engine"),
                 "limits": output.pop("limits"), "scope": "仅证明本次查询返回的范围"}
        blob = encode({**output, "query": query})
        digest = put_artifact(store, blob)
        record = _record(session_id, f"{name}.json", blob, digest, "sqlite-snapshot", [], _sqlite.SNAPSHOT_PARSER)
        record.update(name=name, version=(expected_version or 0) + 1)
        finish_sqlite_query(store, command_id, record, expected_version, stopped)
    except Exception as error:
        detail = str(error) if isinstance(error, KratosError) else "查询快照未能保存"
        mark_sqlite_query(store, command_id, detail)
        check_read_access(store, session_id, source_id)
        if isinstance(error, KratosError):
            raise
        raise Unavailable(detail) from error
    return _snapshot_page(store, session_id, record)


def _snapshot_page(store, session_id, record) -> dict:
    snapshot, source_id = inspect_version(store, session_id, _brief(record)["ref"], 10)
    return {**snapshot, "source_id": source_id}


def start_import(store, session_id: str, filename: str, data: bytes, command_id: str | None = None, *,
                 replace_name: str | None = None, expected_version: int | None = None,
                 encoding: str | None = None, delimiter: str | None = None) -> dict:
    """创建会话导入票据。单一工作表直接完成，多工作表等用户明确选择。"""
    name = Path(filename).stem
    if not name:
        raise Invalid("文件名不能为空", ["filename"], reason="import_filename")
    fmt = _table.file_format(filename)
    parser = _table.import_parser(fmt, encoding, delimiter)
    signature = {"filename": filename, "sha256": sha256(data).hexdigest(),
                 "replace_name": replace_name, "expected_version": expected_version}
    ticket_id = command_id or new_id("source_import")
    try:
        prior = read_source_import(store, session_id, ticket_id)
    except Unavailable:
        prior = None
    if prior is not None:
        parser_changed = (prior["parser"] != parser if "parser" in prior else
                          encoding is not None or delimiter is not None)
        if parser_changed or any(prior[key] != value for key, value in signature.items()):
            raise Conflict("导入命令已用不同内容登记", "command_id", reason="import_command_conflict")
        return _import_result(store, session_id, prior)
    put_artifact(store, data)
    sheets = _table.worksheets(data, filename)
    payload = {**signature, "name": name, "format": fmt, "worksheets": sheets, "parser": parser}
    write_source_import(store, session_id, ticket_id, payload)
    return _import_result(store, session_id, read_source_import(store, session_id, ticket_id))


def _import_result(store, session_id, ticket):
    if ticket["result_source_id"] is not None:
        source_id = ticket["result_source_id"]
        return _brief(read_source(store, source_id), readable=read_source_authorization(store, source_id) is None)
    sheets = ticket["worksheets"]
    if len(sheets) > 1:
        return {"status": "needs_sheet", "ticket_id": ticket["ticket_id"], "filename": ticket["filename"],
                "worksheets": sheets}
    return select_sheet(store, session_id, ticket["ticket_id"], sheets[0] if sheets else None)


def select_sheet(store, session_id: str, ticket_id: str, worksheet: str | None) -> dict:
    ticket = read_source_import(store, session_id, ticket_id)
    sheets = ticket["worksheets"]
    if (sheets and worksheet not in sheets) or (not sheets and worksheet is not None):
        raise Invalid("工作表不在此工作簿的可用列表中", ["worksheet"], reason="import_sheet_choice")
    if ticket["result_source_id"] is not None:
        existing = read_source(store, ticket["result_source_id"])
        if existing["worksheet"] != worksheet:
            raise Conflict("此导入票据已选定其他工作表", reason="import_sheet_selected")
        return _brief(existing, readable=read_source_authorization(store, existing["source_id"]) is None)
    data = get_artifact(store, ticket["sha256"], reuse=True)
    fmt = ticket["format"]
    parser = ticket.get("parser") or ("delimited@2" if fmt in _table.DEFAULT_DELIMITER else _table.PARSERS[fmt])
    record = _record(session_id, ticket["filename"], data, ticket["sha256"], fmt, sheets, parser, worksheet)
    return _brief(finish_source_import(store, session_id, ticket_id, record))


def upload(store, session_id: str, filename: str, data: bytes) -> dict:
    """兼容旧的同名分隔文件调用。其他格式按明确导入命令结算。"""
    if _table.file_format(filename) not in ("csv", "tsv"):
        return start_import(store, session_id, filename, data)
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
    if _table.file_format(filename) not in ("csv", "tsv"):
        return start_import(store, session_id, filename, data, replace_name=name, expected_version=expected_version)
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


def _require_identity(value, field):
    if not isinstance(value, str) or not value.strip():
        raise Invalid("需要非空身份", [field])


def introduce(store, session_id, file_id, file_version_id, worksheet, command_id) -> dict:
    """Materialize the selected sheet of an exact personal file version in the target session."""
    _require_identity(file_id, "file_id")
    _require_identity(file_version_id, "file_version_id")
    _require_identity(command_id, "command_id")
    if worksheet is not None:
        _require_identity(worksheet, "worksheet")
    inputs = {"action": "introduce", "session_id": session_id, "file_id": file_id,
              "file_version_id": file_version_id, "worksheet": worksheet}
    record = bound_source(store, command_id, inputs)
    if record is None:
        version = read_file_version(store, file_id, file_version_id)
        if not version:
            raise Unavailable("没有这个原件版本")
        if version["revoked"]:
            raise Denied("revoked", "文件版本已撤销读取")
        sheets = version["worksheets"]
        if (sheets and worksheet not in sheets) or (not sheets and worksheet is not None):
            raise Invalid("工作表须属于该文件版本", ["worksheet"])
        data = get_artifact(store, version["sha256"])
        record = _record(session_id, version["filename"], data, version["sha256"], version["format"],
                         sheets, version["parser"], worksheet)
        record.update(name=Path(version["filename"]).stem, version=1, file_id=file_id, file_version_id=file_version_id)
        record = bind_source(store, command_id, inputs, record)
    readable = read_source_authorization(store, record["source_id"]) is None
    return {**_brief(record, readable=readable), "source_id": record["source_id"], "readable": readable}


def remove(store, session_id, source_id, command_id) -> dict:
    _require_identity(source_id, "source_id")
    _require_identity(command_id, "command_id")
    return remove_binding(store, command_id, session_id, source_id)


def revoke_version(store, file_id, file_version_id, command_id, *, delete=False) -> dict:
    _require_identity(command_id, "command_id")
    return revoke_file_version(store, command_id, file_id, file_version_id, delete=delete)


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
        raise Conflict("说明已被并发修改，请重新打开后核对", reason="description_changed")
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
