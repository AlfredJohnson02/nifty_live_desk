# Trade Triggers: 11 five-minute setups for buying Nifty options

These rules act only on **closed 5-minute Nifty futures candles**. The tab runs them as an **automatic paper-trading test** (section 7): every signal is taken at the breakout, up to the daily limits, sized to about ₹50,000, and exits only at the stop loss, the 1:2 target or the 15:20 square-off. The day's outcome is shown in rupees. No orders are placed. It's a rule-based tool, not financial advice.

**S3 (failed breakout) is switched off** (`disabled_strategies = ("S3",)`). Its code is kept, its old journal rows are untouched, and the scoreboard lists it as "S3 Failed breakout: disabled".

## 1. The futures vs spot gap (basis)

| Price world | Used for |
|---|---|
| **Futures** | Price chart, VWAP, POC, value area, footprint, opening range |
| **Spot** | Option strikes, OI walls (call and put walls), max pain, **market profile (TPO) levels** |

Futures trade above spot by the **basis**: about **+110 to +120 points** for the December contract on 1 Dec 2026.

**How the engine handles it:**

- **Live basis:** it measures `basis = futures − spot` on every poll, smoothed so a single odd tick can't distort it.
- **Both values for every level:** an OI wall at spot 26,000 becomes **26,120 on the futures chart**. That's exactly where price reversed on 1 Dec.
- **Strike choice:** strikes are picked from **spot**, by delta. Stop and target levels are measured in **futures points**.
- **Same distance, different numbers:** points moved are the same in both worlds, since the basis barely changes intraday. Only the level numbers differ.
- **Every card shows both**, for example `entry 26,108 | 25,988`.
- **Basis check:** if the basis differs from its fair value (carry cost to the futures expiry) by more than 75 points, the card warns "check the futures contract (wrong month?) or stale data".

## 2. The trade card

```
10:20  S5 VWAP reclaim/loss  ->  BUY PUT (PE)   score 85/100   [EXITED]
  Option     : NIFTY 26000 PE  (delta -0.53)
  Entry      : Rs 194.72   (ask at the signal close)
  Stop loss  : Rs 175.25   (risk Rs 19.47 = 10%)
  Target 1:2 : Rs 233.66
  Size       : 4 lots x 65 = qty 260, capital Rs 50,627
  Nifty levels (futures | spot, basis +120):
     entry 26,084 | 25,964    stop 26,121 | 26,001    target 26,010 | 25,890
  Exit       : 11:07 TARGET 1:2 at Rs 233.66 (fut 26,008)
  P&L        : gross Rs +10,124 - charges Rs 156 = NET Rs +9,969   (+2.00R, +19.7% on capital)
```

| Line | Rule |
|---|---|
| **Option** | CE for long, PE for short. The strike with delta closest to **0.55** (0.45–0.68 allowed), spread ≤ 1.5%. Strikes with IV = 0 (an Upstox expiry quirk) are skipped. |
| **Entry** | Filled automatically at the option's **ask** when the signal candle closes (the breakout), plus `slippage_points` (default 0). In a catch-up replay the option's 1-minute close is used, marked **≈**. |
| **Stop loss** | The strategy's structural stop (futures points) × delta, kept between **10% and 30%** of the premium. Risk R = entry − stop. |
| **Target (1:2)** | Entry + **2 × R** (`rr_t1 = 2.0`). |
| **Size** | Lot size **65**. Lots whose cost is closest to ₹50,000 without going above ₹60,000; see section 7. |
| **Futures/spot levels** | Calculated from the premium plan (premium move = delta × points), so every number on the card matches. |

Target 2, moving the stop to entry, the trailing stop and the time stop are **off** (`use_t2`, `use_breakeven`, `use_trailing`, `use_time_stop` = False). T2 is not shown while `use_t2` is off.

## 3. The 11 strategies

| # | Name | When | Trigger, on a closed 5-min candle | Stop (futures) |
|---|---|---|---|---|
| S1 | **Opening range breakout** | 09:30–11:00 | Close beyond the 09:15–09:30 high or low (+5 points), with: previous close inside the range, body ≥ 50% of the candle, volume ≥ 1.5× the 10-candle average, delta ≥ 20% of volume in the trade direction, correct side of VWAP | Other end of the breakout candle ± 8 |
| S2 | **Opening range retest** | 09:40–12:00 | Range broke in the last 6 candles; this candle comes back to the broken edge (within 12 points), holds, and closes away with delta | Broken edge ± 13 |
| S3 | **Failed breakout / rejection** (**disabled**) | Any time | Price poked more than 5 points beyond a resistance (VAH, range high, previous high or VAH, **call wall in futures terms**) and this candle closes back inside, red, with sell delta. Mirror at supports, including the **put wall**. | Beyond the poke extreme ± 8 |
| S4 | **VWAP pullback** (trend days) | Any time | 6 of the last 8 closes on one side of VWAP and CVD trending the same way; candle tags VWAP and closes back in the trend direction | VWAP ± 15 |
| S5 | **VWAP reclaim or loss** | Any time | 4 or more closes on one side of VWAP, then 2 closes on the other side with delta and CVD turning | The 2-candle extreme ± 8 |
| S6 | **Value-area return** (80% rule) | Any time | The day opened outside **yesterday's** value area, and 2 consecutive closes are back inside. The target is the opposite edge of yesterday's value area. | 2-candle extreme ± 8 |
| S7 | **OI wall break** (writer squeeze) | Any time | Close beyond the **call wall in futures terms**, while call OI at that strike **falls over 15 minutes** (writers covering), with a strong candle and delta → CE. Mirror at the put wall → PE. | Wall ∓ 18 |
| S8 | **CVD divergence at a level** | Any time | At a support, price makes a new 8-candle low but CVD doesn't, and the candle closes in its upper half → CE. Mirror at resistance. | Candle extreme ± 8 |
| S9 | **Absorption at a level** | Any time | At a support or VWAP/POC: delta ≤ −30% of volume (heavy selling), volume above average, but the candle closes in its top 40% → sellers absorbed → CE. Mirror. | Candle extreme ± 8 |
| S10 | **Squeeze breakout** | Any time | 4 narrow candles (each range < 60% of the 10-candle average range), then a strong close out of the box with volume ≥ 1.5× and delta ≥ 20% | Opposite side of the box ± 8 |
| S11 | **IB breakout** | After 10:15 | Close beyond the **initial balance** high or low (09:15–10:15, from the market profile, spot converted to futures) + 5 points, with: previous close inside the IB, body ≥ 50% of the candle, volume ≥ 1.5× the 10-candle average, delta ≥ 20% of volume in the trade direction | Other end of the breakout candle ± 8 |

**Levels used by S3, S8 and S9:** VWAP, session POC, VAH and VAL, opening range high and low, previous day's high, low, VAH and VAL, and the **call wall, put wall and max pain, converted to futures with the live basis**.

**Market profile levels** (`market_profile.py`, NIFTY 50 spot TPO, also converted to futures with the live basis) are added to the same list: TPO POC/VAH/VAL, IB high/low, yesterday's TPO POC/VAH/VAL/high/low, the 5-day composite POC/VAH/VAL, single-print zone edges, poor high/low and tail ends. They act as rejection points and targets for S3, S8 and S9, and as obstacles in the room check.

**Room check:** a trade must have at least **1.5× its risk** of room before the next opposing level. If a level sits before Target 1, the card adds a note.

## 4. Filters (all strategies, normal mode; see section 6 for testing mode)

| Filter | Value |
|---|---|
| First candle | No entry before 09:20 |
| Last entry | 14:45, or **13:00 on expiry day** |
| Square-off | 15:15 |
| Trades | At most 3 a day, one open at a time, 10 minutes between trades, stop after 2 losses |
| Per strategy | At most 2 signals a day, 30 minutes apart |
| Several strategies on the same candle | Merged into one card ("confluence"), score +5 |
| Time decay | Skip if expected decay over a 30-minute hold exceeds 25% of the Target 1 gain. On expiry day, time value is assumed to melt linearly to 15:30. |
| Score (0–100) | 40 base. +10 each: VWAP side, strong delta, CVD slope, volume surge, OI shift over 15 minutes agrees. +5 PCR change agrees. −15 on expiry day. |
| Day type (market profile) | **Trend** days: +10 for breakout/continuation setups (S1, S2, S4, S7, S10, S11), −10 for fades (S3, S8, S9). **Normal, Neutral-centre or Non-trend** days: the reverse. Other day types (normal variation, neutral-extreme, double distribution, forming): no change. The card shows the reason, e.g. "day type Trend up (+10)". |

All values are in `TriggerConfig` at the top of `triggers.py`.

## 5. Status flow

`ACTIVE` (trade open) → `EXITED` (`STOP LOSS`, `TARGET 1:2` or `SQUARE-OFF 15:20`). With `use_t2` on, `T1_HIT` comes in between. A signal blocked by a filter is `SKIPPED`, with the reason. Every event (`SIGNAL`, `SKIPPED`, `T1_HIT`, `TRAIL`, `EXIT`) is written to `data/trade_triggers.jsonl` (`data/trade_triggers_SIM.jsonl` for the Simulator). Your Taken / Skipped buttons add `USER_TAKEN` / `USER_SKIPPED` notes, separate from the engine's status.

## 6. Testing mode (data gathering, on by default)

For the 3-6 month testing phase, **every signal from S1-S11 is recorded and tracked to its exit as its own paper trade**, whether or not you take it. The entry rules are unchanged; only the limits, the trade handling and the display change.

| Setting | Normal | Testing mode |
|---|---|---|
| Trades per day | 10 | 10 (and ₹5,00,000 of capital) |
| Stop after losses | 2 | no limit |
| Per strategy per day | 2, 30 minutes apart | no limit, no gap |
| Cooldown after an exit | 10 minutes | none |
| Open trades at once | 1 | unlimited (each managed on its own) |
| Last entry | 14:45 (13:00 on expiry day) | **15:00 every day**, including expiry days |
| Square-off | 15:15 | **15:20** |
| Several strategies on one candle | merged into one card, +5 score | **separate trades**, each with its own score; the overlap is listed in `confluence` |
| Same strategy, same direction, trade still open | (one trade at a time) | `SKIPPED: same strategy already open` (the only guard kept) |
| First entry | 09:20 | 09:20 |

`SKIPPED` in testing mode means only: no tradable strike, time-decay budget, outside the entry window (signals after 15:00 are still recorded), or the same-strategy guard. The reason is always recorded.

**Extra journal fields per signal:** `testing_mode`, `day_type` (market profile at signal time), `minutes_since_open`, `is_expiry`, `confluence`, `max_favourable_pts` / `max_adverse_pts` (best / worst futures move in the trade direction while open), `bars_to_exit`, `minutes_to_exit`, `result_r`, `est_pnl_rs_per_lot` (estimated premium P&L × lot size) and `lot_size` (65, from `config.py`).

**The tab** shows a TESTING MODE banner, one card per open paper trade, extra columns in Today's triggers (result in ₹ per lot, max favourable / adverse points, minutes to exit, confluence), and a strategy scorecard for today and since the journal started.

**The original engine** (`config.py` / `strategy.py`, Overview / Trades & Claude) keeps its own rules. Its lot size is also 65.

**How to switch back:**

- **For now, Trade Triggers only:** turn off **Testing mode** in the sidebar (Trade triggers settings). It applies from the next candle.
- **Permanently, both engines:** run `setx TESTING_MODE 0` in a terminal and restart the app. `setx TESTING_MODE 1`, or removing the variable, turns testing mode back on.
- **In code:** `TriggerConfig(testing_mode=False)`. The testing values live in `TESTING_OVERRIDES`, `testing_entries_until` and `testing_square_off` in `triggers.py`.

## 7. Automatic paper-trading test (rupees)

Every signal is assumed taken at the breakout, from **09:20 to 15:00**, with **square-off at 15:20**. Every number is a `TriggerConfig` setting (top of `triggers.py`); the main ones are also in the sidebar (**Trade triggers settings**).

**Position size** (`lot_size = 65` from `config.py`, `capital_target = 50000`, `capital_buffer_max = 60000`):

- cost per lot = entry premium × 65
- lots = the number whose total cost is **closest to ₹50,000 without going above ₹60,000**. On a tie, fewer lots.
- **Never skipped for size.** If one lot costs more than ₹60,000, 1 lot is still taken and flagged "1 lot above Rs 60,000 buffer" (amber).
- capital_used = lots × cost per lot; quantity = lots × 65.

| Premium | Per lot | Lots | Capital |
|---|---|---|---|
| 150 | 9,750 | 5 | 48,750 |
| 180 | 11,700 | 4 | 46,800 |
| 250 | 16,250 | 3 | 48,750 |
| 800 | 52,000 | 1 | 52,000 |
| 1,000 | 65,000 | 1 (flagged) | 65,000 |

**Daily limits** (`max_trades_per_day = 10`, `max_capital_per_day = 500000`). A signal opens a paper trade only if trades opened today < 10 **and** capital used today + this trade's capital ≤ ₹5,00,000. Capital used = the sum of capital_used of trades **opened** today; it doesn't go down when a trade exits. Otherwise the signal is `SKIPPED` with "daily limit: 10 trades" or "daily limit: capital Rs X of 5,00,000 used".

**Shadow trades:** a signal skipped **only** by a daily limit is still followed with the same exits, lots and P&L (`shadow = true`). Shadows are kept **out** of the day's P&L and shown in "Skipped by limits (shadow)" with their own total.

There's no stop after losses, no per-strategy daily limit and no cooldown. The only guard kept: a strategy doesn't open a second same-direction trade while its previous one is still open.

**Exits**, checked on every poll against the **live bid** of the trade's strike:

| Condition | Exit price | Reason |
|---|---|---|
| bid ≤ stop loss | the stop-loss price | `STOP LOSS` |
| bid ≥ target | the target price | `TARGET 1:2` |
| neither by 15:20 | the bid at 15:20 | `SQUARE-OFF 15:20` |

If the strike has no quote, the delta estimate is used and the exit is marked (≈). `slippage_points` is added to the entry and taken off the exit.

**P&L per trade (₹):** gross = (exit − entry) × lots × 65. Estimated charges (verify current rates on your broker's charges page):

| Charge | Default setting |
|---|---|
| Brokerage | ₹20 per order × 2 (`brokerage_per_order`) |
| STT | 0.1% of the sell premium (`stt_sell_pct`) |
| Exchange transaction charge | 0.03503% of premium turnover, buy + sell (`exchange_txn_pct`) |
| SEBI fee | ₹10 per crore of turnover (`sebi_per_crore`) |
| Stamp duty | 0.003% of the buy (`stamp_buy_pct`) |
| GST | 18% of brokerage + exchange charge + SEBI fee (`gst_pct`) |

net = gross − charges. The journal's `EXIT` record (shadows included, flagged) also stores lots, qty, capital_used, pnl_per_lot, the R multiple (+2.0 target, −1.0 stop, partial at square-off) and return_on_capital = net / capital_used.

**Results in the tab:**

- **Today's results:** KPIs (trades x / 10, capital x / 5,00,000, wins, losses, squared-off, win rate, gross, charges, NET, peak capital in use, net return on capital, flagged trades, skipped by limits with their shadow net, other skips), a per-strategy table, the trades table, the cumulative net P&L line, the shadow table, and a CSV download.
- **Since start** (from the journal): daily net P&L bars, the net equity curve, per-strategy totals (trades, win rate, net, average R, expectancy per trade), best and worst day, maximum drawdown, the shadow total, and CSV downloads.
- **End of session:** after the 15:20 square-off, one row per session goes to `data/daily_results.csv` (`data/daily_results_SIM.csv` for the Simulator): date, session, trades, wins, losses, squared_off, skipped_by_limit, shadow_net, gross, charges, net, capital_deployed, peak_capital, per_strategy_net (JSON). A replay of the same session replaces its row. If email alerts are configured and `ALERTS_DRY_RUN=0`, one summary email is sent (never during a catch-up replay). Otherwise the summary is shown on screen.

**Resume:** a restart rebuilds the same trades, lots, limits and P&L from the journal plus the catch-up replay, with no duplicates.

**Basis strip:** shows the futures contract feeding the engine (name and expiry). The Upstox feed picks the nearest Nifty futures contract that hasn't expired, comparing by India date, and logs the candidates.

## 8. Trade Triggers History

The **Trade Triggers** tab shows **today only** (India date). On a new trading day it starts empty, even if the desk ran overnight. Past days are in the **Trade Triggers History** tab.

**Archive** (`history_store.py`): the journal is the source of truth. Every finished day gets a folder: `data/history/<YYYY-MM-DD>/` for Upstox, `data/history_SIM/<YYYY-MM-DD>/` for the Simulator. Live and Simulator are never mixed.

| File | Contents |
|---|---|
| `trades.csv` | One row per paper trade taken |
| `signals.csv` | Every signal, with its status and reason |
| `shadow.csv` | Trades skipped by the daily limits, with their would-have-been results |
| `summary.json` | The day's numbers, exits by reason, per-strategy breakdown and a text summary |
| `signals.jsonl` | Latest record per signal, for the trade cards |
| `journal.jsonl` | The day's raw events |

Days are archived after the 15:20 square-off, and on the next start of the desk (or when the History tab opens) for any finished day without an archive. A day is rebuilt when its journal lines change, for example after a catch-up. Days the desk saw without a signal get a 0-trade row.

**History definitions:** win = net P&L > 0, loss = net P&L < 0. Square-offs count by their net result; exits by reason are also counted. Win % = wins / trades. Rows from before the rupee test have no P&L and count by futures points.

**Downloads**, built in memory: the day (`Nifty_triggers_<date>.xlsx`), the full history with the filters applied (`Nifty_triggers_history_<from>to<to>.xlsx`), and a raw-data `.zip` (journal, history, daily results, minute data; never the Upstox token). Simulator files end in `_SIM`.
