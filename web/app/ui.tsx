import { useEffect, useRef } from "react";
import type { ReactNode } from "react";

export type Translate = (zh: string, en: string) => string;

export function Icon({ name, className = "" }: { name: string; className?: string }) {
  return <svg viewBox="0 0 24 24" className={`ic ${className}`} aria-hidden="true">
    <use href={`/icons.svg#i-${name}`} />
  </svg>;
}

export function IconButton({ icon, label, action, className = "sk-iconbtn", active = false }: {
  icon: string; label: string; action: () => void; className?: string; active?: boolean;
}) {
  return <button type="button" className={className} title={label} aria-label={label}
    aria-current={active ? "page" : undefined} onClick={action}><Icon name={icon} /></button>;
}

export function Modal({ title, close, children, t, id }: {
  title: string; close: () => void; children: ReactNode; t: Translate; id: string;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const element = dialog.current;
    if (!element) return;
    const trigger = document.activeElement;
    element.showModal();
    return () => {
      element.close();
      if (trigger instanceof HTMLElement && trigger.isConnected) trigger.focus();
    };
  }, []);
  return <dialog id={id} className="sk-dialog sk-dialog--settings" ref={dialog} aria-labelledby={`${id}-title`}
    onCancel={event => { event.preventDefault(); close(); }}>
    <header className="sk-dialog__head">
      <h2 id={`${id}-title`}>{title}</h2><span className="sk-spacer" />
      <button className="sk-btn sk-btn--ghost" type="button" onClick={close}>{t("关闭", "Close")}</button>
    </header>
    <div className="sk-dialog__body">{children}</div>
  </dialog>;
}

export function scalar(value: unknown) {
  if (value === null || value === undefined) return "";
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

export function DataTable({ columns, rows }: { columns: string[]; rows: unknown[][] }) {
  return <div className="sk-table-wrap sz-table-scroll"><table className="sk-table sk-table--answer">
    <thead><tr>{columns.map((column, index) => <th key={index} scope="col">{column}</th>)}</tr></thead>
    <tbody>{rows.map((row, index) => <tr key={index}>{row.map((cell, index) =>
      <td key={index}>{scalar(cell)}</td>)}</tr>)}</tbody>
  </table></div>;
}
