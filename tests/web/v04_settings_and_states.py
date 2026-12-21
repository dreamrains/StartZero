"""E03 and E07. New synthetic sessions, live HTTP, controlled model responses."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread, Event
import json
import sys

sys.path[:0] = ["src", "tests"]
from conftest import app as fixture, final, handoff, last_packet, tool, verdict
from data_kratos.clients.web import Web
from data_kratos.llm._wire import TransportError
from data_kratos.runtime.api import (open_session, submit_request, start_request, cancel_attempt, upload_source)
from data_kratos.read.api import result_file, session_turns
from test_t13_confirmation import waiting_for
from playwright.sync_api import expect, sync_playwright


def test_states(app, browser):
    page = browser.new_page(locale="en-US")
    page.set_default_timeout(10000)
    server, _ = Web(app).listen()
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def visit(sid):
        url, token = server.entry_url().split("#")
        page.goto(url + "?session_id=" + sid + "#" + token)
        expect(page.locator("#question")).to_be_visible()

    def settings():
        page.get_by_role("button", name="Settings", exact=True).click()
        page.get_by_role("button", name="Run & send", exact=True).click()
        # The switch is on when free Python is off.
        return page.get_by_role("checkbox", name="Disable free Python", exact=False)

    def button(text):
        return page.get_by_role("button", name=text, exact=True)

    def total():
        return tool("sum", "run_analysis", mode="method", method="aggregate.groups@1",
                    inputs=[{"name": "t", "ref": src["ref"]}],
                    args={"input": "t", "group_by": [], "aggregations": [{"name": "total", "op": "SUM", "column": "paid"}]})

    hold, ready = Event(), Event()

    def blocked(_):
        ready.set()
        assert hold.wait(80)
        return final("late<!--claims:none-->")

    try:
        idle, sid = open_session(app), open_session(app)
        src = upload_source(app, sid, "orders.csv", b"paid\n1\n3\n")
        for enabled in [False, True]:
            visit(idle)
            box = settings()
            with page.expect_response(lambda r: r.url.endswith("/api/settings/execution")) as response:
                box.click()
            assert response.value.json()["python_enabled"] is enabled
            expect(box).to_be_checked(checked=not enabled)
            expect(box).to_be_enabled()
            expect(box).to_be_focused()
            page.keyboard.press("Escape")
            expect(page.locator("#settings")).to_have_count(0)
            page.reload()
            expect(settings()).to_be_checked(checked=not enabled)
            page.keyboard.press("Escape")
            app.transport.steps[:] = [lambda _: total(),
                lambda _: final(handoff("合计 4。[[p1]]", {"kind":"table", "ref":"p1"})), lambda _: verdict("b1")]
            state = submit_request(app, sid, "求 paid 之和")
            assert state["state"] == "committed"
            csv = result_file(app, sid, last_packet(app.transport.sent, "sum")["results"][0]["ref"], "csv", state["answer_id"])["data"]
            assert csv.decode("utf-8-sig").splitlines() == ["total", "4"]
            print("E03", enabled, state["state"], csv, flush=True)

        visit(idle)
        row = page.locator(".sz-session-row").filter(has_text="求 paid 之和")
        expect(row.locator(".sk-row__status")).to_have_count(1)
        page.reload()
        expect(row.locator(".sk-row__status")).to_have_count(1)
        row.locator(".sk-row__btn").click()
        expect(page.locator('[data-answer="' + state["answer_id"] + '"]')).to_be_visible()
        expect(row.locator(".sk-row__status")).to_have_count(0)
        expect(page.locator("[data-attention]")).to_have_count(0)
        print("E07 full passed", flush=True)
        visit(idle)
        page.context.set_offline(True)
        app.transport.steps[:] = [lambda _: total(),
            lambda _: final(handoff("合计 4。[[p1]]", {"kind":"table", "ref":"p1"},
                             {"kind":"chart", "label":"趋势图", "missing":"没有日期"})),
            lambda body: verdict(*(s["id"] for s in json.loads(body["messages"][-1]["content"])["candidate"]),
                                 missing=["趋势图尚未交付"])]
        partial = submit_request(app, sid, "另给合计和趋势图")
        assert partial["delivery"] == "partial", partial
        page.context.set_offline(False)
        page.reload()
        expect(row.locator(".sk-row__status")).to_have_count(1)
        row.locator(".sk-row__btn").click()
        expect(page.locator('[data-answer="' + partial["answer_id"] + '"]')).to_be_visible()
        expect(button("View gaps")).to_be_visible()
        expect(row.locator(".sk-row__status")).to_have_count(0)
        page.reload()
        expect(button("View gaps")).to_be_visible()
        expect(row.locator(".sk-row__status")).to_have_count(0)
        expect(page.locator("[data-attention]")).to_have_count(0)
        print("E07 partial, offline, repeated poll passed", flush=True)
        # The reminders below are for rounds that change while the page is open: the list of chats is loaded first.
        expect(row).to_have_count(1)
        waiting, card = waiting_for(app, "待确认的账目")
        failed = open_session(app)
        app.transport.steps[:] = [lambda _: TransportError("timeout")]
        failed_round = submit_request(app, failed, "模拟失败")
        assert failed_round["state"] == "failed"
        cancelled = open_session(app)
        app.transport.steps[:] = [blocked]
        work = start_request(app, cancelled, "主动取消")
        assert ready.wait(8)
        cancel_attempt(app, work["attempt_id"])
        hold.set()
        # A round elsewhere that failed or waits for the user is said once, as a toast that leads to its round.
        # A cancelled round gets none.
        toast = page.locator(".sk-toast")
        expect(toast.filter(has_text="模拟失败")).to_have_count(1)
        expect(toast.filter(has_text="待确认的账目")).to_have_count(1)
        expect(toast.filter(has_text="主动取消")).to_have_count(0)
        toast.filter(has_text="模拟失败").get_by_role("button", name="View result").click()
        expect(page.locator("#" + failed_round["attempt_id"] + " .sk-run")).to_be_visible()
        expect(button("Run again")).to_be_visible()
        toast.filter(has_text="待确认的账目").get_by_role("button", name="Go to confirmation").click()
        expect(page.locator("#" + card["attempt_id"] + " .sk-ask")).to_be_visible()
        expect(button("Go to confirmation")).to_be_visible()
        visit(idle)
        for title, state_name in (("待确认的账目", "awaiting_confirmation"), ("模拟失败", "failed")):
            mark = page.locator(".sz-session-row").filter(has_text=title).locator("[data-attention]")
            expect(mark).to_have_attribute("data-attention", state_name)
        cancelled_row = page.locator(".sz-session-row").filter(has_text="主动取消")
        expect(cancelled_row).to_have_count(1)
        expect(cancelled_row.locator("[data-attention]")).to_have_count(0)
        page.reload()
        expect(toast).to_have_count(0)
        expect(page.locator(".sz-session-row").filter(has_text="待确认的账目").locator("[data-attention]")).to_have_count(1)
        print("E07 background failure and confirmation reminded once, reached from their toasts, not repeated after reload", flush=True)
        # A reminder that comes while a dialog is open does not cover it: the row is marked at once, and the reminder
        # shows once the dialog closes.
        later = open_session(app)
        new_project = page.get_by_role("button", name="New project", exact=True).first
        new_project.focus()
        new_project.press("Enter")
        expect(page.locator("#project-dialog")).to_be_visible()
        app.transport.steps[:] = [lambda _: TransportError("timeout")]
        submit_request(app, later, "对话框开着时失败")
        expect(page.locator(".sz-session-row").filter(has_text="对话框开着时失败").locator("[data-attention]")
               ).to_have_attribute("data-attention", "failed")
        page.wait_for_timeout(700)
        expect(toast).to_have_count(0)
        page.keyboard.press("Escape")
        expect(page.locator("#project-dialog")).to_have_count(0)
        expect(toast.filter(has_text="对话框开着时失败")).to_have_count(1)
        toast.filter(has_text="对话框开着时失败").get_by_role("button", name="View result").click()
        expect(page.locator(".sk-run.is-failed")).to_be_visible()
        print("E07 a reminder under an open dialog shows once the dialog closes", flush=True)
        for ident, title, state_name, action in [(waiting, "待确认的账目", "awaiting_confirmation", "Go to confirmation"),
                                                (failed, "模拟失败", "failed", "Run again"),
                                                (cancelled, "主动取消", "cancelled", "Got it")]:
            entry = page.locator(".sz-session-row").filter(has_text=title)
            expect(entry).to_have_count(1)
            # The row's mark is the state of the round, never an unread answer: none of these rounds delivered one.
            assert entry.locator(".sk-dot").count() == 0
            assert entry.locator("[data-attention]").count() == (0 if state_name == "cancelled" else 1)
            entry.locator(".sk-row__btn").click()
            expect(button(action)).to_be_visible()
            assert session_turns(app, ident)[-1]["state"] == state_name
            print("E07", state_name, page.locator(".sk-notice").inner_text(), flush=True)
        assert session_turns(app, waiting)[-1]["attempt_id"] == card["attempt_id"]
    finally:
        hold.set()
        page.close()
        server.shutdown()
        server.server_close()
        thread.join()


if __name__ == "__main__":
    with TemporaryDirectory(dir=".runtime") as directory, sync_playwright() as engine:
        root = Path(directory).resolve()
        browser = engine.chromium.launch(channel="msedge")
        try:
            test_states(fixture.__wrapped__(root/"data", root/"config"), browser)
        finally:
            browser.close()
