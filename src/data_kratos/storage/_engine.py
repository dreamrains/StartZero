"""连接、事务和条件写入的内部实现。事务 SQL 只留在 storage 包内。"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

from data_kratos.contracts.errors import Conflict, Denied

RUN_LOCK_DIRECTORY = ".run-locks"


def session_lock_name(session_id: str) -> str:
    return sha256(session_id.encode()).hexdigest()


class Store:
    """数据目录：``kratos.db`` 与 ``artifacts/``。每个操作各开连接，进程内外都可冷读。"""

    def __init__(self, root: Path | str):
        from data_kratos.storage._relocation import require_activated_target

        self.root = Path(root).resolve()
        require_activated_target(self.root)
        self.root.mkdir(parents=True, exist_ok=True)
        with closing(connect(self.root)) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)

    @contextmanager
    def _write(self):
        with closing(connect(self.root)) as conn, transaction(conn):
            _check_active_root(conn)
            yield conn

    @contextmanager
    def _read(self):
        with closing(connect(self.root)) as conn:
            _check_active_root(conn)
            yield conn


def _check_active_root(conn):
    if conn.execute("SELECT 1 FROM relocation_redirect WHERE id = 1").fetchone():
        raise Denied("data_root_moved", "此数据位置已迁移，请重新启动使用当前位置")


SCHEMA = """
CREATE TABLE IF NOT EXISTS relocation_redirect(
  id         INTEGER PRIMARY KEY CHECK(id = 1),
  operation  TEXT NOT NULL,
  target     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions(
  session_id TEXT PRIMARY KEY,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS session_titles(
  session_id TEXT PRIMARY KEY REFERENCES sessions(session_id),
  title      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS projects(
  project_id TEXT PRIMARY KEY,
  name       TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS session_projects(
  session_id TEXT PRIMARY KEY REFERENCES sessions(session_id),
  project_id TEXT NOT NULL REFERENCES projects(project_id)
);
CREATE TABLE IF NOT EXISTS project_commands(
  command_id TEXT PRIMARY KEY,
  digest     TEXT NOT NULL,
  response   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS project_removals ON project_commands(json_extract(response,'$.removed_project_id'));
CREATE TABLE IF NOT EXISTS requests(
  request_id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL REFERENCES sessions(session_id),
  digest      TEXT NOT NULL,
  payload     TEXT NOT NULL,
  created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sources(
  source_id   TEXT PRIMARY KEY,
  session_id  TEXT NOT NULL REFERENCES sessions(session_id),
  name        TEXT NOT NULL,
  version     INTEGER NOT NULL,
  filename    TEXT NOT NULL,
  sha256      TEXT NOT NULL,
  columns     TEXT NOT NULL,
  row_count   INTEGER NOT NULL,
  created_at  TEXT NOT NULL,
  UNIQUE(session_id, name, version)
);
CREATE TABLE IF NOT EXISTS source_pointers(
  session_id TEXT NOT NULL,
  name       TEXT NOT NULL,
  version    INTEGER NOT NULL,
  PRIMARY KEY(session_id, name)
);
CREATE TABLE IF NOT EXISTS source_authorization(
  source_id  TEXT PRIMARY KEY,
  revoked_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS source_descriptions(
  source_id    TEXT NOT NULL,
  revision     INTEGER NOT NULL,
  digest       TEXT NOT NULL,
  payload      TEXT NOT NULL,
  confirmed_at TEXT NOT NULL,
  PRIMARY KEY(source_id, revision)
);
CREATE TABLE IF NOT EXISTS personal_files(
  file_id            TEXT PRIMARY KEY,
  display_name       TEXT NOT NULL,
  current_version_id TEXT NOT NULL,
  created_at         TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS file_versions(
  file_version_id TEXT PRIMARY KEY,
  file_id         TEXT NOT NULL REFERENCES personal_files(file_id),
  version         INTEGER NOT NULL,
  filename        TEXT NOT NULL,
  sha256          TEXT NOT NULL,
  format          TEXT NOT NULL,
  parser          TEXT NOT NULL,
  worksheets      TEXT NOT NULL,
  created_at      TEXT NOT NULL,
  UNIQUE(file_id, version)
);
CREATE TABLE IF NOT EXISTS source_files(
  source_id       TEXT PRIMARY KEY REFERENCES sources(source_id),
  file_version_id TEXT NOT NULL REFERENCES file_versions(file_version_id),
  worksheet       TEXT,
  table_info      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS source_files_by_version ON source_files(file_version_id);
CREATE TABLE IF NOT EXISTS source_binding_revocations(
  source_id  TEXT PRIMARY KEY REFERENCES sources(source_id),
  revoked_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS file_version_revocations(
  file_version_id TEXT PRIMARY KEY REFERENCES file_versions(file_version_id),
  revoked_at      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS source_commands(
  command_id TEXT PRIMARY KEY,
  digest     TEXT NOT NULL,
  response   TEXT NOT NULL
);
CREATE VIEW IF NOT EXISTS file_read_revocations AS
  SELECT file_version_id, revoked_at FROM file_version_revocations
  UNION ALL
  SELECT b.file_version_id, a.revoked_at FROM source_authorization a JOIN source_files b USING(source_id);
CREATE VIEW IF NOT EXISTS source_read_revocations AS
  SELECT source_id, revoked_at FROM source_binding_revocations
  UNION ALL
  SELECT source_id, revoked_at FROM source_authorization
  UNION ALL
  SELECT b.source_id, a.revoked_at FROM file_read_revocations a JOIN source_files b USING(file_version_id);
CREATE TABLE IF NOT EXISTS source_queries(
  command_id TEXT PRIMARY KEY,
  digest TEXT NOT NULL,
  parent_source_id TEXT NOT NULL REFERENCES sources(source_id),
  started_at TEXT NOT NULL,
  executed INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'pending',
  snapshot_source_id TEXT REFERENCES sources(source_id),
  failure TEXT
);
CREATE VIEW IF NOT EXISTS effective_file_revocations AS
  SELECT file_version_id, revoked_at FROM file_read_revocations
  UNION ALL
  SELECT b.file_version_id, r.revoked_at
    FROM source_queries q JOIN source_files b ON b.source_id=q.snapshot_source_id
    JOIN source_read_revocations r ON r.source_id=q.parent_source_id;
CREATE VIEW IF NOT EXISTS effective_source_revocations AS
  SELECT source_id, revoked_at FROM source_binding_revocations
  UNION ALL
  SELECT source_id, revoked_at FROM source_authorization
  UNION ALL
  SELECT b.source_id, r.revoked_at
    FROM source_files b JOIN effective_file_revocations r USING(file_version_id);
CREATE TABLE IF NOT EXISTS source_imports(
  ticket_id        TEXT PRIMARY KEY,
  session_id       TEXT NOT NULL REFERENCES sessions(session_id),
  digest           TEXT NOT NULL,
  payload          TEXT NOT NULL,
  result_source_id TEXT REFERENCES sources(source_id),
  created_at       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS executions(
  execution_id TEXT PRIMARY KEY,
  session_id   TEXT NOT NULL,
  attempt_id   TEXT NOT NULL,
  request_id   TEXT NOT NULL,
  call_id      TEXT NOT NULL,
  mode         TEXT NOT NULL,
  spec         TEXT NOT NULL,
  inputs       TEXT NOT NULL,
  status       TEXT NOT NULL,
  digest       TEXT NOT NULL,
  started_at   TEXT NOT NULL,
  finished_at  TEXT NOT NULL,
  receipt      TEXT NOT NULL,
  error        TEXT
);
CREATE TABLE IF NOT EXISTS results(
  result_id    TEXT PRIMARY KEY,
  execution_id TEXT NOT NULL REFERENCES executions(execution_id),
  session_id   TEXT NOT NULL,
  attempt_id   TEXT NOT NULL,
  name         TEXT NOT NULL,
  kind         TEXT NOT NULL,
  artifact_sha TEXT NOT NULL,
  depends      TEXT NOT NULL,
  parents      TEXT NOT NULL,
  meta         TEXT NOT NULL,
  product_ref  TEXT,
  created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS results_attempt ON results(session_id, attempt_id);
CREATE TABLE IF NOT EXISTS named_tables(
  session_id TEXT NOT NULL REFERENCES sessions(session_id),
  name TEXT NOT NULL,
  result_id TEXT NOT NULL REFERENCES results(result_id),
  PRIMARY KEY(session_id, name)
);
CREATE TABLE IF NOT EXISTS attempts(
  attempt_id         TEXT PRIMARY KEY,
  session_id         TEXT NOT NULL,
  request_id         TEXT NOT NULL,
  number             INTEGER NOT NULL,
  state              TEXT NOT NULL,
  question           TEXT NOT NULL,
  attachments        TEXT NOT NULL,
  config_version     TEXT NOT NULL,
  credential_version TEXT NOT NULL,
  budget             TEXT NOT NULL,
  facts              TEXT NOT NULL,
  digest             TEXT NOT NULL,
  stop_reason        TEXT,
  created_at         TEXT NOT NULL,
  finished_at        TEXT
);
CREATE INDEX IF NOT EXISTS attempts_request ON attempts(request_id, number);
CREATE INDEX IF NOT EXISTS attempts_session ON attempts(session_id);
CREATE TABLE IF NOT EXISTS run_queue(
  seq        INTEGER PRIMARY KEY AUTOINCREMENT,
  attempt_id TEXT NOT NULL UNIQUE REFERENCES attempts(attempt_id),
  priority   INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS run_queue_commands(
  command_id TEXT PRIMARY KEY,
  digest     TEXT NOT NULL,
  response   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS run_inputs(
  seq        INTEGER PRIMARY KEY AUTOINCREMENT,
  input_id   TEXT NOT NULL UNIQUE,
  attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
  digest     TEXT NOT NULL,
  text       TEXT NOT NULL,
  state      TEXT NOT NULL,
  call_id    TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS run_inputs_attempt ON run_inputs(attempt_id, seq);
CREATE TABLE IF NOT EXISTS cards(
  card_id      TEXT PRIMARY KEY,
  session_id   TEXT NOT NULL,
  request_id   TEXT NOT NULL,
  attempt_id   TEXT NOT NULL,
  call_id      TEXT NOT NULL,
  digest       TEXT NOT NULL,
  questions    TEXT NOT NULL,
  bindings     TEXT NOT NULL,
  state        TEXT NOT NULL,
  frozen       TEXT NOT NULL,
  reply        TEXT,
  reply_digest TEXT,
  created_at   TEXT NOT NULL,
  answered_at  TEXT
);
CREATE TABLE IF NOT EXISTS history(
  seq        INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL,
  attempt_id TEXT NOT NULL,
  request_id TEXT NOT NULL,
  role       TEXT NOT NULL,
  payload    TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS history_request ON history(request_id, seq);
CREATE TABLE IF NOT EXISTS history_prefixes(
  session_id TEXT PRIMARY KEY REFERENCES sessions(session_id),
  manifest   TEXT NOT NULL,
  digest     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events(
  seq        INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL,
  attempt_id TEXT NOT NULL,
  kind       TEXT NOT NULL,
  payload    TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS model_calls(
  call_id            TEXT PRIMARY KEY,
  session_id         TEXT NOT NULL,
  attempt_id         TEXT NOT NULL,
  request_id         TEXT NOT NULL,
  purpose            TEXT NOT NULL,
  step               INTEGER NOT NULL,
  config_version     TEXT NOT NULL,
  credential_version TEXT NOT NULL,
  wire               TEXT NOT NULL,
  request_sha        TEXT NOT NULL,
  termination        TEXT NOT NULL,
  usage              TEXT NOT NULL,
  returned_model     TEXT,
  upstream_id        TEXT,
  detail             TEXT NOT NULL,
  capacity           TEXT NOT NULL,
  reply              TEXT NOT NULL,
  started_at         TEXT NOT NULL,
  finished_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS model_calls_request ON model_calls(request_id);
CREATE TABLE IF NOT EXISTS answers(
  answer_id  TEXT PRIMARY KEY,
  request_id TEXT NOT NULL UNIQUE,
  attempt_id TEXT NOT NULL,
  session_id TEXT NOT NULL,
  status     TEXT NOT NULL,
  delivery   TEXT NOT NULL,
  blocks     TEXT NOT NULL,
  notes      TEXT NOT NULL,
  products   TEXT NOT NULL,
  review     TEXT NOT NULL,
  digest     TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS answer_deliveries(
  answer_id TEXT PRIMARY KEY REFERENCES answers(answer_id),
  source_ids TEXT NOT NULL,
  deleted_at TEXT
);
CREATE TABLE IF NOT EXISTS reports(
  report_id TEXT PRIMARY KEY,
  command_id TEXT NOT NULL UNIQUE,
  fingerprint TEXT NOT NULL,
  session_id TEXT NOT NULL,
  answer_id TEXT NOT NULL,
  title TEXT NOT NULL,
  created_at TEXT NOT NULL,
  content TEXT NOT NULL,
  resources TEXT NOT NULL,
  deleted_at TEXT
);
CREATE TABLE IF NOT EXISTS deleted_versions(
  file_version_id TEXT PRIMARY KEY REFERENCES file_versions(file_version_id),
  deleted_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS session_branches(
  session_id      TEXT PRIMARY KEY REFERENCES sessions(session_id),
  parent_id       TEXT NOT NULL REFERENCES sessions(session_id),
  anchor_answer   TEXT NOT NULL REFERENCES answers(answer_id),
  include_answer  INTEGER NOT NULL,
  command_id      TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS branch_answers(
  session_id TEXT NOT NULL REFERENCES session_branches(session_id),
  answer_id  TEXT NOT NULL REFERENCES answers(answer_id),
  PRIMARY KEY(session_id, answer_id)
);
CREATE TABLE IF NOT EXISTS branch_results(
  session_id TEXT NOT NULL REFERENCES session_branches(session_id),
  result_id  TEXT NOT NULL REFERENCES results(result_id),
  PRIMARY KEY(session_id, result_id)
);
CREATE TABLE IF NOT EXISTS deleted_sessions(
  session_id TEXT PRIMARY KEY REFERENCES sessions(session_id),
  deleted_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS legacy_file_reviews(
  answer_id           TEXT NOT NULL REFERENCES answers(answer_id),
  review_call_id      TEXT NOT NULL REFERENCES model_calls(call_id),
  review_reply_sha256 TEXT NOT NULL,
  item_id             TEXT NOT NULL,
  result_ref          TEXT NOT NULL REFERENCES results(result_id),
  format              TEXT NOT NULL,
  file_sha256         TEXT NOT NULL,
  basis               TEXT NOT NULL,
  created_at          TEXT NOT NULL,
  PRIMARY KEY (answer_id, review_call_id, item_id, result_ref, format, file_sha256)
);
"""


def connect(root: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(root / "kratos.db", isolation_level=None, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection):
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def canonical(payload) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest_of(payload) -> str:
    return sha256(canonical(payload).encode("utf-8")).hexdigest()


def enqueue(conn, attempt_id: str) -> None:
    conn.execute("INSERT INTO run_queue(attempt_id) VALUES (?) ON CONFLICT(attempt_id) DO NOTHING", (attempt_id,))


def claim(conn, table: str, key: str, digest: str, columns: dict) -> str:
    """同键首次写入返回 ``applied``；同键同内容返回 ``exists`` 且不再写；同键异内容抛冲突。"""
    row = conn.execute(f"SELECT digest FROM {table} WHERE {key} = ?", [columns[key]]).fetchone()
    if row is not None:
        if row["digest"] == digest:
            return "exists"
        raise Conflict(f"{table}.{key} 已用不同内容登记", key)
    names = list(columns)
    conn.execute(
        f"INSERT INTO {table} ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})",
        [columns[name] for name in names],
    )
    return "applied"
