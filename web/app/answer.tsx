import { Fragment, useEffect, useState } from "react";
import { api, type Answer, type AnswerUsage, type Page, type Product } from "./api";
import { DataTable, Icon, scalar, type Translate } from "./ui";

function inline(text: string, citations: Answer["citations"]) {
  return text.split(/(\[\[[^\]]+\]\]|\*\*[^*]+\*\*|`[^`]+`)/).map((part, index) => {
    if (part.startsWith("[[") && part.endsWith("]]") && citations[part.slice(2, -2)]) {
      const key = part.slice(2, -2);
      return <sup key={index} title={citations[key]}>{key}</sup>;
    }
    if (part.startsWith("**") && part.endsWith("**")) return <strong key={index}>{part.slice(2, -2)}</strong>;
    if (part.startsWith("`") && part.endsWith("`")) return <code key={index}>{part.slice(1, -1)}</code>;
    return part;
  });
}

function Text({ text, citations }: { text: string; citations: Answer["citations"] }) {
  return text.split(/(```[^\n]*\n[\s\S]*?```)/).map((part, group) => {
    if (part.startsWith("```") && part.endsWith("```")) return <pre key={group} className="sk-answer__pre">
      <code>{part.slice(part.indexOf("\n") + 1, -3)}</code></pre>;
    return <Fragment key={group}>{part.trim().split(/\n\s*\n/).filter(Boolean).map((block, index) => {
      const lines = block.split("\n");
      const bullet = /^\s*[-*]\s+/;
      const numbered = /^\s*\d+[.)]\s+/;
      if (lines.every(line => bullet.test(line))) return <ul key={index}>
        {lines.map((line, row) => <li key={row}>{inline(line.replace(bullet, ""), citations)}</li>)}</ul>;
      if (lines.every(line => numbered.test(line))) return <ol key={index}>
        {lines.map((line, row) => <li key={row}>{inline(line.replace(numbered, ""), citations)}</li>)}</ol>;
      if (lines.length > 2 && lines[0].includes("|") && /^\s*\|?\s*:?-{2,}/.test(lines[1])) {
        const cells = (line: string) => line.trim().replace(/^\||\|$/g, "").split("|").map(v => v.trim());
        return <DataTable key={index} columns={cells(lines[0])} rows={lines.slice(2).map(cells)} />;
      }
      if (lines.length === 1 && /^#{1,6}\s+/.test(block)) return <h3 key={index}>
        {inline(block.replace(/^#{1,6}\s+/, ""), citations)}</h3>;
      return <p key={index} className="sz-lines">{inline(block, citations)}</p>;
    })}</Fragment>;
  });
}

function ResultPage({ session, reference, t }: { session: string; reference: string; t: Translate }) {
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState<Page>();
  const [error, setError] = useState("");
  useEffect(() => {
    let current = true;
    setError("");
    api.result(session, reference, offset).then(page => { if (current) setData(page); }).catch(error => {
      if (current) { setData(undefined); setError(error.message); }
    });
    return () => { current = false; };
  }, [session, reference, offset]);
  if (error) return <p role="alert">{error}</p>;
  if (!data) return <p role="status">{t("正在读取数据", "Loading data")}</p>;
  return <>
    <DataTable columns={data.columns} rows={data.rows} />
    <div className="sk-table__foot">
      <span>{t(`共 ${data.row_count} 行`, `${data.row_count} rows`)}</span><span className="sk-spacer" />
      <button className="sk-btn sk-btn--sm" disabled={offset === 0} onClick={() => setOffset(offset - 50)}>
        {t("上一页", "Previous")}</button>
      <button className="sk-btn sk-btn--sm" disabled={offset + 50 >= data.row_count} onClick={() => setOffset(offset + 50)}>
        {t("下一页", "Next")}</button>
    </div>
  </>;
}

async function saveDownload(response: Response, fallback: string) {
  const file = response.headers.get("Content-Disposition")?.match(/filename\*=UTF-8''([^;]+)/i)?.[1];
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = file ? decodeURIComponent(file) : fallback;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function Result({ session, answerId, product, t, expanded = false }: {
  session: string; answerId: string; product: Product; t: Translate; expanded?: boolean;
}) {
  const [dataOpen, setDataOpen] = useState(false);
  const [chartOpen, setChartOpen] = useState(expanded);
  const [chart, setChart] = useState("");
  const [error, setError] = useState("");
  const { ref, meta } = product;
  const title = meta.title || meta.label || ref;
  const chartAvailable = product.kind === "chart" && product.files.some(file => file.format === "html" && file.status === "available");

  useEffect(() => {
    if (!chartOpen || !chartAvailable) return;
    let current = true;
    api.file(session, answerId, ref, "html", true).then(response => response.text()).then(html => {
      if (current) setChart(html);
    }).catch(error => { if (current) setError(error.message); });
    return () => { current = false; };
  }, [session, answerId, ref, chartOpen, chartAvailable]);

  async function download(format: string, filename?: string) {
    setError("");
    try {
      const response = await api.file(session, answerId, ref, format);
      await saveDownload(response, filename || `${title}.${format}`);
    } catch (error) { setError((error as Error).message); }
  }

  if (product.status !== "available") return <p role="status">{product.reason ||
    t("此结果当前不可读", "This result is currently unavailable")}</p>;
  const pageRef = product.kind === "table" ? ref : meta.data_ref;
  return <section className="sz-result" data-result={ref}>
    <div className="sk-table__foot">
      <strong>{title}</strong>
      {product.kind === "value" && <span>{scalar(meta.value)} {meta.unit}</span>}
      {meta.scope && <span>{meta.scope}</span>}
      <span className="sk-spacer" />
      {pageRef && <button type="button" className="sk-btn sk-btn--ghost sk-btn--sm" aria-expanded={dataOpen}
        onClick={() => setDataOpen(!dataOpen)}>{t("查看数据", "View data")}</button>}
      {chartAvailable && <button type="button" className="sk-btn sk-btn--ghost sk-btn--sm" aria-expanded={chartOpen}
        onClick={() => setChartOpen(!chartOpen)}>{t("查看图表", "View chart")}</button>}
      {product.files.map(file => <button key={file.format} type="button" className="sk-btn sk-btn--ghost sk-btn--sm"
        disabled={file.status !== "available"} title={file.reason || t("下载", "Download")}
        onClick={() => void download(file.format, file.filename)}><Icon name="download" />{file.format.toUpperCase()}</button>)}
      <button type="button" className="sk-btn sk-btn--ghost sk-btn--sm" onClick={() => {
        setError("");
        void api.reproduce(session, answerId, ref).then(response => saveDownload(response, "reproduction.zip"))
          .catch(error => setError(error.message));
      }}><Icon name="download" />{t("复现此结果", "Reproduce result")}</button>
    </div>
    {chartOpen && chartAvailable && chart && <iframe title={title} className="sz-chart"
      sandbox="allow-scripts" srcDoc={chart} />}
    {dataOpen && pageRef && <ResultPage session={session} reference={pageRef} t={t} />}
    {error && <p role="alert">{error}</p>}
  </section>;
}

export function FormalAnswer({ answer, session, t }: { answer: Answer; session: string; t: Translate }) {
  const { answer_id, citations } = answer;
  const [usage, setUsage] = useState<AnswerUsage>();
  const [evidenceError, setEvidenceError] = useState("");
  useEffect(() => setUsage(undefined), [session, answer_id, answer.redacted, answer.delivery]);
  const review = answer.review.state;
  const placed = new Set<string>();
  const drawResult = (product: Product, expanded = false) =>
    <Result key={product.ref} session={session} answerId={answer_id} product={product} t={t} expanded={expanded} />;
  const body = answer.blocks.map(block => {
    const charts = answer.product_views.filter(product => product.kind === "chart" && block.refs.includes(product.ref)
      && !placed.has(product.ref) && !answer.items.some(item => item.ref === product.ref && item.block && item.block !== block.id));
    charts.forEach(chart => placed.add(chart.ref));
    return <section key={block.id}><Text text={block.text} citations={citations} />{charts.map(chart => drawResult(chart, true))}</section>;
  });
  return <article className="sk-answer" data-answer={answer_id} id={answer_id}>
    <div className="sk-answer__meta">
      {review === "passed" && <span className="sk-badge sk-badge--ok"><Icon name="check" />{t("已核实", "Verified")}</span>}
      {["failed", "unavailable", "not_dispatched"].includes(review) && <span className="sk-badge sk-badge--warn">
        {t("审核未完成", "Review incomplete")}</span>}
      {answer.delivery === "full" && <span className="sk-badge sk-badge--outline">{t("完整交付", "Complete")}</span>}
      {answer.delivery === "partial" && <span className="sk-badge sk-badge--warn">{t("部分交付", "Partial delivery")}</span>}
      {answer.redacted && <span className="sk-badge sk-badge--warn">{t("部分内容当前不可读", "Some content is unavailable")}</span>}
    </div>
    {answer.sources.length > 0 && <p className="sk-source-line">{answer.sources.map(source => source.ref).join(" · ")}</p>}
    {body}
    {!answer.blocks.length && !answer.notes.length && answer.body && <Text text={answer.body} citations={citations} />}
    {answer.product_views.filter(view => !placed.has(view.ref)).map(view => drawResult(view))}
    {answer.notes.map((note, index) => <div className="sk-notice sk-notice--warn" key={index}><Text text={note} citations={citations} /></div>)}
    {(answer.sources.length > 0 || answer.items.length > 0) && <details className="sz-details"><summary>{t("依据与证据", "Sources and evidence")}</summary>
      <div className="sk-table__foot">
        <button type="button" className="sk-btn sk-btn--ghost sk-btn--sm" onClick={() => {
          setEvidenceError("");
          void api.answerUsage(session, answer_id).then(setUsage).catch(error => setEvidenceError(error.message));
        }}>{t("实际用量", "Actual usage")}</button>
        {answer.product_views.length > 0 && <button type="button" className="sk-btn sk-btn--ghost sk-btn--sm" onClick={() => {
          setEvidenceError("");
          void api.reproduce(session, answer_id).then(response => saveDownload(response, "reproduction.zip"))
            .catch(error => setEvidenceError(error.message));
        }}><Icon name="download" />{t("下载复现包", "Download reproduction ZIP")}</button>}
      </div>
      {usage && (usage.status === "restricted" ? <p role="status">{t("本轮完整用量当前不可读", "Full request usage is unavailable")}</p>
        : <div role="status">
          <p>{t(`实际派发 ${usage.dispatches} 次`, `${usage.dispatches} actual dispatches`)}
            {" · "}{t(`审核 ${usage.calls.filter(call => call.purpose === "review").length} 次`,
              `${usage.calls.filter(call => call.purpose === "review").length} reviews`)}</p>
          {(["input", "output"] as const).map(key => {
            const tokens = usage.tokens[key];
            return <p key={key}>{key === "input" ? t("已知输入", "Known input") : t("已知输出", "Known output")}
              {" "}{tokens.known_sum} tokens
              {" · "}{t(`${tokens.reported_calls} 次有回执，${tokens.unknown_calls} 次未知`,
                `${tokens.reported_calls} reported, ${tokens.unknown_calls} unknown`)}</p>;
          })}
        </div>)}
      {evidenceError && <p role="alert">{evidenceError}</p>}
      {answer.sources.map(source => <section key={source.ref}>
        <strong>{source.ref}</strong>
        {source.description && <>
          <p>{t(`说明第 ${source.description_revision} 版`, `Description revision ${source.description_revision}`)}
            {" · "}{source.description.grain}</p>
          <dl>{Object.entries(source.description.columns).map(([key, value]) =>
            <Fragment key={key}><dt>{key}</dt><dd>{[value.meaning, value.unit].filter(Boolean).join(" · ")}</dd></Fragment>)}</dl>
        </>}
      </section>)}
      {answer.items.map(item => <p key={item.id}>
        {item.label} · {item.state === "delivered" ? t("已交付", "Delivered") : item.reason || t("未交付", "Undelivered")}
      </p>)}
    </details>}
  </article>;
}
