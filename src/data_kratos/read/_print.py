"""Offline browser rendering. Never execute the saved HTML or any author-supplied script."""
from base64 import b64decode
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
import logging
from html import unescape
import json
import re
import sys

from data_kratos.contracts.errors import ExportFailed


_renderers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="report-render")


def render_offline(render):
    """Keep Playwright on its owning thread. Only immutable output leaves it."""
    ready = Future()

    def work():
        try:
            with offline_page() as page:
                ready.set_result(render(page))
        except BaseException as exc:
            if not ready.done():
                ready.set_exception(exc)
            else:
                logging.getLogger(__name__).warning("Offline browser cleanup failed", exc_info=True)

    _renderers.submit(work)
    return ready.result()


@contextmanager
def offline_page():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as engine:
        channel = "msedge" if sys.platform == "win32" else None
        browser = engine.chromium.launch(channel=channel, headless=True, args=["--disable-background-networking"])
        try:
            page = browser.new_page(offline=True, service_workers="block", viewport={"width": 1200, "height": 800})
            page.route("**/*", lambda route: route.abort())
            yield page
        finally:
            browser.close()


def _plot(data):
    source = data.decode("utf-8")
    marker = re.search(r'Plotly\.newPlot\(\s*"kratos-chart",\s*', source)
    if not marker:
        raise ExportFailed("存档图缺少可核验的图数据。")
    decoder = json.JSONDecoder()
    traces, end = decoder.raw_decode(source, marker.end())
    start = re.compile(r"\s*,\s*").match(source, end)
    if not start:
        raise ExportFailed("存档图缺少布局。")
    layout, last = decoder.raw_decode(source, start.end())
    if not traces or any(t.get("type") not in ("bar", "pie", "scatter") for t in traces):
        raise ExportFailed("存档图的类型无法静态呈现。")
    notes = re.findall(r"<p>(.*?)</p>", source[last:], re.S)
    return traces, layout, [unescape(note) for note in notes]


def render_charts(page, images):
    from plotly.offline import get_plotlyjs

    page.add_script_tag(content=get_plotlyjs())
    rendered = {}
    for ref, raw in images.items():
        traces, layout, notes = _plot(raw)
        url = page.evaluate(_RASTER, [traces, layout])
        data = b64decode(url.split(",", 1)[1], validate=True)
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ExportFailed("存档图未能生成 PNG。")
        rendered[ref] = data, notes
    return rendered


_RASTER = r"""async ([traces, layout]) => {
  const width = 1100, height = 490;
  const plot = document.createElement("div");
  document.body.appendChild(plot);
  try {
    // Only adjust the axis, never the series or its ordering.
    const axis = layout.xaxis || {};
    if (axis.type === "category") {
      const labels = [...new Set(traces.flatMap(t => t.x || []))];
      const context = document.createElement("canvas").getContext("2d");
      context.font = "14px sans-serif";
      const max = labels.reduce((n, s) => Math.max(n, context.measureText(String(s)).width), 1);
      const slots = Math.max(2, Math.floor((width - 180) / (max + 20)));
      if (labels.length > slots) {
        const ticks = Array.from({length:slots}, (_,i)=>Math.round(i*(labels.length-1)/(slots-1)));
        Object.assign(axis, {tickmode:"array", tickvals:ticks, ticktext:ticks.map(i=>labels[i])});
      }
    }
    // The report names the figure above the image, so the in-chart title gives its space to the plot.
    Object.assign(layout, {width,height,font:{...layout.font,size:13},autosize:false,
      title:{text:""},margin:{...layout.margin,t:24,b:56}});
    for (const key of ["xaxis","yaxis"]) if (layout[key]) layout[key].automargin = true;
    await Plotly.newPlot(plot, traces, layout, {staticPlot:true,displayModeBar:false});
    return await Plotly.toImage(plot, {format:"png", width,height,scale:1.5});
  } finally { Plotly.purge(plot); plot.remove(); }
}"""


def print_pdf(page, html):
    page.emulate_media(media="print")
    page.set_content(html, wait_until="load")
    problem = page.evaluate(_PAGINATE)
    if problem:
        raise ExportFailed(problem)
    return page.pdf(prefer_css_page_size=True, print_background=True, display_header_footer=True,
                    header_template="<span></span>", footer_template=(
                        '<div style="width:100%;text-align:center;font-size:9pt;color:#6c6b84">'
                        '<span class="pageNumber"></span> / <span class="totalPages"></span></div>'))


# A4 landscape, 12 mm margins. Measure the actual print font, headers and cells.
_PAGINATE = r"""async () => {
  await document.fonts.ready;
  const width = Math.floor((297-24)*96/25.4)-4;
  const height = Math.floor((210-24)*96/25.4)-8;
  for (const table of [...document.querySelectorAll("table")]) {
    const box = table.parentElement;
    const names = Array.from(table.tHead.rows[0].cells, c => c.textContent);
    const all = names.map((_,i)=>i);
    const rows = Array.from(table.tBodies[0].rows);
    const key = Math.max(0, names.findIndex(n=>/订单号|订单编号|日期|^(date|order[ _-]?id|day)$/i.test(n)));
    table.style.cssText = "width:max-content;min-width:0;table-layout:auto;white-space:nowrap";
    const sizes = Array.from(table.tHead.rows[0].cells, c => Math.ceil(c.getBoundingClientRect().width)+2);
    const sum = cols => cols.reduce((n,i)=>n+sizes[i],0);
    const bands = [];
    if (sum(all) <= width) bands.push(all);
    else {
      sizes[key] = Math.min(sizes[key], Math.floor(width/3));
      let band = [key];
      const groups = [];
      for (const i of all.filter(i=>i!==key)) {
        sizes[i] = Math.min(sizes[i], width-sizes[key]-2);
        const prefix = names[i].split(/[_ ·（(]/)[0];
        const last = groups.at(-1);
        if (last && prefix === last.prefix && sum([key,...last.cols,i]) <= width)
          last.cols.push(i);
        else groups.push({prefix,cols:[i]});
      }
      for (const group of groups) {
        if (band.length>1 && sum([...band,...group.cols])>width) { bands.push(band); band=[key]; }
        band.push(...group.cols);
      }
      bands.push(band);
    }
    const make = (cols, index) => {
      const out = document.createElement("table");
      const group = document.createElement("colgroup");
      for (const i of cols) {
        const col=document.createElement("col");
        col.style.width = (100*sizes[i]/sum(cols))+"%";
        group.append(col);
      }
      out.append(group);
      const head=out.createTHead();
      const h=head.insertRow();
      for (const i of cols) h.append(table.tHead.rows[0].cells[i].cloneNode(true));
      out.createTBody();
      return out;
    };
    const addRow = (out,cols,row) => {
      const copy=out.tBodies[0].insertRow();
      for (const i of cols) copy.append(row.cells[i].cloneNode(true));
    };
    const parts=bands.map(make);
    for (const [i,out] of parts.entries()) {
      for (const row of rows) addRow(out,bands[i],row);
      box.append(out);
    }
    table.remove();
    if (bands.length===1 && parts[0].getBoundingClientRect().height < height-45) continue;
    const heights=rows.map((_,i)=>Math.max(...parts.map(p=>p.tBodies[0].rows[i].getBoundingClientRect().height)));
    const head=Math.max(...parts.map(p=>p.tHead.getBoundingClientRect().height));
    if (head>height-60) return "表头超出打印范围，请改用 HTML 查看完整表。";
    const top = box.getBoundingClientRect().top;
    let first=0;
    do {
      let used=head+48, end=first;
      const opening = first===0 && top>=0 && top<height*0.65 && top+used+(heights[0]||0)<height;
      const available = opening ? height-top-3 : height;
      while(end<rows.length && used+heights[end]<=available) used+=heights[end++];
      if (end===first && rows.length) return "单行文字超出可打印范围，请改用 HTML 查看完整表。";
      for(const [i,part] of parts.entries()) {
        const section=document.createElement("section");
        section.className="sheet";
        if (opening && i===0) section.style.breakBefore="auto";
        const label=document.createElement("h3");
        label.textContent=box.dataset.name+" · "+(rows.length? (first+1)+"–"+end+" / "+rows.length+" 行":"0 行")
          +" · 列组 "+(i+1)+" / "+parts.length;
        const scope = box.dataset.scope;
        if (scope && scope.length<=45) label.textContent += " · "+scope;
        const copy=part.cloneNode(false);
        copy.append(part.querySelector("colgroup").cloneNode(true),part.tHead.cloneNode(true));
        const body=copy.createTBody();
        for(let j=first;j<end;j++) body.append(part.tBodies[0].rows[j].cloneNode(true));
        section.append(label,copy);
        box.before(section);
        if (section.getBoundingClientRect().height>height) return "表格超出打印范围，请改用 HTML 查看。";
      }
      first=end;
    } while(first<rows.length);
    box.remove();
  }
  return null;
}"""
