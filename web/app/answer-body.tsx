import { useEffect, useRef, useState, type ReactNode } from "react";
import { api, errorText, type Page, type Product, type TableDisplay } from "./api";
import { DataTable, type Translate } from "./ui";
import { analysisTable, type ResultMeta } from "./result-meta";
import { MethodDetails } from "./method-details";
import { Disclosure, Icon } from "./kit";

// Only the two correlation tables are square matrices. Other "role" values
// (predictions, contributions, scenarios, etc.) identify ordinary result tables.
function Matrix({ data, coefficients, t, title, busy }: {
  data: Page; coefficients: boolean; t: Translate; title: string; busy: boolean;
}) {
  return <div className={"sk-table-wrap sk-matrix-wrap sz-matrix" + (data.row_count > 10 ? " is-wide" : "")}
    tabIndex={0} role="region" aria-label={title}>
    <table className="sk-table sk-table--answer sk-matrix" aria-label={title} aria-busy={busy}>
      <thead><tr>{data.columns.map((name, i) => <th key={i} scope="col">{name}</th>)}</tr></thead>
      <tbody>{data.rows.map((row, i) => <tr key={i}>
        <th scope="row">{String(row[0])}</th>
        {row.slice(1).map((value, j) => {
          const style = value == null ? "is-unknown" : coefficients ?
            i === j ? "is-diag" : Math.abs(Number(value)) >= .7 ? "is-strong" : undefined :
            value === 0 ? "is-zero" : undefined;
          const label = value == null ? t("未知", "Unknown") :
            coefficients && typeof value === "number" ?
              value !== 0 && Math.abs(value) < .005 ? value.toPrecision(2) : value.toFixed(2) : String(value);
          return <td key={j} className={style}>{label}</td>;
        })}
      </tr>)}
      {Array.from({length: data.row_count - data.rows.length}, (_, i) =>
        <tr key={"pending" + i} aria-hidden="true">{data.columns.map((_, j) =>
          <td key={j}><div className="sk-skel sz-loading-cell" /></td>)}</tr>)}</tbody>
    </table>
  </div>;
}

export function ResultPage({ session, report, reference, t, selection, actions, meta, method }: {
  session: string; report?: string; reference: string; t: Translate; selection?: TableDisplay;
  actions?: ReactNode; meta?: ResultMeta; method?: string;
}) {
  const [offset, setOffset] = useState(0);
  const [all, setAll] = useState(false);
  const [data, setData] = useState<Page>();
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  const panel = useRef<HTMLDivElement>(null);
  const role = meta?.role;
  const matrix = role === "coefficients" || role === "sample_sizes";
  const units = meta?.column_units;
  const title = meta?.title || meta?.label || reference;
  useEffect(() => {
    let current = true;
    setError("");
    setData(undefined);
    async function read() {
      let start = offset;
      let rows: Page["rows"] = [];
      while (current) {
        const page = await (report ? api.reportTable(report, reference, start) : api.result(session, reference, start));
        if (!current) return;
        if (!matrix) { setData(page); return; }
        rows = rows.concat(page.rows);
        setData({ ...page, rows });
        if (page.next_offset == null) return;
        start = page.next_offset;
      }
    }
    read().catch(error => { if (current) setError(errorText(error, t)); });
    return () => { current = false; };
  }, [session, report, reference, offset, matrix, retry]);
  const busy = !error && (!data || (matrix && data.next_offset != null));
  const count = data?.row_count ?? meta?.row_count;
  const read = data?.rows.length ?? 0;
  const state = error ? <div className="sk-notice sk-notice--err" role="alert"><Icon name="alert" />
    <div>{title} · {error} {matrix && count != null && t(`已读 ${read} 行，尚缺 ${count - read} 行。`,
      `${read} rows loaded, ${count - read} remaining.`)}</div>
    <div className="sk-notice__acts"><button type="button" className="sk-btn sk-btn--secondary sk-btn--sm"
      onClick={() => { panel.current?.focus({preventScroll: true}); setRetry(retry + 1); }}>{t("重试", "Retry")}</button></div>
  </div> : busy && <div className="sk-matrix__load" role="status">
    <Icon name="loader" className="sk-spin" />{t("正在读取数据", "Loading data")}
    {matrix && count != null && t(` · 已读 ${read}/${count} 行`, ` · ${read}/${count} rows loaded`)}</div>;
  if (matrix) {
    const grid = data ?? (count && meta?.columns ? {columns: meta.columns, rows: [], row_count: count} : undefined);
    return <div ref={panel} tabIndex={-1}>
      {grid && <Matrix data={grid} title={title} busy={busy} coefficients={role === "coefficients"} t={t} />}
      {state}
      <div className="sk-matrix__foot">{count != null && <span>{t(`共 ${count} 个指标`, `${count} metrics`)}</span>}
        <span className="sk-spacer" />{actions}</div>
    </div>;
  }
  const columns = selection && !all ? selection.columns : data?.columns ?? [];
  const indexes = columns.map(column => data?.columns.indexOf(column) ?? -1);
  const rows = data?.rows.slice(0, all ? undefined : 10).map(row => indexes.map(index => row[index]));
  // The button names what is hidden: rows beyond the first ten, columns left out of the selection, or both.
  const hiddenColumns = selection && !all && data ? data.columns.length - selection.columns.length : 0;
  const showAll = [data && data.row_count > 10 ? t(`${data.row_count} 行`, `${data.row_count} rows`) : "",
    hiddenColumns > 0 ? t(`${hiddenColumns} 列`, `${hiddenColumns} columns`) : ""].filter(Boolean).join(" ");
  return <div ref={panel} tabIndex={-1}>
    {state}
    {data && <DataTable format label={title} unknown={analysisTable(meta, method) ? t("未知", "Unknown") : undefined}
      columns={columns.map(name => selection?.labels?.[selection.columns.indexOf(name)] ??
        (units?.[name] ? `${name}（${units[name]}）` : name))} rows={rows ?? []} />}
    <div className="sk-table__foot">
      {data && <span>{t(`共 ${data.row_count} 行`, data.row_count === 1 ? "1 row" : `${data.row_count} rows`)}</span>}<span className="sk-spacer" />
      {data && (data.row_count > 10 || hiddenColumns > 0) &&
        <button type="button" className="sk-btn sk-btn--ghost sk-btn--sm" aria-expanded={all}
          onClick={() => { setAll(!all); setOffset(0); }}>{all ? t("收起数据", "Hide data") : t(`查看全部 ${showAll}`, `Show all ${showAll}`)}</button>}
      {all && data && (offset > 0 || data.next_offset != null) && <>
        <button type="button" className="sk-btn sk-btn--sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - 50))}>
          {t("上一页", "Previous")}</button>
        <button type="button" className="sk-btn sk-btn--sm" disabled={data.next_offset == null}
          onClick={() => setOffset(data.next_offset!)}>{t("下一页", "Next")}</button>
      </>}
      {actions}
    </div>
  </div>;
}

export function CalculationMethod({ product, t }: { product: Product; t: Translate }) {
  const { metric_basis: basis, conversion, calculations } = product.meta;
  const explained = new Set(calculations?.filter(calc => calc.formula).map(calc => calc.label));
  if (!basis?.measures?.length && !conversion && !calculations?.length && !product.execution_method) return null;
  return <Disclosure label={t("计算与方法说明", "Calculation and method")}>
    <div className="sk-method">
      {product.meta.scope && <><div className="sk-section-t">{t("范围与口径", "Scope")}</div>
        <p>{product.meta.scope}</p></>}
      {(!!basis?.measures?.length || !!calculations?.length) && <div className="sk-table-wrap">
        <table className="sk-table sk-table--compact">
          <thead><tr><th>{t("指标", "Metric")}</th><th>{t("算式", "Formula")}</th>
            <th>{t("单位", "Unit")}</th><th>{t("有效样本", "Valid rows")}</th></tr></thead>
          <tbody>
            {basis?.measures?.map(spec => {
              if ((basis.grain === "input_row" || (spec.left && spec.right)) && explained.has(spec.name)) return null;
              const operands = [spec.column, spec.denominator, spec.other, spec.value, spec.left, spec.right].filter(value => value !== undefined);
              const dividing = spec.divisor !== undefined ? ` / ${spec.divisor}` : "";
              const counts = basis.calculations?.[spec.name];
              const separate = counts?.numerator_valid !== undefined;
              const pairedTop = counts?.paired_numerator_sum ?? counts?.numerator_sum;
              const pairedBase = counts?.paired_denominator_sum ?? counts?.denominator_sum;
              const units = operands.flatMap(column => typeof column === "string" && basis.input_units?.[column]
                ? [`${column} (${basis.input_units[column]})`] : []);
              return <tr key={spec.name}><td>{spec.name}</td>
                <td>{spec.op}({operands.join(", ")}){dividing}</td>
                <td>{units.join(", ") || "—"}</td><td>
                {counts && <p>{separate ? <>
                  {t(`两列分别合计，分子有效 ${counts.numerator_valid} 行，分母有效 ${counts.denominator_valid} 行`,
                     `Separate sums, ${counts.numerator_valid} valid numerator rows, ${counts.denominator_valid} valid denominator rows`)}
                  {counts.value == null ? t("，比率未知", ", ratio unknown")
                    : ` · ${counts.numerator_sum} ÷ ${counts.denominator_sum} = ${counts.value}`}
                </> : t(`有效 ${counts.valid}/${basis.input_rows} 行，空值 ${counts.missing}，排除 ${counts.excluded}`,
                  `${counts.valid}/${basis.input_rows} valid rows, ${counts.missing} missing, ${counts.excluded} excluded`)}
                  {counts.value_scope === "known_subtotal" && t("。仅为已知小计。", ". Known subtotal.")}
                  {counts.known_ratio != null && counts.valid < (basis.input_rows ?? 0) && t(
                    `。共同有效部分 ${pairedTop} ÷ ${pairedBase} = ${counts.known_ratio}`,
                    `. Paired values: ${pairedTop} ÷ ${pairedBase} = ${counts.known_ratio}`)}
                </p>}
              </td></tr>;
            })}
            {calculations?.map((calc, i) => <tr key={i}>
              <td>{calc.label}</td><td>{calc.formula}</td><td>{calc.unit || "—"}</td><td>
              {calc.coverage && <span>{t(`有效 ${calc.coverage.join("/")} 行`, `${calc.coverage.join("/")} valid rows`)}</span>}
              {calc.periods?.map(period => <p key={period.start + period.end}>
                {period.start} – {period.end} · {t(`分子有效 ${period.valid}/${period.rows} 行`, `Numerator ${period.valid}/${period.rows} valid rows`)}
                {period.denominator_valid !== null && t(` · 分母有效 ${period.denominator_valid}/${period.rows} 行`,
                  ` · Denominator ${period.denominator_valid}/${period.rows} valid rows`)}
              </p>)}
            </td></tr>)}
          </tbody>
        </table>
      </div>}
      {conversion && <div className="sk-hint">
        <p>{t(`转换前 ${conversion.input_rows} 行，转换后 ${product.meta.row_count} 行`,
          `${conversion.input_rows} rows before conversion, ${product.meta.row_count} rows after`)}</p>
        {conversion.columns.map(column => <p key={column.column}>{column.column} → {column.target_type} · {t(
          `成功 ${column.converted}，原空白 ${column.original_missing}，失败 ${column.failed}，新增空值 ${column.new_missing}`,
          `${column.converted} converted, ${column.original_missing} originally blank, ${column.failed} failed, ${column.new_missing} newly blank`)}</p>)}
      </div>}
      <MethodDetails meta={product.meta} method={product.execution_method} t={t} />
      {product.execution_method && <p>{t("方法", "Method")} · {product.execution_method}</p>}
      <Disclosure label={t("复核依据", "Verification basis")}>
        <dl className="sk-dl">
          <dt>{t("实际输入", "Actual input")}</dt><dd>{product.execution_inputs?.join(" · ") || conversion?.input || basis?.source}</dd>
          <dt>{t("执行编号", "Execution ID")}</dt><dd className="sk-mono">{product.execution_id}</dd>
          <dt>{t("登记结果", "Registered result")}</dt><dd className="sk-mono">{product.ref}</dd>
        </dl>
      </Disclosure>
    </div>
  </Disclosure>;
}
