# Trade Triggers: 10 five-minute setups for buying Nifty options

These rules act only on **closed 5-minute Nifty futures candles**. They give a trade card for an **option**: entry price, stop loss, Target 1 (1:2), Target 2 (1:3) and a trailing stop. They're a rule-based tool for your own decisions, not financial advice. Paper trade first.

## 1. The futures vs spot gap (basis)

| Price world | Used for |
|---|---|
| **Futures** | Price chart, VWAP, POC, value area, footprint, opening range |
| **Spot** | Option strikes, OI walls (call and put walls), max pain |

Futures trade above spot by the **basis**: about **+110 to +120 points** for the December contract on 1 Dec 2026.

**How the engine handles it:**

- **Live basis:** it measures `basis = futures − spot` on every poll, smoothed so a single odd tick can't distort it.
- **Both values for every level:** an OI wall at spot 26,000 becomes **26,120 on the futures chart**. That's exactly where price reversed on 1 Dec.
- **Strike choice:** strikes are picked from **spot**, by delta. Stop and target levels are measured in **futures points**.
- **Same distance, different numbers:** points moved are the same in both worlds, since the basis barely changes intraday. Only the level numbers differ.
- **Every card shows both**, for example `entry 26,108 | 25,988`.
- **Basis check:** if the basis differs from its fair value (carry cost to the futures expiry) by more than 40 points, the card warns "check the futures contract (wrong month?) or stale data".

## 2. The trade card

```
10:20  S3 Failed breakout  ->  BUY PUT (PE)   score 80/100
  Option   : NIFTY 26000 PE  (delta -0.53)
  Entry    : Rs 194.72   (limit order; do not pay more than Rs 204.46; valid until 10:30)
  Stop loss: Rs 175.25   (risk Rs 19.47 = 10%)
  Target 1 : Rs 233.66   (1:2)  -> move stop to entry Rs 194.72
  Target 2 : Rs 253.14   (1:3)  -> exit, or keep trailing
  Trail    : after Target 1, stop under each completed 5-min candle; time stop if no move in 15 min
  Nifty levels (futures | spot, basis +120):
     entry 26,084 | 25,964    stop 26,121 | 26,001    T1 26,010 | 25,890    T2 25,974 | 25,854
  Why      : failed breakout above Prev VAH 26,090 (spot 25,970): closed back below; sell delta ...
```

**How each number is set:**

| Line | Rule |
|---|---|
| **Option** | CE for long, PE for short. The strike with delta closest to **0.55** (0.45–0.68 allowed), spread ≤ 1.5%. Strikes with IV = 0 (an Upstox expiry quirk) are skipped. |
| **Entry** | The option's current ask. Use a limit order. Don't chase more than **5%** above it. The signal is valid for **2 candles (10 minutes)**. |
| **Stop loss** | The strategy's structural stop (futures points) × delta, kept between **10% and 30%** of the premium. |
| **Target 1** | Entry + **2 ×** premium risk (1:2). At T1, move the stop to entry. |
| **Target 2** | Entry + **3 ×** premium risk (1:3). Exit, or keep trailing. |
| **Trail** | After T1, the stop trails under (or over, for puts) each completed 5-minute candle. |
| **Time stop** | Exit if the trade hasn't moved half the risk within 3 candles (15 minutes). Time decay works against you. |
| **Futures/spot levels** | Calculated from the premium plan (premium move = delta × points), so every number on the card matches. |

## 3. The 10 strategies

| # | Name | When | Trigger, on a closed 5-min candle | Stop (futures) |
|---|---|---|---|---|
| S1 | **Opening range breakout** | 09:30–11:00 | Close beyond the 09:15–09:30 high or low (+5 points), with: previous close inside the range, body ≥ 50% of the candle, volume ≥ 1.5× the 10-candle average, delta ≥ 20% of volume in the trade direction, correct side of VWAP | Other end of the breakout candle ± 8 |
| S2 | **Opening range retest** | 09:40–12:00 | Range broke in the last 6 candles; this candle comes back to the broken edge (within 12 points), holds, and closes away with delta | Broken edge ± 13 |
| S3 | **Failed breakout / rejection** | Any time | Price poked more than 5 points beyond a resistance (VAH, range high, previous high or VAH, **call wall in futures terms**) and this candle closes back inside, red, with sell delta. Mirror at supports, including the **put wall**. | Beyond the poke extreme ± 8 |
| S4 | **VWAP pullback** (trend days) | Any time | 6 of the last 8 closes on one side of VWAP and CVD trending the same way; candle tags VWAP and closes back in the trend direction | VWAP ± 15 |
| S5 | **VWAP reclaim or loss** | Any time | 4 or more closes on one side of VWAP, then 2 closes on the other side with delta and CVD turning | The 2-candle extreme ± 8 |
| S6 | **Value-area return** (80% rule) | Any time | The day opened outside **yesterday's** value area, and 2 consecutive closes are back inside. The target is the opposite edge of yesterday's value area. | 2-candle extreme ± 8 |
| S7 | **OI wall break** (writer squeeze) | Any time | Close beyond the **call wall in futures terms**, while call OI at that strike **falls over 15 minutes** (writers covering), with a strong candle and delta → CE. Mirror at the put wall → PE. | Wall ∓ 18 |
| S8 | **CVD divergence at a level** | Any time | At a support, price makes a new 8-candle low but CVD doesn't, and the candle closes in its upper half → CE. Mirror at resistance. | Candle extreme ± 8 |
| S9 | **Absorption at a level** | Any time | At a support or VWAP/POC: delta ≤ −30% of volume (heavy selling), volume above average, but the candle closes in its top 40% → sellers absorbed → CE. Mirror. | Candle extreme ± 8 |
| S10 | **Squeeze breakout** | Any time | 4 narrow candles (each range < 60% of the 10-candle average range), then a strong close out of the box with volume ≥ 1.5× and delta ≥ 20% | Opposite side of the box ± 8 |

**Levels used by S3, S8 and S9:** VWAP, session POC, VAH and VAL, opening range high and low, previous day's high, low, VAH and VAL, and the **call wall, put wall and max pain, converted to futures with the live basis**.

**Room check:** a trade must have at least **1.5× its risk** of room before the next opposing level. If a level sits before Target 1, the card adds a note.

## 4. Filters (all strategies)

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

All values are in `TriggerConfig` at the top of `triggers.py`.

## 5. Status flow

`ACTIVE` (trade open) → `T1_HIT` (stop at entry, trailing) → `EXITED` (STOP, TRAIL STOP, TARGET 2, TIME STOP or SQUARE-OFF 15:15). A signal blocked by a filter is `SKIPPED`, with the reason. Every event is written to `data/trade_triggers.jsonl` for scoring after a few weeks of paper trading.
