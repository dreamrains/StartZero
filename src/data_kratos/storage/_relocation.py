"""Snapshot one application data root while its SQLite write transaction is exclusive."""

from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3

from data_kratos.contracts.errors import Conflict, Corrupt, Invalid, Unavailable
from data_kratos.storage import _engine, _projects

MARKER = ".kratos-relocation.json"
_SHA256 = re.compile(r"[a-f0-9]{64}")
_RECOVERY_COLUMNS = {
    "attempts": "attempt_id, session_id, request_id, number",
    "cards": "card_id, session_id, request_id, attempt_id, call_id, questions, bindings, frozen",
}
_HISTORY_TABLES = (
    "projects", "project_commands", "sessions", "requests", "history", "answers",
    "session_branches", "branch_answers", "branch_results",
    "sources", "source_files", "file_versions", "executions", "results",
    *_RECOVERY_COLUMNS,
)
_HISTORY_KEYS = {*_HISTORY_TABLES, "session_projects"}


def _read_only(root: Path):
    return sqlite3.connect((root / "kratos.db").as_uri() + "?mode=ro", uri=True, timeout=30)


def redirect_at(root: Path) -> dict | None:
    if not (root / "kratos.db").is_file():
        return None
    with closing(_read_only(root.resolve())) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='relocation_redirect'").fetchone():
            return None
        row = conn.execute("SELECT operation,target FROM relocation_redirect WHERE id = 1").fetchone()
        return {"operation": row[0], "target": row[1]} if row else None


def follow_relocations(root: Path) -> Path:
    visited = set()
    while True:
        if root in visited:
            raise Corrupt("本机数据迁移记录形成循环")
        visited.add(root)
        redirect = redirect_at(root)
        if not redirect:
            return root
        target = Path(redirect["target"]).resolve()
        try:
            marker = json.loads((target / MARKER).read_bytes())
        except (OSError, ValueError) as error:
            raise Unavailable("迁移后的数据位置不可用，请重新接入该位置") from error
        if (marker.get("operation") != redirect["operation"] or marker.get("origin") != str(root)
                or not marker.get("ready") or not (target / "kratos.db").is_file()):
            raise Unavailable("迁移后的数据位置与已发布的身份不符")
        root = target


def require_activated_target(root: Path) -> None:
    path = root / MARKER
    if not path.is_file():
        return
    try:
        marker = json.loads(path.read_bytes())
        origin = Path(marker["origin"]).resolve()
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise Unavailable("无法读取此位置的迁移记录") from error
    if not marker.get("ready"):
        raise Unavailable("此数据位置尚未完成迁移")
    if marker.get("activated"):
        return
    if marker.get("target") != str(root):
        raise Unavailable("此数据位置与迁移记录不符")
    if redirect_at(origin) != {"operation": marker["operation"], "target": str(root)}:
        raise Unavailable("此数据位置尚未发布为活动位置")
    _publish_marker(path, {**marker, "activated": True})


def artifact_inventory(root: Path) -> list[Path]:
    paths = []
    artifact_dir = root / "artifacts"
    if artifact_dir.exists() and artifact_dir.resolve() != artifact_dir:
        raise Corrupt("原件目录不在登记的数据位置")
    for file in sorted(artifact_dir.glob("*/*")):
        if not _SHA256.fullmatch(file.name):
            continue
        if file.parent.name != file.name[:2] or file.resolve() != file or not file.is_file():
            raise Corrupt("原件路径与登记的摘要不符")
        paths.append(file)
    return paths


def measure_root(root: Path) -> int:
    files = artifact_inventory(root)
    return sum(file.stat().st_size for file in files +
               [root / name for name in ("kratos.db", "kratos.db-wal") if (root / name).is_file()])


def _checksum(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _logical_sha(conn) -> str:
    digest = hashlib.sha256()
    for sql in conn.iterdump():
        if not sql.startswith('INSERT INTO "relocation_redirect"'):
            digest.update((sql + "\n").encode("utf8"))
    return digest.hexdigest()


def _history_prefix(conn, baseline: dict | None = None) -> dict:
    """Hash copied history and stable recovery fields, allowing new rows and run progress."""
    prefix = {}
    for table in _HISTORY_TABLES:
        end = (baseline[table]["end"] if baseline is not None else
               conn.execute(f"SELECT coalesce(max(rowid), 0) FROM {table}").fetchone()[0])
        digest = hashlib.sha256()
        columns = _RECOVERY_COLUMNS.get(table, "*")
        for row in conn.execute(f"SELECT rowid, {columns} FROM {table} WHERE rowid <= ? ORDER BY rowid", (end,)):
            digest.update((_engine.canonical(list(row)) + "\n").encode("utf8"))
        prefix[table] = {"end": end, "sha256": digest.hexdigest()}
    return prefix


def _copied_history(conn) -> dict:
    history = _history_prefix(conn)
    history["session_projects"] = _projects.session_assignments(conn, history["sessions"]["end"])
    return history


def _verify_pending_cards(conn, history: dict) -> None:
    # A copied attempt can progress or open a new card. Its live pending card must still agree with it.
    mismatch = conn.execute(
        """SELECT 1 FROM attempts a LEFT JOIN cards c ON c.card_id = json_extract(a.facts, '$.card_id')
           WHERE a.rowid <= ? AND a.state = 'awaiting_confirmation'
             AND (c.state IS NOT 'pending' OR c.attempt_id IS NOT a.attempt_id
                  OR c.request_id IS NOT a.request_id OR c.session_id IS NOT a.session_id)
           LIMIT 1""", (history["attempts"]["end"],)).fetchone()
    if mismatch:
        raise Conflict("活动数据位置中的待答卡与原尝试不一致")


def _publish_marker(path: Path, record: dict) -> None:
    temp = path.with_suffix(".tmp")
    temp.write_text(_engine.canonical(record), encoding="utf8")
    temp.replace(path)


def _prepare_target(origin: Path, destination: Path, operation: str) -> Path:
    marker = destination / MARKER
    expected = {"operation": operation, "origin": str(origin), "target": str(destination)}
    destination.mkdir(parents=True, exist_ok=True)
    if marker.is_file():
        try:
            record = json.loads(marker.read_bytes())
        except ValueError as error:
            raise Conflict("目标位置有无法识别的迁移记录") from error
        if any(record.get(key) != value for key, value in expected.items()):
            raise Conflict("目标位置属于其他迁移")
        if {file.name for file in destination.iterdir()} - {MARKER, "kratos.db", "kratos.db.new", "artifacts", marker.with_suffix(".tmp").name}:
            raise Conflict("目标位置含其他文件")
    elif any(destination.iterdir()):
        raise Conflict("目标位置须为空目录")
    else:
        _publish_marker(marker, {**expected, "ready": False})
    return marker


def relocate(store, destination: Path, operation: str) -> dict:
    origin = store.root.resolve()
    destination = destination.resolve()
    if destination == origin or destination in origin.parents or origin in destination.parents:
        raise Invalid("源数据与目标位置不能相同或相互包含", ["path"])
    with closing(_engine.connect(origin)) as lock, _engine.transaction(lock):
        published = lock.execute("SELECT operation,target FROM relocation_redirect WHERE id = 1").fetchone()
        if published:
            if published["operation"] != operation or published["target"] != str(destination):
                raise Conflict("此位置已由另一操作迁移")
            follow_relocations(origin)
            return dict(published)
        if lock.execute("SELECT 1 FROM attempts WHERE state IN ('queued','running','drafted','committing') LIMIT 1").fetchone():
            raise Conflict("有尚未结算的请求，请等当前运行结束")
        run_locks = _lock_inventory(origin, lock)
        marker = _prepare_target(origin, destination, operation)
        required = measure_root(origin)
        if shutil.disk_usage(destination).free < required:
            raise Unavailable("目标位置的可用空间不足")
        copied = []
        for file in artifact_inventory(origin):
            relative = file.relative_to(origin)
            target = destination / relative
            if target.resolve() != target:
                raise Conflict("目标原件路径含链接")
            if target.exists():
                if _checksum(target) != file.name or _checksum(file) != file.name:
                    raise Corrupt(f"原件摘要不符：{file.name[:12]}")
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                partial = target.with_suffix(".new")
                if partial.resolve() != partial:
                    raise Conflict("目标临时文件路径含链接")
                shutil.copyfile(file, partial)
                if _checksum(partial) != file.name:
                    partial.unlink()
                    raise Corrupt(f"原件摘要不符：{file.name[:12]}")
                partial.replace(target)
            copied.append(relative.as_posix())
        temporary = destination / "kratos.db.new"
        final = destination / "kratos.db"
        if temporary.resolve() != temporary or final.resolve() != final:
            raise Conflict("目标数据库路径含链接")
        with closing(_read_only(origin)) as source, closing(sqlite3.connect(temporary)) as snapshot:
            source.backup(snapshot)
            if snapshot.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or snapshot.execute("PRAGMA foreign_key_check").fetchone():
                raise Corrupt("迁移后的数据库未通过一致性核对")
            baseline = _logical_sha(snapshot)
            history = _copied_history(snapshot)
        temporary.replace(final)
        _publish_marker(marker, {"operation": operation, "origin": str(origin), "target": str(destination), "ready": True,
                                 "artifacts": copied, "run_locks": run_locks,
                                 "snapshot_sha256": _checksum(final), "origin_logical_sha256": baseline,
                                 "history": history})
        lock.execute("INSERT INTO relocation_redirect VALUES (1, ?, ?)", (operation, str(destination)))
    require_activated_target(destination)
    return {"operation": operation, "target": str(destination)}


def _old_copy(root: Path) -> tuple[Path, dict] | None:
    path = root / MARKER
    if not path.is_file():
        return None
    marker = json.loads(path.read_bytes())
    if marker.get("target") != str(root) or not marker.get("activated") or marker.get("cleaned"):
        return None
    origin = Path(marker["origin"]).resolve()
    if root == origin or root in origin.parents or origin in root.parents:
        raise Corrupt("旧副本位置与活动位置重叠")
    return origin, marker


def old_copy_status(root: Path) -> dict | None:
    previous = _old_copy(root)
    if previous is None:
        return None
    origin, marker = previous
    try:
        with closing(_read_only(root)) as conn:
            _, _, files = _verify_cleanup(root, origin, marker, conn)
            return {"path": str(origin), "bytes": sum(file.stat().st_size for file in files)}
    except (Conflict, Corrupt, Unavailable, OSError, sqlite3.Error):
        return None


def _verify_cleanup(root: Path, origin: Path, marker: dict, target_conn) -> tuple[Path, dict, list[Path]]:
    token = hashlib.sha256(marker["operation"].encode()).hexdigest()[:12]
    quarantine = origin.with_name(f"{origin.name}.kratos-cleanup-{token}")
    history = marker.get("history") or {}
    old_root = None
    if origin.exists():
        if redirect_at(origin) != {"operation": marker["operation"], "target": str(root)}:
            raise Conflict("旧副本已重新使用")
        if quarantine.exists():
            raise Conflict("旧副本清理目录已占用")
        old_root = origin
        current = {file.relative_to(origin).as_posix() for file in artifact_inventory(origin)}
        if current != set(marker["artifacts"]):
            raise Conflict("旧副本中的原件在搬迁后已有更改")
    elif quarantine.exists():
        if not marker.get("cleanup_started") or quarantine.resolve() != quarantine:
            raise Conflict("无法核对待清理目录")
        old_root = quarantine
    files = _cleanup_members(old_root, marker) if old_root else []
    if old_root and (old_root == origin or (old_root / "kratos.db").is_file()):
        with closing(_read_only(old_root)) as conn:
            if _logical_sha(conn) != marker.get("origin_logical_sha256"):
                raise Conflict("旧副本数据库在搬迁后已有更改")
            if not _HISTORY_KEYS <= history.keys():
                history = _copied_history(conn)
    if not _HISTORY_KEYS <= history.keys() or _history_prefix(target_conn, history) != {
            table: history[table] for table in _HISTORY_TABLES}:
        raise Conflict("活动数据位置中的原有历史无法核对")
    if not _projects.assignments_readable(target_conn, history["session_projects"],
                                          history["sessions"]["end"], history["project_commands"]["end"]):
        raise Conflict("活动数据位置中的会话项目归属无法核对")
    _verify_pending_cards(target_conn, history)
    for relative in marker["artifacts"]:
        file = root / relative
        if root not in file.parents or file.resolve() != file or not file.is_file():
            raise Unavailable(f"活动数据位置缺少已迁移原件：{file.name[:12]}")
        if _checksum(file) != file.name:
            raise Corrupt(f"活动数据位置原件摘要不符：{file.name[:12]}")
    return quarantine, history, files


def cleanup_old_copy(store, expected: Path) -> dict:
    root = store.root.resolve()
    with store._write() as conn:
        previous = _old_copy(root)
        if previous is None:
            raise Unavailable("当前数据位置没有可清理的旧副本")
        origin, marker = previous
        if expected.resolve() != origin:
            raise Conflict("当前旧副本位置已改变")
        quarantine, history, files = _verify_cleanup(root, origin, marker, conn)
        state = root / MARKER
        moving = origin.exists()
        if moving or marker.get("history") != history:
            marker = {**marker, "history": history, "cleanup_started": True}
            _publish_marker(state, marker)
        if moving:
            files = [quarantine / file.relative_to(origin) for file in files]
            origin.rename(quarantine)
        if quarantine.exists():
            for file in files:
                file.unlink()
            artifacts = quarantine / "artifacts"
            if artifacts.exists():
                for folder in artifacts.iterdir():
                    folder.rmdir()
                artifacts.rmdir()
            lock_dir = quarantine / _engine.RUN_LOCK_DIRECTORY
            if lock_dir.exists():
                lock_dir.rmdir()
            quarantine.rmdir()
        _publish_marker(state, {**marker, "cleaned": True})
        return {"path": str(origin), "cleaned": True}


def _cleanup_members(root: Path, marker: dict) -> list[Path]:
    originals = set(marker["artifacts"])
    names = originals | {"kratos.db", "kratos.db-wal", "kratos.db-shm", MARKER}
    allowed_dirs = {"artifacts"} | {str(Path(name).parent.as_posix()) for name in marker["artifacts"]}
    files = []
    for item in root.iterdir():
        if item.name == "artifacts" and item.is_dir() and item.resolve() == item:
            for folder in item.iterdir():
                if folder.relative_to(root).as_posix() not in allowed_dirs or not folder.is_dir() or folder.resolve() != folder:
                    raise Conflict("旧副本包含其他目录")
                files.extend(folder.iterdir())
        elif item.name == _engine.RUN_LOCK_DIRECTORY and item.is_dir() and item.resolve() == item:
            for file in item.iterdir():
                relative = file.relative_to(root).as_posix()
                if relative not in marker.get("run_locks", ()) or not _empty_native_file(file):
                    raise Conflict("旧副本包含未登记的运行锁文件")
                names.add(relative)
                files.append(file)
        else:
            files.append(item)
    if any(file.relative_to(root).as_posix() not in names or file.resolve() != file or not file.is_file() for file in files):
        raise Conflict("旧副本包含其他文件")
    for file in files:
        if file.relative_to(root).as_posix() in originals and _checksum(file) != file.name:
            raise Corrupt(f"旧副本原件摘要不符：{file.name[:12]}")
    # A remaining database must retain its WAL until the database itself has been removed.
    return sorted(files, key=lambda file: file.name in {"kratos.db-wal", "kratos.db-shm"})


def _lock_inventory(root: Path, conn) -> list[str]:
    directory = root / _engine.RUN_LOCK_DIRECTORY
    if not directory.is_dir() or directory.resolve() != directory:
        return []
    known = {_engine.session_lock_name(row["session_id"]) for row in conn.execute("SELECT session_id FROM sessions")}
    return sorted(file.relative_to(root).as_posix() for file in directory.iterdir()
                  if file.name in known and _empty_native_file(file))


def _empty_native_file(path: Path) -> bool:
    return path.resolve() == path and path.is_file() and path.stat().st_size == 0
