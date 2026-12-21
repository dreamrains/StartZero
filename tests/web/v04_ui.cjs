// Packaged local Web, synthetic saved answers. Only the answer fixtures below are augmented for visual states.
const { chromium } = require(process.argv[2]);
const { checkSource, checkPage } = require("./design_check.cjs");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { createInterface } = require("node:readline");
const fs = require("node:fs");
const assert = require("node:assert/strict");

async function verify(browser, lang) {
  const zh = lang === "zh";
  const root = fs.mkdtempSync(".runtime/ui-");
  const host = spawn(".venv/Scripts/python.exe", ["-X", "utf8", "tests/web/v04_retention_host.py", root],
    { windowsHide: true, stdio: ["ignore", "pipe", "inherit"] });
  const exited = once(host, "exit");
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 }, locale: zh ? "zh-CN" : "en-US",
    colorScheme: zh ? "light" : "dark" });
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  page.setDefaultTimeout(15000);
  async function snap(name, focus) {
    if (focus) await focus.evaluate(el => el.scrollIntoView({ block: "center", behavior: "instant" }));
    await page.waitForTimeout(260);
    await checkPage(page);
    await page.screenshot({path: ".runtime/ui-check/app-" + lang + "-" + name + ".png"});
  }
  try {
    const [line] = await Promise.race([once(createInterface({input:host.stdout}), "line", {signal:AbortSignal.timeout(60000)}),
      exited.then(code => { throw Error("Host exited " + code); })]);
    const {entry, sid, source, summary, aid} = JSON.parse(line);
    const url = new URL(entry);
    url.searchParams.set("session_id", sid);
    const otherOrigins = new Set();
    page.on("request", request => {
      if (request.url().startsWith("http") && new URL(request.url()).origin !== url.origin) otherOrigins.add(request.url());
    });
    let deliverValue = false;
    await page.route("**/answers/" + summary, async route => {
      const response = await route.fetch();
      const data = await response.json();
      const table = data.product_views[0];
      data.blocks[0].refs.push("stat", "amount");
      data.blocks[0].text += " [[stat]] [[amount]]\n\n$$r=\\frac{32}{1000}$$\n\n**主要发现**\n\n- 比率 $r$ 对应同一期间。\n- 保留样本范围。";
      data.citations.stat = "stat";
      data.citations.amount = "amount";
      data.product_views.push(
        {ref:"stat", kind:"summary", status:"available", meta:{title:"汇总 · 执行记录",scope:"本次计算"},files:[]},
        {ref:"amount", kind:"value", status:"available", meta:{label:"支付",value:1000},files:[]});
      if (deliverValue) data.items.push({id:"amount", kind:"value", label:"支付", state:"delivered", ref:"amount", block:data.blocks[0].id});
      table.meta.calculations = [{label:"退款率",formula:"32 ÷ 1000",unit:"%",coverage:[1000,1000]}];
      await route.fulfill({response, json:data});
    });
    await page.route("**/answers/" + aid, async route => {
      const response = await route.fetch();
      const data = await response.json();
      const block = data.blocks[0];
      const table = data.product_views.find(item => item.kind === "table");
      table.meta.metric_basis = {grain:"input_row", measures:[{name:"returned", op:"if"}]};
      table.meta.calculations = [{label:"returned", formula:"if(refund > 0, 1, 0)", coverage:[1000,1000]}];
      block.table_display = {cite:"p1",columns:["order_id","refund"],rows:10,prose:block.text,caption:"前 10 行"};
      block.text += "\n\n前 10 行 [[p1]]\n\n| order\\_id | refund |\n| --- | --- |\n| ORD-0001 | 1 |";
      await route.fulfill({response, json:data});
    });
    await page.goto(url.href);
    const answer = page.locator('[data-answer="' + summary + '"]');
    const detail = page.locator('[data-answer="' + aid + '"]');
    await answer.locator(".sk-formula .katex").waitFor();
    await page.evaluate(() => document.fonts.ready);
    assert(await page.evaluate(() => [...document.fonts].some(font => font.family.startsWith("KaTeX") && font.status === "loaded")));
    assert.equal(await answer.locator(".sk-math .katex").count(), 1);
    assert.equal(await answer.locator(".sk-lead + .sk-source-line").count(), 1);
    assert.equal(await answer.locator(".sk-ref").count(), 3);
    assert.equal(await answer.locator(".sk-ditem, .sk-value, .sk-record:visible").count(), 0);
    assert.equal(await answer.locator(".sk-answer__h").count(), 1);
    await answer.getByRole("cell",{name:"1,000",exact:true}).waitFor();
    await snap("answerQuiet", answer);
    const method = answer.locator(".sz-result > .sk-disclose").first();
    await method.hover();
    await snap("hover");
    await method.click();
    await answer.locator(".sk-method > .sk-disclose").first().click();
    await answer.locator(".sk-method .sk-dl").first().waitFor();
    await snap("methodNote",answer.locator(".sk-method").first());
    await method.click();
    const derived = detail.locator(".sz-result > .sk-disclose").first();
    await derived.click();
    const formulaRows = detail.locator(".sk-method tbody tr").filter({hasText:"returned"});
    assert.equal(await formulaRows.count(), 1);
    assert.match(await formulaRows.innerText(), /if\(refund > 0, 1, 0\)/);
    await derived.click();
    await answer.locator(".sk-evidence-trigger").click();
    assert.equal(await answer.locator(".sk-evidence .sk-record:visible").count(), 2);
    await snap("answerRecords",answer.locator(".sk-evidence"));
    const rows = detail.locator(".sk-table--answer tbody tr");
    await rows.nth(9).waitFor();
    assert.equal(await rows.count(), 10);
    assert.equal(await detail.locator(".sk-table--answer").count(), 1);
    assert.equal(await detail.locator("th").first().innerText(), "order_id");
    const plot = detail.frameLocator("iframe").locator(".js-plotly-plot");
    await plot.waitFor();
    await snap("chart",detail.locator("iframe"));
    assert.deepEqual(await plot.evaluate(el => [el.data.length, el.layout.title.text,
      document.querySelectorAll("p").length,document.documentElement.scrollHeight <= innerHeight]), [1,"",0,true]);
    await page.locator(".sk-head button.sk-chip").click();
    const sources = page.locator("#source-details");
    await sources.locator("select").first().selectOption(source.ref);
    await sources.locator(".sk-disclose").first().click();
    await sources.getByRole("cell",{name:zh?"数值":"Numeric",exact:true}).first().waitFor();
    await snap("sourceTypes");
    await page.keyboard.press("Escape");
    const active = page.locator(".sz-session-row.is-active");
    await active.hover();
    await active.locator(".sk-row__more").click();
    await snap("rowMenu");
    await page.getByRole("menuitem", {name:zh?"重命名":"Rename"}).click();
    const dialog = page.locator("#rename-session");
    await snap("rename");
    await dialog.locator("input").fill("   ");
    assert(await dialog.locator("button[type=submit]").isDisabled());
    await page.keyboard.press("Escape");
    await page.locator(".sk-head .sk-iconbtn").last().click();
    await page.getByRole("menuitem", {name:zh?"重命名":"Rename"}).click();
    await dialog.locator("input").fill("  复盘 Review  ");
    await dialog.locator("input").press("Enter");
    await dialog.waitFor({state:"detached"});
    deliverValue = true;
    await page.reload();
    await page.locator(".sk-head__title").filter({hasText:"复盘 Review"}).waitFor();
    assert.equal(await active.locator(".sk-row__title").innerText(), "复盘 Review");
    await answer.locator(".sk-value").getByText("1000", {exact:true}).waitFor();
    assert.equal(await answer.locator(".sk-value").count(), 1);
    const searchName = zh ? "搜索会话" : "Search chats";
    await page.getByRole("button", { name: searchName, exact: true }).click();
    const query = page.getByPlaceholder(searchName);
    await query.fill("review");
    assert.equal(await page.locator(".sz-session-row").count(), 1);
    assert.equal(await active.locator(".sk-row__title").innerText(), "复盘 Review");
    await query.fill("absent-name");
    assert.equal(await page.locator(".sz-session-row").count(), 0);
    assert.deepEqual(errors, []);
    assert.equal(otherOrigins.size, 0);
    console.log(lang, "packaged UI passed");
  } finally {
    await page.unrouteAll({behavior:"wait"});
    await page.close();
    host.kill();
    await exited;
  }
}
(async () => {
  checkSource();
  fs.mkdirSync(".runtime/ui-check",{recursive:true});
  const browser = await chromium.launch({channel:"msedge",headless:true});
  try { for (const lang of ["zh","en"]) await verify(browser,lang); }
  finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode=1; });
