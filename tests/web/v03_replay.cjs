// Replay the archived questions on the current UI, with isolated data and no live provider.
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const fs = require("node:fs");
const path = require("node:path");
const { createInterface } = require("node:readline");
const { chromium } = require(process.argv[2] || "playwright");
const retained = process.argv.includes("--retained");
const samples = require("../../docs/design/evidence/v0.2-preflight/samples/expected.json");

async function start(root, mode, port = 0) {
  const child = spawn(".venv/Scripts/python.exe", ["tests/web/v03_replay_host.py", root, mode, String(port)],
    { windowsHide: true, env: { ...process.env, PYTHONUTF8: "1" }, stdio: ["ignore", "pipe", "inherit"] });
  const done = once(child, "exit");
  const stop = async () => { child.kill(); await done; };
  try {
    const lines = createInterface({ input: child.stdout });
    const line = await Promise.race([once(lines, "line", { signal: AbortSignal.timeout(60000) }),
      done.then(([code]) => { throw Error("Replay host exited " + code); })]);
    return { ...JSON.parse(line[0]), stop };
  } catch (err) {
    await stop();
    throw err;
  }
}

async function api(page, route, post) {
  return page.evaluate(async ({ route, post }) => {
    const response = await fetch(route, {
      method: post ? "POST" : "GET",
      headers: { "Content-Type": "application/json", "X-Kratos-Access": sessionStorage.getItem("kratos.access") },
      body: JSON.stringify(post),
    });
    return { status: response.status, body: response.ok ? await response.json() : null };
  }, { route, post });
}

async function visit(page, entry, sid) {
  const target = new URL(entry);
  target.searchParams.set("session_id", sid);
  await page.goto(target.href);
  await page.locator("#question").waitFor();
}

async function replay(browser, mode, root) {
  let host = await start(root, mode);
  const { entry, sessions, questions, card, es } = host;
  const page = await browser.newPage({ locale: "en-US" });
  page.setDefaultTimeout(12000);
  const origin = new URL(entry).origin;
  const article = id => page.locator('[data-answer="' + id + '"]');
  const base = sid => "/api/sessions/" + sid;
  const file = (sid, ref, fmt) => base(sid) + "/results/" + ref + "/files/" + fmt;
  const count = () => fs.readFileSync(path.join(root, "dispatches.jsonl"), "utf8").trim().split("\n").length;
  let first = true;

  async function ask(sid, name) {
    console.log(mode, name);
    await visit(page, first ? entry : origin, sid);
    first = false;
    await page.locator("#question").fill(questions[name]);
    const sent = page.waitForResponse(r => r.request().method() === "POST" && new URL(r.url()).pathname === base(sid) + "/requests");
    await page.locator("#send").click();
    const response = await sent;
    assert.equal(response.status(), 200);
    const posted = response.request().postDataJSON();
    assert.equal(posted.question, questions[name]);
    return posted.request_id;
  }

  async function answer(sid, id) {
    const route = "/api/requests/" + id;
    let state;
    for (let i = 0; i < 120; ++i) {
      state = (await api(page, route)).body;
      if (!["queued", "running", "drafted", "committing"].includes(state.state)) break;
      await new Promise(resolve => setTimeout(resolve, 150));
    }
    assert.equal(state.state, "committed", JSON.stringify([state.state, state.stop_reason]));
    const saved = (await api(page, base(sid) + "/answers/" + state.answer_id)).body;
    const visible = article(saved.answer_id);
    await visible.waitFor();
    return { saved, visible, text: await visible.innerText(), state };
  }

  async function download(element, format) {
    const pending = page.waitForEvent("download");
    await element.getByRole("button", { name: format, exact: true }).click();
    return fs.readFileSync(await (await pending).path(), "utf8");
  }

  try {
    if (mode === "history") {
      for (const name of ["tail", "same", "method"]) {
        const sid = sessions[name];
        const { text, saved } = await answer(sid, await ask(sid, name));
        assert(saved.products.includes(host.refs[name + "_result"] || host.refs.tail_table));
        if (name === "tail") for (const [day, value] of samples.tail) assert(text.includes(day + " 为 " + value + " 元"));
        if (name === "same") {
          assert.match(text, /线上 A.*30 元/s);
          assert.doesNotMatch(text, /门店 B/);
          assert(!saved.products.includes(host.refs.other_result));
        }
        if (name === "method") assert.match(text, /0 计入.*有效 5.*缺失 1.*P50 为 20 元/s);
      }
    }

    for (const name of ["explicit", "both", "coupon"]) {
      const sid = sessions[name];
      const request = await ask(sid, name === "explicit" ? name : "confirm");
      const panel = page.getByRole("region", { name: "Confirmation card" });
      let repeat;
      if (name !== "explicit") {
        await panel.getByText(card.question, { exact: true }).waitFor();
        for (const option of card.options) await panel.getByText(option.label, { exact: true }).waitFor();
        await page.reload();
        const free = mode === "languages" && name === "coupon";
        if (free) await panel.locator("textarea").fill(host.free);
        else await panel.getByText(card.options.find(o => o.id === name).label, { exact: true }).click();
        const sent = page.waitForResponse(r => r.request().method() === "POST" && r.url().endsWith("/answer"));
        await panel.getByRole("button", { name: "Submit confirmation" }).click();
        repeat = (await sent).request();
        assert.deepEqual(repeat.postDataJSON().answers, [{ id: "cost", ...(free ? { text: host.free } : { option_id: name }) }]);
      }
      const { saved, state, text } = await answer(sid, request);
      const expected = name === "coupon" ? 100 : 85;
      assert.equal(saved.product_views[0].meta.value, expected);
      assert(text.includes(String(expected)));
      assert.equal(state.executions, 1);
      if (repeat) {
        const before = count();
        const retried = await api(page, new URL(repeat.url()).pathname, repeat.postDataJSON());
        assert.equal(retried.status, 200);
        assert.equal(retried.body.attempt_id, state.attempt_id);
        await page.reload();
        await article(saved.answer_id).waitFor();
        assert.equal(count(), before);
      } else assert(!state.card_id);
      await panel.waitFor({ state: "hidden" });
    }

    if (mode === "history") {
      const sid = sessions.revoke;
      const original = await answer(sid, await ask(sid, "revoke"));
      const [a, b] = original.saved.products;
      assert.equal((await api(page, base(sid) + "/sources/source:a:v1/revoke", {})).status, 200);
      await page.reload();
      await article(original.saved.answer_id).waitFor();
      const originalText = (await article(original.saved.answer_id).innerText()).replaceAll(",", "");
      if (retained) {
        assert.match(originalText, /source unavailable/);
        assert.match(originalText, /987654321/);
        assert.match(originalText, /123456789/);
      } else assert.doesNotMatch(originalText, /987654321|123456789/);
      const latest = await answer(sid, await ask(sid, "follow"));
      assert.match(latest.text, /5 笔.*5—25 元/s);
      assert.deepEqual(latest.saved.products, [b]);
      assert.deepEqual((await api(page, base(sid) + "/answers/" + original.saved.answer_id)).body.products, retained ? [a, b] : [b]);
      for (const [ref, status] of [[a, retained ? 200 : 403], [b, 200]]) {
        const res = await page.evaluate(async route => (await fetch(route,
          { headers: { "X-Kratos-Access": sessionStorage.getItem("kratos.access") } })).status, file(sid, ref, "csv") + "?answer_id=" + original.saved.answer_id);
        assert.equal(res, status);
      }
      return;
    }

    const sid = sessions.orders;
    const expected = ["order_date,order_count", ...samples.daily.map(row => row.join(","))];
    let savedSpanish;
    for (const name of ["chart", "spanish", "withdraw", "missing"]) {
      const { saved, visible, text } = await answer(sid, await ask(sid, name));
      const [title, caption] = name === "chart" || name === "missing" ? host.ja : host.es;
      assert.equal(saved.delivery, name === "missing" ? "partial" : "full");
      const rows = await download(visible, "CSV");
      assert.deepEqual(rows.replace(/^\uFEFF/, "").trim().split(/\r?\n/), expected);
      if (name === "withdraw" || name === "missing") {
        assert.deepEqual(saved.product_views.map(item => item.kind), ["table"]);
        assert.equal(await visible.getByRole("button", { name: "HTML" }).count(), 0);
        continue;
      }
      assert(text.includes(title) && text.includes(caption), text);
      const plot = visible.frameLocator("iframe").locator(".js-plotly-plot");
      await plot.waitFor();
      const points = await plot.evaluate(el => [el.data[0].x, el.data[0].y]);
      assert.deepEqual(points, [samples.daily.map(row => row[0]), [2, 1, 2, 1]]);
      const html = await download(visible, "HTML");
      assert(html.includes(title) && html.includes(caption));
      if (name === "spanish") savedSpanish = saved;
    }

    console.log("interrupted upload and restart");
    const sources = base(sid) + "/sources";
    const prior = await api(page, sources);
    assert.equal(prior.status, 200);
    const before = count();
    await page.getByRole("button", { name: "Add attachment or source" }).click();
    await page.getByRole("menuitem", { name: "Upload file" }).click();
    const dialog = page.locator("#upload-dialog");
    await dialog.locator("#upload").setInputFiles({ name: "interrupted.csv", mimeType: "text/csv", buffer: Buffer.from("id\n1\n") });
    await page.route("**" + sources + "?*", route => route.abort("failed"), { times: 1 });
    const failed = page.waitForEvent("requestfailed", req => req.method() === "POST" && new URL(req.url()).pathname === sources);
    await dialog.locator('button[type="submit"]').click();
    await failed;
    await dialog.getByRole("alert").waitFor();
    assert.deepEqual(await api(page, sources), prior);

    const port = new URL(entry).port;
    await host.stop();
    host = await start(root, mode, port);
    assert.equal((await api(page, sources)).status, 403);
    const pathToAnswer = base(sid) + "/answers/" + savedSpanish.answer_id;
    const readback = () => page.waitForResponse(r => new URL(r.url()).pathname === pathToAnswer && r.status() === 200);
    const [reopened] = await Promise.all([readback(), visit(page, host.entry, sid)]);
    assert.deepEqual(await reopened.json(), savedSpanish);
    const view = article(savedSpanish.answer_id);
    await view.locator("[data-result]").nth(1).waitFor();
    assert.deepEqual(await api(page, sources), prior);
    assert.equal((await api(page, sources + "/source:orders:v1/revoke", {})).status, 200);
    const redacted = (await api(page, pathToAnswer)).body;
    if (retained) {
      assert.deepEqual(redacted.products, savedSpanish.products);
      assert.equal(redacted.delivery, "full");
      await view.locator(".sk-source-line").getByText(/source unavailable/).first().waitFor();
      const [refreshed] = await Promise.all([readback(), page.reload()]);
      assert.deepEqual((await refreshed.json()).products, savedSpanish.products);
      await view.locator("[data-result]").nth(1).waitFor();
      assert.equal(await download(view, "CSV").then(s => s.trim().split(/\r?\n/).length), expected.length);
      assert((await download(view, "HTML")).includes(es[0]));
      assert.equal(count(), before);
      return;
    }
    assert.deepEqual(redacted.products, []);
    assert.equal(redacted.delivery, "none");
    // Observe withdrawal on the live page before checking a fresh page load separately.
    await view.locator("[data-result]").first().waitFor({ state: "detached" });
    await view.waitFor();
    assert.equal(await view.locator("[data-result]").count(), 0);
    const [refreshed] = await Promise.all([readback(), page.reload()]);
    assert.deepEqual((await refreshed.json()).products, []);
    await view.waitFor();
    assert.equal(await view.locator("[data-result]").count(), 0);
    for (const product of savedSpanish.product_views) {
      const fmt = product.kind === "chart" ? "html" : "csv";
      assert.equal((await api(page, file(sid, product.ref, fmt))).status, 403);
    }
    assert.equal(count(), before);
  } catch (err) {
    console.error("View", (await page.locator("body").innerText()).slice(-360));
    console.error("Visible turns", await page.locator("[data-request]").count(),
      "Answer IDs", await page.locator("[data-answer]").evaluateAll(nodes => nodes.map(el => el.dataset.answer)));
    throw err;
  } finally {
    await page.close();
    await host.stop();
  }
}

async function main() {
  const browser = await chromium.launch({ channel: "msedge", headless: true });
  try {
    console.log("Edge", browser.version());
    for (const mode of ["history", "languages"]) {
      if (process.argv[3] && process.argv[3] !== "--retained" && process.argv[3] !== mode) continue;
      const root = fs.mkdtempSync(path.join(require("node:os").tmpdir(), "v03-" + mode + "-"));
      await replay(browser, mode, root);
      console.log(mode, "passed");
    }
  } finally {
    await browser.close();
  }
}

main().catch(err => { console.error(err); process.exitCode = 1; });
