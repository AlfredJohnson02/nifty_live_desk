"""The "Trades & Claude" tab (Engine A: strategy.LiveStrategy).

Part A, current session (top):
  "Session: Friday, 4 December 2026" (the India date of the published state, never the PC clock), a grey note when the
  market is closed, then ONE self-updating HTML component (LIVE_HTML). Its JavaScript fetches /strategy.json from the
  local chart server (livechart.py, port 8502) every 2.5 s and redraws in place (Plotly.react): page reruns never
  rebuild it, so zoom, scroll and expanded rows are kept. Pulsing LIVE dot, "last update Xs ago", numbers that count
  and flash green / red, toasts + row highlight on new live events (never for a replay), prefers-reduced-motion
  respected. Every sub-section can be minimised (remembered in the browser).
Part B, history and analysis (below), Streamlit: filters, range KPIs, calendar heatmap (click a day), all-days table,
  day detail, analysis charts and downloads. Every block is a collapse.py block (remembered in data/ui_prefs.json).
  Reads the archives of strategy_history.py: the collector doesn't need to be running. LIVE and Simulator data are
  never mixed (Simulator only behind its own toggle).
"""
import json
import os
from datetime import date, datetime, timedelta

import streamlit as st

import paths as P
import strategy_charts as SC
import strategy_history as SH

PORT = 8502
GREEN, RED, AMBER, GREY, BLUE, INK = SC.GREEN, SC.RED, SC.AMBER, SC.GREY, SC.BLUE, SC.INK
rs, inr, long_date, short_date = SC.rs, SC.inr, SC.long_date, SC.short_date
BLOCKS = ["strat_open_live", "strat_open_kpis", "strat_open_calendar", "strat_open_days", "strat_open_day",
          "strat_open_analysis", "strat_open_downloads"]
QUICK = ["Last 5 days", "This week", "This month", "All", "Custom"]
EXIT_LABELS = {"TARGET": "Target", "STOPPED": "Stop", "SQUARED_OFF": "Square-off", "OPEN": "Open"}

CSS = """
<style>
.sa-title {font-size:30px; font-weight:800; color:#f3f4f6; line-height:1.2; margin:4px 0 2px 0; letter-spacing:.2px;}
.sa-title small {font-size:14px; font-weight:500; color:#9ca3af; margin-left:10px;}
.sa-closed {display:inline-block; font-size:13.5px; color:#9ca3af; background:#111; border:1px solid #2a2a2a;
            border-radius:10px; padding:6px 12px; margin:4px 0 10px 0;}
.sa-kpis {display:grid; grid-template-columns:repeat(auto-fit, minmax(160px, 1fr)); gap:12px; margin:6px 0 14px 0;}
.sa-kpi {position:relative; background:#0d0d0d; border:1px solid #232323; border-radius:14px; padding:12px 14px; min-height:92px;
         display:flex; flex-direction:column; gap:2px;}
.sa-kpi .l {font-size:11.5px; color:#9ca3af; text-transform:uppercase; letter-spacing:.06em;}
.sa-kpi .v {font-size:24px; font-weight:800; color:#f3f4f6; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;
            font-variant-numeric:tabular-nums;}
.sa-kpi .s {font-size:12.5px; color:#9ca3af; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;}
.sa-summary {background:#0d1320; border:1px solid #1f2937; border-left:5px solid #3b82f6; border-radius:12px;
             padding:12px 16px; font-size:15.5px; line-height:1.6; color:#e5e7eb; margin:4px 0 12px 0;}
.sa-card {background:#0d0d0d; border:1px solid #232323; border-radius:14px; padding:14px 16px; margin:6px 0 12px 0;
          font-size:14px; line-height:1.55;}
.sa-chip {display:inline-block; border-radius:999px; padding:1px 9px; font-size:12px; font-weight:700;
          border:1px solid #2a2a2a; background:#161616; color:#d1d5db; margin-right:4px;}
.sa-muted {color:#9ca3af; font-size:13px;}
</style>
"""

# ============================================================================================ Part A component
LIVE_HTML = r"""
<div id="sa">
 <div class="hd">
  <span id="badge" class="badge off"><i></i><b id="badgeTxt">CONNECTING</b></span>
  <span id="upd" class="mu"></span>
  <span style="flex:1"></span>
  <div class="dn"><div class="lb" id="dnLbl">Day net</div><div id="daynet" class="big">-</div><div id="dnSub" class="mu"></div></div>
 </div>
 <div id="msg" class="msg">Loading the session...</div>
 <div id="content">
 <section data-k="kpis"><h3><span class="tw">▾</span> Key numbers <small id="kpiNote"></small></h3><div class="bd"><div class="kpis" id="kpis"></div></div></section>
 <section data-k="open"><h3><span class="tw">▾</span> Open trade <small id="openNote"></small></h3><div class="bd" id="open"></div></section>
 <section data-k="chart"><h3><span class="tw">▾</span> Session chart <small>Nifty futures · VWAP · opening range · ▲▼ entries · ● exits</small>
   <span style="flex:1"></span><select id="tf" title="Candle timeframe"></select></h3>
   <div class="bd"><div id="chart" class="plot" style="height:440px"></div></div></section>
 <div class="two">
  <section data-k="timeline"><h3><span class="tw">▾</span> Trade timeline</h3><div class="bd"><div id="timeline" class="plot" style="height:250px"></div></div></section>
  <section data-k="cum"><h3><span class="tw">▾</span> Cumulative net P&amp;L</h3><div class="bd"><div id="cum" class="plot" style="height:250px"></div></div></section>
 </div>
 <section data-k="trades"><h3><span class="tw">▾</span> Trades <small>click a row for its card</small></h3><div class="bd" id="trades"></div></section>
 <div class="two">
  <section data-k="feed"><h3><span class="tw">▾</span> Alerts &amp; activity</h3><div class="bd" id="feed"></div></section>
  <section data-k="claude"><h3><span class="tw">▾</span> Claude's latest view</h3><div class="bd" id="claude"></div></section>
 </div>
 </div>
 <div id="toasts"></div>
</div>
<style>
 html,body{margin:0;background:#000}
 #sa{font:14px Inter,'Segoe UI',Arial,sans-serif;color:#e5e7eb;background:#000;padding:2px 2px 8px 2px}
 #sa .hd{display:flex;align-items:center;gap:12px;flex-wrap:wrap;background:#0b0b0b;border:1px solid #232323;border-radius:16px;padding:12px 16px;margin-bottom:12px}
 .badge{display:inline-flex;align-items:center;gap:8px;border-radius:999px;padding:5px 12px;font-size:12.5px;letter-spacing:.08em;border:1px solid #2a2a2a;background:#111}
 .badge i{width:10px;height:10px;border-radius:50%;background:#6b7280;display:inline-block}
 .badge.live{border-color:#14532d;background:#052e16;color:#86efac}.badge.live i{background:#22c55e;animation:pulse 1.6s infinite}
 .badge.off{color:#9ca3af}
 @keyframes pulse{0%{box-shadow:0 0 0 0 rgba(34,197,94,.7)}70%{box-shadow:0 0 0 9px rgba(34,197,94,0)}100%{box-shadow:0 0 0 0 rgba(34,197,94,0)}}
 .mu{color:#9ca3af;font-size:12.5px}
 .dn{text-align:right}.dn .lb{font-size:11px;color:#9ca3af;text-transform:uppercase;letter-spacing:.08em}
 .big{font-size:34px;font-weight:800;line-height:1.1;font-variant-numeric:tabular-nums}
 .up{color:#22c55e}.down{color:#ef4444}.flat{color:#e5e7eb}
 .msg{display:none;color:#9ca3af;font-size:14px;padding:12px 16px;border:1px dashed #2a2a2a;border-radius:12px;margin-bottom:12px}
 section{background:#0b0b0b;border:1px solid #1f1f1f;border-radius:16px;padding:6px 14px 10px 14px;margin:0 0 12px 0;min-width:0}
 section h3{display:flex;align-items:baseline;gap:8px;margin:4px 0 6px 0;font-size:15px;font-weight:700;color:#f3f4f6;cursor:pointer;user-select:none}
 section h3 small{font-size:12px;font-weight:400;color:#9ca3af}
 section h3 .tw{color:#6b7280;width:12px;display:inline-block}
 section.min .bd{display:none} section.min{padding-bottom:4px}
 select{background:#111;color:#e5e7eb;border:1px solid #333;border-radius:8px;padding:2px 6px;font:inherit;font-size:12.5px}
 .two{display:grid;grid-template-columns:1fr 1fr;gap:12px}
 @media (max-width:900px){.two{grid-template-columns:1fr}.big{font-size:26px}}
 .kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}
 .kpi{background:#0f0f0f;border:1px solid #242424;border-radius:14px;padding:10px 12px;position:relative;min-height:86px;overflow:hidden}
 .kpi .l{font-size:11px;color:#9ca3af;text-transform:uppercase;letter-spacing:.06em;display:flex;gap:6px;align-items:center}
 .kpi .ic{font-size:14px}
 .kpi .v{font-size:23px;font-weight:800;margin-top:4px;font-variant-numeric:tabular-nums;white-space:nowrap}
 .kpi .s{font-size:12px;color:#9ca3af;margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
 .kpi svg.spark{position:absolute;right:8px;bottom:8px;opacity:.9}
 .kpi .ring{position:absolute;right:10px;top:12px}
 .flash-up{animation:fu 1s}.flash-down{animation:fd 1s}
 @keyframes fu{0%{background:rgba(34,197,94,.35)}100%{background:transparent}}
 @keyframes fd{0%{background:rgba(239,68,68,.35)}100%{background:transparent}}
 .ocard{display:grid;grid-template-columns:1.3fr 2fr;gap:14px;align-items:center}
 @media (max-width:900px){.ocard{grid-template-columns:1fr}}
 .ot{font-size:18px;font-weight:800}.og{display:flex;gap:22px;flex-wrap:wrap;margin-top:6px}
 .og .l{font-size:11px;color:#9ca3af;text-transform:uppercase;letter-spacing:.06em}.og .v{font-size:20px;font-weight:800;font-variant-numeric:tabular-nums}
 .prog{position:relative;height:14px;border-radius:999px;background:#1a1a1a;margin:22px 0 6px 0}
 .prog .fill{position:absolute;top:0;bottom:0;border-radius:999px;transition:all .6s ease}
 .prog .mk{position:absolute;top:-6px;width:4px;height:26px;border-radius:2px;background:#fff;box-shadow:0 0 0 3px rgba(255,255,255,.15);transition:left .6s ease}
 .prog .tick{position:absolute;top:-3px;width:2px;height:20px;background:#9ca3af}
 .prog .tl{position:absolute;top:-20px;font-size:11px;color:#9ca3af;transform:translateX(-50%);white-space:nowrap}
 .pl{display:flex;justify-content:space-between;font-size:12px;color:#9ca3af}
 .chip{display:inline-block;border-radius:999px;padding:1px 9px;font-size:11.5px;font-weight:700;border:1px solid #2a2a2a;background:#161616;color:#d1d5db;white-space:nowrap}
 .chip.CE{background:#052e16;border-color:#14532d;color:#86efac}.chip.PE{background:#2a0a0a;border-color:#7f1d1d;color:#fca5a5}
 .chip.TARGET{background:#052e16;border-color:#14532d;color:#86efac}.chip.STOPPED{background:#2a0a0a;border-color:#7f1d1d;color:#fca5a5}
 .chip.SQUARED_OFF{background:#2a1a02;border-color:#78350f;color:#fcd34d}.chip.OPEN{background:#0b1a33;border-color:#1e3a8a;color:#93c5fd}
 .chip.accepted{background:#1e1b4b;border-color:#4338ca;color:#c7d2fe}.chip.vetoed{background:#2a0a0a;border-color:#7f1d1d;color:#fca5a5}
 .chip.REPLAY{color:#fcd34d;border-color:#78350f}
 .tw-wrap{overflow-x:auto}
 table.tt{border-collapse:collapse;width:100%;font-size:13px}
 table.tt th{position:sticky;top:0;background:#141821;color:#cbd5e1;font-weight:700;text-align:left;padding:7px 8px;white-space:nowrap;font-size:11.5px;text-transform:uppercase;letter-spacing:.04em}
 table.tt td{padding:6px 8px;border-bottom:1px solid #1a1a1a;white-space:nowrap;font-variant-numeric:tabular-nums}
 table.tt td.n{text-align:right} table.tt th.n{text-align:right}
 table.tt tr.r{cursor:pointer} table.tt tr.r:hover td{background:#151a24 !important}
 table.tt tr.win td{background:rgba(34,197,94,.07)} table.tt tr.loss td{background:rgba(239,68,68,.08)}
 table.tt tr.hl td{animation:hl 2.6s}
 @keyframes hl{0%{background:rgba(59,130,246,.45)}100%{background:transparent}}
 table.tt tr.det td{background:#0d0f14;white-space:normal}
 .det-grid{display:grid;grid-template-columns:1.4fr 1fr;gap:16px;padding:6px 2px}
 @media (max-width:900px){.det-grid{grid-template-columns:1fr}}
 .det-grid ul{margin:4px 0 0 18px;padding:0}.det-grid li{margin:2px 0}
 .feed{max-height:360px;overflow-y:auto}
 .fi{display:flex;gap:10px;padding:7px 2px;border-bottom:1px solid #161616;align-items:flex-start}
 .fi .ic{width:26px;height:26px;border-radius:8px;display:flex;align-items:center;justify-content:center;font-size:13px;flex:none;background:#161616}
 .fi .t{font-size:12px;color:#9ca3af;width:58px;flex:none;padding-top:4px}
 .fi .x{font-size:13.5px;padding-top:3px}
 .cl{font-size:14px;line-height:1.55}.cl .a{font-size:22px;font-weight:800;margin:2px 0 6px 0}
 #toasts{position:fixed;top:10px;right:10px;z-index:99;display:flex;flex-direction:column;gap:8px}
 .toast{background:#111827;border:1px solid #1f2937;border-left:5px solid #3b82f6;border-radius:12px;padding:10px 14px;min-width:260px;max-width:380px;
        box-shadow:0 8px 24px rgba(0,0,0,.5);font-size:13.5px;animation:tin .35s ease}
 @keyframes tin{from{transform:translateY(-10px);opacity:0}to{transform:none;opacity:1}}
 .plot{width:100%}
 @media (prefers-reduced-motion: reduce){*{animation:none !important;transition:none !important}}
</style>
<script src="__BASE__/plotly.js"></script>
<script>
(function(){
const BASE="__BASE__", GREEN="#22c55e", RED="#ef4444", AMBER="#f59e0b", BLUE="#3b82f6", GREY="#9ca3af", INK="#e5e7eb", PURPLE="#a78bfa";
const RM = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const $=id=>document.getElementById(id);
const LS="sa-ui-v1";
let UI={tf:1,min:{}}; try{Object.assign(UI,JSON.parse(localStorage.getItem(LS)||"{}"))}catch(e){}
function save(){try{localStorage.setItem(LS,JSON.stringify(UI))}catch(e){}}
let D=null, lastFetch=0, seen=null, expanded=new Set(), lastTradesKey="", lastFeedKey="", lastClaudeKey="", busy=false;

// ---------- formatting
const inr=x=>x==null?"-":Math.round(Math.abs(x)).toLocaleString("en-IN");
const rs=(x,sign)=>x==null?"-":(x<0?"-":(sign&&x>0?"+":""))+"₹"+inr(x);
const f2=x=>x==null?"-":(+x).toFixed(2);
const cls=x=>x==null?"flat":x>0?"up":x<0?"down":"flat";
const esc=s=>String(s==null?"":s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const hm=m=>String(Math.floor(m/60)).padStart(2,"0")+":"+String(m%60).padStart(2,"0");
const mins=t=>{if(!t)return null;const[h,m]=String(t).slice(0,5).split(":").map(Number);return h*60+m};

// ---------- animated numbers: count up / down, flash on change
function setNum(el,v,fmt,colourise){
  if(!el)return; const old=el._v; el._v=v;
  if(colourise) el.className=el.className.replace(/\b(up|down|flat)\b/g,"").trim()+" "+cls(v);
  if(old===undefined||old===null||v===null||v===undefined||RM||old===v){el.textContent=fmt(v);return}
  const card=el.closest(".kpi,.og>div,.dn")||el;
  card.classList.remove("flash-up","flash-down"); void card.offsetWidth; card.classList.add(v>old?"flash-up":"flash-down");
  const t0=performance.now(), dur=650;
  cancelAnimationFrame(el._raf);
  const step=t=>{const k=Math.min(1,(t-t0)/dur), e=1-Math.pow(1-k,3); el.textContent=fmt(old+(v-old)*e); if(k<1)el._raf=requestAnimationFrame(step)};
  el._raf=requestAnimationFrame(step);
}

// ---------- small SVGs
function spark(pts,w,h,colour,step){
  if(!pts||pts.length<2)return "";
  const xs=pts.map(p=>p[0]), ys=pts.map(p=>p[1]); let x0=Math.min(...xs),x1=Math.max(...xs),y0=Math.min(...ys),y1=Math.max(...ys);
  if(x1===x0)x1=x0+1; if(y1===y0){y1+=1;y0-=1}
  const X=x=>((x-x0)/(x1-x0)*(w-2)+1).toFixed(1), Y=y=>(h-1-(y-y0)/(y1-y0)*(h-2)).toFixed(1);
  let d=""; pts.forEach((p,i)=>{ if(i&&step) d+=` L${X(p[0])},${Y(pts[i-1][1])}`; d+=(i?" L":"M")+X(p[0])+","+Y(p[1]) });
  return `<svg class="spark" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}"><path d="${d}" fill="none" stroke="${colour}" stroke-width="1.8" stroke-linejoin="round"/></svg>`;
}
function ring(p){
  const r=17,c=2*Math.PI*r,v=p==null?0:Math.max(0,Math.min(100,p));
  const col=p==null?"#374151":p>=50?GREEN:AMBER;
  return `<svg class="ring" width="44" height="44" viewBox="0 0 44 44"><circle cx="22" cy="22" r="${r}" stroke="#222" stroke-width="5" fill="none"/>
   <circle cx="22" cy="22" r="${r}" stroke="${col}" stroke-width="5" fill="none" stroke-linecap="round" stroke-dasharray="${(c*v/100).toFixed(1)} ${c.toFixed(1)}" transform="rotate(-90 22 22)" style="transition:stroke-dasharray .6s"/></svg>`;
}
function premiumSvg(t,w,h){
  const path=(t.path||[]).map(p=>[mins(p[0]),p[1]]); if(path.length<1)return "";
  if(path.length===1)path.push([path[0][0]+1,path[0][1]]);
  const xs=path.map(p=>p[0]); let x0=Math.min(...xs),x1=Math.max(...xs); if(x1===x0)x1=x0+1;
  const lv=[...path.map(p=>p[1]),t.entry,t.target,t.initial_sl||t.sl,t.sl].filter(v=>v!=null);
  let y0=Math.min(...lv),y1=Math.max(...lv); const pad=(y1-y0)*.08||1; y0-=pad;y1+=pad;
  const X=x=>((x-x0)/(x1-x0)*(w-50)+2).toFixed(1), Y=y=>(h-2-(y-y0)/(y1-y0)*(h-4)).toFixed(1);
  let d=""; path.forEach((p,i)=>d+=(i?" L":"M")+X(p[0])+","+Y(p[1]));
  // stop as a step line
  const steps=[[x0,t.initial_sl||t.sl]].concat((t.sl_moves||[]).map(m=>[mins(m.time),m.to])); steps.push([x1,steps[steps.length-1][1]]);
  let s=""; steps.forEach((p,i)=>{ if(i) s+=` L${X(p[0])},${Y(steps[i-1][1])}`; s+=(i?" L":"M")+X(p[0])+","+Y(p[1]) });
  const line=(y,c,lbl)=>y==null?"":`<line x1="2" x2="${w-48}" y1="${Y(y)}" y2="${Y(y)}" stroke="${c}" stroke-dasharray="3 3" stroke-width="1"/><text x="${w-46}" y="${+Y(y)+4}" fill="${c}" font-size="10.5">${lbl} ${f2(y)}</text>`;
  const last=path[path.length-1][1], col=last>=t.entry?GREEN:RED;
  return `<svg width="100%" height="${h}" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">${line(t.target,GREEN,"tgt")}${line(t.entry,GREY,"entry")}
    <path d="${s}" fill="none" stroke="${RED}" stroke-width="1.6"/><path d="${d}" fill="none" stroke="${col}" stroke-width="2"/></svg>`;
}

// ---------- sections: minimise / expand (remembered in this browser)
document.querySelectorAll("section").forEach(sec=>{
  const k=sec.dataset.k, h=sec.querySelector("h3");
  const apply=()=>{sec.classList.toggle("min",!!UI.min[k]); h.querySelector(".tw").textContent=UI.min[k]?"▸":"▾"};
  apply();
  h.addEventListener("click",e=>{ if(e.target.tagName==="SELECT")return; UI.min[k]=!UI.min[k]; save(); apply(); resize(); if(!UI.min[k]) draw(true); });
});
const TFS=[1,2,3,5,10,15,30];
$("tf").innerHTML=TFS.map(v=>`<option value="${v}">${v} min</option>`).join("");
$("tf").value=UI.tf; $("tf").addEventListener("click",e=>e.stopPropagation());
$("tf").onchange=e=>{UI.tf=+e.target.value; save(); fetchNow()};

// ---------- iframe height follows the content
// Streamlit (1.4x+) gives the iframe height:100% and puts the fixed height on its element container, so the
// container must grow too, or the board spills over the History section below it.
function resize(){ try{ const fe=window.frameElement; if(fe){ const h=document.getElementById("sa").scrollHeight+12;
  fe.style.height=h+"px"; fe.setAttribute("height",h);
  const ct=fe.closest('[data-testid="stElementContainer"]');
  if(ct){ ct.style.height=h+"px"; ct.style.minHeight=h+"px"; ct.style.maxHeight="none"; ct.style.overflow="visible" } } }catch(e){} }
if(window.ResizeObserver) new ResizeObserver(resize).observe(document.getElementById("sa"));

// ---------- toasts (in the page itself when allowed, so they show wherever you scrolled)
function toast(html,colour){
  let host=null, doc=document;
  try{ if(window.parent && window.parent.document && window.parent!==window){ doc=window.parent.document; host=doc.getElementById("sa-toasts");
       if(!host){host=doc.createElement("div"); host.id="sa-toasts"; host.style.cssText="position:fixed;top:64px;right:18px;z-index:999999;display:flex;flex-direction:column;gap:8px;font:13.5px Inter,Segoe UI,Arial,sans-serif"; doc.body.appendChild(host)} } }catch(e){host=null; doc=document}
  if(!host){host=$("toasts"); doc=document}
  const t=doc.createElement("div");
  t.style.cssText=`background:#111827;color:#e5e7eb;border:1px solid #1f2937;border-left:5px solid ${colour};border-radius:12px;padding:10px 14px;min-width:260px;max-width:380px;box-shadow:0 8px 24px rgba(0,0,0,.5);`+(RM?"":"transition:opacity .4s,transform .4s;transform:translateY(-8px);opacity:0");
  t.innerHTML=html; host.appendChild(t);
  if(!RM) requestAnimationFrame(()=>{t.style.opacity="1";t.style.transform="none"});
  setTimeout(()=>{t.style.opacity="0"; setTimeout(()=>t.remove(),450)},6000);
}

// ---------- data
async function fetchNow(){
  if(busy)return; busy=true;
  try{
    const r=await fetch(`${BASE}/strategy.json?tf=${UI.tf}`,{cache:"no-store"}); const d=await r.json();
    if(!d||d.status==="stopped"){ showMsg("Start the desk (sidebar: ▶ Start) to see the session."); setBadge(false,"STOPPED"); }
    else if(d.status==="waiting"){ showMsg("Waiting for the first data of the session..."); }
    else if(d.error){ $("upd").textContent="Data error: "+d.error+" (keeping the last view)"; }
    else { lastFetch=Date.now(); onData(d); }
  }catch(e){ $("upd").textContent="Chart server not reachable (restart the app). Keeping the last view."; }
  busy=false;
}
function showMsg(t){ $("msg").textContent=t; $("msg").style.display="block"; $("content").style.display=D?"block":"none"; resize(); }
function setBadge(live,txt){ const b=$("badge"); b.className="badge "+(live?"live":"off"); $("badgeTxt").textContent=txt; }
function age(){
  if(!D||!D.updated_at){$("upd").textContent="";return}
  const a=Math.max(0,Math.round((Date.now()-Date.parse(D.updated_at))/1000));
  $("upd").textContent=`${D.source||""} · market time ${D.time} IST · last update ${a<120?a+"s":Math.round(a/60)+" min"} ago`;
}
setInterval(age,1000);

function evKey(e){return e.kind+"|"+e.id+"|"+e.time}
function onData(d){
  const first=!D; D=d; $("msg").style.display="none"; $("content").style.display="block";
  const live=d.live&&!d.closed&&d.running;
  setBadge(live, live?(String(d.source||"").startsWith("SIM")?"LIVE · SIMULATOR":"LIVE"):(d.running?"CLOSED":"STOPPED"));
  age();
  // toasts for new LIVE events only (never on the first load, never for a replay)
  const keys=new Set((d.feed||[]).map(evKey)), fresh=[];
  if(seen){ for(const e of (d.feed||[]).slice().reverse()) if(!seen.has(evKey(e)) && e.origin==="LIVE" && live && ["ENTRY","SL_MOVED","EXIT"].includes(e.kind)) fresh.push(e) }
  seen=keys;
  for(const e of fresh){
    const c=e.kind==="ENTRY"?BLUE:e.kind==="SL_MOVED"?AMBER:((e.net||0)>=0?GREEN:RED);
    toast(`<div style="font-size:11px;color:#9ca3af;letter-spacing:.06em">${e.kind.replace("_"," ")} · ${e.time}</div><div style="margin-top:2px">${esc(e.text)}</div>`,c);
  }
  draw(false, new Set(fresh.map(e=>e.id)));
}

// ---------- drawing
function draw(force, hlIds){
  if(!D)return; hlIds=hlIds||new Set();
  const K=D.kpi, ds=D.day_short;
  $("dnLbl").textContent="Day net · "+ds;
  setNum($("daynet"),K.net,v=>rs(v,true),true);
  $("dnSub").textContent=K.unrealised!=null?`open trade ${rs(K.unrealised,true)} (not in the day net)`:`${K.closed} closed trade${K.closed===1?"":"s"}`;
  $("kpiNote").textContent=`${ds} · sizing ${D.sizing?rs(D.sizing.band[0])+"–"+rs(D.sizing.band[1]):""} per trade`;
  kpis(K); openCard(); charts(force); table(hlIds); feed(); claude(); resize();
}
function kpiTile(id,icon,label){ return `<div class="kpi" id="k_${id}"><div class="l"><span class="ic">${icon}</span>${label}</div><div class="v" id="kv_${id}">-</div><div class="s" id="ks_${id}">&nbsp;</div><div id="kx_${id}"></div></div>` }
function kpis(K){
  const box=$("kpis");
  if(!box.dataset.built){ box.innerHTML=[["trades","🧾","Trades"],["win","🎯","Win rate"],["net","₹","Net P&L"],["cap","💼","Capital deployed"],["peak","📈","Peak capital in use"],["chg","🧮","Charges"],["r","⚖️","Average R"]].map(a=>kpiTile(...a)).join(""); box.dataset.built=1 }
  setNum($("kv_trades"),K.trades,v=>String(Math.round(v)));
  $("ks_trades").innerHTML=`<span class="up">${K.wins} won</span> · <span class="down">${K.losses} lost</span>${K.trades>K.closed?" · 1 open":""}`;
  setNum($("kv_win"),K.win_pct,v=>v==null?"-":Math.round(v)+"%"); $("kx_win").innerHTML=ring(K.win_pct);
  $("ks_win").textContent=K.closed?`of ${K.closed} closed`:"no closed trades yet";
  setNum($("kv_net"),K.net,v=>rs(v,true),true); $("kx_net").innerHTML=spark(D.paths.net,70,26,K.net>=0?GREEN:RED,true);
  $("ks_net").innerHTML=K.unrealised!=null?`open <span class="${cls(K.unrealised)}">${rs(K.unrealised,true)}</span>`:"after charges";
  setNum($("kv_cap"),K.capital,v=>rs(v)); $("ks_cap").textContent=D.sizing?`target ${rs(D.sizing.capital_per_trade)} ±${D.sizing.buffer_pct}%`:"";
  setNum($("kv_peak"),K.peak_capital,v=>rs(v)); $("kx_peak").innerHTML=spark(D.paths.capital,70,26,BLUE,true); $("ks_peak").textContent="at the same time";
  setNum($("kv_chg"),K.charges,v=>rs(v)); $("kx_chg").innerHTML=spark(D.paths.charges,70,26,AMBER,true); $("ks_chg").textContent="brokerage, STT, fees";
  setNum($("kv_r"),K.avg_r,v=>v==null?"-":(v>0?"+":"")+v.toFixed(2)+"R",true); $("ks_r").textContent="per closed trade";
}
function openCard(){
  const o=D.open, box=$("open");
  if(!o){ box.innerHTML=`<div class="mu" style="padding:6px 2px">No open trade${D.closed?" (session closed)":""}.</div>`; $("openNote").textContent=""; box._id=null; return }
  $("openNote").textContent=`since ${String(o.opened).slice(0,5)}`;
  if(box._id!==o.id){
    box._id=o.id;
    box.innerHTML=`<div class="ocard"><div>
      <div class="ot"><span class="chip ${o.side}">${o.side}</span> ${esc(o.option)} <span class="mu">· ${o.lots} × 65 = ${o.qty} · ${rs(o.capital)}${o.flag?" · "+esc(o.flag):""}</span></div>
      <div class="og"><div><div class="l">Live premium</div><div class="v" id="o_px">-</div></div>
        <div><div class="l">Unrealised</div><div class="v" id="o_pl">-</div></div>
        <div><div class="l">R now</div><div class="v" id="o_r">-</div></div></div>
      <div class="prog" id="o_prog"><div class="fill" id="o_fill"></div><div class="tick" id="o_te"></div><div class="tl" id="o_tel">entry</div><div class="tick" id="o_ts" style="background:${RED}"></div><div class="mk" id="o_mk"></div></div>
      <div class="pl"><span id="o_sl"></span><span id="o_tg"></span></div></div>
      <div id="o_spark"></div></div>`;
  }
  const px=o.now, lo=Math.min(o.initial_sl||o.sl,o.sl,o.entry), hi=Math.max(o.target,px||0), pos=v=>Math.max(0,Math.min(100,(v-lo)/(hi-lo)*100));
  setNum($("o_px"),px,v=>f2(v)); setNum($("o_pl"),o.net,v=>rs(v,true),true); setNum($("o_r"),o.r,v=>v==null?"-":(v>0?"+":"")+v.toFixed(2)+"R",true);
  const pe=pos(o.entry), pp=px==null?pe:pos(px), good=(px||o.entry)>=o.entry;
  const fill=$("o_fill"); fill.style.left=Math.min(pe,pp)+"%"; fill.style.width=Math.abs(pp-pe)+"%"; fill.style.background=good?GREEN:RED;
  $("o_te").style.left=pe+"%"; $("o_tel").style.left=pe+"%"; $("o_ts").style.left=pos(o.sl)+"%"; $("o_mk").style.left=`calc(${pp}% - 2px)`;
  $("o_sl").innerHTML=`<span class="down">SL ${f2(o.sl)}</span>${o.sl!==o.initial_sl?` (was ${f2(o.initial_sl)})`:""}`;
  $("o_tg").innerHTML=`<span class="up">target ${f2(o.target)}</span>`;
  $("o_spark").innerHTML=`<div class="mu" style="margin-bottom:2px">premium since entry · red step line = stop</div>`+premiumSvg(o,520,120);
}
const PCFG={displaylogo:false,responsive:true,modeBarButtonsToRemove:["lasso2d","select2d","autoScale2d"]};
function baseLayout(rev,extra){ return Object.assign({uirevision:rev,paper_bgcolor:"#0b0b0b",plot_bgcolor:"#0b0b0b",font:{family:"Inter,Segoe UI,Arial,sans-serif",size:12,color:INK},
  margin:{l:8,r:56,t:8,b:28},hoverlabel:{bgcolor:"#161616",font:{color:INK,size:12.5},bordercolor:"#333"},showlegend:false,
  xaxis:{gridcolor:"#161616",linecolor:"#2a2a2a",zeroline:false,tickfont:{color:GREY}},yaxis:{gridcolor:"#161616",linecolor:"#2a2a2a",zeroline:false,tickfont:{color:GREY},side:"right"}},extra||{}) }
function charts(force){
  if(typeof Plotly==="undefined")return;
  const C=D.candles, n=C.t.length;
  if(!UI.min.chart && n){
    const tr=[{type:"candlestick",x:C.t,open:C.o,high:C.h,low:C.l,close:C.c,name:"futures",increasing:{line:{color:GREEN,width:1},fillcolor:GREEN},decreasing:{line:{color:RED,width:1},fillcolor:RED},hoverinfo:"x+y"},
      {type:"scatter",mode:"lines",x:C.t,y:C.vwap,name:"VWAP",line:{color:PURPLE,width:1.6},hovertemplate:"VWAP %{y:,.1f}<extra></extra>"}];
    const en=D.marks.filter(m=>m.k==="entry"&&m.y!=null), ex=D.marks.filter(m=>m.k==="exit"&&m.y!=null);
    const res=id=>{const t=D.trades.find(t=>t.id===id); return t?t.net:null};
    tr.push({type:"scatter",mode:"markers",x:en.map(m=>m.x),y:en.map(m=>m.y),hovertext:en.map(m=>m.text),hoverinfo:"text",name:"entry",
      marker:{symbol:en.map(m=>m.side==="CE"?"triangle-up":"triangle-down"),size:15,color:en.map(m=>{const v=res(m.id);return v==null?BLUE:v>0?GREEN:RED}),line:{width:1.5,color:"#fff"}}});
    tr.push({type:"scatter",mode:"markers",x:ex.map(m=>m.x),y:ex.map(m=>m.y),hovertext:ex.map(m=>m.text),hoverinfo:"text",name:"exit",
      marker:{symbol:"circle",size:12,color:ex.map(m=>(m.net||0)>0?GREEN:RED),line:{width:1.5,color:"#fff"}}});
    const shapes=[], ann=[];
    if(D.or&&D.or[0]!=null&&D.or[1]!=null){ shapes.push({type:"rect",xref:"paper",yref:"y",x0:0,x1:1,y0:D.or[0],y1:D.or[1],fillcolor:"rgba(59,130,246,0.08)",line:{width:0},layer:"below"});
      for(const [y,l] of [[D.or[1],"OR high"],[D.or[0],"OR low"]]){ shapes.push({type:"line",xref:"paper",yref:"y",x0:0,x1:1,y0:y,y1:y,line:{color:"rgba(147,197,253,.55)",width:1,dash:"dot"}}); ann.push({xref:"paper",yref:"y",x:0,y,text:l+" "+Math.round(y).toLocaleString("en-IN"),showarrow:false,xanchor:"left",yanchor:"bottom",font:{size:10.5,color:"#93c5fd"}}) } }
    const o=D.open;
    if(o){ for(const [y,c,l,p] of [[o.sl_fut,RED,"SL",o.sl],[o.tgt_fut,GREEN,"target",o.target]]) if(y!=null){
      shapes.push({type:"line",xref:"paper",yref:"y",x0:0,x1:1,y0:y,y1:y,line:{color:c,width:1.4,dash:"dash"}});
      ann.push({xref:"paper",yref:"y",x:1,y,text:`${l} ≈ ${Math.round(y).toLocaleString("en-IN")} (premium ${f2(p)})`,showarrow:false,xanchor:"right",yanchor:"bottom",font:{size:11,color:c}}) } }
    Plotly.react($("chart"),tr,baseLayout("sa-session-"+UI.tf,{shapes,annotations:ann,hovermode:"closest",
      xaxis:{type:"category",rangeslider:{visible:false},nticks:12,gridcolor:"#161616",linecolor:"#2a2a2a",tickfont:{color:GREY}},
      yaxis:{side:"right",tickformat:",.0f",gridcolor:"#161616",linecolor:"#2a2a2a",tickfont:{color:GREY}}}),PCFG);
  }
  const T=D.trades, ticks=[];
  for(let m=555;m<=930;m+=30) ticks.push(m);
  const xax={range:[555,932],tickvals:ticks,ticktext:ticks.map(hm),gridcolor:"#161616",linecolor:"#2a2a2a",tickfont:{color:GREY},zeroline:false};
  if(!UI.min.timeline){
    const y=T.map((t,i)=>`${String(t.opened).slice(0,5)} ${t.option}`);
    const base=T.map(t=>mins(t.opened)), len=T.map(t=>Math.max(1,(t.closed?mins(t.closed):D.now_min)-mins(t.opened)));
    Plotly.react($("timeline"),[{type:"bar",orientation:"h",y,base,x:len,
      marker:{color:T.map(t=>!t.closed?BLUE:(t.net||0)>0?GREEN:RED),opacity:.9,line:{width:0}},
      text:T.map(t=>`${t.option} ${rs(t.net,true)}`),textposition:"auto",insidetextanchor:"start",textfont:{size:11.5,color:"#fff"},
      hovertext:T.map(t=>`<b>${t.option}</b> ${String(t.opened).slice(0,5)}–${t.closed?String(t.closed).slice(0,5):"open"}<br>${t.status} · net <b>${rs(t.net,true)}</b>${t.r!=null?" · "+t.r+"R":""}`),hoverinfo:"text"}],
      baseLayout("sa-timeline",{xaxis:xax,yaxis:{autorange:"reversed",showticklabels:false,gridcolor:"#161616"},margin:{l:8,r:8,t:6,b:26},bargap:.35,
      shapes:[{type:"line",x0:D.now_min,x1:D.now_min,yref:"paper",y0:0,y1:1,line:{color:"#4b5563",width:1,dash:"dot"}}]}),PCFG);
  }
  if(!UI.min.cum){
    const p=D.paths.net, last=p.length?p[p.length-1][1]:0, col=last>=0?GREEN:RED;
    const tr=[{type:"scatter",mode:"lines",x:p.map(q=>q[0]),y:p.map(q=>q[1]),line:{shape:"hv",color:col,width:2.4},fill:"tozeroy",
      fillcolor:last>=0?"rgba(34,197,94,.12)":"rgba(239,68,68,.12)",hovertext:p.map(q=>`${hm(q[0])} · cumulative ${rs(q[1],true)}`),hoverinfo:"text"}];
    if(D.kpi.unrealised!=null&&p.length){ const q=p[p.length-1]; tr.push({type:"scatter",mode:"lines+markers",x:[q[0],q[0]],y:[q[1],q[1]+D.kpi.unrealised],
      line:{color:BLUE,width:1.5,dash:"dot"},marker:{size:[0,8],color:BLUE},hovertext:["",`incl. open trade ${rs(q[1]+D.kpi.unrealised,true)}`],hoverinfo:"text"}) }
    Plotly.react($("cum"),tr,baseLayout("sa-cum",{xaxis:xax,yaxis:{side:"right",tickprefix:"₹",tickformat:",.0f",gridcolor:"#161616",zeroline:true,zerolinecolor:"#333",tickfont:{color:GREY}},margin:{l:8,r:60,t:6,b:26}}),PCFG);
  }
}
function chip(c,t){return `<span class="chip ${c}">${esc(t)}</span>`}
const EXL={TARGET:"Target",STOPPED:"Stop",SQUARED_OFF:"Square-off",OPEN:"Open"};
function table(hlIds){
  const T=D.trades, box=$("trades");
  if(!T.length){ box.innerHTML=`<div class="mu" style="padding:6px 2px">No trades yet on ${D.day_short}.</div>`; lastTradesKey=""; return }
  const key=JSON.stringify(T.map(t=>[t.id,t.status,t.sl,t.now,t.net,t.exit]))+[...expanded].join(",");
  if(key===lastTradesKey && !hlIds.size) return; lastTradesKey=key;
  const H=["Opened","Closed","Option","","Lots","Qty","Capital","Entry","SL","Target","Exit","Exit reason","Gross","Charges","Net","R","Claude","Origin"];
  const N=new Set([4,5,6,7,8,9,10,12,13,14,15]);
  let h=`<div class="tw-wrap"><table class="tt"><thead><tr>${H.map((x,i)=>`<th class="${N.has(i)?"n":""}">${x}</th>`).join("")}</tr></thead><tbody>`;
  for(const t of T){
    const st=t.closed?t.status:"OPEN", res=t.closed?((t.net||0)>0?"win":"loss"):"";
    h+=`<tr class="r ${res} ${hlIds.has(t.id)?"hl":""}" data-id="${esc(t.id)}"><td>${String(t.opened).slice(0,5)}</td><td>${t.closed?String(t.closed).slice(0,5):"-"}</td>
      <td><b>${esc(t.option)}</b></td><td>${chip(t.side,t.side)}</td><td class="n">${t.lots||0}</td><td class="n">${t.qty||0}</td><td class="n">${rs(t.capital)}</td>
      <td class="n">${f2(t.entry)}</td><td class="n">${f2(t.sl)}</td><td class="n">${f2(t.target)}</td><td class="n">${t.exit!=null?f2(t.exit):(t.now!=null?`<span class="mu">${f2(t.now)}</span>`:"-")}</td>
      <td>${chip(st,EXL[st]||st)}${t.flag?" "+chip("",t.flag):""}</td><td class="n ${cls(t.gross)}">${rs(t.gross,true)}</td><td class="n">${rs(t.charges)}</td>
      <td class="n ${cls(t.net)}"><b>${rs(t.net,true)}</b></td><td class="n ${cls(t.r)}">${t.r==null?"-":(t.r>0?"+":"")+t.r.toFixed(2)}</td>
      <td>${chip(t.claude,t.claude)}</td><td>${chip(t.origin,t.origin)}</td></tr>`;
    if(expanded.has(t.id)) h+=`<tr class="det"><td colspan="${H.length}">${detail(t)}</td></tr>`;
  }
  box.innerHTML=h+"</tbody></table></div>";
  box.querySelectorAll("tr.r").forEach(tr=>tr.onclick=()=>{const id=tr.dataset.id; expanded.has(id)?expanded.delete(id):expanded.add(id); lastTradesKey=""; table(new Set()); resize()});
}
function detail(t){
  const moves=(t.sl_moves||[]).map(m=>`<li>${String(m.time).slice(0,5)} · ${f2(m.from)} → <b>${f2(m.to)}</b> <span class="mu">${esc(m.note)}</span></li>`).join("");
  return `<div class="det-grid"><div>
    <div><b>${esc(t.option)}</b> · delta ${t.delta!=null?(+t.delta).toFixed(2):"-"} · IV ${t.iv!=null?t.iv+"%":"-"} · ${t.conf!=null?t.conf+" confirmations":"Claude idea"} · futures ${t.fut_entry!=null?Math.round(t.fut_entry).toLocaleString("en-IN"):"-"} → ${t.fut_exit!=null?Math.round(t.fut_exit).toLocaleString("en-IN"):"-"}</div>
    <div class="mu" style="margin-top:6px">Why</div><ul>${(t.reasons||[]).map(r=>`<li>${esc(r)}</li>`).join("")}</ul>
    <div class="mu" style="margin-top:6px">Stop loss</div><ul><li>initial ${f2(t.initial_sl)}</li>${moves}</ul>
    <div class="mu" style="margin-top:6px">Best / worst premium: <span class="up">${f2(t.max)}</span> / <span class="down">${f2(t.min)}</span></div>
    ${t.claude!=="off"?`<div class="mu" style="margin-top:6px">Claude: ${chip(t.claude,t.claude)} ${esc(t.claude_reason||"")}</div>`:""}
   </div><div><div class="mu">premium · red step line = stop</div>${premiumSvg(t,460,150)}</div></div>`;
}
const ICON={ENTRY:["▲",BLUE],SL_MOVED:["↗",AMBER],EXIT:["■",GREEN],SKIPPED:["⦸",GREY],CLAUDE_VIEW:["✦",PURPLE]};
function feed(){
  const F=D.feed||[], key=JSON.stringify(F.map(evKey)); if(key===lastFeedKey)return; lastFeedKey=key;
  if(!F.length){ $("feed").innerHTML=`<div class="mu" style="padding:6px 2px">No alerts yet on ${D.day_short}.</div>`; return }
  $("feed").innerHTML=`<div class="feed">`+F.map(e=>{ let [ic,c]=ICON[e.kind]||["•",GREY]; if(e.kind==="EXIT")c=(e.net||0)>=0?GREEN:RED;
    return `<div class="fi"><div class="t">${String(e.time).slice(0,8)}</div><div class="ic" style="color:${c};border:1px solid ${c}33">${ic}</div><div class="x">${esc(e.text)}${e.origin==="REPLAY"?" "+chip("REPLAY","replay"):""}</div></div>`}).join("")+`</div>`;
}
function claude(){
  const v=D.claude, key=JSON.stringify(v); if(key===lastClaudeKey)return; lastClaudeKey=key;
  if(!v){ $("claude").innerHTML=`<div class="mu" style="padding:6px 2px">Claude is off, or hasn't been asked yet. Tick <b>Claude reviews setups</b> in the sidebar and Restart. Claude and alerts are always off while a session is rebuilt.</div>`; return }
  const conf=String(v.confidence||"-").toUpperCase(), cc=conf==="HIGH"?"TARGET":conf==="MEDIUM"?"SQUARED_OFF":conf==="LOW"?"STOPPED":"";
  $("claude").innerHTML=`<div class="cl"><div class="mu">${esc(v.time)} · ${esc(v.why_asked)}</div>
    <div class="a">${esc(v.action)} ${esc(v.strike||"")} ${esc(v.side||"")}</div>
    <div>${chip(cc,"confidence "+conf)} ${v.accepted?chip("accepted","accepted"):chip("vetoed","not taken: "+(v.verdict||""))}</div>
    <div style="margin-top:8px">${esc(v.reasoning||"")}</div>
    ${v.trigger?`<div class="mu" style="margin-top:6px"><b>Trigger:</b> ${esc(v.trigger)}</div>`:""}${v.risks?`<div class="mu"><b>Risks:</b> ${esc(v.risks)}</div>`:""}</div>`;
}
fetchNow(); setInterval(()=>{ if(!document.hidden) fetchNow() },2500);
window.addEventListener("resize",()=>{ if(D) draw(true) });
})();
</script>
"""


def live_html(base=None, hide=()):
    """The board's HTML. hide: section keys (kpis, open, chart, timeline, cum, trades, feed, claude) not shown;
    a two-up row with one section hidden lets the other take the full width."""
    html = LIVE_HTML.replace("__BASE__", base if base is not None else f"http://127.0.0.1:{PORT}")
    if hide:
        css = "".join(f'section[data-k="{k}"]{{display:none !important}}'
                      f'.two:has(> section[data-k="{k}"]){{grid-template-columns:1fr}}' for k in hide)
        html = html.replace("<style>", f"<style>{css}", 1)
    return html


# ============================================================================================ Part B helpers
def _st():
    return st


def _kpi(label, value, sub=None, colour=None, extra=""):
    style = f" style='color:{colour}'" if colour else ""
    return (f"<div class='sa-kpi'><div class='l'>{label}</div><div class='v'{style}>{value}</div>"
            f"<div class='s'>{sub if sub else '&nbsp;'}</div>{extra}</div>")


def _kpis(items):
    _st().markdown("<div class='sa-kpis'>" + "".join(items) + "</div>", unsafe_allow_html=True)


def _ring(p, size=40):
    r = size / 2 - 5
    c = 2 * 3.14159 * r
    v = 0 if p is None else max(0, min(100, p))
    col = "#374151" if p is None else GREEN if p >= 50 else AMBER
    h = size / 2
    return (f"<svg width='{size}' height='{size}' style='position:absolute;right:12px;top:12px'>"
            f"<circle cx='{h}' cy='{h}' r='{r}' stroke='#222' stroke-width='5' fill='none'/>"
            f"<circle cx='{h}' cy='{h}' r='{r}' stroke='{col}' stroke-width='5' fill='none' stroke-linecap='round' "
            f"stroke-dasharray='{c * v / 100:.1f} {c:.1f}' transform='rotate(-90 {h} {h})'/></svg>")


def _pc(x):
    return GREEN if (x or 0) > 0 else RED if (x or 0) < 0 else None


def _show(fig, key, **kw):
    st = _st()
    fig.update_layout(uirevision=key)
    cfg = {"displaylogo": False, "modeBarButtonsToRemove": ["lasso2d", "select2d"]}
    try:
        return st.plotly_chart(fig, width="stretch", config=cfg, key=key, **kw)
    except TypeError:
        return st.plotly_chart(fig, use_container_width=True, config=cfg, key=key, **kw)


def _dataframe(df, **kw):
    st = _st()
    try:
        return st.dataframe(df, hide_index=True, width="stretch", **kw)
    except TypeError:
        return st.dataframe(df, hide_index=True, use_container_width=True, **kw)


def _download(label, data, name, mime, key):
    st = _st()
    try:
        st.download_button(label, data, file_name=name, mime=mime, key=key, width="stretch")
    except TypeError:
        st.download_button(label, data, file_name=name, mime=mime, key=key, use_container_width=True)


def _money_fmt(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "-"
    if f != f:
        return "-"
    return rs(f, sign=True) if f else "₹0"


def _plain_money(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "-"
    return "-" if f != f else rs(f)


def _tint_rows(df, col="Net P&L"):
    def tint(row):
        v = row.get(col)
        try:
            v = float(v)
        except (TypeError, ValueError):
            v = 0
        c = "background-color:rgba(34,197,94,.10)" if v > 0 else "background-color:rgba(239,68,68,.11)" if v < 0 else ""
        if str(row.iloc[0]).startswith("TOTAL"):
            c = "background-color:#111827;font-weight:800"
        return [c] * len(row)
    return df.style.apply(tint, axis=1)


# ============================================================================================ cached loads
def _journal_mtime(data_dir, source):
    try:
        return os.path.getmtime(SH.paths(data_dir, source)["journal"])
    except OSError:
        return 0.0


def _ensure(data_dir, source):
    """Archive finished days (once per journal change, cheap otherwise)."""
    st = _st()
    now = SH._now_ist()
    key = (data_dir, source, _journal_mtime(data_dir, source), str(now.date()), now.time() >= SH.DAY_CLOSE)
    done = st.session_state.setdefault("_sa_ensured", {})
    if key not in done:
        SH.ensure_archives(data_dir, source)
        done[key] = True


def _load(data_dir, source):
    """All archives, cached on the archives' modification time (like history_store.history_mtime)."""
    return _load_cached(data_dir, source, SH.history_mtime(data_dir, source))


@st.cache_data(show_spinner=False, max_entries=8)
def _load_cached(data_dir, source, mtime):
    return SH.load_all(data_dir, source)


@st.cache_data(show_spinner=False, max_entries=16)
def _day_records_cached(data_dir, source, day, mtime):
    return {r["id"]: r for r in SH.final_trades([(None, x) for x in SH.load_journal_day(data_dir, source, day)])}


def _day_records(data_dir, source, day):
    """Final journal record per trade of a day (premium path, SL moves) for the trade cards."""
    return _day_records_cached(data_dir, source, day, SH.history_mtime(data_dir, source))


@st.cache_data(show_spinner=False, max_entries=16)
def _day_xlsx(data_dir, source, day, mtime):
    return SH.day_excel(data_dir, source, day)


# ============================================================================================ render
def market_note(s, status, today=None):
    """The grey 'Market closed' note, or None while live."""
    if not s:
        return None
    if status in ("live", "simulating"):
        return None
    day = s.get("session_date") or str(s.get("time_ist", ""))[:10]
    if status in ("closed", "offline") or SC.market_closed(s, today):
        return (f"Market closed: showing the last session ({short_date(day)}), rebuilt from saved data. "
                f"Claude and alerts are off during the rebuild.")
    return f"Desk {status or 'stopped'}: showing the last published state of {short_date(day)}."


def render(s, status="stopped", running=False, data_dir=None, sim_running=False, today=None):
    """The whole tab. s = the collector's latest state (or None)."""
    import collapse as CL
    import history_view
    st = _st()
    data_dir = data_dir or P.DATA_DIR
    history_view.inject_css()                 # shared heading / collapsible-block styles
    st.markdown(CSS, unsafe_allow_html=True)

    # ------------------------------------------------------------------ Part A: current session
    day = (s or {}).get("session_date") or (str((s or {}).get("time_ist", ""))[:10] or None)
    title = f"Session: {long_date(day)}" if day else "Session: no data yet"
    st.markdown(f"<div class='sa-title'>{title}<small>Engine A · option buying · paper trades</small></div>",
                unsafe_allow_html=True)
    note = market_note(s, status, today)
    if note:
        st.markdown(f"<div class='sa-closed'>{note}</div>", unsafe_allow_html=True)
    if CL.header("strat_open_live", "Live session board",
                 "updates in place every 2.5 s · KPIs, open trade, chart, timeline, trades, alerts, Claude"):
        import streamlit.components.v1 as components
        if not s and not running:
            st.info("Press **▶ Start** in the sidebar to see the session live. The history below works without it.")
        components.html(live_html(), height=1500, scrolling=False)

    # ------------------------------------------------------------------ Part B: history and analysis
    render_history(data_dir, sim_running=sim_running)


def _range_for(quick, days, today):
    """(start, end) "YYYY-MM-DD" for a quick chip."""
    if not days:
        return None, None
    last = max(days)
    if quick == "Last 5 days":
        ds = sorted(days)[-5:]
        return ds[0], ds[-1]
    if quick == "This week":
        mon = today - timedelta(days=today.weekday())
        return str(mon), str(today)
    if quick == "This month":
        return str(today.replace(day=1)), str(today)
    return min(days), last


def render_history(data_dir, sim_running=False):
    import collapse as CL
    st = _st()
    keys = BLOCKS[1:]
    CL.heading("History and analysis", "every finished day of Engine A's paper trades · LIVE (Upstox) by default",
               keys, "strat")
    sim = st.toggle("Simulator data (kept separate, never mixed with live)", key="sa_sim", value=False)
    source = "SIM" if sim else "LIVE"
    if sim_running and not sim:
        st.caption("The Simulator is running: switch the toggle above to see Simulator history.")
    _ensure(data_dir, source)
    data = _load(data_dir, source)
    all_days = [d["date"] for d in data["days"]]
    if not all_days:
        st.info(f"No finished {'Simulator' if sim else 'live'} days archived yet. A day is archived after the "
                f"15:20 square-off (or on the next start).")
        return
    today = SH._now_ist().date()

    # ---- filters bar
    if st.session_state.get("_sa_day_req"):
        st.session_state["sa_day"] = date.fromisoformat(st.session_state.pop("_sa_day_req"))
    c1, c2, c3 = st.columns([3.2, 2.4, 1.6])
    with c1:
        if hasattr(st, "pills"):
            quick = st.pills("Range", QUICK, default="All", key="sa_quick", selection_mode="single") or "All"
        else:
            quick = st.radio("Range", QUICK, index=3, key="sa_quick", horizontal=True)
    lo_d, hi_d = date.fromisoformat(min(all_days)), date.fromisoformat(max(all_days))
    with c2:
        if quick == "Custom":
            rng = st.date_input("Date range", value=(lo_d, hi_d), key="sa_range", format="YYYY-MM-DD")
            rng = list(rng) if isinstance(rng, (list, tuple)) else [rng]
            start, end = str(rng[0]), str(rng[-1])
        else:
            start, end = _range_for(quick, all_days, today)
            st.markdown(f"<div class='sa-muted' style='padding-top:30px'>{short_date(start)} to {short_date(end)}</div>",
                        unsafe_allow_html=True)
    with c3:
        if "sa_day" not in st.session_state or not isinstance(st.session_state["sa_day"], date):
            st.session_state["sa_day"] = hi_d
        picked = st.date_input("Day", key="sa_day", format="YYYY-MM-DD")
    f1, f2, f3, f4 = st.columns(4)
    with f1:
        sides = st.multiselect("CE / PE", ["CE", "PE"], default=["CE", "PE"], key="sa_side")
    with f2:
        exits = st.multiselect("Exit reason", list(EXIT_LABELS), default=list(EXIT_LABELS), key="sa_exit",
                               format_func=EXIT_LABELS.get)
    with f3:
        verdicts = st.multiselect("Claude verdict", ["accepted", "rules-only"], default=["accepted", "rules-only"],
                                  key="sa_verdict")
    with f4:
        origins = st.multiselect("Origin", ["LIVE", "REPLAY"], default=["LIVE"], key="sa_origin",
                                 help="LIVE = seen while the market was open. REPLAY = rebuilt after a restart "
                                      "(no Claude), only for minutes with no live record.")
    flt = dict(sides=sides or ["none"], exits=exits or ["none"], verdicts=verdicts or ["none"],
               origins=origins or ["none"])
    trades = SH.apply_filters(data["trades"], start, end, **flt)
    summ = SH.daily_summaries(data["days"], trades, start, end)
    a = SH.analytics(trades, summ)

    # ---- range KPIs
    if CL.header("strat_open_kpis", "Range results", f"{short_date(start)} – {short_date(end)} · {a['trades']} trade{'' if a['trades'] == 1 else 's'} · "
                                                      f"net {rs(a['net'], True)}"):
        pf = a["profit_factor"]
        bd, wd = a["best_day"], a["worst_day"]
        _kpis([
            _kpi("Total net", rs(a["net"], True), f"after {rs(a['charges'])} charges", _pc(a["net"])),
            _kpi("Win rate", "-" if a["win_pct"] is None else f"{a['win_pct']:.0f}%",
                 f"{a['wins']} won · {a['losses']} lost", extra=_ring(a["win_pct"])),
            _kpi("Profit factor", "-" if pf is None else ("∞" if pf == float("inf") else f"{pf:.2f}"),
                 "gross wins ÷ gross losses"),
            _kpi("Expectancy", rs(a["expectancy"], True) if a["expectancy"] is not None else "-",
                 f"{a['expectancy_r']:+.2f}R per trade" if a["expectancy_r"] is not None else "per trade",
                 _pc(a["expectancy"])),
            _kpi("Max drawdown", rs(a["max_drawdown"], True), "from the running peak", RED if a["max_drawdown"] < 0 else None),
            _kpi("Best day", rs(bd["net"], True) if bd else "-", short_date(bd["date"]) if bd else "", GREEN if bd else None),
            _kpi("Worst day", rs(wd["net"], True) if wd else "-", short_date(wd["date"]) if wd else "", _pc(wd["net"]) if wd else None),
            _kpi("Trades", f"{a['trades']}", f"{a['days']} days · streaks {a['longest_win_streak']}W / "
                                             f"{a['longest_loss_streak']}L"),
        ])

    # ---- calendar
    if CL.header("strat_open_calendar", "Calendar", "daily net P&L · click a day to open it below"):
        fig = SC.calendar_figure(summ)
        ev = None
        try:
            ev = _show(fig, f"sa_cal_{source}", on_select="rerun", selection_mode="points")
        except TypeError:
            _show(fig, f"sa_cal_{source}")
        try:
            pts = (ev or {}).get("selection", {}).get("points", []) if isinstance(ev, dict) else \
                (ev.selection.points if ev is not None else [])
        except AttributeError:
            pts = []
        if pts:
            cd = pts[0].get("customdata")
            cd = cd[0] if isinstance(cd, (list, tuple)) else cd
            if cd and st.session_state.get("_sa_cal_last") != cd:
                st.session_state["_sa_cal_last"] = cd
                st.session_state["_sa_day_req"] = cd
                try:
                    st.rerun(scope="fragment")
                except Exception:
                    st.rerun()

    # ---- all days
    if CL.header("strat_open_days", "All days", f"{len(summ)} days in range"):
        import pandas as pd
        rows = [SH.daily_table_row(x) for x in summ] + ([SH.totals_row(summ)] if summ else [])
        df = pd.DataFrame(rows)
        money = ["Capital deployed", "Peak capital", "Gross P&L", "Charges", "Net P&L"]
        sty = _tint_rows(df).format({**{c: _plain_money for c in money}, "Net P&L": _money_fmt,
                                     "Gross P&L": _money_fmt, "Win %": "{:.0f}%", "Return %": "{:+.2f}%",
                                     "Average R": "{:+.2f}"}, na_rep="-")
        _dataframe(sty, height=min(38 * len(df) + 40, 520))

    # ---- day detail
    day = str(picked) if picked else max(all_days)
    if CL.header("strat_open_day", f"Day detail · {short_date(day)}", "pick a day above, or click the calendar"):
        _day_detail(data_dir, source, day, data, flt)

    # ---- analysis charts
    if CL.header("strat_open_analysis", "Analysis", "equity, daily bars, R multiples, outcomes, hours, CE vs PE, "
                                                    "exits, Claude"):
        if not trades:
            st.caption("No trades match the filters.")
        else:
            _analysis(a, summ, trades, source)

    # ---- downloads
    if CL.header("strat_open_downloads", "Downloads", "Excel and CSV · never includes your Upstox login"):
        names = SH.file_names(source, day, start, end)
        d1, d2, d3 = st.columns(3)
        with d1:
            if day in all_days:
                _download("⬇ This day (Excel)", _day_xlsx(data_dir, source, day, SH.history_mtime(data_dir, source)),
                          names["day"],
                          "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", f"sa_dl_day_{source}")
            else:
                st.caption("No archive for the picked day.")
        with d2:
            _download("⬇ Range (Excel)", SH.range_excel(summ, trades), names["range"],
                      "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", f"sa_dl_range_{source}")
        with d3:
            _download("⬇ Range trades (CSV)", SH.trades_csv(trades), names["csv"], "text/csv", f"sa_dl_csv_{source}")


def _day_detail(data_dir, source, day, data, flt):
    import pandas as pd
    st = _st()
    meta = next((d for d in data["days"] if d["date"] == day), None)
    if meta is None:
        st.info(f"No archive for {short_date(day)} (not a session day, not finished yet, or before the history "
                f"start date).")
        return
    trades = SH.apply_filters([t for t in data["trades"] if t["date"] == day], **flt)
    s = SH.summarize(day, trades, meta.get("skipped_list") or [], (meta.get("claude") or {}).get("views", 0))
    s["text"] = SH.text_summary(s)
    _kpis([
        _kpi("Net P&L", rs(s["net"], True), f"gross {rs(s['gross'], True)} · charges {rs(s['charges'])}", _pc(s["net"])),
        _kpi("Trades", str(s["trades"]), f"{s['ce']} CE · {s['pe']} PE"),
        _kpi("Win rate", "-" if s["win_pct"] is None else f"{s['win_pct']:.0f}%", f"{s['wins']} won · {s['losses']} lost",
             extra=_ring(s["win_pct"])),
        _kpi("Capital deployed", rs(s["capital_deployed"]), f"peak {rs(s['peak_capital'])} at once"),
        _kpi("Average R", "-" if s["avg_r"] is None else f"{s['avg_r']:+.2f}R",
             f"return {s['return_pct']:+.2f}%" if s.get("return_pct") is not None else ""),
        _kpi("Claude", f"{s['claude']['accepted']} / {s['claude']['vetoed']}", "accepted / vetoed"),
    ])
    st.markdown(f"<div class='sa-summary'>{s['text']}</div>", unsafe_allow_html=True)
    if trades:
        cols = ["opened", "closed", "option", "side", "lots", "qty", "capital_used", "entry", "sl", "target",
                "exit_price", "exit_reason", "gross", "charges", "net", "r_multiple", "claude_verdict", "origin"]
        df = pd.DataFrame([{c: t.get(c) for c in cols} for t in trades]).rename(columns=SH.LABELS)
        df["Exit reason"] = df["Exit reason"].map(lambda v: EXIT_LABELS.get(v, v))
        sty = _tint_rows(df).format({"Capital used": _plain_money, "Gross P&L": _money_fmt, "Charges": _plain_money,
                                     "Net P&L": _money_fmt, "Entry": "{:.2f}", "SL": "{:.2f}", "Target": "{:.2f}",
                                     "Exit price": "{:.2f}", "R multiple": "{:+.2f}", "Lots": "{:.0f}",
                                     "Qty": "{:.0f}"}, na_rep="-")
        ev = None
        try:
            ev = _dataframe(sty, key=f"sa_daytbl_{source}_{day}", on_select="rerun", selection_mode="single-row")
        except TypeError:
            _dataframe(sty)
        try:
            sel = ev.selection.rows if ev is not None else []
        except AttributeError:
            sel = (ev or {}).get("selection", {}).get("rows", []) if isinstance(ev, dict) else []
        if sel:
            _trade_card(data_dir, source, day, trades[sel[0]])
        else:
            st.caption("Select a row for the trade's card (reasons, stop moves, Claude, premium chart).")
    else:
        st.caption("No trades match the filters on this day.")
    sk = meta.get("skipped_list") or []
    if sk:
        st.caption(f"Skipped signals: " + "; ".join(f"{x.get('time', '')[:5]} {x.get('option')}: {x.get('reason')}"
                                                    for x in sk[:8]) + (" …" if len(sk) > 8 else ""))
    candles = SH.day_candles(data_dir, source, day, trades[0].get("session") if trades else None)
    if candles or trades:
        tf = st.select_slider("Day chart candles (minutes)", [1, 3, 5, 15], value=5, key="sa_day_tf")
        _show(SC.session_figure(candles, trades, tf=tf, height=440), f"sa_daychart_{source}")
        if not candles:
            st.caption("No saved minute data for this day: trades only.")


def _trade_card(data_dir, source, day, t):
    st = _st()
    rec = _day_records(data_dir, source, day).get(t.get("id")) or {}
    reasons = rec.get("reasons") or str(t.get("reasons") or "").split(" | ")
    moves = rec.get("sl_moves") or []
    c = rec.get("claude") or {}
    html = (f"<div class='sa-card'><b style='font-size:17px'>{t.get('option')}</b> "
            f"<span class='sa-chip'>{t.get('side')}</span><span class='sa-chip'>{EXIT_LABELS.get(t.get('exit_reason'), t.get('exit_reason'))}</span>"
            f"<span class='sa-chip'>{t.get('origin')}</span> "
            f"<span style='color:{_pc(t.get('net')) or INK};font-weight:800;font-size:17px'>{rs(t.get('net'), True)}</span>"
            f"<div class='sa-muted' style='margin-top:4px'>{t.get('opened')} → {t.get('closed') or 'open'} · "
            f"{int(t.get('lots') or 0)} lots × 65 = {int(t.get('qty') or 0)} · capital {rs(t.get('capital_used'))} · "
            f"delta {t.get('delta')} · IV {t.get('iv')}% · futures {t.get('fut_entry')} → {t.get('fut_exit')}</div>"
            "<div style='margin-top:8px'><b>Why</b><ul>" + "".join(f"<li>{r}</li>" for r in reasons if r) + "</ul></div>"
            f"<div><b>Stop loss</b>: initial {t.get('initial_sl')}" +
            "".join(f" → {m.get('to')} <span class='sa-muted'>({str(m.get('time'))[:5]})</span>" for m in moves) +
            f"</div><div class='sa-muted'>Best / worst premium {t.get('max_premium')} / {t.get('min_premium')}</div>"
            + (f"<div style='margin-top:6px'><b>Claude</b>: {c.get('verdict')} {c.get('confidence') or ''} — "
               f"{c.get('reasoning') or ''}</div>" if c.get("verdict") not in (None, "off") else "")
            + "</div>")
    st.markdown(html, unsafe_allow_html=True)
    if rec.get("premium_path"):
        _show(SC.premium_figure(rec), f"sa_prem_{source}")


def _analysis(a, summ, trades, source):
    st = _st()
    st.markdown("<div class='hx-h'>Equity curve (net, trade by trade) and drawdown</div>", unsafe_allow_html=True)
    _show(SC.equity_figure(a["equity"]), f"sa_eq_{source}")
    pairs = [
        ("Daily net P&L", lambda: SC.daily_bars_figure(summ), "daily"),
        ("R-multiple distribution", lambda: SC.r_histogram_figure(trades), "rhist"),
        ("Win / loss / square-off", lambda: SC.outcome_donut_figure(trades), "donut"),
        ("Net P&L by entry hour", lambda: SC.group_bars_figure(a["by_hour"]), "hour"),
        ("CE vs PE", lambda: SC.side_by_side_figure(a["by_side"]), "side"),
        ("Results by exit reason", lambda: SC.group_bars_figure(a["by_exit"], label=lambda k: EXIT_LABELS.get(k, k)),
         "exit"),
        ("Claude-accepted vs rules-only", lambda: SC.side_by_side_figure(
            a["by_claude"], label=lambda k: "Claude accepted" if k == "accepted" else "Rules only"), "claude"),
        ("Net P&L by number of confirmations", lambda: SC.group_bars_figure(
            a["by_confirmations"], label=lambda k: "Claude idea" if k is None else f"{k} confirmations"), "conf"),
    ]
    for i in range(0, len(pairs), 2):
        cols = st.columns(2)
        for col, (title, fn, key) in zip(cols, pairs[i:i + 2]):
            with col:
                st.markdown(f"<div class='hx-h'>{title}</div>", unsafe_allow_html=True)
                _show(fn(), f"sa_{key}_{source}")
    st.caption(f"Average win {rs(a['avg_win'], True)} · average loss {rs(a['avg_loss'], True)} · longest streaks "
               f"{a['longest_win_streak']} wins / {a['longest_loss_streak']} losses. Win = net P&L after charges > 0.")
