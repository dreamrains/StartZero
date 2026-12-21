"""Synthetic investigation on the packaged UI, with no external model requests."""
from playwright.sync_api import expect, sync_playwright

from v04_exports import button, fixture, library, root, save, visit
from test_v02_cleaning import upload
from test_v04_investigation import paired_answer
from data_kratos.app import create_app
from data_kratos.clients.web import Web
from data_kratos.runtime.api import open_session


def check_facts(scope):
    hypothesis = scope.locator(".sk-hypo__item")
    expect(hypothesis).to_have_count(1)
    expect(hypothesis).to_contain_text("有效 6 对")
    expect(hypothesis).to_contain_text("有效 3 对")
    expect(hypothesis).to_contain_text("PEARSON(SUM(x), MEAN(y)) = -1")
    return hypothesis


def run(browser):
    app = fixture.__wrapped__(root / "data", root / "config")
    sid = open_session(app)
    answer = paired_answer(app, sid)
    aid = answer["answer_id"]
    with visit(app, browser, sid) as page:
        check_facts(page.locator(f'[data-answer="{aid}"]'))
        save(page, aid, "Pair scope")
    upload(Web(app), sid, "periods.csv", b"d,x,y\n2026-04-01,7,9\n", replace=dict(name="periods", version=1))
    cold = create_app(app.store.root, app.config_dir, transport=app.transport)
    with visit(cold, browser, sid) as page:
        historical = check_facts(page.locator(f'[data-answer="{aid}"]'))
        expect(historical).to_contain_text("changed or became unavailable")
        reports = library(page)
        button(reports, "Pair scope").press("Enter")
        stored = check_facts(reports.locator(f'[data-original="{aid}"]'))
        expect(stored).not_to_contain_text("changed or became unavailable")
        for label, fmt in (("HTML", "html"), ("Download Markdown (.md)", "md"), ("PDF", "pdf")):
            with page.expect_download(timeout=40000) as pending:
                button(reports, label).press("Enter")
            data = pending.value.path().read_bytes()
            if fmt == "pdf":
                assert data.startswith(b"%PDF") and b"%%EOF" in data[-128:]
            else:
                assert all(term in data.decode() for term in ("有效 3 对", "有效 6 对"))
            (root / f"scope.{fmt}").write_bytes(data)
    assert len(app.transport.sent) == 5
    print("Verified paired evidence, historical status, saved report, and three downloads.")


if __name__ == "__main__":
    with sync_playwright() as engine:
        browser = engine.chromium.launch(channel="msedge", headless=True)
        try:
            run(browser)
        finally:
            browser.close()
