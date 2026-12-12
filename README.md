# Nifty Options Live Desk (v0.6)

A separate, standalone project. It does not use or change your old `nifty_options_assistant` folder.

One Streamlit page that collects live Upstox data in the background, analyses the option chain and the
estimated volume footprint, and shows what to buy (or why to wait). You place every order yourself.

---

## 1. Install (once)
1. Python 3.10+ installed (tick "Add Python to PATH" when installing).
2. Extract the zip, e.g. to `C:\Users\alfsj\PycharmProjects\nifty_live_desk`
3. Double-click `run_live_desk.bat`
   - First time only: creates `.venv` and installs the packages in requirements.txt (1-2 min)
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
4. Data source **Upstox (live)**, Data feed **WebSocket** (default) → **▶ Start**. The header turns LIVE and the
   page state updates every ~2 s; the order flow is built from every streamed futures update (section 4a).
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

## 4a. Live data: Upstox WebSocket (Market Data Feed V3)
`ws_feed.py` opens ONE WebSocket (a normal account allows 2) to the official V3 feed: it calls
`GET /v3/feed/market-data-feed/authorize`, connects to the returned `wss://` URL and decodes the protobuf messages
(`MarketDataFeedV3.proto`, compiled module from the official `upstox-python-sdk`).

| Instrument | Mode | Used for |
|---|---|---|
| Nifty current-month futures (same contract as before) | full | LTP, last traded qty, volume today, 5-level depth, total buy/sell qty, OI |
| NIFTY 50 index | ltpc | spot |
| current-expiry options, ATM ±10 strikes, CE + PE (42 keys) | full | bid/ask, depth, volume, OI, Greeks, IV (full mode carries Greeks) |

- The option window re-centres when spot moves more than 2 strikes from the subscribed ATM (subscribe the new
  strikes, unsubscribe the old ones, same connection).
- The collector keeps its ~2 s loop and builds the same event for the engines from the streamed state. Option
  fields the stream lacks (previous-day OI, previous close, PCR, strikes beyond ±10) come from one REST option-chain
  call at startup and every 5 minutes.
- **Order flow**: every futures update goes to `OrderFlow.on_tick()`. Volume = change in volume traded today; it is a
  BUY at/above the previous best ask, a SELL at/below the previous best bid, tick rule in between. Bars built this
  way are saved with `source = ws` in `data/footprint_<date>.csv` (polled bars: `rest`, candle estimates:
  `estimated`). The order-book imbalance uses the real depth (total buy/sell qty and top-5 levels).
- **Raw ticks**: every futures and option update is saved to `data/ticks/<YYYY-MM-DD>/<instrument>.parquet`
  (NIFTY_FUT, NIFTY_<strike>_<CE|PE>; written every 45 s and at Stop). Columns: exch_time (last trade time),
  feed_time, recv_time, instrument_key, ltp, ltq, vtt (volume today), bid, ask, bid_qty, ask_qty, tbq, tsq, oi, iv,
  delta, theta, gamma, vega. Read one with `ws_feed.read_ticks(path)` (pandas).
- **Reliability**: reconnects with backoff 1, 2, 5, 10, 30 s, with a fresh authorize every time, then re-subscribes.
  No futures update for 10 s during market hours → red **Feed stale** badge, the desk polls REST while the
  WebSocket keeps retrying, and switches back by itself when updates return. An expired token (401) stops the
  retries: "Log in to Upstox again". Stop / Restart unsubscribes, closes the socket and writes the tick files.
- The restart catch-up (`resume.py`) is unchanged: 1-minute candles from REST. Minutes saved while the WebSocket
  was live keep their tick-based order flow (`source` ws in futures_1m.csv and the footprint CSV).
- The first live run saves a few real messages to `tests/fixtures/upstox_v3/live_*.bin` for the decoding tests.

**Check it live (09:15-09:20 IST):** the status strip shows `Feed: WebSocket · N updates/s · last futures update
0.xs ago` (a few to tens of updates per second is normal; the age should stay under ~2 s). The **Collector log**
shows `WebSocket connected: futures + 42 options (full), NIFTY 50 (ltpc)`, then one line per mode listing the
fields received, e.g. `WebSocket futures update (full mode, NIFTY_FUT): fullFeed.marketFF: ltpc{...}
marketLevel{bidAskQuote[5]...} ... | present: OI, 5-level depth, total buy/sell qty` and the same for an option with
`Greeks, IV` present, and `WebSocket delivering: order flow from every futures update`. After a minute,
`data/footprint_<date>.csv` rows end in `ws`; after ~45 s, `data/ticks/<date>/` has parquet files.

## Sidebar
- **Data source** can be switched any time: pick it and press **⟳ Restart** (or ■ Stop, then ▶ Start)
- **Data feed** (Upstox): **WebSocket** (default, REST as automatic fallback) or **REST polling** (the old ~2 s
  option chain + futures quote poll). Press **⟳ Restart** after changing it.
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

Files written in this folder: `.upstox_token`, `data/` (live_state.json, footprint CSVs, `ticks/` raw WebSocket
ticks, and for Engine A:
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
- Red **Feed stale** badge → the WebSocket stopped delivering; the desk is on REST polling and keeps reconnecting
  (see "WebSocket dropped ... reconnecting" in the Collector log). It returns to WebSocket by itself.
- "Log in to Upstox again" → the token expired (401); log in from the sidebar and press ⟳ Restart.

## Caveats
- Order flow is estimated: from every streamed futures update (WebSocket) or from 1-2 s snapshots (REST), never
  from exchange buy/sell flags. Use it to confirm.
- Rule-based tool, not financial advice. Paper trade first.
