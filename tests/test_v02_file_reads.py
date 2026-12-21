"""V02-07 文件按页读回、访问隔离以及枚举时点。"""

import json
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from threading import Event

import pytest
from conftest import final, last_packet, tool, verdict

from data_kratos.clients.web import Web
from data_kratos.contracts.clock import now
from data_kratos.contracts.errors import Invalid
from data_kratos.contracts.file_refs import file_ref
from data_kratos.contracts.ids import new_id
from data_kratos.evidence.write_api import register_result
from data_kratos.read import _files
from data_kratos.read.api import file_page, session_files
from data_kratos.runtime.api import open_session, submit_request


SHORT = '\ufeff地区,备注\r\n杭州,"𠮷🙂\r中"\r\n'.encode("utf-8")
LONG = '\ufeff地区,备注\r\n杭州,"𠮷🙂\r中{}"\r\n'.format("字" * 2300).encode("utf-8")


def _url(session, route):
    return f"/api/sessions/{session}/{route}"


def _call(web, session, route, query=None, body=None):
    return web.handle("POST" if body is not None else "GET", _url(session, route),
                      {key: [str(value)] for key, value in (query or {}).items()}, body or b"")[:2]


def _upload(web, session, name, data, command_id=None):
    params = {"filename": name, **({"command_id": command_id} if command_id else {})}
    code, receipt = _call(web, session, "sources", params, body=data)
    assert code == 200, receipt
    return receipt


def _output(app, session, name, raw, *, parents=(), depends=()):
    execution = {"execution_id": new_id("execution"), "session_id": session, "attempt_id": new_id("attempt"),
                 "request_id": new_id("request"), "call_id": new_id("call"), "mode": "python", "spec": {},
                 "inputs": [], "status": "completed", "started_at": now(), "finished_at": now(), "receipt": {}}
    [item] = register_result(app.store, execution, [{"name": name, "kind": "stdout", "data": raw, "meta": {},
                                                     "depends": depends, "parents": parents}])["results"]
    result = item["ref"]
    return result, file_ref("result", result.removeprefix("result:"))


def _receipt(path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def test_web_pages_reconstruct_original_utf8_crlf_and_cold_identity(app, tmp_path):
    web, session = Web(app), open_session(app)
    uploaded = _upload(web, session, "混合换行.csv", LONG, "known-upload")
    ref = uploaded["file_ref"]
    digest = sha256(LONG).hexdigest()
    query = {"ref": ref, "max_chars": 1}
    code, first = _call(web, session, "files/page", query)
    assert code == 200 and first["content"] == "\ufeff" and first["sha256"] == digest
    assert (first["offset"], first["end_offset"], first["next_offset"], first["total_bytes"]) == (0, 1, 1, len(LONG))
    pages = [first]
    while not pages[-1]["eof"]:
        offset = pages[-1]["next_offset"]
        width = 1 if offset < 25 else 2000
        code, following = _call(web, session, "files/page", {"ref": ref, "offset": offset,
                                "max_chars": width, "expected_sha256": first["sha256"]})
        assert code == 200 and following["offset"] == offset and following["sha256"] == digest
        assert following["end_offset"] - offset == following["returned_chars"] <= width
        pages.append(following)
    rebuilt = "".join(page["content"] for page in pages).encode("utf-8")
    assert rebuilt == LONG and sha256(rebuilt).hexdigest() == first["sha256"]
    assert any(page["content"] == "𠮷" for page in pages) and any(page["content"] == "🙂" for page in pages)
    assert first["total_chars"] == len(LONG.decode("utf-8")) < len(LONG)
    code, end = _call(web, session, "files/page", {"ref": ref, "offset": first["total_chars"]})
    assert code == 200 and end["content"] == "" and end["next_offset"] is None and end["eof"]
    code, short = _call(web, session, "files/page", {"ref": "file:upload:known-upload"})
    assert code == 200 and short["ref"] == ref and short["returned_chars"] == 2000
    code, updated = _call(web, session, "sources/混合换行/replace", {"filename": "混合换行.csv", "expected_version": 1},
                          body=SHORT.replace("杭州".encode(), "苏州".encode()))
    assert code == 200 and updated["file_ref"] != ref and updated["file_id"] == uploaded["file_id"]
    assert _call(web, session, "files/page", query)[1] == first
    _, empty_ref = _output(app, session, "empty", b"")
    code, empty = _call(web, session, "files/page", {"ref": empty_ref})
    assert code == 200 and empty["content"] == "" and empty["total_bytes"] == 0 and empty["eof"]
    rebuilt_path = tmp_path / "reconstructed.csv"
    rebuilt_path.write_bytes(rebuilt)
    _receipt(tmp_path / "receipt.json", {"source": uploaded, "pages": pages, "end": end, "empty": empty,
                                         "after_replace": updated, "reconstructed_sha256": digest})


def test_session_and_revoked_sources_and_result_lineage(app, tmp_path):
    web, home, other = Web(app), open_session(app), open_session(app)
    left = _upload(web, home, "同名.csv", SHORT)
    right_bytes = SHORT.replace("杭州".encode(), "北京".encode())
    right = _upload(web, other, "同名.csv", right_bytes)
    source_id = left["file_ref"].split(":", 2)[2]
    parent, _ = _output(app, home, "stdout", b'{"text":"raw"}', depends=[source_id])
    _, derived = _output(app, home, "derived", b'{"text":"child"}', parents=[parent])
    assert _call(web, home, "files/page", {"ref": derived})[1]["content"] == '{"text":"child"}'
    denied = [_call(web, other, "files/page", {"ref": ref}) for ref in (left["file_ref"], derived)]
    assert all(code == 403 and "其他会话" in reply["detail"] and "同名" not in reply["detail"] for code, reply in denied)
    assert _call(web, other, "files/page", {"ref": right["file_ref"]})[1]["content"].encode() == right_bytes
    assert _call(web, home, f"sources/{left['ref']}/revoke", body=b"{}")[0] == 200
    revoked = [_call(web, home, "files/page", {"ref": ref}) for ref in (left["file_ref"], derived)]
    assert all(code == 403 and "撤销" in reply["detail"] and "同名" not in reply["detail"] for code, reply in revoked)
    home_list = _call(web, home, "files", {"pattern": "*.csv"})[1]
    assert home_list["files"] == [] and home_list["omitted"]
    other_list = _call(web, other, "files", {"pattern": "*.csv"})[1]
    assert [item["ref"] for item in other_list["files"]] == [right["file_ref"]]
    _receipt(tmp_path / "receipt.json", {"cross_session": denied, "revoked": revoked,
             "revoked_catalog": home_list, "other_catalog": other_list})


def test_snapshot_excludes_source_and_result_registered_mid_enumeration(app, monkeypatch, tmp_path):
    web, session = Web(app), open_session(app)
    start = _upload(web, session, "old.csv", SHORT)
    captured, resume = Event(), Event()
    snapshot = _files.snapshot_session_files

    def pause_after_snapshot(store, session_id):
        result = snapshot(store, session_id)
        if not captured.is_set():
            captured.set()
            assert resume.wait(10), "枚举没有收到继续信号"
        return result

    monkeypatch.setattr(_files, "snapshot_session_files", pause_after_snapshot)
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(_call, web, session, "files")
        try:
            assert captured.wait(10), "枚举尚未取到快照"
            late = _upload(web, session, "new.csv", SHORT)
            _, output = _output(app, session, "new-output", b'{"text":"later"}')
        finally:
            resume.set()
        code, during = pending.result(timeout=10)
    assert code == 200 and not during["omitted"] and not during["limited"]
    refs = {item["ref"] for item in during["files"]}
    assert start["file_ref"] in refs and late["file_ref"] not in refs and output not in refs
    code, after = _call(web, session, "files")
    actual = {item["ref"] for item in after["files"]}
    assert code == 200 and actual == refs | {late["file_ref"], output}
    assert [(file["path"], file["ref"]) for file in after["files"]] == sorted(
        (file["path"], file["ref"]) for file in after["files"])
    limited = _call(web, session, "files", {"pattern": r"sources\*.csv", "limit": 1})[1]
    assert limited["limited"] and len(limited["files"]) == 1 and not limited["omitted"]
    assert _call(web, session, "files", {"pattern": "nomatches/*"})[1]["files"] == []
    empty = open_session(app)
    assert _call(web, empty, "files", {"pattern": "sources/*"})[1]["files"] == []
    static = _call(web, session, "files/page", {"ref": "file:method:describe.numeric@1"})[1]
    assert json.loads(static["content"])["id"] == "describe.numeric@1"
    _receipt(tmp_path / "receipt.json", {"snapshot": during, "fresh": after, "limited": limited,
                                         "new_source": late["file_ref"], "new_result": output})


def test_invalid_page_locations_and_failed_originals(app, tmp_path):
    web, session = Web(app), open_session(app)
    source = _upload(web, session, "valid.csv", SHORT)
    ref = source["file_ref"]
    rejected = {}
    for key, options in {"beyond_end": {"offset": 9999}, "zero_page": {"max_chars": 0},
                         "oversize": {"max_chars": 2001}, "malformed_sha": {"expected_sha256": "bad"},
                         "changed_sha": {"expected_sha256": "0" * 64}, "absolute_ref": {"ref": "/file"}}.items():
        code, reason = _call(web, session, "files/page", {"ref": ref, **options})
        assert code == (409 if key == "changed_sha" else 400), reason
        rejected[key] = {"status": code, **reason}
    for pattern in ("/sources/*", "../sources/*", r"C:\sources\*", r"\\share\files\*"):
        assert _call(web, session, "files", {"pattern": pattern})[0] == 400
    with pytest.raises(Invalid):
        file_page(app, session, ref, max_chars=True)
    with pytest.raises(Invalid):
        session_files(app, session, limit=False)
    code, bad = _call(web, session, "sources", {"filename": "gb.tsv"}, body="值\t数\n深圳\t0\n".encode("gb18030"))
    assert code == 400 and "UTF-8" in bad["detail"]
    workbook = Path("docs/design/evidence/v0.2-preflight/samples/orders.xlsx").read_bytes()
    ticket = _upload(web, session, "二进制.xlsx", workbook)
    code, result = _call(web, session, "files/page", {"ref": f"file:upload:{ticket['ticket_id']}"})
    assert code == 400 and "工作表" in result["detail"]
    assert not any(item["path"].endswith(".xlsx") for item in _call(web, session, "files")[1]["files"])

    digest = source["sha256"]
    original = app.store.root / "artifacts" / digest[:2] / digest
    original.write_bytes(b"changed")
    code, corrupt = _call(web, session, "files/page", {"ref": ref})
    assert code == 400 and corrupt["error"] == "Corrupt"
    original.unlink()
    code, missing = _call(web, session, "files/page", {"ref": ref})
    assert code == 404 and missing["error"] == "Missing"
    current = _call(web, session, "files", {"pattern": "sources/*"})[1]
    assert current["files"] == [] and current["omitted"]
    _receipt(tmp_path / "receipt.json", {"rejected": rejected, "corrupt": corrupt, "missing": missing,
                                         "unsupported_encoding": bad, "partial": current})


def test_model_inspect_pages_then_drops_revoked_file_from_next_view(app, tmp_path):
    web, session = Web(app), open_session(app)
    source = _upload(web, session, "授权材料.csv", SHORT)
    ref = source["file_ref"]

    def read_listed(body):
        listing = json.loads(body["messages"][-1]["content"])
        [entry] = listing["files"]
        assert (entry["ref"], entry["sha256"]) == (ref, source["sha256"])
        return tool("file_part", "inspect", kind="file", ref=entry["ref"], max_chars=2000, expected_sha256=entry["sha256"])

    app.transport.steps[:] = [lambda body: tool("file_list", "inspect", kind="files", pattern="sources/*.csv"),
                              read_listed, lambda body: final("已读到授权文件。<!--claims:none-->"),
                              lambda body: verdict("b1")]
    original = submit_request(app, session, "查看授权文件的原始字节")
    assert original["answer_id"]
    original_page = last_packet(app.transport.sent, "file_part")
    assert original_page["content"].encode() == SHORT
    assert _call(web, session, f"sources/{source['ref']}/revoke", body=b"{}")[0] == 200
    offset = len(app.transport.sent)
    app.transport.steps[:] = [lambda body: tool("after_revoke", "inspect", kind="file", ref=ref),
                              lambda body: final("该文件现在无权读取。<!--claims:none-->")]
    follow = submit_request(app, session, "再读一次刚才的文件")
    denial = last_packet(app.transport.sent, "after_revoke")
    assert denial["reason"] == "revoked" and "content" not in denial
    next_view = app.transport.sent[offset]["body"]["messages"]
    assert "𠮷" not in json.dumps(next_view, ensure_ascii=False)
    assert ref not in json.dumps(next_view, ensure_ascii=False)
    assert follow["answer_id"]
    _receipt(tmp_path / "receipt.json", {"page": original_page, "denial": denial, "view_after_revoke": next_view,
                                         "original_answer": original["answer_id"], "followup": follow["answer_id"]})
