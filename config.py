"""Settings for the Nifty options assistant. Change the numbers here, not in the code."""
from dataclasses import dataclass, field
from typing import Optional
import os

# TESTING MODE (data-gathering phase): no daily limits, entries until 15:00, square-off 15:20.
# Switch back to the normal limits with:  setx TESTING_MODE 0   (then restart the app). Default: on.
TESTING_MODE = os.getenv("TESTING_MODE", "1") == "1"

# Option chain tab: strikes shown above and below ATM (15 -> 31 rows incl. ATM). Display only: the strategy's
# own chain (PCR, max pain, walls, engines) keeps its fixed width in feeds.py.
STRIKES_EACH_SIDE = 15


@dataclass
class StrategyConfig:
    testing_mode: bool = TESTING_MODE

    # --- Session timing (IST) ---
    opening_range_minutes: int = 15        # 09:15-09:30 builds the opening range
    no_new_entries_after: str = "15:00" if TESTING_MODE else "14:45"
    square_off_at: str = "15:20" if TESTING_MODE else "15:15"
    cooldown_minutes: int = 0 if TESTING_MODE else 10      # wait after an exit before the next entry

    # --- Daily limits (None = no limit) ---
    max_trades_per_day: Optional[int] = None if TESTING_MODE else 3
    stop_after_losses: Optional[int] = None if TESTING_MODE else 2

    # --- Entry confirmations (breakout is mandatory; need N of the others) ---
    min_confirmations: int = 2             # out of: VWAP, volume, OI shift, order-book imbalance
    volume_lookback_bars: int = 20         # 1-min bars for the average-volume test
    volume_multiple: float = 1.3           # breakout bar volume must be >= 1.3x average
    imbalance_ratio: float = 1.2           # total buy qty / total sell qty (or inverse for shorts)
    oi_shift_min_contracts: int = 150_000  # (put dOI - call dOI) near ATM, in units (lot = 75)
    oi_strikes_each_side: int = 3          # ATM +/- 3 strikes for the OI test

    # --- Order flow / volume footprint on Nifty FUTURES (estimated, see orderflow.py) ---
    use_orderflow: bool = os.getenv("ORDERFLOW", "1") == "1"   # adds a 5th confirmation: breakout-bar delta
    flow_bucket_points: float = 5.0        # footprint price bucket (Nifty points)
    flow_min_delta_pct: float = 15.0       # breakout bar delta must be >= +15% of its volume (long) / <= -15% (short)
    flow_veto: bool = os.getenv("ORDERFLOW_VETO", "0") == "1"  # 1 = block entries when flow clearly opposes them
    flow_print: bool = os.getenv("ORDERFLOW_PRINT", "1") == "1"  # print one FLOW line per minute in live mode

    # --- Option selection ---
    target_delta: float = 0.55             # ATM / one strike ITM
    max_spread_pct: float = 1.0            # (ask - bid) / mid, in %
    min_oi: int = 100_000

    # --- Risk ---
    max_sl_pct: float = 0.30               # stop never more than 30% of premium
    min_sl_pct: float = 0.08               # and never tighter than 8% (noise)
    reward_risk: float = 2.0               # target = entry + 2R
    breakeven_at_r: float = 1.0            # move SL to entry at +1R
    trail_bar_minutes: int = 5             # then trail under each 5-min candle low of the option

    # --- Position sizing (paper trades of Engine A, see strategy_sizing.py) ---
    capital_per_trade: float = 50_000      # target rupees per trade
    capital_buffer_pct: float = 10.0       # band around the target, both sides (5 or 10): 10 -> Rs 45,000-55,000
    allow_one_lot_over_cap: bool = False   # 1 lot above the band: skip the trade (False) or take 1 lot, flagged (True)

    # --- Market constants ---
    strike_step: int = 50
    lot_size: int = 65                     # NSE Nifty lot size: 65 from Jan 2026 (was 75); recheck NSE circulars
    risk_free_rate: float = 0.065
    dividend_yield: float = 0.012


@dataclass
class AlertConfig:
    email_to: str = os.getenv("ALERT_EMAIL_TO", "")
    gmail_user: str = os.getenv("GMAIL_USER", "")
    gmail_app_password: str = os.getenv("GMAIL_APP_PASSWORD", "")   # Gmail "App password", not your normal password
    telegram_bot_token: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    telegram_chat_id: str = os.getenv("TELEGRAM_CHAT_ID", "")
    dry_run: bool = os.getenv("ALERTS_DRY_RUN", "1") == "1"          # 1 = print only, 0 = really send


@dataclass
class KiteConfig:
    api_key: str = os.getenv("KITE_API_KEY", "")
    api_secret: str = os.getenv("KITE_API_SECRET", "")
    access_token: str = os.getenv("KITE_ACCESS_TOKEN", "")          # refreshed every morning after login


@dataclass
class UpstoxConfig:
    api_key: str = os.getenv("UPSTOX_API_KEY", "")
    api_secret: str = os.getenv("UPSTOX_API_SECRET", "")
    redirect_uri: str = os.getenv("UPSTOX_REDIRECT_URI", "http://127.0.0.1:5000/callback")
    access_token: str = os.getenv("UPSTOX_ACCESS_TOKEN", "")      # or use "Generate" in Upstox Developer Apps


@dataclass
class AnalystConfig:
    enabled: bool = os.getenv("CLAUDE_ANALYST", "0") == "1"
    backend: str = os.getenv("CLAUDE_BACKEND", "claude_code")     # claude_code = your Pro account via Claude Code
    model: str = os.getenv("CLAUDE_MODEL", "")                    # blank = Claude Code's default
    review_every_min: int = int(os.getenv("CLAUDE_REVIEW_MIN", "15"))   # 0 = only on rule signals


@dataclass
class Config:
    strategy: StrategyConfig = field(default_factory=StrategyConfig)
    alerts: AlertConfig = field(default_factory=AlertConfig)
    kite: KiteConfig = field(default_factory=KiteConfig)
    upstox: UpstoxConfig = field(default_factory=UpstoxConfig)
    analyst: AnalystConfig = field(default_factory=AnalystConfig)
