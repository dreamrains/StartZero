// node tests/web/v04_orders.cjs <playwright path> <fixture root> [frozen U checkout]
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const fs = require("node:fs");
const path = require("node:path");
const { createInterface } = require("node:readline");
const { chromium } = require(process.argv[2] || "playwright");

async function measure(browser, fixtureRoot, checkout, baseline) {
  const root = fs.mkdtempSync(path.resolve(".runtime/v04-order-web-"));
  const host = spawn(".venv/Scripts/python.exe", ["-B", "tests/web/v04_orders_host.py", checkout, root], {
    windowsHide: true, env: { ...process.env, PYTHONUTF8: "1" }, stdio: ["ignore", "pipe", "inherit"],
  });
  const exited = once(host, "exit");
  const page = await browser.newPage();
  page.setDefaultTimeout(15000);
  const timing = {};
  try {
    const [line] = await Promise.race([
      once(createInterface({ input: host.stdout }), "line", { signal: AbortSignal.timeout(30000) }),
      exited.then(([code]) => { throw Error("Order replay host exited " + code); }),
    ]);
    await page.goto(JSON.parse(line).entry);
    const button = (name) => page.getByRole("button", { name, exact: true });
    if (!baseline) {
      await button(/^(设置|Settings)$/).click();
      await button(/运行与发送|Run & send/).click();
      // The switch names what it turns on: free Python is off once it is checked.
      const disable = page.getByRole("checkbox", { name: /禁用自由 Python|Disable free Python/ });
      assert.equal(await disable.isChecked(), false);
      await disable.click();
      await page.waitForFunction(() => {
        const input = document.querySelector('#settings input[type="checkbox"]');
        return input && !input.disabled && input.checked;
      });
      await page.locator("#settings").getByRole("button", { name: /^(关闭|Close)$/ }).click();
    }
    const details = page.locator("#source-details");
    const closeDetails = () => details.getByRole("button", { name: /^(关闭|Close)$/ }).click();
    const overview = page.locator(".sk-profile").filter({ hasText: "orders.csv" });
    // A replacement leaves a note in the thread, after the round that was last; the note says what changed.
    const swap = page.locator(".sk-swap").last();
    const ready = (version) => button("orders v" + version).waitFor();
    const openDetails = (version) => button("orders v" + version).click();
    const replace = () => details.getByRole("button", { name: /上传新版本|Upload new version/ }).click();
    async function upload(label, folder, version, rows) {
      await page.locator("#upload").setInputFiles(path.join(fixtureRoot, "e10", folder, "orders.csv"));
      const begin = performance.now();
      await page.locator("#upload-dialog button[type=submit]").click();
      await ready(version);
      if (baseline) {
        await details.getByText(new RegExp(rows + " (行|rows)"), { exact: true }).waitFor();
        await closeDetails();
      } else {
        await overview.getByText(new RegExp(rows + " (行|rows) × 2 (列|columns)")).waitFor();
        if (version === 1) assert.match(await overview.innerText(), /amount.*(1 处空白|1 blanks?)/);
        else {
          assert.doesNotMatch(await overview.innerText(), /amount.*(空白|blanks?)/);
          await swap.waitFor();
          assert.match(await swap.innerText(), version === 2 ? /12.*13/ : /行数与列名未变|Row count and column names are unchanged/);
        }
      }
      timing[label] = Math.round(performance.now() - begin);
      assert.equal(await page.locator('[role="dialog"]').count(), 0);
    }
    async function ask(label, question, expected) {
      const answers = page.locator("[data-answer]");
      const count = await answers.count();
      await page.locator("#question").fill(question);
      const begin = performance.now();
      await page.locator("#send").click();
      const answer = answers.nth(count);
      await answer.getByText(expected, { exact: false }).first().waitFor();
      timing[label] = Math.round(performance.now() - begin);
      return answer;
    }
    await page.getByRole("button", { name: /上传 Excel 或 CSV|Upload Excel or CSV/ }).click();
    await upload("upload_to_ready_ms", "original", 1, 12);
    assert.equal(await page.locator("[data-answer]").count(), 0);
    const original = await ask("first_to_formal_ms", "请计算可用实付（分换元），保行转换并说明空白和坏值。", "= 45 元");
    if (!baseline) {
      const methods = original.getByText("计算与方法说明", { exact: true });
      await methods.first().click();
      await original.getByText("复核依据", { exact: true }).first().click();
      assert.match(await original.innerText(), /SUM\(amount\) \/ 100/);
      assert.match(await original.innerText(), /执行编号[\s\S]*exec/);
      await methods.last().click();
      assert.match(await original.innerText(), /转换前 12 行，转换后 12 行/);
    }
    await ask("follow_to_formal_ms", "在已转换的表中，有效金额有多少笔？", "有效金额 10 笔");
    await openDetails(1);
    await replace();
    await upload("replacement_to_ready_ms", "replacement", 2, 13);
    await ask("replacement_to_formal_ms", "按当前新版计算总额，金额已经是元。", "60 元");
    await openDetails(2);
    await replace();
    await upload("same_shape_to_ready_ms", "same-shape", 3, 13);
    await ask("same_shape_to_formal_ms", "按当前新版再算一次，金额已经是元。", "70 元");
    const originalId = await original.getAttribute("data-answer");
    await page.reload();
    await page.locator('[data-answer="' + originalId + '"]').getByText("45 元", { exact: false }).first().waitFor();
    if (!baseline) {
      await openDetails(3);
      await details.getByRole("button", { name: /从此会话移除|Remove from this session/ }).click();
      await details.getByRole("button", { name: /确认移除|Confirm removal/ }).click();
      await overview.waitFor({ state: "hidden" });
      await closeDetails();
      await page.locator('[data-answer="' + originalId + '"]').getByText("45 元", { exact: false }).first().waitFor();
    }
    console.log(JSON.stringify({ route: baseline ? "U" : "V04", edge: browser.version(), timing }));
  } catch (error) {
    console.error((await page.locator("body").innerText()).slice(-1700));
    throw error;
  } finally {
    await page.close();
    host.kill();
    await exited;
  }
}

async function main() {
  const browser = await chromium.launch({ channel: "msedge", headless: true });
  try {
    if (process.argv[4]) await measure(browser, process.argv[3], process.argv[4], true);
    await measure(browser, process.argv[3], ".", false);
  } finally {
    await browser.close();
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
