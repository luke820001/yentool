"""
ingestion/stock_industry.py: the official industry classification of every
Taiwan company, {stock_id: [industry_code, board]}, plus the code -> name
table, cached in data/stock_industry.json. ASCII only: the Chinese industry
names come out of the exchanges' answers and live in the JSON as \\uXXXX
escapes, never in this file.

RESEARCH / DISPLAY ONLY. Nothing in the scanner reads this file. It exists
for the round-5 concentration study (docs/BACKTEST_LOG.md section O,
archive/research/sandbox_r5_industry_cap.py) and for whatever display the
owner decides on later. It must never feed a score, a gate or an exit.

Sources (all official openapi JSON; shapes verified 2026-10-16):
  TSE    https://openapi.twse.com.tw/v1/opendata/t187ap03_L
         listed companies; keys (Chinese) company code / industry (2-char
         code) / report date
  OTC    https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O
         OTC companies; keys SecuritiesCompanyCode / SecuritiesIndustryCode
         / Date
  EMG    https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_R
         emerging board; same keys as OTC
  PUB    https://openapi.twse.com.tw/v1/opendata/t187ap03_P
         public but unlisted companies (where a name that left the OTC
         board usually ends up); same keys as TSE
  names  https://openapi.twse.com.tw/v1/opendata/t187ap14_L and
         https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap14_O (per-company
         EPS by industry) carry the industry NAME per company. Joined on
         the company code with the lists above they give the code -> name
         table, so no name is typed anywhere in the code.
Precedence when a code appears in several lists: TSE, OTC, EMG, PUB (a
company is on one board at a time, so overlaps are transitional). Codes
without a name in the name sources (07, 13, 98, XX on the public list:
pre-2007 categories and non-industrial issuers) keep a null name. A fully
delisted company (merged, bankrupt) is in none of the lists -- the research
script counts those and treats each as its own singleton group.

The classification is as of the fetch date; the exchanges reclassify a few
names a year and the research applies today's class to past signals.

Refresh (manual; a classification moves rarely):
    python -m ingestion.stock_industry [--force] [--max-age-days N] [--path P]
refresh() fetches at most once per MAX_AGE_DAYS, keeps the last good block
of a source whose fetch failed or came back short, writes the file
atomically with one stock per line, and never raises.
"""
import json
import os
import re
import sys
import time
from datetime import date, datetime

from config.settings import STOCK_INDUSTRY_FILE

CACHE_VERSION = 1
MAX_AGE_DAYS = 30
TIMEOUT = 30
TRIES = 2
BACKOFF_S = 3.0
BUDGET_S = 180
HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "application/json,*/*"}

BOARDS = ("TSE", "OTC", "EMG", "PUB")        # precedence order
PROFILE_URLS = {
    "TSE": "https://openapi.twse.com.tw/v1/opendata/t187ap03_L",
    "OTC": "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O",
    "EMG": "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_R",
    "PUB": "https://openapi.twse.com.tw/v1/opendata/t187ap03_P",
}
NAME_URLS = {
    "NAMES_TSE": "https://openapi.twse.com.tw/v1/opendata/t187ap14_L",
    "NAMES_OTC": "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap14_O",
}
# an answer shorter than this is a partial publish, not the market
MIN_ROWS = {"TSE": 800, "OTC": 600, "EMG": 100, "PUB": 100,
            "NAMES_TSE": 800, "NAMES_OTC": 600}
REQUIRED = ("TSE", "OTC", "NAMES_TSE", "NAMES_OTC")

# Chinese keys of the TWSE-style answers (TSE, PUB, NAMES_TSE)
K_ID_TW = "\u516c\u53f8\u4ee3\u865f"          # company code
K_IND_TW = "\u7522\u696d\u5225"               # industry: code on t187ap03, name on t187ap14
K_ASOF_TW = "\u51fa\u8868\u65e5\u671f"        # report date
# English keys of the TPEX-style answers (OTC, EMG, NAMES_OTC)
K_ID_TP = "SecuritiesCompanyCode"
K_IND_TP = "SecuritiesIndustryCode"
K_ASOF_TP = "Date"

_SID = re.compile(r"^[0-9]{4,6}[A-Z]?$")
_CODE = re.compile(r"^[0-9A-Z]{2}$")
_ROC7 = re.compile(r"^(\d{3})(\d{2})(\d{2})$")


def _say(log, msg):
    if log:
        log("[stock_industry] {}".format(msg))


def _roc_iso(s):
    """'1151016' -> '2026-10-16'; anything else -> None."""
    m = _ROC7.match(str(s or "").strip())
    if not m:
        return None
    try:
        return date(int(m.group(1)) + 1911, int(m.group(2)), int(m.group(3))).isoformat()
    except ValueError:
        return None


def _sid(x):
    s = str(x or "").strip()
    return s if _SID.match(s) else ""


def _code(x):
    s = str(x or "").strip().upper()
    return s if _CODE.match(s) else ""


# ---------------------------------------------------------------- parsers
def _keys(board):
    """(id key, industry key, as-of key) of a board's answer."""
    if board in ("OTC", "EMG", "NAMES_OTC"):
        return K_ID_TP, K_IND_TP, K_ASOF_TP
    return K_ID_TW, K_IND_TW, K_ASOF_TW


def parse_profiles(raw, board):
    """A company-profile list -> ({sid: code}, as_of ISO or None)."""
    kid, kind, kasof = _keys(board)
    out, as_of = {}, None
    for r in raw if isinstance(raw, list) else []:
        if not isinstance(r, dict):
            continue
        sid, code = _sid(r.get(kid)), _code(r.get(kind))
        if sid and code:
            out[sid] = code
        if as_of is None:
            as_of = _roc_iso(r.get(kasof))
    return out, as_of


def parse_names(raw, board):
    """A per-industry EPS list -> {sid: industry NAME} (the name key is the
    Chinese one on both exchanges; the id key follows the board)."""
    kid = K_ID_TP if board == "NAMES_OTC" else K_ID_TW
    out = {}
    for r in raw if isinstance(raw, list) else []:
        if not isinstance(r, dict):
            continue
        sid = _sid(r.get(kid))
        name = str(r.get(K_IND_TW) or "").strip()
        if sid and name:
            out[sid] = name
    return out


def code_table(stocks, names_by_source):
    """{code: name}: for every code in `stocks` ({sid: [code, board]}) the
    name most companies of that code carry in the name sources, the TSE
    source first (its spelling is the fuller one), then the OTC source.
    Codes without any named company -> None."""
    votes = {}
    for src in ("NAMES_TSE", "NAMES_OTC"):
        names = names_by_source.get(src) or {}
        for sid, (code, _board) in stocks.items():
            name = names.get(sid)
            if not name:
                continue
            v = votes.setdefault(code, {})
            v.setdefault(src, {})
            v[src][name] = v[src].get(name, 0) + 1
    table = {}
    for code in sorted(set(c for c, _b in stocks.values())):
        v = votes.get(code) or {}
        name = None
        for src in ("NAMES_TSE", "NAMES_OTC"):
            if v.get(src):
                name = sorted(v[src].items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
                break
        table[code] = name
    return table


def merge_boards(profiles):
    """{board: {sid: code}} -> {sid: [code, board]} with BOARDS precedence."""
    out = {}
    for board in BOARDS:
        for sid, code in (profiles.get(board) or {}).items():
            if sid not in out:
                out[sid] = [code, board]
    return out


# ---------------------------------------------------------------- fetcher
class _Fetcher:
    """requests GET with TRIES attempts and a shared time budget."""

    def __init__(self, budget_s=BUDGET_S):
        self.t0 = time.time()
        self.budget_s = budget_s

    def __call__(self, url):
        import requests
        last = None
        for attempt in range(TRIES):
            if time.time() - self.t0 > self.budget_s:
                raise RuntimeError("time budget spent")
            try:
                r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
                if r.status_code == 200:
                    return r.json()
                last = RuntimeError("HTTP {}".format(r.status_code))
            except Exception as e:          # connection, timeout, not JSON
                last = e
            if attempt + 1 < TRIES:
                time.sleep(BACKOFF_S)
        raise last if last is not None else RuntimeError("no response")


# ------------------------------------------------------------------ cache
def _empty_cache():
    return {"version": CACHE_VERSION, "updated_at": None, "sources": {},
            "industries": {}, "stocks": {}, "raw": {}}


def load_cache(cache_path=None):
    """The cached dict, or an empty one (never raises). `raw` holds the
    last good {sid: code} / {sid: name} block per source so a failed source
    can be carried forward on the next refresh."""
    path = cache_path or STOCK_INDUSTRY_FILE
    try:
        with open(path, encoding="utf-8") as f:
            got = json.load(f)
    except (OSError, ValueError):
        return _empty_cache()
    if not isinstance(got, dict):
        return _empty_cache()
    base = _empty_cache()
    for k in ("sources", "industries", "stocks", "raw"):
        if isinstance(got.get(k), dict):
            base[k] = got[k]
    base["updated_at"] = got.get("updated_at")
    return base


def _line_json(v):
    return json.dumps(v, sort_keys=True, ensure_ascii=True, separators=(",", ":"))


def _block(d, pad):
    body = ",\n".join("{}  {}: {}".format(pad, json.dumps(str(k)), _line_json(d[k]))
                      for k in sorted(d))
    return "{\n" + body + "\n" + pad + "}" if body else "{}"


def _dumps(cache):
    """One entry per line inside sources / industries / stocks / raw.<src>,
    so the git diff of a refresh shows which stocks moved."""
    parts = []
    for k in ("version", "updated_at"):
        parts.append("  {}: {}".format(json.dumps(k), _line_json(cache.get(k))))
    for k in ("sources", "industries", "stocks"):
        parts.append("  {}: {}".format(json.dumps(k), _block(cache.get(k) or {}, "  ")))
    raw = cache.get("raw") or {}
    blocks = ",\n".join("    {}: {}".format(json.dumps(str(src)), _block(raw[src] or {}, "    "))
                        for src in sorted(raw))
    parts.append("  \"raw\": " + ("{\n" + blocks + "\n  }" if blocks else "{}"))
    return "{\n" + ",\n".join(parts) + "\n}"


def save_cache(cache, cache_path=None):
    """Atomic write (tmp + os.replace), ASCII, LF."""
    path = str(cache_path or STOCK_INDUSTRY_FILE)
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(_dumps(cache) + "\n")
    os.replace(tmp, path)


# ---------------------------------------------------------------- refresh
def _as_date(today):
    if today is None:
        return date.today()
    if isinstance(today, datetime):
        return today.date()
    if isinstance(today, date):
        return today
    return date.fromisoformat(str(today)[:10])


def is_fresh(cache, today=None, max_age_days=MAX_AGE_DAYS):
    """True when the file was updated within max_age_days and every
    required source was good at that update."""
    upd = cache.get("updated_at")
    if not upd:
        return False
    try:
        age = (_as_date(today) - date.fromisoformat(str(upd)[:10])).days
    except ValueError:
        return False
    if age < 0 or age > max_age_days:
        return False
    src = cache.get("sources") or {}
    return all(isinstance(src.get(s), dict) and src[s].get("ok") for s in REQUIRED)


def refresh(cache_path=None, today=None, fetch=None, log=print, write=True,
            force=False, max_age_days=MAX_AGE_DAYS):
    """Bring data/stock_industry.json up to date. Returns the cache dict.
    Each source is fetched once; a source that fails or comes back short
    keeps its last good block (carried in `raw`) and is marked ok=False
    with the error. Never raises."""
    cache = load_cache(cache_path)
    if not force and is_fresh(cache, today, max_age_days):
        _say(log, "fresh ({}), nothing to do".format(cache.get("updated_at")))
        return cache
    fetch = fetch or _Fetcher()
    now_s = datetime.now().replace(microsecond=0).isoformat()
    sources = dict(cache.get("sources") or {})
    raw = {k: dict(v) for k, v in (cache.get("raw") or {}).items() if isinstance(v, dict)}
    profiles, names = {}, {}
    for src, url in list(PROFILE_URLS.items()) + list(NAME_URLS.items()):
        health = dict(sources.get(src) or {})
        health.update(url=url, tried_at=now_s)
        try:
            got = fetch(url)
            if src in PROFILE_URLS:
                block, as_of = parse_profiles(got, src)
            else:
                block, as_of = parse_names(got, src), None
            if len(block) < MIN_ROWS[src]:
                raise RuntimeError("only {} rows (min {})".format(len(block), MIN_ROWS[src]))
            raw[src] = block
            health.update(ok=True, rows=len(block), fetched_at=now_s, error=None)
            if as_of:
                health["as_of"] = as_of
            _say(log, "{}: {} rows".format(src, len(block)))
        except Exception as e:
            kept = len(raw.get(src) or {})
            health.update(ok=False, error="{}: {}".format(type(e).__name__, e)[:200])
            _say(log, "{}: FAILED ({}); keeping {} cached rows".format(src, health["error"], kept))
        sources[src] = health
        if src in PROFILE_URLS:
            profiles[src] = raw.get(src) or {}
        else:
            names[src] = raw.get(src) or {}
    stocks = merge_boards(profiles)
    cache = {"version": CACHE_VERSION, "updated_at": now_s, "sources": sources,
             "industries": code_table(stocks, names), "stocks": stocks, "raw": raw}
    _say(log, "{} stocks, {} industry codes, required sources ok: {}".format(
        len(stocks), len(cache["industries"]),
        all(sources.get(s, {}).get("ok") for s in REQUIRED)))
    if write:
        try:
            save_cache(cache, cache_path)
        except OSError as e:
            _say(log, "write failed: {}".format(e))
    return cache


# ----------------------------------------------------------------- lookup
def code_map(cache):
    """{sid: industry code} from a cache dict."""
    return {sid: v[0] for sid, v in (cache.get("stocks") or {}).items()
            if isinstance(v, list) and len(v) >= 1}


def industry_of(sid, cache):
    """dict(code, name, board) for a stock id, or None when unknown."""
    v = (cache.get("stocks") or {}).get(str(sid))
    if not isinstance(v, list) or len(v) < 2:
        return None
    return {"code": v[0], "name": (cache.get("industries") or {}).get(v[0]),
            "board": v[1]}


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="refresh data/stock_industry.json "
                                 "from the TWSE / TPEX openapi")
    ap.add_argument("--force", action="store_true", help="fetch even when fresh")
    ap.add_argument("--max-age-days", type=int, default=MAX_AGE_DAYS)
    ap.add_argument("--path", default=None, help="cache path (default: settings)")
    a = ap.parse_args(argv)
    cache = refresh(cache_path=a.path, force=a.force, max_age_days=a.max_age_days)
    bad = [s for s in REQUIRED if not (cache.get("sources") or {}).get(s, {}).get("ok")]
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
