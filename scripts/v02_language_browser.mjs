// Edge through the normal Web entry, using exactly the fixtures exercised by v02_language_replay.py.
import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import path from "node:path";
import { setTimeout as pause } from "node:timers/promises";
import { pathToFileURL } from "node:url";

const [root, inputs, playwright] = process.argv.slice(2).map((arg) => path.resolve(arg));
const { cases, card, free, net, rows, captions, titles } = JSON.parse(await readFile(inputs, "utf8"));
const { chromium } = createRequire(import.meta.url)(playwright);
const python = path.resolve(".venv/Scripts/python.exe");
const script = "scripts/v02_language_replay.py";
const runOptions = { windowsHide: true, env: { ...process.env, PYTHONUTF8: "1" } };
const serverArgs = [script, "serve", "--root", root];
const edge = process.env.V02_EDGE || "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe";
const receipt = { provider_calls: 0, cases: {} };
const log = path.join(root, "dispatches.jsonl");
const sha = (value) => createHash("sha256").update(value).digest("hex");
await mkdir(root, { recursive: true });

async function serve(port = "0") {
  const child = spawn(python, [...serverArgs, "--port", port], runOptions);
  let stdout = "", stderr = "";
  const done = new Promise((resolve) => child.once("close", resolve));
  const url = await new Promise((resolve, reject) => {
    const timer = setTimeout(() => { child.kill(); reject(new Error(`Web startup timed out: ${stderr}`)); }, 20000);
    child.stderr.on("data", (chunk) => { stderr += chunk; });
    child.stdout.on("data", (chunk) => {
      stdout += chunk;
      const match = stdout.match(/http:\/\/127\.0\.0\.1:\d+\/#entry=[A-Za-z0-9_-]{43}/);
      if (match) { clearTimeout(timer); resolve(match[0]); }
    });
    child.once("error", (error) => { clearTimeout(timer); reject(error); });
    child.once("exit", () => { clearTimeout(timer); reject(new Error(stderr)); });
  });
  return { url, async stop() { child.kill(); await done; } };
}

function noLanguage(value) {
  if (Array.isArray(value)) value.forEach(noLanguage);
  else if (value && typeof value === "object") {
    assert(!Object.hasOwn(value, "language"));
    Object.values(value).forEach(noLanguage);
  }
}

async function open(page, url) {
  await page.goto(url);
  await page.locator("#session-id").filter({ hasText: /sess_/ }).waitFor();
  assert.equal(await page.locator("html").getAttribute("lang"), "zh-CN");
  return page.evaluate(() => localStorage.getItem("kratos.session"));
}

async function protectedRequest(page, url, options = {}) {
  const access = await page.evaluate(() => localStorage.getItem("kratos.access"));
  return page.request.fetch(url, { ...options, headers: { "X-Kratos-Access": access } });
}

async function upload(page, name) {
  await page.locator("#upload").setInputFiles(path.resolve("tests/fixtures", `${name}.csv`));
  await page.locator("#sources li").filter({ hasText: `${name} v1` }).waitFor();
}

async function send(page, question) {
  await page.locator("#question").fill(question);
  const [response] = await Promise.all([page.waitForResponse((entry) => /\/api\/sessions\/[^/]+\/requests$/.test(entry.url())
    && entry.request().method() === "POST"), page.locator("#send").click()]);
  const request = response.request().postDataJSON();
  assert.equal(request.question, question);
  noLanguage(request);
  assert(response.ok(), await response.text());
  return response.json();
}

async function answer(page, session, request) {
  const endpoint = `/api/requests/${request.request_id}/answer?session_id=${session}`;
  const deadline = Date.now() + 30000;
  while (Date.now() < deadline) {
    const response = await protectedRequest(page, endpoint);
    assert(response.ok());
    const { answer: value } = await response.json();
    if (value) {
      noLanguage(value);
      await page.locator(`[data-answer="${value.answer_id}"] .meta`).filter({ hasText: /答复 ans_/ }).waitFor();
      return value;
    }
    await pause(150);
  }
  const state = await protectedRequest(page, `/api/requests/${request.request_id}`);
  throw new Error(`No committed answer for ${request.request_id}: ${await state.text()}`);
}

async function download(page, turn, format, name) {
  const link = turn.getByRole("link", { name: `下载 ${format.toUpperCase()}` });
  const href = await link.getAttribute("href");
  const [event] = await Promise.all([page.waitForEvent("download"), link.click()]);
  const output = path.join(root, `${name}.${format}`);
  await event.saveAs(output);
  const bytes = await readFile(output);
  const direct = await protectedRequest(page, href);
  assert(direct.ok());
  const directBytes = await direct.body();
  // The standalone Plotly document has a fresh element ID per render.
  if (format !== "html") assert.equal(sha(bytes), sha(directBytes));
  return { output, bytes, href, sha256: sha(bytes), direct_sha256: sha(directBytes), filename: event.suggestedFilename() };
}

async function chartTurn(page, final, name, caption, title) {
  const turn = page.locator(".turn").last();
  const [table, fig] = final.product_views;
  assert.equal(fig.meta.title, title);
  assert.equal(fig.meta.data_ref, table.ref);
  assert.equal(final.delivery, "full");
  const block = turn.locator('[data-block="b2"]');
  assert((await block.innerText()).includes(caption));
  assert.equal(await block.locator("[data-chart]").getAttribute("data-chart"), fig.ref);
  const plotted = block.frameLocator("iframe").locator(".js-plotly-plot");
  await plotted.locator(".scatterlayer").waitFor({ state: "attached" });
  const points = await plotted.evaluate((node) => [Array.from(node.data[0].x), Array.from(node.data[0].y)]);
  assert.deepEqual(points, [rows.map(([date]) => date), rows.map(([, count]) => count)]);
  await block.getByRole("button", { name: "查看底表" }).click();
  const data = block.locator(".result-preview tbody tr");
  await data.last().waitFor();
  const bottomRows = await data.evaluateAll((records) => records.map((row) => Array.from(row.cells, (cell) => cell.textContent)));
  assert.deepEqual(bottomRows, rows.map(([date, count]) => [date, String(count)]));
  const [html, csv] = [await download(page, turn, "html", name), await download(page, turn, "csv", name)];
  assert(html.bytes.toString().includes(caption));
  assert.deepEqual(csv.bytes.toString().replace(/^\uFEFF/, "").trim().split(/\r?\n/),
    ["order_date,order_count", ...rows.map((row) => row.join(","))]);
  const separate = await page.context().newPage();
  try {
    await separate.goto(pathToFileURL(html.output).href);
    const plot = separate.locator(".js-plotly-plot");
    await plot.locator(".scatterlayer").waitFor({ state: "attached" });
    assert.deepEqual(await plot.evaluate((node) => Array.from(node.data[0].y)), rows.map(([, count]) => count));
  } finally { await separate.close(); }
  const files = [html, csv].map(({ bytes: _bytes, ...evidence }) => evidence);
  return { answer_id: final.answer_id, refs: final.products, points, bottomRows, files };
}

async function collect(session, name) {
  const output = path.join(root, `${name}-turns.json`);
  const child = spawn(python, [script, "collect", "--root", root, "--session", session, "--out", output], runOptions);
  let error = "";
  child.stderr.on("data", (chunk) => { error += chunk; });
  const code = await new Promise((resolve, reject) => { child.once("close", resolve); child.once("error", reject); });
  assert.equal(code, 0, error);
  return JSON.parse(await readFile(output, "utf8"));
}

let server, browser, stage = "starting Edge and Web";
try {
  server = await serve();
  browser = await chromium.launch({ executablePath: edge, headless: true });
  receipt.browser = `Microsoft Edge ${browser.version()}`;
  const context = await browser.newContext({ acceptDownloads: true, baseURL: new URL(server.url).origin });
  const page = await context.newPage();
  const ledgerSession = await open(page, server.url);
  await page.locator("#open-settings").click();
  await page.locator("#f-base-url").fill("https://open.bigmodel.cn/api/paas/v4");
  await page.locator("#f-model").fill("glm-5.3-flash");
  await page.locator("#f-key").fill("offline-fixture");
  await page.locator("#save-settings").click();
  await page.locator("#settings").waitFor({ state: "hidden" });
  await upload(page, "ledger");
  stage = "Japanese explicit net and original request";
  const explicit = await send(page, cases.explicit);
  assert.equal((await answer(page, ledgerSession, explicit)).product_views[0].meta.value, net.both);
  for (const choice of ["both", "coupon"]) {
    stage = `answering the Japanese card (${choice})`;
    const request = await send(page, cases.confirm);
    const current = () => page.locator(".turn").last().locator(".confirmation");
    await current().getByText(card.question, { exact: true }).waitFor();
    const state = async () => (await protectedRequest(page, `/api/requests/${request.request_id}`)).json();
    const before = await state();
    assert.deepEqual(before.card.questions, [card]);
    noLanguage(before.card);
    await page.reload();
    await current().getByText(card.question, { exact: true }).waitFor();
    assert.equal((await state()).card.card_id, before.card.card_id);
    if (choice === "both") await current().locator('[data-option="both"]').click();
    else await current().locator("textarea.free").fill(free);
    const [reply] = await Promise.all([page.waitForResponse((entry) => entry.url().includes(`/cards/${before.card.card_id}/answer`)),
      current().getByRole("button", { name: "提交答复" }).click()]);
    assert(reply.ok());
    const payload = reply.request().postDataJSON();
    assert.deepEqual(payload.answers, [choice === "both" ? { id: "cost", option_id: "both" } : { id: "cost", text: free }]);
    noLanguage(payload);
    const final = await answer(page, ledgerSession, request);
    assert.equal(final.product_views[0].meta.value, net[choice]);
    if (choice === "coupon") assert(final.body.includes("Importe neto"));
    assert.equal(final.attempt_id, before.attempt_id);
    const duplicate = await protectedRequest(page, `/api/sessions/${ledgerSession}/cards/${before.card.card_id}/answer`,
      { method: "POST", data: payload });
    assert(duplicate.ok());
    assert.equal((await duplicate.json()).attempt_id, before.attempt_id);
    receipt.cases[choice] = { first_deviation: null, card_id: before.card.card_id, answer_id: final.answer_id, payload };
  }
  const ledgerTurns = await collect(ledgerSession, "ledger");
  assert.deepEqual(ledgerTurns.map((turn) => turn.calls.map((call) => call.purpose)),
    [["analysis", "analysis", "review"], ...Array.from({ length: 2 }, () => ["analysis", "analysis", "analysis", "review"])]);
  receipt.cases.explicit = { first_deviation: null, request_id: explicit.request_id };

  stage = "Japanese requested chart and actual files";
  const chartsPage = page;
  page.once("dialog", (dialog) => dialog.accept());
  await page.locator("#new-session").click();
  await page.waitForFunction((oldSession) => {
    const current = localStorage.getItem("kratos.session");
    return current && current !== oldSession;
  }, ledgerSession);
  const ordersSession = await page.evaluate(() => localStorage.getItem("kratos.session"));
  await upload(chartsPage, "orders");
  const original = await send(chartsPage, cases.chart);
  const japanese = await answer(chartsPage, ordersSession, original);
  receipt.cases.chart = { first_deviation: null, ...await chartTurn(chartsPage, japanese, "ja", captions[0], titles[0]) };
  stage = "downloading the CSV, XLSX and JSON exports";
  const exportRequest = await send(chartsPage, cases.file);
  const exported = await answer(chartsPage, ordersSession, exportRequest);
  assert.equal(exported.delivery, "full");
  assert.equal(exported.product_views[0].meta.parent_ref, japanese.products[0]);
  const exportTurn = chartsPage.locator(`[data-answer="${exported.answer_id}"]`);
  const exports = [];
  const columns = ["order_date", "order_count"];
  for (const format of ["csv", "xlsx", "json"]) {
    const { bytes, output, ...file } = await download(chartsPage, exportTurn, format, "export");
    if (format === "csv") {
      assert.deepEqual(bytes.toString().replace(/^\uFEFF/, "").trim().split(/\r?\n/),
        [columns.join(","), ...rows.map((row) => row.join(","))]);
    } else if (format === "json") {
      const data = JSON.parse(bytes);
      assert.deepEqual(data.columns, columns);
      assert.deepEqual(data.rows, rows);
    } else {
      const reader = spawnSync(python, ["-c", "import json,sys; from openpyxl import load_workbook; " +
        "print(json.dumps(list(load_workbook(sys.argv[1], read_only=True).active.values)))", output], runOptions);
      assert.equal(reader.status, 0, reader.stderr.toString());
      assert.deepEqual(JSON.parse(reader.stdout), [columns, ...rows]);
    }
    exports.push({ ...file, output });
  }
  receipt.cases.export = { first_deviation: null, answer_id: exported.answer_id, files: exports };
  stage = "Korean request for Spanish output and actual files";
  const spanishRequest = await send(chartsPage, cases.spanish);
  const spanish = await answer(chartsPage, ordersSession, spanishRequest);
  receipt.cases.spanish = { first_deviation: null, ...await chartTurn(chartsPage, spanish, "es", captions[1], titles[1]) };
  await chartsPage.screenshot({ path: path.join(root, "spanish-chart.png"), fullPage: true });

  stage = "withdrawing the chart and checking coverage";
  const withdrawn = await send(chartsPage, cases.withdraw);
  const table = await answer(chartsPage, ordersSession, withdrawn);
  assert.equal(table.delivery, "full");
  assert.deepEqual(table.product_views.map((view) => view.kind), ["table"]);
  assert.equal(await chartsPage.locator(".turn").last().getByRole("link", { name: "下载 HTML" }).count(), 0);
  receipt.cases.withdraw = { first_deviation: null, answer_id: table.answer_id };

  stage = "refresh, cold restart, and checking downloads after revocation";
  const before = sha(await readFile(log));
  const port = new URL(server.url).port;
  const reopened = chartsPage;
  assert.deepEqual(await answer(reopened, ordersSession, spanishRequest), spanish);
  await reopened.reload();
  assert.deepEqual(await answer(reopened, ordersSession, spanishRequest), spanish);

  stage = "upload network failure with a valid entry";
  const sourcePath = `/api/sessions/${ordersSession}/sources`;
  const isUpload = (req) => req.method() === "POST" && new URL(req.url()).pathname === sourcePath;
  const file = { name: "restartcheck.csv", mimeType: "text/csv", buffer: Buffer.from("id,amount\n" +
    Array.from({ length: 90000 }, (_, index) => `${index},${index * 17 + 50}\n`).join("")) };
  const selected = () => reopened.locator("#upload").setInputFiles(file);
  const sources = async () => {
    const response = await protectedRequest(reopened, sourcePath);
    assert(response.ok());
    return response.json();
  };
  const beforeSources = await sources();
  const beforeAccess = await reopened.evaluate(() => localStorage.getItem("kratos.access"));
  const uploadPattern = `**${sourcePath}?*`;
  let interruptedUploads = 0;
  const interrupt = (route) => { interruptedUploads += 1; return route.abort("failed"); };
  await reopened.route(uploadPattern, interrupt);
  try {
    const [probe] = await Promise.all([reopened.waitForResponse((response) => new URL(response.url()).pathname === "/api/settings"), selected()]);
    assert.equal(probe.status(), 200);
    await reopened.locator("#banner").filter({ hasText: "Failed to fetch" }).waitFor();
    assert(await reopened.locator("#workspace").isVisible());
    assert.equal(await reopened.evaluate(() => localStorage.getItem("kratos.access")), beforeAccess);
    assert.deepEqual(await sources(), beforeSources);
    assert.equal(interruptedUploads, 1);
  } finally { await reopened.unroute(uploadPattern, interrupt); }
  receipt.cases.uploadNetworkFailure = { first_deviation: null, probe_http: 200, uploads: interruptedUploads, same_access: true };

  stage = "uploading from the stale page after same-port restart";
  await server.stop();
  server = await serve(port);
  let staleUploads = 0;
  const countUpload = (request) => { if (isUpload(request)) staleUploads += 1; };
  reopened.on("request", countUpload);
  try {
    await selected();
    await reopened.locator("#access-message").filter({ hasText: "请从当前本机启动入口进入。" }).waitFor({ timeout: 8000 });
    assert.equal(await reopened.locator("#workspace").isVisible(), false);
    assert.equal(await reopened.evaluate(() => localStorage.getItem("kratos.access")), null);
    assert.equal(staleUploads, 1);
  } finally { reopened.off("request", countUpload); }
  assert.equal(await open(reopened, server.url), ordersSession);
  assert.deepEqual(await sources(), beforeSources);
  const [uploaded] = await Promise.all([reopened.waitForResponse((response) => isUpload(response.request())), selected()]);
  assert.equal(uploaded.status(), 200);
  assert.equal((await uploaded.json()).row_count, 90000);
  await reopened.locator("#sources li").filter({ hasText: "restartcheck v1" }).waitFor();
  receipt.cases.staleUpload = { first_deviation: null, bytes: file.buffer.length, stale_uploads: staleUploads,
    reentry_prompt: true, no_rejected_file: true, same_session: true, accepted_http: uploaded.status(), accepted_rows: 90000 };

  stage = "checking cold answers and downloads after revocation";
  assert.deepEqual(await answer(reopened, ordersSession, spanishRequest), spanish);
  assert.equal(sha(await readFile(log)), before);
  receipt.cases.cold = { first_deviation: null, answer_id: spanish.answer_id, new_dispatches: 0 };
  const orderTurns = await collect(ordersSession, "orders");
  assert.deepEqual(orderTurns.map((turn) => turn.review_inputs.length), [1, 0, 1, 1]);
  const revoke = await protectedRequest(reopened, `/api/sessions/${ordersSession}/sources/source:orders:v1/revoke`, { method: "POST" });
  assert(revoke.ok());
  const statuses = await Promise.all(receipt.cases.spanish.files.map(async ({ href }) => (await protectedRequest(reopened, href)).status()));
  assert.deepEqual(statuses, [403, 403]);
  await reopened.reload();
  const redacted = await answer(reopened, ordersSession, spanishRequest);
  assert.equal(redacted.delivery, "none");
  assert.deepEqual(redacted.products, []);
  assert.equal(sha(await readFile(log)), before);
  receipt.cases.revoke = { first_deviation: null, answer_id: redacted.answer_id, statuses };
} catch (error) {
  receipt.failure = { first_deviation: stage, error: error.stack };
  process.exitCode = 1;
} finally {
  await browser?.close();
  await server?.stop();
  await writeFile(path.join(root, "receipt.json"), JSON.stringify(receipt, null, 2) + "\n");
}
