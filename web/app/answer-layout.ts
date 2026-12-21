import type { Answer, Product, TableDisplay } from "./api";

/** Source refs read as `source:<name>:v<n>`; only the display form is shortened. */
export function sourceLabel(ref: string) {
  return ref.replace(/^source:/, "").replace(/:v(\d+)$/, " · v$1");
}

// A citation identifies evidence. Only independently delivered values deserve a second, standalone display.
export const isRecord = (product: Product) => product.kind === "summary" && !product.meta.summary_text;

// Reports may retain the selected column labels (including units) only in the original table header.
export function cells(line: string) {
  return line.trim().replace(/^\||\|$/g, "").split(/(?<!\\)\|/).map(raw => raw.trim()
    .replace(/\\([\\`*_{}\[\]()#!|~])/g, "$1")
    .replaceAll("&lt;", "<").replaceAll("&gt;", ">").replaceAll("&amp;", "&"));
}

function tableLabels(text: string, display: TableDisplay) {
  const lines = text.slice(display.prose.length).split("\n");
  const start = lines.findIndex(line => /^\s*\|\s*:?-{2,}/.test(line));
  if (start <= 0) return;
  const labels = cells(lines[start - 1]);
  return labels.length === display.columns.length ? labels : undefined;
}

export function selectionFor(block: Answer["blocks"][number], product: Product, citations: Answer["citations"]) {
  const display = block.table_display;
  return display && product.ref === (citations[display.cite] ?? block.refs[0]) ? display : undefined;
}

export function answerLayout(answer: Pick<Answer, "items" | "blocks" | "product_views" | "citations">) {
  const assigned = new Map(answer.items.flatMap(item =>
    item.ref && item.block && item.kind !== "file" && item.state === "delivered" ? [[item.ref, item.block] as const] : []));
  const deliverables = new Set(answer.items.filter(item => item.state === "delivered").map(item => item.ref));
  const cited = new Set(answer.blocks.filter(block => block.text.replace(/\[\[[^\]]+\]\]/g, "").trim()).flatMap(block => block.refs));
  const records = answer.product_views.filter(p => p.status === "available" && (isRecord(p) ||
    (p.kind === "value" && cited.has(p.ref) && !deliverables.has(p.ref))));
  // Use the registered table identity, even if a paragraph cites other evidence as well.
  const tableRefs = new Set(answer.product_views.filter(p => p.kind === "table" && p.status === "available").map(p => p.ref));
  function selectedRef(block: Answer["blocks"][number]) {
    if (!block.table_display) return;
    const ref = answer.citations[block.table_display.cite] ?? (block.refs.length === 1 ? block.refs[0] : undefined);
    if (ref && block.refs.includes(ref) && tableRefs.has(ref)) return ref;
  }
  for (const block of answer.blocks) {
    const ref = selectedRef(block);
    if (ref) assigned.set(ref, block.id);
  }
  const shown = new Set<string>();
  const placed = new Set(records.map(p => p.ref));
  const sections = answer.blocks.map(block => {
    const display = block.table_display;
    const ref = selectedRef(block);
    const key = ref && display && JSON.stringify([ref, display.columns]);
    const products = answer.product_views.filter(product => {
      if (key && product.ref === ref) return !shown.has(key);
      if (placed.has(product.ref)) return false;
      const owner = assigned.get(product.ref);
      return owner ? owner === block.id : block.refs.includes(product.ref);
    });
    // Distinct column views share the same downloadable original.
    for (const [index, product] of products.entries()) {
      if (placed.has(product.ref)) products[index] = { ...product, files: [] };
      placed.add(product.ref);
    }
    if (display && key) {
      shown.add(key);
      return { block: { ...block, text: display.prose, table_display: { ...display, labels: tableLabels(block.text, display) } }, products };
    }
    return { block: display ? { ...block, table_display: undefined } : block, products };
  });
  return { sections, records, trailing: answer.product_views.filter(product => !placed.has(product.ref)) };
}
