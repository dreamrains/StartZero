"""SQLite 元数据与原件的具名操作。其他包只按名导入这里列出的操作。"""

from __future__ import annotations

import json

from data_kratos.storage import _answers, _artifacts, _branches, _cards, _evidence, _files, _inputs, _projects, _relocation, _reports, _run, _sources
from data_kratos.storage._engine import Store

__all__ = ["report_retry", "commit_report", "read_report", "list_reports", "rename_report", "delete_report",
           "Store", "count_sessions", "create_session", "list_sessions", "write_request", "read_request", "request_context",
           "relocate", "measure_root", "follow_relocations", "redirect_at", "old_copy_status", "cleanup_old_copy",
           "list_projects", "create_project", "assign_project", "remove_project",
           "fork_session", "rename_session", "delete_session", "require_live_session", "branch_has_answer", "branch_has_result",
           "list_requests", "put_artifact", "get_artifact", "get_artifact_text",
           "write_source_version", "read_pointer", "read_source_version", "read_source",
           "list_session_sources", "exact_source_binding", "write_source_authorization", "read_source_authorization", "sources_are_readable",
           "write_source_description", "read_source_description",
           "migrate_source_files", "read_file_version", "list_personal_files", "snapshot_session_files",
           "write_source_import", "read_source_import", "finish_source_import",
           "bound_source", "bind_source", "remove_binding", "revoke_file_version",
           "begin_sqlite_query", "mark_sqlite_query", "finish_sqlite_query",
           "register_execution_result", "find_preparation", "read_execution", "failed_method_ids", "read_result", "list_attempt_results", "named_table_ref",
           "write_attempt", "open_attempt", "read_attempt", "read_attempt_state", "update_attempt", "request_attempts",
           "session_run_lock", "unfinished_run_sessions", "settle_interrupted_runs", "claim_queued_run",
           "write_run_input", "retrieve_run_input", "run_inputs", "seal_draft",
           "queued_run_ids", "session_turn_records", "edit_queued_run", "prioritize_queued_run", "reorder_queued_run",
           "append_history", "read_history", "read_history_prefix", "save_history_prefix", "append_event", "read_events",
           "model_dispatch", "finish_model_call", "session_revocation_count",
           "list_model_calls", "count_model_calls", "read_model_request_sha",
           "delete_answer", "delivered_result", "commit_answer", "read_answer", "read_request_answer", "result_origin_answer_id", "list_session_answers", "answers_using_results",
           "record_legacy_file_review", "read_legacy_file_reviews",
           "write_card", "read_card", "find_card", "last_committed_card", "session_cards", "attempt_confirmations", "answer_card", "supersede_card",
           "cancel_card"]

report_retry = _reports.retry
commit_report = _reports.commit
read_report = _reports.read
list_reports = _reports.list_saved
rename_report = _reports.rename
delete_report = _reports.delete
write_source_version = _sources.write_source_version
relocate = _relocation.relocate
measure_root = _relocation.measure_root
follow_relocations = _relocation.follow_relocations
redirect_at = _relocation.redirect_at
old_copy_status = _relocation.old_copy_status
cleanup_old_copy = _relocation.cleanup_old_copy
list_projects = _projects.list_projects
create_project = _projects.create_project
assign_project = _projects.assign_project
remove_project = _projects.remove_project
fork_session = _branches.fork_session
delete_session = _branches.delete_session
require_live_session = _branches.require_live_session
branch_has_answer = _branches.branch_has_answer
branch_has_result = _branches.branch_has_result
migrate_source_files = _files.migrate_source_files
read_file_version = _files.read_file_version
list_personal_files = _files.list_personal_files
snapshot_session_files = _files.snapshot_session_files
write_source_import = _sources.write_source_import
read_source_import = _sources.read_source_import
finish_source_import = _sources.finish_source_import
bound_source = _sources.bound_source
bind_source = _sources.bind_source
begin_sqlite_query = _sources.begin_sqlite_query
mark_sqlite_query = _sources.mark_sqlite_query
finish_sqlite_query = _sources.finish_sqlite_query
remove_binding = _sources.remove_binding
revoke_file_version = _sources.revoke_file_version
read_pointer = _sources.read_pointer
read_source_version = _sources.read_source_version
read_source = _sources.read_source
list_session_sources = _sources.list_session_sources
exact_source_binding = _sources.exact_source_binding
write_source_authorization = _sources.write_source_authorization
read_source_authorization = _sources.read_source_authorization
sources_are_readable = _sources.sources_are_readable
write_source_description = _sources.write_source_description
read_source_description = _sources.read_source_description
register_execution_result = _evidence.register_execution_result
named_table_ref = _evidence.named_table_ref
find_preparation = _evidence.find_preparation
read_execution = _evidence.read_execution
failed_method_ids = _evidence.failed_method_ids
read_result = _evidence.read_result
list_attempt_results = _evidence.list_attempt_results
write_attempt = _run.write_attempt
write_request = _run.write_request
open_attempt = _run.open_attempt
read_attempt = _run.read_attempt
read_attempt_state = _run.read_attempt_state
update_attempt = _run.update_attempt
request_attempts = _run.request_attempts
session_run_lock = _run.session_run_lock
unfinished_run_sessions = _run.unfinished_run_sessions
settle_interrupted_runs = _run.settle_interrupted_runs
claim_queued_run = _run.claim_queued_run
write_run_input = _inputs.write_run_input
retrieve_run_input = _inputs.retrieve_run_input
run_inputs = _inputs.run_inputs
seal_draft = _run.seal_draft
queued_run_ids = _run.queued_run_ids
session_turn_records = _run.session_turn_records
edit_queued_run = _run.edit_queued_run
reorder_queued_run = _run.reorder_queued_run
prioritize_queued_run = _run.prioritize_queued_run
append_history = _run.append_history
read_history = _run.read_history
read_history_prefix = _run.read_history_prefix
save_history_prefix = _run.save_history_prefix
append_event = _run.append_event
read_events = _run.read_events
model_dispatch = _run.model_dispatch
finish_model_call = _run.finish_model_call
session_revocation_count = _run.session_revocation_count
list_model_calls = _run.list_model_calls
count_model_calls = _run.count_model_calls
read_model_request_sha = _run.read_model_request_sha
delete_answer = _answers.delete_answer
delivered_result = _answers.delivered_result
commit_answer = _answers.commit_answer
read_answer = _answers.read_answer
read_request_answer = _answers.read_request_answer
result_origin_answer_id = _answers.result_origin_answer_id
list_session_answers = _answers.list_session_answers
answers_using_results = _answers.answers_using_results
record_legacy_file_review = _answers.record_legacy_file_review
read_legacy_file_reviews = _answers.read_legacy_file_reviews
write_card = _run.write_card
read_card = _cards.read_card
find_card = _cards.find_card
last_committed_card = _cards.last_committed_card
session_cards = _cards.session_cards
attempt_confirmations = _cards.attempt_confirmations
answer_card = _cards.answer_card
supersede_card = _run.supersede_card
cancel_card = _cards.cancel_card


def count_sessions(store: Store) -> int:
    with store._read() as conn:
        return conn.execute("SELECT COUNT(*) FROM sessions WHERE session_id NOT IN (SELECT session_id FROM deleted_sessions)").fetchone()[0]


create_session = _projects.create_session


def rename_session(store: Store, session_id: str, title: str) -> None:
    with store._write() as conn:
        _branches.require_live(conn, session_id)
        conn.execute("INSERT INTO session_titles(session_id, title) VALUES(?, ?) "
                     "ON CONFLICT(session_id) DO UPDATE SET title=excluded.title", [session_id, title])


def list_sessions(store: Store) -> list[dict]:
    with store._read() as conn:
        rows = conn.execute(
            """SELECT s.session_id, s.created_at, p.project_id, b.parent_id,
                      COALESCE(t.title,
                          (SELECT json_extract(r.payload, '$.question') FROM requests r
                           WHERE r.session_id = s.session_id ORDER BY r.rowid LIMIT 1),
                          (SELECT json_extract(r.payload, '$.question') FROM branch_answers ba
                           JOIN answers a USING(answer_id) JOIN requests r USING(request_id)
                           WHERE ba.session_id = s.session_id ORDER BY a.rowid LIMIT 1)
                      ) AS title,
                      (SELECT a.answer_id FROM answers a WHERE a.session_id = s.session_id
                       AND a.answer_id NOT IN (SELECT answer_id FROM answer_deliveries WHERE deleted_at IS NOT NULL)
                       ORDER BY a.rowid DESC LIMIT 1) AS latest_answer_id,
                      attention.attempt_id AS attention_id, attention.state AS attention_state
               FROM sessions s LEFT JOIN session_projects p USING(session_id) LEFT JOIN session_branches b USING(session_id)
               LEFT JOIN session_titles t USING(session_id)
               LEFT JOIN attempts attention ON attention.rowid = (
                   SELECT t.rowid FROM attempts t WHERE t.session_id = s.session_id AND t.state <> 'queued'
                   ORDER BY t.rowid DESC LIMIT 1
               ) AND (attention.state = 'failed' OR (attention.state = 'awaiting_confirmation'
                   AND EXISTS (SELECT 1 FROM cards c WHERE c.card_id=json_extract(attention.facts, '$.card_id')
                               AND c.state='pending' AND c.attempt_id=attention.attempt_id)))
               WHERE s.session_id NOT IN (SELECT session_id FROM deleted_sessions) ORDER BY s.rowid DESC"""
        ).fetchall()
    return [dict(row) for row in rows]


def read_request(store: Store, request_id: str) -> dict | None:
    with store._read() as conn:
        row = conn.execute("SELECT * FROM requests WHERE request_id = ?", [request_id]).fetchone()
    return _request(row) if row else None


def request_context(store: Store, session_id: str, request_id: str) -> dict | None:
    """Original question and referenced attachments for selecting source descriptions."""
    with store._read() as conn:
        row = conn.execute(
            "SELECT json_extract(payload, '$.question') AS question, "
            "(SELECT json_group_array(json_extract(a.value, '$.ref')) "
            " FROM json_each(payload, '$.attachments') a WHERE a.type = 'object') AS refs "
            "FROM requests WHERE session_id = ? AND request_id = ?", [session_id, request_id]).fetchone()
    return {"question": row["question"], "refs": json.loads(row["refs"])} if row else None


def list_requests(store: Store, session_id: str) -> list[dict]:
    with store._read() as conn:
        rows = conn.execute("SELECT * FROM requests WHERE session_id = ? ORDER BY rowid",
                            [session_id]).fetchall()
    return [_request(row) for row in rows]


def _request(row) -> dict:
    payload = json.loads(row["payload"])
    return {"request_id": row["request_id"], "session_id": row["session_id"],
            "created_at": row["created_at"], **payload}


def put_artifact(store: Store, data: bytes) -> str:
    return _artifacts.put(store.root, data)


def get_artifact(store: Store, digest: str, *, reuse=False) -> bytes:
    return _artifacts.get(store.root, digest, reuse=reuse)


def get_artifact_text(store: Store, digest: str) -> tuple[str, int]:
    return _artifacts.get_text(store.root, digest)
