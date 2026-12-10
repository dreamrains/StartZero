/* StartZero · V0.3 Web 交互稿 · 数据空间视图
   最近文件、文件列表、文件详情（预览 / 引入 / 来源说明 / 版本）、SQLite 查询，以及导入、撤销等对话框。 */
'use strict';

const Space = (() => {
  const t = SK.t, esc = SK.esc, ic = SK.ic, tip = SK.tip, S = SK.S;
  const btn = (act, label, cls = 'sk-btn--ghost', id = '', more = '') => `<button class="sk-btn ${cls}" data-act="${act}"${id ? ` data-id="${esc(id)}"` : ''}${more}>${label}</button>`;
  const rerender = () => SK.render();
  const A = SK.action, M = SK.model;
  Object.assign(S.space, { rows: 10, rowsErr: false, sql: '', sqlState: null });
  Object.assign(S.ui, { noteEdit: false, noteConflict: false, note: null });

  /* ---------- 小工具 ---------- */
  const KIND = { xlsx: ['file-grid', 'file.kindXlsx'], csv: ['file-text', 'file.kindCsv'], db: ['db', 'file.kindDb'], json: ['file', 'file.kindJson'] };
  const sessionsOf = (fid, v) => DATA.sessions.filter((s) => (s.sources || []).some((x) => x.fid === fid && (v == null || x.v === v)));
  const verOf = (f, n) => f.versions.find((x) => x.n === n) || null;
  const curVer = (f) => verOf(f, S.space.version) || verOf(f, f.current) || f.versions[0];
  const sessionLabel = (s) => (s.project ? (SK.project(s.project) || {}).name + ' / ' : '') + s.title;
  const nowStamp = () => { const d = new Date(); const p = (n) => String(n).padStart(2, '0'); return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`; };
  const verLabel = (f, v) => {
    if (v.state !== 'ok') return `v${v.n} · ${t('file.state.' + v.state)}`;
    if (v.n === f.current) return `v${v.n} · ${t('file.current')}`;
    const n = sessionsOf(f.id, v.n).length;
    return `v${v.n} · ${n ? t('file.inUseBy', { n }) : t('file.oldVersion')}`;
  };
  /** 目标会话下拉：按项目分组，无项目会话在最后 */
  function sessionOptions(sel) {
    const opt = (s) => `<option value="${s.id}"${sel === s.id ? ' selected' : ''}>${esc(sessionLabel(s))}</option>`;
    let html = '';
    for (const p of DATA.projects) { const kids = DATA.sessions.filter((s) => s.project === p.id); if (kids.length) html += `<optgroup label="${esc(p.name)}">${kids.map(opt).join('')}</optgroup>`; }
    const loose = DATA.sessions.filter((s) => !s.project);
    if (loose.length) html += `<optgroup label="${esc(t('list.unassigned'))}">${loose.map(opt).join('')}</optgroup>`;
    return html;
  }
  const target = () => SK.session(S.space.target) || DATA.sessions[0] || null;

  /* ---------- 第二栏：最近文件 ---------- */
  function side() {
    const dupName = (name) => DATA.files.filter((f) => f.name === name).length > 1;
    const recent = [...DATA.files].sort((a, b) => (a.created < b.created ? 1 : -1)).slice(0, 6);
    const rows = recent.map((f) => {
      const v = curVer(f);
      const mark = v.state === 'pending' ? `<span class="sk-row__status" style="color:var(--warn)" data-tip="${esc(t('file.state.pending'))}">${ic('triangle')}</span>`
        : v.state !== 'ok' ? `<span class="sk-row__status" style="color:var(--text-2)" data-tip="${esc(t('file.state.' + v.state))}">${ic('ban')}</span>` : '';
      // 同名文件用行数区分，其余显示当前版本
      const extra = dupName(f.name) && v.sheets ? `<span class="sk-row__count">${t('file.rowsUnit', { n: v.sheets[0].rows })}</span>` : f.current ? `<span class="sk-row__count">v${f.current}</span>` : '';
      const on = S.space.fileId === f.id;
      return `<div class="sk-row${on ? ' is-active' : ''}" data-act="open-file" data-id="${f.id}" tabindex="0" role="button"${on ? ' aria-current="page"' : ''}>${ic(KIND[f.kind][0])}<span class="sk-row__title">${esc(f.name)}</span>${extra}${mark}</div>`;
    }).join('');
    return `<aside class="sk-list" aria-label="${esc(t('space.title'))}">
      <div class="sk-list__head"><div class="sk-list__brand">${t('space.title')}</div><button class="sk-iconbtn" data-act="space-upload" ${tip(t('space.upload'))}>${ic('upload')}</button><button class="sk-iconbtn" data-act="toggle-sidebar" ${tip(t('list.collapse'))}>${ic('panel')}</button></div>
      <div class="sk-list__body"><div class="sk-list__label">${t('space.recent')}</div>${rows || `<div class="sk-list__empty">${t('space.noFiles')}</div>`}</div></aside>`;
  }

  /* ---------- 画布 ---------- */
  function main() {
    const f = SK.curFile();
    const head = `<header class="sk-head"><span>${t('space.title')}</span><span class="sk-sep">/</span>${f ? `<button class="sk-head__link" data-act="space-list">${t('space.listTitle')}</button><span class="sk-sep">/</span><span class="sk-head__title">${esc(f.name)}</span>` : `<span class="sk-head__title">${t('space.listTitle')}</span>`}<span class="sk-spacer"></span><button class="sk-iconbtn" data-act="space-upload" ${tip(t('space.upload'))}>${ic('upload')}</button></header>`;
    return head + `<div class="sk-scroll"><div class="sk-page${f ? ' sk-page--narrow' : ''}">${f ? detail(f) : list()}</div></div>`;
  }

  function list() {
    const body = S.ui.loading
      ? Array.from({ length: 6 }, () => '<tr><td colspan="5"><div class="sk-skel" style="height:16px"></div></td></tr>').join('')
      : DATA.files.map((f) => {
        const v = curVer(f);
        const used = sessionsOf(f.id);
        const sub = v.state === 'ok'
          ? (f.versions.length > 1 ? t('file.versionsLine', { n: f.versions.length, cur: f.current }) : t('file.rowsUnit', { n: f.kind === 'db' ? v.rows : v.sheets[0].rows }))
          : t('file.stateNote.' + v.state);
        const subCls = v.state === 'pending' ? ' sk-fname__sub--warn' : v.state !== 'ok' ? ' sk-fname__sub--err' : '';
        const names = used.map(sessionLabel).join('、');
        const who = used.length > 1 ? t('file.usedByMany', { n: used.length }) : names || '—';
        return `<tr data-act="open-file" data-id="${f.id}"><td><div class="sk-fname">${ic(KIND[f.kind][0])}<span>${esc(f.name)}<span class="sk-fname__sub${subCls}">${esc(sub)}</span></span></div></td><td${used.length ? '' : ' class="is-muted"'}${used.length > 1 ? ` title="${esc(names)}"` : ''}>${esc(who)}</td><td><span class="sk-badge">${t(KIND[f.kind][1])}</span></td><td>${esc(f.created)}</td><td class="num"><button class="sk-iconbtn sk-rowact" data-act="file-menu" data-id="${f.id}" ${tip(t('common.more'))}>${ic('more')}</button></td></tr>`;
      }).join('');
    return `<div class="sk-page__bar"><h2 class="sk-page__title">${t('space.listTitle')}</h2><span class="sk-hint">${t('space.listCount', { n: DATA.files.length })}</span><span class="sk-spacer"></span><button class="sk-btn sk-btn--secondary" data-act="space-upload">${ic('upload')}${t('space.upload')}</button></div>
      ${DATA.files.length ? `<div class="sk-table-wrap"><table class="sk-table"><thead><tr><th style="width:32%">${t('file.colName')}</th><th>${t('file.colSessions')}</th><th>${t('file.colKind')}</th><th>${t('file.colCreated')}</th><th class="num">${t('file.colActions')}</th></tr></thead><tbody>${body}</tbody></table></div>`
      : `<div class="sk-state sk-state--sm"><div class="sk-state__icon">${ic('inbox')}</div><div class="sk-state__title">${t('space.noFiles')}</div><div class="sk-state__desc">${t('space.noFilesDesc')}</div>${btn('space-upload', t('space.upload'), 'sk-btn--primary')}</div>`}`;
  }

  function versionBlock(f) {
    const rows = [...f.versions].reverse().map((v) => {
      const used = sessionsOf(f.id, v.n).length;
      const tail = v.state === 'revoked' ? `<span class="sk-badge sk-badge--err">${t('file.state.revoked')}</span>`
        : v.state === 'ok' && v.n !== f.current ? btn('revoke-open', t('file.revoke'), 'sk-btn--text-danger sk-btn--sm', `${f.id}:${v.n}`)
        : v.n === f.current ? `<span class="sk-badge">${t('file.current')}</span>` : '';
      return `<div class="sk-path${v.n === S.space.version ? ' is-on' : ''}" data-act="pick-version" data-id="${v.n}" tabindex="0" role="button">${ic(KIND[f.kind][0])}<span class="sk-path__val sk-path__name">${esc(verLabel(f, v))} · ${esc(v.date)}${v.state === 'ok' && v.n !== f.current ? ` · ${t('file.inUseBy', { n: used })}` : ''}</span>${tail}</div>`;
    }).join('');
    return `<div class="sk-section-t">${t('file.versions')}</div><div class="sk-stack">${rows}</div>`;
  }

  function noteBlock(f, v) {
    if (S.ui.noteEdit && S.ui.noteFor === `${f.id}:${v.n}`) {
      const n = S.ui.note;
      return `<div class="sk-noteform"><div class="sk-field"><label>${t('note.grain')}</label><input class="sk-input" data-model="noteGrain" value="${esc(n.grain)}"></div><div class="sk-field"><label>${t('note.text')}</label><textarea class="sk-input" rows="3" data-model="noteText">${esc(n.text)}</textarea></div>
        ${S.ui.noteConflict ? `<div class="sk-field__err">${ic('alert')}${esc(t('note.conflict'))}</div>` : ''}
        <div style="display:flex;justify-content:flex-end;gap:8px">${btn('note-cancel', t('common.cancel'), 'sk-btn--ghost sk-btn--sm')}${btn('note-save', t('note.confirm'), 'sk-btn--primary sk-btn--sm')}</div></div>`;
    }
    const head = v.note ? `${ic('check-c')}<div><b>${t('note.confirmed', { rev: v.note.rev })}</b>　${esc(v.note.grain)}，${esc(v.note.text)}` : `${ic('info')}<div>${t('note.missing')}`;
    return `<div class="sk-note">${head}</div>${btn('note-edit', t(v.note ? 'common.edit' : 'note.provide'), 'sk-btn--ghost sk-btn--sm')}`;
  }

  function previewTable(sheet) {
    const head = `<thead><tr>${sheet.head.map((h, i) => `<th${sheet.cols && sheet.cols[i] && sheet.cols[i][1] === '数值' ? ' class="num"' : ''}>${esc(h)}</th>`).join('')}</tr></thead>`;
    const body = sheet.preview.map((r) => `<tr>${r.map((c, i) => `<td${sheet.cols && sheet.cols[i] && sheet.cols[i][1] === '数值' ? ' class="num"' : ''}>${esc(c)}</td>`).join('')}</tr>`).join('');
    return `<div class="sk-table-wrap"><table class="sk-table sk-table--compact">${head}<tbody>${body}</tbody></table></div>`;
  }

  function detail(f) {
    if (f.kind === 'db') return dbDetail(f);
    const v = curVer(f);
    if (v.state === 'pending') {
      return `<div class="sk-detail__head"><h2 class="sk-detail__title">${esc(f.name)}</h2><span class="sk-badge sk-badge--warn">${t('file.state.pending')}</span></div>
        <div class="sk-state sk-state--sm" style="padding-top:var(--sp-6)"><div class="sk-state__icon" style="color:var(--warn)">${ic('triangle')}</div><div class="sk-state__title">${t('file.pendingTitle')}</div><div class="sk-state__desc">${t('file.pendingBody')}</div>${btn('import-continue', t('file.pendingAction'), 'sk-btn--primary', f.id)}</div>`;
    }
    const sheets = v.sheets || [];
    const sheet = sheets.find((s) => s.name === S.space.ws) || sheets[0] || null;
    const tg = target();
    const joined = !!(tg && sheet && tg.sources.some((x) => x.fid === f.id && x.v === v.n && (sheet.name ? x.sheet === sheet.name : !x.sheet)));
    const verSel = `<div class="sk-field" style="width:190px"><label>${t('file.version')}</label><select class="sk-select" data-change="space-version" aria-label="${esc(t('file.version'))}">${[...f.versions].reverse().map((x) => `<option value="${x.n}"${x.n === v.n ? ' selected' : ''}>${esc(verLabel(f, x))}</option>`).join('')}</select></div>`;
    const wsSel = sheet && v.sheets.length > 1 ? `<div class="sk-field" style="width:170px"><label>${t('file.worksheet')}</label><select class="sk-select" data-change="space-ws" aria-label="${esc(t('file.worksheet'))}">${v.sheets.map((s) => `<option value="${esc(s.name)}"${s.name === sheet.name ? ' selected' : ''}>${esc(s.name)}</option>`).join('')}</select></div>` : '';
    const rowsInput = sheet ? `<div class="sk-field" style="width:120px"><label>${t('file.previewRows')}</label><input class="sk-input${S.space.rowsErr ? ' is-err' : ''}" type="number" min="1" max="50" data-change="space-rows" value="${S.space.rows}" aria-label="${esc(t('file.previewRows'))}" aria-invalid="${S.space.rowsErr}"></div>` : '';
    const stateNote = v.state !== 'ok' ? `<div class="sk-notice sk-notice--err" role="status">${ic('ban')}<div><b>${t('file.state.' + v.state)}</b>　${t('file.stateBody.' + v.state, { why: v.why || '' })}</div></div>` : '';
    let preview = '';
    if (sheet && v.state === 'ok') {
      if (!sheet.rows) {
        preview = `<div class="sk-section-t" style="margin-top:16px">${t('file.preview')}</div><div class="sk-notice sk-notice--info">${ic('inbox')}<div><b>${t('file.emptySheet')}</b>　${t('file.emptySheetBody', { name: sheet.name })}</div></div>`;
      } else {
        const n = S.space.rowsErr ? 0 : Math.min(S.space.rows, sheet.rows, sheet.preview.length);
        // 先看数据预览，再列结构
        preview = `<div class="sk-section-t" style="margin-top:16px">${t('file.preview')}</div>
          ${S.space.rowsErr ? `<div class="sk-field__err" style="margin-bottom:8px">${ic('alert')}${t('file.rowsErr')}</div>` : `<div class="sk-hint" style="margin-bottom:8px">${t('file.previewMeta', { req: S.space.rows, got: n, total: sheet.rows })}</div>`}
          ${previewTable({ ...sheet, preview: sheet.preview.slice(0, n) })}
          ${f.formulaCache ? `<p class="sk-hint" style="margin-top:8px">${t('file.formulaCache', { n: f.formulaCache })}</p>` : ''}
          <div class="sk-section-t" style="margin-top:16px">${t('file.columns', { n: sheet.cols.length })}</div>
          <div class="sk-table-wrap"><table class="sk-table sk-table--compact sk-cols"><thead><tr><th>${t('file.colColumn')}</th><th>${t('file.colType')}</th><th>${t('file.colMeaning')}</th></tr></thead><tbody>${sheet.cols.map((c) => `<tr><td>${esc(c[0])}</td><td>${esc(t('file.types.' + c[1]))}</td><td class="${c[2] ? '' : 'is-muted'}">${esc(c[2] || '—')}</td></tr>`).join('')}</tbody></table></div>`;
      }
    }
    return `<div class="sk-detail__head"><h2 class="sk-detail__title">${esc(f.name)}</h2><span class="sk-badge">${t(KIND[f.kind][1])}</span><span class="sk-spacer"></span>${btn('file-rename', t('menu.rename'), 'sk-btn--ghost', f.id)}${btn('file-new-version', t('file.newVersion'), 'sk-btn--secondary', f.id)}${btn('file-join', joined ? t('file.joined') : t('file.join'), 'sk-btn--primary', f.id, joined || !sheet || v.state !== 'ok' ? ' disabled' : '')}</div>
      <div class="sk-detail__filters">${verSel}${wsSel}<div class="sk-field" style="width:240px"><label>${t('file.targetSession')}</label><select class="sk-select" data-change="space-target" aria-label="${esc(t('file.targetSession'))}">${sessionOptions(tg && tg.id)}</select></div>${rowsInput}</div>
      ${stateNote}${preview}
      <div class="sk-two" style="margin-top:16px"><div><div class="sk-section-t">${t('note.title', { v: v.n })}</div>${v.state === 'ok' ? noteBlock(f, v) : ''}</div><div>${versionBlock(f)}</div></div>
      <p class="sk-hint" style="margin-top:12px">${t('file.joinHint')}</p>`;
  }

  /* ---------- SQLite 查询来源 ---------- */
  function dbDetail(f) {
    const v = curVer(f);
    const tg = target();
    const joined = !!(tg && tg.sources.some((x) => x.fid === f.id && x.v === v.n));
    const st = S.space.sqlState;
    let result = '';
    if (st === 'running') result = `<div class="sk-run">${ic('loader', 'sk-spin')}<span class="sk-run__label is-live">${t('sql.running')}</span></div>`;
    else if (st === 'error') result = `<div class="sk-notice sk-notice--err" role="alert">${ic('alert')}<div><b>${t('sql.failed')}</b>　${t('sql.errColumn')}</div></div>`;
    else if (st === 'limit') result = `<div class="sk-notice sk-notice--warn" role="alert">${ic('triangle')}<div><b>${t('sql.truncated')}</b>　${t('sql.limitBody')}</div></div>`;
    else if (v.state === 'ok') {
      const sheet = { head: v.head, preview: v.preview.slice(0, 10), cols: v.cols };
      result = previewTable(sheet) + `<div class="sk-hint" style="margin-top:8px">${t('sql.resultMeta', { n: v.rows, v: v.n })}</div>`;
    }
    return `<div class="sk-detail__head"><h2 class="sk-detail__title">${esc(f.name)}</h2><span class="sk-badge">${t(KIND.db[1])}</span><span class="sk-spacer"></span>${btn('file-rename', t('menu.rename'), 'sk-btn--ghost', f.id)}${btn('file-join', joined ? t('file.joined') : t('file.join'), 'sk-btn--primary', f.id, joined || v.state !== 'ok' ? ' disabled' : '')}</div>
      <div class="sk-detail__filters"><div class="sk-field" style="width:190px"><label>${t('file.version')}</label><select class="sk-select" data-change="space-version">${[...f.versions].reverse().map((x) => `<option value="${x.n}"${x.n === v.n ? ' selected' : ''}>${esc(verLabel(f, x))}</option>`).join('')}</select></div><div class="sk-field" style="width:300px"><label>${t('file.targetSession')}</label><select class="sk-select" data-change="space-target">${sessionOptions(tg && tg.id)}</select></div></div>
      <div class="sk-section-t" style="margin-top:16px">${t('sql.title')}</div>
      <div class="sk-sql">
        <textarea class="sk-input sk-input--mono sk-sql__text" rows="4" spellcheck="false" data-model="sql" aria-label="${esc(t('sql.title'))}">${esc(S.space.sql || v.query || '')}</textarea>
        <div class="sk-sql__acts">${btn('sql-run', t('sql.run'), 'sk-btn--primary sk-btn--sm')}${btn('sql-refresh', t('sql.refresh'), 'sk-btn--secondary sk-btn--sm')}<span class="sk-hint">${t('sql.hint')}</span></div>
      </div>
      <div style="margin-top:12px;min-height:32px" aria-live="polite">${result}</div>
      <div style="margin-top:16px">${dbVersions(f)}</div>
      <p class="sk-hint" style="margin-top:12px">${t('sql.foot')}</p>`;
  }
  /** 查询版本的列表：每行带查询文本 */
  function dbVersions(f) {
    const rows = [...f.versions].reverse().map((v) => `<div class="sk-path${v.n === S.space.version ? ' is-on' : ''}" data-act="pick-version" data-id="${v.n}" tabindex="0" role="button">${ic('db')}<div style="flex:1;min-width:0"><span class="sk-path__name">${esc(verLabel(f, v))} · ${esc(v.date)} · ${t('file.rowsUnit', { n: v.rows })}</span><span class="sk-path__val sk-path__query">${esc(v.query)}</span></div>${v.n === f.current ? `<span class="sk-badge">${t('file.current')}</span>` : ''}</div>`).join('');
    return `<div class="sk-section-t">${t('file.queryVersions')}</div><div class="sk-stack">${rows}</div>`;
  }

  /* ---------- 导入对话框 ---------- */
  const SAMPLES = {
    csv: { label: '11 月订单明细.csv', sub: 'GB18030 · 逗号分隔', kind: 'csv', size: '24 KB', head: ['日期', '订单号', '渠道', '金额（元）'], rows: [['2026-11-01', 'B-20117', '门店', '128.00'], ['2026-11-01', 'B-20118', '电商', '96.50'], ['2026-11-02', 'B-20124', '经销商', '540.00'], ['2026-11-03', 'B-20131', '电商', '212.00'], ['2026-11-04', 'B-20139', '门店', '73.50']] },
    xlsx: { label: '库存快照.xlsx', sub: '两个工作表', kind: 'xlsx', size: '18 KB', sheets: [{ name: '库存', head: ['SKU', '名称', '库存数'], rows: [['S-101', '帆布包', '320'], ['S-102', '保温杯', '86'], ['S-103', '雨伞', '214'], ['S-104', '笔记本', '1,205'], ['S-105', '桌面收纳', '0']] }, { name: '变更记录', head: ['时间', 'SKU', '变化'], rows: [['2026-11-30 18:00', 'S-101', '-12'], ['2026-11-30 18:00', 'S-104', '+40'], ['2026-11-29 18:00', 'S-102', '-3']] }] },
    tsv: { label: '活动名单.tsv', sub: 'UTF-8 · 制表符分隔', kind: 'csv', size: '6 KB', head: ['姓名', '部门', '金额（元）'], rows: [['王一', '市场', '300'], ['李二', '销售', '450'], ['张三', '市场', '300'], ['赵四', '运营', '520']] },
  };
  /** 解析结果：按当前编码与分隔符给出预览、警告与是否可确认 */
  function parse(s) {
    const sp = SAMPLES[s.sample];
    const head = (rows) => ({ rows, head: sp.kind === 'xlsx' ? sp.sheets[Number(s.sheet)].head : sp.head });
    if (sp.kind === 'xlsx') {
      const sheet = sp.sheets[Number(s.sheet || -1)];
      if (!sheet) return { rows: [], head: [], ok: false, needSheet: true };
      return { ...head(sheet.rows), ok: true };
    }
    const delimOk = s.sample === 'tsv' ? s.delimiter !== 'comma' && s.delimiter !== 'semi' : s.delimiter !== 'tab';
    if (s.encoding !== 'gb' && sp === SAMPLES.csv) return { ...head(sp.rows.map((r) => [r[0], r[1], '�ŵ�ݵ���', '��'])), ok: false, warn: 'encoding' };
    if (!delimOk) return { rows: sp.rows.map((r) => [r.join(s.delimiter === 'tab' ? '\t' : ';')]), head: [t('imp.oneColumn')], ok: false, warn: 'delimiter' };
    return { ...head(sp.rows), ok: true };
  }
  SK.dialog('import', (d) => {
    const sp = SAMPLES[d.sample];
    const parsed = sp ? parse(d) : { rows: [], head: [], ok: false, needFile: true };
    const table = (x) => `<div class="sk-table-wrap"><table class="sk-table sk-table--compact"><thead><tr>${x.head.map((h) => `<th>${esc(h)}</th>`).join('')}</tr></thead><tbody>${x.rows.map((r) => `<tr>${r.map((c) => `<td>${esc(c)}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
    const warn = parsed.warn === 'encoding'
      ? `<div class="sk-notice sk-notice--err">${ic('alert')}<div><b>${t('imp.badEncoding')}</b>　${t('imp.badEncodingBody')}</div><div class="sk-notice__acts">${btn('imp-fix-encoding', t('imp.useGb'), 'sk-btn--secondary sk-btn--sm')}</div></div>`
      : parsed.warn === 'delimiter'
        ? `<div class="sk-notice sk-notice--warn">${ic('triangle')}<div><b>${t('imp.ambiguous')}</b>　${t('imp.ambiguousBody', { got: 1, want: sp.head.length })}</div><div class="sk-notice__acts">${btn('imp-fix-delimiter', t('imp.fixDelimiter'), 'sk-btn--secondary sk-btn--sm')}</div></div>` : '';
    const body = `<div class="sk-dialog__body">
      <div class="sk-field"><label>${t('imp.file')}</label>${d.sample ? `<div class="sk-upload">${ic('upload')}<div class="sk-upload__body"><div class="sk-upload__name">${esc(sp.label)}</div><div class="sk-upload__meta">${esc(sp.size)} · ${esc(sp.sub)}</div></div>${btn('imp-pick', t('imp.changeFile'), 'sk-btn--ghost sk-btn--sm')}</div>` : `<button class="sk-dropzone" data-act="imp-pick" data-autofocus>${ic('upload')}<b>${t('imp.dropTitle')}</b><span>${t('imp.dropBody')}</span></button>`}</div>
      ${d.sample ? `<div class="sk-grid2"><div class="sk-field"><label>${t('imp.encoding')}</label><select class="sk-select" data-change="imp-encoding"${sp.kind === 'xlsx' ? ' disabled' : ''}><option value="utf8"${d.encoding !== 'gb' ? ' selected' : ''}>UTF-8</option><option value="gb"${d.encoding === 'gb' ? ' selected' : ''}>GB18030</option></select></div>
      <div class="sk-field"><label>${t('imp.delimiter')}</label><select class="sk-select" data-change="imp-delimiter"${sp.kind === 'xlsx' ? ' disabled' : ''}><option value="auto"${d.delimiter === 'auto' ? ' selected' : ''}>${t('imp.dAuto')}</option><option value="comma"${d.delimiter === 'comma' ? ' selected' : ''}>${t('imp.dComma')}</option><option value="tab"${d.delimiter === 'tab' ? ' selected' : ''}>${t('imp.dTab')}</option><option value="semi"${d.delimiter === 'semi' ? ' selected' : ''}>${t('imp.dSemi')}</option></select></div></div>
      ${sp.kind === 'xlsx' ? `<div class="sk-field"><label>${t('imp.worksheet')}</label><select class="sk-select" data-change="imp-sheet" data-autofocus><option value="">${t('imp.pickSheet')}</option>${sp.sheets.map((s, i) => `<option value="${i}"${String(d.sheet) === String(i) ? ' selected' : ''}>${esc(s.name)}</option>`).join('')}</select></div>` : ''}
      <div class="sk-section-t">${t('imp.preview')}</div>${parsed.needSheet ? `<p class="sk-hint">${t('imp.needSheet')}</p>` : parsed.rows.length ? table(parsed) : ''}${warn}` : ''}</div>`;
    return { title: t(d.fid ? 'imp.titlePending' : 'imp.title'), body, foot: `<button class="sk-btn sk-btn--ghost" data-act="close-dialog">${t('common.cancel')}</button><button class="sk-btn sk-btn--primary" data-act="imp-ok"${parsed.ok && d.sample ? ' data-autofocus' : ' disabled'}>${t('imp.ok')}</button>` };
  });
  SK.menu('imp-pick', () => Object.keys(SAMPLES).map((k) => SK.menuItem('imp-sample', SAMPLES[k].label, { v: k, end: 'chev-r' })).join(''));
  function openImport(target, fid) {
    SK.openDialog('import', { sample: null, encoding: 'utf8', delimiter: 'auto', sheet: null, target, fid: fid || null });
  }


  /* ---------- 其他对话框 ---------- */
  SK.dialog('pick-file', (d) => {
    const ok = DATA.files.filter((f) => f.versions.some((v) => v.state === 'ok'));
    const f = SK.file(d.fileId) || null;
    const v = f ? verOf(f, d.v) || verOf(f, f.current) : null;
    const sheet = v && v.sheets ? v.sheets.find((s) => s.name === d.sheet) || v.sheets[0] : null;
    const list = ok.map((x) => `<div class="sk-pick__item${f && x.id === f.id ? ' is-on' : ''}" data-act="pick-file" data-id="${x.id}" tabindex="0" role="button">${ic(KIND[x.kind][0])}<span class="sk-pick__name">${esc(x.name)}</span><span class="sk-pick__meta">${x.current ? 'v' + x.current : ''}</span></div>`).join('');
    const right = !f ? `<div class="sk-state sk-state--sm"><div class="sk-state__desc">${t('pick.choose')}</div></div>`
      : `<div class="sk-grid2" style="margin-bottom:12px"><div class="sk-field"><label>${t('file.version')}</label><select class="sk-select" data-change="pick-version">${[...f.versions].reverse().map((x) => `<option value="${x.n}"${x.n === v.n ? ' selected' : ''}>${esc(verLabel(f, x))}</option>`).join('')}</select></div>${v.sheets.length > 1 ? `<div class="sk-field"><label>${t('file.worksheet')}</label><select class="sk-select" data-change="pick-sheet">${v.sheets.map((s) => `<option value="${esc(s.name)}"${sheet && s.name === sheet.name ? ' selected' : ''}>${esc(s.name)}</option>`).join('')}</select></div>` : ''}</div>
        ${sheet && sheet.rows ? previewTable({ ...sheet, preview: sheet.preview.slice(0, 5) }) : `<p class="sk-hint">${t('file.emptySheet')}</p>`}<p class="sk-hint" style="margin-top:8px">${t('pick.previewHint')}</p>`;
    return { title: t('plus.space'), wide: true, body: `<div class="sk-dialog__body sk-pick"><div class="sk-pick__list">${list}</div><div class="sk-pick__main">${right}</div></div>`, foot: `<button class="sk-btn sk-btn--ghost" data-act="close-dialog">${t('common.cancel')}</button><button class="sk-btn sk-btn--primary" data-act="pick-ok" data-autofocus${f && v.state === 'ok' ? '' : ' disabled'}>${t('pick.ok')}</button>` };
  });
  SK.dialog('sqlite', (d) => ({ title: t('plus.sqlite'), small: true, body: `<div class="sk-dialog__body"><div class="sk-form"><div class="sk-field"><label>${t('sql.path')}</label><input class="sk-input sk-input--mono" data-model="sqlPath" value="${esc(S.ui.sqlPath || 'E:\\StartZero\\data\\sources\\订单库.sqlite')}" data-autofocus><div class="sk-hint">${t('sql.pathHint')}</div></div><div class="sk-field"><label>${t('file.targetSession')}</label><select class="sk-select" data-change="space-target">${sessionOptions(target() && target().id)}</select></div></div><div class="sk-notice sk-notice--info" style="margin-top:16px">${ic('lock')}<div>${t('sql.authHint')}</div></div></div>`, foot: `<button class="sk-btn sk-btn--ghost" data-act="close-dialog">${t('common.cancel')}</button><button class="sk-btn sk-btn--primary" data-act="sqlite-ok">${t('sql.connect')}</button>` }));
  SK.dialog('revoke', (d) => {
    const f = SK.file(d.fid); const v = verOf(f, Number(d.n));
    const used = sessionsOf(f.id, v.n);
    return { title: t('revoke.title', { n: v.n }), small: true, body: `<div class="sk-dialog__body"><p>${t('revoke.body', { n: v.n, cur: f.current })}</p>${used.length ? `<div class="sk-note" style="display:block">${ic('users')}<div><b>${t('revoke.affected')}</b>　${used.map((s) => esc(sessionLabel(s))).join('、')}</div></div>` : `<p class="sk-hint">${t('revoke.noUse')}</p>`}</div>`, foot: `<button class="sk-btn sk-btn--ghost" data-act="close-dialog" data-autofocus>${t('common.cancel')}</button><button class="sk-btn sk-btn--danger" data-act="revoke-ok"${used.length ? '' : ' disabled'}>${t('revoke.ok')}</button>` };
  });
  SK.dialog('rename-file', (d) => ({ title: t('menu.rename'), small: true, body: `<div class="sk-dialog__body"><div class="sk-field"><label>${t('file.name')}</label><input class="sk-input" data-model="renameValue" value="${esc(SK.file(d.fid).name)}" aria-label="${esc(t('file.name'))}"></div></div>`, foot: `<button class="sk-btn sk-btn--ghost" data-act="close-dialog">${t('common.cancel')}</button><button class="sk-btn sk-btn--primary" data-act="rename-file-save" data-autofocus>${t('common.save')}</button>` }));
  SK.dialog('new-version', (d) => {
    const f = SK.file(d.fid); const last = [...f.versions].reverse().find((v) => v.state === 'ok');
    return { title: t('file.newVersion'), small: true, body: `<div class="sk-dialog__body"><div class="sk-upload">${ic('upload')}<div class="sk-upload__body"><div class="sk-upload__name">${esc(f.name)}</div><div class="sk-upload__meta">${t('nv.meta', { next: f.versions[f.versions.length - 1].n + 1, cur: f.current })}</div></div></div>${last && last.sheets && last.sheets.length > 1 ? `<div class="sk-field" style="margin-top:16px"><label>${t('imp.worksheet')}</label><select class="sk-select" data-change="nv-sheet">${last.sheets.map((s) => `<option>${esc(s.name)}</option>`).join('')}</select></div>` : ''}<div class="sk-notice sk-notice--info" style="margin-top:16px">${ic('info')}<div>${t('nv.body')}</div></div></div>`, foot: `<button class="sk-btn sk-btn--ghost" data-act="close-dialog">${t('common.cancel')}</button><button class="sk-btn sk-btn--primary" data-act="new-version-ok" data-autofocus>${t('nv.ok')}</button>` };
  });

  /* ---------- 菜单与交互 ---------- */
  SK.menu('file', (m) => {
    const f = SK.file(m.id);
    const hasOk = f.versions.some((v) => v.state === 'ok');
    const canRevoke = f.versions.some((v) => v.state === 'ok' && v.n !== f.current);
    return [SK.menuItem('open-file', t('file.view'), { id: f.id, icon: 'eye' }), SK.menuItem('file-rename', t('menu.rename'), { id: f.id, icon: 'pencil' }), SK.menuSep(), SK.menuItem('file-new-version', t('file.newVersion'), { id: f.id, icon: 'upload', disabled: !hasOk }), SK.menuItem('revoke-open', t('file.revoke'), { id: `${f.id}:${f.current}`, v: 'menu', icon: 'ban', danger: true, disabled: !canRevoke })].join('');
  });
  A('space-list', () => SK.go('#/space'));
  A('open-file', (el) => SK.go('#/space/' + el.dataset.id));
  A('pick-version', (el) => { const v = verOf(SK.curFile(), Number(el.dataset.id)); if (v && v.state === 'ok') SK.go(`#/space/${S.space.fileId}/v/${v.n}`); });
  A('space-upload', () => openImport('space'));
  A('file-menu', (el) => SK.openMenu('file', el, { id: el.dataset.id }));
  A('file-rename', (el) => { S.ui.renameValue = SK.file(el.dataset.id).name; SK.openDialog('rename-file', { fid: el.dataset.id }); });
  M('renameValue', (el) => { S.ui.renameValue = el.value; });
  A('rename-file-save', () => { const v = (S.ui.renameValue || '').trim(); if (!v) return; SK.file(S.ui.dialog.fid).name = v; SK.closeDialog(); SK.toast(t('toast.renamed'), { icon: 'check-c' }); rerender(); });
  A('file-new-version', (el) => SK.openDialog('new-version', { fid: el.dataset.id }));
  A('new-version-ok', () => {
    const f = SK.file(S.ui.dialog.fid);
    const src = [...f.versions].reverse().find((v) => v.state === 'ok');
    const n = f.versions[f.versions.length - 1].n + 1;
    f.versions.push({ n, date: nowStamp().slice(0, 10), state: 'ok', note: null, sheets: JSON.parse(JSON.stringify(src.sheets)) });
    f.current = n; S.space.version = n; S.space.ws = null;
    SK.closeDialog(); SK.toast(t('toast.newVersion', { n }), { icon: 'check-c' }); rerender();
  });

  M('space-version', (el) => { S.space.version = Number(el.value); S.space.ws = null; SK.go(`#/space/${S.space.fileId}/v/${el.value}`); });
  M('space-rows', (el) => {
    const n = Number(el.value);
    S.space.rowsErr = !(Number.isInteger(n) && n >= 1 && n <= 50);
    if (!S.space.rowsErr) S.space.rows = n;
    const sc = document.querySelector('.sk-scroll'); const top = sc ? sc.scrollTop : 0;
    rerender();
    const sc2 = document.querySelector('.sk-scroll'); if (sc2) sc2.scrollTop = top;
    const input = document.querySelector('[data-change="space-rows"]'); if (input) { input.focus(); input.select(); }
  });
  M('space-ws', (el) => { S.space.ws = el.value; rerender(); });
  M('space-target', (el) => { S.space.target = el.value; if (S.ui.dialog) SK.renderOverlay(); else rerender(); });
  A('file-join', (el) => {
    const f = SK.file(el.dataset.id); const v = curVer(f); const tg = target(); if (!tg) return;
    const sheet = f.kind === 'db' ? null : (v.sheets || []).find((s) => s.name === S.space.ws) || v.sheets[0];
    tg.sources.push({ fid: f.id, v: v.n, sheet: sheet ? sheet.name : undefined });
    SK.toast(t('toast.joined', { session: sessionLabel(tg), part: sheet ? t('toast.joinedSheet', { sheet: sheet.name }) : '' }), { icon: 'check-c', act: 'goto-joined', actLabel: t('toast.openSession') });
    rerender();
  });
  A('goto-joined', () => SK.go('#/s/' + (S.space.target || DATA.sessions[0].id)));

  A('note-edit', () => { const f = SK.curFile(); const v = curVer(f); S.ui.noteEdit = true; S.ui.noteFor = `${f.id}:${v.n}`; S.ui.note = v.note ? { ...v.note } : { grain: '', text: '' }; rerender(); });
  A('note-cancel', () => { S.ui.noteEdit = false; S.ui.noteConflict = false; rerender(); });
  M('noteGrain', (el) => { S.ui.note.grain = el.value; });
  M('noteText', (el) => { S.ui.note.text = el.value; });
  A('note-save', () => {
    const f = SK.curFile(); const v = curVer(f);
    if (S.ui.noteConflict) { S.ui.noteConflict = false; rerender(); return; } // 冲突提示后保留输入，再次确认即保存
    if (!S.ui.note.grain.trim() || !S.ui.note.text.trim()) return;
    v.note = { rev: (v.note ? v.note.rev : 0) + 1, grain: S.ui.note.grain.trim(), text: S.ui.note.text.trim() };
    S.ui.noteEdit = false; SK.toast(t('toast.noteSaved'), { icon: 'check-c' }); rerender();
  });

  A('revoke-open', (el) => {
    const [fid, n] = el.dataset.id.split(':');
    if (el.dataset.v === 'menu') { const f = SK.file(fid); const v = [...f.versions].reverse().find((x) => x.n !== f.current && x.state === 'ok'); SK.openDialog('revoke', { fid, n: v.n }); return; }
    SK.openDialog('revoke', { fid, n });
  });
  A('revoke-ok', () => {
    const { fid, n } = S.ui.dialog; const f = SK.file(fid); const v = verOf(f, Number(n));
    v.state = 'revoked'; v.note = null; if (!v.why) v.why = '';
    if (f.current === v.n) { const next = [...f.versions].reverse().find((x) => x.state === 'ok'); f.current = next ? next.n : null; }
    for (const s of sessionsOf(fid, v.n)) {
      for (const x of s.sources) if (x.fid === fid && x.v === v.n) x.revoked = true;
      for (const a of s.turns) if (a.t === 'answer' && a.source && a.source.files.some((x) => x.fid === fid && x.v === v.n)) { a.revoked = t('toast.revokedAnswer', { name: f.name, n: v.n }); a.files = []; a.evidence = null; }
    }
    SK.closeDialog(); SK.toast(t('toast.revoked', { n: v.n }), { icon: 'ban' });
    if (f.current == null) SK.go('#/space'); else { S.space.version = f.current; S.space.ws = null; rerender(); }
  });

  // 导入
  A('import-continue', (el) => openImport('pending', el.dataset.id));
  A('imp-pick', (el) => SK.openMenu('imp-pick', el, { align: 'start' }));
  A('imp-sample', (el) => { const d = S.ui.dialog; d.sample = el.dataset.v; d.sheet = null; d.encoding = 'utf8'; d.delimiter = 'auto'; SK.closeMenu(); SK.renderOverlay(); });
  M('imp-encoding', (el) => { S.ui.dialog.encoding = el.value; SK.renderOverlay(); });
  M('imp-delimiter', (el) => { S.ui.dialog.delimiter = el.value; SK.renderOverlay(); });
  M('imp-sheet', (el) => { S.ui.dialog.sheet = el.value; SK.renderOverlay(); });
  A('imp-fix-encoding', () => { S.ui.dialog.encoding = 'gb'; SK.renderOverlay(); });
  A('imp-fix-delimiter', () => { const d = S.ui.dialog; d.delimiter = d.sample === 'tsv' ? 'tab' : 'auto'; SK.renderOverlay(); });
  A('imp-ok', () => {
    const d = S.ui.dialog; const sp = SAMPLES[d.sample]; const parsed = parse(d);
    const sheet = sp.kind === 'xlsx' ? { name: sp.sheets[d.sheet].name, rows: 320, cols: sp.sheets[d.sheet].head.map((h) => [h, h.includes('数') ? '数值' : '文本', '']), head: sp.sheets[d.sheet].head, preview: sp.sheets[d.sheet].rows } : { name: '', rows: 128, cols: sp.head.map((h) => [h, /金额|数/.test(h) ? '数值' : '文本', '']), head: sp.head, preview: parsed.rows };
    let f;
    if (d.fid) { f = SK.file(d.fid); const v = f.versions[0]; Object.assign(v, { state: 'ok', why: undefined, sheets: [sheet] }); f.current = v.n; f.created = nowStamp(); }
    else {
      f = { id: 'f' + ++DATA.seq, name: sp.label, kind: sp.kind, created: nowStamp(), current: 1, versions: [{ n: 1, date: nowStamp().slice(0, 10), state: 'ok', note: null, sheets: [sheet] }] };
      DATA.files.push(f);
    }
    const first = f.versions[0].sheets[0];
    const binding = { fid: f.id, v: f.versions[0].n, sheet: first.name || undefined };
    SK.closeDialog();
    if (d.target === 'composer' || d.target === 'space') {
      const s = SK.cur();
      (s ? s.draftSources : S.newSources).push(binding);
      SK.toast(t('toast.importedComposer'), { icon: 'check-c' });
      if (d.target === 'space') SK.go('#/space/' + f.id); else rerender();
    } else { SK.toast(t('toast.imported'), { icon: 'check-c' }); S.space.version = f.current; S.space.ws = null; rerender(); }
  });

  // 从数据空间添加
  A('pick-file', (el) => { const d = S.ui.dialog; d.fileId = el.dataset.id; d.v = null; d.sheet = null; SK.renderOverlay(); });
  M('pick-version', (el) => { S.ui.dialog.v = Number(el.value); S.ui.dialog.sheet = null; SK.renderOverlay(); });
  M('pick-sheet', (el) => { S.ui.dialog.sheet = el.value; SK.renderOverlay(); });
  A('pick-ok', () => {
    const d = S.ui.dialog; const f = SK.file(d.fileId); const v = verOf(f, d.v) || verOf(f, f.current); const sheet = v.sheets ? v.sheets.find((s) => s.name === d.sheet) || v.sheets[0] : null;
    const s = SK.cur();
    (s ? s.draftSources : S.newSources).push({ fid: f.id, v: v.n, sheet: sheet ? sheet.name : undefined });
    SK.closeDialog(); SK.toast(t('toast.picked'), { icon: 'check-c' }); rerender();
  });

  // 连接 SQLite
  M('sqlPath', (el) => { S.ui.sqlPath = el.value; const b = document.querySelector('[data-act="sqlite-ok"]'); if (b) b.disabled = !el.value.trim(); });
  A('sqlite-ok', () => {
    const tg = target();
    if (tg) tg.sources.push({ fid: 'f4', v: SK.file('f4').current });
    else { const s = SK.cur(); if (s) s.sources.push({ fid: 'f4', v: SK.file('f4').current }); }
    SK.closeDialog(); SK.toast(t('toast.sqlite'), { icon: 'check-c' }); rerender();
  });

  // 查询
  M('sql', (el) => { S.space.sql = el.value; });
  A('sql-run', () => {
    const sql = (S.space.sql || '').trim(); const f = SK.curFile();
    if (!sql) return;
    if (/refund_rate/.test(sql)) { S.space.sqlState = 'error'; rerender(); return; }
    if (/SELECT \*/i.test(sql)) { S.space.sqlState = 'limit'; rerender(); return; }
    S.space.sqlState = 'running'; rerender();
    SK.later(() => {
      const last = f.versions[f.versions.length - 1]; const n = last.n + 1;
      const isCount = /COUNT\(/i.test(sql);
      f.versions.push({ n, date: nowStamp().slice(0, 10), state: 'ok', query: sql, params: '', cols: isCount ? [['orders', '整数', '']] : last.cols, head: isCount ? ['orders'] : last.head, preview: isCount ? [['412']] : last.preview, rows: isCount ? 1 : last.rows });
      f.current = n; S.space.version = n; S.space.sqlState = null;
      SK.toast(t('toast.queryVersion', { n }), { icon: 'check-c' }); rerender();
    }, 1100);
  });
  A('sql-refresh', () => {
    const f = SK.curFile(); const v = curVer(f);
    S.space.sql = v.query; S.space.sqlState = 'running'; rerender();
    SK.later(() => {
      const n = f.versions[f.versions.length - 1].n + 1;
      f.versions.push({ ...v, n, date: nowStamp().slice(0, 10) });
      f.current = n; S.space.version = n; S.space.sqlState = null;
      SK.toast(t('toast.queryRefreshed', { n }), { icon: 'refresh' }); rerender();
    }, 1100);
  });

  return { side, main, openImport, sessionOptions };
})();
