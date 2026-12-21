// Run from the repository root: node tests/web/sqlite_integers.cjs <playwright module path>
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const fs = require("node:fs");
const path = require("node:path");
const { createInterface } = require("node:readline");
const { chromium } = require(process.argv[2] || "playwright");

const seed = String.raw`
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path("tests").resolve()))
from conftest import app as fixture, final, handoff, tool, verdict
from data_kratos.app import create_app
from data_kratos.clients.web import Web
from data_kratos.runtime.api import open_session, submit_request, upload_source

root = Path(sys.argv[1])
database = root / "lookup.db"
if len(sys.argv) == 2:
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute("CREATE TABLE orders(id INTEGER PRIMARY KEY, label TEXT)")
        conn.executemany("INSERT INTO orders VALUES (?,?)", [
            (9007199254740992, "even"), (9007199254740993, "odd"), (-9007199254740993, "negative"),
        ])
    app = fixture.__wrapped__(root / "data", root / "config")
    session = open_session(app)
    rows = "id,label\n" + "".join(f"{i},small\n" for i in range(50)) + "9007199254740993,odd\n"
    source = upload_source(app, session, "paged.csv", rows.encode())
    app.transport.steps[:] = [
        lambda _: tool("table", "run_analysis", mode="python",
                       inputs=[{"name": "t", "ref": source["ref"]}], code="emit_table('paged', data('t'))"),
        lambda _: final(handoff("分页结果。[[p1]]", {"kind": "table", "ref": "p1", "block": "b1"})),
        lambda _: verdict("b1"),
    ]
    assert submit_request(app, session, "分页核对")["state"] == "committed"
else:
    app = create_app(root / "data", root / "config")
    session = sys.argv[2]
server, _ = Web(app).listen()
print(json.dumps({"entry": server.entry_url(), "session": session, "database": str(database)}), flush=True)
server.serve_forever()
`;

async function main() {
  fs.mkdirSync(".runtime", { recursive: true });
  const root = fs.mkdtempSync(path.resolve(".runtime/v03-int-"));
  const browser = await chromium.launch({ channel: "msedge", headless: true });
  let host;
  async function start(session) {
    const args = ["-c", seed, root, ...(session ? [session] : [])];
    host = spawn(path.resolve(".venv/Scripts/python.exe"), args, {
      windowsHide: true, env: { ...process.env, PYTHONUTF8: "1" },
    });
    host.stderr.pipe(process.stderr);
    const output = createInterface({ input: host.stdout });
    return JSON.parse(await Promise.race([
      once(output, "line").then(([line]) => line),
      once(host, "exit").then(() => { throw new Error("Test host exited before startup"); }),
    ]));
  }
  async function stop() {
    const exited = once(host, "exit");
    host.kill();
    await exited;
  }
  try {
    const boot = await start();
    const context = await browser.newContext({ locale: "en-US", permissions: ["clipboard-read", "clipboard-write"] });
    const page = await context.newPage();
    page.setDefaultTimeout(15000);
    async function open(server) {
      const entry = new URL(server.entry);
      entry.searchParams.set("session_id", server.session);
      await page.goto(entry.href);
    }
    await open(boot);
    const composer = page.locator(".sk-composer");
    const dialog = page.locator("#source-details");
    const version = dialog.getByLabel("Source version");
    // Only the preview table: the dialog also holds the column types, folded up under the preview.
    const previewIs = cells => page.waitForFunction(expected => {
      const actual = [...document.querySelectorAll("#source-details .sz-source-preview tbody td")].map(cell => cell.textContent);
      return actual.length === expected.length && actual.every((cell, index) => cell === expected[index]);
    }, cells);
    await composer.getByRole("button", { name: "Add attachment or source" }).click();
    await page.getByRole("menuitem", { name: "Upload file", exact: true }).click();
    await page.locator("#upload").setInputFiles(boot.database);
    await page.getByRole("button", { name: "Import and allow queries in this session" }).click();

    async function query(name, sql, parameters, cells) {
      if (name !== "positive") await version.selectOption("source:lookup:v1");
      await dialog.getByLabel("Snapshot name").fill(name);
      await dialog.getByLabel("Read-only SQL").fill(sql);
      await dialog.getByLabel(/Bound parameters/).fill(parameters);
      const pending = page.waitForResponse(r => r.request().method() === "POST" && r.url().endsWith("/query"));
      await dialog.getByRole("button", { name: "Run and save" }).click();
      const response = await pending;
      assert.equal(response.status(), 200, await response.text());
      assert(response.request().postData().includes(`"parameters":${parameters}`));
      await previewIs(cells);
    }

    await query("positive", "SELECT id,label FROM orders WHERE id = ?", "[9007199254740993]",
      ["9007199254740993", "odd"]);
    const cell = dialog.getByRole("cell", { name: "9007199254740993", exact: true });
    await cell.evaluate(node => {
      const range = document.createRange();
      range.selectNodeContents(node);
      getSelection().removeAllRanges();
      getSelection().addRange(range);
    });
    await page.keyboard.press("Control+C");
    // The system clipboard takes the text shortly after the key press returns, so read it until the copy has landed.
    await page.waitForFunction(async () => (await navigator.clipboard.readText()) === "9007199254740993", null, { polling: 100 });
    await query("negative", "SELECT id,label FROM orders WHERE id = :id", '{"id":-9007199254740993}',
      ["-9007199254740993", "negative"]);
    await query("typed", "SELECT typeof(?) AS integer_type, typeof(?) AS text_type, ? AS text_value",
      '[7,"9007199254740993","embedded \\"9007199254740993\\""]',
      ["integer", "text", 'embedded "9007199254740993"']);

    await stop();
    await open(await start(boot.session));
    await composer.getByRole("button", { name: "positive v1" }).click();
    await previewIs(["9007199254740993", "odd"]);
    const preview = page.waitForResponse(r => r.request().method() === "GET" &&
      new URL(r.url()).searchParams.get("limit") === "1");
    await dialog.getByLabel("Preview rows").selectOption("1");
    assert.equal((await preview).status(), 200);
    await previewIs(["9007199254740993", "odd"]);
    await dialog.getByRole("button", { name: "Close" }).click();
    await page.getByRole("button", { name: /^Show all \d+ rows$/ }).click();
    await page.getByRole("button", { name: "Next" }).click();
    const finalCell = page.getByRole("cell", { name: "9007199254740993", exact: true });
    await finalCell.waitFor();
    assert.deepEqual(await finalCell.locator("..").getByRole("cell").allTextContents(), ["9007199254740993", "odd"]);
    console.log(`Edge ${browser.version()}: signed integers, typed binding, clipboard, cold preview and formal pagination passed`);
  } finally {
    if (host && host.exitCode === null && host.signalCode === null) await stop();
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
