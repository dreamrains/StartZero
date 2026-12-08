"""应用组装与启动入口。业务包不反向导入这里。"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

from data_kratos.analysis.api import catalog, signature
from data_kratos.contracts.codec import encode
from data_kratos.contracts.errors import KratosError
from data_kratos.llm.api import ResolvedConfig, Transport, default_config_dir, resolve_config
from data_kratos.runtime.api import (Budget, app_status, get_settings_status, open_session, read_request_state,
                                    submit_request, test_and_save_settings)
from data_kratos.sources.api import initialize_files
from data_kratos.storage.api import Store

__all__ = ["App", "create_app", "default_data_dir", "run_cli"]


def default_data_dir() -> Path:
    return default_config_dir() / "data"


@dataclass
class App:
    store: Store
    config_dir: Path
    legacy_env: Path | None = None
    transport: Transport | None = None
    budget: Budget = field(default_factory=Budget)
    hooks: dict = field(default_factory=dict)
    env_file: Path | None = None
    static_files: dict[str, bytes] = field(default_factory=dict)

    def config(self) -> ResolvedConfig:
        return resolve_config(self.config_dir, self.legacy_env, env_file=self.env_file)


def create_app(data_dir: Path | str, config_dir: Path | None = None, legacy_env: Path | None = None,
               transport: Transport | None = None, *, env_file: Path | None = None) -> App:
    """干净目录即可启动；配置缺失只在实际派发前反馈。"""
    store = Store(data_dir)
    initialize_files(store)
    return App(store=store, config_dir=config_dir or default_config_dir(),
               legacy_env=legacy_env, transport=transport, env_file=env_file,
               static_files={item["id"]: encode(signature(item["id"])) for item in catalog(include_all=True)})


def run_cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="data-kratos", description="Windows 本地优先的数据分析助手")
    parser.add_argument("--data-dir", type=Path, default=None, help="数据目录（SQLite 与原件），默认在用户配置目录下")
    parser.add_argument("--config-dir", type=Path, default=None, help="本机模型配置目录")
    parser.add_argument("--env-file", type=Path, help="显式使用本项目的模型配置文件")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="显示数据目录与持久记录概况")
    serve = commands.add_parser("serve", help="启动本机 Web 服务")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--open-browser", action="store_true", help="启动本机服务后打开默认浏览器")
    settings = commands.add_parser("settings", help="模型配置").add_subparsers(dest="action", required=True)
    settings.add_parser("show", help="当前生效来源（不含 Key）")
    settings.add_parser("test-and-save", help="从标准输入读 JSON 草稿，测试并保存")
    ask = commands.add_parser("ask", help="在会话中提交原问（JSON 来自标准输入）")
    ask.add_argument("--session", default=None)
    commands.add_parser("session", help="新建会话并输出身份")
    request = commands.add_parser("request", help="按身份读回请求")
    request.add_argument("request_id")
    options = parser.parse_args(argv)

    app = create_app(options.data_dir or default_data_dir(), options.config_dir or default_config_dir(),
                     env_file=options.env_file)
    try:
        return _dispatch(app, options)
    except KratosError as error:
        return _emit({"error": type(error).__name__, "detail": str(error)}) or 1


def _dispatch(app: App, options) -> int:
    if options.command == "status":
        return _emit(app_status(app))
    if options.command == "serve":
        from data_kratos.clients.web import serve

        return serve(app, options.port, open_browser=options.open_browser)
    if options.command == "settings":
        if options.action == "show":
            return _emit(get_settings_status(app))
        ok, message, status = test_and_save_settings(app, json.loads(sys.stdin.read() or "{}"))
        return _emit({"ok": ok, "message": message, "settings": status})
    if options.command == "session":
        return _emit({"session_id": open_session(app)})
    if options.command == "request":
        return _emit(read_request_state(app, options.request_id))
    payload = json.loads(sys.stdin.read() or "{}")
    return _emit(submit_request(app, options.session or payload.get("session_id"), payload["question"],
                                payload.get("attachments") or [], payload.get("request_id")))


def _emit(payload) -> int:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n")
    return 0
