"""One ordered, report-scoped document for HTML, Markdown and searchable print."""
from base64 import b64encode
from html import escape
from io import BytesIO
import json
import re
from zipfile import ZIP_DEFLATED, ZipFile

from data_kratos.contracts.errors import Conflict, ExportFailed, Invalid, KratosError, Unavailable
from data_kratos.read import _print, _reports, _report_tokens
from data_kratos.storage.api import get_artifact, read_report

_TYPES = {"html": "text/html; charset=utf-8", "pdf": "application/pdf",
          "md": "text/markdown; charset=utf-8", "zip": "application/zip"}


def _name(title):
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", title).strip(" .")[:80].rstrip(" .") or "分析报告"
    if re.fullmatch(r"CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³]", safe.split(".")[0].rstrip(), re.I):
        safe = "_" + safe
    return safe


def _method(product):
    meta = product["meta"]
    basis = meta.get("metric_basis") or {}
    conversion = meta.get("conversion") or {}
    method = product.get("execution_method")
    if method:
        yield "方法 · " + method
    explained = {calc["label"] for calc in meta.get("calculations", []) if calc.get("formula")}
    for measure in basis.get("measures", []):
        name = measure["name"]
        if name in explained and (basis.get("grain") == "input_row" or ("left" in measure and "right" in measure)):
            continue
        counts = basis.get("calculations", {}).get(name, {})
        operands = [str(measure[k]) for k in ("column", "denominator", "other", "value", "left", "right") if k in measure]
        formula = counts.get("formula") or f"{measure['op']}({', '.join(operands)})"
        if "divisor" in measure and not counts.get("formula"):
            formula += " / " + str(measure["divisor"])
        yield f"{name} = {formula}"
        for field in operands:
            unit = basis.get("input_units", {}).get(field)
            if unit:
                yield f"{field} · {unit}"
        if counts:
            if counts.get("ratio_scope") == "columns" and "numerator_valid" in counts:
                yield (f"两列分别合计，分子有效 {counts['numerator_valid']} 行，分母有效 {counts['denominator_valid']} 行，"
                       f"{_text(counts['numerator_sum'])} ÷ {_text(counts['denominator_sum'])} = {_text(counts['value'])}")
            else:
                yield (f"有效 {counts.get('valid')}/{basis.get('input_rows')} 行，空值 {counts.get('missing')}，"
                       f"排除 {counts.get('excluded')}" + ("，仅为已知小计" if counts.get("value_scope") == "known_subtotal" else ""))
            if counts.get("known_ratio") is not None:
                top = counts.get("paired_numerator_sum", counts["numerator_sum"])
                base = counts.get("paired_denominator_sum", counts["denominator_sum"])
                yield f"共同有效部分 {top} ÷ {base} = {counts['known_ratio']}"
    if conversion:
        yield f"转换前 {conversion['input_rows']} 行，转换后 {meta['row_count']} 行"
        for col in conversion["columns"]:
            yield (f"{col['column']} → {col['target_type']} · 成功 {col['converted']}，原空白 {col['original_missing']}，"
                   f"失败 {col['failed']}，新增空值 {col['new_missing']}")
    for calc in meta.get("calculations", []):
        yield f"{calc['label']} = {calc['formula']} {calc.get('unit') or ''}"
        if calc.get("coverage"):
            yield "有效行 " + "/".join(map(str, calc["coverage"]))
        for period in calc.get("periods", []):
            denominator = period.get("denominator_valid")
            yield (f"{period['start']} – {period['end']} · 分子有效 {period['valid']}/{period['rows']} 行"
                   + (f"，分母有效 {denominator}/{period['rows']} 行" if denominator is not None else ""))
    inputs = product.get("execution_inputs") or [conversion.get("input") or basis.get("source")]
    if any(inputs):
        yield "实际输入 · " + " · ".join(filter(None, inputs))
    yield f"复核依据 · {product['execution_id']} · {product['ref']}"


def _parts(report, tables, charts):
    c = report["content"]
    yield "h1", report["title"]
    yield "small", " · ".join([report["created_at"], c["answer_id"],
                                "原答复完整交付" if c["delivery"] == "full" else "原答复有缺项"])
    if c.get("question"):
        yield "quote", c["question"]
    if c["redacted"]:
        yield "quote", "保存时部分内容不可用，仅保留下列内容。"
    owners = {i["ref"]: i["block"] for i in c["items"] if i.get("block") and i.get("ref") and i["state"] == "delivered"}
    # An item can point to a different paragraph from the first retained display.
    matrices = {p["ref"] for p in c["product_views"] if p["meta"].get("role") in ("coefficients", "sample_sizes")}
    complete = set()
    for block in c["blocks"]:
        if display := block.get("table_display"):
            ref = c["citations"].get(display.get("cite") or block["cites"][0])
            if ref not in matrices and ref in tables and display["rows"] == len(tables[ref]["rows"]) and display["columns"] == tables[ref]["columns"]:
                complete.add(ref)
    placed = set()
    for block in [*c["blocks"], None]:
        display = block.get("table_display") if block else None
        if display:
            cite = display.get("cite") or block["cites"][0]
            table = tables.get(c["citations"].get(cite)) or display.get("excerpt")
        if display and table and c["citations"].get(cite) in matrices:
            if display.get("prose"):
                yield "p", re.sub(r"\[\[([^\]]+)]]", r"〔\1〕", display["prose"])
        elif display and table:
            if display.get("prose"):
                yield "p", re.sub(r"\[\[([^\]]+)]]", r"〔\1〕", display["prose"])
            columns = display["columns"]
            positions = [table["columns"].index(name) for name in columns]
            units = table.get("column_units") or {}
            headings = [f"{name}（{units[name]}）" if units.get(name) else name for name in columns]
            rows = [[row[i] for i in positions] for row in table["rows"][:display["rows"]]]
            yield "small", display["caption"] + f" 〔{cite}〕"
            yield "table", ("登记表", headings, rows, display["caption"])
        elif block:
            yield "p", re.sub(r"\[\[([^\]]+)]]", r"〔\1〕", block["text"])
        for product in c["product_views"]:
            ref, meta, kind = product["ref"], product["meta"], product["kind"]
            if ref in placed or (block and not (owners.get(ref) == block["id"] if ref in owners else ref in block["refs"])):
                continue
            placed.add(ref)
            title = meta.get("title") or meta.get("label") or ref
            if product["status"] != "available":
                yield "quote", title + (" · 报告资源损坏" if product["status"] == "corrupt" else " · 报告资源缺失")
                continue
            if kind == "chart":
                image, notes = charts[ref]
                yield "figure", (title, image, notes)
            else:
                yield "h2", title
                shown = (block or {}).get("table_display") if block and block["refs"] == [ref] else None
                if meta.get("scope") and (not shown or ref in matrices):
                    yield "small", meta["scope"]
                if kind == "table":
                    table = tables[ref]
                    units = table.get("column_units") or {}
                    headings = [f"{v}（{units[v]}）" if units.get(v) else v for v in table["columns"]]
                    if ref not in complete:
                        rows = table["rows"]
                        if meta.get("role") == "coefficients":
                            rows = [["未知" if cell is None else cell for cell in row] for row in rows]
                        yield "table", (title, headings, rows, meta.get("scope") or "")
                elif kind == "summary":
                    yield "p", meta["summary_text"]
                else:
                    yield "p", _text(meta.get("value")) + " " + (meta.get("unit") or "")
            for detail in _method(product):
                yield "small", detail
    # Published notes may already list these exact gaps. Older snapshots may only have items.
    noted = set()
    for note in c["notes"]:
        yield "quote", note
        noted.update(note.splitlines())
    for item in c["items"]:
        if item["state"] == "missing":
            gap = item["label"] + " · " + (item.get("missing") or item.get("reason") or "未交付")
            if gap not in noted and f"- {gap}" not in noted:
                yield "quote", gap
                noted.add(gap)
    if c["versions"] or c["citations"]:
        yield "h2", "来源与引用"
    for v in c["versions"]:
        label = {"deleted": "源文件已删除", "revoked": "原件已撤权", "removed": "已从原会话移除"}.get(v.get("status"))
        yield "small", " · ".join(filter(None, [f"{v['name']} v{v['version']}", v.get("worksheet"), v["file_version_id"], label]))
    for s in c["sources"]:
        info = s.get("description")
        if info:
            yield "small", f"{s['ref']} · 口径 {s['description_revision']} · {info.get('grain') or ''}"
            for column, desc in info["columns"].items():
                yield "small", " · ".join(filter(None, [column, desc.get("meaning"), desc.get("unit")]))
    for key, ref in c["citations"].items():
        yield "small", f"〔{key}〕 {ref}"


def _text(value):
    return "—" if value is None else str(value)


def _md(value):
    # Prevent user text becoming links, raw HTML, images, or additional table cells.
    value = escape(_text(value), quote=False).replace("\r\n", "\n").replace("\r", "\n")
    return re.sub(r"([\\\x60*_{}\[\]()#!|~])", r"\\\1", value).replace("\n", "<br>")


def _markdown(parts):
    lines, images = [], {}
    for kind, value in parts:
        if kind == "figure":
            title, image, notes = value
            path = f"images/figure-{len(images)+1:03}.png"
            images[path] = image
            lines.extend([f"![{_md(title)}]({path})", *map(_md, notes)])
        elif kind == "table":
            _, columns, rows, _ = value
            def line(values):
                return "| " + " | ".join(map(_md, values)) + " |"
            lines.append("\n".join([line(columns), line(["---"] * len(columns)), *map(line, rows)]))
        else:
            lines.append({"h1": "# ", "h2": "## ", "quote": "> "}.get(kind, "") + _md(value))
    body = ("\n\n".join(lines) + "\n").encode()
    if not images:
        return body, "md"
    stream = BytesIO()
    with ZipFile(stream, "w", ZIP_DEFLATED) as archive:
        archive.writestr("report.md", body)
        for name, image in images.items():
            archive.writestr(name, image)
    return stream.getvalue(), "zip"


# 版面沿用交互稿的答复页：正文 820，表与图最宽 1080；颜色、字体、字号、间距和圆角取自设计令牌
# （scripts/build_report_style.py 从交互稿的 tokens.css 生成 _report_tokens.py）。
_STYLE = _report_tokens.TOKENS + """
*{box-sizing:border-box}
body{margin:auto;max-width:1128px;padding:40px 24px 64px;background:var(--bg);color:var(--text);
font-family:var(--font-sans);font-size:var(--fs-14);line-height:var(--lh-body);overflow-wrap:anywhere;
-webkit-print-color-adjust:exact;print-color-adjust:exact}
.head{display:flex;align-items:flex-start;flex-wrap:wrap;gap:8px 12px;margin-bottom:var(--sp-5)}
.title{flex-basis:100%;margin:0;font-size:var(--fs-24);font-weight:500;line-height:1.3;letter-spacing:-.015em}
.meta{display:flex;flex-wrap:wrap;align-items:center;gap:6px 8px;margin:0;font-size:var(--fs-13);color:var(--text-2)}
.meta>span+span::before{content:"·";margin-right:8px;color:var(--text-3)}
.badge{display:inline-flex;align-items:center;height:22px;padding:0 7px;border-radius:var(--r-6);
background:var(--surface-muted);color:var(--text-2);font-size:var(--fs-12);font-weight:500;line-height:1;white-space:nowrap}
.badge--outline{background:transparent;box-shadow:inset 0 0 0 1px var(--border-strong)}
.badge--warn{color:var(--warn);background:var(--warn-tint)}
.ask{margin:0 0 var(--sp-5);padding-left:var(--sp-3);border-left:2px solid var(--border-strong);
color:var(--text-2);font-size:var(--fs-14);line-height:1.65;white-space:pre-wrap}
.ask b{font-weight:500;color:var(--text-3)}
p{margin:0 0 var(--sp-3);white-space:pre-wrap}
.prose{max-width:var(--max-text)}
.lead{font-size:var(--fs-20);font-weight:500;line-height:1.4;letter-spacing:var(--tracking-heading)}
.card{margin:var(--sp-5) 0}
.card__head{display:flex;align-items:baseline;flex-wrap:wrap;gap:4px 12px;margin-bottom:var(--sp-2)}
.card__title{font-size:var(--fs-14);font-weight:600;line-height:var(--lh-heading)}
.card__note{flex:1 1 160px;min-width:0;color:var(--text-2);font-size:var(--fs-12);line-height:1.6}
.tbl{overflow-x:auto}
table{width:100%;border-collapse:separate;border-spacing:0;font-size:var(--fs-13);line-height:1.5;
font-variant-numeric:tabular-nums}
th{height:32px;padding:0 var(--sp-3);background:var(--surface-muted);color:var(--text-2);font-weight:500;
text-align:left;white-space:nowrap;border-top:1px solid var(--border)}
td{padding:6px var(--sp-3);border-bottom:1px solid var(--border);vertical-align:middle}
th:first-child,td:first-child{border-left:1px solid var(--border)}
th:last-child,td:last-child{border-right:1px solid var(--border)}
th:first-child{border-top-left-radius:var(--r-10)}
th:last-child{border-top-right-radius:var(--r-10)}
tbody tr:last-child td:first-child{border-bottom-left-radius:var(--r-10)}
tbody tr:last-child td:last-child{border-bottom-right-radius:var(--r-10)}
.num{text-align:right}
.value{display:flex;align-items:baseline;flex-wrap:wrap;gap:0 var(--sp-2)}
.value__num{font-size:var(--fs-24);font-weight:600;letter-spacing:-.01em;font-variant-numeric:tabular-nums}
.value__unit{color:var(--text-2)}
.method{margin-top:var(--sp-1);font-size:var(--fs-13);line-height:1.6;color:var(--text-2)}
.method__t{font-weight:500;color:var(--text)}
.method p{margin:0}
figure{margin:var(--sp-5) 0;break-inside:avoid}
figure img{display:block;width:100%;height:auto;border:1px solid var(--border);border-radius:var(--r-10)}
figcaption{margin-top:var(--sp-2);color:var(--text-3);font-size:var(--fs-12);line-height:1.6}
figcaption p{margin:0}
.notice{margin:var(--sp-3) 0;padding:9px var(--sp-3);border-radius:var(--r-8);background:var(--warn-tint);
color:var(--warn);font-size:var(--fs-13);line-height:1.6}
.note{margin:var(--sp-3) 0;padding:var(--sp-3) var(--sp-4);border-radius:var(--r-10);background:var(--surface-muted);
color:var(--text-2);font-size:var(--fs-13);line-height:1.65}
.sources{margin-top:var(--sp-8);padding-top:var(--sp-5);border-top:1px solid var(--border)}
.sources h2{margin:0 0 var(--sp-3);font-size:var(--fs-16);font-weight:600;line-height:var(--lh-heading)}
.sources p{margin:0 0 6px;font-size:var(--fs-13);color:var(--text-2)}
.ref{margin-right:6px;color:var(--accent);font-weight:500}
.mono{font-family:var(--font-mono);font-size:var(--fs-12)}
@page{size:A4 landscape;margin:12mm}
@media print{
body{max-width:none;margin:0;padding:0;width:1027px;font-size:11pt;line-height:1.45}
.head{margin-bottom:12px}.title{font-size:18pt}.ask{margin-bottom:12px}.lead{font-size:14pt}
.card{margin:12px 0}.card__head{break-after:avoid}
.tbl{overflow:visible}
table{font-size:10pt;width:100%;table-layout:fixed;line-height:1.3}
th,td{padding:3px 6px;height:auto;white-space:inherit;overflow-wrap:anywhere}
tr{break-inside:avoid}
figure{margin:12px 0}.method{font-size:9.5pt}
.notice,.note{break-inside:avoid}
h3{font-size:11pt;margin:0 0 8px;break-after:avoid}
.sheet{break-before:page;break-inside:avoid}
.sources{break-inside:avoid}
}
"""

_WITHHELD = "保存时部分内容不可用，仅保留下列内容。"
_UNAVAILABLE = (" · 报告资源损坏", " · 报告资源缺失")
_NUMBER = re.compile(r"-?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")


def _head(meta, title):
    """标题下是保存时间、答复编号和原答复的交付状态，状态沿用答复页的徽标。"""
    bits = meta.split(" · ")
    if len(bits) < 3:
        return f'<header class="head"><h1 class="title">{escape(title)}</h1><p class="meta"><span>{escape(meta)}</span></p></header>'
    state = " · ".join(bits[2:])
    return (f'<header class="head"><h1 class="title">{escape(title)}</h1><p class="meta"><span>{escape(bits[0])}</span>'
            f'<span class="mono">{escape(bits[1])}</span>'
            f'<span class="badge{" badge--warn" if "缺项" in state else " badge--outline"}">{escape(state)}</span></p></header>')


def _table(value):
    # The outer element keeps its name and scope: the print pagination labels each column band with them.
    # Values are written as stored; only the alignment follows the column type.
    _, columns, rows, scope = value
    numeric = [all(i >= len(row) or not isinstance(row[i], str) for row in rows) for i in range(len(columns))]
    tag = lambda i, name: f'<{name} class="num">' if i < len(numeric) and numeric[i] else f"<{name}>"
    out = [f'<div class="tbl" data-name="{escape(value[0])}" data-scope="{escape(scope)}"><table><thead><tr>']
    out.extend(f"{tag(i, 'th')}{escape(column)}</th>" for i, column in enumerate(columns))
    out.append("</tr></thead><tbody>")
    for row in rows:
        out.append("<tr>" + "".join(f"{tag(i, 'td')}{escape(_text(cell))}</td>" for i, cell in enumerate(row)) + "</tr>")
    out.append("</tbody></table></div>")
    return out


def _card(out, title, note, body, method):
    out.append('<section class="card">')
    if title or note:
        out.append('<div class="card__head">' + (f'<span class="card__title">{escape(title)}</span>' if title else "") +
                   (f'<span class="card__note">{escape(note)}</span>' if note else "") + "</div>")
    out.extend(body)
    if method:
        out.append('<div class="method"><div class="method__t">计算与方法说明</div>' +
                   "".join(f"<p>{escape(line)}</p>" for line in method) + "</div>")
    out.append("</section>")


def _figure(value):
    title, image, notes = value
    return (f'<figure><div class="card__head"><span class="card__title">{escape(title)}</span></div>'
            f'<img alt="{escape(title)}" src="data:image/png;base64,{b64encode(image).decode()}">'
            f'<figcaption>{"".join(f"<p>{escape(note)}</p>" for note in notes)}</figcaption></figure>')


def _paragraph(value):
    # A result that is one number reads as a value; anything else stays a paragraph.
    found = re.fullmatch(r"(\S+)(?:\s(.*))?", value, re.S)
    if found and (found[1] == "—" or _NUMBER.match(found[1])):
        return (f'<p class="value"><span class="value__num">{escape(found[1])}</span>'
                + (f'<span class="value__unit">{escape(found[2])}</span>' if found[2] else "") + "</p>")
    return f'<p class="prose">{escape(value)}</p>'


def _html(parts):
    """按答复的阅读顺序成文：标题与交付状态、原问题、正文与结果卡、说明、来源与引用。"""
    title = parts[0][1]
    out = ['<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">',
           '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src data:; style-src \'unsafe-inline\'">',
           f"<title>{escape(title)}</title><style>{_STYLE}</style></head><body><main>", _head(parts[1][1], title)]
    rest = parts[2:]
    if rest and rest[0][0] == "quote" and rest[0][1] != _WITHHELD and not rest[0][1].endswith(_UNAVAILABLE):
        out.append(f'<blockquote class="ask"><b>原问题</b>　{escape(rest[0][1])}</blockquote>')
        rest = rest[1:]
    if rest and rest[0] == ("quote", _WITHHELD):
        out.append(f'<p class="notice">{_WITHHELD}</p>')
        rest = rest[1:]
    notes, sources, lead, i = [], None, True, 0
    while i < len(rest):
        kind, value = rest[i]
        i += 1
        if kind == "h2" and value == "来源与引用" and sources is None:
            sources = [item for _, item in rest[i:]]
            break
        if kind == "quote":
            if value.endswith(_UNAVAILABLE):
                out.append(f'<p class="notice">{escape(value)}</p>')
            else:
                notes.append(value)
        elif kind == "figure":
            out.append(_figure(value))
        elif kind == "table":
            _card(out, "", "", _table(value), [])
        elif kind == "small" and i < len(rest) and rest[i][0] == "table":
            # A table the answer showed inline: its caption leads, the rows and columns are the ones it displayed.
            _card(out, value, "", _table(rest[i][1]), [])
            i += 1
        elif kind == "p":
            # The opening paragraph of the answer is its lead; the rest of the block keeps the body size.
            out.extend(f'<p class="{"prose lead" if lead and not n else "prose"}">{escape(text)}</p>'
                       for n, text in enumerate(re.split(r"\n\s*\n", value)))
            lead = False
        elif kind == "h2":
            note, body, method = None, [], []
            if i < len(rest) and rest[i][0] == "small" and i + 1 < len(rest) and rest[i + 1][0] in ("table", "p"):
                note = rest[i][1]
                i += 1
            if i < len(rest) and rest[i][0] == "table":
                body.extend(_table(rest[i][1]))
                i += 1
            elif i < len(rest) and rest[i][0] == "p":
                body.append(_paragraph(rest[i][1]))
                i += 1
            while i < len(rest) and rest[i][0] == "small":
                method.append(rest[i][1])
                i += 1
            _card(out, value, note, body, method)
        else:
            out.append(f"<p>{escape(value)}</p>")
    if notes:
        out.append('<section class="notes">' + "".join(f'<p class="note">{escape(note)}</p>' for note in notes) + "</section>")
    if sources is not None:
        out.append('<section class="sources"><h2>来源与引用</h2>')
        for line in sources:
            cited = re.fullmatch(r"〔(.+?)〕 (.*)", line, re.S)
            out.append(f'<p><span class="ref">{escape(cited[1])}</span><span class="mono">{escape(cited[2])}</span></p>'
                       if cited else f"<p>{escape(line)}</p>")
        out.append("</section>")
    out.append("</main></body></html>")
    return "".join(out)


def report_export(app, identity, fmt):
    if fmt not in (*_TYPES, "markdown"):
        raise Invalid("未知的报告格式")
    original = read_report(app.store, identity)
    resources = original["resources"]
    report = _reports._project(app.store, original)
    if report["state"] == "unavailable":
        raise Unavailable("报告没有可导出的内容")
    tables, images = {}, {}
    try:
        for product in report["content"]["product_views"]:
            if product["status"] != "available":
                continue
            ref = product["ref"]
            if product["kind"] == "table":
                tables[ref] = json.loads(get_artifact(app.store, resources[ref], reuse=True))
            elif product["kind"] == "chart":
                images[ref] = get_artifact(app.store, resources[ref], reuse=True)
        if fmt in ("zip", "md") and bool(images) != (fmt == "zip"):
            raise Conflict("报告图片范围已变化，请重新打开报告后下载。")

        def render(page):
            charts = _print.render_charts(page, images) if images else {}
            parts = list(_parts(report, tables, charts))
            if fmt in ("md", "zip", "markdown"):
                return _markdown(parts)
            html = _html(parts)
            return (_print.print_pdf(page, html) if fmt == "pdf" else html.encode()), fmt

        data, fmt = _print.render_offline(render) if images or fmt == "pdf" else render(None)
    except KratosError:
        raise
    except Exception as exc:
        raise ExportFailed(f"{fmt.upper()} 报告生成失败，请检查本地浏览器和报告资源后重试。") from exc
    current = _reports.report_detail(app, identity)
    if (current["title"] != report["title"] or
            current["content"]["product_views"] != report["content"]["product_views"]):
        raise Conflict("报告或其资源已变化，请重新打开报告。")
    return {"filename": f"{_name(report['title'])}.{fmt}", "media_type": _TYPES[fmt], "data": data}
