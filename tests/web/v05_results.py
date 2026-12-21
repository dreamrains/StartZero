"""Offline packaged Web journey. Real matrix/report reads and isolated display fixtures."""
import json
from pathlib import Path
import sys
import tempfile
from threading import Thread

from playwright.sync_api import sync_playwright

sys.path[:0] = ["src", "tests"]
from conftest import app as fixture, final, tool, verdict
from data_kratos.clients.web import Web
from data_kratos.runtime import api
from data_kratos.read.api import request_answer


def verify(browser, entry, sid, answer, lang, directory):
    zh = lang == "zh"
    page = browser.new_page(viewport={"width": 1280, "height": 900}, locale=lang,
                            color_scheme="light" if zh else "dark")
    page.set_default_timeout(15000)
    errors = []
    page.on("pageerror", lambda error: errors.append(error.name))
    url, token = entry.split("#")
    target = f"{url}?session_id={sid}#{token}"

    def snap(name, el):
        el.evaluate("el => el.scrollIntoView({block:'center', behavior:'instant'})")
        page.wait_for_timeout(230)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.screenshot(path=directory / f"{lang}-{name}.png")

    def display(route):
        response = route.fetch()
        data = response.json()
        first = data["blocks"][0]
        first["text"] += "\n## 核对\n1. first\n   second line\n2. second"
        for i, text in enumerate(["1. third\n  - child\n    * leaf\n4) fourth", "5. fifth",
                                  "paragraph\n7. seventh\n---\n> *quote* ~~old~~\n> - child\n"
                                  "[link](https://example.org) <script>x</script>\n`*code*`"]):
            data["blocks"].append(dict(id=f"sample{i}", text=text, refs=[]))
        route.fulfill(response=response, json=data)

    def fail_second_page(route):
        if "after=3" in route.request.url:
            route.fulfill(status=500, json={})
        else:
            response = route.fetch()
            data = response.json()
            data.update(rows=data["rows"][:3], next_offset=3)
            route.fulfill(response=response, json=data)

    page.route("**/answers/" + answer["answer_id"], display)
    pattern = "**/results/*" + answer["product_views"][1]["ref"].split(":")[-1] + "?after=*"
    page.route(pattern, fail_second_page)
    page.goto(target)
    article = page.locator("[data-answer]")
    matrices = article.locator(".sk-matrix")
    retry = article.get_by_role("button", name="重试" if zh else "Retry", exact=True)
    retry.wait_for()
    assert matrices.first.locator("tbody td").count() == 400
    assert matrices.last.locator("tbody th").count() == 3
    assert matrices.last.locator("tbody tr").last.locator(".sk-skel").count() == 21
    snap("partial", retry)
    page.unroute(pattern)
    retry.click()
    matrices.last.locator("tbody tr:last-child th").wait_for()
    assert matrices.last.locator("tbody td").count() == 400
    assert matrices.last.get_attribute("aria-label") != matrices.first.get_attribute("aria-label")
    assert matrices.first.locator("tbody td").last.inner_text() == ("未知" if zh else "Unknown")
    assert matrices.last.locator("tbody td").last.inner_text() == "1"
    wide = article.locator(".sk-matrix-wrap").first
    wide.focus()
    wide.press("ArrowRight")
    page.wait_for_function("document.querySelector('.sk-matrix-wrap').scrollLeft>0")
    wide.evaluate("el=>{el.scrollLeft=el.scrollWidth;el.scrollTop=el.scrollHeight}")
    snap("wide", wide)
    assert article.locator("ol").evaluate_all("els => els.map(e=>e.start)") == [1, 3, 5, 7]
    assert article.locator(".sk-anslist__mark").all_text_contents() == ["1.", "2.", "3.", "–", "•", "4.", "5.", "7.", "•"]
    assert "second line" in article.locator("li").first.inner_text()
    assert article.locator("blockquote em, blockquote del, blockquote li, hr, h3").count() == 5
    assert article.locator(".sk-wlink__url").inner_text() == "https://example.org"
    assert article.locator(".sz-prose a, .sz-prose script").count() == 0
    assert article.locator("code").first.inner_text() == "*code*"
    snap("prose", article.locator("blockquote"))
    # Keep the real response identities. Exercise non-matrix roles and validation
    # in memory, then reload the unmodified answer for copy and saved reports.
    page.unroute_all(behavior="wait")

    def model(route):
        response = route.fetch()
        data = response.json()
        table, record = data["product_views"]
        table["meta"].update(role="predictions", statistical=True)
        record.update(kind="summary", execution_method="model.train@1", files=[], meta=dict(
            title="Validation", stats=dict(version="sample-v1", threshold=0, train=30, holdout=4,
                prediction=dict(accuracy=0.75, classes=[dict(label="A"), dict(label="B")],
                                confusion=[[2, 1], [0, 1]]), baseline=dict(accuracy=0.5))))
        route.fulfill(response=response, json=data)

    page.route("**/answers/" + answer["answer_id"], model)
    page.reload()
    article.locator(".sz-result tbody td").first.wait_for()
    assert matrices.count() == 0
    assert article.locator(".sz-result .sk-table--answer tbody tr").count() == 10
    assert article.locator(".sz-result .sk-table--answer tbody tr").first.locator("td").count() == 21
    # The trained model opens the reading flow as a model card; the execution record keeps the complete details.
    assert article.locator(".sz-model-card .sz-confusion .is-hit").all_text_contents() == ["2", "1"]
    snap("modelCard", article.locator(".sz-model-card"))
    article.locator(".sk-evidence-trigger").click()
    article.locator(".sk-record__body > .sk-disclose").click()
    assert article.locator(".sk-records .sz-confusion .is-hit").all_text_contents() == ["2", "1"]
    assert article.locator(".sz-method-fields dd").last.inner_text() == "0"
    snap("validation", article.locator(".sk-records .sz-confusion"))
    page.unroute_all(behavior="wait")
    page.reload()
    matrices.last.locator("tbody tr:last-child th").wait_for()
    # Capture both clipboard formats in memory, without altering the system clipboard.
    page.evaluate("""Object.defineProperty(navigator,'clipboard',{value:{write:async ([item])=>{
        window.copied=await (await item.getType('text/html')).text()
    }}})""")
    article.get_by_role("button", name="复制答复" if zh else "Copy answer", exact=True).click()
    page.wait_for_function("!!window.copied")
    assert page.evaluate("new DOMParser().parseFromString(copied,'text/html').querySelectorAll('tbody td').length") == 840
    article.get_by_role("button", name="更多" if zh else "More", exact=True).click()
    page.get_by_text("另存为报告…" if zh else "Save as report…", exact=True).click()
    dialog = page.locator("#save-report")
    dialog.locator(".sk-matrix").last.locator("tbody tr:last-child th").wait_for()
    assert dialog.locator(".sk-matrix tbody td").count() == 800
    snap("report", dialog)
    assert not errors, errors
    page.close()


def main():
    Path(".runtime").mkdir(exist_ok=True)
    directory = Path(tempfile.mkdtemp(dir=".runtime", prefix="results-"))
    app = fixture.__wrapped__(directory / "data", directory / "config")
    columns = [f"metric_{i:02d}" for i in range(20)]
    rows = [[str(i + j) if j < 19 or not i else "" for j in range(20)] for i in range(8)]
    raw = "\n".join(",".join(row) for row in [columns, *rows]).encode()
    sid = api.open_session(app)
    source = api.upload_source(app, sid, "metrics.csv", raw)
    items = [dict(label="系数矩阵", ref="p1"), dict(label="样本量矩阵", ref="p2")]
    draft = ("按共同有效记录计算 Spearman，相关不代表因果。[[p1]] [[p2]]\n<!--handoff:"
             + json.dumps(dict(version=2, claim="new", items=items), ensure_ascii=False) + "-->")
    app.transport.steps[:] = [
        lambda _: tool("matrix", "run_analysis", mode="method", method="correlation.matrix@1",
                       inputs=[dict(name="t", ref=source["ref"])],
                       args=dict(input="t", columns=columns, correlation_method="spearman", unit="记录")),
        lambda _: final(draft), lambda _: verdict("b1")]
    result = api.submit_request(app, sid, "给所有指标的 Spearman 相关矩阵和样本量。")
    assert result["delivery"] == "full"
    answer = request_answer(app, sid, result["request_id"])
    server, _ = Web(app).listen()
    with server, sync_playwright() as pw:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        browser = pw.chromium.launch(channel="msedge")
        try:
            for lang in ("zh", "en"):
                verify(browser, server.entry_url(), sid, answer, lang, directory)
                print(lang, "passed", directory)
        finally:
            browser.close()
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    main()
