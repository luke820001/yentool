import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

# --- Project Root ---
PROJECT_ROOT = Path(__file__).resolve().parent.parent

# --- Data Storage ---
DATA_DIR = PROJECT_ROOT / "data"
PRICE_VOLUME_FILE = DATA_DIR / "price_volume.db"
LARGE_HOLDER_FILE = DATA_DIR / "large_holder.db"
BROKER_BRANCH_FILE = DATA_DIR / "broker_branch.db"
SIGNAL_LOG_FILE = DATA_DIR / "signal_log.db"
TAIEX_FILE      = DATA_DIR / "taiex.db"

# Company events for the phone card (ingestion/company_events.py): latest
# monthly revenue, next ex-rights/ex-dividend date, next investor conference.
# DISPLAY ONLY -- never scored. Committed by .github/workflows/scan.yml so the
# accumulated conference dates survive between cloud runs.
COMPANY_EVENTS_FILE = DATA_DIR / "company_events.json"

# Official industry classification, {stock_id: [code, board]} plus the
# code -> name table (ingestion/stock_industry.py, TWSE / TPEX openapi).
# RESEARCH / DISPLAY ONLY -- never scored; refreshed by hand:
#   python -m ingestion.stock_industry --force
STOCK_INDUSTRY_FILE = DATA_DIR / "stock_industry.json"

# Forward-performance ledger: append-only record of every scan's picks plus the
# realized forward returns backfilled later. Turns the open-loop scanner into a
# self-measuring system (live hit-rate, alpha decay, score calibration).
SIGNAL_LEDGER_FILE = DATA_DIR / "signal_ledger.db"

# Trade ledger: the user's REAL positions -- fixed first-day recommendations,
# actual fills, per-session valuations and frozen D10 results. Deliberately a
# separate file from SIGNAL_LEDGER_FILE above, because the two answer different
# questions and must not share a retention policy: a 400-day price cache can be
# rebuilt from the market, a record of what someone actually bought cannot
# (report sections 5.2 and 11.9).
PORTFOLIO_LEDGER_FILE = DATA_DIR / "portfolio_ledger.db"

# The PUBLISHED half of that ledger. The database itself stays local and stays
# ignored; this JSON is what CI commits so first-day recommendations survive
# between runs. It is built by portfolio/publish.py, which reads the
# recommendations table and nothing else -- so a position cannot appear in it
# by construction, rather than because a guard remembered to look.
RECOMMENDATIONS_EXPORT_FILE = DATA_DIR / "recommendations.json"
# Rolling history of the per-column self-check (scanner/result_checks.py);
# small, committed by the cloud run alongside the ledger.
SCAN_CHECKS_FILE = DATA_DIR / "scan_checks.json"

# --- Scan result export (latest version only, for reviewing calculations) ---
SCAN_RESULTS_DIR = DATA_DIR / "scan_results"
SCAN_RESULT_FILE = SCAN_RESULTS_DIR / "scan_result_latest.csv"

# --- Mobile PWA data feed ---
# The mobile/ PWA reads this JSON. Written next to the PWA so serving the
# mobile/ folder statically exposes both the app and its data in one place.
MOBILE_DIR       = PROJECT_ROOT / "mobile"
MOBILE_DATA_FILE = MOBILE_DIR / "scan_result.json"
# Close-price window for every tracked name, published separately from the
# scan result so a holding that drops off the shortlist keeps being priced
# (F04). See scanner/quote_feed.py.
MOBILE_QUOTES_FILE = MOBILE_DIR / "quotes.json"
# Compact per-stock data for EVERY name the scan looked at, not just the ones
# it selected. A separate file because most sessions never need it: the phone
# fetches it only when a registered holding is not in the list (owner,
# 2026-09-21: "even for a stock the system never recommended, give me advice
# on what I bought"). ~210 KB for ~300 names.
MOBILE_UNIVERSE_FILE = MOBILE_DIR / "universe.json"
# Stock id -> [name, market], maintained by the scan and committed back so a
# cold cloud run still has names.
STOCK_NAMES_FILE = DATA_DIR / "stock_names.json"

# --- Rolling Window ---
# ~400 calendar days => ~270 trading bars. Required so the 52-week-high
# (252-bar) and RS (63-bar) calculations have enough history; 90 days only
# yields ~62 bars, which silently zeroes out both metrics.
ROLLING_DAYS = 400

# --- FinMind API ---
FINMIND_API_URL = "https://api.finmindtrade.com/api/v4/data"
FINMIND_TOKEN = os.environ.get("FINMIND_TOKEN", "")

def _clean_key(name: str) -> str:
    """Env-var API key, stripped of surrounding whitespace AND a BOM (U+FEFF).
    A BOM sneaks in when a key is piped in via some shells and then blows up the
    HTTP header encoder ('latin-1' cannot encode U+FEFF); strip it defensively."""
    return os.environ.get(name, "").strip().strip("\ufeff").strip()


# --- Gemini API (primary) ---
GEMINI_API_KEY = _clean_key("GEMINI_API_KEY")
GEMINI_MODEL   = (os.environ.get("GEMINI_MODEL") or "gemini-2.5-flash").strip()
GEMINI_API_URL = "https://generativelanguage.googleapis.com/v1beta/models"

# --- Groq API (fallback when Gemini fails) ---
GROQ_API_KEY   = _clean_key("GROQ_API_KEY")
GROQ_MODEL     = "llama-3.3-70b-versatile"
GROQ_API_URL   = "https://api.groq.com/openai/v1/chat/completions"
GEMINI_REPORT_FILE = PROJECT_ROOT / "data" / "ai_report.txt"

# --- Watchlist ---
WATCHLIST = [
    "2330",
    "2317",
    "2454",
]

# --- Market Pre-filter ---
PRICE_FILTER_MAX = 100   # legacy: used only by old apply_prefilter path
VOLUME_TOP_N = 50        # legacy

# Full-market scan: no price cap at pre-filter stage, broader candidate pool
# Each scan mode applies its own price filter after verification.
PREFILTER_TOP_N = 200

# --- Signal Thresholds: Condition A ---
CONSOLIDATION_DAYS = 20
CONSOLIDATION_RANGE_PCT = 0.05
EXHAUSTION_VOLUME_LOOKBACK = 20

# --- Signal Thresholds: Condition B ---
LARGE_HOLDER_WEEKS = 3

# Cond_B uses FinMind shareholding data: weekly, optional, and throttled to
# ~1 request / 1.5s. The scan never fetches it: it uses whatever chip data is
# already cached and never blocks on the network (the buy rule does not use
# chips at all, see docs/BACKTEST_LOG.md). NOTE (2026-10-09 audit D8-08): the
# switch below is imported by scanner/chip_verifier.py but NOT READ anywhere,
# so exporting CHIP_FETCH_IN_SCAN=1 changes nothing today, and there is no
# main.py. Kept only so the import keeps working; wire it up before relying
# on it.
CHIP_FETCH_IN_SCAN = os.environ.get("CHIP_FETCH_IN_SCAN", "0") == "1"

# --- Signal Thresholds: Condition C ---
BROKER_NET_SELLER_DAYS = 5
BROKER_CONCENTRATION_PCT = 0.15

# --- Signal Thresholds: Condition D ---
BREAKOUT_VOLUME_MULTIPLIER = 2.5
BREAKOUT_VOLUME_MA_DAYS = 5
