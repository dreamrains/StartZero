"""AC-CTX-08 and AC-RUN-13, packaged Web with synthetic sessions and a blocked first reply."""
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import Event, Thread
import sys

sys.path[:0] = ["src", "tests"]
from conftest import app as fixture, final
from data_kratos.clients.web import Web
from data_kratos.read.api import read_answer, session_turns, sessions
from data_kratos.runtime.api import assign_project, create_project, open_session
from data_kratos.storage.api import list_model_calls
from test_t13_confirmation import waiting_for
from test_v04_retention import details, seed
from playwright.sync_api import sync_playwright, expect


def verify(app, browser, engine, profile):
    first, second = [create_project(app, name, name)["project_id"] for name in ["Alpha", "Beta"]]
    sid, source, summary = seed(app)
    original = details(app, sid)
    other, waiting = waiting_for(app)
    for i, current in enumerate([sid, other]):
        assign_project(app, current, f"bind-{i}", first, None)
    queue = open_session(app)
    server, _ = Web(app).listen()
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    entered, release = Event(), Event()

    def active(_):
        entered.set()
        assert release.wait(100)
        return final("A<!--claims:none-->")

    try:
        page = browser.new_page(locale="en-US")
        page.set_default_timeout(8500)

        def visit(view, identity):
            url, fragment = server.entry_url().split("#")
            view.goto(url + "?session_id=" + identity + "#" + fragment)

        visit(page, sid)
        folders = page.locator(".sk-row--project .sk-row__title")
        expect(folders).to_have_text(["Alpha", "Beta"])
        handle = page.get_by_role("button", name="Reorder “Beta”")
        for key in ["Enter", "ArrowUp", "Enter"]:
            handle.press(key)
        expect(folders).to_have_text(["Beta", "Alpha"])
        for key in ["Space", "ArrowDown", "Escape"]:
            handle.press(key)
        expect(folders).to_have_text(["Beta", "Alpha"])
        # Same origin and persistent profile across a complete browser shutdown.
        for restart in [False, True]:
            context = engine.chromium.launch_persistent_context(profile, channel="msedge", headless=True,
                                                               locale="en-US")
            try:
                view = context.pages[0]
                visit(view, sid)
                titles = view.locator(".sk-row--project .sk-row__title")
                if not restart:
                    expect(titles).to_have_text(["Alpha", "Beta"])
                    grip = view.get_by_role("button", name="Reorder “Alpha”")
                    p = grip.bounding_box()
                    q = titles.last.bounding_box()
                    view.mouse.move(p["x"]+5, p["y"]+5)
                    view.mouse.down()
                    view.mouse.move(p["x"]+5, q["y"]+q["height"], steps=20)
                    view.mouse.up()
                expect(titles).to_have_text(["Beta", "Alpha"])
            finally:
                context.close()
        create_project(app, "last", "Gamma")
        page.reload()
        expect(folders).to_have_text(["Beta", "Alpha", "Gamma"])
        fresh = browser.new_page(locale="en-US")
        visit(fresh, sid)
        expect(fresh.locator(".sk-row--project .sk-row__title")).to_have_text(["Alpha", "Beta", "Gamma"])
        fresh.close()
        before = len(app.transport.sent)
        hint = "Questions, answers, results and files in those chats are kept. A removed project cannot be restored."
        for confirm in [False, True]:
            row = page.locator(".sk-row--project").filter(has_text="Alpha")
            row.get_by_role("button", name="More", exact=True).press("Enter")
            page.get_by_text("Remove project", exact=True).click()
            dialog = page.locator("#remove-project")
            expect(dialog).to_contain_text("2 chats")
            expect(dialog.locator(".sk-hint")).to_have_text(hint)
            expect(dialog.get_by_role("button", name="Cancel")).to_be_focused()
            dialog.get_by_role("button", name="Remove project" if confirm else "Cancel").press("Enter")
            expect(dialog).to_have_count(0)
            if not confirm:
                assert sum(s["project_id"] == first for s in sessions(app)) == 2
        expect(page.locator(".sk-toast").last).to_contain_text("Project “Alpha” removed; 2 chats moved out of projects")
        expect(folders).to_have_text(["Beta", "Gamma"])
        expect(page.locator('[data-answer="' + original["answer_id"] + '"]')).to_be_visible()
        page.reload()
        expect(folders).to_have_text(["Beta", "Gamma"])
        assert read_answer(app, sid, summary)["answer_id"] == summary
        assert all(s["project_id"] is None for s in sessions(app) if s["session_id"] in [sid, other])
        visit(page, other)
        expect(page.locator(".sk-ask__q")).to_have_text("净额要扣哪些成本？")
        assert session_turns(app, other)[0]["attempt_id"] == waiting["attempt_id"]
        assert len(app.transport.sent) == before
        # A project holding one chat, and one holding none, each say so; the notice counts what moved out
        assign_project(app, queue, "bind-queue", second, None)
        page.reload()
        for name, body, notice in [("Beta", "Its chat will become a chat without a project.",
                                    "Project “Beta” removed; its chat moved out of projects"),
                                   ("Gamma", "It holds no chats.", "Project “Gamma” removed")]:
            row = page.locator(".sk-row--project").filter(has_text=name)
            row.get_by_role("button", name="More", exact=True).press("Enter")
            page.get_by_text("Remove project", exact=True).click()
            dialog = page.locator("#remove-project")
            expect(dialog).to_contain_text(f"“{name}” will no longer appear in the list. {body}")
            expect(dialog.locator(".sk-hint")).to_have_text(hint)
            dialog.get_by_role("button", name="Remove project").press("Enter")
            expect(dialog).to_have_count(0)
            expect(page.locator(".sk-toast").last).to_contain_text(notice)
        expect(folders).to_have_count(0)
        assert all(s["project_id"] is None for s in sessions(app))
        print("PROJECT PASS", flush=True)
        app.transport.steps[:] = [active, *(lambda _, q=q: final(q + "<!--claims:none-->") for q in "DBC")]
        visit(page, queue)

        def send(message):
            page.locator("#question").fill(message)
            page.locator("#send").click()
            expect(page.locator("#question")).to_have_value("")

        send("A")
        assert entered.wait(8)
        mode = page.locator(".sk-mode")
        if "Add" in mode.inner_text():
            mode.click()
            page.get_by_text("Queue for next round", exact=True).click()
        items = page.locator(".sk-queue__text")
        for i, message in enumerate("BCD", 1):
            send(message)
            expect(items).to_have_count(i)
        expect(items).to_have_text(["B", "C", "D"])
        label, states = page.locator(".sk-queue__label"), page.locator(".sk-queue__state")
        idle = "Queued · sent in order after the current analysis"
        # While a message is held, the heading says what to do and every row shows the place it will get
        expect(label).to_have_text(idle)
        grips = page.locator(".sk-queue .sk-grip")
        grips.last.press("Enter")
        grips.last.press("ArrowUp")
        expect(label).to_have_text("Drop where it should be sent. The current analysis is not affected")
        expect(states).to_have_text(["Position 1", "Position 3", "Position 2"])
        expect(page.locator(".sk-queue [role=status]")).to_have_text("Position 2 of 3")
        grips.last.press("Enter")
        expect(items).to_have_text(["B", "D", "C"])
        expect(label).to_have_text(idle)
        expect(states).to_have_text(["Position 1", "Position 2", "Position 3"])
        a, b = [grips.nth(i).bounding_box() for i in [1, 0]]
        page.mouse.move(a["x"]+4, a["y"]+4)
        page.mouse.down()
        page.mouse.move(b["x"]+4, b["y"]+2, steps=16)
        expect(label).to_have_text("Drop where it should be sent. The current analysis is not affected")
        expect(states).to_have_text(["Position 2", "Position 1", "Position 3"])
        expect(page.locator("body")).to_have_class(re.compile(r"\bis-grabbing\b"))
        expect(page.locator(".sk-queue__item.is-dragging .sk-queue__text")).to_have_text("D")
        page.mouse.up()
        expect(items).to_have_text(["D", "B", "C"])
        expect(label).to_have_text(idle)
        expect(page.locator("body")).not_to_have_class(re.compile(r"\bis-grabbing\b"))
        page.reload()
        expect(items).to_have_text(["D", "B", "C"])
        assert len(list_model_calls(app.store, queue)) == 1
        release.set()
        expect(items).to_have_count(0, timeout=20000)
        expect(page.locator("[data-answer]")).to_have_count(4, timeout=20000)
        calls = list_model_calls(app.store, queue)
        turns = {t["attempt_id"]: t for t in session_turns(app, queue)}
        assert [turns[c["attempt_id"]]["question"] for c in calls] == list("ADBC")
        print("QUEUE PASS", flush=True)
        page.close()
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        worker.join()


if __name__ == "__main__":
    with TemporaryDirectory(dir=".runtime") as directory, sync_playwright() as engine:
        path = Path(directory).resolve()
        browser = engine.chromium.launch(channel="msedge", headless=True)
        try:
            verify(fixture.__wrapped__(path/"data", path/"config"), browser, engine, path/"edge")
        finally:
            browser.close()
