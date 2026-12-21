// node tests/web/v04_retention.cjs <playwright module>
const fs = require("node:fs");
const { once } = require("node:events");
const { spawn } = require("node:child_process");
const { createInterface } = require("node:readline");
const assert = require("node:assert/strict");
const { chromium } = require(process.argv[2] || "playwright");
const root = fs.mkdtempSync(".runtime/retention-");

const reports = process.argv.includes("--reports");
const saved = [];
async function check(browser, cold, originals) {
  const host = spawn(".venv/Scripts/python.exe", ["-B", "tests/web/v04_retention_host.py", root],
    { windowsHide: true, stdio: ["ignore", "pipe", "inherit"], env: { ...process.env, PYTHONUTF8: "1" } });
  const exited = once(host, "exit");
  const page = await browser.newPage({locale: "en-US", permissions: ["clipboard-read", "clipboard-write"]});
  page.setDefaultTimeout(15000);
  try {
    const [line] = await Promise.race([once(createInterface({input:host.stdout}), "line", {signal:AbortSignal.timeout(60000)}),
      exited.then(code => { throw Error("Host failed " + code); })]);
    const {entry,sid,child,source,summary,aid,refs} = JSON.parse(line);
    const target = new URL(entry);
    target.searchParams.set("session_id", cold ? child : sid);
    await page.goto(target.href);
    const prefix = "/api/sessions/" + (cold ? child : sid);
    const answer = id => page.locator('[data-answer="' + id + '"]');
    const detail = answer(aid);
    const button = (scope, name) => scope.getByRole("button", {name, exact:true});
    const api = (path, body) => page.evaluate(async ([path,body]) => {
      const res = await fetch(path,{method:body ? "POST":"GET", headers:{"X-Kratos-Access":sessionStorage.getItem("kratos.access"),
        "Content-Type":"application/json"}, body:JSON.stringify(body)});
      if (!res.ok) return res.status;
      const bytes = await res.arrayBuffer();
      const digest = Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256",bytes))).join(".");
      return {digest, length:bytes.byteLength, sample:new TextDecoder().decode(bytes).slice(-2500)};
    },[path,body]);
    await detail.waitFor();
    await answer(summary).getByText(/3\.2%/).first().waitFor();
    const files = refs.map((ref,i)=>prefix+"/results/"+encodeURIComponent(ref)+"/files/"+["csv","html"][i]+"?answer_id="+aid);
    const getFiles = async () => Promise.all(files.map(path => api(path)));
    const before = await getFiles();
    assert.match(before[0].sample,/ORD-0072/);
    assert.match(before[1].sample,/图中 1 表示已退款/);
    if (!cold) {
      if (reports) {
        for (const [id, title] of [[summary, "Refund summary"], [aid, "First 72"]]) {
          const more = button(answer(id), "More");
          await more.evaluate(el => el.scrollIntoView({behavior:"instant",block:"center"}));
          await page.evaluate(() => new Promise(ok => requestAnimationFrame(()=>requestAnimationFrame(ok))));
          await more.click();
          await page.getByText("Save as report…", {exact:true}).click();
          const dialog = page.locator("#save-report");
          await dialog.locator('[data-original="' + id + '"]').waitFor();
          const question = dialog.getByRole("checkbox");
          assert.equal(await question.isChecked(),false);
          // The real checkbox sits inside its label, so the label is what gets clicked.
          if (id === aid) await dialog.getByText("Include the original question", {exact:true}).click();
          assert.equal(await question.isChecked(), id === aid);
          await dialog.getByLabel("Title").fill(title);
          const [response] = await Promise.all([
            page.waitForResponse(r => r.url().endsWith("/api/reports") && r.request().method()==="POST", {timeout:20000}),
            button(dialog, "Save to my data").click(),
          ]);
          const receipt = await response.json();
          assert.equal(receipt.answer_id, id);
          saved.push(receipt.report_id);
          // A saved report closes the dialog and is confirmed by a toast that leads to the list.
          await dialog.waitFor({state:"detached"});
          await page.getByText("Saved to reports", {exact:true}).last().waitFor();
        }
      }
      const revoke = "/api/personal-files/"+source.file_id+"/versions/"+source.file_version_id+"/revoke";
      assert.ok((await api(revoke,{command_id:"withdraw"})).digest);
      assert.equal(await api(prefix+"/sources/"+encodeURIComponent(source.ref)+"?limit=1"),403);
      await page.reload();
      await detail.waitFor();
      assert.deepEqual(await getFiles(),before);
      return before;
    }
    assert.deepEqual(before, originals);
    const table = detail.locator("[data-result]").first();
    const open = button(table,"Show all 72 rows");
    if (await open.getAttribute("aria-expanded") !== "true") await open.click();
    await button(table,"Next").click();
    await table.getByText("ORD-0072",{exact:true}).waitFor();
    await detail.frameLocator("iframe").locator(".plotly-graph-div").first().waitFor();
    await button(detail,"Copy answer").click();
    await detail.getByText("Copied",{exact:true}).waitFor();
    assert.match(await page.evaluate(()=>navigator.clipboard.readText()),/ORD-0072/);
    await button(detail,"More").click();
    await page.getByText("Delete result",{exact:true}).click();
    await button(page.locator("#delete-result"),"Delete").click();
    await detail.waitFor({state:"detached"});
    await page.reload();
    await answer(summary).waitFor();
    assert.equal(await detail.count(),0);
    for (const path of [...files, prefix+"/answers/"+aid, prefix+"/results/"+encodeURIComponent(refs[0])]) {
      assert.ok([403,404].includes(await api(path)),path);
    }
    if (reports) {
      // Reports live in the data space, behind the 「Reports」 tab; a report is opened from its row and left
      // through the breadcrumb.
      const reportsTab = () => page.getByRole("button", {name:/^Reports/});
      const back = () => button(page.locator("header.sk-head"), "Reports").click();
      const open = title => page.locator("#reports").getByRole("cell", {name:title, exact:true}).click();
      await button(page,"Data space").click();
      await reportsTab().click();
      await page.locator("#reports tbody tr").first().waitFor();
      await open("Refund summary");
      const list = page.locator("#reports");
      const first = list.locator('[data-original="' + summary + '"]');
      await first.getByText(/3\.2%/).first().waitFor();
      assert.doesNotMatch(await first.innerText(), /只给退款率|72 笔/);
      await list.getByText("Source chat deleted",{exact:true}).waitFor();
      await first.getByText("Calculation and method",{exact:true}).click();
      await first.getByText("Verification basis",{exact:true}).click();
      assert.match(await first.innerText(),/aggregate.groups@1/);
      await back();
      await list.getByRole("searchbox").fill("first");
      await open("First 72");
      const second = list.locator('[data-original="' + aid + '"]');
      await second.getByText("前 72 笔的订单号和退款标记，附图",{exact:true}).waitFor();
      await button(second,"Show all 72 rows").click();
      await button(second,"Next").click();
      await second.getByText("ORD-0072",{exact:true}).waitFor();
      await second.frameLocator("iframe").locator(".plotly-graph-div").waitFor();
      const urls = ["/api/reports/"+saved[1], ...refs.map((ref,i)=>"/api/reports/"+saved[1]+
        ["/tables/","/charts/"][i]+encodeURIComponent(ref))];
      assert.equal((await api(urls[2])).digest,before[1].digest);
      // Renaming is its own dialog; the title is all it changes.
      // Return from the Plotly frame to the report header before targeting it.
      const renameButton = button(list,"Rename");
      await renameButton.evaluate(el => el.scrollIntoView({block:"center", behavior:"instant"}));
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      await renameButton.click();
      const rename = page.locator("#rename-report");
      await rename.getByLabel("Title").fill("First batch");
      await Promise.all([
        page.waitForResponse(r => r.url().endsWith("/rename")),
        button(rename,"Save").click(),
      ]);
      await rename.waitFor({state:"detached"});
      await page.getByText("Renamed", {exact:true}).waitFor();
      await back();
      await open("First batch");
      await button(list,"More").click();
      await page.getByText("Delete report", {exact:true}).click();
      const remove = page.locator("#delete-report");
      assert.equal(await remove.getByRole("button", {name:"Cancel"}).evaluate(el => el === document.activeElement), true);
      await button(remove,"Delete").click();
      await page.getByText("Report deleted", {exact:true}).waitFor();
      await list.getByText("No reports match this title",{exact:true}).waitFor();
      for (const path of urls) assert.equal(await api(path),404,path);
      assert.ok((await api("/api/reports/"+saved[0])).digest);
      console.log(JSON.stringify({saved}));
    }
    assert.equal(fs.existsSync(root+"/unexpected-source-read"),false);
    console.log(JSON.stringify({root,edge:browser.version(),aid,child,summary,bytes:before.map(r=>r.length)}));
  } catch (error) {
    console.error((await page.locator("body").innerText()).slice(-1050));
    throw error;
  } finally { await page.close(); host.kill(); await exited; }
}
(async()=>{
  const browser = await chromium.launch({channel:"msedge",headless:true});
  try { await check(browser,true,await check(browser,false)); } finally { await browser.close(); }
})().catch(error=>{ console.error(error); process.exitCode=1; });
