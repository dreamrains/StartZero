"""Independent post-shutdown check with Python Markdown, PDFium and pdfplumber."""
from base64 import b64decode
from datetime import date, timedelta
from io import BytesIO
from itertools import groupby
import json
from pathlib import Path
import re
import shutil
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import markdown
from PIL import Image
from playwright.sync_api import sync_playwright
import pdfplumber
import pypdfium2

folder = Path(sys.argv[1]).resolve()
headers = ["order_id","day","A","B","AB",*(f"M{i}" for i in range(1,15))]


def rows(expanded):
    for n in range(56):
        yield [f"ORD-{n+1:04d}", (date(2026,1,1)+timedelta(n)).isoformat(), str(12+n), "5", str(17+n),
               *(str(12+n+i+expanded*i*10**10) for i in range(1,15))]


def check_pdf(path):
    seen = {key: {} for key in ("Compact","Expanded")}
    sizes, pages = set(), []
    rendered = pypdfium2.PdfDocument(path)
    with pdfplumber.open(path) as doc:
        for index, page in enumerate(doc.pages):
            text = page.extract_text()
            assert "PRIVATE-" not in text and "file:///" not in text
            pages.append(text)
            # Also render every page, including the figures.
            image = rendered[index].render(scale=1).to_pil()
            assert image.width > image.height and image.getextrema()[0][0] < 100
            label = re.search(r"(Compact|Expanded) · (\d+)–(\d+) / 56 行 · 列组 (\d+) / (\d+)",text)
            if not label:
                continue
            kind, start, end, band, total = label.groups()
            assert "CNY" in text
            table = page.extract_table()
            head = next(row for row in table if row[0]=="order_id")
            data = [row for row in table if row[0].startswith("ORD-")]
            assert len(data) == int(end)-int(start)+1
            assert int(total)==(1 if kind=="Compact" else 2)
            if int(band)>1:
                assert f"{kind} · {start}–{end} / 56 行 · 列组 1 / 2" in pages[-2]
            for i,row in enumerate(data,int(start)):
                assert row[0]==f"ORD-{i:04d}"
                values=seen[kind].setdefault(i,{})
                assert not set(values).intersection(head[1:])
                values.update(zip(head,row,strict=True))
            sizes.update(round(w["size"],1) for w in page.extract_words(extra_attrs=["size"]) if w["text"].startswith("ORD-"))
    assert sizes == {10.0}, sizes
    for i, group in enumerate(seen.values()):
        assert [[group[j][k] for k in headers] for j in range(1,57)]==list(rows(i))
    for caption in ("图一为 A 的 56 天记录", "图二为 A+B"):
        assert any(caption in p and "订单趋势" in p for p in pages)
    assert "每日一笔" in "".join(pages) and "美元" not in "".join(pages)
    assert "订单报告 Sales 56" in pages[0] and "合计 17 元" in pages[0]
    print(path.name,len(pages),"pages, 2128 cells",sizes,flush=True)


def check_page(page, path):
    page.goto(path.as_uri())
    assert page.locator("img").evaluate_all("xs=>xs.map(i=>i.naturalWidth)") == [1650,1650]
    assert page.locator("table").count()==2
    for i,table in enumerate(page.locator("table").all()):
        actual = table.evaluate("t=>Array.from(t.rows,r=>Array.from(r.cells,c=>c.textContent.trim()))")
        assert actual==[headers,*rows(i)],(path,actual[:2])
    assert "PRIVATE-" not in page.locator("body").inner_text()


def check_illustrations(page, temp):
    expected = [["标签", "观察值", "假设值"], ["D1", "100.0", "110.0"], ["D2", "—", "—"],
                ["D3", "90.0", "99.0"], ["D4", "0.0", "0.0"], ["D5", "110.0", "121.0"]]
    terms = ("用户假设", "缺失不补", "不能当作实测或预测", "机制示意图", "不能证明因果",
             "渠道曝光与改版分组", "原件已撤权", "illustrate.example@1", "illustrate.mechanism@1")
    with pdfplumber.open(folder/"illustrations.pdf") as pdf:
        texts = [p.extract_text().replace("\n", "") for p in pdf.pages]
        assert all(t in "".join(texts) for t in terms)
        table = pdf.pages[0].extract_table()
        start = table.index(expected[0])
        assert table[start:start+len(expected)] == expected
        assert sum(len(p.images) for p in pdf.pages) == 2
        for note in ("不能当作实测或预测", "不能证明因果"):
            assert any(note in text and len(p.images) == 1 for p, text in zip(pdf.pages, texts))
    with ZipFile(folder/"illustrations.zip") as archive:
        assert archive.namelist() == ["report.md", "images/figure-001.png", "images/figure-002.png"]
        images = [archive.read(name) for name in archive.namelist()[1:]]
        assert images[0] != images[1]
        archive.extractall(temp)
    body = markdown.markdown((temp/"report.md").read_text(encoding="utf8"), extensions=["tables"])
    (temp/"read.html").write_text('<meta charset="utf-8">'+body, encoding="utf8")
    for path in (folder/"illustrations.html", temp/"read.html"):
        page.goto(path.as_uri())
        assert all(t in page.locator("body").inner_text() for t in terms)
        assert page.locator("table tr").evaluate_all(
            "rs=>rs.map(r=>Array.from(r.cells,c=>c.textContent.trim()))") == expected
        assert page.locator("img").evaluate_all("xs=>xs.map(i=>i.naturalWidth)") == [1650,1650]
        sources = page.locator("img").evaluate_all("xs=>xs.map(i=>i.getAttribute('src'))")
        if path.parent == folder:
            assert [b64decode(s.split(",", 1)[1]) for s in sources] == images
        else:
            assert sources == ["images/figure-001.png", "images/figure-002.png"]


for stem in ("one-withdrawn","all-withdrawn","orders"):
    check_pdf(folder/(stem+".pdf"))
with pdfplumber.open(folder/"rate.pdf") as pdf:
    rate="\n".join(page.extract_text() for page in pdf.pages)
for text in (rate, (folder/"rate.html").read_text(encoding="utf8"),
             markdown.markdown((folder/"rate.md").read_text(encoding="utf8"),extensions=["tables"])):
    assert all(term in text for term in ("3.2%","SUM(refund)","aggregate.groups@1","复核依据","refund v1"))
with pdfplumber.open(folder/"mixed.pdf") as mixed:
    raw = "".join(page.extract_text() for page in mixed.pages)
    assert "ORD-0003" in raw and "ORD-0004" not in raw and "SECRET-" not in raw
with sync_playwright() as p, TemporaryDirectory() as temp:
    browser = p.chromium.launch(channel="msedge", headless=True)
    page = browser.new_page(offline=True)
    network = []
    page.on("request",lambda req: network.append(req.url) if req.url.startswith("http") else None)
    for stem in ("one-withdrawn","all-withdrawn","orders"):
        check_page(page, folder/(stem+".html"))
        original = Path(temp)/"original"
        with ZipFile(folder/(stem+".zip")) as archive:
            assert archive.namelist()==["report.md","images/figure-001.png","images/figure-002.png"]
            # Both plots use the default Plotly blue. Count separated markers/bar
            # interiors from rendered pixels independently of the stored date list.
            for name in archive.namelist()[1:]:
                image = Image.open(BytesIO(archive.read(name))).convert("RGB")
                counts = [0]*image.width
                for i, pixel in enumerate(image.getdata()):
                    if pixel == (99,110,250):
                        counts[i % image.width] += 1
                assert sum(1 for blue, _ in groupby(counts, key=lambda value: value > 5) if blue) == 56
            archive.extractall(original)
        moved=Path(temp)/stem
        shutil.move(original,moved)
        html=markdown.markdown((moved/"report.md").read_text(encoding="utf8"), extensions=["tables"])
        view=moved/"read.html"
        view.write_text('<meta charset="utf-8">'+html,encoding="utf8")
        check_page(page,view)
    check_illustrations(page, Path(temp)/"illustrations")
    assert not network
    browser.close()
receipt=json.loads((folder/"run.json").read_text(encoding="utf8"))
assert receipt["before"]==receipt["after"]
print("All offline checks passed",receipt["before"])
