"""应用组装与启动入口。业务包不反向导入这里。"""

from __future__ import annotations

import argparse
import json
import os
import sys
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

from data_kratos.analysis.api import PYTHON_ID, catalog, signature
from data_kratos.contracts.codec import encode
from data_kratos.contracts.errors import Denied, Invalid, KratosError, Unavailable
from data_kratos.llm.api import ResolvedConfig, Transport, default_config_dir, resolve_config
from data_kratos.runtime.api import (Budget, app_status, get_settings_status, open_session, read_request_state,
                                    submit_request, test_and_save_settings)
from data_kratos.sources.api import initialize_files
from data_kratos.storage.api import Store, cleanup_old_copy, follow_relocations, measure_root, old_copy_status, redirect_at, relocate

__all__ = ["App", "create_app", "default_data_dir", "run_cli"]

_REOPEN = '重新接入原盘后重启，或运行 start.bat --reopen-data-dir "已有数据目录" 从当前挂载位置打开'


def default_data_dir(install_root: Path | None = None) -> Path:
    return ((install_root or Path(__file__).resolve().parents[2]) / "data").resolve()


@dataclass(frozen=True)
class DataLocation:
    default: Path
    config_dir: Path
    origin: str

    @property
    def locator(self) -> Path:
        return self.config_dir / "data-location.json"

    def save(self, target: Path) -> None:
        self.config_dir.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=self.config_dir, prefix="data-location-", suffix=".tmp", delete=False) as temp:
            staging = Path(temp.name)
            temp.write(encode({"active": str(target)}))
            temp.flush()
            os.fsync(temp.fileno())
        try:
            staging.replace(self.locator)
        finally:
            staging.unlink(missing_ok=True)


def _locate_data(explicit: Path | None, config: Path, install: Path | None) -> tuple[Path, DataLocation]:
    default = default_data_dir(install)
    location = DataLocation(default, config, "explicit" if explicit is not None else "default")
    if explicit is not None:
        target = explicit.resolve()
        if redirect_at(target):
            raise Denied("data_root_moved", "指定的数据目录已经迁移，请使用活动位置或按正常入口启动")
        return target, location
    if location.locator.exists():
        try:
            saved = json.loads(location.locator.read_bytes())["active"]
            target = Path(saved).resolve()
        except (ValueError, TypeError, KeyError, OSError) as error:
            raise Unavailable("无法读取已保存的数据位置") from error
        if not (target / "kratos.db").is_file():
            raise Unavailable(f"已保存的数据位置不可访问：{target}。{_REOPEN}")
        location = DataLocation(default, config, "saved")
    elif not (default / "kratos.db").is_file() and (config / "data/kratos.db").is_file():
        target = (config / "data").resolve()
        location = DataLocation(default, config, "previous_install")
    else:
        target = default
    try:
        active = follow_relocations(target)
    except Unavailable as error:
        raise Unavailable(f"{error}。{_REOPEN}") from error
    if active != target:
        location.save(active)
        location = DataLocation(default, config, "saved")
    return active, location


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
    data_location: DataLocation | None = None
    history_prefix: bool = False
    _execution_lock: Lock = field(default_factory=Lock, repr=False)

    def config(self) -> ResolvedConfig:
        return resolve_config(self.config_dir, self.legacy_env, env_file=self.env_file)

    def python_enabled(self) -> bool:
        try:
            value = json.loads((self.config_dir / "execution.json").read_bytes())
        except FileNotFoundError:
            return True
        except (OSError, ValueError):
            return False
        return isinstance(value, dict) and value.get("python_enabled") is True

    def set_python_enabled(self, enabled: bool) -> None:
        with self._execution_lock:
            self.config_dir.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=self.config_dir, prefix="execution-", suffix=".tmp", delete=False) as temp:
                staging = Path(temp.name)
            try:
                staging.write_bytes(encode({"python_enabled": enabled}))
                staging.replace(self.config_dir / "execution.json")
            finally:
                staging.unlink(missing_ok=True)

    @contextmanager
    def python_launch(self):
        with self._execution_lock:
            if not self.python_enabled():
                raise Denied("python_disabled", "本机设置已禁用自由 Python；请使用已登记方法。")
            yield

    def method_files(self) -> dict[str, bytes]:
        if self.python_enabled():
            return self.static_files
        return {name: data for name, data in self.static_files.items() if name != PYTHON_ID}

    def location_status(self) -> dict:
        current = self.store.root.resolve()
        location = self.data_location
        moved = redirect_at(current)
        return {"path": str(current), "default": str(location.default if location else current),
                "source": location.origin if location else "explicit",
                "can_move": location is not None and location.origin != "explicit" and not moved,
                "bytes": measure_root(current) if location else None,
                "restart_required": moved is not None, "target": moved["target"] if moved else None,
                "old_copy": old_copy_status(current) if location and location.origin == "saved" and not moved else None}

    def move_data(self, request: dict) -> dict:
        location = self.data_location
        if location is None or location.origin == "explicit":
            raise Denied("explicit_data_root", "启动参数固定了数据位置，请从正常入口启动后再迁移")
        operation, path = request.get("command_id"), request.get("path")
        if not isinstance(operation, str) or not operation.strip():
            raise Invalid("迁移需要命令身份", ["command_id"])
        if not isinstance(path, str) or not path.strip() or not Path(path).is_absolute():
            raise Invalid("请选择绝对目录路径", ["path"])
        try:
            result = relocate(self.store, Path(path), operation)
            location.save(Path(result["target"]))
        except OSError as error:
            raise Unavailable(f"无法完成本机数据迁移：{error.strerror or type(error).__name__}") from error
        return {**result, "restart_required": True}

    def cleanup_data_copy(self, request: dict) -> dict:
        if self.data_location is None or self.data_location.origin != "saved":
            raise Denied("data_root_not_reopened", "请按正常入口重启并打开新位置后再清理旧副本")
        path = request.get("path")
        if not isinstance(path, str) or not Path(path).is_absolute():
            raise Invalid("清理须提供界面显示的旧副本路径", ["path"])
        try:
            return cleanup_old_copy(self.store, Path(path))
        except OSError as error:
            raise Unavailable(f"无法完成旧副本清理：{error.strerror or type(error).__name__}") from error


def create_app(data_dir: Path | str, config_dir: Path | None = None, legacy_env: Path | None = None,
               transport: Transport | None = None, *, env_file: Path | None = None, history_prefix: bool = False) -> App:
    """干净目录即可启动；配置缺失只在实际派发前反馈。"""
    store = Store(data_dir)
    initialize_files(store)
    return App(store=store, config_dir=config_dir or default_config_dir(),
               legacy_env=legacy_env, transport=transport, env_file=env_file, history_prefix=history_prefix,
               static_files={item["id"]: encode(signature(item["id"])) for item in catalog(include_all=True)})


def run_cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="data-kratos", description="Windows 本地优先的数据分析助手")
    parser.add_argument("--data-dir", type=Path, default=None, help="数据目录（SQLite 与原件），默认使用安装目录下的 data")
    parser.add_argument("--config-dir", type=Path, default=None, help="本机模型配置目录")
    parser.add_argument("--env-file", type=Path, help="显式使用本项目的模型配置文件")
    parser.add_argument("--install-root", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--history-prefix", action="store_true", help="启用实验性确定性历史前段压缩")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="显示数据目录与持久记录概况")
    serve = commands.add_parser("serve", help="启动本机 Web 服务")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--open-browser", action="store_true", help="启动本机服务后打开默认浏览器")
    serve.add_argument("--reopen-data-dir", type=Path, help="从当前挂载位置打开已有数据目录，仅本次生效")
    settings = commands.add_parser("settings", help="模型配置").add_subparsers(dest="action", required=True)
    settings.add_parser("show", help="当前生效来源（不含 Key）")
    settings.add_parser("test-and-save", help="从标准输入读 JSON 草稿，测试并保存")
    ask = commands.add_parser("ask", help="在会话中提交原问（JSON 来自标准输入）")
    ask.add_argument("--session", default=None)
    commands.add_parser("session", help="新建会话并输出身份")
    request = commands.add_parser("request", help="按身份读回请求")
    request.add_argument("request_id")
    options = parser.parse_args(argv)

    try:
        config = options.config_dir or default_config_dir()
        reopen = options.reopen_data_dir if options.command == "serve" else None
        if reopen is not None:
            if options.data_dir is not None or not reopen.is_absolute():
                raise Invalid("重新定位须提供一个绝对目录，且不能同时指定 --data-dir", ["reopen_data_dir"])
            if not (reopen / "kratos.db").is_file():
                raise Unavailable(f"所选位置没有现有数据：{reopen}")
        root, location = _locate_data(reopen or options.data_dir, config, options.install_root)
        app = create_app(root, config, env_file=options.env_file, history_prefix=options.history_prefix)
        app.data_location = location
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
