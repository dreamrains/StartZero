/* StartZero · V0.3 Web 交互稿 · 设置视图
   外观与语言、运行与发送、模型连接、数据位置、关于。设置是居中的对话框。 */
'use strict';

const Settings = (() => {
  const t = SK.t, esc = SK.esc, ic = SK.ic, S = SK.S;
  const btn = (act, label, cls = 'sk-btn--ghost', more = '') => `<button class="sk-btn ${cls}" data-act="${act}"${more}>${label}</button>`;
  const A = SK.action, M = SK.model;
  const PANES = [['appearance', 'sun', 'settings.appearance'], ['run', 'play', 'settings.run'], ['model', 'key', 'settings.model'], ['data', 'folder', 'settings.data'], ['about', 'info', 'settings.about']];
  Object.assign(S.ui, { settingsPane: 'appearance', modelErr: null, modelErrText: '', testing: false, saved: true, showEffective: false, migrate: null, oldCopy: false });
  S.dataPath = 'E:\\StartZero\\data';
  const DEFAULT_PATH = 'D:\\StartZero\\data';

  const field = (label, inner, extra = '') => `<div class="sk-field"><label>${label}</label>${inner}${extra}</div>`;
  const hint = (icon, text) => `<div class="sk-hint">${ic(icon)} ${text}</div>`;
  const choice = (name, v, on, title, desc) => `<label class="sk-choice"><input class="sk-opt__in" type="radio" name="${name}" data-change="${name}" value="${v}"${on ? ' checked' : ''}><span class="sk-radio"></span><span class="sk-choice__body"><span class="sk-choice__name">${title}</span><span class="sk-choice__desc">${desc}</span></span></label>`;

  function appearance() {
    const th = [['light', '', t('theme.light')], ['dark', 'sk-mini--dark', t('theme.dark')], ['system', 'sk-mini--auto', t('theme.system')]];
    return `<h3>${t('settings.appearance')}</h3><p class="sk-settings__desc">${t('settings.appearanceDesc')}</p><div class="sk-form">
      <div class="sk-field"><label>${t('settings.theme')}</label><div class="sk-theme-pick">${th.map(([v, cls, label]) => `<label class="sk-theme-opt"><input class="sk-opt__in" type="radio" name="set-theme" data-change="set-theme" value="${v}"${S.themePref === v ? ' checked' : ''}><span class="sk-mini ${cls}"></span><span class="sk-theme-opt__name">${label}</span></label>`).join('')}</div></div>
      ${field(esc(t('settings.language')), `<select class="sk-select" data-change="set-lang" aria-label="${esc(t('settings.language'))}"><option value="zh"${S.lang === 'zh' ? ' selected' : ''}>简体中文</option><option value="en"${S.lang === 'en' ? ' selected' : ''}>English</option></select>`, `<div class="sk-hint">${t('settings.languageHint')}</div>`)}</div>`;
  }

  function run() {
    return `<h3>${t('settings.run')}</h3><p class="sk-settings__desc">${t('settings.runDesc')}</p><div class="sk-form">
      <div class="sk-field"><label>${t('settings.sendWhenRunning')}</label>
        ${choice('set-send', 'supplement', S.prefs.sendMode === 'supplement', t('mode.supplement'), t('mode.supplementDesc'))}
        ${choice('set-send', 'next', S.prefs.sendMode === 'next', t('mode.next'), t('mode.nextDesc'))}
        <div class="sk-hint">${t('settings.sendHint')}</div></div></div>`;
  }

  function model() {
    const m = S.model;
    const err = S.ui.modelErr;
    const notice = err ? `<div class="sk-notice sk-notice--err" role="alert">${ic('alert')}<div><b>${esc(t('model.errTitle.' + err))}</b>　${esc(t('model.errBody.' + err))}</div></div>` : '';
    // 能力三态：支持 / 明确不支持 / 未知；服务与身份两项只给具体值
    const ability = [['service', 'model.ab.service', 'OpenAI 兼容（Chat Completions）', ''], ['identity', 'model.ab.identity', m.modelId + ' · api.example.com', ''], ['reasoning', 'model.ab.reasoning', '', 'ok'], ['tool', 'model.ab.tool', '', 'ok'], ['structured', 'model.ab.structured', '', 'no'], ['vision', 'model.ab.vision', '', 'unknown']];
    const abBadge = (k) => `<span class="sk-badge sk-badge--${k === 'ok' ? 'ok' : k === 'no' ? 'warn' : ''}">${k === 'ok' ? ic('check') : k === 'no' ? ic('x') : ic('unknown')}${{ ok: t('model.v.support'), no: t('model.v.unsupported'), unknown: t('common.unknown') }[k]}</span>`;
    const eff = [['baseUrl', esc(m.baseUrl), t('model.src.saved')], ['modelId', esc(m.modelId), t('model.src.saved')], ['apiKey', t('model.v.configured'), t('model.src.saved')], ['reasoning', t('model.v.unset'), t('model.src.default')], ['reviewReasoning', t('model.v.unset'), t('model.src.follow')], ['context', '128,000', t('model.src.spec')], ['maxInput', '100,000', t('model.src.calc')], ['maxOutput', '8,000', t('model.src.spec')]];
    return `<h3>${t('settings.model')}</h3><p class="sk-settings__desc">${t('settings.modelDesc')}</p>
      ${S.ui.saved ? `<div class="sk-hint" style="margin:-8px 0 16px">${ic('check-c')} <b style="font-weight:500;color:var(--text)">${t('model.effective')}</b> ${esc(m.modelId)} · ${t('model.effectiveMore')}</div>` : `<div class="sk-notice sk-notice--warn">${ic('alert')}<div><b>${t('notice.noModel')}</b></div></div>`}
      ${notice ? `<div style="margin-top:16px">${notice}</div>` : ''}
      <div class="sk-form" style="margin-top:16px">
      ${field(esc(t('model.provider')), `<select class="sk-select"><option>OpenAI 兼容（Chat Completions）</option></select>`)}
      ${field(esc(t('model.baseUrl')), `<input class="sk-input sk-input--mono" data-model="model.baseUrl" value="${esc(m.baseUrl)}"${err === 'form' ? ' aria-invalid="true"' : ''}>`, err === 'form' ? `<div class="sk-field__err">${ic('alert')}${t('model.errBody.form')}</div>` : '')}
      <div class="sk-grid2">${field(esc(t('model.modelId')), `<input class="sk-input sk-input--mono" data-model="model.modelId" value="${esc(m.modelId)}">`)}
      ${field(esc(t('model.apiKey')), `<input class="sk-input" type="password" data-model="model.apiKeyInput" value="${esc(m.apiKeyInput || '')}" placeholder="${esc(t('model.keyPlaceholder'))}" autocomplete="off">${hint('check-c', t('model.keySaved'))}`)}</div>
      <div class="sk-grid2">${field(esc(t('model.reasoning')), `<input class="sk-input" data-model="model.reasoning" value="${esc(m.reasoning)}" placeholder="${esc(t('model.reasoningPh'))}">`)}${field(esc(t('model.reviewReasoning')), `<input class="sk-input" data-model="model.reviewReasoning" value="${esc(m.reviewReasoning)}" placeholder="${esc(t('model.reviewReasoningPh'))}">`)}</div>
      <div class="sk-grid2" style="grid-template-columns:repeat(3,minmax(0,1fr))">${field(esc(t('model.context')), `<input class="sk-input" data-model="model.context" value="${esc(m.context)}" placeholder="${esc(t('model.phDefault'))}">`)}${field(esc(t('model.maxInput')), `<input class="sk-input" data-model="model.maxInput" value="${esc(m.maxInput)}" placeholder="${esc(t('model.phDefault'))}">`)}${field(esc(t('model.maxOutput')), `<input class="sk-input" data-model="model.maxOutput" value="${esc(m.maxOutput)}" placeholder="${esc(t('model.phDefault'))}">`)}</div>
      <div><div class="sk-section-t">${t('model.ability')}</div><div class="sk-abl">${ability.map(([k, label, val, st]) => `<div class="sk-abl__row"><span class="sk-abl__name">${t(label)}</span><span class="sk-abl__val">${esc(val)}</span>${st ? abBadge(st) : '<span></span>'}</div>`).join('')}</div></div>
      <button class="sk-link" data-act="toggle-effective" style="justify-self:start">${t(S.ui.showEffective ? 'model.hideEffective' : 'model.showEffective')}</button>
      ${S.ui.showEffective ? `<div class="sk-table-wrap"><table class="sk-table sk-table--compact"><thead><tr><th>${esc(t('model.colField'))}</th><th>${esc(t('model.colValue'))}</th><th>${esc(t('model.colSource'))}</th></tr></thead><tbody>${eff.map(([k, v, src]) => `<tr><td>${esc(t('model.' + k))}</td><td>${v}</td><td class="is-muted">${src}</td></tr>`).join('')}</tbody></table></div>` : ''}
      ${notice ? '' : ''}
      <div style="display:flex;gap:8px"><button class="sk-btn sk-btn--primary" data-act="model-test"${S.ui.testing ? ' disabled' : ''}>${S.ui.testing ? ic('loader', 'sk-spin') : ''}${t(S.ui.testing ? 'model.testing' : 'model.test')}</button>${btn('model-reset', t('model.reset'))}</div></div>`;
  }

  function data() {
    const custom = S.dataPath !== DEFAULT_PATH;
    return `<h3>${t('settings.data')}</h3><p class="sk-settings__desc">${t('settings.dataDesc')}</p><div class="sk-form">
      <div class="sk-field"><label>${t('data.current')}</label><div class="sk-path">${ic('folder')}<span class="sk-path__val">${esc(S.dataPath)}</span>${btn('data-change', t('data.change'), 'sk-btn--secondary sk-btn--sm')}</div><div class="sk-hint">${custom ? t('data.srcCustom') : t('data.srcDefault')}</div></div>
      ${custom ? `<div class="sk-notice sk-notice--warn">${ic('info')}<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap"><span>${t('data.notDefault')}</span>${btn('data-back', t('data.backDefault'), 'sk-btn--secondary sk-btn--sm', ' style="margin-left:auto"')}</div></div>` : ''}
      ${S.ui.oldCopy ? `<div class="sk-field"><label>${t('data.oldCopy')}</label><div class="sk-path">${ic('folder')}<span class="sk-path__val">${esc(DEFAULT_PATH)} · ${t('data.freeable', { size: '1.2 GB' })}</span>${btn('data-clean', t('data.clean'), 'sk-btn--text-danger sk-btn--sm')}</div><div class="sk-hint">${t('data.oldCopyHint')}</div></div>` : ''}
      ${S.ui.migrateError ? `<div class="sk-notice sk-notice--err" role="alert">${ic('alert')}<div><b>${t('data.migrateFailed')}</b>　${esc(t('data.err.' + S.ui.migrateError))}</div></div>` : ''}
    </div>`;
  }

  function about() {
    return `<div class="sk-about"><div class="sk-logo" style="width:40px;height:40px;border-radius:12px">${ic('logo', 'ic-20')}</div><div class="sk-about__name">StartZero</div><div class="sk-about__ver">${t('about.version')}</div><p class="sk-settings__desc" style="margin-top:12px">${t('about.body')}</p><div class="sk-dl"><dt>${t('about.path')}</dt><dd class="sk-mono">${esc(S.dataPath)}</dd></div></div>`;
  }
  const PANES_FN = { appearance, run, model, data, about };

  SK.dialog('settings', () => {
    const p = S.ui.settingsPane;
    return {
      title: t('settings.title'),
      body: `<div class="sk-settings"><nav class="sk-settings__nav" aria-label="${esc(t('settings.title'))}">${PANES.map(([k, icon, label]) => `<div class="sk-row${p === k ? ' is-active' : ''}" data-act="settings-pane" data-id="${k}" tabindex="0" role="button"${p === k ? ' aria-current="page"' : ''}>${ic(icon)}<span class="sk-row__title">${t(label)}</span></div>`).join('')}</nav><div class="sk-settings__pane">${(PANES_FN[p] || appearance)()}</div></div>`,
    };
  });

  SK.dialog('migrate', (d) => {
    if (d.stage === 'running') {
      const steps = [t('mig.waitWrite'), t('mig.copying'), t('mig.verify')];
      return { title: t('mig.runningTitle'), small: true, body: `<div class="sk-dialog__body"><div class="sk-migsteps">${steps.map((s, i) => `<div class="sk-migstep${i < d.step ? ' is-done' : i === d.step ? ' is-on' : ''}">${ic(i < d.step ? 'check' : i === d.step ? 'loader' : 'circle', i === d.step ? 'sk-spin' : '')}<span>${s}</span></div>`).join('')}</div><div class="sk-progress"><i style="width:${Math.round((d.step / 3) * 100)}%"></i></div><p class="sk-hint" style="margin-top:10px">${t('mig.runningHint')}</p></div>` };
    }
    return { title: t('mig.title'), small: true, body: `<div class="sk-dialog__body"><dl class="sk-dl" style="margin-bottom:12px"><dt>${t('mig.from')}</dt><dd class="sk-mono">${esc(S.dataPath)}</dd><dt>${t('mig.to')}</dt><dd class="sk-mono">${esc(d.to || DEFAULT_PATH)}</dd><dt>${t('mig.size')}</dt><dd>${t('mig.sizeVal')}</dd></dl>${d.error ? `<div class="sk-notice sk-notice--err" role="alert">${ic('alert')}<div><b>${t('data.migrateFailed')}</b>　${esc(t('data.err.' + d.error))}</div></div>` : `<p class="sk-hint">${t('mig.hint')}</p>`}</div>`, foot: `<button class="sk-btn sk-btn--ghost" data-act="close-dialog" data-autofocus>${t('common.cancel')}</button><button class="sk-btn sk-btn--primary" data-act="migrate-start">${t('mig.ok')}</button>` };
  });
  SK.dialog('clean', () => ({ title: t('data.cleanTitle'), small: true, body: `<div class="sk-dialog__body"><p>${t('data.cleanBody', { path: DEFAULT_PATH })}</p><p class="sk-hint">${t('data.cleanHint')}</p></div>`, foot: `<button class="sk-btn sk-btn--ghost" data-act="close-dialog" data-autofocus>${t('common.cancel')}</button><button class="sk-btn sk-btn--danger" data-act="clean-ok">${t('data.clean')}</button>` }));

  function open(pane) {
    S.ui.settingsPane = pane || 'appearance';
    S.ui.modelErr = null;
    S.ui.testing = false;
    SK.openDialog('settings', {});
  }

  A('open-settings', () => open());
  A('settings-pane', (el) => { S.ui.settingsPane = el.dataset.id; S.ui.modelErr = null; SK.renderOverlay(); });
  M('set-theme', (el) => { S.themePref = el.value; SK.applyTheme(); SK.savePrefs(); SK.renderOverlay(); });
  M('set-lang', (el) => { S.lang = el.value; SK.applyLang(); SK.savePrefs(); SK.render(); });
  M('set-send', (el) => { S.prefs.sendMode = el.value; DATA.sessions.forEach((s) => { s.mode = el.value; }); SK.renderOverlay(); });
  ['baseUrl', 'modelId', 'reasoning', 'reviewReasoning', 'context', 'maxInput', 'maxOutput'].forEach((k) => M('model.' + k, (el) => { S.model[k] = el.value; }));
  M('model.apiKeyInput', (el) => { S.model.apiKeyInput = el.value; });
  A('toggle-effective', () => { S.ui.showEffective = !S.ui.showEffective; SK.renderOverlay(); });
  A('model-test', () => {
    const m = S.model;
    if (!/^https?:\/\/.+/.test(m.baseUrl.trim())) { S.ui.modelErr = 'form'; SK.renderOverlay(); return; }
    S.ui.modelErr = null; S.ui.testing = true; SK.renderOverlay();
    SK.later(() => {
      S.ui.testing = false;
      if (m.apiKeyInput === 'wrong') S.ui.modelErr = 'auth';
      else if (m.modelId === 'no-such-model') S.ui.modelErr = 'model';
      else { S.ui.saved = true; S.ui.noModel = false; S.model.apiKey = 'saved'; S.model.apiKeyInput = ''; SK.toast(t('toast.modelSaved'), { icon: 'check-c' }); }
      SK.renderOverlay(); SK.render();
    }, 1300);
  });
  A('model-reset', () => { Object.assign(S.model, { baseUrl: 'https://api.example.com/v1', modelId: 'glm-5.3-flash', apiKeyInput: '', reasoning: '', reviewReasoning: '', context: '', maxInput: '', maxOutput: '' }); S.ui.modelErr = null; SK.renderOverlay(); });
  A('data-change', () => { S.ui.migrateError = null; SK.openDialog('migrate', { to: S.dataPath === DEFAULT_PATH ? 'E:\\StartZero\\data' : DEFAULT_PATH }); });
  A('data-back', () => SK.openDialog('migrate', { to: DEFAULT_PATH }));
  A('migrate-start', () => {
    const d = S.ui.dialog;
    if (d.forceError) { d.error = d.forceError; SK.renderOverlay(); return; }
    d.stage = 'running'; d.step = 0; SK.renderOverlay();
    const step = () => { d.step += 1; SK.renderOverlay(); if (d.step < 3) SK.later(step, 1100); else SK.later(() => { S.dataPath = d.to; S.ui.oldCopy = true; S.ui.migrateError = null; SK.closeDialog(); SK.toast(t('toast.migrated'), { icon: 'check-c', act: 'restart', actLabel: t('mig.restart') }); SK.renderOverlay(); SK.render(); }, 700); };
    SK.later(step, 900);
  });
  A('restart', () => { SK.toast(t('toast.restarted'), { icon: 'check-c' }); open('data'); });
  A('data-clean', () => SK.openDialog('clean', {}));
  A('clean-ok', () => { S.ui.oldCopy = false; SK.closeDialog(); SK.toast(t('toast.cleaned'), { icon: 'check-c' }); SK.openDialog('settings', {}); });

  return { open };
})();
