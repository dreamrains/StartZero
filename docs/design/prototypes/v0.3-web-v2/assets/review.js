/* StartZero · V0.3 Web 交互稿 · 评审索引
   交互稿专用的侧边面板：列出全部状态与场景，点一下直达。不进入产品。 */
'use strict';

const Review = (() => {
  const t = SK.t, esc = SK.esc, ic = SK.ic, S = SK.S;
  const GROUPS = [['session', 'review.g.session'], ['thread', 'review.g.thread'], ['run', 'review.g.run'], ['ask', 'review.g.ask'], ['space', 'review.g.space'], ['settings', 'review.g.settings'], ['global', 'review.g.global']];

  /** 进入场景前清掉上一场景留下的临时状态 */
  function clean() {
    Object.assign(S.ui, { offline: null, noModel: false, unknown: false, loading: false, search: false, edit: null, queueEdit: null, noteEdit: false, noteConflict: false, sqlState: null, migrateError: null, forceAsk: false, bigChart: null, tableAll: null });
    S.listQuery = '';
    S.collapsed = false;
    S.ui.dimiss.clear();
    S.space.sql = '';
  }
  function show(hash, fn) {
    SK.closeDialog();
    if (location.hash !== hash) history.replaceState(null, '', hash);
    SK.route();
    if (fn) fn();
  }
  function openS(id, fn) {
    const s = SK.session(id);
    if (!s) return;
    if (s.project) { const p = SK.project(s.project); if (p) p.collapsed = false; }
    show('#/s/' + id, fn);
  }
  const S1 = (fn) => openS('s1', fn);
  const click = (sel) => { const el = document.querySelector(sel); if (el) el.click(); };
  const see = (id) => { const n = document.getElementById(id); if (n) n.scrollIntoView({ block: 'center' }); };
  const askOf = (id) => { for (const s of DATA.sessions) { const k = s.turns.find((x) => x.t === 'ask' && x.id === id); if (k) return k; } return null; };
  const askStep = (n) => openS('s2', () => { const k = askOf('k2'); k.step = n; SK.render(); see('ask-k2'); });
  const space = (id, fn) => show('#/space' + (id ? '/' + id : ''), fn);
  const set = (pane, fn) => { clean(); Settings.open(pane); if (fn) fn(); };

  // prettier-ignore
  const ITEMS = [
    ['session', 'review.s1', () => openS('s1')],
    ['session', 'review.s2', () => openS('s2')],
    ['session', 'review.s3', () => openS('s3')],
    ['session', 'review.s4', () => openS('s4')],
    ['session', 'review.s9', () => openS('s9')],
    ['session', 'review.s5', () => openS('s5')],
    ['session', 'review.s6', () => openS('s6')],
    ['session', 'review.s8', () => openS('s8')],
    ['session', 'review.new', () => show('#/new')],
    ['session', 'review.rowMenu', () => openS('s1', () => click('.sk-row[data-id="s1"] [data-act="session-menu"]'))],
    ['session', 'review.search', () => openS('s1', () => { S.ui.search = true; S.listQuery = '退款'; SK.render(); })],
    ['session', 'review.searchNone', () => openS('s1', () => { S.ui.search = true; S.listQuery = 'zzz'; SK.render(); })],
    ['session', 'review.loading', () => openS('s1', () => { S.ui.loading = true; SK.render(); })],
    ['session', 'review.collapsed', () => openS('s1', () => { S.collapsed = true; SK.render(); })],

    ['thread', 'review.processFailed', () => openS('s3', () => { SK.open.process.add('r5'); SK.render(); })],
    ['thread', 'review.processWait', () => S1(() => { SK.open.process.add('r1'); SK.render(); })],
    ['thread', 'review.processUsage', () => openS('s8', () => { SK.open.process.add('r11'); SK.render(); })],
    ['thread', 'review.partial', () => openS('s2', () => { SK.open.evidence.add('a2'); SK.render(); see('items-a2'); })],
    ['thread', 'review.oldVersion', () => openS('s9')],
    ['thread', 'review.narrowed', () => openS('s7')],
    ['thread', 'review.english', () => openS('s6')],
    ['thread', 'review.editMsg', () => S1(() => click('[data-act="edit-msg"][data-id="u1"]'))],
    ['thread', 'review.usage', () => S1(() => SK.openDialog('usage', { id: 'a1' }))],
    ['thread', 'review.repro', () => S1(() => SK.openDialog('repro', {}))],
    ['thread', 'review.answerMore', () => S1(() => click('.sk-answer + .sk-actions [data-act="answer-more"]'))],
    ['thread', 'review.sendNew', () => show('#/new', () => { S.newDraft = '按渠道看一下近三个月的退款率'; SK.render(); Chat.send(); })],
    ['thread', 'review.sendDirect', () => openS('s6', () => { SK.session('s6').draft = '环比和同比的区别是什么？'; SK.render(); Chat.send(); })],
    ['thread', 'review.sendAsk', () => show('#/new', () => { S.ui.forceAsk = true; S.newDraft = '按财务口径统计净额'; SK.render(); Chat.send(); })],

    ['run', 'review.runSupplement', () => S1()],
    ['run', 'review.runQueue', () => S1(() => {
      SK.session('s1').queue = [{ id: 'q1', text: '再把 10 月的图单独导出一份', state: 'queued' }, { id: 'q2', text: '顺便看一下经销商的占比', state: 'queued' }];
      SK.render();
    })],
    ['run', 'review.runHeld', () => S1(() => {
      const s = SK.session('s1');
      s.turns[s.turns.length - 1].stage = 'review';
      s.turns[s.turns.length - 1].elapsed = 40;
      s.queue = [{ id: 'q1', text: '再把 10 月的图单独导出一份', state: 'held' }];
      SK.render();
    })],
    ['run', 'review.stopped', () => openS('s4')],
    ['run', 'review.suppApplied', () => S1(() => { SK.session('s1').turns.find((x) => x.id === 'u3').supp.state = 'applied'; SK.render(); })],
    ['run', 'review.unknown', () => S1(() => { S.ui.unknown = true; S.ui.offline = 'reconnecting'; SK.render(); })],
    ['run', 'review.sources', () => S1(() => click('.sk-head [data-act="sources"]'))],
    ['run', 'review.modeMenu', () => S1(() => click('.sk-composer [data-act="mode"]'))],
    ['run', 'review.plusMenu', () => S1(() => click('.sk-composer [data-act="plus"]'))],
    ['run', 'review.queueEdit', () => S1(() => click('.sk-queue [data-act="queue-edit"]'))],

    ['ask', 'review.askSingle', () => askStep(0)],
    ['ask', 'review.askMulti', () => askStep(1)],
    ['ask', 'review.askText', () => askStep(2)],
    ['ask', 'review.askError', () => openS('s2', () => { const k = askOf('k2'); k.step = 0; k.answers[0] = { error: true }; SK.render(); see('ask-k2'); })],
    ['ask', 'review.askSubmitted', () => openS('s7', () => { SK.open.ask.add('k3'); SK.render(); })],
    ['ask', 'review.askChanged', () => openS('s7', () => see('ask-k1'))],
    ['ask', 'review.askInvalid', () => openS('s7', () => see('ask-k4'))],

    ['space', 'review.spaceList', () => space(null, () => click('.sk-table tbody [data-act="file-menu"]'))],
    ['space', 'review.spaceDetail', () => space('f1')],
    ['space', 'review.spaceRows', () => space('f1', () => { S.space.rowsErr = true; SK.render(); })],
    ['space', 'review.spaceMany', () => space('f1', () => { S.space.rows = 50; SK.render(); })],
    ['space', 'review.spaceEmpty', () => space('f7')],
    ['space', 'review.spaceRevoked', () => space('f5')],
    ['space', 'review.spaceMissing', () => space('f8')],
    ['space', 'review.spaceCorrupt', () => space('f9')],
    ['space', 'review.spacePending', () => space('f2')],
    ['space', 'review.import', () => space(null, () => Space.openImport('composer'))],
    ['space', 'review.noteEdit', () => space('f1', () => click('[data-act="note-edit"]'))],
    ['space', 'review.noteConflict', () => space('f1', () => { click('[data-act="note-edit"]'); S.ui.noteConflict = true; SK.render(); })],
    ['space', 'review.newVersion', () => space('f1', () => SK.openDialog('new-version', { fid: 'f1' }))],
    ['space', 'review.revoke', () => space('f1', () => SK.openDialog('revoke', { fid: 'f1', n: 1 }))],
    ['space', 'review.pick', () => S1(() => SK.openDialog('pick-file', { fileId: 'f1', v: 2, sheet: '月度汇总' }))],
    ['space', 'review.sqliteDialog', () => S1(() => SK.openDialog('sqlite', {}))],
    ['space', 'review.sqlite', () => space('f4')],
    ['space', 'review.sqlError', () => space('f4', () => { S.space.sql = 'SELECT order_id, refund_rate FROM orders'; S.space.sqlState = 'error'; SK.render(); })],
    ['space', 'review.sqlLimit', () => space('f4', () => { S.space.sql = 'SELECT * FROM orders'; S.space.sqlState = 'limit'; SK.render(); })],

    ['settings', 'review.setAppearance', () => set('appearance')],
    ['settings', 'review.setRun', () => set('run')],
    ['settings', 'review.setModel', () => set('model')],
    ['settings', 'review.setEffective', () => set('model', () => { S.ui.showEffective = true; SK.renderOverlay(); })],
    ['settings', 'review.setModelErr', () => set('model', () => { S.ui.modelErr = 'auth'; SK.renderOverlay(); })],
    ['settings', 'review.setData', () => set('data')],
    ['settings', 'review.setMigrate', () => set('data', () => SK.openDialog('migrate', { to: 'E:\\StartZero\\data' }))],
    ['settings', 'review.setMigrateErr', () => set('data', () => SK.openDialog('migrate', { to: 'E:\\StartZero\\data', forceError: 'notEmpty' }))],
    ['settings', 'review.setOldCopy', () => set('data', () => { S.dataPath = 'E:\\StartZero\\data'; S.ui.oldCopy = true; SK.renderOverlay(); })],
    ['settings', 'review.setAbout', () => set('about')],

    ['global', 'review.noModel', () => S1(() => { S.ui.noModel = true; S.ui.saved = false; SK.render(); })],
    ['global', 'review.offline', () => S1(() => { S.ui.offline = 'reconnecting'; SK.render(); })],
    ['global', 'review.dead', () => show('#/s/s1', () => { S.ui.offline = 'dead'; SK.render(); })],
  ];

  function render() {
    const panel = document.getElementById('rv-panel');
    panel.hidden = !S.ui.review;
    if (!S.ui.review) return;
    panel.innerHTML = `<div class="rv-head">${ic('list')}<span>${esc(t('review.title'))}</span><span class="sk-spacer"></span><button class="sk-iconbtn" data-act="rv-toggle" aria-label="${esc(t('common.close'))}">${ic('x')}</button></div>
      <div class="rv-body">${GROUPS.map(([g, label]) => `<div class="rv-group">${esc(t(label))}</div>${ITEMS.filter((x) => x[0] === g).map((x) => `<button class="rv-item" data-rv-item="${esc(x[1])}">${esc(t(x[1]))}</button>`).join('')}`).join('')}</div>
      <div class="rv-foot">
        <div class="sk-field"><label>${esc(t('settings.theme'))}</label><div class="sk-seg">${[['light', 'theme.light'], ['dark', 'theme.dark'], ['system', 'theme.system']].map(([v, k]) => `<button class="sk-seg__tab${S.themePref === v ? ' is-active' : ''}" data-act="rv-theme" data-id="${v}">${esc(t(k))}</button>`).join('')}</div></div>
        <div class="sk-field"><label>${esc(t('settings.language'))}</label><div class="sk-seg"><button class="sk-seg__tab${S.lang === 'zh' ? ' is-active' : ''}" data-act="rv-lang" data-id="zh">简体中文</button><button class="sk-seg__tab${S.lang === 'en' ? ' is-active' : ''}" data-act="rv-lang" data-id="en">English</button></div></div>
        <button class="sk-btn sk-btn--secondary sk-btn--sm" data-act="rv-reset" style="justify-self:start">${ic('refresh', 'ic-14')}${esc(t('review.reset'))}</button>
      </div>`;
  }

  function init() {
    SK.action('rv-toggle', () => { S.ui.review = !S.ui.review; render(); });
    SK.action('rv-theme', (el) => { S.themePref = el.dataset.id; SK.applyTheme(); SK.savePrefs(); SK.render(); });
    SK.action('rv-lang', (el) => { S.lang = el.dataset.id; SK.applyLang(); SK.savePrefs(); SK.render(); });
    SK.action('rv-reset', () => location.reload());
    document.getElementById('rv-panel').addEventListener('click', (e) => {
      const b = e.target.closest('[data-rv-item]');
      if (!b) return;
      // 不让这次点击冒泡到文档层，否则会被当成「点击空白处」而关掉场景里刚打开的菜单
      e.stopPropagation();
      const item = ITEMS.find((x) => x[1] === b.dataset.rvItem);
      if (!item) return;
      clean();
      S.ui.review = false;
      item[2]();
      render();
    });
    render();
  }

  return { init, render };
})();
