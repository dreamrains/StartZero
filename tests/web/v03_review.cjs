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
// V0.4 retains already delivered results after withdrawal. Keep the original V0.3 branch for historical checks.
const retained = process.argv.includes("--retained");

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
  // The composer's add button opens a menu; uploading is its first entry.
  const open = async () => {
    await page.locator(".sk-composer").getByRole("button",
      { name: zh ? "添加附件或来源" : "Add attachment or source", exact: true }).click();
    await page.getByRole("menuitem", { name: zh ? "上传文件" : "Upload file", exact: true }).click();
  };
  const file = (name, content) => ({ name, mimeType: "application/octet-stream", buffer: Buffer.from(content) });
  async function submit(input, { encoding, separator } = {}) {
    if (input) await upload.setInputFiles(input);
    if (encoding) await form.locator('select[name="encoding"]').selectOption(encoding);
    if (separator !== undefined) await delimiter.selectOption(separator);
    await form.locator('button[type="submit"]').click();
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
    if (result.body.overview) {
      await page.locator(".sk-head").getByRole("button", { name: /个来源| sources?$/ }).click();
      await detail.getByLabel(zh ? "来源版本" : "Source version").selectOption(result.body.ref);
    }
    await detail.waitFor();
    const sources = await list();
    assert.equal(sources.length, ++expectedCount);
    assert(sources.some(source => source.ref === result.body.ref), JSON.stringify(sources));
    if (values) {
      await page.waitForFunction(({ ref, rows }) => {
        const panel = document.querySelector("#source-details");
        const actual = Array.from(panel?.querySelectorAll(".sz-source-preview tr") ?? [], row =>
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
    // Usage details sit in the answer's "More" menu and open a dialog; close it so the page can be used again.
    async function openUsage(scope) {
      await button("More", scope).scrollIntoViewIfNeeded();
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      await button("More", scope).click();
      await page.getByRole("menuitem", { name: "Actual usage", exact: true }).click();
      await page.locator("#usage-dialog").waitFor();
    }
    const closeUsage = () => button("Close", page.locator("#usage-dialog")).click();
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
    await openUsage(pure);
    await pure.getByText(/1 actual dispatches/).waitFor();
    assert((await pure.innerText()).includes("1 unknown"));
    await closeUsage();
    report.F14 = { directDispatches: 1, missingUsageVisible: true };

    const newResult = await post(page, `/api/sessions/${setup.background}/requests`, { question: "Background result" });
    assert.equal(newResult.status, 200);
    const row = page.locator(".sz-session-row").filter({ has: button("Background result") });
    const unread = row.getByRole("img", { name: "Unread result" });
    await unread.waitFor();
    await button("Settings").click();
    await page.locator("#settings").getByText("Dark", { exact: true }).click();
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
    // The click hands over to the composer: nothing on the button keeps focus that a keystroke would ring, and typing
    // can start at once.
    await page.waitForFunction(() => document.activeElement?.id === "question");
    await send("Same named session");
    await page.reload();
    await page.getByText("已办理独立咨询。", { exact: true }).waitFor();
    assert.equal(await page.locator(".sz-project-sessions").getByRole("button", { name: "Same named session" }).count(), 2);
    assert.equal(await page.getByRole("button", { name: "Same named session" }).count(), 3);
    report.F07 = { projectSessions: 2, globalSessions: 1 };

    // The list has a heading for projects and one for chats outside them. A heading folds its whole group, a project
    // row folds only that project, and each heading carries a "+" that appears while the pointer is on the heading.
    const list = page.locator(".sk-list");
    const headings = list.locator(".sk-row--group");
    const projectRows = list.locator(".sk-row--project");
    const projectChats = list.locator(".sz-project-sessions .sz-session-row");
    const states = locator => locator.evaluateAll(nodes => nodes.map(node => node.querySelector("[aria-expanded]").getAttribute("aria-expanded")).join(""));
    const titleLeft = selector => list.locator(selector).evaluateAll(nodes =>
      [...new Set(nodes.map(node => Math.round(node.querySelector(".sk-row__title").getBoundingClientRect().left)))]);
    assert.deepEqual(await headings.evaluateAll(nodes => nodes.map(node => node.textContent.trim())), ["Projects", "No project"]);
    // Every chat title sits in the same column as the project names, whatever stands in the icon slot before it.
    const nameColumn = await titleLeft(".sk-row--project");
    assert.equal(nameColumn.length, 1);
    assert.deepEqual(await titleLeft(".sz-session-row"), nameColumn);
    // The arrow of a heading follows its title closely, as in Codex.
    const arrowGap = await headings.first().evaluate(row => Math.round(row.querySelector(".sk-row__chev").getBoundingClientRect().left
      - row.querySelector(".sk-row__title").getBoundingClientRect().right));
    assert.ok(arrowGap >= 4 && arrowGap <= 12, `arrow sits ${arrowGap}px after the title`);
    // Rail, list and canvas each have a background of their own.
    assert.equal(new Set(await page.evaluate(() => [".sk-rail", ".sk-list", ".sk-canvas"]
      .map(selector => getComputedStyle(document.querySelector(selector)).backgroundColor))).size, 3);
    const chatsInProjects = await projectChats.count();
    const chatsOutside = await list.locator(".sk-list__body > .sz-session-row").count();
    // A project row folds that project alone; the folder icon tells an open one from a closed one.
    for (const row of await projectRows.all()) await row.locator("button[aria-expanded]").click();
    assert.equal(await states(projectRows), "false".repeat(await projectRows.count()));
    assert.equal(await projectChats.count(), 0);
    assert.equal(await list.locator(".sk-list__body > .sz-session-row").count(), chatsOutside);
    for (const row of await projectRows.all()) await row.locator("button[aria-expanded]").click();
    assert.equal(await projectChats.count(), chatsInProjects);
    // A heading folds its whole group, and the fold outlives a reload.
    const projectsHeading = headings.first().locator("button[aria-expanded]");
    const chevron = headings.first().locator(".sk-row__chev");
    await projectsHeading.click();
    assert.equal(await projectRows.count(), 0);
    // The arrow of a folded heading stays without the pointer on it (after its fade-in).
    await page.mouse.move(760, 520);
    await page.waitForFunction(() => getComputedStyle(document.querySelector(".sk-row--group .sk-row__chev")).opacity === "1");
    await page.reload();
    await page.getByText("已办理独立咨询。", { exact: true }).last().waitFor();
    assert.equal(await projectsHeading.getAttribute("aria-expanded"), "false");
    assert.equal(await projectRows.count(), 0);
    assert.equal(await chevron.evaluate(node => getComputedStyle(node).opacity), "1");
    // The "+" shows while the heading is pointed at; a project created from it is shown, so the group unfolds.
    const addProject = headings.first().getByRole("button", { name: "New project", exact: true });
    assert.equal(await addProject.evaluate(node => getComputedStyle(node).opacity), "0");
    await headings.first().hover();
    await page.waitForFunction(() => [...document.querySelectorAll(".sk-row--group")].some(node => node.matches(":hover")));
    await page.waitForTimeout(250);
    assert.equal(await addProject.evaluate(node => getComputedStyle(node).opacity), "1");
    // The "+" sits at the end of the heading, far from the title and its arrow.
    const [headingBox, addBox] = await Promise.all([headings.first().boundingBox(), addProject.boundingBox()]);
    assert.ok(headingBox.x + headingBox.width - (addBox.x + addBox.width) <= 12, "the + sits at the end of the heading");
    await addProject.click();
    await page.locator("#project-dialog").waitFor();
    await page.locator("#project-dialog input").fill("Third project");
    await button("Create", page.locator("#project-dialog")).click();
    await page.locator("#project-dialog").waitFor({ state: "hidden" });
    await projectRows.filter({ hasText: "Third project" }).waitFor();
    // Opening a chat shows it in the list: its group and its project unfold.
    await projectsHeading.click();
    const projectId = await page.evaluate(async () => {
      const response = await fetch("/api/projects", { headers: { "X-Kratos-Access": sessionStorage.getItem("kratos.access") } });
      return (await response.json()).find(item => item.name === "Review project").project_id;
    });
    const inside = await post(page, "/api/sessions", { project_id: projectId, command_id: "chat-inside-a-project" });
    assert.equal(inside.status, 200, JSON.stringify(inside.body));
    await jump(inside.body.session_id);
    await page.locator(".sk-row--project").filter({ hasText: "Review project" }).waitFor();
    assert.equal(await projectRows.filter({ hasText: "Review project" }).locator("button[aria-expanded]").getAttribute("aria-expanded"), "true");
    // The "+" on the other heading starts a chat outside projects and hands over to the composer, as does the "+"
    // on a project row for a chat inside it.
    await headings.nth(1).getByRole("button", { name: "New chat without a project", exact: true }).click();
    await page.waitForFunction(() => document.activeElement?.id === "question");
    assert.equal(await page.locator(".sk-turn").count(), 0);
    await button("New session in Third project").click();
    await page.waitForFunction(() => document.activeElement?.id === "question");
    assert.equal(await page.locator(".sk-turn").count(), 0);
    report.F18 = { headings: 2, chatTitlesInOneColumn: true, projectFolds: "alone", headingFold: "whole group, kept across reload", created: "project and chats" };

    // F19. A project is dragged into another order by the grip that takes the place of its folder icon. The order is
    // this browser's own and outlives a reload; the keyboard does the same on the grip.
    const blocks = page.locator(".sk-list__body > .sk-project");
    const namesOf = () => blocks.evaluateAll(nodes => nodes.map(node => node.querySelector(".sk-row__title").textContent));
    const rowOf = name => projectRows.filter({ hasText: name });
    const gripOf = name => page.getByRole("button", { name: `Reorder “${name}”`, exact: true });
    const grips = page.locator(".sk-list__body .sk-grip");
    const still = async () => {
      assert.equal(await page.locator(".is-sorting, .is-dragging").count(), 0, "nothing is left in its sorting state");
      assert.deepEqual(await blocks.evaluateAll(nodes => nodes.map(node => node.style.transform)), ["", "", ""], "no block keeps a transform");
    };
    const start = await namesOf();
    assert.equal(start.length, 3);
    assert.equal(await grips.count(), 3, "every project has a grip");
    const last = start[start.length - 1];
    const others = start.filter(name => name !== last);
    // The grip is not there to see until the row is pointed at, and then it replaces the folder icon. The pointer
    // still rests on a project row from the step before, so it is moved away before the resting state is read.
    await page.mouse.move(760, 520);
    await page.waitForFunction(() => [...document.querySelectorAll(".sk-list__body .sk-grip")]
      .every(node => getComputedStyle(node).opacity === "0"));
    assert.equal(await gripOf(last).evaluate(node => getComputedStyle(node).opacity), "0");
    await rowOf(last).hover();
    await page.waitForFunction(() => getComputedStyle(document.querySelector(".sk-row--project:hover > .sk-grip")).opacity === "1");
    await page.waitForFunction(() => getComputedStyle(document.querySelector(".sk-row--project:hover .sk-row__folder")).opacity === "0");
    assert.equal(await rowOf(last).locator(".sk-row__folder").evaluate(node => getComputedStyle(node).opacity), "0");
    const folder = await rowOf(last).locator("button[aria-expanded]").getAttribute("aria-expanded");
    const hadChats = await blocks.filter({ hasText: last }).locator(".sz-session-row").count() > 0;
    const from = await gripOf(last).boundingBox();
    const first = await rowOf(others[0]).boundingBox();
    await page.mouse.move(from.x + from.width / 2, from.y + from.height / 2);
    await page.mouse.down();
    // A press that has not moved yet is only a press
    await page.mouse.move(from.x + from.width / 2 + 1, from.y + from.height / 2 + 1);
    assert.equal(await page.locator(".is-sorting").count(), 0);
    await page.mouse.move(from.x + from.width / 2 + 30, from.y + from.height / 2 - 12, { steps: 5 });
    // In the air: the dragged project is lifted, its chats are folded for the time and the list stops reacting to the pointer.
    assert.deepEqual(await page.locator(".sk-project.is-dragging > .sk-row .sk-row__title").allTextContents(), [last]);
    assert.equal(await page.locator(".sk-list__body.is-sorting").count(), 1);
    if (hadChats) assert.equal(await blocks.filter({ hasText: last }).locator(".sz-project-sessions").isVisible(), false);
    await page.mouse.move(from.x + from.width / 2 + 30, first.y + 4, { steps: 14 });
    await page.mouse.up();
    const moved = [last, ...others];
    assert.deepEqual(await namesOf(), moved, "the dragged project comes first");
    await still();
    assert.equal(await rowOf(last).locator("button[aria-expanded]").getAttribute("aria-expanded"), folder, "the drag was not a click");
    assert.deepEqual(JSON.parse(await page.evaluate(() => localStorage.getItem("kratos.project-order"))).length, 3);
    await page.reload();
    await blocks.first().waitFor();
    assert.deepEqual(await namesOf(), moved, "the order outlives a reload");
    // The keyboard on the grip: Enter picks the project up, an arrow moves it, Enter drops it, and the focus stays on the grip.
    const grip = gripOf(last);
    await grip.focus();
    await page.keyboard.press("Enter");
    await page.getByRole("status").filter({ hasText: "Position 1 of 3" }).waitFor();
    await page.keyboard.press("ArrowDown");
    await page.getByRole("status").filter({ hasText: "Position 2 of 3" }).waitFor();
    assert.equal(await page.locator(".sk-project.is-dragging").count(), 1);
    await page.keyboard.press("Enter");
    await still();
    assert.deepEqual(await namesOf(), [others[0], last, others[1]], "dropped one place lower");
    assert.equal(await grip.evaluate(node => node === document.activeElement), true, "focus stays on the grip");
    // Escape puts it back where it was.
    await page.keyboard.press("Enter");
    await page.keyboard.press("ArrowDown");
    await page.keyboard.press("Escape");
    await still();
    assert.deepEqual(await namesOf(), [others[0], last, others[1]]);
    // A click on the grip without dragging is a click on the row: the folder folds or unfolds.
    const expanded = await rowOf(last).locator("button[aria-expanded]").getAttribute("aria-expanded");
    await grip.click();
    assert.equal(await rowOf(last).locator("button[aria-expanded]").getAttribute("aria-expanded"), expanded === "true" ? "false" : "true");
    // The menu that moves a chat lists the projects in the same order, and a project that is new comes last.
    await page.locator(".sk-list__body > .sz-session-row .sk-row__more").first().click();
    await page.getByRole("menuitem", { name: "Move to project", exact: true }).click();
    const offered = (await page.getByRole("menuitem").allTextContents()).map(text => text.trim());
    assert.deepEqual(offered.slice(0, 3), [others[0], last, others[1]]);
    await page.keyboard.press("Escape");
    await headings.first().getByRole("button", { name: "New project", exact: true }).click();
    await page.locator("#project-dialog input").fill("Fourth project");
    await button("Create", page.locator("#project-dialog")).click();
    await page.locator("#project-dialog").waitFor({ state: "hidden" });
    await projectRows.filter({ hasText: "Fourth project" }).waitFor();
    assert.equal((await namesOf()).slice(-1)[0], "Fourth project", "a new project comes last");
    // An arrangement that names a project which is gone is ignored for that one.
    await page.evaluate(() => {
      const order = JSON.parse(localStorage.getItem("kratos.project-order"));
      order.unshift("project:gone");
      localStorage.setItem("kratos.project-order", JSON.stringify(order));
    });
    await page.reload();
    await projectRows.filter({ hasText: "Fourth project" }).waitFor();
    assert.deepEqual(await namesOf(), [others[0], last, others[1], "Fourth project"]);
    report.F19 = { grip: "on hover, replaces the folder icon", drag: "pointer and keyboard", kept: "across a reload", newProject: "last" };

    await jump(setup.waiting);
    await page.getByRole("region", { name: "Confirmation card" }).waitFor();
    // The state of the latest round sits above the composer, with what can still be done about it.
    const strip = page.locator(".sk-compose-inner > .sk-notice");
    await strip.getByText("This round continues after you confirm the approach.").waitFor();
    await button("Go to confirmation", strip).click();
    await send("Independent while waiting");
    await page.getByRole("region", { name: "Confirmation card" }).waitFor();
    await button("Cancel confirmation").click();
    await page.getByRole("region", { name: "Confirmation card" }).waitFor({ state: "hidden" });
    await page.reload();
    await page.locator(`[data-request="${setup.pending_request}"]`).getByText("Cancelled", { exact: true }).waitFor();
    // The supplement went out as its own round and was answered, so the notice follows that later round.
    await strip.waitFor({ state: "hidden" });
    const db = new DatabaseSync(path.join(root, "data/kratos.db"), { readOnly: true, timeout: 5000 });
    try {
      const count = () => db.prepare("SELECT COUNT(*) AS n FROM model_calls WHERE request_id=?").get(setup.pending_request).n;
      const before = count();
      const late = await post(page, `${pendingPath}/cards/${setup.pending}/answer`, { answers: [{ id: "cost", option_id: "both" }] });
      assert.equal(late.body.state, "cancelled");
      assert.equal(count() - before, 0);
      report.F04 = { afterReload: late.body.state, lateDispatches: 0 };

      // A cancelled round with nothing after it: the notice says so, and 「知道了」 hides the notice, not the round.
      await jump(setup.plain);
      await page.getByRole("region", { name: "Confirmation card" }).waitFor();
      await button("Cancel confirmation").click();
      await strip.getByText("This round was cancelled. No formal answer this round").waitFor();
      await button("Got it", strip).click();
      await strip.waitFor({ state: "hidden" });
      await page.locator(`[data-request="${setup.plain_request}"]`).getByText("Cancelled", { exact: true }).waitFor();

      // A failed round offers 「重新分析」: the same question goes out as a new round and the failed one is kept.
      await jump(setup.failed);
      await strip.getByText("This round failed: The model returned no answer body. No formal answer this round").waitFor();
      await button("Run again", strip).click();
      await page.getByText("已办理独立咨询。", { exact: true }).last().waitFor();
      await strip.waitFor({ state: "hidden" });
      assert.deepEqual(await page.locator(".sk-user > .sk-bubble").allTextContents(), ["A round that fails", "A round that fails"]);
      assert.equal(await page.locator(`[data-request="${setup.failed_request}"] .sk-run.is-failed`).count(), 1);
      // Other reasons are named as well. A code with no wording of its own is reported as unknown, and the code is kept.
      for (const [sid, reason] of [[setup.timed_out, "The model service did not answer in time"],
        [setup.crashed, "Internal error"], [setup.unexplained, "Unknown reason (not_a_known_code)"]]) {
        await jump(sid);
        await strip.getByText(`This round failed: ${reason}. No formal answer this round`).waitFor();
      }
      report.F17 = { waiting: "notice with go-to-confirmation", cancelled: "notice, dismiss keeps the round",
        failed: "run again as a new round", reasons: ["named per code", "unknown keeps the code"] };

      await jump(setup.main);
      let unblock;
      const wait = new Promise(resolve => { unblock = resolve; });
      await page.route("**/api/personal-files", async route => { await wait; await route.continue(); }, { times: 1 });
      await button("Data space").click();
      await page.getByText("Loading files", { exact: true }).waitFor();
      assert.equal(await page.getByText("No files yet", { exact: true }).count(), 0);
      unblock();
      await button("rows.csv").click();
      // The dropdown panel is drawn inside the shell of the native select, and the shell is a label. A click anywhere in
      // the panel must be cancelled there: otherwise the browser clicks the labelled select as well, and that opens
      // the native picker over the value just chosen. The click that reaches the select is what can be counted here.
      const rows = page.getByLabel("Preview rows");
      await rows.scrollIntoViewIfNeeded();
      await page.evaluate(() => {
        window.__selectClicks = 0;
        document.addEventListener("click", (event) => { if (event.target instanceof HTMLSelectElement) window.__selectClicks++; }, true);
      });
      const selectClicks = () => page.evaluate(() => window.__selectClicks);
      const panel = page.locator(".sk-select__pop");
      await rows.click();
      await panel.waitFor();
      const opened = await selectClicks();
      assert.equal(opened, 1, "one click opens the panel");
      assert.equal(await page.locator(".sk-select.is-open").count(), 1);
      // The margin the panel keeps around its options belongs to the same shell.
      const pad = await panel.boundingBox();
      await page.mouse.click(pad.x + 2, pad.y + pad.height / 2);
      assert.equal(await panel.count(), 1, "a click beside the options keeps the panel open");
      await panel.getByRole("option", { name: "1", exact: true }).click();
      await page.getByText("Showing 1 of 3 rows", { exact: true }).waitFor();
      assert.equal(await panel.count(), 0, "the panel closes on a pick");
      assert.equal(await selectClicks(), opened, "picking with the pointer must not click the native select");
      assert.equal(await rows.evaluate(node => document.activeElement === node), true, "focus returns to the select");
      // From the keyboard: Enter opens the panel, the arrows move, Enter picks.
      for (const [keys, shown] of [[["Enter", "ArrowDown", "Enter"], 2], [["Enter", "ArrowUp", "Enter"], 1]]) {
        for (const key of keys) await page.keyboard.press(key);
        await page.getByText(`Showing ${shown} of 3 rows`, { exact: true }).waitFor();
        assert.equal(await panel.count(), 0, "the panel closes on a keyboard pick");
      }
      assert.equal(await selectClicks(), opened, "picking from the keyboard must not click the native select");
      assert.deepEqual(await page.locator(".sz-asset-list tbody td").allTextContents(), ["1"]);
      report.F20 = { open: "pointer", pick: ["pointer", "keyboard", "beside the options"], nativeSelectClicks: "none after opening",
        focus: "back on the select" };
      await button("Conversations").click();
      await page.route("**/api/personal-files", route => route.abort(), { times: 1 });
      await button("Data space").click();
      await page.getByText(/Could not load files/).waitFor();
      await button("Retry").click();
      await button("rows.csv").waitFor();
      report.F12 = { delayedList: "loading", failedList: "retryable", preview: [1, 3] };
      await button("Conversations").click();

      await button("Add attachment or source", page.locator(".sk-composer")).click();
      await page.getByRole("menuitem", { name: "Upload file", exact: true }).click();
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

      await page.locator(".sk-head").getByRole("button", { name: /^\d+ sources?$/ }).click();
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
    await mixed.locator("iframe").nth(1).waitFor();
    const previewTable = mixed.locator("[data-result]").nth(1);
    await previewTable.locator("tbody tr").nth(9).waitFor();
    assert.equal(await previewTable.locator("tbody tr").count(), 10);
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
    await button("Show all 72 rows", table).click();
    await button("Next", table).click();
    await table.getByRole("cell", { name: "D051", exact: true }).waitFor();
    assert.equal(await copy(mixed), mixedPlain);
    assert.deepEqual((await clipboardHtml()).rows, rich.rows);
    await button("Hide data", table).click();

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
    const original = joined.locator("[data-answer-block] > p:not(.sk-source-line)");
    const originalBlocks = await original.allTextContents();
    assert.deepEqual(originalBlocks, ["连接表 p1", "独立右表 p3"]);
    await language("Display language", "zh", "Settings", "关闭");
    assert.deepEqual(await original.allTextContents(), originalBlocks);
    await language("界面语言", "en", "设置", "Close");
    await openUsage(joined);
    await joined.getByText(/4 actual dispatches/).waitFor();
    await closeUsage();
    await page.route("**/events?*", route => route.fulfill({ json: [] }));
    const other = await context.newPage();
    const token = await page.evaluate(() => sessionStorage.getItem("kratos.access"));
    await other.addInitScript(value => sessionStorage.setItem("kratos.access", value), token);
    await other.goto(base.origin);
    await page.route("**/results/*?after=0&limit=50", async route => {
      const saved = await route.fetch();
      const revoked = await post(other, `/api/sessions/${setup.tables}/sources/${setup.joined_origin}/revoke`, {});
      assert.equal(revoked.status, 200);
      await (retained ? joined.locator(".sk-source-line").getByText(/source unavailable/).first() :
        joined.getByText("Some content is unavailable", { exact: true })).waitFor();
      await route.fulfill({ response: saved });
    }, { times: 1 });
    await page.bringToFront();
    const previousClip = await page.evaluate(() => navigator.clipboard.readText());
    await button("Copy answer", joined).click();
    await joined.getByText(/The visible answer changed|Could not copy the answer/).waitFor();
    assert.equal(await page.evaluate(() => navigator.clipboard.readText()), previousClip);
    await other.close();
    await page.bringToFront();
    await (retained ? joined.locator(".sk-source-line").getByText(/source unavailable/).first() :
        joined.getByText("Some content is unavailable", { exact: true })).waitFor();
    const remaining = joined.locator("[data-result]");
    if (retained) {
      await page.reload();
      await remaining.nth(1).waitFor();
      const kept = await copy(joined);
      assert(kept.includes("连接表") && kept.includes("独立右表") && !kept.includes("A group"));
      const external = await context.newPage();
      await external.addInitScript(value => sessionStorage.setItem("kratos.access", value), token);
      await external.goto(base.origin);
      const revoke = await post(external, `/api/sessions/${setup.tables}/sources/${setup.joined_independent}/revoke`, {});
      assert.equal(revoke.status, 200);
      await external.close();
      await page.bringToFront();
      await joined.locator(".sk-source-line span").filter({ hasText: "source unavailable" }).nth(1).waitFor();
      assert.equal(await remaining.count(), 2);
      assert.equal(await copy(joined), kept);
      assert.deepEqual(workCounts(), beforeCopy);
      report.retention = { protectedClipboard: true, afterWithdrawal: 2, newWork: 0 };
    } else {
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
      await openUsage(joined);
      await joined.getByText("Full request usage is unavailable", { exact: true }).waitFor();
      await closeUsage();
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

    }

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
      assert.equal(await csv.getAttribute("data-tip"), missingCsvEn);
      assert(await csv.isDisabled());

      await language("Display language", "zh", "Settings", "关闭");
      await file.getByText(`${label} · ${missingCsvZh}`, { exact: true }).waitFor();
      assert.equal(await csv.getAttribute("data-tip"), missingCsvZh);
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
