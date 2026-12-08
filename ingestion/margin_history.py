"""
Per-date margin (financing) and short-sale balances for BOTH boards, back
through history. RESEARCH ONLY: the scanner never reads this store.
ASCII only.

Round 7 (BACKTEST_LOG section Q) needs "chip state" beyond institutional flow:
how much of a stock is held on margin, and how much is sold short. Both
exchanges serve the whole market's table for any date:

  TWSE  https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN
            ?date=YYYYMMDD&selectType=ALL&response=json
        the table whose first field is the stock-code keyword has 16 columns:
        code, name, then financing buy / sell / cash-repay / prev / today /
        next-day-limit, then short buy(cover) / sell / stock-repay / prev /
        today / limit, then offset, note.
  TPEX  https://www.tpex.org.tw/www/zh-tw/margin/balance
            ?date=YYYY/MM/DD&id=&response=json
        20 columns: code, name, financing prev / buy / sell / repay / today /
        (securities-finance share, use %, limit), short prev / sell / cover /
        repay / today / (share, use %, limit), offset, note.

Both are in LOTS (1000 shares). Identity used as the parser self-check:
    financing  today = prev + buy - sell - repay
    short      today = prev + sell - cover - repay
Rows that break it are counted by `identity_rate` so a layout change shows up
as a coverage number instead of silently wrong data.

Stored as one row per (stock, date) with the same column names for both
boards: fin_buy, fin_sell, fin_repay, fin_prev, fin_bal, sht_sell, sht_cover,
sht_repay, sht_prev, sht_bal, offset_qty.
"""
import sqlite3
import time
from datetime import datetime

import pandas as pd
import requests

_H = {"User-Agent": "Mozilla/5.0", "Accept": "application/json,*/*"}
TWSE_URL = "https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN"
TPEX_URL = "https://www.tpex.org.tw/www/zh-tw/margin/balance"

COLUMNS = ["stock_id", "fin_buy", "fin_sell", "fin_repay", "fin_prev", "fin_bal",
           "sht_sell", "sht_cover", "sht_repay", "sht_prev", "sht_bal",
           "offset_qty", "date"]

# TWSE row positions (0-based) in the 16-column summary table.
_TWSE_POS = dict(fin_buy=2, fin_sell=3, fin_repay=4, fin_prev=5, fin_bal=6,
                 sht_cover=8, sht_sell=9, sht_repay=10, sht_prev=11, sht_bal=12,
                 offset_qty=14)
# TPEX row positions (0-based) in the 20-column table.
_TPEX_POS = dict(fin_prev=2, fin_buy=3, fin_sell=4, fin_repay=5, fin_bal=6,
                 sht_prev=10, sht_sell=11, sht_cover=12, sht_repay=13, sht_bal=14,
                 offset_qty=18)


def _K(hex_points):
    return "".join(chr(int(h, 16)) for h in hex_points.split())


_KW_CODE = _K("4ee3 865f")        # dai hao (stock code)


def _is_stock(sid):
    sid = str(sid)
    return sid.isdigit() and len(sid) in (4, 5)


def _num(x):
    try:
        return float(str(x).replace(",", "").strip())
    except Exception:
        return 0.0


def _get_json(url, params=None, timeout=30, tries=3, backoff=8.0):
    for attempt in range(tries):
        try:
            r = requests.get(url, params=params, headers=_H, timeout=timeout)
            if r.status_code == 200:
                return r.json()
        except Exception:
            pass
        time.sleep(backoff * (attempt + 1))
    return None


def _rows(data, pos, iso):
    out = []
    width = max(pos.values()) + 1
    for rec in data:
        if len(rec) < width:
            continue
        sid = str(rec[0]).strip()
        if not _is_stock(sid):
            continue
        row = {"stock_id": sid, "date": iso}
        for k, i in pos.items():
            row[k] = _num(rec[i])
        out.append(row)
    return pd.DataFrame(out, columns=COLUMNS)


def parse_twse_margin(j, iso):
    """TWSE MI_MARGN JSON -> DataFrame[COLUMNS] (lots). Empty on a
    non-trading day."""
    if not isinstance(j, dict) or j.get("stat") != "OK":
        return pd.DataFrame(columns=COLUMNS)
    for t in j.get("tables") or []:
        fields = [str(f) for f in (t.get("fields") or [])]
        if fields and fields[0] == _KW_CODE and len(fields) >= 15 and t.get("data"):
            return _rows(t["data"], _TWSE_POS, iso)
    return pd.DataFrame(columns=COLUMNS)


def parse_tpex_margin(j, iso):
    """TPEX margin/balance JSON -> DataFrame[COLUMNS] (lots). Empty on a
    non-trading day."""
    if not isinstance(j, dict) or str(j.get("stat", "")).lower() != "ok":
        return pd.DataFrame(columns=COLUMNS)
    for t in j.get("tables") or []:
        fields = t.get("fields") or []
        if len(fields) >= 19 and t.get("data"):
            return _rows(t["data"], _TPEX_POS, iso)
    return pd.DataFrame(columns=COLUMNS)


def identity_rate(df):
    """Share of rows where both balance identities hold (parser self-check)."""
    if not len(df):
        return float("nan")
    a = (df["fin_prev"] + df["fin_buy"] - df["fin_sell"] - df["fin_repay"] - df["fin_bal"]).abs() < 0.5
    b = (df["sht_prev"] + df["sht_sell"] - df["sht_cover"] - df["sht_repay"] - df["sht_bal"]).abs() < 0.5
    return float((a & b).mean())


def fetch_twse_margin_date(iso):
    j = _get_json(TWSE_URL, params={"date": iso.replace("-", ""), "selectType": "ALL",
                                    "response": "json"})
    return None if j is None else parse_twse_margin(j, iso)


def fetch_tpex_margin_date(iso):
    d = datetime.strptime(iso, "%Y-%m-%d")
    j = _get_json(TPEX_URL, params={"date": d.strftime("%Y/%m/%d"), "id": "",
                                    "response": "json"})
    return None if j is None else parse_tpex_margin(j, iso)


FETCHERS = {"TSE": fetch_twse_margin_date, "OTC": fetch_tpex_margin_date}


# ------------------------------------------------------------------ store
def _open(db_path):
    conn = sqlite3.connect(str(db_path), timeout=120)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
    except sqlite3.OperationalError:
        pass
    conn.execute("CREATE TABLE IF NOT EXISTS margin (stock_id TEXT, fin_buy REAL,"
                 " fin_sell REAL, fin_repay REAL, fin_prev REAL, fin_bal REAL,"
                 " sht_sell REAL, sht_cover REAL, sht_repay REAL, sht_prev REAL,"
                 " sht_bal REAL, offset_qty REAL, date TEXT, board TEXT)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_margin ON margin(stock_id, date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_margin_date ON margin(date)")
    conn.execute("CREATE TABLE IF NOT EXISTS fetched (board TEXT, date TEXT,"
                 " rows INTEGER, PRIMARY KEY (board, date))")
    return conn


def fetched_dates(db_path, board, include_failed=False):
    conn = _open(db_path)
    try:
        q = "SELECT date FROM fetched WHERE board = ?"
        if not include_failed:
            q += " AND rows >= 0"
        return {r[0] for r in conn.execute(q, (board,)).fetchall()}
    finally:
        conn.close()


def store_day(conn, board, iso, df):
    """rows = -1 marks a failed request (retry later), 0 a non-trading day."""
    if df is None:
        conn.execute("INSERT OR REPLACE INTO fetched VALUES (?,?,?)", (board, iso, -1))
        conn.commit()
        return -1
    conn.execute("DELETE FROM margin WHERE board = ? AND date = ?", (board, iso))
    if len(df):
        recs = [tuple(list(r) + [board]) for r in
                df[COLUMNS].itertuples(index=False, name=None)]
        conn.executemany("INSERT INTO margin VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", recs)
    conn.execute("INSERT OR REPLACE INTO fetched VALUES (?,?,?)", (board, iso, len(df)))
    conn.commit()
    return len(df)


def backfill(db_path, board, dates, sleep=0.8, retry_failed=False, log=print):
    """Fetch every date not yet stored, oldest first; one connection for the
    whole run; resumable."""
    fetch = FETCHERS[board]
    have = fetched_dates(db_path, board, include_failed=not retry_failed)
    todo = sorted(d for d in dates if d not in have)
    log("[{}] {} day(s) to fetch ({} already stored)".format(board, len(todo), len(have)))
    done = 0
    t0 = time.time()
    conn = _open(db_path)
    conn.execute("PRAGMA synchronous=NORMAL")
    try:
        for i, iso in enumerate(todo, 1):
            df = fetch(iso)
            n = store_day(conn, board, iso, df)
            done += 1
            if i % 25 == 0 or i == len(todo):
                log("[{}] {}/{} {} rows={} ({:.0f}s)".format(
                    board, i, len(todo), iso, n, time.time() - t0))
            time.sleep(sleep)
    finally:
        conn.close()
    return done
