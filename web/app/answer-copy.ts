import { analysisTable } from "./result-meta";
import { api, type Answer, type Product } from "./api";
import { answerLayout } from "./answer-layout";
import { scalar, type Translate } from "./ui";

type TextPart = { html: string; plain: string };
type CopiedProduct = { node: HTMLElement; plain: string };

export class CopyViewChanged extends Error {
  constructor(readonly view: Answer) { super(); }
}

function chartImage(html: string): Promise<string> {
  return new Promise((resolve, reject) => {
    const frame = document.createElement("iframe");
    frame.sandbox.add("allow-scripts");
    frame.setAttribute("aria-hidden", "true");
    frame.style.cssText = "position:fixed;left:-10000px;top:0;width:840px;height:480px;border:0";
    const clear = () => {
      clearTimeout(timer);
      window.removeEventListener("message", receive);
      frame.remove();
    };
    const receive = (event: MessageEvent) => {
      if (event.source !== frame.contentWindow || event.data?.type !== "kratos-chart-png") return;
      clear();
      if (typeof event.data.png === "string" && /^data:image\/png;base64,[A-Za-z0-9+/=]+$/.test(event.data.png)) {
        resolve(event.data.png);
      } else reject(new Error("chart_render"));
    };
    const timer = window.setTimeout(() => { clear(); reject(new Error("chart_render")); }, 20000);
    window.addEventListener("message", receive);
    // The authorized Plotly document remains sandboxed, including when its chart is folded in the UI.
    const bridge = `<script>addEventListener("load", async () => {
      let png;
      try { png = await Plotly.toImage(document.querySelector(".plotly-graph-div"),
        {format:"png",width:840,height:480,scale:2}); } catch {}
      parent.postMessage({type:"kratos-chart-png",png}, "*");
    });</script>`;
    frame.srcdoc = html.replace(/<\/body>\s*<\/html>\s*$/i, bridge + "</body></html>");
    document.body.append(frame);
  });
}

function line(node: HTMLElement, text: string) {
  const paragraph = document.createElement("p");
  paragraph.textContent = text;
  node.append(paragraph);
  return paragraph;
}

async function copyProduct(session: string, answer: string, product: Product, t: Translate): Promise<CopiedProduct> {
  const { ref, kind, meta } = product;
  const node = document.createElement("div");
  const plain = [];
  const title = meta.title || meta.label || ref;
  plain.push(title);
  line(node, title);
  if (kind === "table") {
    const table = document.createElement("table");
    const head = table.createTHead();
    head.style.display = "table-header-group";
    const body = table.createTBody();
    table.style.borderCollapse = "collapse";
    const add = (container: HTMLTableSectionElement, cells: string[], header = false) => {
      const row = container.insertRow();
      for (const text of cells) {
        const cell = document.createElement(header ? "th" : "td");
        cell.style.cssText = "border:1px solid #98a5b2;padding:2pt 6pt";
        cell.textContent = text;
        row.append(cell);
      }
      plain.push(cells.join("\t"));
    };
    let offset = 0;
    let columns: string[] | undefined;
    let rowCount = 0;
    for (;;) {
      const page = await api.result(session, ref, offset);
      if (!columns) { columns = page.columns; rowCount = page.row_count; add(head, columns, true); }
      if (page.row_count !== rowCount || page.columns.length !== columns.length ||
          !page.columns.every((column, index) => column === columns![index]) ||
          page.rows.some(row => row.length !== columns!.length)) throw new Error("table_page");
      for (const row of page.rows) add(body, row.map(value =>
        analysisTable(meta, product.execution_method) && value == null ? t("未知", "Unknown") : scalar(value)));
      offset += page.rows.length;
      if (page.next_offset == null) {
        if (offset !== rowCount) throw new Error("table_page");
        break;
      }
      if (!page.rows.length || page.next_offset !== offset || offset >= rowCount) throw new Error("table_page");
    }
    node.append(table);
  } else if (kind === "chart") {
    const html = await (await api.file(session, answer, ref, "html", true)).text();
    const png = await chartImage(html);
    const image = document.createElement("img");
    image.src = png;
    image.alt = title;
    image.width = 480;
    image.height = 274;
    line(node, "").append(image);
    const axis = meta.chart;
    if (axis?.unit) {
      const unit = `${axis.y} · ${axis.unit}`;
      line(node, unit);
      plain.push(unit);
    }
    const source = new DOMParser().parseFromString(html, "text/html");
    for (const paragraph of source.querySelectorAll("body > p:not([data-answer-explanation])")) {
      const caption = paragraph.textContent?.trim();
      if (caption && caption !== meta.scope) { line(node, caption); plain.push(caption); }
    }
  } else if (kind === "value") {
    const value = [scalar(meta.value), meta.unit].filter(Boolean).join(" ");
    line(node, value);
    plain.push(value);
  }
  if (meta.scope) { line(node, meta.scope); plain.push(meta.scope); }
  const files = product.files.flatMap(file => file.status === "available" && file.filename ? [file.filename] : []);
  if (files.length) {
    const names = `${t("附件", "Files")} · ${files.join(" · ")}`;
    line(node, names);
    plain.push(names);
  }
  return { node, plain: plain.join("\n") };
}

export async function copyMaterial(session: string, answer: Answer, article: HTMLElement, t: Translate) {
  const capture = (element: Element): TextPart => {
    // The source line is appended once, after the answer. Preserve math in a portable form for plain text.
    const clone = element.cloneNode(true) as HTMLElement;
    clone.querySelectorAll(".sk-source-line").forEach(node => node.remove());
    clone.querySelectorAll(".katex").forEach(node => {
      const tex = node.querySelector("annotation")?.textContent;
      if (tex) node.replaceWith(tex);
    });
    // Rich paste uses native list numbering. Plain paste needs the explicit markers.
    const rich = clone.cloneNode(true) as HTMLElement;
    rich.querySelectorAll(".sk-anslist__mark").forEach(node => node.remove());
    const html = rich.innerHTML;
    // A detached clone has no innerText layout. Preserve table cells and list items explicitly.
    clone.querySelectorAll("table").forEach(table => {
      table.replaceWith([...table.rows].map(row => [...row.cells].map(c => c.textContent).join("\t")).join("\n"));
    });
    clone.querySelectorAll(".sk-anslist__mark").forEach(mark => mark.append(" "));
    [...clone.querySelectorAll("ul,ol")].reverse().forEach(list => {
      const nested = list.parentElement?.tagName === "LI";
      const rows = [...list.children].map(li => li.textContent).join("\n");
      list.replaceWith(nested ? "\n  " + rows.replaceAll("\n", "\n  ") + "\n" : rows);
    });
    clone.querySelectorAll("blockquote").forEach(quote => {
      quote.replaceWith("> " + [...quote.childNodes].map(child => child.textContent).join("\n").replaceAll("\n", "\n> "));
    });
    return { html, plain: [...clone.childNodes].map(node => node.textContent).join("\n").trim() };
  };
  const prose = new Map([...article.querySelectorAll<HTMLElement>("[data-answer-block]")]
    .map(element => [element.dataset.answerBlock, capture(element)]));
  const notes = [...article.querySelectorAll("[data-answer-note]")].map(capture);
  const check = async () => {
    const current = await api.answer(session, answer.answer_id);
    if (JSON.stringify(current) !== JSON.stringify(answer)) throw new CopyViewChanged(current);
  };
  await check();
  const { sections, trailing } = answerLayout(answer);
  const visible = [...new Map([...sections.flatMap(section => section.products), ...trailing].map(p => [p.ref, p])).values()];
  const products = new Map(await Promise.all(visible.filter(product => product.status === "available")
    .map(async product => [product.ref, await copyProduct(session, answer.answer_id, product, t)] as const)));
  const fragment = document.createElement("section");
  const text: string[] = [];
  function addText(part?: TextPart) {
    if (!part) return;
    const container = document.createElement("div");
    container.innerHTML = part.html;
    fragment.append(container);
    if (part.plain) text.push(part.plain);
  }
  function addProduct(product: Product) {
    const material = products.get(product.ref);
    if (material) { fragment.append(material.node); text.push(material.plain); products.delete(product.ref); }
  }
  for (const { block, products } of sections) {
    addText(prose.get(block.id));
    products.forEach(addProduct);
  }
  addText(prose.get(""));
  trailing.forEach(addProduct);
  notes.forEach(addText);
  for (const [label, references] of [
    [t("来源", "Sources"), answer.sources.map(source => source.ref)],
    [t("引用", "References"), Object.entries(answer.citations).map(([label, ref]) => `${label} · ${ref}`)],
  ] as const) {
    if (!references.length) continue;
    const referenceText = [label, ...references].join("\n");
    line(fragment, referenceText);
    text.push(referenceText);
  }
  await check();
  return { html: fragment.outerHTML, plain: text.join("\n\n") };
}
