"""包依赖边界的唯一事实来源，对应架构设计「包依赖与导入守卫」。

``ALL`` 表示该入口的全部导出项；集合表示按职责只开放这些操作名。
新增跨包依赖时先改这里，守卫失败会报导入方、目标、文件及行号。
"""

ALL = None

SOURCE_OPS = {"write_source_version", "read_pointer", "read_source_version", "read_source", "exact_source_binding",
              "list_session_sources", "write_source_authorization", "read_source_authorization",
              "write_source_description", "read_source_description", "put_artifact", "get_artifact", "get_artifact_text",
              "migrate_source_files", "read_file_version", "list_personal_files",
              "write_source_import", "read_source_import", "finish_source_import", "read_file_version",
              "bound_source", "bind_source", "remove_binding", "revoke_file_version",
              "begin_sqlite_query", "mark_sqlite_query", "finish_sqlite_query"}

STORAGE_OPS = {
    "app": {"Store", "follow_relocations", "measure_root", "redirect_at", "relocate", "old_copy_status", "cleanup_old_copy"},
    "runtime": {"Store", "create_session", "count_sessions", "write_request", "read_request", "create_project", "assign_project", "remove_project",
                "fork_session", "rename_session", "delete_session", "delete_answer", "require_live_session",
                "report_retry", "commit_report", "rename_report", "delete_report",
                "list_requests", "put_artifact",
                "write_attempt", "open_attempt", "read_attempt", "read_attempt_state", "update_attempt", "request_attempts",
                "append_history", "read_history", "append_event", "read_events",
                "model_dispatch", "finish_model_call", "session_revocation_count",
                "list_model_calls", "count_model_calls", "commit_answer", "read_request_answer",
                "write_card", "read_card", "attempt_confirmations", "find_card", "answer_card", "supersede_card", "cancel_card",
                "session_run_lock", "unfinished_run_sessions", "settle_interrupted_runs", "claim_queued_run",
                "write_run_input", "retrieve_run_input", "run_inputs", "seal_draft",
                "edit_queued_run", "prioritize_queued_run", "reorder_queued_run"},
    "read": {"list_reports", "read_report", "get_artifact", "read_source_authorization", "read_attempt", "read_events", "read_answer", "read_request_answer", "read_history", "read_card",
             "snapshot_session_files", "list_sessions", "list_projects", "session_turn_records", "require_live_session"},
    "context": {"read_history", "read_history_prefix", "save_history_prefix", "session_cards", "request_context"},
    "sources": SOURCE_OPS,
    "evidence": {"read_request", "require_live_session", "put_artifact", "get_artifact", "get_artifact_text", "register_execution_result", "find_preparation", "read_execution", "named_table_ref",
                 "read_result", "list_attempt_results", "failed_method_ids", "read_answer", "read_request_answer", "result_origin_answer_id",
                 "list_session_answers", "answers_using_results", "delivered_result", "read_card", "last_committed_card", "read_attempt", "read_source", "read_source_description",
                 "read_source_authorization", "sources_are_readable", "read_history",
                 "read_legacy_file_reviews", "read_model_request_sha", "branch_has_answer", "branch_has_result",
                 "list_model_calls"},
}

PUBLIC_ENTRIES = {
    "runtime": ("api",), "sources": ("api", "read_api"), "analysis": ("api",),
    "evidence": ("read_api", "write_api"), "publication": ("api",), "context": ("api",),
    "llm": ("api",), "storage": ("api",), "read": ("api",),
}

ALLOWED = {
    "app": {**{f"{pkg}.{entry}": ALL for pkg, entries in PUBLIC_ENTRIES.items() for entry in entries},
            "contracts": ALL, "clients.web": ALL},
    "clients": {"runtime.api": ALL, "read.api": ALL, "contracts": ALL},
    "runtime": {"sources.api": ALL, "sources.read_api": ALL, "analysis.api": ALL,
                "read.api": {"file_page", "session_files"},
                "evidence.read_api": ALL, "publication.api": ALL, "context.api": ALL,
                "llm.api": ALL, "storage.api": STORAGE_OPS["runtime"], "contracts": ALL},
    "context": {"sources.read_api": ALL, "evidence.read_api": ALL,
                "storage.api": STORAGE_OPS["context"], "contracts": ALL},
    "read": {"sources.read_api": ALL, "evidence.read_api": ALL,
             "storage.api": STORAGE_OPS["read"], "contracts": ALL},
    "analysis": {"evidence.read_api": {"read_model", "read_ref"}, "sources.read_api": {"read_version"},
                 "evidence.write_api": ALL, "contracts": ALL},
    "publication": {"evidence.read_api": ALL, "contracts": ALL},
    "evidence": {"sources.read_api": ALL, "storage.api": STORAGE_OPS["evidence"], "contracts": ALL},
    "sources": {"storage.api": STORAGE_OPS["sources"], "contracts": ALL},
    "llm": {"contracts": ALL},
    "storage": {"contracts": ALL},
    "contracts": {},
}
