// Run by tests/test_orderflow_tab.py: node footprint_harness.js <payloads.json> <component script.js>
// Minimal fake browser for the footprint component: runs the real script, records every Plotly.react call.
const fs = require("fs"), path = require("path");
const [PAYLOADS, SCRIPT] = process.argv.slice(2), P = JSON.parse(fs.readFileSync(PAYLOADS, "utf8"));
const els = {}, calls = [], fetched = [];
function el(id) {
  if (!els[id]) els[id] = { id, style: {}, dataset: {}, value: "", checked: false, textContent: "", _html: "",
    clientHeight: 700, clientWidth: 1200, classList: { toggle() {} }, addEventListener() {}, setAttribute() {},
    on(ev, f) { this["_" + ev] = f; }, getBoundingClientRect: () => ({ left: 0, top: 0 }),
    set innerHTML(v) { this._html = v; this._kids = null; }, get innerHTML() { return this._html; } };
  return els[id];
}
function kids(parentId, attr) {
  const p = el(parentId); if (p._kids) return p._kids;
  p._kids = [...p._html.matchAll(new RegExp(`data-${attr}="([^"]+)"`, "g"))].map(m => ({ dataset: { [attr]: m[1] },
    classList: { toggle() {} } }));
  return p._kids;
}
global.document = { getElementById: el, addEventListener() {}, fullscreenElement: null,
  querySelectorAll: sel => sel === ".fprng" ? kids("fpranges", "r") : sel === ".fpq" ? kids("fptfq", "tf") : [] };
global.window = { innerHeight: 900, addEventListener() {}, frameElement: null }; window.parent = window;
global.location = { search: "" };
const store = {}; global.localStorage = { getItem: k => store[k] || null, setItem: (k, v) => { store[k] = v; } };
global.requestAnimationFrame = f => setTimeout(f, 0);
global.fetch = async url => { fetched.push(url); const q = new URL(url, "http://x").searchParams;
  return { json: async () => P[`${q.get("tf")}|${q.get("row")}`] }; };
global.Plotly = { react: async (c, t, l) => { calls.push({ traces: t, layout: l }); c._fullLayout = {}; }, purge() {} };
global.setInterval = () => 0;
const src = fs.readFileSync(SCRIPT, "utf8");
const tick = () => new Promise(r => setTimeout(r, 30));
const last = () => calls[calls.length - 1];
const ok = (c, m) => { if (!c) { console.log("FAIL:", m); process.exitCode = 1; } else console.log("ok:", m); };
(async () => {
  eval(src);
  await tick(); await tick();
  let f = last(); ok(f, "drew a chart");
  const names = f.traces.map(t => t.name);
  ok(names.includes("footprint") && names.includes("VWAP") && names.includes("delta") && names.includes("CVD"), "footprint + VWAP + delta + CVD traces: " + names.join(","));
  ok(f.layout.xaxis.showspikes && f.layout.yaxis.showspikes && f.layout.xaxis.spikemode === "across", "crosshair spikes");
  ok(f.layout.uirevision === "fp-today", "uirevision kept");
  ok(/Market closed – last session/.test(el("fpbanner").textContent), "banner: " + el("fpbanner").textContent);
  ok(el("o_tf_v").textContent === "5 min" && el("o_win_v").textContent.length > 0, "tf readout + window readout: " + el("o_win_v").textContent);
  const hov = f.traces[0].customdata.flat().find(x => x);
  ok(/buy .* sell .*delta .*buy:sell/.test(hov.replace(/<br>/g, " ")), "rich hover: " + hov.replace(/<br>/g, " | "));
  // quick timeframe 1m
  kids("fptfq", "tf").find(b => b.dataset.tf === "1").onclick(); await tick(); await tick();
  ok(/tf=1&/.test(fetched[fetched.length - 1]) && el("o_tf_v").textContent === "1 min", "quick 1m fetches tf=1");
  // Full day + zoomed out -> rows merged
  kids("fpranges", "r").find(b => b.dataset.r === "Full day").onclick(); await tick();
  f = last(); const n1 = f.layout.xaxis.range;
  ok(n1[0] <= -0.4, "Full day shows from 09:15: x " + n1.map(v => v.toFixed(1)));
  ok(/rows merged to \d+ pt/.test(el("fpstatus").textContent) || f.traces[0].y.length < 200, "row auto-merge when zoomed out: " + el("fpstatus").textContent.slice(-45));
  // time window slider with Follow live OFF: 09:15-09:45 stays put
  el("fpfollow").checked = false; el("fpfollow").onchange({ target: { checked: false } }); await tick();
  el("o_w0").value = 0; el("o_w1").value = 6; el("o_w1").oninput.call(el("o_w1")); await tick();
  f = last(); ok(Math.abs(f.layout.xaxis.range[0] + 0.5) < 1e-6 && Math.abs(f.layout.xaxis.range[1] - 29.5) < 1e-6, "window 09:15-09:45 at 1m: x " + f.layout.xaxis.range);
  ok(/09:15 – 09:45/.test(el("o_win_v").textContent), "window readout " + el("o_win_v").textContent);
  // zoomed in at 5m: numbers shown, bold POC, outlines possible
  kids("fptfq", "tf").find(b => b.dataset.tf === "5").onclick(); await tick(); await tick();
  el("o_w0").value = 0; el("o_w1").value = 6; el("o_w1").oninput.call(el("o_w1")); await tick();
  f = last(); ok(Math.abs(f.layout.xaxis.range[0] + 0.5) < 1e-6 && Math.abs(f.layout.xaxis.range[1] - 5.5) < 1e-6, "window 09:15-09:45 at 5m: x " + f.layout.xaxis.range);
  const txt = f.traces[0].text.flat().filter(Boolean);
  ok(txt.length > 0 && txt.some(t => t.startsWith("<b>")), "cell numbers with bold POC cell e.g. " + txt.find(t => t.startsWith("<b>")));
  ok(f.layout.shapes.some(s => s.line && s.line.color === "#fde047"), "POC cells outlined");
  const stk = f.layout.shapes.filter(s => /0\.22\)$/.test(s.fillcolor || "")).length, out = f.layout.shapes.filter(s => s.line && (s.line.color === "#22c55e" || s.line.color === "#ef4444") && s.fillcolor === "rgba(0,0,0,0)").length;
  console.log("   stacked zones shaded:", stk, "· imbalance cells outlined:", out);
  // new data arrives (refresh): with follow off the window stays
  await fetchAgain(); f = last(); ok(Math.abs(f.layout.xaxis.range[1] - 5.5) < 1e-6, "refresh keeps the window (follow off)");
  // a short chart (zoomed out on price): rows merge so cells stay readable
  kids("fpranges", "r").find(b => b.dataset.r === "Full day").onclick(); await tick();
  el("fpchart").clientHeight = 90; el("fpautop").onclick(); await tick();
  ok(/rows merged to \d+ pt/.test(el("fpstatus").textContent), "rows auto-merged: " + el("fpstatus").textContent.split(" · ").slice(-1));
  el("fpchart").clientHeight = 700;
  // follow on again: Go live jumps to the latest bars
  el("fpgolive").onclick(); await tick(); f = last(); const nb = P["5|5"].bars.t.length;
  ok(f.layout.xaxis.range[1] >= nb - 0.5, "Go live / follow: right edge at the latest bar " + f.layout.xaxis.range[1].toFixed(1) + " vs " + nb);
  ok(store["fp-opts-v1-of"] && !store["fp-opts-v1"], "settings stored under the tab's own key");
  console.log("react calls:", calls.length);
  async function fetchAgain() { /* the timer is stubbed: trigger a fetch via a server option round trip */
    el("o_ratio").onchange({ target: { value: 3 } }); await tick(); await tick(); }
})();
