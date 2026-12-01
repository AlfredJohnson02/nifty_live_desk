# Prompt to paste into Claude Code (in the nifty_live_desk folder)

First, copy `triggers.py`, `test_triggers.py` and `STRATEGIES.md` into `C:\Users\alfsj\PycharmProjects\nifty_live_desk\`. Then open Claude Code in that folder and paste everything below the line.

---

Add a new **"Trade Triggers"** view to this Streamlit Live Desk using the engine in `triggers.py`. Read `STRATEGIES.md` first: it defines 10 five-minute strategies, the trade card, and the futures/spot basis handling. Don't change the strategy rules in `triggers.py`. Your job is the wiring, the data mapping and the UI.

## 1. Run the engine every day, automatically

- In the background collector (the loop that polls Upstox about every 2 seconds), create **one** `TriggerEngine(journal_path="data/trade_triggers.jsonl")`. It resets itself each new day.
- On **every** poll, build a `triggers.Snapshot` and call `engine.on_snapshot(snapshot)`. The engine:
  - updates the basis on every call
  - manages the open trade (stop, Target 1, trail, Target 2, square-off) on every call
  - evaluates the 10 strategies only when a new 5-minute bar has closed
- It must work for both data sources: Upstox (live) and the Simulator.
- Store the engine's `signals`, `active` and `levels_table(snapshot)` in the shared state that the page reads (`state.py` / `data/live_state.json`), the same way the other views get their data.

## 2. Map our data into the engine (see the dataclasses in triggers.py)

**Bars:**
- `Snapshot.bars` = **closed 5-minute Nifty FUTURES candles** for today, oldest first, **excluding the candle still forming**.
- Each `Bar` needs `t` (candle start time, India time), `o`, `h`, `l`, `c`, `v`, plus `delta` (estimated buy − sell volume) and `cvd` (cumulative delta at the candle close) from our order-flow module.
- If we keep 1-minute order-flow bars, `triggers.resample_to_5min()` converts them.

**Prices and levels:**
- `fut` = latest futures price. `spot` = latest Nifty spot.
- `vwap`, `poc`, `vah`, `val` = our session values, **in futures terms**.
- `fut_expiry` = the futures contract expiry datetime, for the basis sanity check.

**Previous day** (`prev_high`, `prev_low`, `prev_close`, `prev_vah`, `prev_val`), in futures terms:
- Fetch once at start-up from the Upstox historical candle API (previous trading day, 1-minute futures candles), and compute the value area with our existing volume-profile code.
- If this fails, leave them `None`. Strategy S6 and those levels are then simply skipped.

**Option chain:** `chain = ChainContext(...)` in **spot** terms:
- `call_wall` / `put_wall` = strikes with the largest call and put OI.
- `max_pain`, `pcr`, `is_expiry` (today is the options expiry date).
- `pcr_chg_15m` and `oi_shift_15m`: keep a 15-minute rolling history of chain snapshots to compute them. `oi_shift_15m` = (put OI change − call OI change) at ATM ±3 strikes over the last 15 minutes.
- `quotes[(strike, "CE"|"PE")] = OptionQuote(...)` with `ltp`, `bid`, `ask`, `delta`, `theta` (per day), `iv` (percent), `oi`, `oi_chg_15m` (OI change at that strike over 15 minutes).
- **Where Upstox returns IV = 0 or delta = ±1.00** on in-the-money strikes (expiry day), fill them from our own Black-Scholes in `greeks.py`, or leave `iv=0` so the engine skips that strike.

**Opening range:** if the app starts after 09:15, **backfill today's futures candles from 09:15** with the Upstox intraday candle API at start-up. That way the opening range, VWAP and the strategies have the full day.

## 3. The "Trade Triggers" view (a new tab beside Overview / Order flow / Option chain / Trades & Claude)

1. **Basis strip** at the top: "Futures 26,084 | Spot 25,964 | Basis +120 (smoothed)". Show `engine.basis.warning` in amber if present.
2. **Active trade card**, if any: `engine.trade_card(engine.active)` laid out as a card with large numbers for Entry, Stop loss, Target 1, Target 2. Show the live estimated premium (`engine.premium_now(sig, fut)`), the current trailing stop, and the status (ACTIVE / T1_HIT).
3. **Today's triggers table**, newest first: time, strategy, CE/PE, option, entry, stop, T1, T2, score, status, exit reason, result in points. Click a row to show its full `trade_card()`.
   - Colours: green for CE / long, red for PE / short, grey for SKIPPED.
4. **Key levels table**: `engine.levels_table(snapshot)`, showing each level in **futures and spot** with its distance from price.
5. **Price chart**: on the existing 5-minute futures chart, draw the converted call wall, put wall and max pain as horizontal lines (labelled e.g. "Call wall 26000 (fut 26,120)"). Mark each trigger with an arrow on its candle, and draw the active trade's entry, stop, T1 and T2 lines.
6. **"Taken" / "Skipped" buttons** on each trigger, recorded in the journal as paper trades. No real orders.
7. A popup or toast when a new trigger appears. Optionally, call our existing `alerts.py` from the engine's `on_signal` callback (email/Telegram), respecting `ALERTS_DRY_RUN`.

## 4. Testing

- Run `python test_triggers.py`. It must print "OK: replay finished, S1 and S3 fired."
- Run the Simulator for a full day and confirm triggers appear in the new view with consistent numbers: the card's futures, spot and premium levels must match.
- Add a small unit test that the basis conversion is right: call wall 26,000 with basis +120 → futures 26,120.
- Don't break the existing views. Keep the change in new files where possible (for example `views/triggers_view.py`) plus minimal edits to the collector and app.

## 5. Settings in the sidebar (optional)

Show `TriggerConfig` values that are safe to change: R:R targets (default 2 and 3), max trades per day, last entry time, expiry-day cut-off, minimum score to show a trigger (default 0, i.e. show all). Keep everything else at the defaults.
