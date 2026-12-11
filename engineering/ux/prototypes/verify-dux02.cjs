const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const crypto = require("node:crypto");
const { createRequire } = require("node:module");
const repo = path.resolve(__dirname, "../../..");
const req = createRequire(path.join(repo, "apps/mobile/package.json"));
const { JSDOM, VirtualConsole } = req("jsdom");
const tokens = JSON.parse(fs.readFileSync(path.join(repo, "engineering/ux/dux-02-tokens.json"), "utf8"));
const html = fs.readFileSync(path.join(__dirname, "dux-02-components.fragment.html"), "utf8");
const digest = value => crypto.createHash("sha256").update(value).digest("hex");

assert.equal(digest(fs.readFileSync(path.join(repo, tokens.source))), tokens.source_sha256);
assert.equal(digest(fs.readFileSync(path.join(__dirname, "dux-01-review.fragment.html"))), "223390efae4bffefaaa4c4bd76ca629a6030135233f339f7e8ab3ee7ce4d15df");
assert.equal(digest(fs.readFileSync(path.join(__dirname, "dux-01-journeys.js"))), "33d88b4d09f65a192e4333afe859e86e5176e409f4b2d198ddb930c1ee55cf3d");
assert.equal(/@import|fonts\.googleapis|fetch\(|XMLHttpRequest|WebSocket/.test(html), false);
assert.equal(/outline\s*:\s*(none|0)/.test(html), false);

function luminance(hex) {
  const c = [1,3,5].map(i => parseInt(hex.slice(i,i+2),16)/255)
    .map(x => x <= .04045 ? x/12.92 : ((x+.055)/1.055)**2.4);
  return c[0]*.2126+c[1]*.7152+c[2]*.0722;
}
for (const check of tokens.resolved_contrast_audit) {
  for (const theme of ["light","dark"]) {
    const values = [tokens.colors[check.foreground][theme],tokens.colors[check.background][theme]]
      .map(luminance).sort((a,b) => a-b);
    const actual = (values[1]+.05)/(values[0]+.05);
    assert.ok(actual >= check.target, `${check.name}: ${theme} contrast`);
    assert.ok(Math.abs(actual-check[theme].ratio)<.001);
  }
}
assert.match(html, /\.status\.conflict[^}]*color:var\(--ink\)/);
assert.match(html, /\.status\.conflict \.status-icon[^}]*color:var\(--orange\)/);
assert.match(html, /\.product input \{[^}]*border:1px solid var\(--quiet\)/);
assert.match(html, /\.product \.day \{[^}]*border:1px solid var\(--quiet\)/);
assert.match(html, /button\[aria-busy=true\] \{ opacity:1;/);
assert.match(html, /font-family:system-ui/);

const errors = [];
const vc = new VirtualConsole();
vc.on("jsdomError", e => { if (!e.message.includes("stylesheet")) errors.push(e.message); });
const dom = new JSDOM(html, { runScripts:"outside-only", virtualConsole:vc });
const w = dom.window;
const saved = [];
w.openai = { widgetState:null, setWidgetState:async value => saved.push(value) };
const timers = new Map(); let nextTimer=0;
w.setTimeout = fn => { timers.set(++nextTimer,fn); return nextTimer; };
w.clearTimeout = id => timers.delete(id);
w.eval(html.match(/<script>([\s\S]*?)<\/script>/)[1]);
const q = selector => w.document.querySelector(selector);
const mode = q('[data-control="state"]');
const layout = q('[data-control="layout"]');
const name = q('[data-field="name"]');
const save = q('[data-action="save"]');
const choose = (control,value) => { control.value=value; control.dispatchEvent(new w.Event("change",{bubbles:true})); };
assert.equal(mode.value,"ready");
assert.equal(saved.length,0,"do not persist on load");
assert.deepEqual([...w.document.querySelectorAll('[data-view="content"] section > .label')].map(e=>e.textContent),[
  "Actions","Input and navigation row","Day selection","Inline status","Global navigation",
]);
for (const value of ["360-1","407-1","360-2","407-2"]) {
  choose(layout,value);
  const [width,scale] = value.split("-");
  assert.equal(q(".product").style.width,width+"px");
  assert.equal(q(".product").style.getPropertyValue("--scale"),scale);
}
choose(mode,"unavailable");
assert.equal(save.disabled,true); assert.equal(save.getAttribute("aria-busy"),"false");
assert.equal(q("#dux02-button-reason").hidden,false);
assert.equal(w.document.querySelectorAll('[data-day][aria-pressed="true"]').length,0);
save.click(); assert.equal(timers.size,0);
q('[data-day="2"]').click(); assert.equal(mode.value,"ready"); assert.equal(save.disabled,false);
assert.equal(q("#dux02-button-reason").hidden,true);
choose(mode,"invalid"); save.click(); assert.equal(mode.value,"invalid"); assert.equal(timers.size,0);
assert.equal(q("#dux02-field-error").getAttribute("role"),"alert");
name.focus(); assert.equal(w.document.activeElement,name);
name.value="Tokyo · Cà phê · 東京"; name.dispatchEvent(new w.Event("input",{bubbles:true}));
assert.equal(mode.value,"ready"); assert.equal(name.getAttribute("aria-invalid"),"false");
save.click(); assert.equal(mode.value,"busy"); assert.equal(save.disabled,true);
assert.equal(save.getAttribute("aria-busy"),"true"); assert.equal(q('[data-view="busy-mark"]').hidden,false);
assert.equal(q('[data-view="save-label"]').textContent,"Saving…");
assert.equal(q('[data-day="1"]').disabled,true);
assert.equal(timers.size,1); save.click(); assert.equal(timers.size,1);
for (const [id,fn] of timers) { timers.delete(id); fn(); }
assert.equal(mode.value,"ready"); assert.equal(save.disabled,false); assert.equal(name.value,"Tokyo · Cà phê · 東京");
choose(mode,"offline"); assert.equal(q('[data-view="save-label"]').textContent,"Save on device");
save.click(); assert.match(q('[data-view="result"]').textContent,/no storage write/);
choose(mode,"conflict"); assert.equal(q('[data-view="status-icon"]').hidden,false);
assert.equal(q('[data-action="review"]').textContent,"Keep draft");
q('[data-action="review"]').click(); assert.equal(mode.value,"conflict");
assert.match(q('[data-view="result"]').textContent,/unresolved/);
save.click(); assert.match(q('[data-view="result"]').textContent,/Conflict review/);
choose(mode,"busy"); choose(mode,"locked");
assert.equal(q('[data-view="content"]').hidden,true); assert.equal(q('[data-view="locked"]').hidden,false);
q('[data-action="unlock"]').click(); assert.equal(mode.value,"ready");
q('[data-nav="Saved"]').click(); assert.equal(q('[data-nav="Saved"]').getAttribute("aria-current"),"page");
assert.equal(q('[data-nav="Trips"]').hasAttribute("aria-current"),false);
const priorSaves = saved.length;
w.dispatchEvent(new w.CustomEvent("openai:set_globals",{detail:{globals:{widgetState:{modelContent:{state:"offline",layout:"407-1"},privateContent:{name:"Restored draft",day:"1",nav:"Trips"}}}}}));
assert.equal(mode.value,"offline"); assert.equal(layout.value,"407-1"); assert.equal(name.value,"Restored draft");
assert.equal(saved.length,priorSaves,"do not persist on state events");
w.dispatchEvent(new w.CustomEvent("openai:set_globals",{detail:{globals:{widgetState:{modelContent:{state:"unavailable"}}}}}));
assert.equal(w.document.querySelectorAll('[data-day][aria-pressed="true"]').length,0);
assert.deepEqual(errors,[]);
w.close();
console.log("PASS: frozen DUX-01 hashes; 12 contrast pairs x 2 themes; 7 modes x state transitions; 4 layout settings; draft, duplicate-submit and saved-state semantics.");
console.log("Evidence layer: source/math/DOM only, not browser pixels or Android glyph layout.");
