"""Project the currently authorized material of a formal answer for reproduction."""

from hashlib import sha256
from pathlib import PurePath
from platform import platform, python_version

from data_kratos.contracts.codec import encode
from data_kratos.contracts.errors import Corrupt, Denied, ExportFailed, Invalid, KratosError, Missing, Unavailable
from data_kratos.contracts.ids import source_ref
from data_kratos.evidence.read_api import AUDIT_BASIS_LOST, _render_download, answer_view, load_artifact, read_ref
from data_kratos.sources.read_api import check_read_access, reproduction_source
from data_kratos.storage.api import (get_artifact, list_model_calls, read_answer, read_attempt, read_execution,
                                     read_result, read_source_description)


def _usage(store, record, view):
    owner, request = record["session_id"], record["request_id"]
    if (view["redacted"] or view["delivery"] != record["delivery"] or AUDIT_BASIS_LOST in view["notes"]
            or any(row.get("status") in ("revoked", "deleted") for row in view["sources"])):
        return {"scope": "request", "status": "restricted", "calls": [], "tokens": {}}
    calls = []
    for call in list_model_calls(store, owner, request):
        reported = call["usage"] or {}
        parts = {"input": reported.get("prompt_tokens"), "output": reported.get("completion_tokens"),
                 "total": reported.get("total_tokens"),
                 "cached_input": (reported.get("prompt_tokens_details") or {}).get("cached_tokens"),
                 "reasoning": (reported.get("completion_tokens_details") or {}).get("reasoning_tokens")}
        tokens = {key: value if type(value) is int and value >= 0 else None for key, value in parts.items()}
        calls.append({**{key: call[key] for key in ("call_id", "purpose", "attempt_id", "termination", "returned_model")},
                      "provider_tokens": tokens})
    totals = {}
    for metric in ("input", "output", "total", "cached_input", "reasoning"):
        known = [call["provider_tokens"][metric] for call in calls if call["provider_tokens"][metric] is not None]
        totals[metric] = {"known_sum": sum(known), "reported_calls": len(known), "unknown_calls": len(calls) - len(known)}
    return {"scope": "request", "status": "available", "dispatches": len(calls), "calls": calls, "tokens": totals}


def answer_usage(store, session_id, answer_id):
    view = answer_view(store, session_id, answer_id)
    return _usage(store, read_answer(store, answer_id), view)


def _reason(error):
    if isinstance(error, Denied):
        return "revoked" if error.reason == "revoked" else "out_of_scope"
    if isinstance(error, Corrupt):
        return "corrupt"
    if isinstance(error, (Missing, Unavailable)):
        return "missing"
    return "export_failed" if isinstance(error, ExportFailed) else "not_delivered"


def materials(store, session_id, answer_id, selected, include_files):
    view = answer_view(store, session_id, answer_id)
    record = read_answer(store, answer_id)
    delivered = set(record["products"])
    chosen = list(dict.fromkeys(selected or record["products"]))
    if any(ref not in delivered for ref in chosen):
        raise Invalid("复现结果须来自此正式答复", ["ref"])
    scoped = selected is not None
    visible = {item["ref"]: item for item in view["product_views"]}
    blocks = [block for block in view["blocks"] if not scoped or block["refs"] and set(block["refs"]) <= set(chosen)]
    notes = [] if scoped else view["notes"]
    answer = {"answer_id": answer_id, "request_id": view["request_id"], "created_at": view["created_at"],
              "delivery": view["delivery"], "blocks": blocks, "notes": notes,
              "body": "\n\n".join([*(block["text"] for block in blocks), *notes]),
              "citations": {name: ref for name, ref in view["citations"].items() if not scoped or ref in chosen}}
    entries = {"answer.json": encode(answer)}
    manifest = {"format": "data-kratos.reproduction@1", "answer_id": answer_id, "answer": "answer.json",
                "selected": chosen, "results": [], "sources": [], "executions": [], "files": [], "missing": [],
                "model_usage": _usage(store, record, view),
                "reader_environment": {"python": python_version(), "platform": platform()}}
    seen, executions, sources, check_shas = set(), {}, {}, set()
    pending = list(reversed(chosen))
    while pending:
        ref = pending.pop()
        if ref in seen:
            continue
        seen.add(ref)
        try:
            result = read_ref(store, session_id, ref, load=False)
            if result["status"] != "available" or (ref in chosen and ref not in visible):
                state = result["status"] if result["status"] != "available" else "out_of_scope"
                manifest["missing"].append({"result": ref, "reason": state})
                continue
            saved = read_result(store, ref)
            artifact = load_artifact(store, saved)
        except KratosError as error:
            manifest["missing"].append({"result": ref, "reason": _reason(error)})
            continue
        path = f"results/{len(manifest['results']) + 1}.json"
        if result["kind"] == "export":
            artifact = encode({**{key: result["meta"].get(key) for key in ("title", "scope", "parent_ref")},
                               "formats": visible.get(ref, {}).get("files", [])})
        entries[path] = artifact
        manifest["results"].append({"ref": ref, "kind": result["kind"], "parents": result["parents"],
                                    "source_ids": result["depends"], "execution_id": result["execution_id"],
                                    "sha256": sha256(artifact).hexdigest(), "original_sha256": saved["artifact_sha"],
                                    "path": path})
        if result["execution_id"] not in executions:
            execution = read_execution(store, result["execution_id"])
            if execution is not None:
                executions[result["execution_id"]] = execution
                for item in execution["inputs"]:
                    if item.get("source_id") in result["depends"]:
                        sources.setdefault(item["source_id"], []).append(item)
                for identity in result["depends"]:
                    sources.setdefault(identity, [])
        pending.extend(reversed(result["parents"]))
    granted = set()
    for identity, bindings in sources.items():
        binding = _source(store, session_id, identity, bindings, manifest, entries, check_shas)
        if binding:
            granted.add(binding)
    for execution in executions.values():
        _execution(store, execution, manifest, entries, check_shas)
    _files(store, session_id, record, view, visible, chosen, include_files, manifest, entries)
    manifest["status"] = "partial" if manifest["missing"] or (view["redacted"] and not scoped) else "available"
    return manifest, entries, (view, check_shas, granted)


def _source(store, session_id, identity, bindings, manifest, entries, check_shas):
    try:
        record, data, representation, binding = reproduction_source(store, session_id, identity)
    except KratosError as error:
        manifest["missing"].append({"source_id": identity, "reason": _reason(error)})
        return
    suffix = PurePath(record["filename"]).suffix if representation == "original" else ".json"
    path = f"sources/{identity}/data{suffix}"
    entries[path] = data
    check_shas.add(record["sha256"])
    revisions = dict.fromkeys(item["description_revision"] for item in bindings if item.get("description_revision"))
    metadata = {key: record[key] for key in ("source_id", "file_id", "file_version_id", "version", "worksheet",
                                            "format", "parser", "row_count", "columns")}
    metadata.update(ref=source_ref(record["name"], record["version"]), sha256=record["sha256"], path=path,
                    representation=representation, packaged_sha256=sha256(data).hexdigest(),
                    descriptions=[read_source_description(store, identity, revision) for revision in revisions])
    if record["format"] == "sqlite-snapshot":
        metadata["query"] = record["table_info"]
    manifest["sources"].append(metadata)
    return binding


def _execution(store, execution, manifest, entries, check_shas):
    receipt = execution["receipt"]
    identity = execution["execution_id"]
    spec = {key: value for key, value in execution["spec"].items() if key != "code"}
    item = {key: execution[key] for key in ("execution_id", "mode", "status", "started_at", "finished_at")}
    item.update(spec=spec, inputs=execution["inputs"], environment=receipt.get("environment") or receipt.get("versions"),
                receipt={key: receipt[key] for key in ("runtime", "limits", "sample", "effects", "reads")
                         if key in receipt})
    code_sha = spec.get("code_sha256")
    if code_sha:
        try:
            code = get_artifact(store, code_sha)
        except KratosError as error:
            manifest["missing"].append({"execution": identity, "member": "code", "reason": _reason(error)})
        else:
            path = f"executions/{identity}.py"
            item["code"] = path
            entries[path] = code
            check_shas.add(code_sha)
    manifest["executions"].append(item)


def _files(store, session_id, record, answer, visible, chosen, include, manifest, entries):
    # A missing reproduction input is already listed at result level. It does
    # not make the originally delivered formats into unfulfilled requests.
    reproduced = {row["ref"] for row in manifest["results"]}
    chosen = [ref for ref in chosen if ref in reproduced]
    allowed = {(ref, file["format"]): file for ref in chosen if ref in visible for file in visible[ref]["files"]}
    attempt = read_attempt(store, record["attempt_id"])
    facts = (attempt or {}).get("facts", {})
    claimed = {item["id"]: item.get("ref") for item in (facts.get("candidate") or {}).get("items", [])}
    aliases = {result["product_ref"]: ref for ref, result in visible.items() if result["product_ref"]
               and read_result(store, ref)["attempt_id"] == record["attempt_id"]}
    for item in facts.get("delivery_items", []):
        if item.get("kind") != "file":
            continue
        declaration = claimed.get(item["id"])
        ref = item.get("ref") or aliases.get(declaration, declaration)
        if ref in chosen and ref in visible and (ref, item.get("format")) not in allowed:
            manifest["missing"].append({"result": ref, "format": item.get("format"),
                                        "item": item["id"], "reason": "not_delivered"})
    result_cache = {}
    for (ref, fmt), file in allowed.items():
        if file["status"] != "available":
            manifest["missing"].append({"result": ref, "format": fmt, "reason": file["status"]})
        elif include:
            try:
                if ref not in result_cache:
                    result_cache[ref] = read_ref(store, session_id, ref)
                view = result_cache[ref]
                if view["status"] != "available":
                    manifest["missing"].append({"result": ref, "format": fmt, "reason": view["status"]})
                    continue
                original = _render_download(store, session_id, view, fmt, answer)
            except KratosError as error:
                manifest["missing"].append({"result": ref, "format": fmt, "reason": _reason(error)})
            else:
                path = f"files/{len(manifest['files']) + 1}.{fmt}"
                entries[path] = original["data"]
                manifest["files"].append({"result": ref, "format": fmt, "path": path,
                                          "sha256": sha256(original["data"]).hexdigest()})
        else:
            manifest["files"].append({"result": ref, "format": fmt})


def still_current(store, session_id, answer_id, scope):
    view, checks, granted = scope
    if answer_view(store, session_id, answer_id) != view:
        return False
    try:
        for source_id in granted:
            check_read_access(store, session_id, source_id)
        for digest in checks:
            get_artifact(store, digest)
    except KratosError:
        return False
    return True
