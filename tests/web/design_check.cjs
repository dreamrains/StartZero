// Run from the checkout with Node. UI journeys also run checkPage on the live DOM.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

function checkSource() {
  const app = path.resolve(__dirname, "../../web/app");
  const errors = [];
  for (const name of fs.readdirSync(app).filter(file => /\.(tsx?|css)$/.test(file))) {
    const source = fs.readFileSync(path.join(app, name), "utf8");
    const tests = [
      /<(?:details|summary)\b/g, /<select\b(?![^>]*sk-select__native)/g,
      /<(?:button|input|a|span|div|p)\b[^>]*\stitle=/g,
      /style=\{\{[^}]*\b(?:fontSize|fontWeight|color|border|borderRadius|backgroundColor):/g,
      /font-size:\s*\d+px/g, /(?:color|background|border[^:]*):\s*#[\da-f]{3,8}\b/gi
    ];
    for (const test of tests) for (const match of source.matchAll(test)) {
      errors.push(name + ":" + source.slice(0, match.index).split("\n").length + " " + match[0]);
    }
  }
  assert.deepEqual(errors, []);
}

async function checkPage(page) {
  const failures = await page.evaluate(() => {
    const issues = [];
    for (const el of document.querySelectorAll(".sk-scope *")) {
      if (!el.getClientRects().length || el.closest(".katex")) continue;
      const style = getComputedStyle(el);
      if (el.matches("details,summary,[title]:not(iframe)") ||
          (el.matches("select") && style.opacity !== "0") ||
          (el.matches("li") && style.listStyleType !== "none") ||
          (el.matches(":focus") && style.outlineStyle === "auto")) issues.push(el.tagName + "." + el.className);
    }
    return issues;
  });
  assert.deepEqual(failures, []);
}
module.exports = { checkSource, checkPage };
if (require.main === module) checkSource();
