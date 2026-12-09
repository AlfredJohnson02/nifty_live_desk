# Nifty Options Live Desk (v0.6)

A separate, standalone project. It does not use or change your old `nifty_options_assistant` folder.

One Streamlit page that collects live Upstox data in the background, analyses the option chain and the
estimated volume footprint, and shows what to buy (or why to wait). You place every order yourself.

---

## 1. Install (once)
1. Python 3.10+ installed (tick "Add Python to PATH" when installing).
2. Extract the zip, e.g. to `C:\Users\alfsj\PycharmProjects\nifty_live_desk`
3. Double-click `run_live_desk.bat`
   - First time only: creates `.venv` and installs streamlit, plotly, pandas (1-2 min)
   - Your browser opens http://localhost:8501

Manual alternative (PowerShell):
```
cd C:\Users\alfsj\PycharmProjects\nifty_live_desk
pip install -r requirements.txt
streamlit run app.py
```

## 2. Test first (any day, no login)
Sidebar → **Simulator (practice)** → speed 30 → **▶ Start**. A synthetic day plays fast so you can check every section.
Tests: `python -m pytest -q` and `python test_triggers.py`.

## 3. Upstox API setup (once — skip if already done for the old project)
1. Upstox → Developer Apps (account.upstox.com/developer/apps) → **New App**.
2. Redirect URL: `http://127.0.0.1:5000/callback` (must match exactly).
3. Copy the **API Key** and **API Secret**. Never paste the secret into a chat, email or screenshot.
4. PowerShell (once), then close and reopen the terminal:
   ```
   setx UPSTOX_API_KEY "your_api_key"
   setx UPSTOX_API_SECRET "your_api_secret"
   ```
   If you used a different redirect URL: `setx UPSTOX_REDIRECT_URI "your_url"`.

The keys set for the old project are Windows-wide, so this project picks them up too.

## 4. Every trading day (09:15-15:30 IST)
1. Double-click `run_live_desk.bat`.
2. Sidebar → **🔑 Log in to Upstox** → click the link → sign in to Upstox.
3. The browser lands on `http://127.0.0.1:5000/callback?code=...` and shows "can't connect" — that is normal.
   Copy that whole address, paste it in the box, press **Save token**.
4. Data source **Upstox (live)** → **▶ Start**. The header turns LIVE and updates every ~2 s.
5. Optional: tick **Claude reviews setups** (needs Claude Code installed and logged in, as in the old project).

Tokens expire every morning, so step 2-3 is daily. Outside market hours it shows one snapshot every 30 s.

## 5. Optional — view on your phone (same home Wi-Fi)
```
.venv\Scripts\python.exe -m streamlit run app.py --server.address 0.0.0.0
```
Open `http://<PC's IPv4 from ipconfig>:8501` on the phone. Allow Python through Windows Firewall if asked.

---

## Page layout (white theme)
Four views at the top right; key numbers and the current suggestion stay on every view.
- **Overview**: suggestion card (entry, SL, target, risk/lot, confirmations), entry checklist, top 3 calls and puts,
  price chart with VWAP / opening range / POC / value area and the volume profile
- **Order flow & footprint**: candle delta, CVD, session POC, value area, divergence; price + profile + delta/CVD chart; footprint grid
- **Option chain**: support/resistance walls, OI shift, chain table (OI shaded by size), OI and change-in-OI, IV smile
- **Trades & Claude** (Engine A, `strategy.py`; option buying, paper trades only). See below.

## Trades & Claude tab (Engine A)
**Part A, current session.** Heading `Session: Friday, 4 December 2026` (the session's India date, never the PC
clock); after hours a grey note says the last session is shown, rebuilt from saved data (Claude and alerts off).
Below it, one self-updating board (no page reruns, so zoom / expanded rows stay): pulsing LIVE / CLOSED badge with
"last update Xs ago", the day's net in large green / red, KPI tiles (trades, win-rate ring, net, capital deployed,
peak capital in use, charges, average R), the open trade card (lots × 65, capital, live premium, unrealised ₹ and R,
a stop-to-target progress bar, premium sparkline with the stop's steps), the session chart (candles, VWAP, opening
range, ▲▼ entries, ● exits, the open trade's SL / target), a trade timeline, cumulative net P&L, the trades table
(click a row for its card) and an alerts / activity feed with Claude's latest view. Numbers count and flash when they
change; toasts on live entries / stop moves / exits (never for a replay). Respects "reduce motion".
**Part B, history and analysis.** Filters (quick ranges, date range, day, CE/PE, exit reason, Claude verdict,
origin: LIVE only by default; Simulator data behind its own toggle), range KPIs (net, win rate, profit factor,
expectancy, max drawdown, best / worst day), a calendar heatmap (click a day), the all-days table with totals, day
detail (KPIs, plain-English summary, trades with cards, session chart), analysis charts (equity + drawdown, daily
bars, R histogram, win / loss / square-off donut, by entry hour, CE vs PE, by exit reason, Claude vs rules-only,
by confirmations) and downloads (day Excel, range Excel, CSV). Every block can be minimised (remembered).

## Sidebar
- **Data source** can be switched any time: pick it and press **⟳ Restart** (or ■ Stop, then ▶ Start)
- **Auto-refresh the page every 1-30 minutes** (data is still collected every ~2 s in the background;
  **🔄 Refresh now** redraws immediately)
- **Candle timeframe** 1, 2, 3, 5, 10, 15 or 30 minutes (charts and footprint)

## Settings
`config.py`: lot size 65, max 3 trades, stop after 2 losses, no entries after 14:45, square off 15:15
(TESTING_MODE, on by default: no limits, entries until 15:00, square off 15:20).

Engine A paper sizing (`StrategyConfig`, also in the sidebar under **Trades & Claude: capital per trade**):

| Setting | Default | Meaning |
|---|---|---|
| `capital_per_trade` | 50000 | Target rupees per trade |
| `capital_buffer_pct` | 10 | Band around the target (5 or 10): with 10, ₹45,000 to ₹55,000 |
| `allow_one_lot_over_cap` | False | 1 lot above the band: skip (False) or take 1 lot, flagged (True) |

Lots = floor(upper ÷ (premium × 65)); below the lower limit is taken but flagged. Net = gross − estimated charges
(`triggers.estimate_charges`). Sizing never changes Engine A's entries, stops, 1:2 target or exits.

Files written in this folder: `.upstox_token`, `data/` (live_state.json, footprint CSVs, and for Engine A:
`strategy_journal.jsonl` / `strategy_journal_SIM.jsonl` — every ENTRY, SL_MOVED, EXIT, SKIPPED and CLAUDE_VIEW with
origin LIVE or REPLAY, live records always win over a replay — and the per-day archives
`strategy_history/<date>/` / `strategy_history_SIM/<date>/` with trades.csv, summary.json, journal.jsonl).
`reset_history.py` backs these up and removes them with the rest of the history.

## Troubleshooting
- "Set UPSTOX_API_KEY..." in the sidebar → keys not set, or the terminal wasn't reopened after `setx`.
- "No Upstox token for today" → do the daily login (section 4).
- 401 / token errors → log in again; the token is from a previous day.
- Page stuck "Collecting the first data" → wait ~10 s (instrument list download); check **Collector log**.
- Stale warning (> 30 s) → network or Upstox down; press Stop, then Start.

## Caveats
- Order flow is estimated from 1-2 s snapshots, not exchange buy/sell flags. Use it to confirm.
- Rule-based tool, not financial advice. Paper trade first.
