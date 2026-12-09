/* StartZero · V0.3 Web 交互稿 · 核心
   仅用于演示样式与交互：所有数据是内存里的合成示例，不连接任何后端。
   开发时只取 tokens.css 与 components.css；本文件及 views-*.js、review.js 不进入产品。 */
'use strict';

const SK = (() => {
  /* ---------- 状态 ---------- */
  const S = {
    lang: 'zh',
    themePref: 'system',
    view: 'chat', // chat | space
    sessionId: null, // null 表示「新会话」空状态
    collapsed: false,
    listQuery: '',
    space: { tab: 'all', q: '', fileId: null, version: null, ws: null, target: null },
    prefs: { sendMode: 'supplement' },
    model: { provider: 'openai', baseUrl: 'https://api.example.com/v1', modelId: 'glm-5.3-flash', apiKey: 'saved', reasoning: '', reviewReasoning: '', context: '', maxInput: '', maxOutput: '' },
    ui: { menu: null, dialog: null, tip: null, toasts: [], review: false, offline: false, loading: false },
  };
  const open = { process: new Set(), evidence: new Set(), ask: new Set() }; // 展开状态按条目记录
  const ACTIONS = {};
  const MODELS = {};
  const MENUS = {};
  const DIALOGS = {};
  const timers = new Set();
  let lastFocus = null;
  let renderedAt = 0;

  /* ---------- 小工具 ---------- */
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const ic = (n, cls = '') => `<svg class="ic${cls ? ' ' + cls : ''}" aria-hidden="true"><use href="#i-${n}"/></svg>`;
  const tip = (text) => `data-tip="${esc(text)}" aria-label="${esc(text)}"`;
  function t(key, vars) {
    let s = (I18N[S.lang] && I18N[S.lang][key]) || I18N.zh[key] || key;
    if (vars) for (const k in vars) s = s.split('{' + k + '}').join(vars[k]);
    return s;
  }
  const fmtClock = (sec) => `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, '0')}`;
  const fmtDur = (sec) => (S.lang === 'en' ? `${Math.floor(sec / 60)}m ${sec % 60}s` : `${Math.floor(sec / 60)} 分 ${sec % 60} 秒`);
  const later = (fn, ms) => { const id = setTimeout(() => { timers.delete(id); fn(); }, ms); timers.add(id); return id; };
  const clearTimers = () => { timers.forEach(clearTimeout); timers.clear(); };
  const setPath = (obj, path, value) => {
    const keys = path.split('.');
    let o = obj;
    for (let i = 0; i < keys.length - 1; i++) o = o[keys[i]];
    o[keys[keys.length - 1]] = value;
  };
  const getPath = (obj, path) => path.split('.').reduce((o, k) => (o == null ? o : o[k]), obj);

  /* ---------- 数据访问 ---------- */
  const session = (id) => DATA.sessions.find((s) => s.id === id) || null;
  const cur = () => session(S.sessionId);
  const project = (id) => DATA.projects.find((p) => p.id === id) || null;
  const file = (id) => DATA.files.find((f) => f.id === id) || null;
  const curFile = () => file(S.space.fileId);
  /** 会话状态决定列表右侧的状态位：运行中 / 等待确认 / 未读 */
  function status(s) {
    const run = [...s.turns].reverse().find((x) => x.t === 'run');
    if (run && run.status === 'running') return 'running';
    if (run && run.status === 'waiting') return 'waiting';
    return s.unread ? 'unread' : '';
  }
  /** 会话当前用到的来源（顶栏「来源」气泡卡与输入区共用） */
  const sources = (s) => s.sources || [];

  /* ---------- 主题与语言 ---------- */
  const systemDark = () => window.matchMedia('(prefers-color-scheme: dark)').matches;
  function applyTheme() {
    document.documentElement.dataset.theme = S.themePref === 'system' ? (systemDark() ? 'dark' : 'light') : S.themePref;
    document.documentElement.dataset.palette = 'b';
  }
  function applyLang() {
    document.documentElement.lang = S.lang === 'en' ? 'en' : 'zh-CN';
    document.title = t('app.title');
  }
  function savePrefs() {
    try { localStorage.setItem('sk-proto-prefs', JSON.stringify({ lang: S.lang, themePref: S.themePref })); } catch (e) { /* 忽略 */ }
  }
  function loadPrefs() {
    try {
      const p = JSON.parse(localStorage.getItem('sk-proto-prefs') || 'null');
      if (p) { if (p.lang === 'en' || p.lang === 'zh') S.lang = p.lang; if (['light', 'dark', 'system'].includes(p.themePref)) S.themePref = p.themePref; }
    } catch (e) { /* 忽略 */ }
  }

  /* ---------- 渲染 ---------- */
  function render() {
    renderedAt = performance.now();
    const sc = document.querySelector('.sk-scroll');
    const list = document.querySelector('.sk-list__body');
    const top = sc ? sc.scrollTop : 0;
    const stick = !!sc && sc.scrollHeight - sc.scrollTop - sc.clientHeight < 56;
    const listTop = list ? list.scrollTop : 0;
    hideTip();
    const app = document.getElementById('app');
    app.className = 'sk-app sk-scope' + (S.collapsed ? ' is-collapsed' : '');
    app.innerHTML = Chat.rail() + (S.view === 'chat' ? Chat.side() : Space.side()) + `<section class="sk-canvas">${S.view === 'chat' ? Chat.main() : Space.main()}</section>`;
    const sc2 = document.querySelector('.sk-scroll');
    if (sc2) sc2.scrollTop = stick && S.view === 'chat' ? sc2.scrollHeight : top;
    const list2 = document.querySelector('.sk-list__body');
    if (list2) list2.scrollTop = listTop;
    renderOverlay();
    growDraft();
    hooks.forEach((fn) => fn());
  }
  const hooks = [];

  function renderOverlay() {
    let html = '';
    if (S.ui.dialog) html += dialogHtml();
    if (S.ui.menu) html += `<div id="menu-layer">${menuInner()}</div>`;
    if (S.ui.toasts.length) html += `<div class="sk-toasts">${S.ui.toasts.map((x) => `<div class="sk-toast" role="status">${x.icon ? ic(x.icon) : ''}<span>${esc(x.text)}</span>${x.act ? `<button class="sk-btn sk-btn--sm sk-btn--ghost" data-act="${x.act}">${esc(x.actLabel)}</button>` : ''}</div>`).join('')}</div>`;
    if (S.ui.tip) html += `<div class="sk-tip is-float" id="sk-tip" role="tooltip">${esc(S.ui.tip)}</div>`;
    document.getElementById('overlay').innerHTML = html;
    positionMenu();
    positionTip();
  }

  /* ---------- 菜单（固定定位浮层，不被列表的滚动区裁切） ---------- */
  function openMenu(kind, anchor, data) {
    closeMenu();
    S.ui.menu = Object.assign({ kind, anchor }, data || {});
    // 锚点被滚出视口时（键盘聚焦到边缘、脚本触发）先滚到可见再定位；这次滚动不算用户滚动
    const r = anchor.getBoundingClientRect();
    if (r.top < 0 || r.bottom > window.innerHeight || r.left < 0 || r.right > window.innerWidth) {
      renderedAt = performance.now();
      anchor.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    }
    renderOverlay();
  }
  function closeMenu() {
    if (!S.ui.menu) return;
    S.ui.menu = null;
    const m = document.getElementById('menu-layer');
    if (m) m.remove();
  }
  function menuInner() {
    const m = S.ui.menu;
    const fn = MENUS[m.kind];
    const body = fn ? fn(m) : '';
    // 构造函数带 pop 标记时用气泡卡容器（来源列表等），否则用菜单
    return `<div class="${fn && fn.pop ? 'sk-pop' : 'sk-menu'} sk-menu--float" id="sk-menu" role="${fn && fn.pop ? 'dialog' : 'menu'}">${body}</div>`;
  }
  function positionMenu() {
    const m = S.ui.menu;
    const el = document.getElementById('sk-menu');
    if (!m || !el || !m.anchor || !m.anchor.isConnected) return;
    const r = m.anchor.getBoundingClientRect();
    const w = el.offsetWidth;
    const h = el.offsetHeight;
    const vh = window.innerHeight;
    let left = m.align === 'start' ? r.left : r.right - w;
    left = Math.max(8, Math.min(left, window.innerWidth - w - 8));
    let top = r.bottom + 4;
    if (top + h > vh - 8 && r.top - h - 4 > 8) top = r.top - h - 4;
    el.style.left = left + 'px';
    el.style.top = top + 'px';
  }
  const menuItem = (act, label, opts = {}) =>
    `<div class="sk-menu__item${opts.danger ? ' sk-menu__item--danger' : ''}${opts.disabled ? ' is-disabled' : ''}" role="menuitem" ${opts.disabled ? 'aria-disabled="true"' : ''} data-act="${act}" ${opts.id ? `data-id="${esc(opts.id)}"` : ''} ${opts.v ? `data-v="${esc(opts.v)}"` : ''}>${opts.icon ? ic(opts.icon) : ''}<span>${esc(label)}</span>${opts.checked ? ic('check', 'sk-menu__end is-on') : opts.end ? ic(opts.end, 'sk-menu__end') : ''}${opts.kbd ? `<span class="sk-menu__shortcut">${esc(opts.kbd)}</span>` : ''}</div>`;
  const menuSep = () => '<div class="sk-menu__sep" role="separator"></div>';
  const menuLabel = (text) => `<div class="sk-menu__label">${esc(text)}</div>`;

  /* ---------- 对话框 ---------- */
  function openDialog(kind, data) {
    closeMenu();
    lastFocus = document.activeElement;
    S.ui.dialog = Object.assign({ kind }, data || {});
    renderOverlay();
    const d = document.querySelector('.sk-dialog');
    if (d) (d.querySelector('[data-autofocus]') || d).focus();
  }
  function closeDialog() {
    if (!S.ui.dialog) return;
    S.ui.dialog = null;
    renderOverlay();
    if (lastFocus && lastFocus.isConnected) lastFocus.focus();
    lastFocus = null;
  }
  function dialogHtml() {
    const d = S.ui.dialog;
    const build = DIALOGS[d.kind];
    if (!build) return '';
    const v = build(d);
    return `<div class="sk-overlay-bg" data-act="overlay-bg"></div><div class="sk-dialog-wrap"><div class="sk-dialog${v.wide ? ' sk-dialog--lg' : v.small ? ' sk-dialog--sm' : ''}${d.kind === 'settings' ? ' sk-dialog--settings' : ''}" role="dialog" aria-modal="true" aria-label="${esc(v.title)}" tabindex="-1">
      <div class="sk-dialog__head"><div class="sk-dialog__title">${esc(v.title)}</div>${v.head || ''}<span class="sk-spacer"></span><button class="sk-iconbtn" data-act="close-dialog" ${tip(t('common.close'))}>${ic('x')}</button></div>
      ${v.body}${v.foot ? `<div class="sk-dialog__foot">${v.foot}</div>` : ''}</div></div>`;
  }

  /* ---------- 轻提示 / 气泡提示 ---------- */
  function toast(text, opts = {}) {
    S.ui.toasts.push({ text, icon: opts.icon, act: opts.act, actLabel: opts.actLabel });
    renderOverlay();
    later(() => { S.ui.toasts.shift(); renderOverlay(); }, opts.act ? 6000 : 2600);
  }
  function showTip(text, el) {
    S.ui.tip = text;
    renderOverlay();
    positionTip(el);
  }
  function positionTip(el) {
    const n = document.getElementById('sk-tip');
    const target = el || (S.ui.tipEl && S.ui.tipEl.isConnected ? S.ui.tipEl : null);
    if (!n || !target) return;
    const r = target.getBoundingClientRect();
    const w = n.offsetWidth;
    let left = r.left + r.width / 2 - w / 2;
    left = Math.max(8, Math.min(left, window.innerWidth - w - 8));
    let top = r.top - n.offsetHeight - 8;
    if (top < 8) top = r.bottom + 8;
    n.style.left = left + 'px';
    n.style.top = top + 'px';
  }
  function hideTip() {
    if (S.ui.tip === null) return;
    S.ui.tip = null;
    S.ui.tipEl = null;
    const n = document.getElementById('sk-tip');
    if (n) n.remove();
  }

  /* ---------- 路由 ---------- */
  function go(hash) {
    if (location.hash === hash) route();
    else location.hash = hash;
  }
  function route() {
    const h = location.hash.replace(/^#\/?/, '');
    const parts = h.split('/').filter(Boolean);
    closeMenu();
    hideTip();
    if (parts[0] === 'space') {
      S.view = 'space';
      S.space.fileId = parts[1] || null;
      S.space.version = parts[2] ? Number(parts[2]) : null;
      const f = curFile();
      const last = f ? f.versions[f.versions.length - 1] : null;
      if (f && !S.space.version) S.space.version = f.current || (last && last.n) || null;
      // 打开文件时默认落在最新版本的第一张工作表；没有工作表的文件（数据库、缺件）为空
      if (f && !S.space.ws) S.space.ws = last && last.sheets && last.sheets[0] ? last.sheets[0].name : null;
    } else {
      S.view = 'chat';
      S.sessionId = parts[0] === 's' && parts[1] ? parts[1] : null;
      const s = cur();
      if (s) { s.unread = false; }
    }
    render();
  }

  /* ---------- 输入区草稿 ---------- */
  function canSend() {
    const s = cur();
    const text = ((s ? s.draft : S.newDraft) || '').trim();
    const src = s ? s.draftSources : S.newSources;
    return !!text || !!(src && src.length);
  }
  function growDraft() {
    const ta = document.getElementById('draft');
    if (!ta) return;
    ta.style.height = 'auto';
    ta.style.height = Math.min(200, ta.scrollHeight) + 'px';
  }
  function refreshSend() {
    const b = document.querySelector('.sk-send');
    if (!b) return;
    const s = cur();
    const ok = canSend() && !S.ui.noModel && S.ui.offline !== 'dead';
    b.classList.toggle('is-off', !ok);
    b.setAttribute('aria-disabled', ok ? 'false' : 'true');
    b.dataset.tip = S.ui.noModel ? t('composer.sendNoModel') : ok ? t(s && status(s) === 'running' ? 'composer.sendSupplement' : 'composer.send') : t('composer.sendEmpty');
  }

  /* ---------- 事件 ---------- */
  document.addEventListener('click', (e) => {
    const el = e.target.closest('[data-act]');
    if (!el) {
      if (S.ui.menu && !e.target.closest('#sk-menu')) closeMenu();
      return;
    }
    const fn = ACTIONS[el.dataset.act];
    if (fn) { e.preventDefault(); fn(el, e); }
  });
  document.addEventListener('input', (e) => {
    const el = e.target.closest('[data-model]');
    if (!el) return;
    const fn = MODELS[el.dataset.model];
    if (fn) fn(el, e);
  });
  document.addEventListener('change', (e) => {
    const el = e.target.closest('[data-change]');
    if (!el) return;
    const fn = MODELS[el.dataset.change];
    if (fn) fn(el, e);
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      if (S.ui.menu) { closeMenu(); return; }
      if (S.ui.tip) { hideTip(); return; }
      if (S.ui.dialog) { closeDialog(); return; }
    }
    if (S.ui.dialog && e.key === 'Tab') {
      const d = e.target.closest('.sk-dialog');
      if (!d) return;
      const f = [...d.querySelectorAll('button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])')].filter((x) => !x.disabled && x.offsetParent !== null);
      if (!f.length) return;
      const first = f[0];
      const last = f[f.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    }
  });
  // 气泡提示：悬停或聚焦带 data-tip 的元素
  let tipTimer = null;
  document.addEventListener('mouseover', (e) => {
    const el = e.target.closest('[data-tip]');
    clearTimeout(tipTimer);
    if (!el) return;
    tipTimer = setTimeout(() => { S.ui.tipEl = el; showTip(el.dataset.tip, el); }, 350);
  });
  document.addEventListener('mouseout', (e) => {
    if (e.target.closest('[data-tip]')) { clearTimeout(tipTimer); hideTip(); }
  });
  document.addEventListener('focusin', (e) => {
    const el = e.target.closest('[data-tip]');
    if (el && el.matches(':focus-visible')) { S.ui.tipEl = el; showTip(el.dataset.tip, el); }
  });
  document.addEventListener('focusout', hideTip);
  let vp = [window.innerWidth, window.innerHeight];
  // 渲染后恢复滚动位置会带来一次程序触发的滚动事件，不算用户滚动；窗口尺寸没变也不算 resize
  document.addEventListener('scroll', (e) => {
    if (performance.now() - renderedAt < 250) return;
    if (S.ui.menu || S.ui.tip) { closeMenu(); hideTip(); }
  }, true);
  window.addEventListener('resize', () => {
    if (window.innerWidth === vp[0] && window.innerHeight === vp[1]) return;
    vp = [window.innerWidth, window.innerHeight];
    closeMenu(); hideTip();
  });
  window.addEventListener('hashchange', route);

  /* ---------- 启动 ---------- */
  function start() {
    loadPrefs();
    applyTheme();
    applyLang();
    window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => { if (S.themePref === 'system') applyTheme(); });
    document.getElementById('app').addEventListener('scroll', (e) => { if (e.target.id === 'thread' && S.ui.menu) closeMenu(); }, false);
    if (!location.hash) location.replace('#/s/' + (DATA.sessions[0] && DATA.sessions[0].id || ''));
    route();
    if (typeof Review !== 'undefined') Review.init();
  }

  return {
    S, open, ACTIONS, MODELS, MENUS, DIALOGS,
    t, esc, ic, tip, fmtClock, fmtDur, later, clearTimers, setPath, getPath,
    session, cur, project, file, curFile, status, sources,
    applyTheme, applyLang, savePrefs,
    render, renderOverlay,
    openMenu, closeMenu, menuItem, menuSep, menuLabel,
    openDialog, closeDialog,
    toast, showTip, hideTip,
    go, route,
    canSend, growDraft, refreshSend,
    action: (name, fn) => { ACTIONS[name] = fn; },
    onRender: (fn) => { hooks.push(fn); },
    model: (name, fn) => { MODELS[name] = fn; },
    menu: (name, fn) => { MENUS[name] = fn; },
    dialog: (name, fn) => { DIALOGS[name] = fn; },
    start,
  };
})();
window.addEventListener('DOMContentLoaded', SK.start);
