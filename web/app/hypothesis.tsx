"use client";

import type { Answer, Investigation, InvestigationReading, Product } from "./api";
import { isRecord } from "./answer-layout";
import { Icon } from "./kit";
import type { Translate } from "./ui";

/** The status of a hypothesis in the words of the interface. The product names them in Chinese. */
export function statusLabel(status: string, t: Translate) {
  return t(status, ({
    "争议": "Contested", "未决": "Open", "失效": "Outdated", "不可检验": "Not testable",
    "反驳": "Refuted", "支持": "Supported", "建议": "Proposed"
  } as Record<string, string>)[status] || status);
}

/** Icon and badge kind for each status; one that is not listed reads as open. */
const STATE: Record<string, { icon: string; kind?: "ok" | "warn" }> = {
  "支持": { icon: "check", kind: "ok" }, "反驳": { icon: "x" }, "争议": { icon: "help", kind: "warn" },
  "未决": { icon: "clock" }, "失效": { icon: "ban" }, "不可检验": { icon: "unknown", kind: "warn" },
};
const TESTED = ["support", "against", "tested"];

export const isHypothesis = (block: Answer["blocks"][number]) => Boolean(block.investigation?.id.startsWith("H"));

/**
 * Rounds of prose and of competing explanations in the order the answer states them: neighbouring hypotheses
 * form one list, and the results they cite follow that list.
 */
export function groupSections(sections: { block: Answer["blocks"][number]; products: Product[] }[]) {
  const groups: ({ kind: "text"; block: Answer["blocks"][number]; products: Product[] } |
    { kind: "hypotheses"; records: Answer["blocks"][number][]; products: Product[] })[] = [];
  for (const section of sections) {
    const last = groups.at(-1);
    if (isHypothesis(section.block)) {
      if (last?.kind === "hypotheses") { last.records.push(section.block); last.products.push(...section.products); }
      else groups.push({ kind: "hypotheses", records: [section.block], products: [...section.products] });
    } else groups.push({ kind: "text", ...section });
  }
  return groups;
}

function Hypothesis({ block, reading, products, t }: {
  block: Answer["blocks"][number]; reading?: InvestigationReading; products: Product[]; t: Translate;
}) {
  const record = (reading ?? block.investigation) as Investigation;
  const status = reading?.current_status ?? record.status ?? "未决";
  const state = STATE[status] ?? STATE["未决"];
  const links = reading?.links ?? record.links ?? [];
  // The test is done once a result stands for or against the claim; until then it is only planned.
  const tested = links.some(link => TESTED.includes(link.role));
  const stale = reading?.stale_refs ?? [];
  const parts = [
    record.metric && record.scope ? `${record.metric} · ${record.scope}。` : "",
    record.signal ? t(`区分信号为${record.signal}。`, `What tells them apart: ${record.signal}.`) : "",
  ].filter(Boolean).join("");
  return <div className="sk-hypo__item" data-answer-text data-answer-block={block.id}>
    <span className="sk-hypo__name">{record.claim || record.id}</span>
    <span className={`sk-badge${state.kind ? ` sk-badge--${state.kind}` : " sk-badge--outline"}`}><Icon name={state.icon} />
      {statusLabel(status, t)}</span>
    {parts && <div className="sk-hypo__why">{parts}</div>}
    {record.limit && <div className="sk-hypo__why">{t("限制：", "Limit: ")}{record.limit}</div>}
    {stale.length > 0 && <div className="sk-hypo__why">{t(`所依据的 ${stale.length} 项结果已换版或不可用，需按当前来源重新核对。`,
      `${stale.length} result${stale.length > 1 ? "s" : ""} this rests on changed or became unavailable. Check it against the current sources.`)}</div>}
    {(record.test || links.length > 0 || record.needs || record.gap) && <div className="sk-hypo__tests">
      {record.test && <span className={`sk-hypo__test sk-hypo__test--${tested ? "done" : "plan"}`}>
        <Icon name={tested ? "check" : "circle"} />{tested ? t("已检验：", "Tested: ") : t("拟检验：", "Planned test: ")}{record.test}</span>}
      {links.map(link => {
        const title = products.find(product => product.ref === link.ref && !isRecord(product))?.meta.title;
        return <span className="sk-hypo__test" key={link.role + link.ref}>
          {{ support: t("支持", "Support"), against: t("反证", "Counterevidence"), tested: t("已检验", "Tested"),
            context: t("背景资料", "Context") }[link.role] ?? link.role}：{link.method}{title ? ` · ${title}` : ""}
          {stale.includes(link.ref) && t("（已换版或不可用）", " (changed or unavailable)")}
          {Object.entries(link.facts ?? {}).map(([key, value]) => <span key={key}> · {value}</span>)}</span>;
      })}
      {record.needs && <span className="sk-hypo__test sk-hypo__test--plan"><Icon name="plus" />
        {t("所需数据：", "Data needed: ")}{record.needs}</span>}
      {record.gap && <span className="sk-hypo__test sk-hypo__test--plan"><Icon name="circle" />
        {t("数据缺口：", "Data gap: ")}{record.gap}</span>}
    </div>}
  </div>;
}

/** The competing explanations of an answer as one list, where the answer states them. */
export function Hypotheses({ records, readings, products, t }: {
  records: Answer["blocks"][number][]; readings?: InvestigationReading[]; products: Product[]; t: Translate;
}) {
  return <div className="sk-block"><div className="sk-section-t">{t("竞争解释", "Competing explanations")}</div>
    <div className="sk-hypo">{records.map(block => <Hypothesis key={block.id} block={block} t={t} products={products}
      reading={readings?.find(item => item.id === block.investigation?.id)} />)}</div>
  </div>;
}
