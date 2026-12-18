const fs = require("node:fs");
const assert = require("node:assert/strict");
const vm = require("node:vm");
let visible, timer, calls = 0, release;
const document = {hidden:false, addEventListener(name, fn){ visible = fn; }};
const context = {document, clearTimeout(){ timer = null; }, setTimeout(fn){ timer = fn; }};
vm.runInNewContext(fs.readFileSync("web/polling.js", "utf8"), context);
(async () => {
  const refresh = context.makeRefresh(async () => {
    calls++;
    if (calls === 1) await new Promise(resolve => { release = resolve; });
  }, () => 100);
  const first = refresh();
  await Promise.resolve();
  refresh();
  refresh();
  assert.equal(calls, 1);
  release();
  await first;
  assert.equal(calls, 2);
  assert.equal(typeof timer, "function");
  document.hidden = true;
  visible();
  assert.equal(timer, null);
  document.hidden = false;
  await visible();
  assert.equal(calls, 3);
  console.log("Polling overlap, coalescing and visibility checks passed");
})().catch(err => { console.error(err); process.exitCode = 1; });
