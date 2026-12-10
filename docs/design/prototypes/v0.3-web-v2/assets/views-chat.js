/* StartZero · V0.3 Web 交互稿 · 会话视图
   功能栏、会话列表、对话流、输入区与提问卡。运行过程用定时器模拟，不连接后端。 */
'use strict';

const Chat = (() => {
  const t = SK.t, esc = SK.esc, ic = SK.ic, tip = SK.tip;
  const S = SK.S;
  Object.assign(S.ui, { search: false, edit: null, editText: '', dimiss: new Set(), noModel: false, forceAsk: false, unknown: false, queueEdit: null, queueText: '' });
  S.newDraft = ''; S.newSources = [];

  /* ---------- 小工具 ---------- */
  const lastRun = (s) => [...s.turns].reverse().find((x) => x.t === 'run') || null;
  const isRunning = (s) => !!s && SK.status(s) === 'running';
  const clock = () => { const d = new Date(); return String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0'); };
  const btn = (act, label, cls = 'sk-btn--ghost', id = '', more = '') => `<button class="sk-btn ${cls}" data-act="${act}"${id ? ` data-id="${esc(id)}"` : ''}${more}>${label}</button>`;
  const pathOf = (s) => (s.project ? (SK.project(s.project) || {}).name : t('list.unassigned')) + ' / ' + s.title;
  /** 答复里的行内标记：**粗体**、`代码`、[[n]] 引用角标 */
  const rich = (text) => esc(text).replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>').replace(/`([^`]+)`/g, '<code>$1</code>').replace(/\[\[(\d+)\]\]/g, '<sup class="sk-cite">$1</sup>');
  const rerender = () => SK.render();
  const focusDraft = () => { const d = document.getElementById('draft'); if (d) { d.focus(); SK.growDraft(); } };
  const scrollToNode = (node) => { if (node) node.scrollIntoView({ block: 'center', behavior: 'smooth' }); };
  function findTurn(id) {
    for (const s of DATA.sessions) { const i = s.turns.findIndex((x) => x.id === id); if (i >= 0) return { s, i, it: s.turns[i] }; }
    return { s: null, i: -1, it: null };
  }
  function findAnswer(id) {
    const f = findTurn(id);
    if (f.it && f.it.t === 'answer') return f.it;
    const n = f.s && f.s.turns[f.i + 1];
    return n && n.t === 'answer' ? n : null;
  }
  function findAsk(id) {
    for (const s of DATA.sessions) { const i = s.turns.findIndex((x) => x.t === 'ask' && x.id === id); if (i >= 0) return { s, i, k: s.turns[i] }; }
    return { s: null, i: -1, k: null };
  }

  /* ---------- 功能栏 ---------- */
  function rail() {
    const b = (act, icon, label, on, cls = '') => `<button class="sk-rail__btn${cls}" data-act="${act}" ${tip(label)}${on ? ' aria-current="page"' : ''}>${ic(icon)}</button>`;
    return `<nav class="sk-rail" aria-label="${esc(t('rail.label'))}"><div class="sk-logo" title="StartZero">${ic('logo')}</div>
      ${S.collapsed ? b('toggle-sidebar', 'panel', t('list.expand')) : ''}
      ${b('go-chat', 'home', t('rail.chat'), S.view === 'chat')}
      ${b('go-space', 'folder', t('rail.space'), S.view === 'space')}
      <div class="sk-rail__spacer"></div>
      ${b('rv-toggle', 'list', t('review.title'), false, ' rv-rail')}
      ${b('open-settings', 'settings', t('rail.settings'))}</nav>`;
  }

  /* ---------- 会话列表 ---------- */
  function sessionRow(s) {
    const st = SK.status(s);
    const mark = st === 'running' ? ic('loader', 'sk-spin') : st === 'waiting' ? ic('clock') : st === 'unread' ? '<i class="sk-dot"></i>' : '';
    const on = S.view === 'chat' && s.id === S.sessionId;
    return `<div class="sk-row${s.project ? ' sk-row--child' : ''}${on ? ' is-active' : ''}" data-act="open-session" data-id="${s.id}" tabindex="0" role="button"${on ? ' aria-current="page"' : ''} title="${esc(pathOf(s))}">
      ${s.fork ? ic('branch', 'ic-14 sk-row__fork') : ''}<span class="sk-row__title">${esc(s.title)}</span>
      <span class="sk-row__status"${st ? ` data-tip="${esc(t('status.' + st))}"` : ''}>${mark}</span>
      <button class="sk-iconbtn sk-row__more" data-act="session-menu" data-id="${s.id}" ${tip(t('common.more'))}>${ic('more', 'ic-14')}</button></div>`;
  }

  function listBody() {
    const q = S.listQuery.trim().toLowerCase();
    const match = (s) => !q || s.title.toLowerCase().includes(q);
    let rows = '';
    let total = 0;
    for (const p of DATA.projects) {
      const kids = DATA.sessions.filter((s) => s.project === p.id && match(s));
      if (q && !kids.length) continue;
      total += kids.length;
      const open = !p.collapsed || !!q;
      rows += `<div class="sk-row sk-row--project" data-act="toggle-project" data-id="${p.id}" tabindex="0" role="button" aria-expanded="${open}">${ic(open ? 'chev-d' : 'chev-r', 'ic-14 sk-row__chev')}${ic(open ? 'folder-open' : 'folder')}<span class="sk-row__title">${esc(p.name)}</span><button class="sk-iconbtn sk-row__more" data-act="new-in-project" data-id="${p.id}" ${tip(t('list.newInProject'))}>${ic('plus', 'ic-14')}</button><button class="sk-iconbtn sk-row__more" data-act="project-menu" data-id="${p.id}" ${tip(t('common.more'))}>${ic('more', 'ic-14')}</button></div>`;
      if (open) rows += kids.map(sessionRow).join('');
    }
    const loose = DATA.sessions.filter((s) => !s.project && match(s));
    total += loose.length;
    if (loose.length) rows += `<div class="sk-list__label" style="margin-top:4px">${t('list.unassigned')}</div>` + loose.map(sessionRow).join('');
    if (S.ui.loading) return Array.from({ length: 6 }, () => `<div class="sk-skel-row"><span class="sk-skel"></span><span class="sk-skel" style="width:64%"></span></div>`).join('');
    if (!total) return `<div class="sk-list__empty">${q ? t('list.noMatch') : t('list.empty') + '<br>' + t('list.emptyDesc')}</div>`;
    return rows;
  }

  function side() {
    return `<aside class="sk-list" aria-label="${esc(t('list.label'))}">
      <div class="sk-list__head"><div class="sk-list__brand">StartZero</div><button class="sk-iconbtn" data-act="toggle-search" aria-expanded="${S.ui.search}" ${tip(t('list.search'))}>${ic('search')}</button><button class="sk-iconbtn" data-act="toggle-sidebar" ${tip(t('list.collapse'))}>${ic('panel')}</button></div>
      <button class="sk-new" data-act="new-session">${ic('new')}${t('list.new')}</button>
      ${S.ui.search ? `<div class="sk-search--side">${ic('search')}<input class="sk-input" data-model="listQuery" value="${esc(S.listQuery)}" placeholder="${esc(t('list.searchPlaceholder'))}" aria-label="${esc(t('list.search'))}"></div>` : ''}
      <div class="sk-list__body">${listBody()}</div></aside>`;
  }

  /* ---------- 对话流 ---------- */
  function thread(s) {
    const from = s.forkFrom ? SK.session(s.forkFrom) : null;
    let html = s.fork && from ? `<div class="sk-branchmark">${ic('branch')}<span>${t('chat.forkedFrom', { name: from.title })}</span></div>` : '';
    let open = false;
    s.turns.forEach((it, i) => {
      if (!open) { html += '<div class="sk-turn">'; open = true; }
      else if (it.t === 'user') html += '</div><div class="sk-turn">';
      html += item(it, s, i);
    });
    if (open) html += '</div>';
    return html + `<button class="sk-jump" data-act="jump" ${tip(t('chat.jump'))}>${ic('down')}</button>`;
  }

  function item(it, s, i) {
    if (it.t === 'user') return userHtml(it);
    if (it.t === 'run') {
      if (it.status !== 'done') return runHtml(it);
      const next = s.turns[i + 1];
      return processHtml(it, next && next.t === 'answer' ? next.usage : null);
    }
    if (it.t === 'ask') return askHtml(it);
    if (it.t === 'answer') return answerHtml(it);
    return '';
  }

  const SUPP = { pending: ['supp.pending', true], applied: ['supp.applied', false], unused: ['supp.unused', true], unknown: ['supp.unknown', false] };
  function userHtml(u) {
    if (S.ui.edit === u.id) {
      return `<div class="sk-user"><div class="sk-bubble sk-bubble--edit"><textarea class="sk-input" id="edit-box" rows="3" data-model="editText" aria-label="${esc(t('chat.edit'))}">${esc(S.ui.editText)}</textarea>
        <div class="sk-bubble__acts"><span class="sk-hint">${t('chat.editHint')}</span><span class="sk-spacer"></span>${btn('edit-cancel', t('common.cancel'), 'sk-btn--ghost sk-btn--sm')}${btn('edit-save', t('chat.editSave'), 'sk-btn--primary sk-btn--sm', u.id)}</div></div></div>`;
    }
    const acts = `<div class="sk-actions"><button class="sk-iconbtn" data-act="copy-msg" data-id="${u.id}" ${tip(t('chat.copy'))}>${ic('copy')}</button><button class="sk-iconbtn" data-act="edit-msg" data-id="${u.id}" ${tip(t('chat.edit'))}>${ic('pencil')}</button></div>`;
    const sp = u.supp ? `<div class="sk-supp"><span>${t(SUPP[u.supp.state][0])}</span>${SUPP[u.supp.state][1] ? `<button class="sk-link" data-act="takeback" data-id="${u.id}">${t('supp.takeback')}</button>` : ''}</div>` : '';
    return `<div class="sk-user"><div class="sk-bubble">${rich(u.text)}</div>${acts}${sp}</div>`;
  }

  const RUN_END = { stopped: ['stop', ''], failed: ['alert', 'warn'], cancelled: ['stop', ''], superseded: ['branch', ''] };
  function runHtml(r) {
    const el = r.elapsed || 0;
    if (r.status === 'running') {
      return `<div class="sk-run">${ic('loader', 'sk-spin')}<span class="sk-run__label is-live">${esc(t('stage.' + r.stage))}</span><span class="sk-run__meta" data-run="${r.id}">${t('run.elapsed', { time: SK.fmtClock(el) })}</span>${r.attempt > 1 ? `<span class="sk-run__meta">${t('run.attempt', { n: r.attempt })}</span>` : ''}<span class="sk-spacer"></span>${btn('stop-run', t('run.stop'), 'sk-btn--ghost', r.id)}</div>`;
    }
    if (r.status === 'waiting') {
      return `<div class="sk-run is-waiting">${ic('clock')}<span class="sk-run__label">${t('run.waiting')}</span><span class="sk-run__meta" data-wait="${r.id}">${t('run.waited', { dur: SK.fmtDur(r.wait || 0) })}</span></div>`;
    }
    if (r.status === 'queued') {
      return `<div class="sk-run">${ic('queue')}<span class="sk-run__label">${t('stage.queued')}</span><span class="sk-run__meta">${t('run.queuePos', { n: r.pos || 2, k: (r.pos || 2) - 1 })}</span></div>`;
    }
    const [icon, color] = RUN_END[r.status] || ['stop', ''];
    const meta = r.status === 'stopped' ? t(r.kept ? 'run.kept' : 'run.noneKept', { n: r.kept || 0 })
      : r.status === 'failed' ? `${t('reason.' + r.reason)} · ${t('run.elapsedShort', { time: SK.fmtClock(el) })}`
      : r.status === 'cancelled' ? t('run.noneKept')
      : t('run.supersededMeta');
    const acts = r.status === 'superseded' ? btn('goto-newer', t('run.gotoNewer'), 'sk-btn--ghost sk-btn--sm')
      : (r.status === 'stopped' && r.kept ? btn('view-results', t('run.viewResults'), 'sk-btn--ghost sk-btn--sm', r.id) : '') + btn('redo-run', t('run.redo'), 'sk-btn--ghost sk-btn--sm', r.id);
    return `<div class="sk-run"${color ? ` style="color:var(--${color})"` : ''}>${ic(icon)}<span class="sk-run__label">${t('run.' + r.status)}</span><span class="sk-run__meta">${meta}</span><span class="sk-spacer"></span>${acts}</div>`;
  }

  const STEP_ICON = { done: 'check', wait: 'clock', failed: 'alert' };
  const usageText = (u) => t('answer.usageLine', { calls: u.calls, input: u.input, output: u.unknown ? t('common.unknown') : u.output });
  function processHtml(r, usage) {
    const isOpen = SK.open.process.has(r.id);
    const failed = r.steps.filter((x) => x.state === 'failed').length;
    const label = t(r.direct ? 'chat.processDirect' : 'chat.process', { dur: SK.fmtDur(r.dur) });
    const steps = r.steps.map((x) => `<div class="sk-step sk-step--${x.state}">${ic(STEP_ICON[x.state])}<span class="sk-step__name">${esc(t('stage.' + x.name))}</span><span class="sk-step__detail">${esc(x.detail)}${x.fail ? ` · <span class="sk-step__fail">${esc(x.fail)}</span>` : ''}</span><span class="sk-step__time">${x.time}</span></div>`).join('');
    const use = usage ? `<div class="sk-step sk-step--usage">${ic('activity')}<span class="sk-step__name">${t('answer.usage')}</span><span class="sk-step__detail">${usageText(usage)}</span>${needDetail(usage) ? btn('usage', t('answer.usageDetail'), 'sk-btn--ghost sk-btn--sm', r.id) : '<span></span>'}</div>` : '';
    return `<div class="sk-process${isOpen ? ' is-open' : ''}"><button class="sk-process__btn" data-act="toggle-process" data-id="${r.id}" aria-expanded="${isOpen}">${ic('chev-r')}${label}${failed ? `<span class="sk-process__flag">${t('chat.processFailed', { n: failed })}</span>` : ''}</button></div><div class="sk-steps">${steps}${use}</div>`;
  }
  const needDetail = (u) => !!(u.detail || u.unknown);

  /* ---------- 正式答复 ---------- */
  const ITEM = { ok: ['check', 'ok'], gap: ['triangle', 'warn'], missing: ['alert', 'err'], unknown: ['unknown', 'unknown'] };
  function deliveryText(a) {
    if (a.delivery === 'full') return t('answer.deliveryFull', { n: a.asked });
    if (a.delivery === 'partial') return t('answer.deliveryPartial', { n: a.asked, m: a.delivered });
    if (a.delivery === 'none') return t('answer.deliveryNone');
    return t('answer.deliveryUnknown');
  }
  function sourceLine(a) {
    if (!a.source) return '';
    const files = a.source.files.map((f) => {
      const file = SK.file(f.fid);
      if (!file) return '';
      const newer = file.kind !== 'db' && file.current && file.current > f.v;
      return `${esc(file.name)} · v${f.v}${f.sheet ? ` · ${esc(f.sheet)}` : ''}${newer ? ` <span class="sk-source-note">${t('answer.oldVersion', { used: f.v, cur: file.current })} <button class="sk-link" data-act="use-newer" data-id="${f.fid}">${t('answer.useNewer')}</button></span>` : ''}`;
    }).filter(Boolean).join('　＋');
    return `<p class="sk-source-line">${esc(a.source.text)}${files ? '　·　' + t('answer.sourceWord') + files : ''}</p>`;
  }

  /** 柱状图：与设计方向样张同一套几何，柱高按纵轴刻度换算 */
  function chartSvg(c) {
    const n = c.values.length;
    const slot = (632 - 28) / n;
    const k = 156 / c.max;
    const cx = (i) => (28 + slot * i + slot / 2).toFixed(1);
    const bars = c.values.map((v, i) => { const h = v * k; return `<rect x="${(28 + slot * i + (slot - 64) / 2).toFixed(1)}" y="${(168.5 - h).toFixed(1)}" width="64" height="${h.toFixed(1)}" rx="3" fill="var(${i === n - 1 ? '--chart-1' : '--chart-1-soft'})"/>`; }).join('');
    const vals = c.values.map((v, i) => `<text x="${cx(i)}" y="${(168.5 - v * k - 6).toFixed(1)}">${v}</text>`).join('');
    const labels = c.labels.map((s, i) => `<text x="${cx(i)}" y="187">${esc(s)}</text>`).join('');
    const grid = c.ticks.map((v) => `<line class="${v === 0 ? 'sk-plot__axis' : 'sk-plot__grid'}" x1="28" x2="632" y1="${(168.5 - v * k + 0.5).toFixed(1)}" y2="${(168.5 - v * k + 0.5).toFixed(1)}"/>`).join('');
    const ticks = c.ticks.map((v) => `<text x="20" y="${(172.5 - v * k).toFixed(1)}" text-anchor="end">${v}</text>`).join('');
    return `<svg class="sk-plot" viewBox="0 0 640 196" role="img" aria-label="${esc(c.title)}">${grid}<g>${bars}</g><g text-anchor="middle" fill="var(--text)">${vals}</g><g text-anchor="middle">${labels}</g>${ticks}</svg>`;
  }
  const dlBtn = (name, fmt) => `<button class="sk-btn sk-btn--ghost sk-btn--sm" data-act="dl" data-id="${esc(name)}" data-v="${esc(fmt)}">${ic('download', 'ic-14')}${esc(fmt)}</button>`;

  function badgeCell(text) {
    const kind = /已交付/.test(text) ? 'ok' : /未读取|失败|未交付/.test(text) ? 'warn' : '';
    return `<span class="sk-badge${kind ? ' sk-badge--' + kind : ''}">${esc(text)}</span>`;
  }
  function blockHtml(b) {
    if (b.k === 'p') return `<p>${rich(b.text)}</p>`;
    if (b.k === 'list') return `<ul>${b.items.map((x) => `<li>${rich(x)}</li>`).join('')}</ul>`;
    if (b.k === 'code') return `<pre class="sk-answer__pre"><code>${esc(b.text)}</code></pre>`;
    if (b.k === 'value') return `<div class="sk-block sk-value"><span class="sk-value__label">${esc(b.label)}</span><span class="sk-value__num">${esc(b.value)}</span><span class="sk-value__unit">${esc(b.unit)}</span><span class="sk-value__scope">${esc(b.scope)}</span></div>`;
    if (b.k === 'chart') {
      return `<div class="sk-block"><div class="sk-chart"><div class="sk-chart__head"><span class="sk-chart__title">${esc(b.title)}</span><span class="sk-chart__sub">${esc(b.sub)}</span></div>${chartSvg(b)}<div class="sk-chart__foot">${ic('info', 'ic-13')}${esc(b.foot)}<span class="sk-spacer"></span>${btn('view-base', t('answer.viewBase'), 'sk-btn--ghost sk-btn--sm', b.id)}${btn('expand-chart', t('answer.expandChart'), 'sk-btn--ghost sk-btn--sm', b.id)}<span class="sk-dlgroup">${b.downloads.map((f) => dlBtn(b.title, f)).join('')}</span></div></div></div>`;
    }
    if (b.k === 'table') {
      const all = S.ui.tableAll === b.id;
      const rows = all ? b.rows : b.rows.slice(0, 5);
      const body = rows.map((r) => `<tr>${r.map((c, i) => {
        const isBadge = b.statusCol && i === r.length - 1;
        return `<td${i > 0 && !b.statusCol ? ' class="num"' : ''}>${isBadge ? badgeCell(c) : esc(c)}</td>`;
      }).join('')}</tr>`).join('');
      return `<div class="sk-block"><div class="sk-table-wrap"><table class="sk-table sk-table--answer"><thead><tr>${b.head.map((h, i) => `<th${i > 0 && !b.statusCol ? ' class="num"' : ''}>${esc(h)}</th>`).join('')}</tr></thead><tbody>${body}</tbody></table></div>
        <div class="sk-table__foot"><span>${t('answer.tableCount', { n: b.count, scope: b.scope })}</span><span class="sk-spacer"></span>${b.rows.length > 5 ? btn('toggle-table', t(all ? 'answer.hideData' : 'answer.viewAll', { n: b.rows.length }), 'sk-btn--ghost sk-btn--sm', b.id) : ''}<span class="sk-dlgroup">${b.downloads.map((f) => dlBtn(b.id, f)).join('')}</span></div></div>`;
    }
    return '';
  }

  function answerHtml(a) {
    const chips = [`<span class="sk-badge sk-badge--${a.review === 'passed' ? 'ok' : a.review === 'failed' ? 'warn' : ''}">${ic(a.review === 'direct' ? 'check-c' : a.review === 'failed' ? 'alert' : 'shield')}${t('review.' + a.review)}</span>`];
    if (a.asked) chips.push(`<span class="sk-badge sk-badge--outline">${deliveryText(a)}</span>`);
    if (a.revoked) chips.push(`<span class="sk-badge sk-badge--warn">${ic('ban')}${t('answer.partialUnreadable')}</span>`);
    const evOpen = SK.open.evidence.has(a.id);
    const ev = a.evidence ? `<button class="sk-evidence-trigger${evOpen ? ' is-open' : ''}" data-act="toggle-evidence" data-id="${a.id}" aria-expanded="${evOpen}">${ic('chev-r')}${esc(a.evidence.trigger)}</button><div class="sk-evidence"><dl>${a.evidence.rows.map(([dt, dd]) => `<dt>${esc(dt)}</dt><dd${dd && dd.mono ? ' class="sk-mono"' : ''}>${esc(dd && dd.mono ? dd.mono : dd)}</dd>`).join('')}</dl>${a.evidence.more ? `<button class="sk-link" data-act="ev-more" style="margin-top:8px">${t('answer.loadMore')}</button>` : ''}<div class="sk-hint" style="margin-top:8px">${t('answer.evidenceHint')}</div></div>` : '';
    const files = a.files && a.files.length ? `<div class="sk-block"><div class="sk-files">${a.files.map((f) => f.fmts.map((x) => (x.ok
      ? `<button class="sk-file" data-act="dl" data-id="${esc(f.name)}" data-v="${esc(x.fmt)}">${ic(f.icon)}<span>${esc(f.name)}</span><span class="sk-file__fmt">${esc(x.fmt)}</span>${ic('download')}</button>`
      : `<span class="sk-file sk-file--off" data-tip="${esc(t('answer.noDownloadWhy', { why: x.why }))}" aria-disabled="true">${ic('x')}<span>${esc(f.name)}</span><span class="sk-file__fmt">${esc(x.fmt)} · ${t('answer.noDownload')}</span></span>`)).join('')).join('')}</div></div>` : '';
    const items = a.items ? `<div class="sk-block"><div class="sk-delivery" id="items-${a.id}"><div class="sk-delivery__head"><span style="font-weight:500">${t('answer.itemsTitle')}</span><span class="sk-hint">${t('answer.itemsHint', { n: a.asked, m: a.delivered })}</span></div><div class="sk-delivery__list">${a.items.map((x) => { const [i2, c2] = ITEM[x.state]; return `<div class="sk-ditem sk-ditem--${c2}">${ic(i2)}<span class="sk-ditem__name">${esc(x.name)}</span><span class="sk-ditem__why">${esc(x.why)}</span></div>`; }).join('')}</div></div></div>` : '';
    return `<div class="sk-answer">
      <div class="sk-answer__meta">${chips.join('')}</div>
      <p class="sk-lead">${esc(a.lead)}</p>
      ${sourceLine(a)}
      ${a.body.map(blockHtml).join('')}
      ${a.note ? `<div class="sk-block"><div class="sk-note">${ic('info')}<div><b>${esc(a.note.title)}</b>　${esc(a.note.text)}</div></div></div>` : ''}
      ${items}${a.revoked ? `<div class="sk-block"><div class="sk-revoked">${ic('ban')}${esc(a.revoked)}</div></div>` : ''}
      ${ev}${files}</div>
      <div class="sk-actions"><button class="sk-iconbtn" data-act="copy-answer" data-id="${a.id}" ${tip(t('chat.copyAnswer'))}>${ic('copy')}</button><button class="sk-iconbtn" data-act="branch-answer" data-id="${a.id}" ${tip(t('chat.branch'))}>${ic('branch')}</button><button class="sk-iconbtn" data-act="answer-more" data-id="${a.id}" ${tip(t('common.more'))}>${ic('more')}</button><span class="sk-time">${esc(a.time)}</span></div>`;
  }

  /* ---------- 提问卡 ---------- */
  const answerText = (q, a) => {
    if (!a || a.skipped) return null;
    const text = (a.text || '').trim();
    if (q.type === 'text') return text || null;
    if (q.type === 'single') return a.opt === 'other' ? (text || null) : (typeof a.opt === 'number' ? q.options[a.opt].label : null);
    const picks = (a.opts || []).map((x) => q.options[x].label);
    return [picks.join('、'), text ? `“${text}”` : ''].filter(Boolean).join(' · ') || null;
  };
  const valid = (q, a) => !!a && !a.skipped && (q.type === 'text' ? !!(a.text || '').trim()
    : q.type === 'single' ? (a.opt === 'other' ? !!(a.text || '').trim() : typeof a.opt === 'number')
    : ((a.opts || []).length > 0 || !!(a.text || '').trim()));

  function askHtml(k) {
    if (k.status === 'submitted') return askDone(k);
    if (k.status === 'invalid') return askInvalid(k);
    const n = k.questions.length;
    const i = Math.min(k.step, n - 1);
    const q = k.questions[i];
    const a = k.answers[i] || (k.answers[i] = {});
    const name = `ask-${k.id}-${i}`;
    const opt = (oi, label, sub, checked, type) => `<label class="sk-opt"><input class="sk-opt__in" type="${type}" name="${name}${type === 'checkbox' ? '-' + oi : ''}" data-change="ask-check" data-k="${k.id}" data-i="${i}" data-o="${oi}"${checked ? ' checked' : ''}><span class="sk-${type === 'radio' ? 'radio' : 'check'}">${type === 'checkbox' ? ic('check') : ''}</span><span class="sk-opt__body">${esc(label)}${sub ? `<span class="sk-opt__sub">${esc(sub)}</span>` : ''}</span></label>`;
    let body = '';
    if (q.type === 'text') {
      body = `<textarea class="sk-input" data-model="ask-text" data-k="${k.id}" data-i="${i}" data-o="text" aria-label="${esc(t('ask.textLabel'))}" style="min-height:116px">${esc(a.text || '')}</textarea>`;
    } else if (q.type === 'single') {
      body = q.options.map((o, oi) => opt(oi, o.label, o.sub, a.opt === oi, 'radio')).join('');
      body += opt('other', t('ask.other'), '', a.opt === 'other', 'radio');
      if (a.opt === 'other') body += `<div class="sk-ask__extra"><input class="sk-input" data-model="ask-text" data-k="${k.id}" data-i="${i}" data-o="other" value="${esc(a.text || '')}" aria-label="${esc(t('ask.otherLabel'))}" placeholder="${esc(t('ask.otherLabel'))}"></div>`;
    } else {
      body = q.options.map((o, oi) => opt(oi, o.label, o.sub, (a.opts || []).includes(oi), 'checkbox')).join('');
      if (q.extra) body += `<div class="sk-ask__extra"><label>${esc(t('ask.extra'))}</label><input class="sk-input" data-model="ask-text" data-k="${k.id}" data-i="${i}" data-o="extra" value="${esc(a.text || '')}" aria-label="${esc(t('ask.extra'))}"></div>`;
    }
    const dots = n > 1 ? `<span class="sk-ask__step"><span class="sk-ask__dots">${k.questions.map((x, di) => `<i class="${di < i ? 'is-done' : di === i ? 'is-on' : ''}"></i>`).join('')}</span>${t('ask.step', { a: i + 1, b: n })}</span>` : '';
    const last = i === n - 1;
    return `<div class="sk-ask" id="ask-${k.id}">
      <div class="sk-ask__head">${ic('help')}${t('ask.need')}${dots}</div>
      <h3 class="sk-ask__q">${esc(q.q)}</h3><p class="sk-ask__why">${esc(q.why)}</p>
      ${body}
      ${a.error ? `<div class="sk-ask__err">${ic('alert')}${esc(t('ask.err'))}</div>` : ''}
      <div class="sk-ask__foot">${btn('ask-skip', t('ask.skip'), 'sk-btn--ghost', k.id)}<span class="sk-spacer"></span>${k.budget ? `<span class="sk-ask__meta">${t('ask.meta', k.budget)}</span>` : ''}${i > 0 ? btn('ask-prev', t('ask.prev'), 'sk-btn--ghost', k.id) : ''}${btn(last ? 'ask-submit' : 'ask-next', t(last ? 'ask.submit' : 'ask.next'), 'sk-btn--primary', k.id, ` data-i="${i}"`)}</div>
      <p class="sk-hint" style="margin-top:10px">${t('ask.hint')}</p></div>`;
  }

  function askDone(k) {
    const on = SK.open.ask.has(k.id);
    const recall = k.questions.map((q, i) => `<div><b>${esc(q.q)}</b>　${esc(answerText(q, k.answers[i]) || t('ask.skipped'))}</div>`).join('');
    return `<div class="sk-ask sk-ask--done${on ? ' is-open' : ''}" id="ask-${k.id}">${ic('check-c')}<span><b>${t('ask.done')}</b>　${k.summary.map(esc).join(' · ')}</span><button class="sk-iconbtn" data-act="toggle-ask-done" data-id="${k.id}" aria-expanded="${on}" ${tip(t('ask.expand'))}>${ic('chev-d')}</button><div class="sk-ask__recall">${recall}</div></div>`;
  }
  /** 失效卡按原因分别说明：换版、撤权、过期、取消、重复提交 */
  function askInvalid(k) {
    const box = (cls, icon, text, acts = '') => `<div class="sk-ask" style="padding-top:12px;padding-bottom:12px"><div class="sk-ask__invalid${cls}">${ic(icon)}<span>${text}</span></div>${acts ? `<div class="sk-ask__foot" style="margin-top:10px"><span class="sk-spacer"></span>${acts}</div>` : ''}</div>`;
    if (k.reason === 'source_changed') return box('', 'triangle', esc(t('ask.invalidChanged', { a: k.oldVersion, b: k.newVersion })), btn('ask-continue', t('ask.continueCurrent'), 'sk-btn--secondary sk-btn--sm', k.id));
    if (k.reason === 'revoked') return box('', 'ban', esc(t('ask.invalidRevoked')));
    if (k.reason === 'expired') return box('', 'clock', esc(t('ask.invalidExpired')));
    if (k.reason === 'cancelled') return box('', 'stop', esc(t('ask.invalidCancelled')));
    return box(' sk-ask__invalid--info', 'info', esc(t('ask.invalidDup')) + `<b>${esc(k.dupText)}</b>` + esc(t('ask.dupNoEffect')), btn('ask-dup-ok', t('common.ok'), 'sk-btn--ghost sk-btn--sm', k.id));
  }
  function rerenderAsk(k) {
    const n = document.getElementById('ask-' + k.id);
    if (n) n.outerHTML = askHtml(k);
    else rerender();
  }

  /* ---------- 画布 ---------- */
  function bannerHtml() {
    if (S.ui.offline === 'reconnecting') return `<div class="sk-banner">${ic('offline')}<span>${t('notice.offline')} ${t('notice.offlineImpact')}</span>${btn('reconnect', t('common.retry'), 'sk-btn--secondary sk-btn--sm')}</div>`;
    if (S.ui.noModel) return `<div class="sk-banner">${ic('alert')}<span>${t('notice.noModel')}</span>${btn('goto-model', t('notice.noModelAct'), 'sk-btn--secondary sk-btn--sm')}</div>`;
    return '';
  }

  /** 输入区附近的状态提示：取消、失败、等待确认、未知在途、部分交付 */
  function composerNotice(s) {
    if (!s || S.ui.dimiss.has('n-' + s.id)) return '';
    const r = lastRun(s);
    const last = s.turns[s.turns.length - 1];
    const a = last && last.t === 'answer' ? last : null;
    let n = null;
    if (S.ui.unknown && r && r.status === 'running') n = { k: 'warn', icon: 'offline', html: `<b>${t('notice.unknownTitle')}</b> ${t('notice.unknownBody')}`, acts: [btn('dismiss-notice', t('common.ok'), 'sk-btn--secondary sk-btn--sm', s.id)] };
    else if (r && r.status === 'failed') n = { k: 'err', icon: 'alert', html: `<b>${t('notice.failedTitle')}</b> ${t('reason.' + r.reason)}。${t('run.noneKept')}`, acts: [btn('redo-run', t('run.redo'), 'sk-btn--secondary sk-btn--sm', r.id)] };
    else if (r && (r.status === 'stopped' || r.status === 'cancelled')) n = { k: 'warn', icon: 'stop', html: `<b>${t('notice.stoppedTitle', { state: t('run.' + r.status) })}</b> ${r.kept ? t('run.kept', { n: r.kept }) : t('run.noneKept')}`, acts: [r.kept ? btn('view-results', t('run.viewResults'), 'sk-btn--secondary sk-btn--sm', r.id) : '', btn('dismiss-notice', t('common.ok'), 'sk-btn--ghost sk-btn--sm', s.id)] };
    else if (r && r.status === 'waiting') n = { k: 'info', icon: 'clock', html: t('notice.waitingBody'), acts: [btn('goto-ask', t('notice.gotoAsk'), 'sk-btn--secondary sk-btn--sm')] };
    else if (a && a.delivery !== 'full') n = { k: 'info', icon: 'info', html: t('notice.partialBody', { n: a.asked, m: a.delivered, d: t('answer.deliveryWord.' + a.delivery) }), acts: [a.items ? btn('goto-items', t('notice.viewGaps'), 'sk-btn--secondary sk-btn--sm', a.id) : '', btn('dismiss-notice', t('common.ok'), 'sk-btn--ghost sk-btn--sm', s.id)] };
    return n ? `<div class="sk-notice sk-notice--${n.k}" style="margin-bottom:8px" role="status">${ic(n.icon)}<div>${n.html}</div><div class="sk-notice__acts">${n.acts.join('')}</div></div>` : '';
  }

  function queueHtml(s) {
    const edit = (q) => `<div class="sk-queue__item is-editing"><input class="sk-input" data-model="queueText" value="${esc(S.ui.queueText)}" aria-label="${esc(t('queue.edit'))}">${btn('queue-save', t('common.save'), 'sk-btn--primary sk-btn--sm', q.id)}${btn('queue-cancel', t('common.cancel'), 'sk-btn--ghost sk-btn--sm', q.id)}</div>`;
    const row = (q, i) => q.state === 'held'
      ? `<div class="sk-queue__item"><span class="sk-queue__text">${esc(q.text)}</span><span class="sk-queue__state sk-queue__state--held">${t('queue.held')}</span>${btn('queue-confirm', t('queue.confirm'), 'sk-btn--secondary sk-btn--sm', q.id)}${btn('queue-remove', t('queue.remove'), 'sk-btn--ghost sk-btn--sm', q.id)}</div>`
      : `<div class="sk-queue__item"><span class="sk-queue__text">${esc(q.text)}</span><span class="sk-queue__state">${t('queue.pos', { n: i + 1 })}</span>${btn('queue-edit', t('queue.edit'), 'sk-btn--ghost sk-btn--sm', q.id)}${btn('queue-remove', t('queue.remove'), 'sk-btn--ghost sk-btn--sm', q.id)}${btn('queue-now', t('queue.sendNow'), 'sk-btn--secondary sk-btn--sm', q.id)}</div>`;
    const items = s.queue.map((q, i) => (S.ui.queueEdit === q.id ? edit(q) : row(q, i))).join('');
    return `<div class="sk-queue"><div class="sk-queue__label">${ic('queue')}${t('queue.label')}</div>${items}</div>`;
  }

  function composer(s) {
    const src = s ? s.draftSources : S.newSources;
    const chips = src.map((f, i) => { const file = SK.file(f.fid); return `<span class="sk-srcchip">${ic(file.kind === 'db' ? 'db' : 'file-grid')}<b>${esc(file.name)}</b>· v${f.v}${f.sheet ? ` · ${esc(f.sheet)}` : ''}<button class="sk-srcchip__x" data-act="drop-source" data-i="${i}" ${tip(t('composer.removeSource'))}>${ic('x', 'ic-12')}</button></span>`; }).join('');
    const run = s && isRunning(s);
    const mode = S.prefs.sendMode === 'supplement' ? t('mode.supplement') : t('mode.next');
    const ok = SK.canSend() && !S.ui.noModel && S.ui.offline !== 'dead';
    return `<div class="sk-compose-wrap"><div class="sk-compose-inner">${composerNotice(s)}${s && s.queue.length ? queueHtml(s) : ''}
      <div class="sk-composer"><textarea class="sk-composer__text" id="draft" rows="1" data-model="draft" placeholder="${esc(t('composer.placeholder'))}" aria-label="${esc(t('composer.label'))}">${esc((s ? s.draft : S.newDraft) || '')}</textarea>
      <div class="sk-composer__bar"><button class="sk-iconbtn" data-act="plus" aria-haspopup="menu" ${tip(t('composer.add'))}>${ic('plus')}</button>${chips}<span class="sk-spacer"></span>${run ? `<button class="sk-mode" data-act="mode" aria-haspopup="menu">${mode}${ic('chev-d')}</button>` : ''}<button class="sk-send${ok ? '' : ' is-off'}" data-act="send" aria-disabled="${ok ? 'false' : 'true'}" data-tip="${esc(S.ui.noModel ? t('composer.sendNoModel') : ok ? t(run ? 'composer.sendSupplement' : 'composer.send') : t('composer.sendEmpty'))}">${ic('up')}</button></div></div></div></div>`;
  }

  function main() {
    if (S.ui.offline === 'dead') return `<div class="sk-state"><div class="sk-state__icon">${ic('lock')}</div><div class="sk-state__title">${t('notice.deadTitle')}</div><div class="sk-state__desc">${t('notice.deadBody')}</div>${btn('reconnect', t('notice.deadRetry'), 'sk-btn--secondary')}</div>`;
    const s = SK.cur();
    const proj = s && s.project ? SK.project(s.project) : null;
    const n = s ? SK.sources(s).length : 0;
    const head = `${bannerHtml()}<header class="sk-head">${proj ? `<span>${esc(proj.name)}</span><span class="sk-sep">/</span>` : ''}<span class="sk-head__title">${esc(s ? s.title : t('chat.newTitle'))}</span><span class="sk-spacer"></span>${s && n ? `<button class="sk-chip sk-chip--btn" data-act="sources" aria-haspopup="dialog">${ic('paperclip')}${t('chat.sources', { n })}</button>` : ''}${s ? `<button class="sk-iconbtn" data-act="session-menu" data-id="${s.id}" ${tip(t('common.more'))}>${ic('more')}</button>` : ''}</header>`;
    return head + `<div class="sk-scroll" id="thread"><div class="sk-col${s ? '' : ' sk-empty'}">${s ? thread(s) : emptyHtml()}</div></div>` + composer(s);
  }

  function emptyHtml() {
    if (DATA.sessions.length === 0) return `<div class="sk-state"><div class="sk-state__icon">${ic('inbox')}</div><div class="sk-state__title">${t('chat.noneTitle')}</div><div class="sk-state__desc">${t('chat.noneDesc')}</div></div>`;
    return `<div class="sk-empty__mark">${ic('logo')}</div><div class="sk-empty__title">${t('chat.emptyTitle')}</div><div class="sk-empty__desc">${t('chat.emptyDesc')}</div><div class="sk-suggest"><button class="sk-suggest__btn" data-act="plus-upload">${ic('upload')}${t('chat.suggestUpload')}</button><button class="sk-suggest__btn" data-act="plus-space">${ic('folder')}${t('chat.suggestSpace')}</button><button class="sk-suggest__btn" data-act="suggest-ask">${ic('help')}${t('chat.suggestAsk')}</button></div>`;
  }

  /* ---------- 模拟运行 ---------- */
  const STAGE_AT = [['process', 0], ['compute', 16], ['review', 36]];
  let tick = null;
  const stageOf = (r) => { let st = 'process'; for (const [k, at] of STAGE_AT) { if (r.elapsed >= at && !(r.direct && k === 'review')) st = k; } return st; };
  function cloneAnswer(kind) {
    const a = JSON.parse(JSON.stringify(DATA.canned[kind] || DATA.canned.full));
    a.id = 'a' + ++DATA.seq;
    a.time = clock();
    return a;
  }
  function beginRun(s, opts = {}) {
    const r = { t: 'run', id: 'r' + ++DATA.seq, status: 'running', stage: 'process', elapsed: 0, attempt: opts.attempt || 1, direct: !!opts.direct, finishAt: opts.direct ? 34 : 62, kind: opts.kind || 'full', ask: !!opts.ask, asked: false };
    if (opts.at != null) s.turns.splice(opts.at, 0, r); else s.turns.push(r);
    SK.render();
    SK.refreshSend();
    if (S.view === 'chat' && S.sessionId === s.id) { const sc = document.getElementById('thread'); if (sc) sc.scrollTop = sc.scrollHeight; }
    return r;
  }
  function finishRun(s, r) {
    r.status = 'done';
    r.dur = r.elapsed;
    const steps = [{ name: 'queued', detail: '', time: '0:01', state: 'done' }, { name: 'process', detail: '读取来源与列名', time: SK.fmtClock(Math.min(15, r.dur)), state: 'done' }];
    if (r.elapsed >= 16) steps.push({ name: 'compute', detail: 'describe.numeric@1', time: SK.fmtClock(Math.min(20, Math.max(1, r.dur - 16))), state: 'done' });
    if (r.asked) steps.push({ name: 'wait', detail: '你已提交确认', time: SK.fmtClock(r.wait || 0), state: 'wait' });
    if (!r.direct && r.elapsed >= 36) steps.push({ name: 'review', detail: '一次审核', time: '0:09', state: 'done' });
    steps.push({ name: 'done', detail: '正式答复已提交', time: '0:02', state: 'done' });
    r.steps = steps;
    s.turns.push(cloneAnswer(r.kind));
    if (!(S.view === 'chat' && S.sessionId === s.id)) s.unread = true;
    SK.render();
    if (s.queue.length) SK.later(() => dispatchQueue(s), 900);
  }
  /** 停止：已发出的补充里尚未送入模型的变为「未生效」，可取回 */
  function stopRun(s, r, status = 'stopped') {
    r.status = status;
    r.reason = 'cancelled';
    r.kept = r.elapsed >= 36 ? 1 : 0;
    for (const it of s.turns) if (it.t === 'user' && it.req === r.id && it.supp && it.supp.state === 'pending') it.supp.state = 'unused';
  }
  function dispatchQueue(s) {
    const q = s.queue.shift();
    if (!q) return;
    if (q.state === 'held') { SK.toast(t('queue.heldReady')); s.queue.unshift(q); SK.render(); return; }
    sendText(s, q.text, { kind: /导出|下载|单独/.test(q.text) ? 'export' : 'full' });
  }
  function sendText(s, text, opts = {}) {
    const prev = lastRun(s);
    const live = prev && prev.status === 'running';
    const u = { t: 'user', id: 'u' + ++DATA.seq, text, time: clock() };
    if (live) { u.supp = { state: 'pending' }; u.req = prev.id; s.turns.push(u); SK.render(); return null; }
    s.turns.push(u);
    const r = beginRun(s, { kind: opts.kind, ask: opts.ask, direct: s.sources.length === 0 && !opts.kind });
    u.req = r.id;
    return r;
  }

  /** 发送：空闲时新请求；运行中按作用方式补充本轮或排到下一轮；审核中转为待处理输入 */
  function send() {
    const cur = SK.cur();
    const text = ((cur ? cur.draft : S.newDraft) || '').trim();
    const srcs = (cur ? cur.draftSources : S.newSources) || [];
    if ((!text && !srcs.length) || S.ui.noModel || S.ui.offline === 'dead') return;
    let s = cur;
    if (!s) {
      s = { id: 's' + ++DATA.seq, title: text.slice(0, 18) || t('chat.newTitle'), project: null, unread: false, fork: false, sources: [], turns: [], queue: [], draft: '', draftSources: [], mode: 'supplement' };
      DATA.sessions.push(s);
      S.sessionId = s.id;
      history.replaceState(null, '', '#/s/' + s.id);
      S.newDraft = ''; S.newSources = [];
    } else {
      s.draft = '';
      s.draftSources = [];
    }
    for (const f of srcs) if (!s.sources.some((x) => x.fid === f.fid && x.v === f.v)) s.sources.push({ fid: f.fid, v: f.v, sheet: f.sheet });
    const kind = /导出|下载|单独/.test(text) ? 'export' : /退款/.test(text) ? 'partial' : 'full';
    const ask = S.ui.forceAsk || /口径/.test(text);
    S.ui.forceAsk = false;
    const r = lastRun(s);
    if (r && r.status === 'running') {
      const review = r.stage === 'review';
      if (S.prefs.sendMode === 'next' || review) {
        s.queue.push({ id: 'q' + ++DATA.seq, text, state: review ? 'held' : 'queued' });
        SK.toast(t(review ? 'toast.queuedHeld' : 'toast.queuedNext'), { icon: 'queue' });
      } else {
        s.turns.push({ t: 'user', id: 'u' + ++DATA.seq, text, time: clock(), supp: { state: 'pending' }, req: r.id });
        SK.toast(t('toast.supplement'), { icon: 'check-c' });
      }
    } else if (r && r.status === 'waiting') {
      s.queue.push({ id: 'q' + ++DATA.seq, text, state: 'queued' });
      SK.toast(t('toast.queuedWait'), { icon: 'queue' });
    } else {
      sendText(s, text, { kind, ask });
    }
    SK.render();
    focusDraft();
  }

  function tickRun() {
    let redraw = false;
    for (const s of DATA.sessions) {
      const r = lastRun(s);
      if (!r) continue;
      if (r.status === 'running') {
        r.elapsed = (r.elapsed || 0) + 1;
        const st = stageOf(r);
        if (st !== r.stage) {
          r.stage = st;
          // 进入下一次分析派发前，尚未消费的补充在此生效
          for (const it of s.turns) if (it.t === 'user' && it.req === r.id && it.supp && it.supp.state === 'pending') it.supp.state = 'applied';
          const m = document.querySelector(`[data-run="${r.id}"]`);
          if (m) { const label = m.parentElement.querySelector('.sk-run__label'); if (label) label.textContent = t('stage.' + st); redraw = true; }
        }
        const m = document.querySelector(`[data-run="${r.id}"]`);
        if (m) m.textContent = t('run.elapsed', { time: SK.fmtClock(r.elapsed) });
        if (r.ask && !r.asked && r.elapsed >= 18) {
          r.status = 'waiting'; r.wait = 0;
          s.turns.push({ t: 'ask', id: 'k' + ++DATA.seq, status: 'pending', questions: JSON.parse(JSON.stringify(DATA.canned.askQuestions)), step: 0, answers: [{}, {}, {}], budget: { time: '4:12', calls: 8 } });
          SK.refreshSend(); redraw = true;
        } else if (r.elapsed >= r.finishAt) finishRun(s, r);
      } else if (r.status === 'waiting') {
        r.wait = (r.wait || 0) + 1;
        const m = document.querySelector(`[data-wait="${r.id}"]`);
        if (m) m.textContent = t('run.waited', { dur: SK.fmtDur(r.wait) });
      }
    }
    if (redraw) SK.render();
  }
  function ensureTick() { if (!tick) tick = setInterval(tickRun, 1000); }

  /* ---------- 菜单 ---------- */
  const menuAnchor = () => S.ui.menu.anchor;
  SK.menu('session', (m) => [
    SK.menuItem('rename-session', t('menu.rename'), { id: m.id, icon: 'pencil' }),
    SK.menuItem('move-menu', t('menu.move'), { id: m.id, icon: 'folder', end: 'chev-r' }),
    SK.menuSep(),
    SK.menuItem('delete-session', t('menu.delete'), { id: m.id, icon: 'trash', danger: true }),
  ].join(''));
  SK.menu('move', (m) => {
    const s = SK.session(m.id);
    return [SK.menuLabel(t('menu.move'))]
      .concat(DATA.projects.map((p) => SK.menuItem('move-to', p.name, { id: m.id, v: p.id, icon: s && s.project === p.id ? 'check' : '' })))
      .concat([SK.menuItem('move-to', t('menu.noProject'), { id: m.id, v: '', icon: s && !s.project ? 'check' : '' }), SK.menuSep(), SK.menuItem('new-project', t('menu.newProject'), { id: m.id, icon: 'plus' })]).join('');
  });
  SK.menu('project', (m) => [SK.menuItem('rename-project', t('menu.rename'), { id: m.id, icon: 'pencil' }), SK.menuItem('new-in-project', t('menu.newSession'), { id: m.id, icon: 'new' })].join(''));
  SK.menu('plus', () => [SK.menuItem('plus-upload', t('plus.upload'), { icon: 'upload' }), SK.menuItem('plus-space', t('plus.space'), { icon: 'folder' }), SK.menuItem('plus-sqlite', t('plus.sqlite'), { icon: 'db' })].join(''));
  SK.menu('mode', () => {
    const on = S.prefs.sendMode;
    return [SK.menuLabel(t('mode.label')), SK.menuItem('set-mode', t('mode.supplement'), { v: 'supplement', icon: on === 'supplement' ? 'check' : '' }), SK.menuItem('set-mode', t('mode.next'), { v: 'next', icon: on === 'next' ? 'check' : '' })].join('');
  });
  SK.menu('answer-more', (m) => [SK.menuItem('usage', t('answer.usageDetail'), { id: m.id, icon: 'activity' }), SK.menuItem('repro', t('answer.exportRepro'), { id: m.id, icon: 'package' }), SK.menuItem('copy-answer', t('chat.copyAnswer'), { id: m.id, icon: 'copy' })].join(''));
  /** 画布顶栏「来源」气泡卡 */
  const sourcesPop = (m) => {
    const s = m.id ? SK.session(m.id) : SK.cur();
    const list = SK.sources(s).map((x, i) => {
      const f = SK.file(x.fid);
      const ver = f && f.versions ? f.versions.find((v) => v.n === x.v) : null;
      const newer = f && f.current && f.current > x.v;
      const note = x.revoked || (ver && ver.state === 'revoked') ? t('source.revoked') : ver && ver.note ? t('source.noteConfirmed') : t('source.noteMissing');
      return `<div class="sk-src"><div class="sk-src__main">${ic(f.kind === 'db' ? 'db' : 'file-grid')}<div><div class="sk-src__name">${esc(f.name)}</div><div class="sk-src__meta">v${x.v}${x.sheet ? ` · ${esc(x.sheet)}` : ''} · ${note}${newer ? ` · ${t('source.newer', { n: f.current })}` : ''}</div></div></div>
        <div class="sk-src__acts">${newer ? btn('use-newer', t('source.useNewer'), 'sk-btn--ghost sk-btn--sm', x.fid) : ''}${btn('remove-source', t('source.remove'), 'sk-btn--ghost sk-btn--sm', i)}</div></div>`;
    }).join('');
    return `<div class="sk-pop__head">${t('source.title', { n: SK.sources(s).length })}</div>${list}<div class="sk-pop__foot">${t('source.foot')}</div>`;
  };
  sourcesPop.pop = true;
  SK.menu('sources', sourcesPop);

  /* ---------- 对话框 ---------- */
  const field = (label, inner) => `<div class="sk-field"><label>${label}</label>${inner}</div>`;
  const foot = (ok, act, okCls = 'sk-btn--primary') => `<button class="sk-btn sk-btn--ghost" data-act="close-dialog">${t('common.cancel')}</button><button class="sk-btn ${okCls}" data-act="${act}" data-autofocus>${ok}</button>`;
  SK.dialog('rename', (d) => {
    const o = d.type === 'project' ? SK.project(d.id) : SK.session(d.id);
    return { title: t(d.type === 'project' ? 'menu.renameProject' : 'menu.rename'), small: true, body: `<div class="sk-dialog__body">${field(esc(t('menu.name')), `<input class="sk-input" data-model="renameValue" value="${esc(o ? o.title || o.name : '')}" aria-label="${esc(t('menu.name'))}">`)}</div>`, foot: foot(t('common.save'), 'rename-save') };
  });
  SK.dialog('new-project', () => ({ title: t('menu.newProject'), small: true, body: `<div class="sk-dialog__body">${field(esc(t('menu.name')), `<input class="sk-input" data-model="renameValue" value="${esc(S.ui.renameValue || '')}" aria-label="${esc(t('menu.name'))}">`)}<p class="sk-hint" style="margin-top:10px">${t('list.projectHint')}</p></div>`, foot: foot(t('menu.create'), 'project-create') }));
  SK.dialog('delete-session', (d) => ({ title: t('del.title'), small: true, body: `<div class="sk-dialog__body"><p>${t('del.body', { name: (SK.session(d.id) || {}).title })}</p><p class="sk-hint">${t('del.hint')}</p></div>`, foot: `<button class="sk-btn sk-btn--ghost" data-act="close-dialog" data-autofocus>${t('common.cancel')}</button><button class="sk-btn sk-btn--danger" data-act="delete-session-ok">${t('menu.delete')}</button>` }));
  SK.dialog('usage', (d) => {
    const u = (findAnswer(d.id) || {}).usage || { calls: 8, input: '12.4k', output: '1.8k' };
    const row = (k, v) => `<tr><td>${k}</td><td class="num">${v}</td></tr>`;
    return { title: t('answer.usage'), small: true, body: `<div class="sk-dialog__body"><table class="sk-table sk-table--compact"><thead><tr><th>${esc(t('usage.item'))}</th><th class="num">${esc(t('usage.value'))}</th></tr></thead><tbody>${row(esc(t('usage.calls')), u.calls) + row(esc(t('usage.input')), esc(u.input)) + row(esc(t('usage.output')), u.unknown ? esc(t('common.unknown')) : esc(u.output)) + row(esc(t('usage.cache')), esc(t('common.unknown'))) + row(esc(t('usage.reasoning')), esc(t('common.unknown')))}</tbody></table><p class="sk-hint" style="margin-top:12px">${t('usage.note')}</p></div>` };
  });
  SK.dialog('repro', () => {
    const row = (name, ok, why) => `<div class="sk-ditem sk-ditem--${ok ? 'ok' : 'warn'}">${ic(ok ? 'check' : 'alert')}<span class="sk-ditem__name">${esc(name)}</span><span class="sk-ditem__why">${esc(ok ? t('repro.included') : why)}</span></div>`;
    return { title: t('answer.exportRepro'), body: `<div class="sk-dialog__body"><p>${t('repro.body')}</p><div class="sk-delivery"><div class="sk-delivery__list">${row(t('repro.manifest'), true) + row(t('repro.code'), true) + row('内购流水.xlsx · v2 · 月度汇总', true) + row('会员明细.xlsx · v1', false, t('repro.revoked'))}</div></div><div class="sk-notice sk-notice--warn" style="margin-top:12px">${ic('triangle')}<div>${t('repro.partial')}</div></div></div>`, foot: foot(t('repro.ok'), 'repro-ok') };
  });

  /* ---------- 交互 ---------- */
  const A = SK.action, M = SK.model;
  const copy = (text) => { try { navigator.clipboard && navigator.clipboard.writeText(text); } catch (e) { /* 忽略 */ } SK.toast(t('toast.copied'), { icon: 'check-c' }); };
  /** 新建分支会话：继承到 upto（不含）为止的有效历史 */
  function branchFrom(s, upto, newText) {
    const turns = JSON.parse(JSON.stringify(s.turns.slice(0, upto)));
    if (newText != null) { const u = turns[turns.length - 1]; u.text = newText; delete u.supp; }
    const ns = { id: 's' + ++DATA.seq, title: s.title, project: s.project, unread: false, fork: true, forkFrom: s.id, sources: JSON.parse(JSON.stringify(s.sources)), turns, queue: [], draft: '', draftSources: [], mode: 'supplement' };
    DATA.sessions.push(ns);
    if (newText != null) { S.sessionId = ns.id; history.replaceState(null, '', '#/s/' + ns.id); }
    return ns;
  }

  A('go-chat', () => SK.go(S.sessionId ? '#/s/' + S.sessionId : DATA.sessions[0] ? '#/s/' + DATA.sessions[0].id : '#/new'));
  A('go-space', () => SK.go('#/space'));
  A('new-session', () => SK.go('#/new'));
  A('open-session', (el) => SK.go('#/s/' + el.dataset.id));
  A('toggle-project', (el, e) => { if (e.target.closest('[data-act]') !== el) return; const p = SK.project(el.dataset.id); p.collapsed = !p.collapsed; rerender(); });
  A('toggle-sidebar', () => { S.collapsed = !S.collapsed; rerender(); });
  A('toggle-search', () => { S.ui.search = !S.ui.search; if (!S.ui.search) S.listQuery = ''; rerender(); if (S.ui.search) { const i = document.querySelector('.sk-search--side input'); if (i) i.focus(); } });
  M('listQuery', (el) => { S.listQuery = el.value; document.querySelector('.sk-list__body').innerHTML = listBody(); });
  A('new-in-project', (el) => {
    const s = { id: 's' + ++DATA.seq, title: t('chat.newTitle'), project: el.dataset.id, unread: false, fork: false, sources: [], turns: [], queue: [], draft: '', draftSources: [], mode: 'supplement' };
    DATA.sessions.push(s); SK.project(el.dataset.id).collapsed = false; SK.go('#/s/' + s.id); SK.later(focusDraft, 50);
  });
  A('session-menu', (el) => SK.openMenu('session', el, { id: el.dataset.id }));
  A('project-menu', (el) => SK.openMenu('project', el, { id: el.dataset.id }));
  A('move-menu', (el) => SK.openMenu('move', menuAnchor(), { id: el.dataset.id }));
  A('move-to', (el) => { SK.session(el.dataset.id).project = el.dataset.v || null; SK.closeMenu(); SK.toast(t('toast.moved'), { icon: 'check-c' }); rerender(); });
  A('rename-session', (el) => { S.ui.renameValue = SK.session(el.dataset.id).title; SK.openDialog('rename', { type: 'session', id: el.dataset.id }); });
  A('rename-project', (el) => { S.ui.renameValue = SK.project(el.dataset.id).name; SK.openDialog('rename', { type: 'project', id: el.dataset.id }); });
  A('new-project', (el) => { S.ui.renameValue = ''; S.ui.newProjectFor = el.dataset.id || null; SK.openDialog('new-project', {}); });
  M('renameValue', (el) => { S.ui.renameValue = el.value; });
  A('rename-save', () => {
    const d = S.ui.dialog; const v = (S.ui.renameValue || '').trim(); if (!v) return;
    if (d.type === 'project') SK.project(d.id).name = v; else SK.session(d.id).title = v;
    SK.closeDialog(); rerender();
  });
  A('project-create', () => {
    const v = (S.ui.renameValue || '').trim(); if (!v) return;
    const p = { id: 'p' + ++DATA.seq, name: v, collapsed: false };
    DATA.projects.push(p);
    if (S.ui.newProjectFor) { SK.session(S.ui.newProjectFor).project = p.id; S.ui.newProjectFor = null; }
    SK.closeDialog(); SK.toast(t('toast.projectCreated'), { icon: 'check-c' }); rerender();
  });
  A('delete-session', (el) => SK.openDialog('delete-session', { id: el.dataset.id }));
  A('delete-session-ok', () => {
    const id = S.ui.dialog.id;
    DATA.sessions = DATA.sessions.filter((s) => s.id !== id);
    SK.closeDialog();
    SK.go(S.sessionId === id ? (DATA.sessions[0] ? '#/s/' + DATA.sessions[0].id : '#/new') : location.hash);
    rerender();
  });

  A('toggle-process', (el) => { const set = SK.open.process; set.has(el.dataset.id) ? set.delete(el.dataset.id) : set.add(el.dataset.id); rerender(); });
  A('view-results', (el) => { SK.open.process.add(el.dataset.id); rerender(); scrollToNode(document.querySelector(`.sk-process [data-id="${el.dataset.id}"]`)); });
  A('toggle-evidence', (el) => { const set = SK.open.evidence; set.has(el.dataset.id) ? set.delete(el.dataset.id) : set.add(el.dataset.id); rerender(); });
  A('ev-more', () => SK.toast(t('toast.evMore'), { icon: 'info' }));
  A('toggle-table', (el) => { S.ui.tableAll = S.ui.tableAll === el.dataset.id ? null : el.dataset.id; rerender(); });
  /** 展开图：在对话框里放大查看，图本身与随答复显示的是同一张 */
  function findChart(id) {
    for (const s of DATA.sessions) for (const a of s.turns) if (a.t === 'answer') { const b = (a.body || []).find((x) => x.k === 'chart' && x.id === id); if (b) return b; }
    return null;
  }
  SK.dialog('chart', (d) => {
    const b = findChart(d.id) || { title: '', sub: '', values: [], labels: [], ticks: [], foot: '' };
    return { title: b.title, wide: true, body: `<div class="sk-dialog__body"><p class="sk-hint" style="margin:0 0 8px">${esc(b.sub)}</p><div class="sk-chart sk-chart--lg">${chartSvg(b)}<div class="sk-chart__foot" style="padding:var(--sp-2) var(--sp-1) 0">${ic('info', 'ic-13')}${esc(b.foot)}<span class="sk-spacer"></span>${btn('view-base', t('answer.viewBase'), 'sk-btn--ghost sk-btn--sm')}<span class="sk-dlgroup">${(b.downloads || []).map((f) => dlBtn(b.title, f)).join('')}</span></div></div></div>` };
  });
  A('expand-chart', (el) => SK.openDialog('chart', { id: el.dataset.id }));
  A('view-base', () => SK.toast(t('toast.viewBase'), { icon: 'table' }));
  A('toggle-ask-done', (el) => { const set = SK.open.ask; set.has(el.dataset.id) ? set.delete(el.dataset.id) : set.add(el.dataset.id); rerender(); });
  A('dismiss-notice', (el) => { S.ui.dimiss.add('n-' + el.dataset.id); S.ui.unknown = false; rerender(); });
  A('goto-ask', () => { const s = SK.cur(); const k = [...s.turns].reverse().find((x) => x.t === 'ask' && x.status === 'pending'); if (k) scrollToNode(document.getElementById('ask-' + k.id)); });
  A('goto-items', (el) => scrollToNode(document.getElementById('items-' + el.dataset.id)));
  A('copy-msg', (el) => copy(findTurn(el.dataset.id).it.text));
  A('copy-answer', (el) => copy((findAnswer(el.dataset.id) || {}).lead || ''));
  A('edit-msg', (el) => { S.ui.edit = el.dataset.id; S.ui.editText = findTurn(el.dataset.id).it.text; rerender(); const b = document.getElementById('edit-box'); if (b) { b.focus(); b.setSelectionRange(b.value.length, b.value.length); } });
  M('editText', (el) => { S.ui.editText = el.value; });
  A('edit-cancel', () => { S.ui.edit = null; rerender(); });
  A('edit-save', (el) => {
    const text = S.ui.editText.trim(); if (!text) return;
    const { s, i } = findTurn(el.dataset.id);
    const ns = branchFrom(s, i + 1, text);
    S.ui.edit = null; SK.toast(t('toast.branched'), { icon: 'branch' });
    const r = beginRun(ns, { kind: 'full' }); ns.turns[ns.turns.length - 2].req = r.id; ensureTick();
  });
  A('branch-answer', (el) => { const { s, i } = findTurn(el.dataset.id); const ns = branchFrom(s, i + 1); SK.go('#/s/' + ns.id); SK.toast(t('toast.branched'), { icon: 'branch' }); });
  A('answer-more', (el) => SK.openMenu('answer-more', el, { id: el.dataset.id }));
  A('usage', (el) => SK.openDialog('usage', { id: el.dataset.id }));
  A('repro', () => SK.openDialog('repro', {}));
  A('repro-ok', () => { SK.closeDialog(); SK.toast(t('toast.repro'), { icon: 'package' }); });
  A('dl', (el) => SK.toast(t('toast.dl', { name: el.dataset.id, fmt: el.dataset.v }), { icon: 'download' }));
  A('use-newer', (el) => {
    const s = SK.cur(); const f = SK.file(el.dataset.id); const x = s.sources.find((y) => y.fid === el.dataset.id);
    if (x) x.v = f.current;
    SK.closeMenu(); SK.toast(t('toast.useNewer', { n: f.current }), { icon: 'check-c' }); rerender();
  });
  A('remove-source', (el) => { const s = SK.cur(); s.sources.splice(Number(el.dataset.i), 1); SK.closeMenu(); SK.toast(t('toast.sourceRemoved'), { icon: 'check-c' }); rerender(); });
  A('sources', (el) => SK.openMenu('sources', el, { id: S.sessionId }));
  A('stop-run', (el) => { const { s, it } = findTurn(el.dataset.id); stopRun(s, it); rerender(); });
  A('redo-run', (el) => { const { s, i, it } = findTurn(el.dataset.id); const at = (it.attempt || 1) + 1; const kind = it.kind || 'full'; s.turns.splice(i, 1); beginRun(s, { attempt: at, kind, at: i, direct: s.sources.length === 0 && !kind }); ensureTick(); });
  A('goto-newer', () => SK.toast(t('toast.demo'), { icon: 'info' }));

  A('queue-now', (el) => {
    const s = SK.cur(); const idx = s.queue.findIndex((q) => q.id === el.dataset.id);
    const r = lastRun(s);
    if (r && r.status === 'running') stopRun(s, r);
    const [q] = s.queue.splice(idx, 1);
    const u = { t: 'user', id: 'u' + ++DATA.seq, text: q.text, time: clock() };
    s.turns.push(u);
    const nr = beginRun(s, { kind: /导出|下载|单独/.test(q.text) ? 'export' : 'full' });
    u.req = nr.id; ensureTick();
  });
  A('queue-remove', (el) => { const s = SK.cur(); s.queue = s.queue.filter((q) => q.id !== el.dataset.id); SK.toast(t('toast.queueRemoved')); rerender(); });
  A('queue-edit', (el) => { S.ui.queueEdit = el.dataset.id; S.ui.queueText = SK.cur().queue.find((q) => q.id === el.dataset.id).text; rerender(); const i = document.querySelector('.sk-queue__item input'); if (i) { i.focus(); i.setSelectionRange(i.value.length, i.value.length); } });
  A('queue-cancel', () => { S.ui.queueEdit = null; rerender(); });
  M('queueText', (el) => { S.ui.queueText = el.value; });
  A('queue-save', (el) => { const q = SK.cur().queue.find((x) => x.id === el.dataset.id); q.text = S.ui.queueText.trim() || q.text; S.ui.queueEdit = null; rerender(); });
  A('queue-confirm', (el) => { SK.cur().queue.find((x) => x.id === el.dataset.id).state = 'queued'; SK.toast(t('toast.queueConfirmed'), { icon: 'check-c' }); rerender(); });

  A('send', () => send());
  A('mode', (el) => SK.openMenu('mode', el, {}));
  A('set-mode', (el) => { S.prefs.sendMode = el.dataset.v; SK.closeMenu(); rerender(); });
  A('plus', (el) => SK.openMenu('plus', el, { align: 'start' }));
  A('drop-source', (el) => { const s = SK.cur(); (s ? s.draftSources : S.newSources).splice(Number(el.dataset.i), 1); rerender(); });
  A('jump', () => { const sc = document.getElementById('thread'); if (sc) sc.scrollTo({ top: sc.scrollHeight, behavior: 'smooth' }); });
  A('plus-upload', () => Space.openImport('composer'));
  A('plus-space', () => SK.openDialog('pick-file', {}));
  A('plus-sqlite', () => SK.openDialog('sqlite', {}));
  A('suggest-ask', () => { S.newDraft = t('chat.suggestAskText'); rerender(); focusDraft(); });
  A('takeback', (el) => { const { s, i, it } = findTurn(el.dataset.id); s.turns.splice(i, 1); s.draft = it.text; rerender(); SK.toast(t('toast.takeback')); focusDraft(); });
  A('reconnect', () => { S.ui.offline = null; SK.toast(t('toast.reconnected'), { icon: 'check-c' }); rerender(); });
  A('goto-model', () => Settings.open('model'));
  A('close-dialog', () => SK.closeDialog());
  A('overlay-bg', () => SK.closeDialog());

  // 提问卡
  M('ask-text', (el) => {
    const { k } = findAsk(el.dataset.k); const i = Number(el.dataset.i);
    const a = k.answers[i] || (k.answers[i] = {});
    a.text = el.value; a.error = null;
    if (el.dataset.o === 'other' && a.opt !== 'other') { a.opt = 'other'; el.closest('.sk-ask').querySelectorAll('input[type=radio]').forEach((r) => { r.checked = false; }); }
  });
  M('ask-check', (el) => {
    const { k } = findAsk(el.dataset.k); const i = Number(el.dataset.i);
    const a = k.answers[i] || (k.answers[i] = {}); const q = k.questions[i]; const o = el.dataset.o;
    a.error = null;
    if (q.type === 'single') { a.opt = o === 'other' ? 'other' : Number(o); if (o !== 'other') a.text = ''; }
    else a.opts = el.checked ? (a.opts || []).concat(Number(o)).sort() : (a.opts || []).filter((x) => x !== Number(o));
    rerenderAsk(k);
    if (q.type === 'single' && o === 'other') { const n = document.querySelector(`#ask-${k.id} .sk-ask__extra input`); if (n) n.focus(); }
  });
  function askSubmit(k) {
    k.summary = k.questions.map((q, i) => answerText(q, k.answers[i]) || t('ask.skipped')).filter(Boolean);
    k.status = 'submitted';
    const { s } = findAsk(k.id);
    const r = [...s.turns].reverse().find((x) => x.t === 'run');
    if (r && r.status === 'waiting') { r.status = 'running'; r.stage = 'compute'; r.asked = true; r.finishAt = r.elapsed + 20; }
    rerender();
  }
  A('ask-next', (el) => {
    const { k } = findAsk(el.dataset.id); const i = Number(el.dataset.i);
    if (!valid(k.questions[i], k.answers[i])) { k.answers[i] = k.answers[i] || {}; k.answers[i].error = true; rerenderAsk(k); return; }
    k.answers[i].error = null; k.step = i + 1; rerenderAsk(k);
  });
  A('ask-prev', (el) => { const { k } = findAsk(el.dataset.id); k.step = Math.max(0, k.step - 1); rerenderAsk(k); });
  A('ask-skip', (el) => {
    const { k } = findAsk(el.dataset.id);
    k.answers[k.step] = { skipped: true };
    if (k.step < k.questions.length - 1) { k.step++; rerenderAsk(k); } else askSubmit(k);
  });
  A('ask-submit', (el) => {
    const { k } = findAsk(el.dataset.id); const i = Number(el.dataset.i);
    if (!valid(k.questions[i], k.answers[i])) { k.answers[i] = k.answers[i] || {}; k.answers[i].error = true; rerenderAsk(k); return; }
    askSubmit(k);
  });
  /** 按当前来源版本继续：旧尝试标记为已被接续，另开一次尝试 */
  A('ask-continue', (el) => {
    const { s, i, k } = findAsk(el.dataset.id);
    k.status = 'pending'; k.step = 0; k.answers = k.questions.map(() => ({}));
    for (const x of s.turns) if (x.t === 'run' && x.status === 'waiting') x.status = 'superseded';
    const at = Math.max(i + 1, s.turns.length);
    beginRun(s, { attempt: 2, kind: 'full', at });
    SK.toast(t('toast.askContinue'), { icon: 'play' }); ensureTick();
  });
  A('ask-dup-ok', (el) => { const { k } = findAsk(el.dataset.id); k.status = 'submitted'; k.summary = [k.dupText]; rerender(); });

  // 输入区
  M('draft', (el) => { const s = SK.cur(); if (s) s.draft = el.value; else S.newDraft = el.value; SK.growDraft(); SK.refreshSend(); });
  document.addEventListener('keydown', (e) => {
    const el = e.target;
    if (el.id === 'draft' && e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); focusDraft(); }
    else if (el.id === 'edit-box' && e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); document.querySelector('[data-act="edit-save"]').click(); }
    else if (e.key === 'Enter' && el.matches('.sk-row')) el.click();
  });

  ensureTick();

  // 回到底部：只在离开底部时出现
  function syncJump() {
    const sc = document.getElementById('thread');
    const j = document.querySelector('.sk-jump');
    if (sc && j) j.classList.toggle('is-off', sc.scrollHeight - sc.scrollTop - sc.clientHeight < 56);
  }
  SK.onRender(syncJump);
  document.addEventListener('scroll', (e) => { if (e.target.id === 'thread') syncJump(); }, true);

  return { rail, side, main, branchFrom, send, sendText, beginRun, stopRun, lastRun, askSubmit };
})();
