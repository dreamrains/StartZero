import { Fragment, useEffect, useState } from "react";
import { api, ApiError, errorText, saveDownload, type Answer, type Page, type Product, type Project, type Report,
  type ReportContent, type ReportPreview, type ReportSummary, type TableDisplay, type Session } from "./api";
import { ChartPreview } from "./chart-preview";
import { answerLayout, selectionFor, sourceLabel } from "./answer-layout";
import { groupSections, Hypotheses } from "./hypothesis";
import { answerProse, Text } from "./answer-prose";
import { CalculationMethod, ResultPage } from "./answer-body";
import { DataTable, Icon, IconButton } from "./ui";
import { Disclosure, Modal, toast, useMenu, type MenuEntry, type Translate } from "./kit";

const pad = (value: number) => String(value).padStart(2, "0");
/** Local time as the interface shows it: `2026-12-14 09:05`. */
function clock(date: Date) {
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

/** What the host will save: a table, chart or value, or a text block with something in it. An answer that delivered
 *  nothing but files has nothing to save as a report. */
export function saveable(answer: Pick<Answer, "blocks" | "product_views">) {
  return answer.product_views.some(product => ["table", "chart", "value"].includes(product.kind)) ||
    answer.blocks.some(block => block.text.trim());
}

/* ---------- pieces shared by the preview, the save dialog and the report page ---------- */

function Resource({ product, report, session, answer, t, selection }: {
  product: Product; report?: string; session: string; answer: string; t: Translate; selection?: TableDisplay;
}) {
  const [chart, setChart] = useState("");
  const [error, setError] = useState("");
  const { ref, meta, kind, status } = product;
  useEffect(() => {
    if (status !== "available" || kind !== "chart") return;
    let current = true;
    (report ? api.reportChart(report, ref) : api.file(session, answer, ref, "html", true))
      .then(response => response.text()).then(value => { if (current) setChart(value); })
      .catch(e => { if (current) setError(errorText(e, t)); });
    return () => { current = false; };
  }, [report, ref, session, answer, status, kind]);
  const title = meta.title || meta.label || ref;
  const lost = status === "missing" ? t("报告保存的这项资源缺失", "The saved resource is missing") :
    status === "corrupt" ? t("报告保存的这项资源损坏", "The saved resource is damaged") : "";
  return <section className="sk-block sk-result sz-result">
    {lost ? <div className="sk-revoked" role="status"><Icon name="ban" />
      <span>{title} · {lost}</span></div> : <>
      {meta.summary_text && <><strong>{title}</strong><p>{meta.summary_text}</p>
        {meta.scope && <p className="sk-hint">{meta.scope}</p>}</>}
      {kind === "value" && <div className="sk-value">
        <span className="sk-value__label">{title}</span>
        <span className="sk-value__num">{String(meta.value ?? t("未知", "Unknown"))}</span>
        <span className="sk-value__unit">{meta.unit}</span>
        {meta.scope && <span className="sk-value__scope">{meta.scope}</span>}
      </div>}
      {kind === "table" && <>
        <div className="sk-result__head"><span className="sk-result__title">{title}</span>
          {selection && <sup className="sk-ref" data-tip={ref}>{selection.cite}</sup>}
          {meta.scope && <span className="sk-result__note" data-tip={meta.scope}>{meta.scope}</span>}</div>
        <ResultPage session={session} report={report} reference={ref} t={t} selection={selection} meta={meta} method={product.execution_method} />
      </>}
      {chart && (meta.chart?.illustration ?
        <iframe title={title} className="sz-plot sz-illustration" height={450} sandbox="allow-scripts" srcDoc={chart} /> :
        <div className="sk-chart"><div className="sk-chart__head"><span className="sk-chart__title">{title}</span>
          <span className="sk-chart__sub">{[meta.scope, meta.chart?.unit].filter(Boolean).join(" · ")}</span></div>
          <ChartPreview method={product.execution_method} title={title} scope={meta.scope} html={chart} /></div>)}
      {error && <p role="alert">{error}</p>}
      <CalculationMethod product={product} t={t} />
    </>}
  </section>;
}

/** What the original answer did not deliver, and what the report can no longer read. */
function Missing({ content, t }: { content: ReportContent; t: Translate }) {
  const gaps = content.items.filter(item => item.state !== "delivered");
  const lost = content.product_views.filter(product => product.status !== "available");
  if (!gaps.length && !lost.length) return null;
  const group = (title: string, icon: string, rows: [string, string][]) => rows.length ? <>
    <div className="sk-section-t">{title}</div>
    <ul className="sk-save__missing">{rows.map(([name, why], index) => <li key={index}><Icon name={icon} />
      <span><b>{name}</b>　{why}</span></li>)}</ul></> : null;
  return <div className="sk-block">
    {group(t("原有缺项", "Gaps in the original delivery"), "triangle",
      gaps.map(item => [item.label, item.missing || item.missing || item.reason || t("未交付", "Not delivered")]))}
    {group(t("当前不可用项", "Currently unavailable"), "ban", lost.map(product => {
      const lostText = product.status === "missing" ? t("报告保存的资源缺失", "The saved resource is missing") :
        t("报告保存的资源损坏", "The saved resource is damaged");
      return [product.meta.title || product.meta.label || product.ref, lostText];
    }))}
  </div>;
}

function ReportBody({ content, report, session, t }: {
  content: ReportContent; report?: string; session: string; t: Translate;
}) {
  const { sections, trailing, records } = answerLayout(content);
  const resource = (product: Product, selection?: TableDisplay) => <Resource selection={selection} key={product.ref} product={product} report={report}
    session={session} answer={content.answer_id} t={t} />;
  const grain = content.sources.map(source => source.description?.grain).filter(Boolean);
  const sources = content.sources.length > 0 && <p className="sk-source-line">
      {grain.length > 0 && <>{t("口径：", "Definitions: ")}{grain.join("；")}{"　·　"}</>}{t("来源：", "Sources: ")}
      {content.sources.map((source, index) => <Fragment key={source.ref}>
        {index > 0 && "　＋　"}<span>{sourceLabel(source.ref)}{source.status === "deleted" ? t("（源文件已删除）", " (source deleted)") :
          source.status === "revoked" ? t("（原件不可读）", " (source unavailable)") : ""}</span></Fragment>)}</p>;
  const groups = groupSections(sections);
  const paragraphs = answerProse(groups, content.citations, sources);
  return <article className="sk-answer" data-original={content.answer_id}>
    {content.redacted && <div className="sk-notice sk-notice--warn" role="status"><Icon name="ban" /><div>
      {t("保存时部分内容不可用，仅保留下列内容。", "Some original content was unavailable when saving.")}</div></div>}
    {!sections.length && sources}
    {groups.map((group, index) => group.kind === "hypotheses" ? <Fragment key={group.records[0].id}>
      {index === 0 && sources}
      <Hypotheses records={group.records} products={content.product_views} t={t} />{group.products.map(p => resource(p))}</Fragment> :
      <section key={group.block.id}><div className="sz-prose">{paragraphs[index]}</div>
        {group.products.map(product => resource(product,
        selectionFor(group.block, product, content.citations)))}</section>)}
    {trailing.map(p => resource(p))}
    {content.notes.map((note, index) => <div className="sk-block" key={index}><div className="sk-note"><Icon name="info" />
      <div><Text text={note} citations={content.citations} /></div></div></div>)}
    {content.question && <div className="sk-report__ask"><b>{t("本轮原问题", "Original question")}</b>　<span>{content.question}</span></div>}
    {content.sources.map((source, index) => source.description && <Disclosure key={index}
      label={<>{sourceLabel(source.ref)} · {t("口径", "Definitions")} {source.description_revision}</>}>
      <p>{source.description.grain}</p>
      {Object.entries(source.description.columns).map(([key, value]) =>
        <p key={key}>{key} · {[value.meaning, value.unit].filter(Boolean).join(" · ")}</p>)}
    </Disclosure>)}
    {records.length > 0 && <Disclosure evidence label={t("依据与证据", "Sources and evidence")}>
      {records.map(product => <div className="sk-record" key={product.ref}><div className="sk-record__body">
        <span className="sk-record__title">{product.meta.title || product.meta.label || product.ref}</span>
        <span className="sk-record__meta">{String(product.meta.value ?? "")} {product.meta.unit} {product.meta.scope}</span>
        <CalculationMethod product={product} t={t} />
      </div></div>)}
    </Disclosure>}
    <Missing content={content} t={t} />
  </article>;
}

/* ---------- save as report ---------- */

export function SaveReport({ session, answer, close, t, onSaved }: {
  session: string; answer: string; close: () => void; t: Translate; onSaved: () => void;
}) {
  const now = new Date();
  const defaultTitle = t(`分析报告 · ${pad(now.getMonth() + 1)}-${pad(now.getDate())} ${pad(now.getHours())}:${pad(now.getMinutes())}`,
    `Report · ${pad(now.getMonth() + 1)}-${pad(now.getDate())} ${pad(now.getHours())}:${pad(now.getMinutes())}`);
  // Left empty, the title is still the default one, so the page and the list never show two different defaults.
  const [title, setTitle] = useState(defaultTitle);
  const [preview, setPreview] = useState<ReportPreview>();
  const [include, setInclude] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<{ kind: "warn" | "err"; icon: string; text: string }>();
  const [failed, setFailed] = useState(false);
  const [command, setCommand] = useState(() => crypto.randomUUID());
  useEffect(() => {
    let current = true;
    api.reportPreview(session, answer).then(value => { if (current) setPreview(value); })
      .catch(e => { if (current) setNotice({ kind: "err", icon: "alert", text: errorText(e, t) }); });
    return () => { current = false; };
  }, [session, answer]);
  async function save() {
    if (!preview?.revision || busy) return;
    setBusy(true);
    setNotice(undefined);
    try {
      await api.saveReport({ session_id: session, answer_id: answer, command_id: command,
        title: title.trim(), include_question: include, revision: preview.revision });
      toast(t("已保存到已存报告", "Saved to reports"), { icon: "check-c", action: { label: t("查看", "View"), run: onSaved } });
      close();
    } catch (e) {
      if (e instanceof ApiError && e.reason === "preview_changed") {
        // The formal content moved on: show what would be saved now and ask again.
        try {
          setPreview(await api.reportPreview(session, answer));
          setNotice({ kind: "warn", icon: "triangle",
            text: t("预览之后正式内容有变化，预览已更新。请确认后再保存。", "The formal content changed after the preview and the preview was refreshed. Review before saving.") });
        } catch (failure) { setNotice({ kind: "err", icon: "alert", text: errorText(failure, t) }); }
      } else if (e instanceof ApiError && e.status === 404) {
        setPreview(undefined);
        setNotice({ kind: "err", icon: "alert", text: t("原答复或资源不可用，请关闭后重新查看。", "The answer or a resource is unavailable. Close and try again.") });
      } else {
        setFailed(true);
        setNotice({ kind: "err", icon: "alert", text: t(`保存失败：${errorText(e, t)}`, `Save failed: ${errorText(e, t)}`) });
      }
    } finally { setBusy(false); }
  }
  const paragraphs = preview?.content.blocks.filter(block => block.text.trim()).length ?? 0;
  const tables = preview?.content.product_views.filter(product => product.kind === "table") ?? [];
  const charts = preview?.content.product_views.filter(product => product.kind === "chart") ?? [];
  const scope = preview?.revision ? <>
    {paragraphs > 0 && <div className="sk-save__cell"><b>{paragraphs}</b>
      <span>{t(`${paragraphs} 段正文`, `${paragraphs} paragraph${paragraphs > 1 ? "s" : ""}`)}</span></div>}
    {tables.length > 0 && <div className="sk-save__cell"><b>{tables.length}</b>
      <span>{t(`${tables.length} 张表`, `${tables.length} table${tables.length > 1 ? "s" : ""}`)} · {tables.reduce((sum, item) => sum + (item.meta.row_count ?? 0), 0)} {t("行", "rows")}</span></div>}
    {charts.length > 0 && <div className="sk-save__cell"><b>{charts.length}</b>
      <span>{t(`${charts.length} 张图`, `${charts.length} chart${charts.length > 1 ? "s" : ""}`)}</span></div>}</> : null;
  return <Modal id="save-report" title={t("另存为报告", "Save as report")} close={close} busy={busy} size="lg" t={t}>
    <div className="sk-dialog__body">
      {!preview ? <>
        {notice && <div className={`sk-notice sk-notice--${notice.kind}`} role="alert"><Icon name={notice.icon} /><div>{notice.text}</div></div>}
        {!notice && <p role="status">{t("正在读取", "Loading")}</p>}</> : !preview.revision ? <p>{preview.reason === "files_only" ?
          t("本轮仅交付文件，请从本轮答复下载", "This round delivered files only. Download them from the answer.") :
          t("本轮没有可保存的正式正文或表图。", "No formal text, table or chart is available to save.")}</p> : <>
        <div className="sk-form">
          <div className="sk-field"><label>{t("标题", "Title")}</label>
            <input className="sk-input" aria-label={t("标题", "Title")} value={title} disabled={busy}
              onChange={e => { setTitle(e.target.value); setFailed(false); setCommand(crypto.randomUUID()); }} />
            <div className="sk-hint">{t("默认是「分析报告」加保存时间。同名报告可以并存，列表按保存时间区分。",
              "Defaults to “Report” plus the save time. Reports may share a title; the list tells them apart by save time.")}</div></div>
          <div className="sk-field"><label>{t("保存范围", "What is saved")}</label>
            <div className="sk-save__scope">{scope}</div>
            {preview.question && <label className="sk-choice">
              <input className="sk-opt__in" type="checkbox" checked={include} disabled={busy}
                onChange={e => { setInclude(e.target.checked); setFailed(false); setCommand(crypto.randomUUID()); }} />
              <span className="sk-check" aria-hidden="true"><Icon name="check" /></span>
              <span className="sk-choice__body"><span className="sk-choice__name">{t("包含本轮原问题", "Include the original question")}</span>
                <span className="sk-choice__desc">{t("默认不包含，只写入本轮允许披露的原问题。", "Off by default. Only the original question that may be disclosed is written.")}</span></span>
            </label>}</div>
          {preview.content.has_files && <div className="sk-notice sk-notice--info"><Icon name="info" /><div>
            {t("正文和表图将保存到报告，独立文件请从本轮答复下载", "Text, tables and charts are saved to the report. Download separate files from the answer.")}</div></div>}
          {notice && <div className={`sk-notice sk-notice--${notice.kind}`} role="alert"><Icon name={notice.icon} /><div>{notice.text}</div></div>}
        </div>
        <div className="sk-section-t" style={{ marginTop: 16 }}>{t("预览", "Preview")}</div>
        <div className="sk-save__preview"><p className="sk-lead sz-save-title">{title.trim() || defaultTitle}</p>
          <ReportBody key={preview.revision} session={session} content={preview.content} t={t} /></div>
        {/* Outside the scrolling preview, so the gaps are read before the button is reached. */}
        <Missing content={preview.content} t={t} />
      </>}
    </div>
    <div className="sk-dialog__foot">
      <button type="button" className="sk-btn sk-btn--ghost" data-autofocus disabled={busy} onClick={close}>{t("取消", "Cancel")}</button>
      <button type="button" className="sk-btn sk-btn--primary" disabled={busy || !preview?.revision} onClick={() => void save()}>
        {busy && <Icon name="loader" className="sk-spin" />}{busy ? t("正在保存…", "Saving…") : failed ? t("重试", "Retry") : t("保存到个人数据区", "Save to my data")}</button>
    </div>
  </Modal>;
}

/* ---------- reports in the data space ---------- */

function stateName(state: string, t: Translate) {
  return state === "available" ? t("可读", "Readable") : state === "partial" ? t("部分不可用", "Partly unavailable") :
    t("全部不可用", "Unavailable");
}

function StateBadge({ state, t }: { state: string; t: Translate }) {
  const kind = state === "available" ? "" : state === "partial" ? "warn" : "err";
  const why = state === "available" ? t("正文、表图与保存时一致", "Text, tables and charts match the save") : state === "partial" ?
    t("部分报告资源无法读取，详情列出受影响的内容", "Some saved resources cannot be read. The report lists the affected items.") :
    t("报告资源缺件，当前没有可读内容", "Report resources are missing; nothing is readable");
  return <span className={`sk-badge${kind ? ` sk-badge--${kind}` : ""}`} data-tip={why}>{stateName(state, t)}</span>;
}

const exportLabel = (format: string, t: Translate) => format === "html" ? "HTML" : format === "pdf" ? "PDF" : format === "zip" ?
  t("下载 Markdown 和图片（.zip）", "Download Markdown and images (.zip)") : t("下载 Markdown（.md）", "Download Markdown (.md)");
const exportName = (format: string) => format === "zip" ? "Markdown" : format === "md" ? "Markdown" : format.toUpperCase();

async function exportFile(report: string, format: string, t: Translate) {
  await saveDownload(await api.reportExport(report, format), "report." + format);
  toast(t(`已导出 ${exportName(format)}`, `Exported ${exportName(format)}`), { icon: "download" });
}

function ExportBar({ report, t }: { report: Report; t: Translate }) {
  const [pending, setPending] = useState("");
  const [failed, setFailed] = useState<Record<string, string>>({});
  const images = report.content.product_views.some(product => product.kind === "chart" && product.status === "available");
  const markdown = images ? "zip" : "md";
  const off = report.state === "unavailable";
  async function run(format: string) {
    if (pending || off) return;
    setPending(format);
    setFailed(old => { const next = { ...old }; delete next[format]; return next; });
    try { await exportFile(report.report_id, format, t); }
    catch (error) { setFailed(old => ({ ...old, [format]: errorText(error, t) })); }
    finally { setPending(""); }
  }
  return <>
    <div className="sk-report__export"><span>{t("导出", "Export")}</span>
      {off ? <span className="is-muted">{t("报告内容全部不可用，不能导出", "This report is fully unavailable and cannot be exported")}</span> :
        ["html", markdown, "pdf"].map(format => <button type="button" key={format} className="sk-btn sk-btn--secondary sk-btn--sm"
          aria-disabled={Boolean(pending)} onClick={() => void run(format)}><Icon name="download" className="ic-14" />
          {pending === format ? t("生成中…", "Preparing…") : exportLabel(format, t)}</button>)}</div>
    {images && !off && <div className="sk-export__hint"><Icon name="info" className="ic-13" />
      {t("解压后打开 Markdown 文件，移动时请保留图片目录", "Open the Markdown file after unzipping. Keep the image folder with it when moving.")}</div>}
    {Object.entries(failed).map(([format, why]) => <div className="sk-export__fail" role="alert" key={format}>
      <Icon name="alert" className="ic-14" />
      <span>{t(`${exportName(format)} 导出失败：${why}`, `${exportName(format)} export failed: ${why}`)}</span>
      <button type="button" className="sk-link" onClick={() => void run(format)}>{t("重试", "Retry")}</button></div>)}
  </>;
}

/** A report is exported with a toast for how it went, because a row has no room for a note under it. */
async function exportWithToast(report: string, format: string | undefined, t: Translate, markdown?: "md" | "zip") {
  const name = format ? exportName(format) : "Markdown";
  try {
    // The Markdown form depends on the charts, which only the report itself tells.
    const chosen = format ?? markdown ?? ((await api.report(report)).content.product_views.some(product =>
      product.kind === "chart" && product.status === "available") ? "zip" : "md");
    await exportFile(report, chosen, t);
  } catch (error) {
    toast(t(`${name} 导出失败：${errorText(error, t)}`, `${name} export failed: ${errorText(error, t)}`), { icon: "alert" });
  }
}

/** The menu of a report is the same from its row and from its page. */
export function reportEntries(row: ReportSummary, t: Translate, actions: { rename: () => void; remove: () => void }, markdown?: "md" | "zip") {
  const off = row.state === "unavailable";
  const entries: MenuEntry[] = [{ label: t("重命名", "Rename"), icon: "pencil", onSelect: actions.rename }, "separator",
    { label: "HTML", icon: "download", disabled: off, onSelect: () => void exportWithToast(row.report_id, "html", t) },
    { label: exportLabel("md", t), icon: "download", disabled: off, onSelect: () => void exportWithToast(row.report_id, undefined, t, markdown) },
    { label: "PDF", icon: "download", disabled: off, onSelect: () => void exportWithToast(row.report_id, "pdf", t) }, "separator",
    { label: t("删除报告", "Delete report"), icon: "trash", danger: true, onSelect: actions.remove }];
  return entries;
}

const sourceLost = (status: string | undefined, t: Translate) => status === "deleted" ? t("源文件已删除", "Source deleted") :
  status === "removed" ? t("该来源已从原会话移除", "Source removed from the original chat") :
  status === "revoked" ? t("原件已撤权", "Source access revoked") : "";

export function ReportsList({ rows, total, query, search, sessions, projects, error, retry, select, open, menu, t }: {
  rows?: ReportSummary[]; total: number; query: string; search: (query: string) => void;
  sessions: Session[]; projects: Project[]; error?: Error; retry: () => void;
  select: (id: string) => void; open: (row: ReportSummary) => void;
  menu: (row: ReportSummary, anchor: HTMLButtonElement) => void; t: Translate;
}) {
  const reportsLabel = t("已存报告", "Reports");
  const searchLabel = t("按标题搜索", "Search by title");
  return <div id="reports" className="sz-contents">
    <header className="sk-head"><span>{t("数据空间", "Data space")}</span><span className="sk-sep">/</span>
      <span className="sk-head__title">{reportsLabel}</span></header>
    <div className="sk-scroll"><div className="sk-page">
      <div className="sk-page__bar"><h2 className="sk-page__title">{reportsLabel}</h2>
        <span className="sk-hint">{t(`${total} 份`, `${total} report${total === 1 ? "" : "s"}`)}</span><span className="sk-spacer" />
        <div className="sk-search-page"><Icon name="search" />
          <input className="sk-input" type="search" aria-label={searchLabel} placeholder={searchLabel} value={query}
            onChange={event => search(event.target.value)} /></div></div>
      {error ? <div className="sk-state sk-state--sm">
        <div className="sk-state__icon sz-err"><Icon name="alert" /></div>
        <div className="sk-state__title">{t("报告列表加载失败", "Could not load reports")}</div>
        <div className="sk-state__desc">{errorText(error, t)}</div>
        <button type="button" className="sk-btn sk-btn--secondary" onClick={retry}>{t("重试", "Retry")}</button>
      </div> : !rows ? <div className="sk-table-wrap"><table className="sk-table">
        <thead><tr><th>{t("标题", "Title")}</th><th>{t("保存时间", "Saved")}</th><th>{t("内容状态", "Status")}</th>
          <th>{t("来源", "Source")}</th><th className="num">{t("操作", "Actions")}</th></tr></thead>
        <tbody>{Array.from({ length: 3 }, (_, index) => <tr key={index}><td colSpan={5}><div className="sk-skel-row">
          <span className="sk-skel" /><span className="sk-skel" style={{ width: "40%" }} /></div></td></tr>)}</tbody>
      </table></div> : !rows.length ? <div className="sk-state sk-state--sm">
        <div className="sk-state__icon"><Icon name={query ? "search" : "file-text"} /></div>
        <div className="sk-state__title">{query ? t("没有标题匹配的报告", "No reports match this title") : t("还没有保存的报告", "No reports yet")}</div>
        {!query && <div className="sk-state__desc">{t("在一轮正式答复的菜单里选择「另存为报告…」，保存后在这里找到。",
          "Choose “Save as report…” from a formal answer’s menu. Saved reports appear here.")}</div>}
      </div> : <div className="sk-table-wrap sz-table-scroll"><table className="sk-table sz-report-table">
        <thead><tr><th>{t("标题", "Title")}</th><th>{t("保存时间", "Saved")}</th><th>{t("内容状态", "Status")}</th>
          <th>{t("来源", "Source")}</th><th className="num">{t("操作", "Actions")}</th></tr></thead>
        <tbody>{rows.map(row => {
          const session = sessions.find(item => item.session_id === row.session_id);
          const project = projects.find(item => item.project_id === session?.project_id);
          const more = t("更多", "More");
          return <tr key={row.report_id} onClick={() => select(row.report_id)}>
            <td><div className="sk-fname"><Icon name="file-text" /><span>
              <button type="button" className="sz-cell-link" onClick={event => { event.stopPropagation(); select(row.report_id); }}>
                {row.title}</button></span></div></td>
            <td>{clock(new Date(row.created_at))}</td>
            <td><StateBadge state={row.state} t={t} /></td>
            <td>{row.origin === "available" && session ? <button type="button" className="sk-link"
              onClick={event => { event.stopPropagation(); open(row); }}>
              {project ? `${project.name} / ` : ""}{session.title || session.session_id}</button> :
              <span className="is-muted">{row.origin === "answer_deleted" ? t("原答复已删除", "Original answer deleted") :
                t("来源会话已删除", "Source chat deleted")}</span>}</td>
            <td className="num"><button type="button" className="sk-iconbtn sk-rowact" data-tip={more} aria-label={more}
              onClick={event => { event.stopPropagation(); menu(row, event.currentTarget); }}><Icon name="more" /></button></td>
          </tr>;
        })}</tbody>
      </table></div>}
    </div></div>
  </div>;
}

export function ReportsSideList({ rows, current, select, t }: {
  rows?: ReportSummary[]; current: string; select: (id: string) => void; t: Translate;
}) {
  if (!rows) return <><div className="sk-list__label">{t("最近保存", "Recently saved")}</div>
    {Array.from({ length: 3 }, (_, index) => <div className="sk-skel-row" key={index}><span className="sk-skel" />
      <span className="sk-skel" style={{ width: "64%" }} /></div>)}</>;
  return <><div className="sk-list__label">{t("最近保存", "Recently saved")}</div>
    {rows.map(row => {
      const saved = clock(new Date(row.created_at)).slice(5, 10);
      const kind = row.state === "unavailable" ? "err" : row.state === "partial" ? "warn" : "";
      return <div className={`sk-row${row.report_id === current ? " is-active" : ""}`} key={row.report_id}>
        <button type="button" className="sk-row__btn" aria-current={row.report_id === current ? "page" : undefined}
          onClick={() => select(row.report_id)}><Icon name="file-text" /><span className="sk-row__title">{row.title}</span></button>
        <span className="sk-row__count">{saved}</span>
        {kind && <span className={"sk-row__status sz-" + kind} data-tip={stateName(row.state, t)}>
          <Icon name={kind === "err" ? "ban" : "triangle"} className="ic-14" /></span>}
      </div>;
    })}
    {!rows.length && <div className="sk-list__empty">{t("还没有保存的报告", "No reports yet")}</div>}
  </>;
}

function Original({ version, report, preview, toggle, t }: {
  version: ReportContent["versions"][number]; report: Report; preview?: Page;
  toggle: () => void; t: Translate;
}) {
  const [busy, setBusy] = useState(false);
  const lost = sourceLost(version.status, t);
  // A saved report never grants source rights: a withdrawn original only answers with why it cannot be read.
  const readable = !lost && report.origin === "available";
  async function open() {
    if (!readable) {
      setBusy(true);
      try {
        await api.reportSource(report.report_id, version.source_id);
        toast(t("当前会话无法读取这份原文件。报告中已保存的明细仍可查看。", "This chat cannot read that original file. Details saved in the report remain available."),
          { icon: "ban" });
      } catch (error) {
        toast(t(`${errorText(error, t)}。报告中已保存的明细仍可查看。`, `${errorText(error, t)}. Details saved in the report remain available.`), { icon: "ban" });
      } finally { setBusy(false); }
      return;
    }
    toggle();
  }
  return <span>
    <button type="button" className="sk-link" disabled={busy} aria-expanded={readable ? Boolean(preview) : undefined} onClick={() => void open()}>
      {readable ? (preview ? t("关闭原表", "Hide original") : t("预览原表", "Preview original")) :
        t(`查看原文件 ${version.name} · v${version.version}`, `View original file ${version.name} · v${version.version}`)}</button>
    {lost && <span className="is-muted"> · {lost}</span>}
  </span>;
}

export function ReportDetail({ id, sessions, projects, revision, t, back, openAnswer, rename, remove }: {
  id: string; sessions: Session[]; projects: Project[]; revision: number; t: Translate; back: () => void;
  openAnswer: (session: string, answer: string) => void; rename: (report: Report) => void; remove: (report: Report) => void;
}) {
  const menu = useMenu();
  const [report, setReport] = useState<Report>();
  const [error, setError] = useState("");
  const [original, setOriginal] = useState<{ source: string; page?: Page }>();
  useEffect(() => {
    let live = true;
    setReport(undefined);
    setError("");
    setOriginal(undefined);
    api.report(id).then(value => { if (live) setReport(value); }).catch(error => { if (live) setError(errorText(error, t)); });
    return () => { live = false; };
  }, [id, revision]);
  async function showOriginal(source: string) {
    if (original?.source === source) { setOriginal(undefined); return; }
    setOriginal({ source });
    try { setOriginal({ source, page: await api.reportSource(id, source) }); }
    catch (error) { setOriginal(undefined); toast(errorText(error, t), { icon: "ban" }); }
  }
  const reportsLabel = t("已存报告", "Reports");
  const images = report ? report.content.product_views.some(product => product.kind === "chart" && product.status === "available") : false;
  const more = (target: HTMLButtonElement, row: Report) => menu.open(target, reportEntries(row, t, {
    rename: () => rename(row), remove: () => remove(row) }, images ? "zip" : "md"));
  return <div id="reports" className="sz-contents">
    <header className="sk-head"><span>{t("数据空间", "Data space")}</span><span className="sk-sep">/</span>
      <button type="button" className="sk-head__link" onClick={back}>{reportsLabel}</button><span className="sk-sep">/</span>
      <span className="sk-head__title">{report?.title ?? ""}</span></header>
    <div className="sk-scroll"><div className="sk-page sk-page--narrow sk-report">
      {error ? <div className="sk-state sk-state--sm">
        <div className="sk-state__icon sz-err"><Icon name="alert" /></div>
        <div className="sk-state__title">{t("报告加载失败", "Could not load this report")}</div>
        <div className="sk-state__desc">{error}</div>
      </div> : !report ? <div className="sk-state sk-state--sm">
        <div className="sk-state__icon"><Icon name="loader" className="sk-spin" /></div>
        <div className="sk-state__title">{t("正在读取报告", "Loading report")}</div>
      </div> : (() => {
        const off = report.state === "unavailable";
        const session = sessions.find(item => item.session_id === report.session_id);
        const project = projects.find(item => item.project_id === session?.project_id);
        const delivered = report.delivery === "full" ? t("原答完整交付", "Original answer fully delivered") : report.delivery === "partial" ?
          t("原答部分交付", "Original answer partially delivered") : t("原答交付状态未知", "Original delivery status unknown");
        return <>
          <div className="sk-report__head"><div>
            <h2 className="sk-report__title">{report.title}</h2>
            <div className="sk-report__meta">
              <span>{t(`保存于 ${clock(new Date(report.created_at))}`, `Saved ${clock(new Date(report.created_at))}`)}</span>
              <span>·</span>
              {report.origin === "available" && session ? <button type="button" className="sk-link"
                onClick={() => openAnswer(report.session_id, report.content.answer_id)}>
                {project ? `${project.name} / ` : ""}{session.title || session.session_id}</button> :
                <span className="is-muted">{report.origin === "answer_deleted" ? t("原答复已删除", "Original answer deleted") :
                  t("来源会话已删除", "Source chat deleted")}</span>}
              {report.content.versions.map(version => <Fragment key={version.source_id}><span>·</span>
                <Original version={version} report={report} t={t}
                  preview={original?.source === version.source_id ? original.page : undefined}
                  toggle={() => void showOriginal(version.source_id)} /></Fragment>)}
              <span>{delivered}</span><StateBadge state={report.state} t={t} />
            </div>
          </div>
            <div className="sk-report__acts">
              <button type="button" className="sk-btn sk-btn--secondary" onClick={() => rename(report)}>{t("重命名", "Rename")}</button>
              <IconButton icon="more" label={t("更多", "More")} action={target => more(target, report)} />
            </div>
          </div>
          <ExportBar report={report} t={t} />
          {original?.page && <div className="sk-block"><DataTable columns={original.page.columns} rows={original.page.rows} /></div>}
          {off ? <div className="sk-state sk-state--sm">
            <div className="sk-state__icon sz-err"><Icon name="ban" /></div>
            <div className="sk-state__title">{t("报告内容当前不可用", "This report is currently unavailable")}</div>
            <div className="sk-state__desc">{t("报告资源缺件：保存的图和表没有读回，正文也不完整。",
              "Report resources are missing: the saved charts and tables could not be read back and the text is incomplete.")}</div>
          </div> : <div className="sk-report__body">
            <ReportBody content={report.content} report={report.report_id} session={report.session_id} t={t} />
          </div>}
        </>;
      })()}
    </div></div>
  </div>;
}

export function RenameReportDialog({ report, close, t, onRenamed }: {
  report: Report; close: () => void; t: Translate; onRenamed: (title: string) => void;
}) {
  const [title, setTitle] = useState(report.title);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function save() {
    if (busy || !title.trim()) return;
    setBusy(true);
    setError("");
    try { await api.renameReport(report.report_id, title); toast(t("已重命名", "Renamed"), { icon: "check-c" }); onRenamed(title.trim()); }
    catch (error) { setError(errorText(error, t)); }
    finally { setBusy(false); }
  }
  const titleLabel = t("标题", "Title");
  return <Modal id="rename-report" title={t("重命名报告", "Rename report")} size="sm" t={t} busy={busy} close={close}>
    <div className="sk-dialog__body">
      <div className="sk-field"><label>{titleLabel}</label>
        <input className="sk-input" aria-label={titleLabel} data-autofocus value={title} disabled={busy}
          onChange={event => setTitle(event.target.value)} onKeyDown={event => {
            if (event.key === "Enter" && !event.nativeEvent.isComposing) { event.preventDefault(); void save(); }
          }} />
        <div className="sk-hint">{t("只改标题。正文、原问题选项、表图和口径固定在保存时。",
          "Title only. Text, the original question, tables, charts and definitions stay as saved.")}</div></div>
      {error && <div className="sk-notice sk-notice--err" role="alert"><Icon name="alert" /><div>{error}</div></div>}
    </div>
    <div className="sk-dialog__foot">
      <button type="button" className="sk-btn sk-btn--ghost" disabled={busy} onClick={close}>{t("取消", "Cancel")}</button>
      <button type="button" className="sk-btn sk-btn--primary" disabled={busy || !title.trim() || title.trim() === report.title}
        onClick={() => void save()}>{t("保存", "Save")}</button>
    </div>
  </Modal>;
}

export function DeleteReportDialog({ report, close, t, onDeleted }: {
  report: Report; close: () => void; t: Translate; onDeleted: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function remove() {
    setBusy(true);
    setError("");
    try { await api.deleteReport(report.report_id); toast(t("已删除报告", "Report deleted"), { icon: "trash" }); onDeleted(); }
    catch (error) { setError(errorText(error, t)); }
    finally { setBusy(false); }
  }
  return <Modal id="delete-report" title={t("删除报告？", "Delete report?")} size="sm" t={t} busy={busy} close={close}>
    <div className="sk-dialog__body">
      <p>{t(`删除后，「${report.title}」的详情、导出和旧链接都会失效。`, `After deletion, the page, exports and old links of “${report.title}” stop working.`)}</p>
      <p className="sk-hint">{t("来源会话、源文件和其他报告不受影响。", "The source chat, source files and other reports are not affected.")}</p>
      {error && <div className="sk-notice sk-notice--err" role="alert"><Icon name="alert" /><div>{error}</div></div>}
    </div>
    <div className="sk-dialog__foot">
      <button type="button" className="sk-btn sk-btn--ghost" data-autofocus disabled={busy} onClick={close}>{t("取消", "Cancel")}</button>
      <button type="button" className="sk-btn sk-btn--danger" disabled={busy} onClick={() => void remove()}>{t("删除", "Delete")}</button>
    </div>
  </Modal>;
}
