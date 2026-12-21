"""Run in the project environment. All input and model responses are synthetic."""
from contextlib import contextmanager
import json
from pathlib import Path
import re
import subprocess
import sys
from threading import Thread
from time import perf_counter
from tempfile import mkdtemp
from zipfile import ZipFile

sys.path[:0] = ["src", "tests"]
from conftest import app as fixture, final
from test_v03_branches import counts
from test_v04_exports import sample
from test_v04_illustrations import pair
from test_v04_reports import mixed_chart
from test_v04_retention import seed
from test_v02_table_export import export
from data_kratos.app import create_app
from data_kratos.clients import web
from data_kratos.clients.web import Web
from data_kratos.runtime.api import (confirm_source_description, delete_session, revoke_personal_version, submit_request,
                                     remove_source_binding, delete_personal_version)
from data_kratos.storage.api import read_source_version
from playwright.sync_api import sync_playwright

root = Path(mkdtemp(dir=".runtime", prefix="v04-e08-")).resolve()
out = Path("output/pdf") / root.name
out.mkdir(parents=True)
print(root, out, flush=True)
records = {"downloads": [], "reports": []}


@contextmanager
def visit(app, browser, sid):
    server, _ = Web(app).listen()
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    page = browser.new_page(locale="en-US", permissions=["clipboard-read", "clipboard-write"])
    page.set_default_timeout(20000)
    try:
        url, fragment = server.entry_url().split("#")
        page.goto(url+"?session_id="+sid+"#"+fragment)
        yield page
    finally:
        page.close()
        server.shutdown()
        server.server_close()
        thread.join()


def button(scope, label):
    return scope.get_by_role("button", name=label, exact=True)


def open_menu(page, aid):
    answer = page.locator('[data-answer="'+aid+'"]')
    more = button(answer, "More")
    # Settle the focus move between two answers before opening the popup.
    # A later scroll dismisses it, including one triggered by a focus change.
    more.focus()
    more.evaluate("e=>e.scrollIntoView({block:'center',behavior:'instant'})")
    page.evaluate("()=>new Promise(ok=>requestAnimationFrame(()=>requestAnimationFrame(ok)))")
    more.press("Enter")
    return page.locator(".sk-menu--float")


def open_preview(page, aid):
    page.locator("#save-report").wait_for(state="detached")
    open_menu(page, aid)
    # The item itself is what takes Enter; its text span is not focusable.
    page.get_by_role("menuitem", name="Save as report…").press("Enter")
    return page.locator("#save-report")


def save(page, aid, title):
    dialog = open_preview(page, aid)
    dialog.get_by_label("Title").fill(title)
    with page.expect_response(lambda r: r.url.endswith("/api/reports") and r.request.method == "POST") as response:
        button(dialog, "Save to my data").press("Enter")
    receipt = response.value.json()
    assert receipt["answer_id"] == aid
    records["reports"].append(receipt)
    # The dialog closes on its own; the toast is what confirms the save.
    dialog.wait_for(state="detached")
    page.get_by_text("Saved to reports", exact=True).last.wait_for()
    print(receipt, flush=True)
    return receipt["report_id"]


def library(page):
    button(page, "Data space").press("Enter")
    page.locator(".sk-list__seg").get_by_role("button", name=re.compile(r"^(Reports|已存报告)")).press("Enter")
    return page.locator("#reports")


def back_to_list(page):
    button(page.locator("header.sk-head"), re.compile(r"^(Reports|已存报告)$")).press("Enter")


def download(page, name, ext):
    labels = {"md": "Download Markdown (.md)", "zip": "Download Markdown and images (.zip)",
              "html": "HTML", "pdf": "PDF"}
    dialog = page.locator("#reports")
    start = perf_counter()
    with page.expect_download(timeout=40000) as event:
        with page.expect_response(lambda r: "/reports/" in r.url and r.url.endswith("/"+ext),
                                  timeout=40000) as response:
            button(dialog, labels[ext]).press("Enter")
        received = perf_counter()
        assert response.value.ok
    d = event.value
    ready = perf_counter()
    assert d.suggested_filename.endswith("."+ext)
    path = out/(name+"."+ext)
    d.save_as(path)
    stat = (path.name, d.suggested_filename, round(perf_counter()-start,3), path.stat().st_size)
    records["downloads"].append(stat)
    records.setdefault("timings_ms", {})[path.name] = dict(
        response=round((received-start)*1000), event=round((ready-received)*1000),
        disk=round((perf_counter()-ready)*1000), server=records.pop("server_ms"))
    print(stat, flush=True)


def run(browser):
    from contextlib import ExitStack
    from unittest.mock import patch

    export = web.report_export

    def timed_export(*args, **kwargs):
        start = perf_counter()
        result = export(*args, **kwargs)
        records["server_ms"] = round((perf_counter()-start)*1000)
        return result

    with patch.object(web, "report_export", timed_export), ExitStack() as guards:
        verify(browser, guards, patch)


def verify(browser, guards, patch):
    app = fixture.__wrapped__(root/"data", root/"config")
    sid, a, b, first = sample(app)
    app.transport.steps[:] = [lambda _: final("第二轮文字答复。<!--claims:none-->")]
    second = submit_request(app, sid, "另一轮问题")["answer_id"]
    other, src, summary = seed(app)
    only = export(app, other, src["ref"], ["csv","xlsx"])["answer"]["answer_id"]
    mixed = mixed_chart(app, other, src)
    figures, source, illustrated = pair(app)
    before = counts(app)
    revoke_personal_version(app, source["file_id"], source["file_version_id"], "revoke-figures")
    with visit(app, browser, figures) as page:
        save(page, illustrated["answer_id"], "Illustrations")
    delete_session(app, figures)
    records["before"] = before
    with visit(app, browser, sid) as page:
        answer = page.locator('[data-answer="'+first+'"]')
        page.locator('[data-answer="'+second+'"]').wait_for()
        button(answer,"Copy answer").click()
        answer.get_by_text("Copied", exact=True).wait_for()
        assert "ORD-0056" in page.evaluate("navigator.clipboard.readText()")
        if "--word" in sys.argv:
            subprocess.run(["pwsh.exe", "-NoProfile", "-NonInteractive", "-File", "tests/web/v04_word.ps1",
                            str((out/"paste.docx").resolve())], check=True, timeout=120, creationflags=subprocess.CREATE_NO_WINDOW)
        rid = save(page, first, "Order report")
        save(page, second, "Text only")
        confirm_source_description(app, sid, a["ref"], 1,
                                   {"grain": "新版定义", "columns":{"A":{"meaning":"调整后口径", "unit":"美元"}}})
        a_id = read_source_version(app.store, sid, "alpha", 1)["source_id"]
        remove_source_binding(app, sid, a_id, "detach-a")
        page.reload()
        save(page, first, "Detached")
        dialog = library(page)
        button(dialog, "Order report").press("Enter")
        dialog.get_by_text("Source removed from the original chat", exact=False).wait_for()
        button(dialog, "Preview original").press("Enter")
        dialog.get_by_text("5", exact=True).last.wait_for()
        button(dialog, "Hide original").press("Enter")
        # Renaming opens a dialog of its own; only the title changes there.
        button(dialog, "Rename").press("Enter")
        rename = page.locator("#rename-report")
        rename.get_by_label("Title").fill("订单报告 Sales 56")
        # Rename refreshes the data-space list. Its integrity check reads
        # still-authorized personal files independently of the report.
        # Finish that refresh before isolating export reads below.
        with page.expect_response(lambda r: r.url.endswith("/rename")), \
                page.expect_response(lambda r: r.url.endswith("/api/personal-files")) as refresh:
            button(rename, "Save").press("Enter")
        refresh.value.finished()
        rename.wait_for(state="detached")
        page.get_by_text("Renamed", exact=True).wait_for()
        revoke_personal_version(app, b["file_id"], b["file_version_id"], "revoke-b")
        # Once withdrawn neither report nor export may read either source.
        original = Path.read_bytes
        def guard(path):
            if path.name in {a["sha256"], b["sha256"], source["sha256"]}:
                (root/"unexpected-original").touch()
                raise AssertionError("unexpected original read")
            return original(path)
        guards.enter_context(patch.object(Path, "read_bytes", guard))
        for fmt in ["html","zip","pdf"]:
            download(page,"one-withdrawn",fmt)
        revoke_personal_version(app, a["file_id"], a["file_version_id"], "revoke-a")
        delete_personal_version(app, b["file_id"], b["file_version_id"], "delete-b")
        for fmt in ["html","zip","pdf"]:
            download(page,"all-withdrawn",fmt)
        assert counts(app) == before
    delete_session(app, sid)
    cold = create_app(root/"data", root/"config")
    with visit(cold, browser, other) as page:
        # A round that delivered files only cannot be saved: the menu says so instead of opening the dialog.
        menu = open_menu(page, only)
        assert menu.get_by_role("menuitem", name="Save as report…").is_disabled()
        menu.get_by_text("This round delivered files only. Download them from the answer.", exact=True).wait_for()
        page.keyboard.press("Escape")
        menu.wait_for(state="detached")
        save(page, mixed, "Mixed")
        save(page, summary, "Rate")
        dialog = library(page)
        button(dialog, "Illustrations").press("Enter")
        dialog.get_by_text("Source chat deleted", exact=True).wait_for()
        assert dialog.locator("[data-original]").get_attribute("data-original") == illustrated["answer_id"]
        for fmt in ("html", "zip", "pdf"):
            download(page, "illustrations", fmt)
        if "--timing" in sys.argv:
            for i in range(12):
                for fmt in (("html", "zip") if i % 2 else ("zip", "html")):
                    download(page, f"repeat-{i}", fmt)
                    measurement = records["timings_ms"][f"repeat-{i}.{fmt}"]
                    print(measurement, flush=True)
                    if max(measurement.values()) > 10000:
                        break
                if max(measurement.values()) > 10000:
                    break
        back_to_list(page)
        button(dialog, "Mixed").press("Enter")
        for fmt in ["html","zip","pdf"]:
            download(page, "mixed", fmt)
        back_to_list(page)
        button(dialog, "Rate").press("Enter")
        for fmt in ["md","html","pdf"]:
            download(page,"rate",fmt)
        back_to_list(page)
        button(dialog, "Text only").press("Enter")
        download(page,"text","md")
        back_to_list(page)
        button(dialog, "订单报告 Sales 56").press("Enter")
        dialog.get_by_text("Source chat deleted", exact=True).wait_for()
        assert dialog.locator("[data-original]").get_attribute("data-original") == first
        for fmt in ["html","zip","pdf"]:
            download(page,"orders",fmt)
        button(page,"Settings").click()
        page.get_by_label("Display language").select_option("zh")
        button(page.locator("#settings"), "关闭").click()
        page.locator(".sk-list__seg").get_by_role("button", name=re.compile(r"^已存报告")).press("Enter")
        button(dialog, "订单报告 Sales 56").press("Enter")
        dialog.get_by_text("来源会话已删除", exact=True).wait_for()
        assert "合计 17 元" in dialog.inner_text()
        assert "美元" not in dialog.inner_text()
        # Leaving a report goes back to its list; the data space itself is left through the rail.
        back_to_list(page)
        assert "合计 17 元" not in dialog.inner_text()
        assert not (root/"unexpected-original").exists()
        guards.close()
        assert counts(cold) == before
        records["after"] = counts(cold)
        records["rid"] = rid
        records["edge"] = browser.version
        (out/"run.json").write_text(json.dumps(records,ensure_ascii=False,indent=2),encoding="utf8")
    # All servers have stopped. Only local files can now be used.
    offline = browser.new_page(offline=True)
    offline.goto((out/"orders.html").resolve().as_uri())
    assert offline.locator("table").count()==2
    for table in offline.locator("table").all():
        assert table.locator("thead th").count()==19 and table.locator("tbody tr").count()==56
        assert "ORD-0056" in table.locator("tbody tr").last.inner_text()
    assert offline.locator("img").evaluate_all("xs=>xs.map(i=>i.naturalWidth)")==[1650,1650]
    assert "PRIVATE-" not in offline.locator("body").inner_text()
    offline.close()
    for name in ("one-withdrawn","all-withdrawn","orders"):
        with ZipFile(out/(name+".zip")) as z:
            assert z.namelist()==["report.md","images/figure-001.png","images/figure-002.png"]
            assert z.read(z.namelist()[1]) != z.read(z.namelist()[2])
            md=z.read("report.md").decode()
            assert "ORD-0056" in md and "PRIVATE-" not in md and "17 元" in md
    with ZipFile(out/"mixed.zip") as z:
        assert z.namelist() == ["report.md","images/figure-001.png"]
        assert "SECRET-" not in z.read("report.md").decode()
    print("OFFLINE PASS", flush=True)


if __name__ == "__main__":
    with sync_playwright() as engine:
        browser = engine.chromium.launch(channel="msedge", headless="--word" not in sys.argv, args=["--window-position=-3000,20"])
        try:
            run(browser)
        finally:
            browser.close()
