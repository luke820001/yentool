"""
Whole-market material announcements (MOPS "gong si dang ri zhong da xun xi")
by date. RESEARCH ONLY: the scanner never reads this store. ASCII only.

Round 7 (BACKTEST_LOG section Q). MOPS serves one page per query date that
lists the announcements of EVERY company (listed, OTC, emerging, public), with
date, time, code, name and subject:

    POST https://mopsov.twse.com.tw/mops/web/ajax_t05st02
         step=1 firstin=true off=1 TYPEK=sii year=<ROC> month=<m> day=<d>

Findings of the 2026-12-08 probe (documented because they are not obvious):
  * the TYPEK field is ignored: the page for one date holds all boards, so one
    request per day is enough (the 'mops.twse.com.tw' host refuses scripted
    access, 'mopsov.twse.com.tw' does not);
  * the page for date D holds the announcements stamped from the evening of
    the previous calendar day (17:30 on) through the end of day D, so an
    announcement stamped after 17:30 appears on both D and D+1 pages;
    rows are de-duplicated on (date, time, code, subject);
  * announcements stamped on a Saturday or Sunday appear only on the pages of
    adjacent weekdays when the page window reaches them; they may be missed.

Chinese text is stored as read; this file contains none.
"""
import re
import sqlite3
import time

import requests

_H = {"User-Agent": "Mozilla/5.0"}
URL = "https://mopsov.twse.com.tw/mops/web/ajax_t05st02"

_BLOCK = re.compile(r"<tr class='(?:even|odd)'>(.*?)</tr>", re.S)
_TD = re.compile(r"<td[^>]*>(.*?)</td>", re.S)
_CLEAN = re.compile(r"<[^>]*>|&nbsp;")
_DATE = re.compile(r"^(\d{2,3})/(\d{2})/(\d{2})$")


def roc_to_iso(s):
    m = _DATE.match(s.strip())
    if not m:
        return None
    return "%04d-%s-%s" % (int(m.group(1)) + 1911, m.group(2), m.group(3))


def parse_page(html):
    """Page text -> list of dicts(date, time, stock_id, name, subject).
    Rows whose date or code cannot be read are skipped."""
    out = []
    for b in _BLOCK.findall(html):
        tds = _TD.findall(b)
        if len(tds) < 5:
            continue
        cells = [re.sub(r"\s+", " ", _CLEAN.sub("", x)).strip() for x in tds[:5]]
        iso = roc_to_iso(cells[0])
        if iso is None or not cells[2]:
            continue
        out.append(dict(date=iso, time=cells[1], stock_id=cells[2], name=cells[3],
                        subject=cells[4]))
    return out


def fetch_day(iso, tries=3):
    """(status, rows): status 'ok' or 'fail'. rows may be empty on a holiday."""
    y, m, d = iso.split("-")
    data = {"encodeURIComponent": "1", "step": "1", "step00": "0", "firstin": "true",
            "off": "1", "TYPEK": "sii", "year": str(int(y) - 1911), "month": m, "day": d}
    for attempt in range(tries):
        try:
            r = requests.post(URL, data=data, headers=_H, timeout=90)
            if r.status_code == 200:
                t = r.text
                if "reportName" in t:
                    return "ok", parse_page(t)
        except Exception:
            pass
        time.sleep(10 * (attempt + 1))
    return "fail", []


def _open(db_path):
    conn = sqlite3.connect(str(db_path), timeout=120)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
    except sqlite3.OperationalError:
        pass
    conn.execute("CREATE TABLE IF NOT EXISTS ann (date TEXT, time TEXT, stock_id TEXT,"
                 " name TEXT, subject TEXT, PRIMARY KEY (date, time, stock_id, subject))")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ann_sid ON ann(stock_id, date)")
    conn.execute("CREATE TABLE IF NOT EXISTS fetched (date TEXT PRIMARY KEY, rows INTEGER)")
    return conn


def backfill(db_path, dates, sleep=3.2, retry_failed=False, newest_first=True, log=print):
    """Fetch every query date not yet stored. newest_first so an interrupted
    run leaves a contiguous recent range. One connection; resumable."""
    conn = _open(db_path)
    conn.execute("PRAGMA synchronous=NORMAL")
    have = {d for d, n in conn.execute("SELECT date, rows FROM fetched")
            if n >= 0 or not retry_failed}
    todo = sorted((d for d in dates if d not in have), reverse=newest_first)
    log("{} day(s) to fetch ({} already stored)".format(len(todo), len(have)))
    t0 = time.time()
    fails = 0
    try:
        for i, iso in enumerate(todo, 1):
            if conn.execute("SELECT 1 FROM fetched WHERE date = ? AND rows >= 0",
                            (iso,)).fetchone():
                continue            # another run (the other end of the range) did it
            status, rows = fetch_day(iso)
            if status == "fail":
                conn.execute("INSERT OR REPLACE INTO fetched VALUES (?,?)", (iso, -1))
                fails += 1
                n = -1
            else:
                conn.executemany("INSERT OR IGNORE INTO ann VALUES (?,?,?,?,?)",
                                 [(r["date"], r["time"], r["stock_id"], r["name"], r["subject"])
                                  for r in rows])
                conn.execute("INSERT OR REPLACE INTO fetched VALUES (?,?)", (iso, len(rows)))
                n = len(rows)
                fails = 0
            conn.commit()
            if i % 25 == 0 or i == len(todo):
                log("{}/{} {} rows={} ({:.0f}s)".format(i, len(todo), iso, n, time.time() - t0))
            if fails >= 5:
                log("5 consecutive failures: stopping (site throttling?)")
                break
            time.sleep(sleep)
    finally:
        conn.close()
