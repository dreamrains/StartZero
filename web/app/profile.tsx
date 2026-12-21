"use client";

import { useEffect, useState } from "react";
import { api, errorText, type Source, type SourceDetail } from "./api";
import { Icon } from "./kit";
import { scalar, type Translate } from "./ui";

const SAMPLE_ROWS = 6;
const numeric = (dtype: string) => /^(u?int|float|double|decimal)/.test(dtype);
/** Chinese separates items of one line with a fullwidth semicolon; English with an ordinary one. */
const joined = (parts: string[], t: Translate) => parts.filter(Boolean).join(t("；", "; "));

/** The name of a parsed type in the card; one the product does not classify keeps its system name. */
export function typeLabel(dtype: string, t: Translate) {
  if (numeric(dtype)) return t("数值", "Numeric");
  if (/^(object|string|str|category|unicode)/.test(dtype)) return t("文本", "Text");
  if (/^(datetime|period|timedelta)/.test(dtype)) return t("日期时间", "Date and time");
  if (/^bool/.test(dtype)) return t("布尔", "Boolean");
  return dtype;
}

const shape = (source: Source, t: Translate) =>
  t(`${source.row_count} 行 × ${source.columns.length} 列`, `${source.row_count} rows × ${source.columns.length} columns`);

/** The card at the start of the thread that says what a file holds. Its sample and fields are read when opened. */
export function SourceProfile({ session, source, revision, t }: {
  session: string; source: Source; revision: number; t: Translate;
}) {
  const [open, setOpen] = useState(false);
  // `revision` counts the chat's reloads: a description saved in the sources panel is read back here too.
  const [detail, setDetail] = useState<{ key: string; value?: SourceDetail; error?: string }>();
  const overview = source.overview!;
  const blanks = overview.blanks;
  const issues = [
    ...blanks.slice(0, 2).map(({ column, count }) => count === 1 ?
      t(`${column} 有 1 处空白`, `${column} has 1 blank`) : t(`${column} 有 ${count} 处空白`, `${column} has ${count} blanks`)),
    ...(blanks.length > 2 ? [t(`另有 ${blanks.length - 2} 列有空白`, `Blanks in ${blanks.length - 2} more columns`)] : []),
    ...(overview.check_layout ? [t("有版式线索，详见来源详情", "Check layout in the source details")] : []),
    ...(overview.missing_formula_caches ? [t("有公式缺少缓存值", "Some formulas have no cached value")] : []),
  ];
  const key = `${session}|${source.ref}|${revision}`;
  useEffect(() => {
    if (!open) return;
    let current = true;
    api.source(session, source.ref, SAMPLE_ROWS).then(
      value => { if (current) setDetail({ key, value }); },
      error => { if (current) setDetail({ key, error: errorText(error, t) }); });
    return () => { current = false; };
    // `t` only words an error; it is a new function on every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, session, source.ref, key]);
  const value = detail?.key === key ? detail.value : undefined;
  const error = detail?.key === key ? detail.error : undefined;
  const types = new Map((value?.dtypes ?? []).map(column => [column.name, column]));
  const description = value?.description;
  return <div className="sk-block"><div className="sk-profile">
    <Icon name="table" />
    <div className="sk-profile__body">
      <div className="sk-profile__title"><b>{source.filename}</b>
        {source.worksheet && <span>· {source.worksheet}</span>}
        <span>{shape(source, t)}</span></div>
      <div className={`sk-profile__issue${issues.length ? "" : " is-ok"}`}>
        {issues.length ? joined(issues, t) : t("没有发现需要处理的问题", "No issues found")}</div>
      {open && <div className="sk-profile__detail">
        {error ? <div className="sk-notice sk-notice--err" role="alert"><Icon name="alert" /><div>{error}</div></div> :
          !value ? <div className="sk-skel-row"><span className="sk-skel" /><span className="sk-skel" style={{ width: "40%" }} /></div> : <>
          <div className="sk-section-t">{t(`样本 · 实际预览 ${value.rows.length} 行`, `Sample · ${value.rows.length} rows shown`)}</div>
          <div className="sk-table-wrap sz-table-scroll"><table className="sk-table sk-table--compact">
            <thead><tr>{value.columns.map((column, index) => <th scope="col" key={index}
              className={numeric(types.get(column)?.dtype ?? "") ? "num" : undefined}>{column}</th>)}</tr></thead>
            <tbody>{value.rows.map((row, r) => <tr key={r}>{row.map((cell, c) => <td key={c}
              className={numeric(types.get(value.columns[c])?.dtype ?? "") ? "num" : undefined}>{scalar(cell)}</td>)}</tr>)}</tbody>
          </table></div>
          <div className="sk-section-t">{t("字段", "Fields")}</div>
          {description && <div className="sk-hint sz-profile__grain">{[
            description.grain, t(`来源说明 · 修订 ${description.revision}`, `Source description · revision ${description.revision}`),
          ].filter(Boolean).join(" · ")}</div>}
          <div className="sk-table-wrap sz-table-scroll"><table className="sk-table sk-table--compact">
            <thead><tr><th scope="col">{t("列名", "Column")}</th><th scope="col">{t("解析类型", "Parsed type")}</th>
              <th scope="col" className="num">{t("非空", "Non-empty")}</th><th scope="col">{t("说明与出处", "Meaning and source")}</th></tr></thead>
            <tbody>{value.columns.map(column => {
              const type = types.get(column);
              const note = description?.columns[column];
              const meaning = joined([note?.meaning ?? "", note?.unit ? t(`单位：${note.unit}`, `Unit: ${note.unit}`) : ""], t);
              return <tr key={column}><td>{column}</td><td>{type ? typeLabel(type.dtype, t) : "—"}</td>
                <td className="num">{type?.non_null ?? "—"}</td>
                <td className={meaning ? undefined : "is-muted"}>{meaning || "—"}</td></tr>;
            })}</tbody>
          </table></div>
          <div className="sk-hint sz-profile__scope">{t(`非空数按整表统计；${value.rows.length < value.row_count ?
            `样本只显示前 ${value.rows.length} 行` : "样本即整表"}`,
            `Non-empty counts cover the whole table; ${value.rows.length < value.row_count ?
              `the sample shows the first ${value.rows.length} rows` : "the sample is the whole table"}`)}</div>
        </>}
      </div>}
    </div>
    <div className="sk-profile__acts">
      <button type="button" className="sk-btn sk-btn--ghost sk-btn--sm" aria-expanded={open}
        onClick={() => setOpen(!open)}>{open ? t("收起", "Hide") : t("展开样本和字段", "Show sample and fields")}</button>
    </div>
  </div></div>;
}

/** The note left in the thread where a file was replaced: what the new version is, and what changed in its shape. */
export function SwapNote({ previous, source, t }: { previous: Source; source: Source; t: Translate }) {
  const added = source.columns.filter(column => !previous.columns.includes(column));
  const lost = previous.columns.filter(column => !source.columns.includes(column));
  // Only the shape can be compared here; whether the values changed is not something the product knows.
  const diff = joined([
    previous.row_count !== source.row_count ?
      t(`${previous.row_count} 行变为 ${source.row_count} 行`, `${previous.row_count} rows became ${source.row_count} rows`) : "",
    added.length ? t(`新增列 ${added.join("、")}`, `Added columns ${added.join(", ")}`) : "",
    lost.length ? t(`缺少列 ${lost.join("、")}`, `Missing columns ${lost.join(", ")}`) : "",
  ], t) || t("行数与列名未变", "Row count and column names are unchanged");
  return <div className={`sk-swap${lost.length ? " sk-swap--warn" : ""}`} role="status"><Icon name="refresh" /><div>
    <b>{t("已切换到新文件", "Switched to the new file")}</b>　{source.filename}{source.worksheet ? ` · ${source.worksheet}` : ""} · {shape(source, t)}
    <div className="sk-swap__diff">{diff}</div>
  </div></div>;
}
