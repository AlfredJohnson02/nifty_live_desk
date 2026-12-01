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
- **Trades & Claude**: today's trades, alerts, Claude's latest view

## Sidebar
- **Data source** can be switched any time: pick it and press **⟳ Restart** (or ■ Stop, then ▶ Start)
- **Auto-refresh the page every 1-30 minutes** (data is still collected every ~2 s in the background;
  **🔄 Refresh now** redraws immediately)
- **Candle timeframe** 1, 2, 3, 5, 10, 15 or 30 minutes (charts and footprint)

## Settings
`config.py`: lot size 65, max 3 trades, stop after 2 losses, no entries after 14:45, square off 15:15.
Files written in this folder: `.upstox_token`, `data/` (live_state.json, footprint CSVs).

## Troubleshooting
- "Set UPSTOX_API_KEY..." in the sidebar → keys not set, or the terminal wasn't reopened after `setx`.
- "No Upstox token for today" → do the daily login (section 4).
- 401 / token errors → log in again; the token is from a previous day.
- Page stuck "Collecting the first data" → wait ~10 s (instrument list download); check **Collector log**.
- Stale warning (> 30 s) → network or Upstox down; press Stop, then Start.

## Caveats
- Order flow is estimated from 1-2 s snapshots, not exchange buy/sell flags. Use it to confirm.
- Rule-based tool, not financial advice. Paper trade first.
