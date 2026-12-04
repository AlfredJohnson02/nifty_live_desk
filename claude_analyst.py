"""Claude as the market analyst.

The program watches every tick. When the rules see a setup (or every N minutes when flat), it sends a compact
market summary to Claude and asks for a trade view in JSON. Claude's answer is then checked against the
hard risk rules in code before any alert goes out.

Backends:
  "claude_code"  -> runs the Claude Code CLI (`claude -p`) installed on your PC and logged in with your
                    Claude Pro account. No API key needed; uses your Pro usage limits.
  "api"          -> Anthropic API with ANTHROPIC_API_KEY (billed separately, per use).
"""
import paths as P
import json
import os
import re
import shutil
import subprocess
from datetime import datetime

import analytics as A

SYSTEM = (
    "You are a disciplined intraday analyst for Nifty 50 index options. The trader only BUYS options "
    "(calls or puts), holds 10-60 minutes, takes at most 3 trades a day, and places every order manually. "
    "Judge the setup from open interest (writing vs unwinding, walls, PCR, max pain), VWAP, volume, "
    "order-book imbalance and depth, Greeks/IV/theta, and recent 1-minute price action. "
    "An 'order_flow' block (futures delta, CVD, POC, imbalances, absorption, divergence) is ESTIMATED from "
    "snapshots: use it to confirm or doubt a move, never as the only reason to trade. "
    "Use the market profile (day type, open type, IB, value area and its migration, single prints, poor "
    "highs/lows) to decide whether breakouts or fades are favoured today. "
    "Prefer WAIT unless several signals agree; on expiry day or with very high IV demand a stronger case. "
    "Reply with ONE JSON object only, no prose outside it, with keys: "
    '"action" ("BUY" or "WAIT"), "side" ("CE"/"PE"/null), "strike" (int/null), "entry" (premium/null), '
    '"sl" (premium/null), "target" (premium/null), "trigger" (Nifty condition to act on, string), '
    '"confidence" ("LOW"/"MEDIUM"/"HIGH"), "reasoning" (max 60 words), "risks" (max 30 words).'
)


def market_summary(strat, ev, reason, rule_plan=None, cfg=None) -> dict:
    """Compact snapshot of everything the program knows, for Claude."""
    ch: A.Chain = ev["chain"]
    step = cfg.strike_step
    atm = ch.atm(step)
    near = []
    for k in range(atm - 4 * step, atm + 4 * step + 1, step):
        legs = ch.strikes.get(k, {})
        row = {"strike": k}
        for s in ("CE", "PE"):
            l = legs.get(s)
            if not l:
                continue
            row[s] = {"ltp": l.ltp, "bid": l.bid, "ask": l.ask, "oi": l.oi, "doi": l.doi,
                      "iv": round(l.iv * 100, 1) if l.iv and l.iv < 3 else l.iv,
                      "delta": round(l.delta, 2) if l.delta is not None else None,
                      "theta": round(l.theta, 1) if l.theta is not None else None,
                      "buy_qty": l.buy_qty, "sell_qty": l.sell_qty}
        near.append(row)
    bars = [{"t": b.start, "o": round(b.o, 1), "h": round(b.h, 1), "l": round(b.l, 1), "c": round(b.c, 1),
             "v": round(b.v)} for b in strat.fut.candles[-20:]]
    s = {
        "time_ist": ev["ts"].strftime("%Y-%m-%d %H:%M:%S"),
        "why_asked": reason,
        "spot": round(ev["spot"], 1), "futures": round(ev["fut"], 1),
        "vwap": round(strat.fut.vwap, 1) if strat.fut.vwap else None,
        "opening_range": [strat.or_low, strat.or_high],
        "futures_buy_sell_qty_ratio": round(strat.fut_imbalance, 2) if strat.fut_imbalance else None,
        "pcr": round(A.pcr(ch), 2) if A.pcr(ch) else None,
        "max_pain": A.max_pain(ch),
        "call_oi_walls": A.oi_walls(ch, "CE", 4), "put_oi_walls": A.oi_walls(ch, "PE", 4),
        "oi_shift_atm3_put_minus_call": A.oi_shift_near_atm(ch, 3, step),
        "chain_near_atm": near,
        "last_20_one_min_bars_futures": bars,
        "order_flow": strat.flow.summary() if getattr(strat, "flow", None) else None,
        "market_profile": _profile_summary(strat),
        "trades_today": [{"symbol": t.symbol, "status": t.status, "entry": t.entry, "exit": t.exit_price}
                         for t in strat.trades],
        "risk_rules": {"max_trades": cfg.max_trades_per_day, "stop_after_losses": cfg.stop_after_losses,
                       "sl_pct_range": [cfg.min_sl_pct, cfg.max_sl_pct], "min_reward_risk": 1.5,
                       "no_entries_after": cfg.no_new_entries_after},
    }
    if rule_plan:
        s["rules_engine_signal"] = {"direction": rule_plan.direction, "strike": rule_plan.strike,
                                    "side": rule_plan.side, "entry": rule_plan.entry, "sl": rule_plan.sl,
                                    "target": rule_plan.target, "reasons": rule_plan.reasons}
    return s


def _profile_summary(strat):
    """Market Profile summary (SPOT levels) if the collector attached one; never breaks the request."""
    mp = getattr(strat, "profile", None)
    try:
        return mp.summary() if mp is not None else None
    except Exception as e:
        return {"error": str(e)}


def claude_command():
    """Full path to the Claude Code program. Windows needs the real path (claude.exe), not the PowerShell alias."""
    c = os.getenv("CLAUDE_CMD", "").strip().strip('"')
    if c:
        return [c] if os.path.exists(c) else c.split()
    for name in ("claude", "claude.exe", "claude.cmd"):
        p = shutil.which(name)
        if p:
            return [p]
    home = os.path.expanduser("~")
    for p in (os.path.join(home, ".local", "bin", "claude.exe"),
              os.path.join(os.getenv("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Links", "claude.exe"),
              os.path.join(os.getenv("APPDATA", ""), "npm", "claude.cmd")):
        if p and os.path.exists(p):
            return [p]
    return ["claude"]


def _extract_json(text: str):
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        return None


class ClaudeAnalyst:
    def __init__(self, backend="claude_code", model=None, timeout=120, log_path=P.root("claude_log.jsonl")):
        self.backend, self.model, self.timeout, self.log_path = backend, model, timeout, log_path
        self.calls = 0

    def ask(self, summary: dict) -> dict:
        prompt = ("Market snapshot (JSON):\n" + json.dumps(summary, default=str) +
                  "\n\nGive your trade view as the JSON object described.")
        self.calls += 1
        started = datetime.now()
        try:
            text = self._call_cli(prompt) if self.backend == "claude_code" else self._call_api(prompt)
            view = _extract_json(text) or {"action": "WAIT", "reasoning": "unparseable reply", "raw": text[:300]}
        except Exception as e:
            view = {"action": "WAIT", "reasoning": f"Claude unavailable: {e}", "error": True}
        view["_seconds"] = round((datetime.now() - started).total_seconds(), 1)
        with open(self.log_path, "a") as f:                      # every view is logged for later scoring
            f.write(json.dumps({"summary": summary, "view": view}, default=str) + "\n")
        return view

    def _call_cli(self, prompt):
        cmd = claude_command() + [
            "-p", "--output-format", "json", "--tools", "", "--system-prompt", SYSTEM]
        if self.model:
            cmd += ["--model", self.model]
        r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=self.timeout)
        if r.returncode != 0:
            raise RuntimeError((r.stderr or r.stdout)[-300:])
        out = json.loads(r.stdout)
        if out.get("is_error"):
            raise RuntimeError(str(out.get("result"))[:300])       # e.g. usage limit reached
        return out.get("result", "")

    def _call_api(self, prompt):
        import anthropic                                          # pip install anthropic
        client = anthropic.Anthropic()
        msg = client.messages.create(model=self.model or os.getenv("CLAUDE_MODEL", "claude-sonnet-4-5"),
                                     max_tokens=600, system=SYSTEM,
                                     messages=[{"role": "user", "content": prompt}])
        return "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")


def validate(view: dict, chain: A.Chain, cfg) -> (bool, str):
    """Hard risk rules Claude cannot override."""
    if view.get("action") != "BUY":
        return False, "Claude says WAIT"
    side, k = view.get("side"), view.get("strike")
    try:
        entry, sl, tgt = float(view["entry"]), float(view["sl"]), float(view["target"])
    except (KeyError, TypeError, ValueError):
        return False, "missing entry/SL/target"
    leg = chain.strikes.get(int(k) if k else -1, {}).get(side)
    if not leg or leg.ltp is None:
        return False, f"{k} {side} not in the live chain"
    if abs(entry - leg.ltp) > 0.15 * leg.ltp:
        return False, f"entry {entry} too far from live price {leg.ltp}"
    risk = entry - sl
    if not (cfg.min_sl_pct * entry * 0.99 <= risk <= cfg.max_sl_pct * entry * 1.01):
        return False, f"stop {risk / entry:.0%} of premium outside {cfg.min_sl_pct:.0%}-{cfg.max_sl_pct:.0%}"
    if (tgt - entry) < 1.5 * risk:
        return False, "reward below 1.5x risk"
    if view.get("confidence") == "LOW":
        return False, "confidence LOW"
    return True, "ok"
