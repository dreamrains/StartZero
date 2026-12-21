"use client";

import { createContext, useCallback, useContext, useId, useEffect, useLayoutEffect, useMemo, useRef, useState,
  type KeyboardEvent as ReactKeyboardEvent, type MouseEvent as ReactMouseEvent, type ReactNode, type RefObject } from "react";

export type Translate = (zh: string, en: string) => string;
type Align = "start" | "end";

export function Disclosure({ label, children, evidence = false }: {
  label: ReactNode; children: ReactNode; evidence?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const panel = useId();
  const trigger = evidence ? "sk-evidence-trigger" : "sk-disclose";
  return <>
    <button type="button" className={trigger + (open ? " is-open" : "")} aria-expanded={open}
      aria-controls={panel} onClick={() => setOpen(!open)}><Icon name="chev-r" />{label}</button>
    <div id={panel} className={evidence ? "sk-evidence" : "sk-disclose__panel"}>{children}</div>
  </>;
}

export function Icon({ name, className = "" }: { name: string; className?: string }) {
  return <svg viewBox="0 0 24 24" className={`ic ${className}`} aria-hidden="true" focusable="false">
    <use href={`/icons.svg#i-${name}`} /></svg>;
}

// The hover hint goes through data-tip and is drawn by the overlay, so no native title is set.
// `small` draws the icon at 14 px, the size list rows use for their buttons.
export function IconButton({ icon, label, action, className = "sk-iconbtn", active = false, tip, expanded, small = false }: {
  icon: string; label: string; action: (button: HTMLButtonElement) => void; className?: string; active?: boolean;
  tip?: string; expanded?: boolean; small?: boolean;
}) {
  return <button type="button" className={className} data-tip={tip ?? label} aria-label={label}
    aria-expanded={expanded} aria-current={active ? "page" : undefined} onClick={event => action(event.currentTarget)}>
    <Icon name={icon} className={small ? "ic-14" : ""} /></button>;
}

function clamp(value: number, low: number, high: number) {
  return Math.max(low, Math.min(value, high));
}

// Puts a floating layer under its anchor, flipping above when there is no room below.
export function placeFloat(node: HTMLElement, anchor: HTMLElement, align: Align, gap = 4) {
  const rect = anchor.getBoundingClientRect();
  const width = node.offsetWidth, height = node.offsetHeight;
  node.style.left = `${clamp(align === "start" ? rect.left : rect.right - width, 8, window.innerWidth - width - 8)}px`;
  let top = rect.bottom + gap;
  if (top + height > window.innerHeight - 8 && rect.top - height - gap > 8) top = rect.top - height - gap;
  node.style.top = `${Math.max(8, top)}px`;
}

// A scroll the app makes on its own, such as the thread settling when a chat opens, is nothing the user did: for a
// moment after it a scroll does not close what is open. The event reaches the document a frame or so later.
let settledAt = -Infinity;
export function scrollByApp(scroll: () => void) { scroll(); settledAt = performance.now(); }

function watchDismiss(node: RefObject<HTMLElement | null>, anchor: HTMLElement | null, dismiss: () => void) {
  const outside = (event: PointerEvent) => {
    const target = event.target;
    if (!(target instanceof Node)) return;
    if (node.current?.contains(target) || anchor?.contains(target)) return;
    dismiss();
  };
  // Scrolling inside the layer itself is not a dismissal, and neither is a scroll the app made itself.
  const scroll = (event: Event) => {
    if (event.target instanceof Node && node.current?.contains(event.target)) return;
    if (performance.now() - settledAt < 250) return;
    dismiss();
  };
  document.addEventListener("pointerdown", outside, true);
  document.addEventListener("scroll", scroll, true);
  window.addEventListener("resize", dismiss);
  return () => {
    document.removeEventListener("pointerdown", outside, true);
    document.removeEventListener("scroll", scroll, true);
    window.removeEventListener("resize", dismiss);
  };
}

export function Float({ anchor, align = "end", className, role, label, dismiss, nodeRef, onClick, children }: {
  anchor: HTMLElement; align?: Align; className: string; role?: string; label?: string; dismiss: () => void;
  // Exposes the layer to callers that move focus into it, such as the menu.
  nodeRef?: RefObject<HTMLDivElement | null>;
  // Runs for every click inside the layer, after the click's own handler.
  onClick?: (event: ReactMouseEvent<HTMLDivElement>) => void; children: ReactNode;
}) {
  const own = useRef<HTMLDivElement>(null);
  const node = nodeRef ?? own;
  useLayoutEffect(() => {
    if (!node.current) return;
    if (!anchor.isConnected) { dismiss(); return; }
    placeFloat(node.current, anchor, align);
  });
  useEffect(() => watchDismiss(node, anchor, dismiss), [anchor, dismiss]);
  return <div ref={node} className={className} role={role} aria-label={label} tabIndex={-1} onClick={onClick}>{children}</div>;
}

/* ---------- hover hints ---------- */

// The anchor of the open menu gets no hint: the menu itself is what the pointer is on.
let menuAnchor: HTMLElement | null = null;
let menuMark: { anchor: HTMLElement; expanded: string | null; popup: boolean } | null = null;
const tipClears = new Set<() => void>();
export function hideTips() { tipClears.forEach(run => run()); }

function Tooltips() {
  const [tip, setTip] = useState<{ text: string; anchor: HTMLElement } | null>(null);
  const node = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (!tip || !node.current) return;
    placeFloat(node.current, tip.anchor, "start", 8);
    // Centered above the anchor rather than aligned to one of its edges.
    const rect = tip.anchor.getBoundingClientRect();
    node.current.style.left = `${clamp(rect.left + rect.width / 2 - node.current.offsetWidth / 2, 8,
      window.innerWidth - node.current.offsetWidth - 8)}px`;
  }, [tip]);
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    let armed: HTMLElement | null = null;
    let shown = false;
    const clear = () => { clearTimeout(timer); armed = null; };
    const hide = () => { clear(); shown = false; setTip(null); };
    const show = (anchor: HTMLElement) => { clear(); shown = true; setTip({ text: anchor.dataset.tip || "", anchor }); };
    // Escape dismisses the hint without reaching whatever else would react to it, such as an open dialog.
    // An open select panel keeps its own Escape, as in the design.
    const keyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || !shown) return;
      if (event.target instanceof Element && event.target.closest(".sk-select.is-open")) return;
      event.preventDefault(); event.stopPropagation(); hide();
    };
    const target = (event: Event) => event.target instanceof Element ? event.target.closest<HTMLElement>("[data-tip]") : null;
    const over = (event: MouseEvent) => {
      const anchor = target(event);
      if (!anchor || anchor === armed || anchor === menuAnchor) return;
      clear();
      armed = anchor;
      timer = setTimeout(() => { if (armed === anchor && anchor.isConnected) show(anchor); }, 350);
    };
    const out = (event: MouseEvent) => {
      const anchor = target(event);
      if (anchor && !(event.relatedTarget instanceof Node && anchor.contains(event.relatedTarget))) hide();
    };
    const focusIn = (event: FocusEvent) => {
      const anchor = target(event);
      if (anchor && anchor.matches(":focus-visible")) show(anchor);
    };
    document.addEventListener("mouseover", over);
    document.addEventListener("mouseout", out);
    document.addEventListener("focusin", focusIn);
    document.addEventListener("focusout", hide);
    document.addEventListener("scroll", hide, true);
    document.addEventListener("keydown", keyDown, true);
    window.addEventListener("resize", hide);
    tipClears.add(hide);
    return () => {
      tipClears.delete(hide);
      clearTimeout(timer);
      document.removeEventListener("mouseover", over);
      document.removeEventListener("mouseout", out);
      document.removeEventListener("focusin", focusIn);
      document.removeEventListener("focusout", hide);
      document.removeEventListener("scroll", hide, true);
      document.removeEventListener("keydown", keyDown, true);
      window.removeEventListener("resize", hide);
    };
  }, []);
  return tip ? <div ref={node} id="sk-tip" className="sk-tip is-float" role="tooltip">{tip.text}</div> : null;
}

/* ---------- menu ---------- */

export type MenuEntry = {
  label: ReactNode; icon?: string; checked?: boolean; danger?: boolean; disabled?: boolean; onSelect?: () => void;
} | { label: ReactNode; heading: true } | "separator";
type MenuState = { anchor: HTMLElement; entries: MenuEntry[]; align: Align };
type MenuApi = { open: (anchor: HTMLElement, entries: MenuEntry[], align?: Align) => void; close: () => void };
const MenuContext = createContext<MenuApi>({ open: () => {}, close: () => {} });
export const useMenu = () => useContext(MenuContext);

// Whether the last input came from the keyboard. Pointer use leaves nothing focused, as in the prototype, where
// every click rebuilds the page: a button that kept focus would draw its focus ring as soon as the user typed,
// which reads as a selected state, and would take those keystrokes. Menus and dialogs give focus back to their
// trigger only when they are closed from the keyboard. Tracked by the overlay host.
let lastInputWasKey = true;

function MenuLayer({ menu, close }: { menu: MenuState | null; close: () => void }) {
  const node = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!menu) return;
    const { anchor } = menu;
    // Focus enters the menu at once, so Escape and the arrow keys work whether it was opened by pointer or keyboard.
    node.current?.querySelector<HTMLElement>('[role="menuitem"]:not(:disabled)')?.focus({ preventScroll: true });
    // Keys are caught on the way down, ahead of the hint and of an enclosing dialog: the menu closes first and alone.
    const keyDown = (event: KeyboardEvent) => {
      lastInputWasKey = true;
      const items = Array.from(node.current?.querySelectorAll<HTMLElement>('[role="menuitem"]:not(:disabled)') ?? []);
      const index = items.indexOf(document.activeElement as HTMLElement);
      if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); close(); return; }
      // Focus is handed back first, so Tab continues from the anchor instead of from the top of the page.
      if (event.key === "Tab") { anchor.focus({ preventScroll: true }); close(); return; }
      let next = -1;
      if (event.key === "ArrowDown") next = (index + 1) % items.length;
      else if (event.key === "ArrowUp") next = (index < 0 ? items.length : index) - 1;
      else if (event.key === "Home") next = 0;
      else if (event.key === "End") next = items.length - 1;
      if (next >= 0) { event.preventDefault(); items[next].focus({ preventScroll: true }); }
    };
    // On window, so it runs before the hint's own Escape handling on document.
    window.addEventListener("keydown", keyDown, true);
    // Focus goes back to the anchor unless it was deliberately moved elsewhere, or the pointer did the closing.
    return () => {
      window.removeEventListener("keydown", keyDown, true);
      const active = document.activeElement;
      if (lastInputWasKey && anchor.isConnected && (active === document.body || node.current?.contains(active))) {
        anchor.focus({ preventScroll: true });
      }
    };
  }, [menu, close]);
  if (!menu) return null;
  return <Float nodeRef={node} anchor={menu.anchor} align={menu.align} className="sk-menu sk-menu--float" role="menu"
    dismiss={close}>
    {menu.entries.map((entry, index) => entry === "separator" ?
      <div key={index} className="sk-menu__sep" role="separator" /> : "heading" in entry ?
      <div key={index} className="sk-menu__label">{entry.label}</div> :
      <button key={index} type="button" role="menuitem"
        className={`sk-menu__item${entry.danger ? " sk-menu__item--danger" : ""}${entry.disabled ? " is-disabled" : ""}`}
        disabled={entry.disabled} onClick={() => { close(); entry.onSelect?.(); }}>
        {entry.icon && <Icon name={entry.icon} />}<span>{entry.label}</span>
        {entry.checked && <Icon name="check" className="sk-menu__end is-on" />}
      </button>)}
  </Float>;
}

/* ---------- toast ---------- */

type Toast = { id: number; text: ReactNode; icon?: string; action?: { label: string; run: () => void }; hold?: boolean };
const toastListeners = new Set<() => void>();
let toastItems: Toast[] = [];
let toastSeq = 0;
// Dialogs open right now, and the reminders from the background that wait for the last of them to close.
let dialogsOpen = 0;
const heldToasts: Toast[] = [];
function publishToasts() { toastListeners.forEach(notify => notify()); }
function show(item: Toast) {
  toastItems = [...toastItems, item];
  publishToasts();
  window.setTimeout(() => { toastItems = toastItems.filter(rest => rest.id !== item.id); publishToasts(); },
    item.action ? 6000 : 2600);
}

/** `hold` is for a reminder from the background: it does not cover a dialog in use, but shows once that closes. */
export function toast(text: ReactNode, options: Omit<Toast, "id" | "text"> = {}) {
  const item: Toast = { id: ++toastSeq, text, ...options };
  if (item.hold && dialogsOpen) { heldToasts.push(item); return; }
  show(item);
}

function Toasts() {
  const [, redraw] = useState(0);
  useEffect(() => {
    const notify = () => redraw(value => value + 1);
    toastListeners.add(notify);
    return () => { toastListeners.delete(notify); };
  }, []);
  if (!toastItems.length) return null;
  return <div className="sk-toasts">{toastItems.map(item => <div className="sk-toast" role="status" key={item.id}>
    {item.icon && <Icon name={item.icon} />}<span>{item.text}</span>
    {item.action && <button type="button" className="sk-btn sk-btn--sm sk-btn--ghost" onClick={() => {
      const { action } = item;
      toastItems = toastItems.filter(rest => rest.id !== item.id); publishToasts(); action?.run();
    }}>{item.action.label}</button>}
  </div>)}</div>;
}

/* ---------- overlay host ---------- */

export function Overlays({ children }: { children: ReactNode }) {
  const [menu, setMenu] = useState<MenuState | null>(null);
  useEffect(() => {
    const pointer = () => { lastInputWasKey = false; };
    const key = () => { lastInputWasKey = true; };
    // Only a pointer click (detail above zero) releases the button it hit; a keyboard activation keeps its focus.
    // A dialog keeps the focus inside it, so that Tab and Escape keep working there; a menu manages its own focus.
    const click = (event: MouseEvent) => {
      const active = document.activeElement;
      if (event.detail > 0 && active instanceof HTMLButtonElement && event.target instanceof Node &&
          active.contains(event.target) && !active.closest('[role="dialog"], [role="menu"]')) active.blur();
    };
    document.addEventListener("pointerdown", pointer, true);
    document.addEventListener("keydown", key, true);
    document.addEventListener("click", click);
    return () => {
      document.removeEventListener("pointerdown", pointer, true);
      document.removeEventListener("keydown", key, true);
      document.removeEventListener("click", click);
    };
  }, []);
  const api = useMemo<MenuApi>(() => ({
    open: (anchor, entries, align = "end") => {
      const rect = anchor.getBoundingClientRect();
      if (rect.top < 0 || rect.bottom > window.innerHeight)
        scrollByApp(() => anchor.scrollIntoView({ block: "nearest", inline: "nearest" }));
      menuAnchor = anchor;
      // Menu-button semantics for as long as the menu is open; the markup is restored exactly afterwards.
      menuMark = { anchor, expanded: anchor.getAttribute("aria-expanded"), popup: anchor.hasAttribute("aria-haspopup") };
      anchor.setAttribute("aria-haspopup", "menu");
      anchor.setAttribute("aria-expanded", "true");
      hideTips();
      setMenu({ anchor, entries, align });
    },
    close: () => {
      if (menuMark?.anchor.isConnected) {
        if (menuMark.expanded === null) menuMark.anchor.removeAttribute("aria-expanded");
        else menuMark.anchor.setAttribute("aria-expanded", menuMark.expanded);
        if (!menuMark.popup) menuMark.anchor.removeAttribute("aria-haspopup");
      }
      menuMark = null;
      menuAnchor = null;
      setMenu(null);
    },
  }), []);
  return <MenuContext.Provider value={api}>
    {children}
    <div id="overlay" className="sk-overlay sk-scope">
      <MenuLayer menu={menu} close={api.close} /><Tooltips /><Toasts />
    </div>
  </MenuContext.Provider>;
}

/* ---------- dialog ---------- */

export function Modal({ id, title, close, t, size, busy = false, children }: {
  id: string; title: string; close: () => void; t: Translate;
  size?: "sm" | "lg" | "settings"; busy?: boolean; children: ReactNode;
}) {
  const node = useRef<HTMLDivElement>(null);
  const latest = useRef({ close, busy });
  latest.current = { close, busy };
  useEffect(() => {
    const dialog = node.current;
    if (!dialog) return;
    // A reminder from the background waits outside, and shows once the last open dialog has closed
    dialogsOpen += 1;
    const trigger = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const first = dialog.querySelector<HTMLButtonElement>("[data-autofocus]");
    (first && !first.disabled ? first : dialog).focus({ preventScroll: true });
    const keyDown = (event: KeyboardEvent) => {
      lastInputWasKey = true;
      if (event.key === "Escape" && !latest.current.busy) { event.preventDefault(); latest.current.close(); return; }
      if (event.key !== "Tab") return;
      const focusable = Array.from(dialog.querySelectorAll<HTMLElement>(
        'button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])'))
        .filter(item => !(item as HTMLButtonElement).disabled && item.offsetParent !== null);
      const first = focusable[0], last = focusable[focusable.length - 1];
      if (!first) { event.preventDefault(); return; }
      if (event.shiftKey && (document.activeElement === first || document.activeElement === dialog)) {
        event.preventDefault(); last.focus();
      } else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    };
    dialog.addEventListener("keydown", keyDown);
    // Focus returns to the trigger for a keyboard user; a pointer user leaves nothing focused behind the dialog.
    return () => {
      dialog.removeEventListener("keydown", keyDown);
      dialogsOpen -= 1;
      if (!dialogsOpen) heldToasts.splice(0).forEach(show);
      if (lastInputWasKey && trigger?.isConnected) trigger.focus({ preventScroll: true });
    };
  }, []);
  return <>
    <div className="sk-overlay-bg" onClick={() => { if (!busy) close(); }} />
    <div className="sk-dialog-wrap">
      <div id={id} ref={node} role="dialog" aria-modal="true" aria-label={title} tabIndex={-1}
        className={`sk-dialog${size ? ` sk-dialog--${size}` : ""}`}>
        <div className="sk-dialog__head">
          <div className="sk-dialog__title">{title}</div><span className="sk-spacer" />
          <IconButton icon="x" label={t("关闭", "Close")} action={close} />
        </div>
        {children}
      </div>
    </div>
  </>;
}

/* ---------- select ---------- */

export type SelectOption = { value: string; label: ReactNode; disabled?: boolean };

// The shell is the trigger. The native select stays on top of it, transparent, keeping form,
// keyboard and assistive semantics; the open panel is drawn inside the shell.
export function Select({ options, value, defaultValue, onChange, name, label, disabled = false, required = false,
  small = false }: {
  options: SelectOption[]; value?: string; defaultValue?: string; onChange?: (value: string) => void;
  name?: string; label: string; disabled?: boolean; required?: boolean; small?: boolean;
}) {
  const native = useRef<HTMLSelectElement>(null);
  const shell = useRef<HTMLLabelElement>(null);
  const [inner, setInner] = useState<string | undefined>(defaultValue);
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  // Without a given value the first option stands in, so the shell never shows a label the form would not submit.
  const current = value ?? inner ?? options[0]?.value ?? "";
  const selectedIndex = options.findIndex(option => option.value === current);
  const selected = selectedIndex >= 0 ? options[selectedIndex] : undefined;
  const close = useCallback(() => setOpen(false), []);
  const choose = (option: SelectOption | undefined) => {
    setOpen(false);
    if (option && !option.disabled && option.value !== current) {
      if (value === undefined) setInner(option.value);
      onChange?.(option.value);
    }
    native.current?.focus({ preventScroll: true });
  };
  const keyDown = (event: ReactKeyboardEvent<HTMLSelectElement>) => {
    if (!open) {
      if (event.key === "Enter" || event.key === " " || (event.altKey && event.key === "ArrowDown")) {
        event.preventDefault(); setActive(Math.max(0, selectedIndex)); setOpen(true);
      }
      return;
    }
    const enabled = options.map((option, index) => option.disabled ? -1 : index).filter(index => index >= 0);
    const at = enabled.indexOf(active);
    let next = active;
    switch (event.key) {
      case "ArrowDown": next = enabled[(at + 1) % enabled.length]; break;
      case "ArrowUp": next = enabled[(at + enabled.length - 1) % enabled.length]; break;
      case "Home": next = enabled[0]; break;
      case "End": next = enabled[enabled.length - 1]; break;
      case "Enter": case " ": event.preventDefault(); choose(options[active]); return;
      case "Escape": close(); return;
      case "Tab": close(); return;
      // While the panel is open the native type-ahead must not move the value behind it.
      default: event.preventDefault(); return;
    }
    event.preventDefault(); setActive(next);
  };
  return <label ref={shell} className={`sk-select${small ? " sk-select--sm" : ""}${open ? " is-open" : ""}`}>
    <select ref={native} className="sk-select__native" name={name} aria-label={label} disabled={disabled} required={required}
      value={current} onChange={event => {
        if (value === undefined) setInner(event.target.value);
        onChange?.(event.target.value);
      }}
      // Escape closes only the open panel. It is caught in the capture phase so a native key listener on an
      // enclosing dialog, which runs before React's bubble phase, does not also close the dialog.
      onKeyDownCapture={event => {
        if (open && event.key === "Escape") { event.preventDefault(); event.stopPropagation(); close(); }
      }}
      onPointerDown={event => {
        if (disabled) return;
        event.preventDefault();
        if (open) setOpen(false); else { setActive(Math.max(0, selectedIndex)); setOpen(true); }
        native.current?.focus({ preventScroll: true });
      }} onKeyDown={keyDown}>
      {options.map(option => <option key={option.value} value={option.value} disabled={option.disabled}>
        {option.label}</option>)}
    </select>
    <span className="sk-select__value" aria-hidden="true">{selected?.label ?? ""}</span>
    <svg viewBox="0 0 24 24" className="ic sk-select__chev" aria-hidden="true"><use href="/icons.svg#i-chev-d" /></svg>
    {open && <Float anchor={shell.current ?? native.current!} align="start" className="sk-menu sk-select__pop" role="listbox"
      label={label} dismiss={close}
      // The shell is a label, so a click inside the panel that is left alone makes the browser click the labelled
      // select as well: the native picker then opens over the value that was just chosen.
      onClick={event => event.preventDefault()}>
      {options.map((option, index) => <div key={option.value} role="option" aria-selected={option.value === current}
        className={`sk-menu__item${index === active ? " is-active" : ""}${option.disabled ? " is-disabled" : ""}`}
        onMouseEnter={() => setActive(index)} onMouseDown={event => event.preventDefault()} onClick={() => choose(option)}>
        {option.label}</div>)}
    </Float>}
  </label>;
}

export function Field({ label, hint, className = "", children }: {
  label: ReactNode; hint?: ReactNode; className?: string; children: ReactNode;
}) {
  return <div className={`sk-field${className ? ` ${className}` : ""}`}>
    <label>{label}</label>{children}{hint && <div className="sk-hint">{hint}</div>}
  </div>;
}
