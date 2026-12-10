// Run from the repository root with the Playwright module path, followed by --word for desktop Word.
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const fs = require("node:fs");
const path = require("node:path");
const { createInterface } = require("node:readline");
const { DatabaseSync } = require("node:sqlite");
const { chromium } = require(process.argv[2] || "playwright");
const word = process.argv.includes("--word");

const children = [];
const report = {};
const root = fs.mkdtempSync(path.resolve(".runtime/v03-review-verified-"));

async function checkWord(reopen = false) {
  const child = spawn("pwsh.exe", ["-NoProfile", "-NonInteractive", "-File", path.resolve("tests/web/v03_review_word.ps1"),
    "-Directory", root, ...(reopen ? ["-Reopen"] : [])], { windowsHide: true, timeout: 90000, stdio: ["ignore", "pipe", "pipe"] });
  let output = "";
  child.stdout.setEncoding("utf8").on("data", chunk => { output += chunk; });
  child.stderr.pipe(process.stderr);
  const [status] = await once(child, "close");
  assert.equal(status, 0, "Word validation stopped");
  return JSON.parse(output);
}

function workCounts() {
  const db = new DatabaseSync(path.join(root, "data/kratos.db"), { readOnly: true, timeout: 5000 });
  try {
    return db.prepare("SELECT count(*) AS calls, sum(purpose='review') AS reviews, " +
      "(SELECT count(*) FROM executions) AS executions, (SELECT count(*) FROM source_queries) AS queries FROM model_calls").get();
  } finally { db.close(); }
}

async function serve(here, empty = false) {
  fs.mkdirSync(here, { recursive: true });
  const args = ["tests/web/v03_review_host.py", here, ...(empty ? ["empty"] : [])];
  const child = spawn(path.resolve(".venv/Scripts/python.exe"), args,
    { windowsHide: true, env: { ...process.env, PYTHONUTF8: "1" } });
  children.push(child);
  child.stderr.pipe(process.stderr);
  const output = createInterface({ input: child.stdout });
  return JSON.parse(await Promise.race([once(output, "line").then(([line]) => line),
    once(child, "exit").then(() => { throw new Error("Review host stopped before startup"); })]));
}

async function post(page, route, data) {
  return page.evaluate(async ({ route, data }) => {
    const response = await fetch(route, { method: "POST",
      headers: { "Content-Type": "application/json", "X-Kratos-Access": sessionStorage.getItem("kratos.access") },
      body: JSON.stringify(data) });
    return { status: response.status, body: await response.json() };
  }, { route, data });
}

async function checkImports(page, jump, locale) {
  const created = await post(page, "/api/sessions", {});
  assert.equal(created.status, 200);
  const session = created.body.session_id;
  await jump(session);
  const zh = locale === "zh";
  const dialog = page.locator("#upload-dialog");
  const detail = page.locator("#source-details");
  const form = dialog.locator("form");
  const upload = form.locator("#upload");
  const delimiter = form.locator('select[name="delimiter"]');
  const route = `/api/sessions/${session}/sources`;
  await page.evaluate(route => {
    const fetchResponse = window.fetch.bind(window);
    window.importReceipts = [];
    window.fetch = async (input, options) => {
      const response = await fetchResponse(input, options);
      if (options?.method === "POST" && new URL(response.url).pathname === route) {
        window.importReceipts.push({ status: response.status, body: await response.clone().json() });
      }
      return response;
    };
  }, route);
  const list = () => page.evaluate(async route => {
    const response = await fetch(route, { headers: { "X-Kratos-Access": sessionStorage.getItem("kratos.access") } });
    if (!response.ok) throw new Error(`Source list: ${response.status}`);
    return response.json();
  }, route);
  const open = () => page.locator(".sk-composer").getByRole("button",
    { name: zh ? "上传文件" : "Upload file", exact: true }).click();
  const file = (name, content) => ({ name, mimeType: "application/octet-stream", buffer: Buffer.from(content) });
  async function submit(input, { encoding, separator } = {}) {
    if (input) await upload.setInputFiles(input);
    if (encoding) await form.locator('select[name="encoding"]').selectOption(encoding);
    if (separator !== undefined) await delimiter.selectOption(separator);
    await form.locator("button").click();
    await page.waitForFunction(() => window.importReceipts.length > 0);
    return page.evaluate(() => window.importReceipts.shift());
  }
  const checks = [];
  let expectedCount = 0;
  async function reject(result, status, reason, message) {
    assert.equal(result.status, status, JSON.stringify(result.body));
    assert.equal(result.body.reason, reason);
    const notice = form.getByRole("alert").filter({ hasText: message });
    await notice.waitFor();
    assert.equal((await list()).length, expectedCount);
    checks.push({ status, reason, message: await notice.innerText(), sources: expectedCount });
  }
  async function save(result, values, columns = ["item", "quantity"]) {
    assert.equal(result.status, 200, JSON.stringify(result.body));
    assert.equal(result.body.version, 1);
    await detail.waitFor();
    const sources = await list();
    assert.equal(sources.length, ++expectedCount);
    assert(sources.some(source => source.ref === result.body.ref), JSON.stringify(sources));
    if (values) {
      await page.waitForFunction(({ ref, rows }) => {
        const panel = document.querySelector("#source-details");
        const actual = Array.from(panel?.querySelectorAll("table tr") ?? [], row =>
          Array.from(row.cells, cell => cell.innerText));
        return panel?.querySelector("select")?.value === ref && JSON.stringify(actual) === JSON.stringify(rows);
      }, { ref: result.body.ref, rows: [columns, ...values] });
      assert.equal(result.body.row_count, values.length);
    }
    await detail.getByRole("button", { name: zh ? "关闭" : "Close", exact: true }).click();
    checks.push({ status: result.status, ref: result.body.ref, values, sources: expectedCount });
  }

  const pair = [["A", "27"], ["B", "31"]];
  const textFile = (name, separator, bom = "") => file(name,
    `${bom}item${separator}quantity\nA${separator}27\nB${separator}31\n`);
  await open();
  const accepted = (await upload.getAttribute("accept")).split(",");
  assert.deepEqual(accepted, [".csv", ".tsv", ".txt", ".xlsx", ".json", ".jsonl", ".sqlite", ".sqlite3", ".db"]);
  const seed = textFile("auto.csv", ",");
  await upload.setInputFiles(seed);
  const options = await delimiter.locator("option").evaluateAll(options => options.map(option => option.value));
  assert.deepEqual(options, ["", "comma", "tab", "semicolon"]);
  await save(await submit(), pair);

  await open();
  await reject(await submit(path.join(root, "import-wal.sqlite")), 404, "sqlite_wal_backup_required",
    zh ? /请上传 SQLite Backup 生成的独立副本/ : /Use SQLite Backup to create a standalone copy/);
  await reject(await submit(file("not-sqlite.sqlite", "not a database")), 404, "sqlite_file_header",
    zh ? /只支持 SQLite 3 数据库原件/ : /Upload a valid SQLite 3 database file/);
  const gb = file("gb.csv", Buffer.concat([Buffer.from("item,quantity\n"), Buffer.from([0xd6, 0xd0]), Buffer.from(",27\n")]));
  await reject(await submit(gb), 400, "import_decode",
    zh ? /无法按所选 UTF-8 解码/ : /could not be decoded as UTF-8/);
  await save(await submit(null, { encoding: "gb18030" }), [["中", "27"]]);

  await open();
  const backup = await submit(path.join(root, "import-backup.sqlite"));
  await save(backup);

  await open();
  await reject(await submit(textFile("bom.tsv", ",", "\ufeff"), { encoding: "gb18030" }), 400, "import_bom",
    zh ? /UTF-8 BOM，请选择 UTF-8/ : /UTF-8 BOM. Select UTF-8/);
  await save(await submit(null, { encoding: "utf-8", separator: "comma" }), pair);

  await open();
  await reject(await submit(textFile("pipe.csv", "|")), 400, "import_pipe_layout",
    zh ? /疑似使用竖线分隔，请另存为/ : /appears to use pipes. Save it with commas, tabs, or semicolons/);
  await reject(await submit(textFile("semicolon.csv", ";")), 400, "import_delimiter_ambiguous",
    zh ? /逗号读出 1 列，使用分号可读出 2 列/ : /column count is 1 .*\(Comma\) and 2 with Semicolon/);
  await save(await submit(null, { separator: "semicolon" }), pair);
  await open();
  await save(await submit(textFile("tab.csv", "\t"), { separator: "tab" }), pair);

  await open();
  await reject(await submit(file("damaged.xlsx", "not a workbook")), 400, "import_excel_parse",
    zh ? /无法读取 Excel 工作簿（BadZipFile）/ : /Could not read the Excel workbook \(BadZipFile\)/);
  const badJson = await submit(file("bad.jsonl", '{}\n\n{"amount":\n'));
  const diagnostic = badJson.body.message_args.diagnostic;
  await reject(badJson, 400, "import_json_syntax", zh ? /JSONL 第 3 行 第 11 列语法错误/ : /JSONL line 3, column 11/);
  assert((await form.getByRole("alert").innerText()).includes(diagnostic));
  const jsonl = '{"item":"A","quantity":27}\n{"item":"B","quantity":31}\n';
  const excel = fs.readFileSync(path.join(root, "import-orders.xlsx"));
  for (const [suffix, content] of [["ndjson", jsonl], ["md", "# Orders"], ["xlsm", excel]]) {
    await reject(await submit(file(`orders.${suffix}`, content)), 400, "import_format", zh
      ? `只支持 CSV、TSV、TXT、Excel .xlsx、JSON、JSONL 和 SQLite，收到 .${suffix}`
      : `Use CSV, TSV, TXT, Excel .xlsx, JSON, JSONL, or SQLite. Received .${suffix}.`);
  }
  await save(await submit(file("valid.jsonl", jsonl)), pair);
  await open();
  await save(await submit(file("orders.xlsx", excel)), pair);

  const direct = await page.evaluate(async route => {
    const response = await fetch(`${route}?filename=pipe.csv&delimiter=pipe`, { method: "POST",
      headers: { "X-Kratos-Access": sessionStorage.getItem("kratos.access") }, body: "item|quantity\nA|27\nB|31\n" });
    return { status: response.status, reason: (await response.json()).reason };
  }, route);
  assert.deepEqual(direct, { status: 400, reason: "import_delimiter" });
  assert.equal((await list()).length, expectedCount);

  const query = await post(page, `${route}/${encodeURIComponent(backup.body.ref)}/query`, {
    command_id: `import-backup-query-${locale}`, name: "verified backup", sql: "SELECT quantity FROM orders", parameters: [],
  });
  assert.equal(query.status, 200, JSON.stringify(query.body));
  assert.deepEqual(query.body.rows, [[27]]);
  return { accepted, options, checks, unsupportedApi: direct, backupRows: query.body.rows };
}

async function main() {
  const browser = await chromium.launch({ channel: "msedge", headless: !word });
  try {
    const setup = await serve(root);
    const context = await browser.newContext({ locale: "en-US", permissions: ["clipboard-read", "clipboard-write"] });
    const page = await context.newPage();
    page.setDefaultTimeout(15000);
    const base = new URL(setup.entry);
    const jump = (sid, entry = base.origin) => {
      const target = new URL(entry);
      target.searchParams.set("session_id", sid);
      return page.goto(target.href);
    };
    const button = (name, scope = page) => scope.getByRole("button", { name, exact: true });
    const answer = id => page.locator(`[data-answer="${id}"]`);
    const pendingPath = `/api/sessions/${setup.waiting}`;
    const mainPath = `/api/sessions/${setup.main}`;
    const draft = page.locator("#question");
    async function language(control, value, open, close) {
      await button(open).click();
      await page.getByLabel(control).selectOption(value);
      await button(close, page.locator("#settings")).click();
    }
    async function send(question) {
      await draft.fill(question);
      await button("Send").click();
      await page.getByText("已办理独立咨询。", { exact: true }).last().waitFor();
    }
    async function copy(scope, keyboard = false) {
      if (keyboard) {
        await button("Copy answer", scope).focus();
        await page.keyboard.press("Enter");
      } else {
        await button("Copy answer", scope).click();
      }
      const status = scope.locator(".sk-actions [role=status]");
      await status.waitFor();
      assert.equal(await status.textContent(), "Copied");
      return page.evaluate(() => navigator.clipboard.readText());
    }
    async function clipboardHtml() {
      return page.evaluate(async () => {
        const [item] = await navigator.clipboard.read();
        const markup = await (await item.getType("text/html")).text();
        const doc = new DOMParser().parseFromString(markup, "text/html");
        return {
          text: doc.body.textContent,
          heading: doc.querySelector("h3")?.textContent,
          bold: doc.querySelector("strong")?.textContent,
          contents: [...doc.querySelectorAll("img,table")].map(element => element.tagName),
          images: [...doc.images].map(image => image.src),
          rows: [...doc.querySelectorAll("tr")].map(row => [...row.cells].map(cell => cell.textContent)),
        };
      });
    }
    await jump(setup.main, setup.entry);
    const pure = answer(setup.pure);
    await pure.waitFor();
    const idle = [];
    const watch = request => {
      if (new URL(request.url()).pathname.endsWith(`/answers/${setup.pure}`)) idle.push(request);
    };
    page.on("request", watch);
    await page.waitForTimeout(11500);
    page.off("request", watch);
    assert.equal(idle.length, 0);
    report.F16 = { idleMs: 11500, repeatedAnswerReads: idle.length };
    assert.equal(await copy(pure, true), "A group is a collection.");
    await button("Actual usage", pure).click();
    await pure.getByText(/1 actual dispatches/).waitFor();
    assert((await pure.innerText()).includes("1 unknown"));
    report.F14 = { directDispatches: 1, missingUsageVisible: true };

    const newResult = await post(page, `/api/sessions/${setup.background}/requests`, { question: "Background result" });
    assert.equal(newResult.status, 200);
    const row = page.locator(".sz-session-row").filter({ has: button("Background result") });
    const unread = row.getByRole("img", { name: "Unread result" });
    await unread.waitFor();
    await button("Settings").click();
    await page.getByLabel("Appearance", { exact: true }).selectOption("dark");
    await button("Close", page.locator("#settings")).click();
    await unread.waitFor();
    await page.reload();
    await unread.waitFor();
    await button("Background result", row).click();
    await page.getByText("已办理独立咨询。", { exact: true }).waitFor();
    await unread.waitFor({ state: "hidden" });
    report.F08 = { appearedInOtherSession: true, survivedThemeAndReload: true, clearedOnReading: true };

    for (const project of ["Review project", "Second project"]) {
      await button(`New session in ${project}`).click();
      await page.locator(".sk-head").getByText(project, { exact: true }).waitFor();
      await send("Same named session");
    }
    await button("New session", page.locator(".sz-list-actions")).click();
    await send("Same named session");
    await page.reload();
    await page.getByText("已办理独立咨询。", { exact: true }).waitFor();
    assert.equal(await page.locator(".sz-project-sessions").getByRole("button", { name: "Same named session" }).count(), 2);
    assert.equal(await page.getByRole("button", { name: "Same named session" }).count(), 3);
    report.F07 = { projectSessions: 2, globalSessions: 1 };

    await jump(setup.waiting);
    await page.getByRole("region", { name: "Confirmation card" }).waitFor();
    await send("Independent while waiting");
    await page.getByRole("region", { name: "Confirmation card" }).waitFor();
    await button("Cancel confirmation").click();
    await page.getByRole("region", { name: "Confirmation card" }).waitFor({ state: "hidden" });
    await page.reload();
    await page.locator(`[data-request="${setup.pending_request}"]`).getByText("Cancelled", { exact: true }).waitFor();
    const db = new DatabaseSync(path.join(root, "data/kratos.db"), { readOnly: true, timeout: 5000 });
    try {
      const count = () => db.prepare("SELECT COUNT(*) AS n FROM model_calls WHERE request_id=?").get(setup.pending_request).n;
      const before = count();
      const late = await post(page, `${pendingPath}/cards/${setup.pending}/answer`, { answers: [{ id: "cost", option_id: "both" }] });
      assert.equal(late.body.state, "cancelled");
      assert.equal(count() - before, 0);
      report.F04 = { afterReload: late.body.state, lateDispatches: 0 };

      await jump(setup.main);
      let unblock;
      const wait = new Promise(resolve => { unblock = resolve; });
      await page.route("**/api/personal-files", async route => { await wait; await route.continue(); }, { times: 1 });
      await button("Data space").click();
      await page.getByText("Loading files", { exact: true }).waitFor();
      assert.equal(await page.getByText("No files yet", { exact: true }).count(), 0);
      unblock();
      await button("rows.csv").click();
      await page.getByLabel("Preview rows").selectOption("1");
      await page.getByText("Showing 1 of 3 rows", { exact: true }).waitFor();
      assert.deepEqual(await page.locator(".sz-asset-list tbody td").allTextContents(), ["1"]);
      await button("Conversations").click();
      await page.route("**/api/personal-files", route => route.abort(), { times: 1 });
      await button("Data space").click();
      await page.getByText(/Could not load files/).waitFor();
      await button("Retry").click();
      await button("rows.csv").waitFor();
      report.F12 = { delayedList: "loading", failedList: "retryable", preview: [1, 3] };
      await button("Conversations").click();

      await button("Upload file", page.locator(".sk-composer")).click();
      await page.locator("#upload").setInputFiles(setup.sqlite);
      await button("Import and allow queries in this session").click();
      const dialog = page.locator("#source-details");
      const version = dialog.getByLabel("Source version");
      async function fillQuery(name, sqlLabel, nameLabel = "Snapshot name") {
        await dialog.getByLabel(nameLabel).fill(name);
        await dialog.getByLabel(sqlLabel).fill("SELECT id,label FROM orders WHERE label='odd'");
      }
      const queryResponse = () => page.waitForResponse(response => response.request().method() === "POST" && response.url().endsWith("/query"));
      async function checkRowLimit(locale, source, sql, name, submit, message) {
        await dialog.getByLabel(source).selectOption("source:lookup:v1");
        await dialog.getByLabel(name).fill(`narrowed_range_${locale}`);
        const statement = dialog.getByLabel(sql);
        await statement.fill("SELECT n FROM sample_rows ORDER BY n");
        const rejected = queryResponse();
        await button(submit, dialog).click();
        const response = await rejected;
        assert.equal(response.status(), 404);
        assert.equal((await response.json()).reason, "sqlite_row_limit");
        await dialog.getByText(message, { exact: true }).waitFor();

        await statement.fill("SELECT n FROM sample_rows ORDER BY n LIMIT 1");
        const accepted = queryResponse();
        await button(submit, dialog).click();
        const snap = await accepted;
        assert.equal(snap.status(), 200);
        assert.deepEqual((await snap.json()).rows, [[1]]);
        await dialog.getByRole("cell", { name: "1", exact: true }).waitFor();
      }
      async function checkBindings(locale, sql, name, bound, submit, shapeMessage, valueMessage) {
        await dialog.getByLabel(name).fill(`bound_parameters_${locale}`);
        await dialog.getByLabel(sql).fill("SELECT id,label FROM orders WHERE id = ?");
        for (const [input, reason, message] of [
          ["7", "sqlite_parameters_shape", shapeMessage],
          ["[[7]]", "sqlite_parameter_value", valueMessage],
        ]) {
          await dialog.getByLabel(bound).fill(input);
          const rejected = queryResponse();
          await button(submit, dialog).click();
          const response = await rejected;
          assert.equal(response.status(), 400);
          assert.equal((await response.json()).reason, reason);
          await dialog.getByText(message, { exact: true }).waitFor();
        }
        await dialog.getByLabel(bound).fill("[9007199254740993]");
        await dialog.getByLabel(sql).fill("SELECT quantity FROM orders WHERE id = ?");
        const failed = queryResponse();
        await button(submit, dialog).click();
        const diagnosis = await failed;
        assert.equal(diagnosis.status(), 400);
        const error = await diagnosis.json();
        assert.equal(error.reason, "sqlite_query_failed");
        assert.equal(error.detail, "no such column: quantity");
        await dialog.getByText(error.detail, { exact: true }).waitFor();
        await dialog.getByLabel(sql).fill("SELECT id,label FROM orders WHERE id = ?");
        const valid = queryResponse();
        await button(submit, dialog).click();
        assert.equal((await valid).status(), 200);
        await dialog.getByRole("cell", { name: "9007199254740993" }).waitFor();
        await dialog.getByRole("cell", { name: "odd", exact: true }).waitFor();
      }
      await fillQuery("retry_case", "Read-only SQL");
      let firstId;
      await page.route("**/query", async route => {
        firstId = JSON.parse(route.request().postData()).command_id;
        assert.equal((await route.fetch()).status(), 200);
        await route.abort();
      }, { times: 1 });
      await button("Run and save", dialog).click();
      await dialog.getByRole("alert").waitFor();
      const accepted = queryResponse();
      await button("Run and save", dialog).click();
      const response = await accepted;
      assert.equal(response.status(), 200);
      assert.equal(JSON.parse(response.request().postData()).command_id, firstId);
      await dialog.getByRole("cell", { name: "9007199254740993" }).waitFor();
      assert.equal(db.prepare("SELECT executed FROM source_queries WHERE command_id=?").get(firstId).executed, 1);
      report.F10 = { sameCommand: true, actualQueries: 1, exactSnapshot: "9007199254740993 / odd" };

      await version.selectOption("source:lookup:v1");
      await fillQuery("retry_case", "Read-only SQL");
      const conflict = queryResponse();
      await button("Run and save", dialog).click();
      assert.equal((await (await conflict).json()).reason, "snapshot_changed");
      await dialog.getByText(/The snapshot already exists/).waitFor();
      await checkBindings("en", "Read-only SQL", "Snapshot name", /Bound parameters/, "Run and save",
        "Bound parameters must be an array or object.",
        "Bound values must be null, text, signed 64-bit integers, or finite real numbers.");
      await checkRowLimit("en", "Source version", "Read-only SQL", "Snapshot name", "Run and save",
        "The query returned too many rows. Narrow the query and try again.");
      await button("Close", dialog).click();
      await language("Display language", "zh", "Settings", "关闭");
      await page.locator(".sk-head").getByRole("button", { name: /^\d+ 个来源$/ }).click();
      await dialog.getByLabel("来源版本").selectOption("source:lookup:v1");
      await fillQuery("retry_case", "只读 SQL", "快照名称");
      await button("执行并保存", dialog).click();
      await dialog.getByText(/快照目标已存在/).waitFor();
      await checkBindings("zh", "只读 SQL", "快照名称", /绑定参数/, "执行并保存",
        "绑定参数须为数组或对象", "参数支持 null、文本、有符号 64 位整数和有限实数");
      await checkRowLimit("zh", "来源版本", "只读 SQL", "快照名称", "执行并保存",
        "查询结果超过行数上限，请缩小读取范围");
      await button("关闭", dialog).click();
      await language("界面语言", "en", "设置", "Close");
      report.F11 = { sameConflict: ["en", "zh"], scalarBinding: ["en", "zh"], nestedBinding: ["en", "zh"],
        validArray: ["en", "zh"], sqliteDiagnostic: { locales: ["en", "zh"], detail: "no such column: quantity" },
        rowLimit: { locales: ["en", "zh"], rejectedRows: 10001, limitedRows: [[1]] } };

      await page.locator(".sk-head").getByRole("button", { name: /^\d+ sources$/ }).click();
      await version.selectOption("source:rows:v1");
      await dialog.getByText("Edit source description").click();
      await dialog.getByLabel("Row grain").fill("local draft");
      const description = `${mainPath}/sources/source:rows:v1/description`;
      assert.equal((await post(page, description, { expected_revision: 0, grain: "other grain",
        columns: { id: { meaning: "other meaning" } } })).status, 200);
      await button("Save description", dialog).click();
      await dialog.getByText(/Current saved revision v1/).waitFor();
      assert.equal(await dialog.getByLabel("Row grain").inputValue(), "local draft");
      assert.equal(await dialog.getByLabel("Meaning", { exact: true }).inputValue(), "other meaning");
      const stored = page.waitForResponse(r => r.url().endsWith("/description") && r.request().method() === "POST");
      await button("Save description", dialog).click();
      const save = await stored;
      assert.equal(save.status(), 200);
      assert.deepEqual(JSON.parse(save.request().postData()), { expected_revision: 1,
        grain: "local draft", columns: { id: { meaning: "other meaning", unit: "" } } });
      report.F13 = { retryRevision: 1, draftRetained: true, concurrentFieldRetained: true };
    } finally { db.close(); }

    await jump(setup.mixed);
    const mixed = answer(setup.mixed_answer);
    await mixed.locator("[data-result]").first().waitFor();
    assert.equal(await mixed.locator(":scope > section:not([data-result]) [data-result]").count(), 3);
    await mixed.getByRole("button", { name: "View chart" }).nth(0).click();
    await mixed.getByRole("button", { name: "View chart" }).nth(1).click();
    assert.equal(await mixed.locator("iframe,table").count(), 0);
    const beforeCopy = workCounts();
    const mixedPlain = await copy(mixed);
    const rich = await clipboardHtml();
    const rows = Array.from({ length: 72 }, (_, index) => {
      const day = index + 1;
      const count = 12 + 7 * day % 19;
      return [`D${String(day).padStart(3, "0")}`, String(count), String(count * (20 + day % 6))];
    });
    assert.deepEqual(rich.rows, [["day", "count", "revenue"], ...rows]);
    assert.deepEqual(rich.contents, ["IMG", "TABLE", "IMG"]);
    assert(rich.images.every(image => image.startsWith("data:image/png;base64,")));
    assert.notEqual(rich.images[0], rich.images[1]);
    assert.equal(rich.heading, "每日订单和收入");
    assert.equal(rich.bold, "72 天");
    assert(mixedPlain.includes(rows[71].join("\t")) && mixedPlain.includes("单位为元"));
    assert(mixedPlain.includes("count · 笔") && mixedPlain.includes("revenue · 元"));
    assert.equal(mixedPlain.split("每日订单量按").length, 2);
    assert(rich.text.includes("series.csv"));
    assert(!rich.text.includes("OUTSIDE-F09") && !mixedPlain.includes("OUTSIDE-F09"));
    const table = mixed.locator("[data-result]").nth(1);
    await button("View data", table).click();
    await button("Next", table).click();
    await table.getByRole("cell", { name: "D051", exact: true }).waitFor();
    assert.equal(await copy(mixed), mixedPlain);
    assert.deepEqual((await clipboardHtml()).rows, rich.rows);
    await button("View data", table).click();

    const incompletePage = "**/results/*?after=50&limit=50";
    await page.route(incompletePage, route => route.abort(), { times: 1 });
    await button("Copy answer", mixed).click();
    await mixed.getByText("Could not copy the answer. Try again.", { exact: true }).waitFor();
    assert.equal(await page.evaluate(() => navigator.clipboard.readText()), mixedPlain);
    const failedChart = "**/files/html?*";
    await page.route(failedChart, route => route.fulfill({
      contentType: "text/html", body: "<!doctype html><html><body><p>Chart unavailable</p></body></html>",
    }), { times: 1 });
    await button("Copy answer", mixed).click();
    await mixed.getByText("Could not copy the answer. Try again.", { exact: true }).waitFor();
    assert.equal(await page.evaluate(() => navigator.clipboard.readText()), mixedPlain);
    const preview = answer(setup.preview);
    const previewPlain = await copy(preview);
    assert.deepEqual((await clipboardHtml()).rows, [["day", "count", "revenue"], ...rows.slice(0, 3)]);
    await page.evaluate(() => {
      Object.defineProperty(navigator.clipboard, "write", {
        configurable: true, value: () => Promise.reject(new DOMException("Clipboard denied", "NotAllowedError")),
      });
    });
    await button("Copy answer", preview).click();
    await preview.getByText("Could not copy the answer. Try again.", { exact: true }).waitFor();
    assert.equal(await page.evaluate(() => navigator.clipboard.readText()), previewPlain);
    await page.evaluate(() => { delete navigator.clipboard.write; });
    const file = answer(setup.only_file);
    await button("CSV", file).waitFor();
    assert.equal(await file.locator("[data-answer-text]").count(), 0);
    assert((await copy(file)).includes(".csv"));
    await jump(setup.tables);
    const joined = answer(setup.joined);
    await joined.locator("[data-result]").first().waitFor();
    assert.equal(await joined.locator(":scope > section:not([data-result]) [data-result]").count(), 2);
    assert.equal(await joined.locator(":scope > section[data-result]").count(), 0);
    const original = joined.locator("[data-answer-block]");
    const originalBlocks = await original.allTextContents();
    assert.deepEqual(originalBlocks, ["连接表 p1", "独立右表 p3"]);
    await language("Display language", "zh", "Settings", "关闭");
    assert.deepEqual(await original.allTextContents(), originalBlocks);
    await language("界面语言", "en", "设置", "Close");
    await button("Actual usage", joined).click();
    await joined.getByText(/4 actual dispatches/).waitFor();
    await page.route("**/events?*", route => route.fulfill({ json: [] }));
    const other = await context.newPage();
    const token = await page.evaluate(() => sessionStorage.getItem("kratos.access"));
    await other.addInitScript(value => sessionStorage.setItem("kratos.access", value), token);
    await other.goto(base.origin);
    await page.route("**/results/*?after=0&limit=50", async route => {
      const saved = await route.fetch();
      const revoked = await post(other, `/api/sessions/${setup.tables}/sources/${setup.joined_origin}/revoke`, {});
      assert.equal(revoked.status, 200);
      await joined.getByText("Some content is unavailable", { exact: true }).waitFor();
      await route.fulfill({ response: saved });
    }, { times: 1 });
    await page.bringToFront();
    const previousClip = await page.evaluate(() => navigator.clipboard.readText());
    await button("Copy answer", joined).click();
    await joined.getByText(/The visible answer changed|Could not copy the answer/).waitFor();
    assert.equal(await page.evaluate(() => navigator.clipboard.readText()), previousClip);
    await other.close();
    await page.bringToFront();
    await joined.getByText("Some content is unavailable", { exact: true }).waitFor();
    const remaining = joined.locator("[data-result]");
    async function checkUnavailableNotice(count, en, zh) {
      await joined.getByText(en, { exact: true }).waitFor();
      assert.equal(await joined.getByText(zh, { exact: true }).count(), 0);
      assert.equal(await remaining.count(), count);
      await language("Display language", "zh", "Settings", "关闭");
      await joined.getByText(zh, { exact: true }).waitFor();
      assert.equal(await remaining.count(), count);
      await language("界面语言", "en", "设置", "Close");
      await joined.getByText(en, { exact: true }).waitFor();
      assert.equal(await remaining.count(), count);
    }
    const partialRead = await page.request.get(new URL(`/api/sessions/${setup.tables}/answers/${setup.joined}`, base).href,
      { headers: { "X-Kratos-Access": token } });
    assert.equal(partialRead.status(), 200);
    const partialView = await partialRead.json();
    assert.equal(partialView.product_views.length, 1);
    assert(Object.values(partialView.note_codes).includes("answer_basis_unavailable"));
    await checkUnavailableNotice(1, "Some material used in this answer or its review can no longer be verified. The affected content has been hidden.",
      "答复正文或审核说明所依据的部分材料当前不可核对，相应内容未提供。");
    await page.reload();
    await remaining.first().waitFor();
    const plain = await copy(joined);
    assert(plain.includes("单源变换结果") && !plain.includes("连接表") && !plain.includes("A group"));
    assert.deepEqual((await clipboardHtml()).rows, [["k", "note"], ["2", "match"], ["3", "right"]]);
    await button("Actual usage", joined).click();
    await joined.getByText("Full request usage is unavailable", { exact: true }).waitFor();
    assert.deepEqual(workCounts(), beforeCopy);
    report.F09 = { normal: true, fullTableRows: 72, fromSecondPage: true, chartsInOrder: 2, formalTopRows: 3,
      failureKeptClipboard: ["table page", "chart conversion", "browser write"], midCopyRevocationKeptClipboard: true,
      removedTextExcluded: true,
      newCalls: 0, newReviews: 0, newExecutions: 0, newQueries: 0 };
    report.F14.restricted = true;
    report.F15 = { inlineTables: 2, mixedProducts: 3, fileOnly: true, remainingAfterRevocation: 1 };
    const external = await context.newPage();
    await external.addInitScript(value => sessionStorage.setItem("kratos.access", value), token);
    await external.goto(base.origin);
    const affectedAnswer = page.waitForResponse(response =>
      new URL(response.url()).pathname.endsWith(`/answers/${setup.joined}`));
    const further = await post(external, `/api/sessions/${setup.tables}/sources/${setup.joined_independent}/revoke`, {});
    assert.equal(further.status, 200);
    await external.close();
    await page.bringToFront();
    const redactedRead = await affectedAnswer;
    assert.equal(redactedRead.status(), 200);
    const redactedView = await redactedRead.json();
    assert.deepEqual(redactedView.product_views, []);
    assert.equal(redactedView.body_code, "answer_content_unavailable");
    await checkUnavailableNotice(0, "The content relies on data that is no longer accessible and has been hidden.",
      "（部分内容依赖的数据已撤销读取或不可读，未提供。）");
    assert.deepEqual(workCounts(), beforeCopy);
    report.F11.revokedReadback = { locales: ["en", "zh"], visibleProducts: [2, 1, 0], newWork: 0 };
    report.F16.crossWindowRevocationWithEventsLost = true;

    await jump(setup.mixed);
    await preview.locator("[data-result]").waitFor();
    const resultRef = await preview.locator("[data-result]").getAttribute("data-result");
    const catalog = new DatabaseSync(path.join(root, "data/kratos.db"), { readOnly: true, timeout: 5000 });
    let digest;
    try {
      digest = catalog.prepare("SELECT artifact_sha FROM results WHERE result_id=?").get(resultRef).artifact_sha;
    } finally { catalog.close(); }
    assert.match(digest, /^[a-f0-9]{64}$/);
    const artifact = path.join(root, "data/artifacts", digest.slice(0, 2), digest);
    const withheld = path.join(root, "withheld-result");
    const beforeReconnect = workCounts();
    const recovered = [];
    const watchRecovery = response => {
      if (new URL(response.url()).pathname === `/api/sessions/${setup.mixed}/answers/${setup.preview}`) {
        recovered.push(response);
      }
    };
    fs.renameSync(artifact, withheld);
    page.on("response", watchRecovery);
    try {
      await page.route(`**/sessions/${setup.mixed}/turns`, route => route.abort(), { times: 1 });
      const offline = page.getByText("Disconnected. Reconnecting.", { exact: true });
      await offline.waitFor();
      await offline.waitFor({ state: "hidden" });
      const missingEn = "Some result files are missing. The affected results have been hidden.";
      const missingZh = "部分登记结果的原件缺失，相应内容未显示。";
      const originalHeading = mixed.getByRole("heading", { name: "每日订单和收入", exact: true });
      await preview.getByText(missingEn, { exact: true }).waitFor();
      assert.equal(await preview.getByText(missingZh, { exact: true }).count(), 0);
      await originalHeading.waitFor();
      assert.equal(await preview.locator("[data-result]").count(), 0);
      for (let index = 0; index < 3; index++) {
        const response = await page.waitForResponse(r => r.url().endsWith(`/sessions/${setup.mixed}/turns`) && r.ok());
        const turn = (await response.json()).find(turn => turn.answer_id === setup.preview);
        assert.equal(turn.answer_revision, 0);
      }
      assert.equal(recovered.length, 1);
      const view = await recovered[0].json();
      assert.equal(view.redacted, true);
      assert.deepEqual(view.product_views, []);
      assert.equal(view.notes[Object.keys(view.note_codes).find(index => view.note_codes[index] === "result_artifact_missing")],
        missingZh);
      await language("Display language", "zh", "Settings", "关闭");
      await preview.getByText(missingZh, { exact: true }).waitFor();
      assert.equal(await preview.getByText(missingEn, { exact: true }).count(), 0);
      await originalHeading.waitFor();
      assert.equal(await preview.locator("[data-result]").count(), 0);
      await language("界面语言", "en", "设置", "Close");
      await preview.getByText(missingEn, { exact: true }).waitFor();
      assert.equal(recovered.length, 1);
      assert.deepEqual(workCounts(), beforeReconnect);
      report.F11.missingResult = { locales: ["en", "zh"], visibleProducts: 0, originalHeadingPreserved: true };
      report.F16.reconnectAfterArtifactLoss = { answerReads: recovered.length, visibleProducts: 0, newWork: 0 };
    } finally {
      page.off("response", watchRecovery);
      fs.renameSync(withheld, artifact);
    }

    const csv = button("CSV", file);
    const beforeCsv = workCounts();
    assert(await csv.isEnabled());
    const downloading = page.waitForEvent("download");
    await csv.click();
    const download = await downloading;
    const csvRows = fs.readFileSync(await download.path(), "utf8").replace(/^\uFEFF/, "").trim().split(/\r?\n/);
    assert.equal(csvRows.length, 73);
    assert.equal(csvRows[0], "day,count,revenue");
    assert.equal(csvRows.at(-1), "D072,22,440");
    const exportRef = await file.locator("[data-result]").getAttribute("data-result");
    const exportDb = new DatabaseSync(path.join(root, "data/kratos.db"), { readOnly: true, timeout: 5000 });
    let csvDigest;
    try {
      const { meta } = exportDb.prepare("SELECT meta FROM results WHERE result_id=?").get(exportRef);
      csvDigest = JSON.parse(meta).formats.csv.sha256;
    } finally { exportDb.close(); }
    assert.match(csvDigest, /^[a-f0-9]{64}$/);
    const csvPath = path.join(root, "data", "artifacts", csvDigest.slice(0, 2), csvDigest);
    const withheldCsv = path.join(root, "withheld-csv");
    const label = "原始明细 · CSV";
    const missingCsvEn = "This file is currently unavailable for download.";
    const missingCsvZh = "所求文件当前不可下载。";
    fs.renameSync(csvPath, withheldCsv);
    try {
      const opened = page.waitForResponse(response => new URL(response.url()).pathname ===
        `/api/sessions/${setup.mixed}/answers/${setup.only_file}`);
      await page.reload();
      const response = await opened;
      assert.equal(response.status(), 200);
      const view = await response.json();
      assert.equal(view.delivery, "none");
      assert(view.items.some(item => item.kind === "file" && item.format === "csv" &&
        item.state === "missing" && item.label === label));
      assert.equal(view.product_views[0].files[0].status, "missing");
      assert(Object.values(view.note_codes).some(note => note.code === "result_file_unavailable" && note.label === label));
      await file.getByText(`${label} · ${missingCsvEn}`, { exact: true }).waitFor();
      assert.equal(await csv.getAttribute("title"), missingCsvEn);
      assert(await csv.isDisabled());

      await language("Display language", "zh", "Settings", "关闭");
      await file.getByText(`${label} · ${missingCsvZh}`, { exact: true }).waitFor();
      assert.equal(await csv.getAttribute("title"), missingCsvZh);
      assert(await csv.isDisabled());
      await language("界面语言", "en", "设置", "Close");
      await file.getByText(`${label} · ${missingCsvEn}`, { exact: true }).waitFor();
      assert.deepEqual(workCounts(), beforeCsv);
      report.F11.missingCsv = { locales: ["en", "zh"], downloadRows: 72, label, delivery: view.delivery, newWork: 0 };
    } finally {
      fs.renameSync(withheldCsv, csvPath);
    }

    const importDb = new DatabaseSync(path.join(root, "import-wal.sqlite"));
    try {
      importDb.exec("PRAGMA journal_mode=WAL; CREATE TABLE orders(quantity INTEGER); INSERT INTO orders VALUES(27)");
      importDb.prepare("VACUUM INTO ?").run(path.join(root, "import-backup.sqlite"));
    } finally { importDb.close(); }
    const beforeImport = workCounts();
    report.imports = { en: await checkImports(page, jump, "en") };
    await language("Display language", "zh", "Settings", "关闭");
    report.imports.zh = await checkImports(page, jump, "zh");
    await language("界面语言", "en", "设置", "Close");
    assert.deepEqual({ ...workCounts() }, { ...beforeImport, queries: beforeImport.queries + 2 });

    const empty = await serve(path.join(root, "empty"), true);
    await page.goto(empty.entry);
    await button("Data space").click();
    await page.getByText("No files yet", { exact: true }).waitFor();
    report.F12.empty = true;
    report.browser = browser.version();
    if (word) {
      await jump(setup.mixed);
      await page.bringToFront();
      await copy(mixed);
      report.wordPaste = await checkWord();
    }
  } finally {
    try {
      await browser.close();
      await Promise.all(children.map(async child => {
        if (child.exitCode !== null || child.signalCode !== null) return;
        const stopped = once(child, "exit");
        child.kill();
        await stopped;
      }));
      if (report.wordPaste) report.wordReopen = await checkWord(true);
    } finally {
      fs.writeFileSync(path.join(root, "observed.json"), JSON.stringify(report, null, 2));
      console.log(root, JSON.stringify(report));
    }
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
