"""The "Volume Footprint" tab: a large, TradingView-style footprint of TODAY's Nifty futures order flow.

The tab embeds ONE HTML component (same HTML on every rerun, so Streamlit never re-creates it). Its JavaScript
fetches /footprint.json from the local chart server (livechart.py, port 8502) every few seconds and redraws in
place with Plotly.react: no flicker, full screen is never interrupted, and the user's zoom / pan is kept.
The same page is served standalone at http://127.0.0.1:8502/footprint (whole browser window / second monitor).

Data: footprint_chart.build (today's bars only). Controls live inside the component and are remembered in the
browser's localStorage.
"""
PORT = 8502

_HTML = r"""
<div id="fpwrap" style="position:relative;display:flex;flex-direction:column;background:#000;width:100%;height:__H__;font:13px 'Segoe UI',Inter,Arial,sans-serif;color:#e5e7eb;overflow:hidden">
  <div id="fpbar" style="display:flex;flex-wrap:wrap;gap:6px;align-items:center;padding:6px 8px;border-bottom:1px solid #1f1f1f">
   <span id="fpranges"></span>
   <label class="fpchk" title="Keep the view anchored to the latest bar"><input type="checkbox" id="fpfollow"> Follow live</label>
   <button id="fpgolive" class="fpb" title="Jump to the latest bar and follow it">&#x23ED; Go live</button>
   <button id="fpautop" class="fpb" title="Fit the price axis to the visible bars again">&#x2195; Auto price</button>
   <span id="fpstatus" style="color:#9ca3af;margin-left:6px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;flex:1"></span>
   __NEWWIN__
   <button id="fppanelbtn" class="fpb" title="Show / hide the controls below the chart">&#x2630; Controls</button>
   <button id="fpfs" class="fpb" title="Full screen (Esc to leave)">&#x26F6; Full screen</button>
  </div>
  <div id="fpbanner" style="display:none;padding:4px 10px;color:#f59e0b;border-bottom:1px solid #3a2a0a;background:#120d02"></div>
  <div id="fpdebug" style="padding:2px 10px;color:#6b7280;font-size:11.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;border-bottom:1px solid #141414"></div>
  <div style="position:relative;flex:1;min-height:0">
   <div id="fpchart" style="position:absolute;inset:0"></div>
   <div id="fpmsg" style="position:absolute;left:14px;top:12px;color:#9ca3af;font-size:15px">Loading footprint...</div>
  </div>
  <div id="fppanel" style="flex:none;border-top:1px solid #1f1f1f;padding:6px 10px;background:#070707;display:flex;flex-wrap:wrap;gap:6px 22px;align-items:flex-start">
   <div class="fpg"><div class="fph">Candles (minutes): <b id="o_tf_v"></b></div>
    <input type="range" id="o_tfi" min="0" max="5" step="1" style="width:170px">
    <div id="fptfq"></div></div>
   <div class="fpg"><div class="fph">Time window: <b id="o_win_v"></b></div>
    <div class="fpn">from <input type="range" id="o_w0" min="0" max="75" step="1" style="width:150px"></div>
    <div class="fpn">to&nbsp;&nbsp;&nbsp;&nbsp; <input type="range" id="o_w1" min="0" max="75" step="1" style="width:150px"></div></div>
   <div class="fpg"><div class="fph">Price row size</div><select id="o_row"></select>
    <div class="fpn">auto-merged when zoomed out</div></div>
   <div class="fpg"><div class="fph">Cell display</div><select id="o_cell">
    <option value="sxb">sell × buy</option><option value="delta">delta</option>
    <option value="vol">total volume</option><option value="buyp">buy % of volume</option></select>
    <div class="fph">Cell colour</div><select id="o_colour">
    <option value="delta">by delta (green / red)</option><option value="vol">by volume (heat)</option><option value="off">off</option></select></div>
   <div class="fpg"><div class="fph">Imbalance ratio</div><select id="o_ratio">
    <option value="2">2x</option><option value="3">3x</option><option value="4">4x</option></select>
    <div class="fph">Refresh every (s)</div><input type="number" id="o_every" min="1" max="60" step="1" class="fpin"></div>
   <div class="fpg"><div class="fph">Overlays</div>
    <label class="fpchk"><input type="checkbox" id="o_candle"> candle outline</label>
    <label class="fpchk"><input type="checkbox" id="o_bpoc"> bar POC</label>
    <label class="fpchk"><input type="checkbox" id="o_vwap"> session VWAP</label>
    <label class="fpchk"><input type="checkbox" id="o_va"> session POC / VAH / VAL</label></div>
   <div class="fpg"><div class="fph">&nbsp;</div>
    <label class="fpchk"><input type="checkbox" id="o_imb"> imbalances &#x25B2;&#x25BC; / outlined cells</label>
    <label class="fpchk"><input type="checkbox" id="o_stk"> stacked imbalance zones (3+)</label>
    <label class="fpchk"><input type="checkbox" id="o_abs"> absorption</label>
    <label class="fpchk"><input type="checkbox" id="o_trades"> Trade Triggers entries / exits</label></div>
   <div class="fpg"><div class="fph">Panels</div>
    <label class="fpchk"><input type="checkbox" id="o_lower"> delta bars + CVD (below)</label>
    <div class="fpn">lower panel <span id="o_lowerh_v"></span>%</div>
    <input type="range" id="o_lowerh" min="10" max="45" step="1" style="width:140px">
    <label class="fpchk"><input type="checkbox" id="o_prof"> volume profile (right)</label>
    <div id="o_height_box"><div class="fpn">height px (0 = 85% of window)</div>
    <input type="number" id="o_height" min="0" max="3000" step="50" class="fpin"></div></div>
   <div class="fpn" style="flex-basis:100%">Wheel: zoom time · Shift+wheel: zoom price · drag: pan · double-click: reset.
    Numbers in cells show when zoomed in (40 bars or fewer); hover always shows price, buy, sell, delta and the buy:sell ratio.</div>
  </div>
</div>
<style>
 .fpb{background:#161616;color:#e5e7eb;border:1px solid #333;border-radius:7px;padding:3px 9px;cursor:pointer;font:inherit;white-space:nowrap}
 .fpb:hover{border-color:#3b82f6}
 .fpb.on{background:#1e3a8a;border-color:#3b82f6;color:#fff}
 .fpchk{display:flex;gap:6px;align-items:center;cursor:pointer;white-space:nowrap;margin:2px 0}
 .fph{font-size:11.5px;color:#9ca3af;text-transform:uppercase;letter-spacing:.05em;margin:10px 0 3px 0}
 .fpn{font-size:11.5px;color:#6b7280;margin:3px 0}
 #fppanel select,.fpin{width:150px;background:#111;color:#e5e7eb;border:1px solid #333;border-radius:6px;padding:3px 4px;font:inherit}
 .fpg{display:flex;flex-direction:column;gap:2px}
 .fpq{padding:1px 7px;margin:2px 3px 0 0}
 #fpwrap a{color:#93c5fd}
</style>
<script src="__BASE__/plotly.js"></script>
<script>
(function () {
const BASE = "__BASE__", STANDALONE = __STANDALONE__, DEF_H = __DEFH__;
const GREEN = "#22c55e", RED = "#ef4444", AMBER = "#f59e0b", BLUE = "#3b82f6", NAVY = "#93c5fd", PURPLE = "#a78bfa",
      GREY = "#9ca3af", INK = "#e5e7eb";
const $ = id => document.getElementById(id);
const wrap = $("fpwrap"), chart = $("fpchart"), msg = $("fpmsg"), statusEl = $("fpstatus"), banner = $("fpbanner"),
      debugEl = $("fpdebug");
const RANGES = [["Last 15m", 15], ["30m", 30], ["1h", 60], ["2h", 120], ["Full day", 0]];
const TFS = [1, 2, 3, 5, 10, 15], OPEN = 555, CLOSE = 930, KEY = "fp-opts-v1" + (__NS__ ? "-" + __NS__ : "");
const DEF = {tf: 5, row: 5, cell: "sxb", colour: "delta", ratio: 3, candle: true, bpoc: true, vwap: true, va: true,
             imb: true, stk: true, abs: true, trades: true, lower: true, lowerh: 22, prof: true, every: 3,
             height: 0, panel: true, range: "1h", follow: true};
let O = Object.assign({}, DEF);
try { Object.assign(O, JSON.parse(localStorage.getItem(KEY) || "{}")); } catch (e) {}
if (!TFS.includes(+O.tf)) O.tf = 5;
if (!RANGES.some(r => r[0] === O.range)) O.range = "1h";
try { for (const [k_, v_] of new URLSearchParams(location.search)) if (k_ in DEF)
  O[k_] = typeof DEF[k_] === "number" ? +v_ : typeof DEF[k_] === "boolean" ? v_ === "1" || v_ === "true" : v_; } catch (e) {}
function save() { try { localStorage.setItem(KEY, JSON.stringify(O)); } catch (e) {} }

// ---------------------------------------------------------------- view state (survives every update)
let D = null;              // last payload
let V = {x: null, y: null, yManual: false, follow: !!O.follow, leftT: null};
let fetching = false, timer = null, drawQueued = false, reacting = false, lastKey = "";

// ---------------------------------------------------------------- sizing
function inFs() { return !!document.fullscreenElement; }
function setHeight() {
  if (STANDALONE || inFs()) { wrap.style.height = "100vh"; return; }
  let h = +O.height || 0;
  try {
    if (!h) h = Math.round((window.parent || window).innerHeight * 0.85);
    const fe = window.frameElement;
    if (fe) { fe.style.height = (h + 4) + "px"; fe.setAttribute("height", h + 4); }
  } catch (e) { if (!h) h = DEF_H; }
  wrap.style.height = (h || DEF_H) + "px";
}

// ---------------------------------------------------------------- controls
function fillSelect(id, vals, fmt) { $(id).innerHTML = vals.map(v => `<option value="${v}">${fmt(v)}</option>`).join(""); }
$("fptfq").innerHTML = [1, 3, 5, 15].map(v => `<button class="fpb fpq" data-tf="${v}">${v}m</button>`).join("");
fillSelect("o_row", [5, 10, 20, 25], v => v + " points");
$("fpranges").innerHTML = RANGES.map(([l]) => `<button class="fpb fprng" data-r="${l}">${l}</button>`).join(" ");
if (STANDALONE) $("o_height_box").style.display = "none";
const SERVER_OPTS = ["tf", "row", "ratio"];
function syncControls() {
  for (const k of ["row", "cell", "colour", "ratio", "every", "height"]) $("o_" + k).value = O[k];
  $("o_tfi").value = TFS.indexOf(+O.tf); $("o_tf_v").textContent = O.tf + " min";
  document.querySelectorAll(".fpq").forEach(b => b.classList.toggle("on", +b.dataset.tf === +O.tf));
  syncWindow();
  for (const k of ["candle", "bpoc", "vwap", "va", "imb", "stk", "abs", "trades", "lower", "prof"]) $("o_" + k).checked = !!O[k];
  $("o_lowerh").value = O.lowerh; $("o_lowerh_v").textContent = O.lowerh;
  $("fpfollow").checked = V.follow;
  $("fppanel").style.display = O.panel ? "block" : "none";
  $("fppanelbtn").classList.toggle("on", !!O.panel);
  document.querySelectorAll(".fprng").forEach(b => b.classList.toggle("on", b.dataset.r === O.range));
}
function onOpt(k, v) {
  O[k] = v; save(); syncControls();
  if (SERVER_OPTS.includes(k)) {
    if (k === "tf" && V.follow) V.x = null;   // following: re-anchor the preset; else onData keeps the left time
    if (k === "row") V.yManual = false;
    fetchNow();
  } else if (k === "height") { setHeight(); queueDraw(); }
  else if (k === "every") restartTimer();
  else queueDraw();
}
for (const k of ["row", "ratio", "every", "height"]) $("o_" + k).onchange = e => onOpt(k, +e.target.value);
$("o_tfi").oninput = e => { $("o_tf_v").textContent = TFS[+e.target.value] + " min"; };
$("o_tfi").onchange = e => onOpt("tf", TFS[+e.target.value]);
document.querySelectorAll(".fpq").forEach(b => b.onclick = () => onOpt("tf", +b.dataset.tf));
// time window sliders (5-minute steps, 09:15-15:30): set the visible bars; Follow live keeps the width, ends live
function hm(m) { return String(Math.floor(m / 60)).padStart(2, "0") + ":" + String(m % 60).padStart(2, "0"); }
function barAt(t, after) {                     // bar index of time t (first bar >= t, or last bar <= t)
  const T = D.bars.t; if (!T.length) return 0;
  if (after) { const i = T.findIndex(x => x >= t); return i < 0 ? T.length - 1 : i; }
  let i = -1; T.forEach((x, j) => { if (x <= t) i = j; }); return Math.max(0, i);
}
function syncWindow() {
  if (!D || !V.x || !nBars()) { $("o_win_v").textContent = ""; return; }
  const [i0, i1] = visible(), T = D.bars.t;
  const a = minutes(T[i0]), b = Math.min(CLOSE, minutes(T[i1]) + D.tf);
  $("o_w0").value = Math.round((a - OPEN) / 5); $("o_w1").value = Math.round((b - OPEN) / 5);
  $("o_win_v").textContent = hm(a) + " – " + hm(b) + (V.follow ? " · following live" : "");
}
function onWindow() {
  if (!D || !nBars()) return;
  let a = OPEN + 5 * +$("o_w0").value, b = OPEN + 5 * +$("o_w1").value;
  if (b - a < 5) { if (this && this.id === "o_w0") a = b - 5; else b = a + 5; }
  const n = nBars();
  if (V.follow) {                              // keep the width, end at the latest bar
    const w = Math.max(3, (b - a) / D.tf); V.x = [n - 0.5 - w + 1, n - 0.5 + 1];
  } else { V.x = [barAt(hm(a), true) - 0.5, barAt(hm(b - 1), false) + 0.5]; }
  V.yManual = false; syncWindow(); queueDraw();
}
$("o_w0").oninput = onWindow; $("o_w1").oninput = onWindow;
for (const k of ["cell", "colour"]) $("o_" + k).onchange = e => onOpt(k, e.target.value);
for (const k of ["candle", "bpoc", "vwap", "va", "imb", "stk", "abs", "trades", "lower", "prof"])
  $("o_" + k).onchange = e => onOpt(k, e.target.checked);
$("o_lowerh").oninput = e => onOpt("lowerh", +e.target.value);
$("fppanelbtn").onclick = () => { O.panel = !O.panel; save(); syncControls(); setTimeout(queueDraw, 30); };
document.querySelectorAll(".fprng").forEach(b => b.onclick = () => { O.range = b.dataset.r; save(); V.follow = true;
  O.follow = true; V.x = null; V.yManual = false; syncControls(); queueDraw(); });
$("fpfollow").onchange = e => { V.follow = O.follow = e.target.checked; save(); if (V.follow) V.x = null; else syncWindow(); queueDraw(); };
$("fpgolive").onclick = () => { V.follow = O.follow = true; save(); V.x = null; V.yManual = false; syncControls(); queueDraw(); };
$("fpautop").onclick = () => { V.yManual = false; queueDraw(); };
$("fpfs").onclick = () => inFs() ? document.exitFullscreen() : wrap.requestFullscreen();
document.addEventListener("fullscreenchange", () => {
  $("fpfs").innerHTML = inFs() ? "&#x2715; Exit full screen" : "&#x26F6; Full screen";
  setHeight(); setTimeout(queueDraw, 50);
});
window.addEventListener("resize", () => { setHeight(); queueDraw(); });

// ---------------------------------------------------------------- helpers
function k(x) {
  const a = Math.abs(x);
  if (a >= 1e7) return (x / 1e7).toFixed(1) + "Cr";
  if (a >= 1e5) return (x / 1e5).toFixed(1) + "L";
  if (a >= 1e4) return (x / 1e3).toFixed(0) + "k";
  if (a >= 1e3) return (x / 1e3).toFixed(1) + "k";
  return String(Math.round(x));
}
function sgn(x) { return (x > 0 ? "+" : "") + k(x); }
function nBars() { return D ? D.bars.t.length : 0; }
function rangeBars() {
  const r = RANGES.find(r => r[0] === O.range) || RANGES[2];
  return r[1] ? Math.max(3, Math.ceil(r[1] / D.tf)) : 0;
}
function defaultX() {
  const n = nBars(), nb = rangeBars(), pad = n > 3 ? 1.5 : 0.5;
  if (!nb || nb >= n) return [-0.5, Math.max(n - 0.5 + pad, 2.5)];
  return [n - nb - 0.5 + pad, n - 0.5 + pad];
}
function minutes(t) { const [h, m] = t.split(":").map(Number); return h * 60 + m; }
function visible() {
  const n = nBars(); const [a, b] = V.x;
  return [Math.max(0, Math.ceil(a)), Math.min(n - 1, Math.floor(b))];
}
function autoY() {
  const [i0, i1] = visible(); let lo = Infinity, hi = -Infinity;
  for (let i = i0; i <= i1; i++) { lo = Math.min(lo, D.bars.l[i]); hi = Math.max(hi, D.bars.h[i]); }
  if (!isFinite(lo)) { const n = nBars(); lo = D.bars.l[n - 1]; hi = D.bars.h[n - 1]; }
  const pad = Math.max(D.row * 1.2, (hi - lo) * 0.05);
  return [lo - pad, hi + pad];
}
function niceStep(n) { for (const s of [1, 2, 3, 5, 6, 10, 12, 15, 20, 30, 60, 120]) if (n / s <= 12) return s; return 240; }

// ---------------------------------------------------------------- data
function url() { return `${BASE}/footprint.json?tf=${O.tf}&row=${O.row}&ratio=${O.ratio}`; }
async function fetchNow() {
  if (fetching) { setTimeout(fetchNow, 150); return; }
  fetching = true;
  try {
    const r = await fetch(url(), {cache: "no-store"});
    const d = await r.json();
    showDebug(d && d.debug);
    if (!d || d.status === "stopped") { showMsg("Desk stopped. Press ▶ Start in the sidebar to see the live footprint."); D = null; Plotly.purge(chart); }
    else if (d.status === "waiting") { showMsg("Waiting for first ticks… (the footprint starts at 09:15; the first bar appears within a minute)"); D = null; Plotly.purge(chart);
      setBanner(d.closed ? `Market closed – last session (${d.day || ""})` : ""); }
    else if (d.error) { statusEl.textContent = "Chart error: " + d.error + " (keeping the last chart)"; }
    else { onData(d); }
  } catch (e) { statusEl.textContent = "Chart server not reachable (restart the app). Keeping the last chart."; }
  fetching = false;
}
function restartTimer() { if (timer) clearInterval(timer); timer = setInterval(fetchNow, Math.max(1, +O.every || 3) * 1000); }
function showMsg(t) { msg.textContent = t; msg.style.display = "block"; }
function showDebug(g) {
  if (!g) { debugEl.textContent = ""; return; }
  const v = x => (x === null || x === undefined || x === "") ? "-" : x;
  debugEl.textContent = `source ${v(g.source)} · instrument ${v(g.instrument)} · ticks ${v(g.ticks)} · last tick ${v(g.last_tick)}`
    + ` · candles ${v(g.candles)} · footprint bars ${v(g.flow_bars)}${g.estimated ? " (" + g.estimated + " estimated from backfill)" : ""}`
    + ` · desk ${v(g.status)} · served by ${v(g.origin)}`;
}
function setBanner(t) { banner.textContent = t; banner.style.display = t ? "block" : "none"; }

function onData(d) {
  const prevN = nBars(), prevT = D ? D.bars.t : null, key = d.tf + "|" + d.row + "|" + d.day;
  const changed = key !== lastKey; lastKey = key;
  // keep the left edge's time when the timeframe changes and the user is not following live
  let leftT = null;
  if (changed && D && V.x && !V.follow) { const i = Math.max(0, Math.min(prevN - 1, Math.round(V.x[0] + 0.5))); leftT = prevT[i]; }
  const span = V.x ? (V.x[1] - V.x[0]) * (D ? D.tf : d.tf) : null;
  D = d; msg.style.display = "none";
  const n = nBars();
  if (changed && d.day !== (onData.day || d.day)) { V.x = null; V.yManual = false; }   // a new day: start over
  onData.day = d.day;
  if (!V.x || !V.x.every(isFinite)) V.x = defaultX();
  else if (changed && leftT) {
    let i = d.bars.t.findIndex(t => t >= leftT); if (i < 0) i = n - 1;
    const w = Math.max(3, span / d.tf); V.x = [i - 0.5, i - 0.5 + w];
  } else if (changed && V.follow) { V.x = defaultX(); }
  else if (V.follow && n !== prevN) {                  // a new bar: slide the window, keep its width
    const w = V.x[1] - V.x[0], pad = V.x[1] - (prevN - 0.5);
    V.x = [n - 0.5 + pad - w, n - 0.5 + pad];
  }
  setBanner(d.closed ? `Market closed – last session (${d.day})` : "");
  const est = d.bars.est.reduce((a, b) => a + b, 0);
  statusEl.textContent = `${d.day} · ${d.tf}-min · ${d.row} pt rows · ${n} bars` + (est ? ` (${est} estimated)` : "")
    + ` · data ${d.time} · updated ${new Date().toLocaleTimeString()}`;
  draw();
}

// ---------------------------------------------------------------- figure
// cells merged into rows of `eff` points (eff = a multiple of the chosen row): readable when zoomed out
function mergeCells(C, row, eff) {
  if (eff === row) return C;
  const m = new Map();
  for (let j = 0; j < C.i.length; j++) {
    const y = Math.floor(C.y[j] / eff + 1e-9) * eff, key = C.i[j] + "|" + y;
    let c = m.get(key); if (!c) { c = {i: C.i[j], y, b: 0, s: 0}; m.set(key, c); }
    c.b += C.b[j]; c.s += C.s[j];
  }
  const out = {i: [], y: [], b: [], s: [], imb: [], stk: []};
  for (const c of m.values()) { out.i.push(c.i); out.y.push(c.y); out.b.push(c.b); out.s.push(c.s); out.imb.push(0); out.stk.push(0); }
  return out;
}
function build() {
  const B = D.bars, n = B.t.length, est = B.est, baseRow = D.row;
  const [x0, x1] = V.x;
  if (!V.yManual || !V.y) V.y = autoY();
  const [y0, y1] = V.y;
  const H = chart.clientHeight || 600, W = chart.clientWidth || 1000;
  const lower = O.lower, prof = O.prof && D.profile.y.length;
  const lf = lower ? O.lowerh / 100 : 0;
  const mainDom = [lower ? lf + 0.035 : 0, 1], xDom = [0, prof ? 0.875 : 1];
  const plotW = W * (xDom[1] - xDom[0]) - 70, plotH = H * (mainDom[1] - mainDom[0]) - 40;
  const visBars = x1 - x0, pxBar = plotW / visBars;
  // auto-scale price rows: merge until a row is at least 7 px tall
  let row = baseRow;
  for (const f of [1, 2, 4, 5, 10, 20, 40]) { row = baseRow * f; if (plotH * row / Math.max(1e-6, y1 - y0) >= 7) break; }
  const C = mergeCells(D.cells, baseRow, row), merged = row !== baseRow;
  const pxRow = plotH * row / Math.max(1e-6, y1 - y0);
  const showText = visBars <= 40 && pxBar >= 58 && pxRow >= 12;
  const fsz = Math.max(9, Math.min(13, Math.floor(pxRow * 0.72), Math.floor(pxBar / 7)));

  // grid of rows: y = row lower edge + (row - base)/2 -> the centre of a row spanning the base 5-point levels
  const off = (row - D.base_row) / 2;
  let ymin = Infinity, ymax = -Infinity;
  for (const y of C.y) { if (y < ymin) ymin = y; if (y > ymax) ymax = y; }
  const ny = isFinite(ymin) ? Math.round((ymax - ymin) / row) + 1 : 0;
  const ys = Array.from({length: ny}, (_, j) => +(ymin + j * row + off).toFixed(2));
  const mk = (v = null) => Array.from({length: ny}, () => new Array(n).fill(v));
  const zL = mk(), zE = mk(), hov = mk(""), txt = showText ? mk("") : null, txtE = showText ? mk("") : null;
  // bar POC at the displayed row size (the row with the most volume in each bar)
  const poc = new Array(n).fill(null), pocV = new Array(n).fill(-1);
  for (let j = 0; j < C.i.length; j++) { const v = C.b[j] + C.s[j]; if (v > pocV[C.i[j]]) { pocV[C.i[j]] = v; poc[C.i[j]] = C.y[j]; } }
  let lim = 1; const absd = [];
  for (let j = 0; j < C.i.length; j++) absd.push(O.colour === "vol" ? C.b[j] + C.s[j] : Math.abs(C.b[j] - C.s[j]));
  if (absd.length) { const s = absd.slice().sort((a, b) => a - b); lim = Math.max(1, s[Math.floor(s.length * 0.97)]); }
  for (let j = 0; j < C.i.length; j++) {
    const i = C.i[j], r = Math.round((C.y[j] - ymin) / row), b = C.b[j], s = C.s[j], v = b + s, d = b - s;
    const z = O.colour === "vol" ? v : O.colour === "off" ? 0 : d;
    const ratio = Math.max(b, s) / Math.max(1, Math.min(b, s)), isPoc = poc[i] === C.y[j];
    (est[i] ? zE : zL)[r][i] = est[i] ? v : z;
    hov[r][i] = `<b>${B.t[i]}  ·  ${ys[r].toLocaleString()}</b>${merged ? ` (${row}-pt row)` : ""}`
      + `<br>buy ${k(b)} · sell ${k(s)}<br>delta ${sgn(d)} · volume ${k(v)}`
      + `<br>buy:sell ${b >= s ? ratio.toFixed(1) + " : 1" : "1 : " + ratio.toFixed(1)}`
      + (C.imb[j] ? `<br><b>${C.imb[j] > 0 ? "BUY" : "SELL"} imbalance</b> (≥${D.ratio}x)` : "")
      + (C.stk[j] ? " · stacked" : "") + (isPoc ? "<br>bar POC" : "") + (est[i] ? "<br><i>estimated from 1-min candles</i>" : "");
    if (showText) {
      let t = O.cell === "delta" ? sgn(d) : O.cell === "vol" ? k(v) : O.cell === "buyp" ? (v ? Math.round(100 * b / v) + "%" : "")
        : `${k(s)} × ${k(b)}`;
      if (isPoc && O.bpoc) t = `<b>${t}</b>`;
      (est[i] ? txtE : txt)[r][i] = t;
    }
  }
  const xs = Array.from({length: n}, (_, i) => i);
  const cs = O.colour === "vol" ? [[0, "#0b1220"], [0.45, "#1e3a8a"], [0.8, "#b45309"], [1, "#f59e0b"]]
    : O.colour === "off" ? [[0, "#161616"], [1, "#161616"]]
    : [[0, "#b91c1c"], [0.5, "#151515"], [1, "#15803d"]];
  const traces = [];
  const hm = (z, text, colorscale, zmin, zmax, name) => ({
    type: "heatmap", x: xs, y: ys, z, text: text || undefined, customdata: hov, colorscale, zmin, zmax, showscale: false,
    xgap: 2, ygap: 1, hoverongaps: false, hovertemplate: "%{customdata}<extra></extra>", name, showlegend: false,
    texttemplate: showText ? "%{text}" : "", textfont: {size: fsz, color: INK}, xaxis: "x", yaxis: "y"});
  traces.push(hm(zL, txt, cs, O.colour === "delta" ? -lim : 0, O.colour === "off" ? 1 : lim, "footprint"));
  if (est.some(e => e)) {
    traces.push(hm(zE, txtE, [[0, "#1a1a1a"], [1, "#4b5563"]], 0, lim, "estimated"));
    const ei = xs.filter(i => est[i]);
    traces.push({type: "bar", x: ei, base: ei.map(i => B.l[i] - row / 2), y: ei.map(i => B.h[i] - B.l[i] + row), width: 0.96,
      marker: {color: "rgba(0,0,0,0)", line: {width: 0}, pattern: {shape: "/", fgcolor: "rgba(156,163,175,0.7)", size: 8, solidity: 0.2}},
      name: "estimated from 1-min candles", hoverinfo: "skip", xaxis: "x", yaxis: "y", showlegend: true});
  }
  if (O.candle && showText) {
    for (const up of [true, false]) {
      const wx = [], wy = [], bx = [], by = [];
      for (let i = 0; i < n; i++) {
        if ((B.c[i] >= B.o[i]) !== up) continue;
        const x = i - 0.455;
        wx.push(x, x, null); wy.push(B.l[i], B.h[i], null);
        bx.push(x, x, null); by.push(B.o[i], B.c[i] === B.o[i] ? B.c[i] + 0.3 : B.c[i], null);
      }
      traces.push({type: "scatter", mode: "lines", x: wx, y: wy, line: {color: up ? GREEN : RED, width: 1}, hoverinfo: "skip",
        showlegend: false, xaxis: "x", yaxis: "y"});
      traces.push({type: "scatter", mode: "lines", x: bx, y: by, line: {color: up ? GREEN : RED, width: 5}, hoverinfo: "skip",
        showlegend: false, xaxis: "x", yaxis: "y"});
    }
  } else if (O.candle) traces.push({type: "candlestick", x: xs, open: B.o, high: B.h, low: B.l, close: B.c, name: "candle",
    increasing: {line: {color: GREEN, width: 1.2}, fillcolor: "rgba(0,0,0,0)"},
    decreasing: {line: {color: RED, width: 1.2}, fillcolor: "rgba(0,0,0,0)"},
    whiskerwidth: 0, hoverinfo: "skip", showlegend: false, xaxis: "x", yaxis: "y"});
  if (O.bpoc && !showText) traces.push({type: "scatter", mode: "markers", x: xs, y: poc.map(p => p == null ? null : p + off), name: "bar POC",
    marker: {symbol: "line-ew", size: Math.max(10, Math.min(60, pxBar * 0.85)), line: {width: 2.5, color: "#fde047"}},
    hoverinfo: "skip", showlegend: false, xaxis: "x", yaxis: "y"});
  if (O.vwap) traces.push({type: "scatter", mode: "lines", x: xs, y: B.vwap, name: "VWAP", line: {color: PURPLE, width: 2},
    hovertemplate: "VWAP %{y:,.1f}<extra></extra>", connectgaps: true, xaxis: "x", yaxis: "y"});
  if (O.imb || O.stk) {
    const bx = [], by = [], sx = [], sy = [], kx = [], ky = [], qx = [], qy = [];
    for (let j = 0; j < C.i.length; j++) {
      if (!C.imb[j]) continue;
      const i = C.i[j], y = C.y[j] + off;
      if (C.imb[j] > 0) { bx.push(i + 0.36); by.push(y); } else { sx.push(i - 0.36); sy.push(y); }
      if (C.stk[j]) {
        const side = C.imb[j] > 0, X = side ? kx : qx, Y = side ? ky : qy;
        X.push(i + (side ? 0.47 : -0.47), i + (side ? 0.47 : -0.47), null); Y.push(y - row / 2, y + row / 2, null);
      }
    }
    if (O.imb && visBars <= 120) {               // single-level marks only when they can be told apart
      traces.push({type: "scatter", mode: "markers", x: bx, y: by, name: `buy imbalance ≥${D.ratio}x`, hoverinfo: "skip",
        marker: {symbol: "triangle-up", size: 8, color: GREEN}, xaxis: "x", yaxis: "y"});
      traces.push({type: "scatter", mode: "markers", x: sx, y: sy, name: `sell imbalance ≥${D.ratio}x`, hoverinfo: "skip",
        marker: {symbol: "triangle-down", size: 8, color: RED}, xaxis: "x", yaxis: "y"});
    }
    if (O.stk) {
      traces.push({type: "scatter", mode: "lines", x: kx, y: ky, name: "stacked buy imb.", line: {color: GREEN, width: 5},
        hoverinfo: "skip", xaxis: "x", yaxis: "y"});
      traces.push({type: "scatter", mode: "lines", x: qx, y: qy, name: "stacked sell imb.", line: {color: RED, width: 5},
        hoverinfo: "skip", xaxis: "x", yaxis: "y"});
    }
  }
  if (O.abs) {
    const ax = [], ay = [], at = [];
    B.abs.forEach((a, i) => { if (a) { ax.push(i); ay.push(a === "B" ? B.l[i] - row : B.h[i] + row);
      at.push(a === "B" ? "BUY absorption: sellers hit hard, price held (bullish)" : "SELL absorption: buyers lifted hard, price held (bearish)"); } });
    traces.push({type: "scatter", mode: "markers+text", x: ax, y: ay, text: ax.map(() => "A"), textposition: "middle center",
      textfont: {size: 10, color: "#000"}, customdata: at, hovertemplate: "%{customdata}<extra></extra>", name: "absorption",
      marker: {symbol: "diamond", size: 15, color: AMBER, line: {width: 1, color: "#000"}}, xaxis: "x", yaxis: "y"});
  }
  if (O.trades && D.trades.length) {
    const en = D.trades.filter(t => t.kind === "entry"), ex = D.trades.filter(t => t.kind === "exit");
    traces.push({type: "scatter", mode: "markers", x: en.map(t => t.i), y: en.map(t => t.px), name: "trigger entry",
      customdata: en.map(t => `${t.t} ENTRY ${t.dir === "LONG" ? "LONG (CE)" : "SHORT (PE)"} @ ${t.px}<br>${t.strategy}${t.option ? " · " + t.option : ""}`),
      hovertemplate: "%{customdata}<extra></extra>",
      marker: {symbol: en.map(t => t.dir === "LONG" ? "triangle-up" : "triangle-down"), size: 16,
               color: en.map(t => t.dir === "LONG" ? GREEN : RED), line: {width: 1.5, color: "#fff"}}, xaxis: "x", yaxis: "y"});
    traces.push({type: "scatter", mode: "markers", x: ex.map(t => t.i), y: ex.map(t => t.px), name: "trigger exit",
      customdata: ex.map(t => `${t.t} EXIT @ ${t.px} · ${t.reason || ""}<br>${t.strategy}` + (t.net != null ? ` · net ₹${Math.round(t.net).toLocaleString("en-IN")}` : "")),
      hovertemplate: "%{customdata}<extra></extra>",
      marker: {symbol: "x", size: 13, color: ex.map(t => (t.net || 0) >= 0 ? GREEN : RED), line: {width: 1, color: "#fff"}}, xaxis: "x", yaxis: "y"});
  }
  if (lower) {
    const dl = B.buy.map((b, i) => b - B.sell[i]);
    traces.push({type: "bar", x: xs, y: dl, name: "delta", marker: {color: dl.map(d => d >= 0 ? GREEN : RED)}, opacity: 0.85,
      customdata: B.t, hovertemplate: "%{customdata} delta %{y:,.0f}<extra></extra>", xaxis: "x", yaxis: "y2", showlegend: false, width: 0.8});
    traces.push({type: "scatter", mode: "lines", x: xs, y: B.cvd, name: "CVD", line: {color: NAVY, width: 2},
      customdata: B.t, hovertemplate: "%{customdata} CVD %{y:,.0f}<extra></extra>", xaxis: "x", yaxis: "y3"});
  }
  if (prof) {
    const P = D.profile, py = P.y.map(y => y + off);
    traces.push({type: "bar", orientation: "h", y: py, x: P.b, base: 0, name: "profile buy", marker: {color: "#4ade80"}, width: row * 0.85,
      hovertemplate: "%{y:,.0f}: buy %{x:,.0f}<extra></extra>", xaxis: "x2", yaxis: "y", showlegend: false});
    traces.push({type: "bar", orientation: "h", y: py, x: P.s, base: P.b, name: "profile sell", marker: {color: "#f87171"}, width: row * 0.85,
      hovertemplate: "%{y:,.0f}: sell %{x:,.0f}<extra></extra>", xaxis: "x2", yaxis: "y", showlegend: false});
  }

  // time axis ticks for the visible window
  const [i0, i1] = visible(), step = niceStep(Math.max(1, i1 - i0 + 1));
  const tv = []; for (let i = 0; i < n; i += step) tv.push(i);
  const shapes = [], ann = [];
  if (D.forming >= 0) {
    shapes.push({type: "rect", xref: "x", yref: "paper", x0: D.forming - 0.5, x1: D.forming + 0.5, y0: mainDom[0], y1: 1,
      line: {color: "#e5e7eb", width: 1, dash: "dot"}, fillcolor: "rgba(0,0,0,0)"});
    ann.push({xref: "x", yref: "paper", x: D.forming, y: 1, text: "forming", showarrow: false, yanchor: "bottom",
      font: {size: 11, color: GREY}});
  }
  if (O.bpoc && showText) {
    for (let i = i0; i <= i1; i++) if (poc[i] != null)
      shapes.push({type: "rect", xref: "x", yref: "y", x0: i - 0.46, x1: i + 0.46, y0: poc[i] + off - row / 2,
        y1: poc[i] + off + row / 2, line: {color: "#fde047", width: 2.2}, fillcolor: "rgba(0,0,0,0)"});
  }
  if ((O.imb || O.stk) && !merged) {          // outlined imbalance cells (zoomed in) / shaded stacked zones
    for (let j = 0; j < C.i.length; j++) {
      const i = C.i[j]; if (!C.imb[j] || i < i0 || i > i1) continue;
      const y = C.y[j] + off, buy = C.imb[j] > 0;
      if (O.stk && C.stk[j]) shapes.push({type: "rect", xref: "x", yref: "y", x0: i - 0.5, x1: i + 0.5, y0: y - row / 2,
        y1: y + row / 2, line: {width: 0}, fillcolor: buy ? "rgba(34,197,94,0.22)" : "rgba(239,68,68,0.22)", layer: "below"});
      if (O.imb && showText) shapes.push({type: "rect", xref: "x", yref: "y", x0: i - 0.44, x1: i + 0.44,
        y0: y - row / 2 + row * 0.06, y1: y + row / 2 - row * 0.06, line: {color: buy ? GREEN : RED, width: 1.4},
        fillcolor: "rgba(0,0,0,0)"});
    }
  }
  for (let i = 0; i < n; i++) {                 // estimated runs: a light grey band behind the hatched bars
    if (!est[i] || (i > 0 && est[i - 1])) continue;
    let j = i; while (j + 1 < n && est[j + 1]) j++;
    shapes.push({type: "rect", xref: "x", yref: "paper", x0: i - 0.5, x1: j + 0.5, y0: mainDom[0], y1: 1, layer: "below",
      line: {width: 0}, fillcolor: "rgba(156,163,175,0.07)"});
    ann.push({xref: "x", yref: "paper", x: (i + j) / 2, y: mainDom[0], yanchor: "bottom", showarrow: false,
      text: "estimated from 1-min candles", font: {size: 11, color: GREY}});
  }
  if (O.va && D.va) {
    for (const [nm, key, col, dash] of [["POC", "poc", NAVY, "dash"], ["VAH", "vah", AMBER, "dot"], ["VAL", "val", AMBER, "dot"]]) {
      const y = D.va[key] + off;
      shapes.push({type: "line", xref: "paper", yref: "y", x0: xDom[0], x1: xDom[1], y0: y, y1: y, line: {color: col, width: 1.3, dash}});
      ann.push({xref: "paper", yref: "y", x: xDom[0], y, text: `${nm} ${D.va[key].toLocaleString()}`, showarrow: false,
        xanchor: "left", yanchor: "bottom", font: {size: 11, color: col}});
    }
  }
  if (lower) { // y ranges of the lower panel follow the visible bars
    let dlo = 0, dhi = 0, clo = Infinity, chi = -Infinity;
    for (let i = i0; i <= i1; i++) { const d = B.buy[i] - B.sell[i]; dlo = Math.min(dlo, d); dhi = Math.max(dhi, d);
      clo = Math.min(clo, B.cvd[i]); chi = Math.max(chi, B.cvd[i]); }
    var r2 = [dlo * 1.1 - 1, dhi * 1.1 + 1], cp = Math.max(1, (chi - clo) * 0.08), r3 = isFinite(clo) ? [clo - cp, chi + cp] : undefined;
  }
  const layout = {
    uirevision: "fp-today", height: H, paper_bgcolor: "#000", plot_bgcolor: "#000", dragmode: "pan", hovermode: "closest",
    font: {family: "Inter, Segoe UI, Arial, sans-serif", size: 13, color: INK},
    margin: {l: 8, r: 64, t: 26, b: 28}, barmode: "overlay", bargap: 0,
    showlegend: true, legend: {orientation: "h", x: 0, y: 1.0, yanchor: "bottom", font: {size: 11.5}, bgcolor: "rgba(0,0,0,0)"},
    hoverlabel: {font: {size: 13, color: INK}, bgcolor: "#161616"},
    xaxis: {domain: xDom, range: V.x, anchor: lower ? "y2" : "y", tickvals: tv, ticktext: tv.map(i => B.t[i]),
            gridcolor: "#151515", linecolor: "#2a2a2a", zeroline: false, tickfont: {size: 12, color: GREY}, showspikes: true,
            spikemode: "across", spikesnap: "cursor", spikethickness: 1, spikedash: "dot", spikecolor: "#6b7280",
            rangeslider: {visible: false}},
    yaxis: {domain: mainDom, range: V.y, side: "right", gridcolor: "#151515", zeroline: false, tickformat: ",.0f",
            showspikes: true, spikemode: "across", spikesnap: "cursor", spikethickness: 1, spikedash: "dot", spikecolor: "#6b7280",
            tickfont: {size: 12, color: GREY}, anchor: "free", position: 1},   // price labels right of the profile
    shapes, annotations: ann,
  };
  if (lower) {
    layout.yaxis2 = {domain: [0, lf], range: r2, side: "right", anchor: "free", position: 1, gridcolor: "#151515", zeroline: true, zerolinecolor: "#333",
      tickfont: {size: 10.5, color: GREY}, title: {text: "Δ / CVD", font: {size: 10.5, color: GREY}}};
    layout.yaxis3 = {overlaying: "y2", range: r3, side: "left", showgrid: false, tickfont: {size: 10.5, color: NAVY},
      anchor: "x", zeroline: false, showticklabels: false};
  }
  if (prof) layout.xaxis2 = {domain: [0.88, 1], anchor: "y", showticklabels: false, showgrid: false, zeroline: false, fixedrange: true};
  return {traces, layout, showText, row, merged};
}

const CFG = {displaylogo: false, responsive: true, scrollZoom: true, doubleClick: false, displayModeBar: true,
             modeBarButtonsToRemove: ["lasso2d", "select2d", "autoScale2d", "zoomIn2d", "zoomOut2d", "toggleSpikelines",
                                      "hoverClosestCartesian", "hoverCompareCartesian"],
             toImageButtonOptions: {filename: "nifty_footprint", scale: 2}};
async function draw() {
  drawQueued = false;
  if (!D || !nBars()) return;
  if (!V.x || !V.x.every(isFinite)) V.x = defaultX();   // range buttons / Go live reset the view: re-anchor now
  const f = build();
  reacting = true;
  try { await Plotly.react(chart, f.traces, f.layout, CFG); } catch (e) { statusEl.textContent = "Draw error: " + e; }
  const st0 = statusEl.textContent.replace(/ · rows merged to \d+ pt.*$/, "");
  statusEl.textContent = st0 + (f.merged ? ` · rows merged to ${f.row} pt (zoom in for ${D.row} pt)` : "");
  reacting = false;
  if (!chart._fpHooked) hook();
  syncWindow();
}
function queueDraw() { if (!drawQueued) { drawQueued = true; requestAnimationFrame(draw); } }

// ---------------------------------------------------------------- interaction (TradingView-like)
function hook() {
  chart._fpHooked = true;
  chart.on("plotly_relayout", e => {
    if (reacting || !D) return;
    if (e["xaxis.autorange"] || e["yaxis.autorange"]) { resetView(); return; }
    const xr = e["xaxis.range"] || (e["xaxis.range[0]"] !== undefined ? [e["xaxis.range[0]"], e["xaxis.range[1]"]] : null);
    const yr = e["yaxis.range"] || (e["yaxis.range[0]"] !== undefined ? [e["yaxis.range[0]"], e["yaxis.range[1]"]] : null);
    if (xr) {
      V.x = [+xr[0], +xr[1]];
      if (V.x[1] < nBars() - 0.5) { V.follow = false; syncControls(); }    // panned back into the day
    }
    if (yr && V.y && (Math.abs(yr[0] - V.y[0]) > D.row || Math.abs(yr[1] - V.y[1]) > D.row)) { V.y = [+yr[0], +yr[1]]; V.yManual = true; }
    queueDraw();
  });
  // wheel = zoom time around the cursor; Shift+wheel = zoom price around the cursor
  chart.addEventListener("wheel", ev => {
    const fl = chart._fullLayout; if (!fl || !D) return;
    ev.preventDefault(); ev.stopPropagation();
    const d = ev.deltaY || ev.deltaX; if (!d) return;
    const f = Math.exp(Math.max(-60, Math.min(60, d)) * 0.004), rect = chart.getBoundingClientRect();
    if (ev.shiftKey) {
      const ya = fl.yaxis, py = ev.clientY - rect.top - ya._offset, v = ya.p2l(py);
      const [a, b] = V.y; let lo = v - (v - a) * f, hi = v + (b - v) * f;
      if (hi - lo < D.row * 3) return;
      V.y = [lo, hi]; V.yManual = true;
    } else {
      const xa = fl.xaxis, px = ev.clientX - rect.left - xa._offset; let v = xa.p2l(px);
      const [a, b] = V.x, n = nBars();
      if (V.follow) v = b;                      // following: keep the latest bar anchored on the right
      let lo = v - (v - a) * f, hi = v + (b - v) * f;
      if (hi - lo < 3) { const m = (lo + hi) / 2; lo = m - 1.5; hi = m + 1.5; }
      if (hi - lo > n + 20) { lo = -0.5; hi = n + 2; }
      V.x = [lo, hi];
    }
    queueDraw();
  }, {capture: true, passive: false});
  chart.addEventListener("dblclick", ev => { ev.preventDefault(); resetView(); });
}
function resetView() { V.follow = true; O.follow = true; save(); V.x = defaultX(); V.yManual = false; syncControls(); queueDraw(); }

// ---------------------------------------------------------------- go
syncControls(); setHeight(); fetchNow(); restartTimer();
})();
</script>
"""

_NEWWIN = ("<a href='http://127.0.0.1:__PORT__/footprint' target='_blank' rel='noopener' class='fpb' "
           "style='text-decoration:none' title='The same chart in its own browser window (e.g. a second monitor)'>"
           "&#x2197; Open in new window</a>")


def html(standalone=False, default_h=820, ns=""):
    """The footprint page. standalone=True: the whole-window page served at /footprint by the chart server.
    ns: settings namespace (browser storage), so each tab keeps its own footprint settings."""
    import json
    out = (_HTML.replace("__NEWWIN__", "" if standalone else _NEWWIN).replace("__NS__", json.dumps(str(ns or "")))
           .replace("__BASE__", "" if standalone else f"http://127.0.0.1:{PORT}")
           .replace("__STANDALONE__", "true" if standalone else "false")
           .replace("__H__", "100vh" if standalone else f"{int(default_h)}px")
           .replace("__DEFH__", str(int(default_h))).replace("__PORT__", str(PORT)))
    if standalone:
        out = ("<!DOCTYPE html><html><head><meta charset='utf-8'><title>Nifty Volume Footprint</title></head>"
               "<body style='margin:0;background:#000'>" + out + "</body></html>")
    return out


def render(default_h=820, ns="", intro=True):
    """Put the footprint on the page. The HTML never changes between reruns, so Streamlit keeps the same element
    (and its zoom, full screen and controls) instead of re-creating it."""
    import streamlit as st
    import streamlit.components.v1 as components
    if intro:
        st.markdown(f"<div style='color:#9ca3af;font-size:13px;margin:0 0 4px 0'>Today's Nifty futures order flow "
                    f"(estimated aggressor side). Updates in place every few seconds. "
                    f"<a href='http://127.0.0.1:{PORT}/footprint' target='_blank'>Open in new window</a> "
                    f"(http://localhost:{PORT}/footprint)</div>", unsafe_allow_html=True)
    components.html(html(False, default_h, ns), height=int(default_h) + 4)
