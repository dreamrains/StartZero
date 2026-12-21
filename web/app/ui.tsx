import { Icon, IconButton, type Translate } from "./kit";

export { Icon, IconButton };
export type { Translate };

export function scalar(value: unknown) {
  if (value === null || value === undefined) return "";
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

// A column that names things (ids, codes, row numbers, years) is a label, not an amount: never group its digits.
const LABEL_COLUMN = /(^|[^a-z])(id|ids|no|num|code|year|idx|index|row|rows|seq)(?![a-z])|编号|序号|行号|年份|标识|编码|邮编|电话|手机/i;
const STAMP = /^(\d{4}-\d{2}-\d{2})T(?:00:00(?::00(?:\.0+)?)?|(\d{2}:\d{2})(?::00)?)$/;

function significant(value: number) {
  return String(Math.abs(value)).split("e")[0].replace(/^0+/, "").replace(".", "").replace(/^0+/, "").length;
}

// Keep identifiers exact. Integers get thousand separators; a decimal keeps its own digits. A decimal that needs
// 15 or more significant digits to round-trip carries binary noise: show it to 10 significant digits. A timestamp
// at midnight is shown as its date; downloads and exports always carry the stored values.
function displayNumber(value: number, label = false) {
  if (!Number.isFinite(value)) return String(value);
  if (Number.isInteger(value)) return label ? String(value) : String(value).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  const short = Number(value.toPrecision(12));
  let number = Math.abs(short - value) <= Math.abs(value) * Number.EPSILON ? short : value;
  if (significant(value) >= 15) number = Number(value.toPrecision(10));
  return number.toLocaleString("en-US", { maximumSignificantDigits: 21 });
}

function displayText(value: string) {
  const stamp = STAMP.exec(value);
  return stamp ? stamp[1] + (stamp[2] ? " " + stamp[2] : "") : value;
}

export function DataTable({ columns, rows, className = "", format = false, compact = false, alignNumbers = format, unknown, label }: {
  columns: string[]; rows: unknown[][]; className?: string; format?: boolean; compact?: boolean; alignNumbers?: boolean; unknown?: string; label?: string;
}) {
  const numeric = columns.map((_, i) => alignNumbers && rows.some(row => typeof row[i] === "number"));
  const naming = columns.map(name => LABEL_COLUMN.test(name.replace(/（[^（）]*）$/, "")));
  const show = (cell: unknown, index: number) => {
    if (unknown && cell == null) return unknown;
    if (!format) return scalar(cell);
    return typeof cell === "number" ? displayNumber(cell, naming[index]) :
      typeof cell === "string" ? displayText(cell) : scalar(cell);
  };
  return <div className={`sk-table-wrap sz-table-scroll${className ? ` ${className}` : ""}`}>
    <table aria-label={label} className={compact ? "sk-table sk-table--compact" : "sk-table sk-table--answer"}>
      <thead><tr>{columns.map((column, index) => <th key={index} scope="col"
        className={numeric[index] ? "num" : undefined}>{column}</th>)}</tr></thead>
      <tbody>{rows.map((row, index) => <tr key={index}>{row.map((cell, index) =>
        <td key={index} className={(numeric[index] ? "num " : "") + (unknown && cell == null ? "is-unknown" : "")}>
          {show(cell, index)}</td>)}</tr>)}</tbody>
    </table>
  </div>;
}
