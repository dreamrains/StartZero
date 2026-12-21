import { Fragment, useEffect, useRef, useState } from "react";
import { api, saveDownload, errorText, type Answer, type AnswerNoteCode, type AnswerUsage, type Product, type TableDisplay } from "./api";
import { ChartPreview } from "./chart-preview";
import { copyMaterial, CopyViewChanged } from "./answer-copy";
import { answerLayout, selectionFor, sourceLabel } from "./answer-layout";
import { groupSections, Hypotheses, statusLabel } from "./hypothesis";
import { Disclosure, IconButton, Modal, useMenu, type MenuEntry } from "./kit";
import { answerProse, Text } from "./answer-prose";
import { CalculationMethod, ResultPage } from "./answer-body";
import { ModelCard } from "./method-details";
import { SaveReport, saveable } from "./reports";
import type { ResultMeta } from "./result-meta";
import { Icon, type Translate } from "./ui";

// A card's one-line note says what its title does not: scope, target and version. Repeats of the title and the
// execution id stay in the method disclosure, which also carries the full scope.
function cardNote(title: string, ...parts: (string | undefined)[]): string {
  const named = title.split(" · ");
  return parts.flatMap(part => (part || "").split(" · "))
    .filter(part => part && !named.includes(part) && !/^exec_[0-9a-f]+$/.test(part)).join(" · ");
}

// A block that carries nothing but citation markers is the pointer to the results under it.
function pointers(text: string): string[] | undefined {
  return text.replace(/\[\[[^\]\n]+\]\]/g, "").trim() ? undefined :
    [...text.matchAll(/\[\[([^\]\n]+)\]\]/g)].map(match => match[1]);
}

function noticeText(original: string, code: string | undefined, t: Translate) {
  switch (code) {
    case "answer_basis_unavailable": return t("答复正文或审核说明所依据的部分材料当前不可核对，相应内容未提供。",
      "Some material used in this answer or its review can no longer be verified. The affected content has been hidden.");
    case "answer_content_unavailable": return t("（部分内容依赖的数据已撤销读取或不可读，未提供。）",
      "The content relies on data that is no longer accessible and has been hidden.");
    case "result_file_page_unavailable": return t("用于作答的文件页当前不可读，相应内容未提供。",
      "A file page used in this answer is no longer readable. The affected content has been hidden.");
    case "result_legacy_file_unverified": return t("原答复的导出文件缺少可核对的逐项交付记录，未提供下载。",
      "Downloads are unavailable because delivery records for the original files could not be verified.");
    case "result_artifact_corrupt": return t("部分登记结果的原件损坏，相应内容未显示。",
      "Some result files are damaged. The affected results have been hidden.");
    case "result_artifact_missing": return t("部分登记结果的原件缺失，相应内容未显示。",
      "Some result files are missing. The affected results have been hidden.");
    default: return original;
  }
}

function fileUnavailable(t: Translate) {
  return t("所求文件当前不可下载。", "This file is currently unavailable for download.");
}

function AnswerNote({ note, code, citations, t }: {
  note: string; code?: AnswerNoteCode; citations: Answer["citations"]; t: Translate;
}) {
  if (typeof code === "object" && code?.code === "result_file_unavailable") {
    return <p>{code.label} · {fileUnavailable(t)}</p>;
  }
  return <Text text={noticeText(note, typeof code === "string" ? code : undefined, t)} citations={citations} />;
}

function Result({ session, answerId, product, t, selection, cites, citations, record = false }: {
  session: string; answerId: string; product: Product; t: Translate; selection?: TableDisplay; cites?: string[];
  citations: Answer["citations"]; record?: boolean;
}) {
  const [dataOpen, setDataOpen] = useState(false);
  const [chart, setChart] = useState("");
  const [error, setError] = useState("");
  const { ref, meta } = product;
  // A member's internal role ("members", "sizes") trails its title; the card is named by what it holds.
  const member = ref.slice(ref.lastIndexOf(":") + 1);
  const named = meta.title || meta.label || ref;
  const title = named.endsWith(" · " + member) ? named.slice(0, -member.length - 3) : named;
  const chartAvailable = product.kind === "chart" && product.files.some(file => file.format === "html" && file.status === "available");

  useEffect(() => {
    if (!chartAvailable) return;
    let current = true;
    api.file(session, answerId, ref, "html", true).then(response => response.text()).then(html => {
      if (current) setChart(html);
    }).catch(error => { if (current) setError(errorText(error, t)); });
    return () => { current = false; };
  }, [session, answerId, ref, chartAvailable]);

  async function download(format: string, filename?: string) {
    setError("");
    try {
      const response = await api.file(session, answerId, ref, format);
      await saveDownload(response, filename || `${title}.${format}`);
    } catch (error) { setError(errorText(error, t)); }
  }

  if (product.status !== "available") return <div className="sk-block"><div className="sk-revoked" role="status">
    <Icon name="ban" /><span>{product.reason || t("此结果当前不可读", "This result is currently unavailable")}</span></div></div>;
  const pageRef = meta.data_ref;
  const sub = cardNote(title, meta.scope, meta.chart?.unit);
  // Citation markers that a result's own block carried sit on its title; the block's selection marker leads.
  const marks = [...new Set(cites ?? [])].filter(key => key !== selection?.cite && Object.hasOwn(citations, key));
  const superscripts = <>{selection?.cite && <sup className="sk-ref" data-tip={ref}>{selection.cite}</sup>}
    {marks.map(key => <sup key={key} className="sk-ref" data-tip={citations[key]}>{key}</sup>)}</>;
  // An illustration is not a measurement: its card says so by the title, under the chart and with its scope.
  const illustration = chartAvailable ? meta.chart?.illustration : undefined;
  const assumed = illustration === "example" && meta.chart?.origin !== "合成输入";
  const illustrationSub = illustration === "example" ?
    (assumed ? t("按用户假设 · 只说明计算方式", "Stated assumption · shows the calculation only") :
      t("合成数据 · 只说明计算方式", "Synthetic data · shows the calculation only")) :
    t("箭头为待验证路径", "Arrows mark paths still to verify");
  const illustrationFoot = illustration === "mechanism" ?
    t("箭头表示假设的影响方向，不代表已经验证的影响。", "Arrows show the hypothesised direction of effect, not a verified effect.") :
    assumed ? t("假设值按给出的倍数计算，只用于说明计算方式，不能当作实测或预测",
      "Assumed values follow the stated multiplier. They only show the calculation; they are neither measured nor forecast") :
    t("输入为合成数据，只用于说明计算方式，不代表实际业务结果",
      "Synthetic input, used only to show the calculation; not a business result");
  const actions = <>
    {pageRef && <button type="button" className="sk-btn sk-btn--ghost sk-btn--sm" aria-expanded={dataOpen}
      onClick={() => setDataOpen(!dataOpen)}>{t("查看底表", "View data table")}</button>}
    {product.files.map(file => <button key={file.format} type="button" className="sk-btn sk-btn--ghost sk-btn--sm"
      disabled={file.status !== "available"}
      data-tip={file.reason || (file.status === "available" ? t("下载", "Download") : fileUnavailable(t))}
      onClick={() => void download(file.format, file.filename)}>
      <Icon name="download" className="ic-14" />{file.format.toUpperCase()}</button>)}
    <button type="button" className="sk-btn sk-btn--ghost sk-btn--sm" data-tip={t("复现此结果", "Reproduce result")}
      aria-label={t("复现此结果", "Reproduce result")}
      onClick={() => {
        setError("");
        void api.reproduce(session, answerId, ref).then(response => saveDownload(response, "reproduction.zip"))
          .catch(error => setError(errorText(error, t)));
      }}><Icon name="package" className="ic-14" /></button>
  </>;
  if (record) return <div className="sk-record" data-evidence-ref={ref}>
    <div className="sk-record__body">
      <span className="sk-record__title">{title}</span>
      <span className="sk-record__meta">{cardNote(title,
        product.kind === "value" ? [meta.value, meta.unit].filter(Boolean).join(" ") : "",
        product.execution_method, meta.scope)}</span>
      <CalculationMethod product={product} t={t} />
      {error && <span role="alert">{error}</span>}
    </div>
    <span className="sk-record__acts">{actions}</span>
  </div>;
  return <section className="sk-block sk-result sz-result" data-result={ref}>
    {product.kind === "value" ? <div className="sk-value">
      <span className="sk-value__label">{meta.label || title}</span>
      <span className="sk-value__num">{String(meta.value ?? t("未知", "Unknown"))}</span>
      <span className="sk-value__unit">{meta.unit}</span>
      <span className="sk-spacer" />{actions}
      {meta.scope && <span className="sk-value__scope">{meta.scope}</span>}
    </div> : chartAvailable ? <div className="sk-chart">
      <div className="sk-chart__head">
        <span className="sk-chart__title">{title}{superscripts}</span>
        {illustration === "example" && <span className="sk-badge sk-badge--warn">{t("假设数据示例", "Illustrative data")}</span>}
        {(sub || illustration) && <span className="sk-chart__sub">{illustration ? illustrationSub : sub}</span>}
      </div>
      {illustration ? chart && <iframe title={title} className="sz-plot sz-illustration" height={450}
        sandbox="allow-scripts" srcDoc={chart} /> :
        <ChartPreview method={product.execution_method} html={chart} title={title} scope={meta.scope} actions={actions} />}
      {illustration === "mechanism" && <div className="sk-diagram__legend sz-illustration__legend">
        <span><i className="sk-diagram__key sk-diagram__key--observed" />{t("已观察证据", "Observed evidence")}</span>
        <span><i className="sk-diagram__key sk-diagram__key--pending" />{t("待验证环节", "To verify")}</span>
      </div>}
      {illustration && meta.scope && <div className="sk-note sz-illustration__scope"><Icon name="info" />
        <div><b>{t("口径与限制", "Scope and limits")}</b>　{meta.scope}</div></div>}
      {illustration && <div className="sk-chart__foot">
        <Icon name="info" className="ic-13" /><span className="sz-illustration__foot">{illustrationFoot}</span>
        <span className="sk-spacer" />{actions}</div>}
      {dataOpen && pageRef && <ResultPage session={session} reference={pageRef} t={t} method={product.execution_method} />}
    </div> : <>
      <div className="sk-result__head">
        <span className="sk-result__title">{title}{superscripts}</span>
        {sub && <span className="sk-result__note" data-tip={sub}>{sub}</span>}
        {product.kind !== "table" && actions}
      </div>
      {meta.summary_text && <p>{meta.summary_text}</p>}
      {product.kind === "table" && <ResultPage session={session} reference={ref} t={t} selection={selection}
        meta={meta} method={product.execution_method} actions={actions} />}
    </>}
    <CalculationMethod product={product} t={t} />
    {error && <div className="sk-notice sk-notice--err" role="alert"><Icon name="alert" /><div>{error}</div></div>}
  </section>;
}

export function FormalAnswer({ answer, session, time, t, update, branch, refresh, openReports }: {
  answer?: Answer; session: string; time?: string; t: Translate; update: (view: Answer) => void; branch: () => void;
  refresh: () => void; openReports: () => void;
}) {
  const [usage, setUsage] = useState<AnswerUsage | "loading">();
  const [usageOpen, setUsageOpen] = useState(false);
  const [evidenceError, setEvidenceError] = useState("");
  const [copyStatus, setCopyStatus] = useState("");
  const [copying, setCopying] = useState(false);
  const article = useRef<HTMLElement>(null);
  const menu = useMenu();
  // A changed answer may restrict what the usage view may show, so the open dialog is dropped with it.
  useEffect(() => { setUsage(undefined); setUsageOpen(false); }, [session, answer?.answer_id, answer?.redacted, answer?.delivery]);
  const [saving, setSaving] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [removing, setRemoving] = useState(false);
  if (!answer) return null;
  const { answer_id, citations } = answer;
  const review = answer.review.state;
  const { sections, records, trailing } = answerLayout(answer);
  const groups = groupSections(sections);
  const asked = answer.items.length;
  const delivered = answer.items.filter(item => item.state === "delivered").length;
  const delivery = answer.delivery === "full" ?
    (asked ? t(`${asked} 项所求 · 完整交付`, `${asked} requested · fully delivered`) : t("完整交付", "Complete")) :
    answer.delivery === "partial" ?
      (asked ? t(`${asked} 项所求 · 部分交付（已交付 ${delivered}）`, `${asked} requested · partially delivered (${delivered})`) :
        t("部分交付", "Partial delivery")) : "";
  const sources = answer.sources.length > 0 && <p className="sk-source-line">{t("来源：", "Sources: ")}
      {answer.sources.map((source, index) => <Fragment key={source.ref}>
        {index > 0 && "　＋　"}<span>{sourceLabel(source.ref)}{source.status === "deleted" ? t("（源文件已删除）", " (source deleted)") :
          source.status === "revoked" && t("（原件不可读）", " (source unavailable)")}</span></Fragment>)}</p>;
  const drawResult = (product: Product, selection?: TableDisplay, cites?: string[]) =>
    <Result key={product.ref} session={session} answerId={answer_id} product={product} t={t} selection={selection}
      cites={cites} citations={citations} />;
  const paragraphs = answerProse(groups, citations, sources);
  // A model trained in this round is named before its results are read, as in the design's model card.
  const trained = records.find(product => product.status === "available" && product.execution_method === "model.train@1")?.meta as
    ResultMeta | undefined;
  const training = trained?.stats?.training_source as string | undefined;
  const modelCard = trained?.stats && <ModelCard stats={trained.stats} t={t}
    source={answer.sources.some(source => source.ref === training) ? sourceLabel(training!) : training} />;
  const body = groups.map((group, i) => group.kind === "hypotheses" ? <Fragment key={group.records[0].id}>
      {i === 0 && sources}{i === 0 && modelCard}
      <Hypotheses records={group.records} readings={answer.investigations} products={answer.product_views} t={t} />
      {group.products.map(product => drawResult(product))}</Fragment> :
    <section key={group.block.id}>
      {/* A block made only of citation markers hands them to the first card under it instead of standing as a line. */}
      {group.products.length && pointers(group.block.text) ? i === 0 && sources :
        <div className="sz-prose" data-answer-text data-answer-block={group.block.id}>{paragraphs[i]}</div>}
      {i === 0 && modelCard}
      {group.products.map((product, j) => drawResult(product,
        selectionFor(group.block, product, citations), j === 0 ? pointers(group.block.text) : undefined))}</section>);
  const copyAnswer = async () => {
    const container = article.current;
    if (!container || copying) return;
    setCopying(true);
    setCopyStatus("");
    try {
      const material = copyMaterial(session, answer, container, t);
      if (typeof ClipboardItem !== "undefined" && navigator.clipboard?.write) {
        // Start the clipboard operation during activation. It writes only after both formats are ready.
        const write = navigator.clipboard.write([new ClipboardItem({
          "text/html": material.then(({ html }) => new Blob([html], { type: "text/html" })),
          "text/plain": material.then(({ plain }) => new Blob([plain], { type: "text/plain" })),
        })]);
        const [contents, clipboard] = await Promise.allSettled([material, write]);
        if (contents.status === "rejected") throw contents.reason;
        if (clipboard.status === "rejected") throw clipboard.reason;
      } else {
        const { plain } = await material;
        await navigator.clipboard.writeText(plain);
      }
      setCopyStatus(t("已复制", "Copied"));
    } catch (error) {
      if (error instanceof CopyViewChanged) {
        update(error.view);
        setCopyStatus(t("可见答复已更新，请再复制一次", "The visible answer changed. Copy it again."));
      } else {
        setCopyStatus(t("复制失败，请重试", "Could not copy the answer. Try again."));
      }
    } finally {
      setCopying(false);
    }
  };
  const showUsage = () => {
    setEvidenceError("");
    setUsage("loading");
    setUsageOpen(true);
    void api.answerUsage(session, answer_id).then(value => setUsage(value)).catch(error => setEvidenceError(errorText(error, t)));
  };
  const reproduce = () => {
    setEvidenceError("");
    void api.reproduce(session, answer_id).then(response => saveDownload(response, "reproduction.zip"))
      .catch(error => setEvidenceError(errorText(error, t)));
  };
  const copyable = answer.blocks.length > 0 || answer.notes.length > 0 || Boolean(answer.body) || answer.product_views.length > 0;
  // What sits under an answer in the design: copy, branch, then a menu holding the rest. Saving a report is
  // disabled for a round that delivered files only, and the menu says why. Deleting the round's result is not in
  // the design; it closes the menu as the only destructive item.
  const canSave = saveable(answer);
  const moreMenu = (anchor: HTMLElement) => {
    const entries: MenuEntry[] = [{ label: t("实际用量", "Actual usage"), icon: "activity", onSelect: showUsage }];
    if (answer.product_views.length > 0) entries.push({ label: t("下载复现包", "Download reproduction ZIP"), icon: "package", onSelect: reproduce });
    if (copyable) entries.push({ label: t("复制答复", "Copy answer"), icon: "copy", onSelect: () => void copyAnswer() });
    entries.push("separator", { label: t("另存为报告…", "Save as report…"), icon: "file-text", disabled: !canSave,
      onSelect: () => setSaving(true) });
    if (!canSave) entries.push({ label: t("本轮仅交付文件，请从本轮答复下载", "This round delivered files only. Download them from the answer."),
      heading: true });
    entries.push("separator", { label: t("删除本轮结果", "Delete result"), icon: "trash", danger: true, onSelect: () => {
      setEvidenceError(""); setDeleting(true);
    } });
    return menu.open(anchor, entries);
  };
  const reviews = usage && usage !== "loading" ? usage.calls.filter(call => call.purpose === "review").length : 0;
  // Token figures are what the service reported per call; calls without a receipt are counted as unknown.
  const reported = (tokens: { known_sum: number; reported_calls: number; unknown_calls: number }) =>
    t(`${tokens.known_sum} tokens · ${tokens.reported_calls} 次有回执，${tokens.unknown_calls} 次未知`,
      `${tokens.known_sum} tokens · ${tokens.reported_calls} reported, ${tokens.unknown_calls} unknown`);
  const rows: [string, string][] = usage && usage !== "loading" && usage.status !== "restricted" ? [
    [t("实际派发", "Actual dispatches"), t(`${usage.dispatches} 次`, `${usage.dispatches} actual dispatches`)],
    [t("审核", "Reviews"), t(`${reviews} 次`, `${reviews} reviews`)],
    ...(["input", "output", "cached_input", "reasoning"] as const).map((key): [string, string] => [
      key === "input" ? t("输入 token", "Input tokens") : key === "output" ? t("输出 token", "Output tokens") :
        key === "cached_input" ? t("缓存", "Cache") : t("推理明细", "Reasoning detail"),
      usage.tokens[key] ? reported(usage.tokens[key]) : t("未知", "Unknown")]),
  ] : [];
  return <article ref={article} className="sk-answer" data-answer={answer_id} id={answer_id}>
    <div className="sk-answer__meta">
      {review === "passed" && answer.delivery !== "none" && (asked === 0 || delivered > 0) && <span className="sk-badge sk-badge--ok">
        <Icon name="shield" />{t("已核实", "Reviewed")}</span>}
      {["failed", "unavailable", "not_dispatched"].includes(review) && <span className="sk-badge sk-badge--warn">
        <Icon name="alert" />{t("审核未完成", "Review incomplete")}</span>}
      {delivery && <span className={`sk-badge${answer.delivery === "full" ? " sk-badge--outline" : " sk-badge--warn"}`}>
        {delivery}</span>}
      {answer.redacted && <span className="sk-badge sk-badge--warn"><Icon name="ban" />
        {t("部分内容当前不可读", "Some content is unavailable")}</span>}
    </div>
    {answer.investigations?.filter(item => item.stale_refs.length > 0).map(item =>
      <p className="sk-source-line" key={item.key}>{item.id} · {t("部分依据已换版或不可用，按当前来源重读", "Some evidence has changed or is unavailable. Current reading")} · {statusLabel(item.current_status, t)}</p>)}
    {!groups.length && <>{sources}{modelCard}</>}
    {body}
    {!answer.blocks.length && !answer.notes.length && answer.body &&
      <div data-answer-text data-answer-block="">
        <Text text={noticeText(answer.body, answer.body_code, t)} citations={citations} />
      </div>}
    {trailing.map(view => drawResult(view))}
    {answer.notes.map((note, index) => {
      const code = answer.note_codes?.[index];
      return <div className="sk-block" data-answer-text data-answer-note key={index}>
        {code === undefined ? <div className="sk-note"><Icon name="info" /><div><AnswerNote note={note} code={code} citations={citations} t={t} /></div></div> :
          <div className="sk-notice sk-notice--warn"><Icon name="alert" /><div>
            <AnswerNote note={note} code={code} citations={citations} t={t} /></div></div>}
      </div>;
    })}
    {asked > 0 && <div className="sk-block"><div className="sk-delivery">
      <div className="sk-delivery__head"><span className="sz-emphasis">{t("逐项交付情况", "Delivery by item")}</span>
        <span className="sk-hint">{t(`${asked} 项所求中 ${delivered} 项已交付`, `${delivered} of ${asked} requested items delivered`)}</span></div>
      {delivered < asked && <div className="sk-delivery__list">{answer.items.map(item => <div
        className={`sk-ditem sk-ditem--${item.state === "delivered" ? "ok" : "warn"}`} key={item.id}>
        <Icon name={item.state === "delivered" ? "check" : "alert"} />
        <span className="sk-ditem__name">{item.label}</span>
        <span className="sk-ditem__why">{item.state === "delivered" ? t("已交付", "Delivered") : item.missing || item.reason || t("未交付", "Undelivered")}</span>
      </div>)}</div>}
    </div></div>}
    {(answer.sources.length > 0 || Object.keys(citations).length > 0 || answer.product_views.length > 0 || !!answer.investigations?.length) && <>
      <Disclosure evidence label={t("依据与证据", "Sources and evidence")}>
        {answer.investigations?.map(record => <section key={record.key}>
          <strong>{record.id} · {record.claim || record.action}</strong>
          <p className="sk-hint">{record.key} · {t("修订", "Revision")} {record.revision} · {statusLabel(record.current_status, t)}</p>
          <dl className="sk-dl">{record.links.map(link => <Fragment key={link.role + link.ref}>
            <dt>{{support: t("支持", "Support"), against: t("反证", "Counterevidence"), context: t("背景资料", "Context"), tested: t("已检验", "Tested"), refs: t("依据", "Basis")}[link.role]}</dt>
            <dd>{link.method} · {link.ref}{record.stale_refs.includes(link.ref) && t("（已换版或不可用）", " (outdated or unavailable)")}</dd>
          </Fragment>)}</dl>
        </section>)}
        {Object.keys(citations).length > 0 && <dl className="sk-dl">
          {Object.entries(citations).map(([key, ref]) => <Fragment key={key}><dt>{key}</dt><dd>{ref}</dd></Fragment>)}</dl>}
        {answer.sources.map(source => <section key={source.ref} style={{ marginTop: "var(--sp-3)" }}>
          <strong>{sourceLabel(source.ref)}</strong>
          {source.description && <>
            <p className="sk-hint">{t(`说明第 ${source.description_revision} 版`, `Description revision ${source.description_revision}`)}
              {" · "}{source.description.grain}</p>
            <dl className="sk-dl">{Object.entries(source.description.columns).map(([key, value]) =>
              <Fragment key={key}><dt>{key}</dt><dd>{[value.meaning, value.unit].filter(Boolean).join(" · ")}</dd></Fragment>)}</dl>
          </>}
        </section>)}
        {records.length > 0 && <>
          <div className="sk-section-t">{t("执行记录", "Execution records")}</div>
          <div className="sk-records">{records.map(product => <Result key={product.ref} session={session}
            answerId={answer_id} product={product} t={t} citations={citations} record />)}</div>
        </>}
        {evidenceError && !usageOpen && <p role="alert">{evidenceError}</p>}
      </Disclosure>
    </>}
    <div className="sk-actions">
      {copyable && <IconButton icon="copy" label={t("复制答复", "Copy answer")} action={() => void copyAnswer()} />}
      <IconButton icon="branch" label={t("从此处分支", "Branch from here")} action={branch} />
      <IconButton icon="more" label={t("更多", "More")} action={moreMenu} />
      {copyStatus ? <span role="status" className="sk-time">{copyStatus}</span> :
        time && <span className="sk-time">{time}</span>}
    </div>
    {saving && <SaveReport session={session} answer={answer_id} t={t} close={() => setSaving(false)} onSaved={openReports} />}
    {deleting && <Modal id="delete-result" title={t("删除本轮分析结果？", "Delete this result?")} size="sm" t={t}
      busy={removing} close={() => setDeleting(false)}>
      <div className="sk-dialog__body">
        <p>{t("这轮答复、表图和下载将从会话和继承此答复的分支中移除。其他答复和已存报告不受影响。",
          "This answer, its tables, charts and downloads will be removed from this chat and inheriting branches. Other answers and saved reports are unaffected.")}</p>
        {evidenceError && <p role="alert">{evidenceError}</p>}
      </div>
      <div className="sk-dialog__foot">
        <button type="button" className="sk-btn sk-btn--ghost" disabled={removing} data-autofocus onClick={() => setDeleting(false)}>{t("取消", "Cancel")}</button>
        <button type="button" className="sk-btn sk-btn--danger" disabled={removing} onClick={async () => {
          setRemoving(true);
          try { await api.deleteAnswer(session, answer_id); setDeleting(false); refresh(); }
          catch (error) { setEvidenceError(errorText(error, t)); }
          finally { setRemoving(false); }
        }}>{t("确认删除", "Delete")}</button>
      </div>
    </Modal>}
    {usageOpen && <Modal id="usage-dialog" title={t("实际用量", "Actual usage")} size="sm" t={t}
      close={() => { setUsageOpen(false); setEvidenceError(""); }}>
      <div className="sk-dialog__body">
        {!usage || usage === "loading" ? <p className="sk-hint" role="status">{t("正在读取", "Loading")}</p> :
          usage.status === "restricted" ? <div className="sk-notice sk-notice--warn" role="status"><Icon name="ban" /><div>
            {t("本轮完整用量当前不可读", "Full request usage is unavailable")}</div></div> :
          <table className="sk-table sk-table--compact">
            <thead><tr><th>{t("项目", "Item")}</th><th className="num">{t("值", "Value")}</th></tr></thead>
            <tbody>{rows.map(([name, value]) => <tr key={name}><td>{name}</td><td className="num">{value}</td></tr>)}</tbody>
          </table>}
        {usage && usage !== "loading" && usage.status !== "restricted" && <p className="sk-hint" style={{ marginTop: 12 }}>
          {t("已知小计与未知项分别显示；数字取自服务回执，回执未回报的保持未知。",
            "Known subtotals and unknown items are shown separately. Figures come from the service's receipts; calls without a receipt stay unknown.")}</p>}
        {evidenceError && <div className="sk-notice sk-notice--err" role="alert"><Icon name="alert" /><div>{evidenceError}</div></div>}
      </div>
    </Modal>}
  </article>;
}
