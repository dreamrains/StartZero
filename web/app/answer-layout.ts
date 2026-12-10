import type { Answer } from "./api";

export function answerLayout(answer: Answer) {
  const assigned = new Map(answer.items.flatMap(item =>
    item.ref && item.block && item.kind !== "file" && item.state === "delivered" ? [[item.ref, item.block] as const] : []));
  const placed = new Set<string>();
  const sections = answer.blocks.map(block => {
    const products = answer.product_views.filter(product => {
      if (placed.has(product.ref)) return false;
      const owner = assigned.get(product.ref);
      return owner ? owner === block.id : block.refs.includes(product.ref);
    });
    products.forEach(product => placed.add(product.ref));
    return { block, products };
  });
  return { sections, trailing: answer.product_views.filter(product => !placed.has(product.ref)) };
}
