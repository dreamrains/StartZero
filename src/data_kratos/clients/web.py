"""最薄 Web：HTTP 适配与操作转发，全部调用应用接口，不持有业务状态。"""

from __future__ import annotations

import json
import re
import socket
import sqlite3
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from time import monotonic
from urllib.parse import parse_qs, quote, unquote, urlsplit

from data_kratos.clients._access import BrowserAccess, EXCHANGE
from data_kratos.clients._web_export import resource, resource_path
from data_kratos.contracts.errors import Conflict, Corrupt, Denied, ExportFailed, Invalid, KratosError, Missing, Unavailable
from data_kratos.read.api import report_export, report_source, report_chart, report_detail, report_list, report_preview, report_table
from data_kratos.runtime.api import delete_report, rename_report, save_report
from data_kratos.read.api import (file_page, pending_card, personal_file_list, personal_file_preview,
                                  projects, read_answer, read_answer_usage, read_run, reproduction_file, request_answer, result_file, result_view,
                                  session_answers, session_events, session_files, session_sources, session_turns, sessions,
                                  source_detail)
from data_kratos.runtime.api import (add_run_input, assign_project, cancel_attempt, cancel_session_attempt,
                                      check_session, confirm_source_description, create_project, delete_answer, delete_personal_version, delete_session, edit_queued_request, fork_session,
                                      get_settings_status, introduce_source, open_session, remove_source_binding,
                                      prioritize_request, remove_project, rename_session, reorder_request, query_source_sqlite, recover_pending_resumes, request_state, resume_confirmation,
                                      revoke_source, select_source_sheet, session_unanswered,
                                      revoke_personal_version, start_request, start_source_import, take_run_input,
                                      set_execution_settings, test_and_save_settings)

_ERROR_STATUS = {Conflict: 409, Denied: 403, Invalid: 400, Unavailable: 404, Missing: 404, ExportFailed: 500}
_ACCESS_DENIED = (403, {"error": "access_denied", "detail": "请从当前本机启动入口进入。"}, {})
_REJECT_BODY_LIMIT = 8192
_REJECT_BODY_TIMEOUT = 0.5

__all__ = ["Web", "serve"]


def json_body(body: bytes) -> dict:
    value = json.loads(body.decode("utf-8")) if body else {}
    if not isinstance(value, dict):
        raise Invalid("请求体须为 JSON 对象")
    return value


def _one(query: dict, name: str, default=None):
    return query[name][0] if name in query else default


class Web:
    def __init__(self, app):
        self.app = app
        self.routes: list[tuple[str, re.Pattern, object, bool]] = []
        self._on("GET", "/api/health", lambda m, q, b: {"ok": True})
        self._on("GET", "/api/settings", lambda m, q, b: get_settings_status(app))
        self._on("POST", "/api/settings/execution", lambda m, q, b: set_execution_settings(app, json_body(b)))
        self._on("GET", "/api/data-location", lambda m, q, b: app.location_status())
        self._on("POST", "/api/data-location", lambda m, q, b: app.move_data(json_body(b)))
        self._on("POST", "/api/data-location/cleanup", lambda m, q, b: app.cleanup_data_copy(json_body(b)))
        self._on("GET", "/api/sessions/{session_id}/answers/{answer_id}/report-preview",
                 lambda m, q, b: report_preview(app, m["session_id"], m["answer_id"]))
        self._on("POST", "/api/reports", lambda m, q, b: save_report(app, json_body(b)))
        self._on("GET", "/api/reports", lambda m, q, b: report_list(app, _one(q, "q", "")))
        self._on("GET", "/api/reports/{report_id}", lambda m, q, b: report_detail(app, m["report_id"]))
        self._on("POST", "/api/reports/{report_id}/rename",
                 lambda m, q, b: rename_report(app, m["report_id"], json_body(b).get("title")))
        self._on("POST", "/api/reports/{report_id}/delete", lambda m, q, b: delete_report(app, m["report_id"]))
        self._on("GET", "/api/reports/{report_id}/exports/{fmt}",
                 lambda m, q, b: _attachment(report_export(app, m["report_id"], m["fmt"])))
        self._on("GET", "/api/reports/{report_id}/sources/{source_id}",
                 lambda m, q, b: report_source(app, m["report_id"], m["source_id"]))
        self._on("GET", "/api/reports/{report_id}/tables/{ref}",
                 lambda m, q, b: report_table(app, m["report_id"], m["ref"], _file_integer(q, "offset", 0),
                                               _file_integer(q, "limit", 50)))
        self._on("GET", "/api/reports/{report_id}/charts/{ref}",
                 lambda m, q, b: _attachment(report_chart(app, m["report_id"], m["ref"])))
        self._on("GET", "/api/personal-files", lambda m, q, b: personal_file_list(app))
        self._on("GET", "/api/personal-files/{file_id}/versions/{file_version_id}/preview",
                 lambda m, q, b: personal_file_preview(app, m["file_id"], m["file_version_id"], _one(q, "worksheet"), _limit(q)))
        self._on("POST", "/api/sessions/{session_id}/answers/{answer_id}/delete",
                 lambda m, q, b: delete_answer(app, m["session_id"], m["answer_id"]))
        self._on("POST", "/api/personal-files/{file_id}/versions/{file_version_id}/delete",
                 lambda m, q, b: delete_personal_version(app, m["file_id"], m["file_version_id"], json_body(b).get("command_id")))
        self._on("POST", "/api/personal-files/{file_id}/versions/{file_version_id}/revoke",
                 lambda m, q, b: revoke_personal_version(app, m["file_id"], m["file_version_id"], json_body(b).get("command_id")))
        self._on("POST", "/api/settings/test-and-save", lambda m, q, b: _settings_save(app, b))
        self._on("GET", "/api/sessions", lambda m, q, b: sessions(app))
        self._on("POST", "/api/sessions", lambda m, q, b: _new_session(app, json_body(b)))
        self._on("GET", "/api/projects", lambda m, q, b: projects(app))
        self._on("POST", "/api/projects", lambda m, q, b: _create_project(app, b))
        self._on("POST", "/api/projects/{project_id}/remove",
                 lambda m, q, b: remove_project(app, json_body(b).get("command_id"), m["project_id"]))
        self._on("POST", "/api/sessions/{session_id}/rename",
                 lambda m, q, b: rename_session(app, m["session_id"], json_body(b).get("title")))
        self._on("POST", "/api/sessions/{session_id}/project",
                 lambda m, q, b: _assign_project(app, m["session_id"], b))
        self._on("POST", "/api/sessions/{session_id}/branches",
                 lambda m, q, b: _fork(app, m["session_id"], json_body(b)), deleted_ok=True)
        self._on("POST", "/api/sessions/{session_id}/delete",
                 lambda m, q, b: delete_session(app, m["session_id"]), deleted_ok=True)
        self._on("GET", "/api/sessions/{session_id}/turns", lambda m, q, b: session_turns(app, m["session_id"]))
        self._on("POST", "/api/sessions/{session_id}/sources",
                 lambda m, q, b: start_source_import(app, m["session_id"], _one(q, "filename", "upload.csv"), b,
                                                    _one(q, "command_id"), encoding=_one(q, "encoding"),
                                                    delimiter=_one(q, "delimiter")))
        self._on("POST", "/api/sessions/{session_id}/source-bindings",
                 lambda m, q, b: introduce_source(app, m["session_id"], json_body(b)))
        self._on("POST", "/api/sessions/{session_id}/source-bindings/{source_id}/remove",
                 lambda m, q, b: remove_source_binding(app, m["session_id"], m["source_id"], json_body(b).get("command_id")))
        self._on("POST", "/api/sessions/{session_id}/source-imports/{ticket_id}/select",
                 lambda m, q, b: select_source_sheet(app, m["session_id"], m["ticket_id"],
                                                    json_body(b).get("worksheet")))
        self._on("GET", "/api/sessions/{session_id}/sources", lambda m, q, b: session_sources(app, m["session_id"]))
        self._on("GET", "/api/sessions/{session_id}/sources/{ref}",
                 lambda m, q, b: source_detail(app, m["session_id"], m["ref"], _limit(q), _after(q)))
        self._on("POST", "/api/sessions/{session_id}/sources/{ref}/query",
                 lambda m, q, b: query_source_sqlite(app, m["session_id"], m["ref"], json_body(b)))
        self._on("POST", "/api/sessions/{session_id}/sources/{ref}/description",
                 lambda m, q, b: confirm_source_description(app, m["session_id"], m["ref"],
                                                            json_body(b).get("expected_revision", 0), json_body(b)))
        self._on("POST", "/api/sessions/{session_id}/sources/{ref}/revoke",
                 lambda m, q, b: revoke_source(app, m["session_id"], m["ref"]))
        self._on("POST", "/api/sessions/{session_id}/sources/{name}/replace",
                 lambda m, q, b: _replace(app, m, q, b))
        self._on("GET", "/api/sessions/{session_id}/files",
                 lambda m, q, b: session_files(app, m["session_id"], _one(q, "pattern", "*"), _file_integer(q, "limit")))
        self._on("GET", "/api/sessions/{session_id}/files/page",
                 lambda m, q, b: file_page(app, m["session_id"], _one(q, "ref"), _file_integer(q, "offset", 0),
                                           _file_integer(q, "max_chars", 2000), _one(q, "expected_sha256")))
        self._on("GET", "/api/sessions/{session_id}/results/{ref}/files/{fmt}",
                 lambda m, q, b: _download(app, m, q))
        self._on("GET", "/api/sessions/{session_id}/results/{ref}",
                 lambda m, q, b: result_view(app, m["session_id"], m["ref"], _after(q), _limit(q)))
        self._on("GET", "/api/sessions/{session_id}/answers/{answer_id}/reproduction",
                 lambda m, q, b: _attachment(reproduction_file(app, m["session_id"], m["answer_id"],
                                                                  q.get("ref"), _one(q, "files") == "1")))
        self._on("GET", "/api/sessions/{session_id}/answers/{answer_id}/usage",
                 lambda m, q, b: read_answer_usage(app, m["session_id"], m["answer_id"]))
        self._on("POST", "/api/sessions/{session_id}/requests", lambda m, q, b: _ask(app, m["session_id"], b))
        self._on("GET", "/api/sessions/{session_id}/requests", lambda m, q, b: session_unanswered(app, m["session_id"]))
        self._on("GET", "/api/requests/{request_id}", lambda m, q, b: _state(app, m["request_id"]))
        self._on("POST", "/api/sessions/{session_id}/cards/{card_id}/answer",
                 lambda m, q, b: _card_answer(app, m, b))
        self._on("GET", "/api/requests/{request_id}/answer", lambda m, q, b: _answer(app, q, m["request_id"]))
        self._on("GET", "/api/runs/{attempt_id}", lambda m, q, b: read_run(app, m["attempt_id"]))
        self._on("POST", "/api/sessions/{session_id}/runs/{attempt_id}/inputs",
                 lambda m, q, b: _run_input(app, m, json_body(b)))
        self._on("POST", "/api/sessions/{session_id}/runs/{attempt_id}/inputs/{input_id}/retrieve",
                 lambda m, q, b: take_run_input(app, m["session_id"], m["attempt_id"], m["input_id"]))
        self._on("POST", "/api/sessions/{session_id}/runs/{attempt_id}/edit",
                 lambda m, q, b: _edit_run(app, m, json_body(b)))
        self._on("POST", "/api/sessions/{session_id}/runs/{attempt_id}/reorder",
                 lambda m, q, b: _reorder_run(app, m, json_body(b)))
        self._on("POST", "/api/sessions/{session_id}/runs/{attempt_id}/priority",
                 lambda m, q, b: prioritize_request(app, m["session_id"], m["attempt_id"], json_body(b).get("command_id")))
        self._on("POST", "/api/sessions/{session_id}/runs/{attempt_id}/cancel",
                 lambda m, q, b: cancel_session_attempt(app, m["session_id"], m["attempt_id"]))
        self._on("POST", "/api/attempts/{attempt_id}/cancel", lambda m, q, b: cancel_attempt(app, m["attempt_id"]))
        self._on("GET", "/api/sessions/{session_id}/answers",
                 lambda m, q, b: session_answers(app, m["session_id"]))
        self._on("GET", "/api/sessions/{session_id}/answers/{answer_id}",
                 lambda m, q, b: read_answer(app, m["session_id"], m["answer_id"]))
        self._on("GET", "/api/sessions/{session_id}/events",
                 lambda m, q, b: session_events(app, m["session_id"], _after(q)))
        self._on("GET", "/", lambda m, q, b: _index())

    def _on(self, method: str, pattern: str, fn, *, deleted_ok: bool = False) -> None:
        self.routes.append((method, re.compile("^" + re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", pattern) + "$"), fn, deleted_ok))

    def handle(self, method: str, path: str, query: dict, body: bytes):
        if method == "GET" and resource_path(path):
            return resource(path)
        for verb, pattern, fn, deleted_ok in self.routes:
            match = pattern.match(path)
            if match is None or verb != method:
                continue
            try:
                route = match.groupdict()
                if "session_id" in route and not deleted_ok:
                    check_session(self.app, route["session_id"])
                result = fn(route, query, body)
            except sqlite3.Error:
                if method == "GET" and (path.endswith("/turns") or "answer_id" in route or "request_id" in route):
                    return _unconfirmed()
                raise
            except KratosError as error:
                detail = {"error": type(error).__name__, "detail": str(error)}
                if getattr(error, "reason", None):
                    detail["reason"] = error.reason
                if isinstance(error, Invalid) and error.message_args:
                    detail["message_args"] = error.message_args
                return _ERROR_STATUS.get(type(error), 400), detail, {}
            except (ValueError, KeyError) as error:
                return 400, {"error": "bad_request", "detail": str(error)}, {}
            if isinstance(result, tuple):
                return result
            return 200, result, {}
        return 404, {"error": "not_found", "detail": f"{method} {path}"}, {}

    def listen(self, port: int = 0):
        server = _Server(self, port)
        recover_pending_resumes(self.app)
        return server, server.server_address[1]


def _fork(app, session_id: str, payload: dict):
    return fork_session(app, session_id, payload.get("command_id"), payload.get("answer_id"), payload.get("include_answer"))


def _run_input(app, route: dict, payload: dict):
    return add_run_input(app, route["session_id"], route["attempt_id"], payload.get("input_id"), payload.get("text"))


def _reorder_run(app, route: dict, payload: dict):
    return reorder_request(app, route["session_id"], route["attempt_id"], payload.get("command_id"),
                           payload.get("expected"), payload.get("position"))


def _edit_run(app, route: dict, payload: dict):
    return edit_queued_request(app, route["session_id"], route["attempt_id"],
                               payload.get("expected_question"), payload.get("question"))


def _limit(query: dict) -> int | None:
    raw = _one(query, "limit")
    if raw is None:
        return 10
    if not raw.lstrip("-").isdigit():
        raise Invalid(f"预览行数须为整数，收到 {raw!r}", ["limit"])
    return int(raw)


def _file_integer(query: dict, name: str, default=None):
    raw = _one(query, name)
    if raw is None:
        return default
    if not raw.isascii() or not raw.isdecimal():
        raise Invalid(f"{name} 须为整数", [name])
    return int(raw)


def _attachment(file: dict, inline: bool = False):
    disposition = "inline" if inline else "attachment"
    return 200, file["data"], {"Content-Type": file["media_type"],
                               "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(file['filename'])}"}


def _download(app, match, query):
    try:
        file = result_file(app, match["session_id"], match["ref"], match["fmt"], _one(query, "answer_id"))
    except Corrupt as error:
        return 409, {"error": type(error).__name__, "detail": str(error)}, {}
    return _attachment(file, _one(query, "inline") == "1")


def _settings_save(app, body: bytes) -> dict:
    ok, message, status = test_and_save_settings(app, json_body(body))
    return (200 if ok else 400), {"ok": ok, "message": message, "settings": status}, {}


def _create_project(app, data: bytes) -> dict:
    body = json_body(data)
    return create_project(app, body.get("command_id"), body.get("name"))


def _new_session(app, body: dict) -> dict:
    return {"session_id": open_session(app, body.get("project_id"), body.get("command_id"))}


def _assign_project(app, session_id: str, data: bytes) -> dict:
    body = json_body(data)
    if "project_id" not in body or "expected_project_id" not in body:
        raise Invalid("项目调整需要当前归属及目标项目", ["project_id", "expected_project_id"])
    return assign_project(app, session_id, body.get("command_id"), body["project_id"], body["expected_project_id"])


def _replace(app, match, query, data):
    raw = _one(query, "expected_version")
    if raw is not None and (not raw.isdecimal() or int(raw) < 1):
        raise Invalid("预期源版本须为正整数", ["expected_version"])
    return start_source_import(app, match["session_id"], _one(query, "filename", match["name"] + ".csv"),
                               data, _one(query, "command_id"), replace_name=match["name"],
                               expected_version=int(raw) if raw is not None else None,
                               encoding=_one(query, "encoding"), delimiter=_one(query, "delimiter"))


def _ask(app, session_id: str, body: bytes) -> dict:
    """提交原问后立即返回请求与尝试身份；正文、进度和正式答复都按身份读回。"""
    payload = json_body(body)
    question = payload.get("question")
    if not isinstance(question, str) or not question.strip():
        raise Invalid("question 不能为空", ["question"])
    attachments = payload.get("attachments") or []
    if not isinstance(attachments, list):
        raise Invalid("attachments 须为列表", ["attachments"])
    request_id = payload.get("request_id")
    if request_id is not None and not isinstance(request_id, str):
        raise Invalid("request_id 须为字符串", ["request_id"])
    return start_request(app, session_id, question, attachments, request_id)


def _unconfirmed():
    # Keep the request locator on the client until a real status can be read.
    return 503, {"error": "Unavailable", "reason": "commit_unconfirmed", "detail": "运行结果暂时无法查询。"}, {}


def _state(app, request_id: str):
    """请求状态；仍在待答时一并给出卡的公开内容，断线或刷新后从这里恢复待答。"""
    state = request_state(app, request_id)
    if state["state"] == "unknown":
        return _unconfirmed()
    awaiting = state.get("attempt_id") and state["state"] == "awaiting_confirmation"
    return {**state, "card": pending_card(app, state["attempt_id"]) if awaiting else None}


def _card_answer(app, match: dict, body: bytes) -> dict:
    payload = json_body(body)
    return resume_confirmation(app, match["session_id"], match["card_id"], payload.get("answers"),
                                payload.get("adopt_current", False))


def _answer(app, query: dict, request_id: str) -> dict:
    session_id = _one(query, "session_id")
    if not session_id:
        raise Invalid("读回正式答复需要 session_id", ["session_id"])
    return {"answer": request_answer(app, session_id, request_id)}


def _after(query: dict) -> int:
    raw = _one(query, "after", "0")
    if not raw.isdigit():
        raise Invalid(f"after 须为非负整数，收到 {raw!r}", ["after"])
    return int(raw)


def _index():
    return resource("/")


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, web: Web, port: int):
        super().__init__(("127.0.0.1", port), _Handler)
        self.web = web
        self.access = BrowserAccess(f"127.0.0.1:{self.server_address[1]}")

    def server_bind(self) -> None:
        if sys.platform == "win32":
            self.allow_reuse_address = False
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def entry_url(self):
        return self.access.entry_url()


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _dispatch(self, method: str) -> None:
        try:
            status, payload, headers = self._response(method)
        except Exception as error:  # 未预期错误如实返回，不伪造成功
            status, payload, headers = 500, {"error": "internal", "detail": type(error).__name__}, {}
        data = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        for name, value in headers.items():
            if name.lower() != "content-type":
                self.send_header(name, value)
        self.send_header("Content-Type", headers.get("Content-Type", "application/json; charset=utf-8"))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        try:
            self.end_headers()
            self.wfile.write(data)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            # A dialog or page can close while a large chart is still streaming.
            self.close_connection = True

    def _response(self, method):
        access = self.server.access
        if self.headers.get_all("Host") != [access.host]:
            return self._reject_unread(method)
        parts = urlsplit(self.path)
        path = unquote(parts.path)
        if path == EXCHANGE:
            if method != "POST" or not access.same_origin(self.headers):
                return self._reject_unread(method)
            try:
                entry = json_body(self._body()).get("entry")
            except (ValueError, Invalid):
                return _ACCESS_DENIED
            token = access.exchange(entry)
            return (200, {"access": token}, {}) if token else _ACCESS_DENIED
        public = method == "GET" and (path in ("/", "/api/health") or resource_path(path))
        if not public and not access.admitted(self.headers):
            return self._reject_unread(method)
        query = parse_qs(parts.query, keep_blank_values=path.endswith(("/files", "/files/page")))
        return self.server.web.handle(method, path, query, self._body())

    def _reject_unread(self, method: str):
        if method == "POST":
            self._discard_small_body()
        return _ACCESS_DENIED

    def _discard_small_body(self) -> None:
        """判定拒绝后丢弃小请求体，避免 Windows 关闭未读连接时丢失 403。"""
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or self.headers.get("Transfer-Encoding") is not None:
            return
        raw = lengths[0].strip(" \t")
        if not raw.isascii() or not raw.isdecimal():
            return
        try:
            remaining = int(raw)
        except ValueError:
            return
        if not 0 < remaining <= _REJECT_BODY_LIMIT:
            return
        timeout = self.connection.gettimeout()
        deadline = monotonic() + _REJECT_BODY_TIMEOUT
        try:
            while remaining:
                wait = deadline - monotonic()
                if wait <= 0:
                    break
                self.connection.settimeout(wait)
                chunk = self.rfile.read1(remaining)
                if not chunk:
                    break
                remaining -= len(chunk)
        except OSError:
            pass  # 超时或对端中断时仍尝试返回既定拒绝响应
        finally:
            self.connection.settimeout(timeout)

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length > 0 else b""

    do_GET = lambda self: self._dispatch("GET")
    do_POST = lambda self: self._dispatch("POST")


def _open_local_browser(address: str) -> None:
    try:
        if webbrowser.open(address):
            return
    except OSError:
        pass
    print("无法打开默认浏览器。请使用控制台中的本机入口。", file=sys.stderr, flush=True)


def _renew_entry(server):
    for _ in sys.stdin:
        print(f"本机入口：{server.entry_url()}", flush=True)


def serve(app, port: int, *, open_browser: bool = False) -> int:
    web = Web(app)
    try:
        server, _ = web.listen(port)
    except (OSError, OverflowError) as error:
        print(f"无法监听本机回环端口 {port}：{error}", file=sys.stderr, flush=True)
        return 1
    address = server.entry_url()
    print(f"data_kratos 已启动：{address}（数据目录 {app.store.root}）", flush=True)
    if sys.stdin.isatty():
        print("需要新的本机入口时，在此按 Enter。", flush=True)
        threading.Thread(target=_renew_entry, args=(server,), daemon=True).start()
    if open_browser:
        threading.Thread(target=_open_local_browser, args=(address,), daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
