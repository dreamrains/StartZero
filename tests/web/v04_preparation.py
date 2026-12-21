"""V04-12 preview clues from the selected sheet and changes after successful replacement."""
from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import Thread
import sys

from openpyxl import Workbook
from openpyxl.styles import PatternFill
from playwright.sync_api import expect, sync_playwright

sys.path[:0] = ["src", "tests"]
from conftest import app as fixture
from data_kratos.clients.web import Web
from data_kratos.runtime import api


def verify(app, browser):
    book = Workbook()
    sheet = book.active
    sheet.title = "2026-01"
    sheet.append(["销售明细"])
    sheet.merge_cells("A1:C1")
    sheet.append(["订单号", "实付(元)", "核对"])
    sheet.append(["001", 30, "=B3"])
    sheet["B3"].fill = PatternFill(patternType="solid", fgColor="FF0000")
    sheet.append(["002", 20, 20])
    sheet.append(["总计", 50, 50])
    book.create_sheet("2026-02").append(["private_marker"])
    buf = BytesIO()
    book.save(buf)
    server, _ = Web(app).listen()
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for locale in ("en-US", "zh-CN"):
            cn = locale == "zh-CN"
            sid = api.open_session(app)
            ticket = api.start_source_import(app, sid, "orders.xlsx", buf.getvalue())
            api.select_source_sheet(app, sid, ticket["ticket_id"], sheet.title)
            page = browser.new_page(locale=locale)
            page.set_default_timeout(10000)
            url, token = server.entry_url().split("#")
            page.goto(url + "?session_id=" + sid + "#" + token)
            # What the file holds is the card at the start of the thread; the sources panel opens from the header.
            overview = page.locator(".sk-profile")
            expect(overview).to_contain_text("版式线索" if cn else "Check layout")
            expect(overview).not_to_contain_text("private_marker")
            page.locator(".sk-head").get_by_role("button", name=re.compile(r"个来源| sources?$")).click()
            details = page.locator("#source-details")
            for expected in ("A1:C1", "C3", "B3", "第 4 行第 2 列" if cn else "row 4, column 2"):
                expect(details).to_contain_text(expected)
            expect(details).to_contain_text("不能据此认定为合计行" if cn else "does not establish a total row")
            expect(details).not_to_contain_text("private_marker")
            details.get_by_role("button", name="上传新版本" if cn else "Upload new version").click()
            page.locator("#upload").set_input_files(dict(name="orders.csv", mimeType="text/csv",
                                                         buffer=b"order,amount,new_flag\n001,30,1\n002,20,1\n"))
            page.locator("#upload-dialog button[type=submit]").click()
            # The replacement leaves its note in the thread, after the round that was last.
            swap = page.locator(".sk-swap")
            expect(swap).to_contain_text("新增列" if cn else "Added columns")
            expect(swap).to_contain_text("缺少列" if cn else "Missing columns")
            expect(swap).to_contain_text("new_flag")
            expect(overview).not_to_contain_text("版式线索" if cn else "Check layout")
            page.close()
            print(locale, "selected sheet, clues and replacement passed")
        assert not app.transport.sent
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


if __name__ == "__main__":
    with TemporaryDirectory(dir=".runtime") as directory, sync_playwright() as engine:
        root = Path(directory).resolve()
        browser = engine.chromium.launch(channel="msedge")
        try:
            verify(fixture.__wrapped__(root / "data", root / "config"), browser)
        finally:
            browser.close()
