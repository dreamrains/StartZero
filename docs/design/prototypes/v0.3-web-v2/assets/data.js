/* StartZero · V0.3 Web 交互稿 · 合成示例数据
   所有数字、文件名、会话名与路径均为虚构，仅用于演示样式与交互。不进入产品。 */
'use strict';

const DATA = (() => {
  const pad = (n) => String(n).padStart(2, '0');
  const genOrders = (n, start = 10231) => Array.from({ length: n }, (_, i) => [`2026-11-${pad((i % 28) + 1)}`, `A-${start + i * 7}`, ['门店', '电商', '经销商'][i % 3], String(85 + ((i * 37) % 260))]);
  const genDaily = (n, start = 320) => Array.from({ length: n }, (_, i) => [`2026-11-${pad((i % 28) + 1)}`, (start + ((i * 135) % 900)).toLocaleString('en-US')]);

  const monthly = [
    ['1 月', '4.1', '0.3', '3.8'], ['2 月', '3.9', '0.2', '3.7'], ['3 月', '4.6', '0.3', '4.3'], ['4 月', '4.8', '0.3', '4.5'], ['5 月', '5.6', '0.4', '5.2'], ['6 月', '6.8', '0.4', '6.4'],
    ['7 月', '7.7', '0.5', '7.2'], ['8 月', '7.2', '0.4', '6.8'], ['9 月', '8.9', '0.6', '8.3'], ['10 月', '9.6', '0.5', '9.1'], ['11 月', '10.8', '0.6', '10.2'], ['12 月', '—', '—', '—'],
  ];
  const half = monthly.slice(5, 11);
  const monthlyHead = ['月份', '实收（万元）', '退款（万元）', '净收入（万元）'];
  const monthlyCols = [['月份', '文本', '统计月份，按自然月'], ['实收（万元）', '数值', '含税实收金额'], ['退款（万元）', '数值', '含税退款金额'], ['净收入（万元）', '数值', '实收 − 退款']];
  const channelCols = [['订单号', '文本', '订单编号'], ['渠道', '文本', '门店 / 电商 / 经销商'], ['实收（元）', '数值', '含税实收'], ['退款（元）', '数值', '含税退款']];
  const channel = [['门店', '5.2', '0.2', '4.1%'], ['电商', '4.1', '0.3', '7.8%'], ['经销商', '1.5', '0.1', '6.2%']];
  const channelHead = ['渠道', '实收（万元）', '退款（万元）', '退款率'];
  const orders = genOrders(10);
  const ordersHead = ['日期', '订单号', '渠道', '金额（元）'];
  const netChart = { title: '内购净收入（万元）', sub: '6–11 月 · 按月', labels: half.map((r) => r[0]), values: half.map((r) => Number(r[3])), max: 12, ticks: [0, 4, 8, 12], foot: '按实收减退款计算' };
  const sheetMonthly = { name: '月度汇总', rows: 12, cols: monthlyCols, head: monthlyHead, preview: monthly };
  const sheetChannel = { name: '渠道明细', rows: 412, cols: channelCols, head: ordersHead, preview: orders };

  const S1 = { name: 'queued', detail: '等待前一轮到安全边界', time: '0:02', state: 'done' };
  const S2 = { name: 'process', detail: '读取来源与列名', time: '0:41', state: 'done' };
  const S3 = { name: 'compute', detail: 'describe.numeric@1', time: '0:18', state: 'done' };
  const S4 = { name: 'wait', detail: '你选择了「券成本与渠道费都扣」', time: '1:58:03', state: 'wait' };
  const S5 = { name: 'review', detail: '一次审核', time: '0:12', state: 'done' };
  const S6 = { name: 'done', detail: '正式答复已提交', time: '0:03', state: 'done' };
  const stepsDone = [S1, S2, S3, S4, S5, S6];
  const stepsShort = [S1, S2, { ...S3, time: '0:36' }, { ...S5, time: '0:09' }, S6];

  // 正式答复：完整交付、已审核
  const answerFull = {
    t: 'answer', id: 'a1', time: '14:24', review: 'passed', delivery: 'full', asked: 2, delivered: 2,
    lead: '近半年内购净收入连续上升，11 月达到 10.2 万元',
    source: { text: '口径：净收入 = 实收 − 退款', files: [{ fid: 'f1', v: 2, sheet: '月度汇总' }] },
    body: [
      { k: 'chart', id: 'c1', ...netChart, downloads: ['PNG', 'HTML'] },
      { k: 'table', id: 't1', head: monthlyHead, rows: half, count: 6, scope: '月度汇总', downloads: ['CSV', 'Excel', 'JSON'] },
    ],
    note: { title: '口径与限制', text: '实收与退款取自「月度汇总」工作表。11 月为不完整月，未做年化处理。' },
    evidence: {
      trigger: '依据：月度汇总 · describe.numeric@1', more: true,
      rows: [['方法', 'describe.numeric@1 · 版本 1'], ['参数', { mono: 'metric=net, group_by=month, window=2026-06-01..2026-11-30' }], ['输入范围', '输入 12 行 · 计入 11 行 · 排除 1 行（12 月无数据）'], ['来源', '内购流水.xlsx · v2 · 月度汇总'], ['来源说明', '修订 2 · 每行一个月度汇总，金额单位万元'], ['回执', { mono: 'result r_7f3a91' }]],
    },
    files: [
      { name: '月度汇总', icon: 'table', fmts: [{ fmt: 'CSV', ok: true }, { fmt: 'Excel', ok: true }, { fmt: 'JSON', ok: true }] },
      { name: '净收入趋势', icon: 'image', fmts: [{ fmt: 'PNG', ok: true }, { fmt: 'HTML', ok: true }] },
    ],
    items: null,
    usage: { calls: 8, input: '12.4k', output: '1.8k', unknown: false },
  };

  // 另一份正式答复：部分交付、逐项交付、失权占位、证据展开
  const answerPartial = {
    t: 'answer', id: 'a2', time: '14:31', review: 'passed', delivery: 'partial', asked: 4, delivered: 3,
    lead: '各渠道退款率差异明显，电商渠道连续两月上升',
    source: { text: '口径：退款率 = 退款金额 ÷ 实收金额', files: [{ fid: 'f1', v: 2, sheet: '渠道明细' }, { fid: 'f3', v: 1 }] },
    body: [
      { k: 'p', text: '门店渠道退款率稳定在 4% 左右；电商渠道从 9 月的 5.4% 升至 11 月的 7.8%[[1]]。' },
      { k: 'table', id: 't2', head: channelHead, rows: channel, count: 3, scope: '按渠道汇总', downloads: ['CSV', 'Excel'] },
    ],
    note: { title: '口径与限制', text: '按月度汇总计算，未剔除测试订单。退款率按金额计，与按笔数计算的结果不同。' },
    items: [
      { name: '各渠道退款率', state: 'ok', why: '表格已交付' },
      { name: '退款率趋势图', state: 'ok', why: 'PNG / HTML 可下载' },
      { name: '华东区同比', state: 'gap', why: '缺少上一年同期数据，未计算。可补充去年同期文件后继续' },
      { name: '经销商明细', state: 'unknown', why: '覆盖未知：终稿交接未能确认是否包含' },
    ],
    revoked: '此图表依赖的来源已被移除出本会话，内容不再显示。其余结果不受影响。',
    evidence: {
      trigger: '依据：渠道退款率 · compare_periods@1', more: false,
      rows: [['方法', 'compare_periods@1 · 版本 1'], ['参数', { mono: 'metric=refund, group_by=channel, window=2026-09-01..2026-11-30' }], ['输入范围', '输入 186 行 · 计入 172 行 · 排除 14 行（退款状态为空）'], ['来源', '内购流水.xlsx · v2 · 渠道明细　＋　渠道明细.csv · v1'], ['回执', { mono: 'result r_81c4e0' }]],
    },
    files: [{ name: '渠道退款率', icon: 'table', fmts: [{ fmt: 'CSV', ok: true }, { fmt: 'Excel', ok: true }, { fmt: 'JSON', ok: false, why: '该格式未通过审核' }] }],
    usage: { calls: 11, input: '19.6k', output: '2.7k', unknown: false },
  };

  // 新发送的消息在交互稿里用这几份答复模拟完成
  const answerExport = {
    t: 'answer', id: 'a0', time: '00:00', review: 'direct', delivery: 'full', asked: 1, delivered: 1,
    lead: '已单独导出 10 月的净收入图',
    source: { text: '口径：净收入 = 实收 − 退款', files: [{ fid: 'f1', v: 2, sheet: '月度汇总' }] },
    body: [{ k: 'value', label: '10 月净收入', value: '9.1', unit: '万元', scope: '月度汇总' }],
    note: null, items: null,
    evidence: { trigger: '依据：月度汇总 · describe.numeric@1', more: false, rows: [['方法', 'describe.numeric@1 · 版本 1'], ['来源', '内购流水.xlsx · v2 · 月度汇总'], ['回执', { mono: 'result r_7f3a91' }]] },
    files: [{ name: '10 月净收入', icon: 'image', fmts: [{ fmt: 'PNG', ok: true }, { fmt: 'HTML', ok: true }] }],
    usage: { calls: 2, input: '3.0k', output: '0.4k', unknown: false },
  };

  const askQuestions = [
    { type: 'single', q: '“净额”按哪种口径计算？', why: '两种口径的净额不同，会改变后面所有金额。', options: [{ label: '券成本与渠道费都扣', sub: '净额 85 元' }, { label: '只扣券成本', sub: '净额 100 元' }] },
    { type: 'multi', q: '统计哪些渠道的订单？', why: '所选渠道决定进入计算的行。', options: [{ label: '门店' }, { label: '电商' }, { label: '经销商' }], extra: true },
    { type: 'text', q: '内部报表的口径说明是什么？', why: '只影响这次结果的解释方式，原话会交给模型。' },
  ];
  const blank = (over = {}) => Object.assign({ unread: false, fork: false, sources: [], turns: [], queue: [], draft: '', draftSources: [], mode: 'supplement' }, over);

  const sessions = [
    {
      id: 's1', title: '内购收入复盘', project: 'p1',
      ...blank({ sources: [{ fid: 'f1', v: 2, sheet: '月度汇总' }], draft: '本轮只看已付款订单。', draftSources: [{ fid: 'f1', v: 2, sheet: '月度汇总' }], queue: [{ id: 'q1', text: '再把 10 月的图单独导出一份', state: 'queued' }] }),
      turns: [
        { t: 'user', id: 'u1', text: '我想分析一下最近半年的内购收入情况，数据见上传附件', time: '14:21' },
        { t: 'run', id: 'r1', status: 'done', dur: 102, steps: stepsDone },
        answerFull,
        { t: 'user', id: 'u2', text: '各渠道的退款率也看一下，另外华东区的同比呢？', time: '14:29' },
        { t: 'user', id: 'u3', text: '退款只算已发货的订单', time: '14:30', supp: { state: 'pending' }, req: 'r2' },
        { t: 'run', id: 'r2', status: 'running', stage: 'compute', elapsed: 42 },
      ],
    },
    {
      id: 's2', title: '退款原因复核', project: 'p1', ...blank({ sources: [{ fid: 'f1', v: 2, sheet: '渠道明细' }, { fid: 'f3', v: 1 }] }),
      turns: [
        { t: 'user', id: 'u4', text: '按渠道拆一下 11 月的退款率，和上个月对比。华东区的同比也要。', time: '14:28' },
        { t: 'run', id: 'r3', status: 'done', dur: 187, steps: stepsDone },
        answerPartial,
        { t: 'user', id: 'u5', text: '退款原因按类别汇总一下', time: '14:36' },
        { t: 'run', id: 'r4', status: 'waiting', stage: 'wait', wait: 190, elapsed: 21 },
        { t: 'ask', id: 'k2', status: 'pending', questions: askQuestions, step: 0, answers: [{}, {}, {}], budget: { time: '4:12', calls: 8 } },
      ],
    },
    {
      id: 's3', title: '11 月渠道对账', project: 'p1', ...blank({ fork: true, forkFrom: 's1', sources: [{ fid: 'f1', v: 2, sheet: '渠道明细' }] }),
      turns: [
        { t: 'user', id: 'u7', text: '11 月各渠道的对账差异是多少？', time: '14:33' },
        { t: 'run', id: 'r5', status: 'done', dur: 214, steps: [S1, S2, { ...S3, detail: 'reconcile@2 · 渠道明细', time: '1:12', state: 'failed', fail: '列 refund_rate 不存在' }, { ...S5, detail: '审核超时，未重新分析', time: '0:00', state: 'failed', fail: '审核超时' }] },
        {
          t: 'answer', id: 'a3', time: '14:37', review: 'failed', delivery: 'partial', asked: 3, delivered: 2,
          lead: '门店与电商渠道的实收已核对一致，经销商差异待确认',
          source: { text: '口径：差异 = 渠道上报 − 订单库实收', files: [{ fid: 'f1', v: 2, sheet: '渠道明细' }] },
          body: [
            { k: 'p', text: '以下为已登记、当前有权读取且可独立交付的计算原件，**未经审核**。依赖「退款率」的 1 项未交付。' },
            { k: 'table', id: 't3', head: ['渠道', '上报实收（万元）', '订单库实收（万元）', '差异（元）'], rows: [['门店', '5.2', '5.2', '12.50'], ['电商', '4.1', '4.1', '−36.00']], count: 2, scope: '11 月 · 对账汇总', downloads: ['CSV', 'Excel', 'JSON'] },
            { k: 'value', label: '待确认差异', value: '3', unit: '项', scope: '经销商' },
          ],
          note: { title: '口径与限制', text: '对账按订单号逐笔匹配；未匹配订单不计入差异。' },
          items: [
            { name: '门店与电商实收核对', state: 'ok', why: '表格已交付' },
            { name: '各渠道退款率', state: 'missing', why: '计算失败：列 refund_rate 不存在' },
            { name: '经销商差异明细', state: 'gap', why: '缺少 11 月经销商上报文件' },
          ],
          evidence: { trigger: '依据：渠道对账 · reconcile@2', more: false, rows: [['方法', 'reconcile@2 · 版本 2'], ['参数', { mono: 'left=channel_report, right=orders, key=order_id' }], ['输入范围', '输入 412 行 · 匹配 398 行 · 未匹配 14 行'], ['回执', { mono: 'result r_90bd12' }]] },
          files: [{ name: '渠道对账差异', icon: 'table', fmts: [{ fmt: 'CSV', ok: true }, { fmt: 'Excel', ok: true }, { fmt: 'JSON', ok: true }] }],
          usage: { calls: 14, input: '31.2k', output: '4.4k', unknown: false },
        },
      ],
    },
    {
      id: 's4', title: '渠道明细核对', project: 'p2', ...blank({ sources: [{ fid: 'f3', v: 1 }] }),
      turns: [
        { t: 'user', id: 'u8', text: '核对渠道明细里的重复订单', time: '11:02', req: 'r6' },
        { t: 'user', id: 'u9', text: '先只看 11 月', time: '11:03', supp: { state: 'unused' }, req: 'r6' },
        { t: 'run', id: 'r6', status: 'stopped', reason: 'cancelled', kept: 2, elapsed: 44 },
        { t: 'user', id: 'u10', text: '把重复的订单列出来', time: '11:20', req: 'r7' },
        { t: 'run', id: 'r7', status: 'failed', reason: 'over_capacity', elapsed: 6 },
      ],
    },
    {
      id: 's9', title: '上半年对账', project: 'p2', ...blank({ sources: [{ fid: 'f1', v: 1, sheet: '月度汇总' }] }),
      turns: [
        { t: 'user', id: 'u18', text: '上半年每个月的净收入列一下', time: '12-01 10:05' },
        { t: 'run', id: 'r13', status: 'done', dur: 88, steps: stepsShort },
        JSON.parse(JSON.stringify({ ...answerFull, id: 'a9', time: '12-01 10:07', lead: '上半年净收入逐月上升，6 月达到 6.4 万元', source: { text: '口径：净收入 = 实收 − 退款', files: [{ fid: 'f1', v: 1, sheet: '月度汇总' }] }, body: [{ k: 'table', id: 't9', head: monthlyHead, rows: monthly.slice(0, 6), count: 6, scope: '月度汇总 · v1', downloads: ['CSV', 'Excel'] }], files: [{ name: '上半年净收入', icon: 'table', fmts: [{ fmt: 'CSV', ok: true }, { fmt: 'Excel', ok: true }] }] })),
      ],
    },
    {
      id: 's5', title: '临时分析', project: null, ...blank({ unread: true, sources: [{ fid: 'f4', v: 3 }] }),
      turns: [
        { t: 'user', id: 'u11', text: '订单库里 11 月一共有多少笔订单？', time: '昨天 16:40' },
        { t: 'run', id: 'r8', status: 'done', dur: 9, direct: true, steps: [S1, S2, S6] },
        {
          t: 'answer', id: 'a4', time: '昨天 16:40', review: 'direct', delivery: 'full', asked: 1, delivered: 1,
          lead: '11 月共有 412 笔订单', source: { text: '口径：按订单创建时间统计', files: [{ fid: 'f4', v: 3 }] },
          body: [{ k: 'value', label: '订单数', value: '412', unit: '笔', scope: '2026-11-01 至 2026-11-30' }],
          note: null, items: null,
          evidence: { trigger: '依据：订单库 · count@1', more: false, rows: [['方法', 'count@1 · 版本 1'], ['参数', { mono: 'table=orders, created_at=2026-11-01..2026-11-30' }], ['输入范围', '输入 412 行 · 计入 412 行'], ['回执', { mono: 'result r_33a7c5' }]] },
          files: [], usage: { calls: 2, input: '1.9k', output: '0.3k', unknown: false },
        },
      ],
    },
    {
      id: 's6', title: '同比怎么算', project: null, ...blank(),
      turns: [
        { t: 'user', id: 'u12', text: 'How do I compute year-over-year growth when last year has no data for December?', time: '周一 09:12' },
        { t: 'run', id: 'r9', status: 'done', dur: 6, direct: true, steps: [S1, S6] },
        {
          t: 'answer', id: 'a5', time: '周一 09:12', review: 'direct', delivery: 'full', asked: 1, delivered: 1,
          lead: 'Compare only the months that exist in both years', source: null,
          body: [
            { k: 'p', text: 'Year-over-year growth is ` (this year − last year) ÷ last year ` for the **same period**. When a month is missing last year, leave that month as not comparable instead of treating it as zero[[1]].' },
            { k: 'list', items: ['Align both years on complete months first.', 'Report the covered window next to the number.', 'Mark the missing month as unknown, never as 0%.'] },
            { k: 'code', text: 'growth = (net_2026[m] - net_2025[m]) / net_2025[m]  # only for months present in both' },
          ],
          note: { title: 'Scope', text: 'This answer uses no data source; it explains the method only.' },
          items: null, evidence: null, files: [], usage: { calls: 1, input: '1.1k', output: '0.6k', unknown: true },
        },
      ],
    },
    {
      id: 's7', title: '确认卡状态示例', project: null, ...blank({ sources: [{ fid: 'f5', v: 1, revoked: true }] }),
      turns: [
        { t: 'user', id: 'u13', text: '先看会员复购，再按门店拆分', time: '12:01' },
        { t: 'ask', id: 'k3', status: 'submitted', questions: [askQuestions[0], askQuestions[1]], summary: ['券成本与渠道费都扣', '门店、电商', '“仅含已付款订单”'], answers: [{ opt: 0 }, { opts: [0, 1], text: '仅含已付款订单' }], step: 2 },
        { t: 'run', id: 'r10', status: 'done', dur: 64, steps: stepsShort },
        {
          t: 'answer', id: 'a6', time: '12:03', review: 'passed', delivery: 'full', asked: 2, delivered: 2,
          lead: '会员复购率为 23.6%，门店间差异在 3 个百分点以内',
          source: { text: '口径：复购率 = 90 天内二次购买会员 ÷ 购买会员', files: [{ fid: 'f5', v: 1 }] },
          body: [],
          revoked: '此答复依赖的「会员明细.xlsx · v1」已撤销读取，明细表、证据与下载不再显示。',
          note: null, items: null, evidence: null, files: [], usage: null,
        },
        { t: 'ask', id: 'k4', status: 'invalid', reason: 'revoked', questions: [], step: 0, answers: [] },
        { t: 'ask', id: 'k5', status: 'invalid', reason: 'expired', questions: [askQuestions[2]], step: 0, answers: [{}] },
        { t: 'ask', id: 'k6', status: 'invalid', reason: 'cancelled', questions: [askQuestions[1]], step: 0, answers: [{}] },
        { t: 'ask', id: 'k7', status: 'invalid', reason: 'dup', dupText: '只扣券成本', questions: [askQuestions[0]], step: 0, answers: [{}] },
        { t: 'ask', id: 'k1', status: 'invalid', reason: 'source_changed', oldVersion: 1, newVersion: 2, questions: [askQuestions[0]], step: 0, answers: [{}] },
      ],
    },
    {
      id: 's8', title: '六来源订单对照', project: null, ...blank({ sources: [{ fid: 'f1', v: 2, sheet: '月度汇总' }, { fid: 'f3', v: 1 }, { fid: 'f4', v: 2 }] }),
      turns: [
        { t: 'user', id: 'u14', text: '把六个来源的订单行数分别列出来，再合计算总行数', time: '10:15' },
        { t: 'run', id: 'r11', status: 'done', dur: 151, steps: stepsShort },
        {
          t: 'answer', id: 'a7', time: '10:18', review: 'passed', delivery: 'partial', asked: 2, delivered: 1,
          lead: '五个来源的行数已分别交付，联合总数因一源不可读未计算',
          source: { text: '口径：行数按各来源实际读取行计', files: [{ fid: 'f1', v: 2, sheet: '月度汇总' }, { fid: 'f3', v: 1 }, { fid: 'f4', v: 2 }] },
          body: [{ k: 'table', id: 't5', head: ['来源', '行数', '状态'], rows: [['内购流水.xlsx · v2', '12', '已交付'], ['渠道明细.csv · v1', '1,204', '已交付'], ['订单库.sqlite · v2', '412', '已交付'], ['退款明细.csv · v1', '—', '未读取：文件缺件'], ['会员明细.xlsx · v1', '—', '未读取：已撤销读取']], count: 5, scope: '逐源独立读取', downloads: ['CSV', 'Excel', 'JSON'], statusCol: true }],
          note: null,
          items: [
            { name: '各来源行数', state: 'ok', why: '5 项已分别交付' },
            { name: '六来源合计', state: 'gap', why: '一源不可读，联合结果无法取得。补齐后可单独重算合计' },
          ],
          evidence: { trigger: '依据：逐源行数 · count@3', more: false, rows: [['方法', 'count@3 · 版本 3'], ['输入范围', '来源 6 个 · 读取 5 个 · 未读取 1 个（缺件）'], ['回执', { mono: 'result r_5d20aa' }]] },
          files: [{ name: '逐源行数', icon: 'table', fmts: [{ fmt: 'CSV', ok: true }, { fmt: 'Excel', ok: true }, { fmt: 'JSON', ok: true }] }, { name: '六来源合计', icon: 'table', fmts: [{ fmt: 'CSV', ok: false, why: '一源不可读，联合结果未生成' }] }],
          usage: { calls: 16, input: '44.0k', output: '3.1k', unknown: false, detail: true },
        },
      ],
    },
  ];

  const files = [
    { id: 'f1', name: '内购流水.xlsx', kind: 'xlsx', created: '2026-12-09 14:21', current: 2, formulaCache: 3, versions: [
      { n: 1, date: '2026-12-01', state: 'ok', note: null, sheets: [sheetMonthly, sheetChannel] },
      { n: 2, date: '2026-12-09', state: 'ok', note: { rev: 2, grain: '每行一个月度汇总', text: '每行一个月度汇总，金额单位万元。' }, sheets: [sheetMonthly, sheetChannel] },
    ] },
    { id: 'f3', name: '渠道明细.csv', kind: 'csv', created: '2026-12-08 10:02', current: 1, versions: [{ n: 1, date: '2026-12-08 10:02', state: 'ok', note: null, sheets: [{ name: '', rows: 1204, cols: channelCols, head: ordersHead, preview: genOrders(10, 20011) }] }] },
    { id: 'f4', name: '订单库.sqlite', kind: 'db', created: '2026-12-09 09:40', current: 3, versions: [
      { n: 1, date: '2026-12-07 16:30', state: 'ok', query: 'SELECT channel, COUNT(*) AS orders FROM orders GROUP BY channel', cols: [['channel', '文本', ''], ['orders', '整数', '']], head: ['channel', 'orders'], preview: [['门店', '186'], ['电商', '158'], ['经销商', '68']], rows: 3 },
      { n: 2, date: '2026-12-08 11:05', state: 'ok', query: 'SELECT order_id, channel, amount FROM orders WHERE created_at >= ? AND created_at < ?', params: '2026-11-01, 2026-12-01', cols: [['order_id', '文本', ''], ['channel', '文本', ''], ['amount', '数值', '']], head: ['order_id', 'channel', 'amount'], preview: genOrders(10).map((r) => [r[1], r[2], r[3]]), rows: 412 },
      { n: 3, date: '2026-12-09 09:40', state: 'ok', query: 'SELECT COUNT(*) AS orders FROM orders WHERE created_at >= ? AND created_at < ?', params: '2026-11-01, 2026-12-01', cols: [['orders', '整数', '']], head: ['orders'], preview: [['412']], rows: 1 },
    ] },
    { id: 'f2', name: '退款明细.csv', kind: 'csv', created: '2026-12-08 09:47', current: null, versions: [{ n: 1, date: '2026-12-08 09:47', state: 'pending', why: '编码待确认，尚未入库' }] },
    { id: 'f5', name: '会员明细.xlsx', kind: 'xlsx', created: '2026-11-28 15:10', current: 1, versions: [{ n: 1, date: '2026-11-28 15:10', state: 'revoked', sheets: [] }] },
    { id: 'f6', name: '销售明细.csv', kind: 'csv', created: '2026-11-20 10:00', current: 1, versions: [{ n: 1, date: '2026-11-20 10:00', state: 'ok', note: null, sheets: [{ name: '', rows: 96, cols: [['日期', '日期', ''], ['金额（元）', '数值', '']], head: ['日期', '金额（元）'], preview: genDaily(10) }] }] },
    { id: 'f6b', name: '销售明细.csv', kind: 'csv', created: '2026-12-02 18:24', current: 1, versions: [{ n: 1, date: '2026-12-02 18:24', state: 'ok', note: { rev: 1, grain: '每行一笔销售', text: '每行一笔销售，金额单位元。' }, sheets: [{ name: '', rows: 310, cols: [['日期', '日期', ''], ['金额（元）', '数值', '']], head: ['日期', '金额（元）'], preview: genDaily(10, 980) }] }] },
    { id: 'f7', name: '活动登记.xlsx', kind: 'xlsx', created: '2026-11-15 09:30', current: 1, versions: [{ n: 1, date: '2026-11-15 09:30', state: 'ok', note: null, sheets: [{ name: '报名', rows: 0, cols: [['姓名', '文本', ''], ['手机号', '文本', ''], ['场次', '文本', '']], head: ['姓名', '手机号', '场次'], preview: [] }] }] },
    { id: 'f8', name: '历史订单.xlsx', kind: 'xlsx', created: '2026-11-11 14:02', current: 1, versions: [{ n: 1, date: '2026-11-11 14:02', state: 'missing', why: '数据目录中找不到该版本的原文件' }] },
    { id: 'f9', name: '导入样例.json', kind: 'json', created: '2026-11-09 17:45', current: 1, versions: [{ n: 1, date: '2026-11-09 17:45', state: 'corrupt', why: '校验摘要不一致' }] },
  ];

  return {
    projects: [{ id: 'p1', name: '门店经营', collapsed: false }, { id: 'p2', name: '渠道分析', collapsed: true }],
    sessions, files, seq: 100,
    canned: { full: answerFull, partial: answerPartial, export: answerExport, askQuestions },
  };
})();
