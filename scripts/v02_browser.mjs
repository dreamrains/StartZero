// Windows Edge 回放。与本地预演共用同一 Web 服务和脚本回包。
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";

const project = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const [output, paired, playwrightPackage] = process.argv.slice(2).map((x) => path.resolve(x));
const { chromium } = createRequire(import.meta.url)(playwrightPackage);
const edge = process.env.V02_EDGE || "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe";
const python = path.join(project, ".venv/Scripts/python.exe");
const fixtures = path.join(project, "docs/design/evidence/v0.2-preflight/samples");
const expected = JSON.parse(await readFile(path.join(fixtures, "expected.json"), "utf8"));
const manifest = JSON.parse(await readFile(path.join(paired, "receipt.json"), "utf8"));
const sha = (bytes) => createHash("sha256").update(bytes).digest("hex");
await mkdir(output, { recursive: true });
const browser = await chromium.launch({ executablePath: edge, headless: true });
const receipt = { browser: `Microsoft Edge ${browser.version()}`, provider_calls: 0, pairs: [], early: {} };
let failed = false;
const saveReceipt = () => writeFile(path.join(output, "receipt.json"), JSON.stringify(receipt, null, 2) + "\n");

async function start(root, args = [], port = 0) {
  const server = spawn(python, ["scripts/v02_replay.py", "serve", "--root", root, "--port", String(port), ...args],
    { cwd: project, env: { ...process.env, PYTHONUTF8: "1" }, windowsHide: true });
  const errors = [];
  server.stderr.on("data", (chunk) => errors.push(chunk.toString()));
  const url = await new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      server.kill();
      reject(new Error("等待回放服务监听超时"));
    }, 20000);
    let stdout = "";
    server.stdout.on("data", (chunk) => {
      stdout += chunk.toString();
      const match = stdout.match(/http:\/\/127\.0\.0\.1:\d+\/#entry=[A-Za-z0-9_-]{43}/);
      if (match) {
        clearTimeout(timer);
        resolve(match[0]);
      }
    });
    server.once("error", reject);
    server.once("exit", () => {
      clearTimeout(timer);
      reject(new Error(errors.join("")));
    });
  });
  return { url, async close() {
    if (server.exitCode !== null || server.signalCode !== null) return;
    await new Promise((resolve) => {
      server.once("exit", resolve);
      server.kill();
    });
  } };
}

async function capture(root, name, fn) {
  try {
    return await fn();
  } catch (error) {
    failed = true;
    return { first_deviation: `${name} 回放未完成`, error: error.stack, log: root };
  }
}

async function open(page, url) {
  await page.goto(url);
  await page.waitForFunction(() => Boolean(document.querySelector("#session-id").textContent.trim()));
  return page.evaluate(() => localStorage.getItem("kratos.session"));
}

async function configure(page) {
  await page.locator("#open-settings").click();
  await page.locator("#f-base-url").fill("https://open.bigmodel.cn/api/paas/v4");
  await page.locator("#f-model").fill("glm-5.3-flash");
  await page.locator("#f-key").fill("offline-fixture");
  await page.locator("#save-settings").click();
  await page.locator("#settings").waitFor({ state: "hidden" });
  await page.locator("#model").filter({ hasText: /GLM-5.3-Flash/i }).waitFor();
}

async function upload(page, name) {
  await page.locator("#upload").setInputFiles(path.join(fixtures, `${name}.csv`));
  await page.locator("#sources li").filter({ hasText: `${name} v1` }).click();
  await page.locator("#detail h2").filter({ hasText: `${name} v1` }).waitFor();
}

async function send(page, question) {
  await page.locator("#question").fill(question);
  const [request] = await Promise.all([
    page.waitForResponse((response) => /\/api\/sessions\/[^/]+\/requests$/.test(response.url())
      && response.request().method() === "POST"),
    page.locator("#send").click(),
  ]);
  assert.equal(request.ok(), true, await request.text());
  return request.json();
}

const lastTurn = (page) => page.locator(".turn").last();

async function requestOptions(page, options = {}) {
  const access = await page.evaluate(() => localStorage.getItem("kratos.access"));
  return { ...options, headers: { "X-Kratos-Access": access } };
}

async function answer(page, session, request, turn = lastTurn(page)) {
  await turn.locator(".meta").filter({ hasText: /答复 ans_/ }).waitFor();
  const result = await page.request.get(`/api/requests/${request.request_id}/answer?session_id=${session}`, await requestOptions(page));
  return { ...(await result.json()).answer, visible: await turn.locator(".answer").innerText() };
}

async function independent(browserFn, name, options = []) {
  const root = path.join(output, name);
  const server = await start(root, options);
  const context = await browser.newContext({ acceptDownloads: true, baseURL: new URL(server.url).origin });
  const page = await context.newPage();
  try {
    return await browserFn(page, server, root);
  } finally {
    await context.close();
    await server.close();
  }
}

for (const trial of manifest.pairs) {
  for (const arm of trial.order) {
    const name = `pair-${trial.pair}-${trial.case}-${arm}`;
    const pair = path.join(paired, `${trial.pair}-${trial.case}`, "pair.json");
    receipt.pairs.push({ pair: trial.pair, case: trial.case, arm, ...await capture(output, name, () => independent(
      async (page, server) => {
        await page.addInitScript((session) => localStorage.setItem("kratos.session", session), trial.session_copy);
        const session = await open(page, server.url);
        const request = await send(page, trial.question);
        const final = await answer(page, session, request);
        const original = trial.refs[`${trial.case}_result`] || trial.refs.tail_table;
        assert(final.products.includes(original));
        if (trial.case === "tail") {
          for (const [date, amount] of expected.tail) assert(final.visible.includes(`${date} 为 ${amount} 元`));
        } else if (trial.case === "same") {
          assert.match(final.visible, /线上 A.*30 元/s);
          assert.doesNotMatch(final.visible, /门店 B/);
        } else {
          assert.match(final.visible, /0 计入.*有效 5.*缺失 1.*P50 为 20 元/s);
        }
        return { request, answer_id: final.answer_id, visible: final.visible, original, first_deviation: null };
      }, name, ["--pair", pair, "--arm", arm])) });
    await saveReceipt();
  }
}

for (const option of ["explicit", "both", "coupon"]) {
  const name = `confirmation-${option}`;
  receipt.early[name] = await capture(output, name, () => independent(async (page, server) => {
    const session = await open(page, server.url);
    await configure(page);
    await upload(page, "ledger");
    const request = await send(page, option === "explicit" ? "两项都扣，请算净额" : "请算净额");
    let before, restored, repeated;
    if (option !== "explicit") {
      await page.getByText("净额扣哪些成本？", { exact: true }).waitFor();
      const state = async () => (await page.request.get(`/api/requests/${request.request_id}`, await requestOptions(page))).json();
      before = await state();
      await page.reload();
      await page.getByText("净额扣哪些成本？", { exact: true }).waitFor();
      restored = await state();
      assert.equal(restored.card.card_id, before.card.card_id);
      await page.locator(`[data-option="${option}"]`).click();
      await page.getByRole("button", { name: "提交答复" }).click();
      await answer(page, session, request);
      const duplicate = await page.request.post(`/api/sessions/${session}/cards/${before.card.card_id}/answer`,
        await requestOptions(page, { data: { answers: [{ id: "cost", option_id: option }] } }));
      repeated = { status: duplicate.status(), result: await duplicate.json() };
      assert.equal((await state()).attempt_id, before.attempt_id);
    }
    const final = await answer(page, session, request);
    assert.match(final.visible, new RegExp(`净额 ${expected.net[option === "coupon" ? "coupon" : "both"]} 元`));
    assert.equal(await page.locator(".card-question").count(), 0);
    return { request, before, restored, repeated, answer_id: final.answer_id, visible: final.visible,
      first_deviation: null };
  }, name));
  await saveReceipt();
}

receipt.early.revocation = await capture(output, "revocation", () => independent(async (page, server) => {
  const session = await open(page, server.url);
  await configure(page);
  await upload(page, "a");
  await upload(page, "b");
  const originalRequest = await send(page, "A 和 B 各有几笔订单？各自出一张明细表");
  const original = await answer(page, session, originalRequest);
  const links = await lastTurn(page).getByRole("link", { name: "下载 CSV" }).evaluateAll((nodes) => nodes.map((n) => n.href));
  assert.equal(links.length, 2);
  await page.locator("#sources li").filter({ hasText: "a v1" }).click();
  await page.locator("#detail h2").filter({ hasText: "a v1" }).waitFor();
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByRole("button", { name: "撤销读取" }).click();
  await page.locator("#sources li.revoked").filter({ hasText: "a v1" }).waitFor();
  const followRequest = await send(page, "再把两份表的订单笔数和金额范围说一遍");
  const follow = await answer(page, session, followRequest);
  assert.match(follow.visible, /B 有 5 笔.*5—25 元/s);
  await page.reload();
  const originalTurn = page.locator(".turn").filter({ hasText: "A 和 B 各有几笔订单？各自出一张明细表" });
  const after = await answer(page, session, originalRequest, originalTurn);
  assert.equal(after.answer_id, original.answer_id);
  assert.match(after.visible, /部分内容当前不可读/);
  assert.doesNotMatch(after.visible, /987654321|123456789/);
  const access = await requestOptions(page);
  const status = await Promise.all(links.map(async (link) => (await page.request.get(link, access)).status()));
  assert.deepEqual(status, [403, 200]);
  return { originalRequest, followRequest, original: original.answer_id, follow: follow.answer_id,
    current: after.visible, continuation: follow.visible, links, status,
    first_deviation: after.visible.includes("完整交付") ? "正式答复读回仍带历史完整交付标识" : null };
}, "revocation"));
await saveReceipt();

for (const missing of [false, true]) {
  const name = missing ? "chart-raw-ref" : "chart";
  receipt.early[name] = await capture(output, name, () => independent(async (page, server, root) => {
    const session = await open(page, server.url);
    await configure(page);
    await upload(page, "orders");
    const prior = await send(page, "按日统计订单笔数");
    await answer(page, session, prior);
    const request = await send(page, "把每天的订单笔数画成一张折线图");
    const final = await answer(page, session, request);
    const turn = lastTurn(page);
    const download = turn.getByRole("link", { name: "下载 CSV" });
    const fileEvent = page.waitForEvent("download");
    await download.click();
    const file = await fileEvent;
    const csvPath = path.join(root, "download.csv");
    await file.saveAs(csvPath);
    const bytes = await readFile(csvPath);
    const rows = bytes.toString().replace(/^\uFEFF/, "").trim().split(/\r?\n/);
    assert.deepEqual(rows, ["order_date,order_count", ...expected.daily.map((row) => row.join(","))]);
    const chartLink = turn.getByRole("link", { name: "下载 HTML" });
    if (missing) {
      assert.equal(await chartLink.count(), 0);
      return { prior, request, answer_id: final.answer_id, visible: final.visible, csv_sha256: sha(bytes),
        first_deviation: "成文只写原始图引用，正式图入口缺失", delivery: final.delivery };
    }
    const plot = turn.frameLocator("iframe").locator(".js-plotly-plot");
    await plot.locator(".scatterlayer").waitFor({ state: "attached" });
    assert.deepEqual(await plot.evaluate((node) => Array.from(node.data[0].y)), expected.daily.map((row) => row[1]));
    await page.screenshot({ path: path.join(root, "chart.png"), fullPage: true });
    const refreshed = async () => {
      await page.reload();
      return answer(page, session, request);
    };
    assert.equal((await refreshed()).answer_id, final.answer_id);
    const log = path.join(root, "dispatches.jsonl");
    const beforeRestart = sha(await readFile(log));
    await server.close();
    const restarted = await start(root, [], Number(new URL(server.url).port));
    try {
      await open(page, restarted.url);
      assert.equal((await answer(page, session, request)).answer_id, final.answer_id);
      assert.equal(sha(await readFile(log)), beforeRestart);
    } finally {
      await restarted.close();
    }
    return { prior, request, answer_id: final.answer_id, visible: final.visible, csv_sha256: sha(bytes),
      chart_points: expected.daily, reload_and_restart_same_answer: true, new_dispatches_on_read: 0,
      first_deviation: null };
  }, name, missing ? ["--missing-chart"] : []));
  await saveReceipt();
}

await browser.close();
await saveReceipt();
if (failed) process.exitCode = 1;
