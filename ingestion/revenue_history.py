"""
Whole-market monthly revenue history from the MOPS static summary pages.
RESEARCH ONLY: the scanner never reads this store. ASCII only.

Round 7 (BACKTEST_LOG section Q) needs monthly revenue for every listed and
OTC company, not only the 279 names the older per-stock cache holds. MOPS
publishes one static page per board per month:

    https://mopsov.twse.com.tw/nas/t21/{sii|otc}/t21sc03_{ROC year}_{month}_{0|1}.html

`_0` = domestic issuers, `_1` = foreign (KY etc.) issuers. The pages are Big5,
grouped by industry; every company row has the code, the name and then eight
numbers (thousand NTD): this month, last month, same month last year,
month-on-month %, year-on-year %, cumulative, last year's cumulative,
cumulative change %, then a remark cell.

Point in time: a month M page holds the numbers as last revised, which is
what the page shows today (restatements are not versioned). The research rule
(sandbox_r4_p26.py) is that month M may be used from the first trading day
after the 10th of month M+1 (the legal filing deadline).
"""
import re
import sqlite3
import time

import requests

_H = {"User-Agent": "Mozilla/5.0"}
URL = "https://mopsov.twse.com.tw/nas/t21/{b}/t21sc03_{y}_{m}_{s}.html"
BOARDS = {"TSE": "sii", "OTC": "otc"}

_ROW = re.compile(r"<tr align=right><td align=center>(\w+)</td><td align=left>([^<]*)</td>"
                  r"(.*?)</tr>", re.S | re.I)
_TD = re.compile(r"<td[^>]*>(.*?)</td>", re.S | re.I)


def _num(x):
    x = re.sub(r"<[^>]*>", "", str(x)).replace(",", "").replace("&nbsp;", "").strip()
    if x in ("", "-"):
        return None
    try:
        return float(x)
    except Exception:
        return None


def parse_page(html):
    """Revenue page text (already decoded) -> list of dicts. Rows without the
    full set of eight numeric cells are skipped."""
    out = []
    for m in _ROW.finditer(html):
        sid = m.group(1)
        if not (sid.isdigit() and len(sid) in (4, 5)):
            continue
        tds = _TD.findall(m.group(3))
        if len(tds) < 8:
            continue
        v = [_num(t) for t in tds[:8]]
        out.append(dict(stock_id=sid, rev=v[0], rev_prev=v[1], rev_ly=v[2], mom=v[3],
                        yoy=v[4], cum=v[5], cum_ly=v[6], cum_yoy=v[7],
                        remark=re.sub(r"<[^>]*>", "", tds[8]).strip() if len(tds) > 8 else ""))
    return out


def fetch_page(board, year, month, suffix, tries=3):
    """Decoded page for (board, AD year, month, 0|1) or None when every try
    failed; '' when the page does not exist (404)."""
    url = URL.format(b=BOARDS[board], y=year - 1911, m=month, s=suffix)
    for attempt in range(tries):
        try:
            r = requests.get(url, headers=_H, timeout=40)
            if r.status_code == 404:
                return ""
            if r.status_code == 200:
                return r.content.decode("big5", errors="replace")
        except Exception:
            pass
        time.sleep(8 * (attempt + 1))
    return None


def _open(db_path):
    conn = sqlite3.connect(str(db_path), timeout=120)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
    except sqlite3.OperationalError:
        pass
    conn.execute("CREATE TABLE IF NOT EXISTS revenue (board TEXT, ym TEXT, stock_id TEXT,"
                 " rev REAL, rev_prev REAL, rev_ly REAL, mom REAL, yoy REAL, cum REAL,"
                 " cum_ly REAL, cum_yoy REAL, remark TEXT, suffix INTEGER,"
                 " PRIMARY KEY (board, ym, stock_id, suffix))")
    conn.execute("CREATE TABLE IF NOT EXISTS fetched (board TEXT, ym TEXT, suffix INTEGER,"
                 " rows INTEGER, PRIMARY KEY (board, ym, suffix))")
    return conn


def backfill(db_path, months, sleep=3.0, retry_failed=False, log=print, refetch=()):
    """months: list of (year, month). Fetches both boards, both suffixes,
    oldest first. Resumable; spaced `sleep` seconds apart.

    refetch: months (year, month) whose pages are fetched again even when
    already stored (the latest stored month is revised after it first
    appears). A re-fetch that fails or comes back with NO rows for a page that
    already has rows keeps the stored rows (a block or error page must not
    erase a month). Returns dict(fetched=<pages>, failed=[(board, ym, suffix)],
    kept=[(board, ym, suffix)]); older callers ignore it."""
    conn = _open(db_path)
    conn.execute("PRAGMA synchronous=NORMAL")
    again = {"%04d-%02d" % (y, m) for (y, m) in refetch}
    have = {(b, ym, s) for b, ym, s, n in conn.execute(
        "SELECT board, ym, suffix, rows FROM fetched")
        if (n >= 0 or not retry_failed) and ym not in again}
    summary = dict(fetched=0, failed=[], kept=[])
    todo = [(b, y, m, s) for (y, m) in months for b in ("TSE", "OTC") for s in (0, 1)
            if (b, "%04d-%02d" % (y, m), s) not in have]
    log("{} page(s) to fetch ({} already stored)".format(len(todo), len(have)))
    t0 = time.time()
    try:
        for i, (b, y, m, s) in enumerate(todo, 1):
            ym = "%04d-%02d" % (y, m)
            html = fetch_page(b, y, m, s)
            old_n = conn.execute("SELECT COUNT(*) FROM revenue WHERE board=? AND ym=? AND suffix=?",
                                 (b, ym, s)).fetchone()[0]
            rows = [] if html is None else parse_page(html)
            if html is None and old_n:      # failed re-fetch: the stored page stays as it was
                summary["kept"].append((b, ym, s))
                n = old_n
            elif html is None:
                conn.execute("INSERT OR REPLACE INTO fetched VALUES (?,?,?,?)", (b, ym, s, -1))
                n = -1
                summary["failed"].append((b, ym, s))
            elif not rows and old_n:
                summary["kept"].append((b, ym, s))
                n = old_n
            else:
                conn.execute("DELETE FROM revenue WHERE board=? AND ym=? AND suffix=?", (b, ym, s))
                conn.executemany(
                    "INSERT OR REPLACE INTO revenue VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    [(b, ym, r["stock_id"], r["rev"], r["rev_prev"], r["rev_ly"], r["mom"],
                      r["yoy"], r["cum"], r["cum_ly"], r["cum_yoy"], r["remark"], s)
                     for r in rows])
                conn.execute("INSERT OR REPLACE INTO fetched VALUES (?,?,?,?)", (b, ym, s, len(rows)))
                n = len(rows)
            summary["fetched"] += 1
            conn.commit()
            if i % 10 == 0 or i == len(todo):
                log("{}/{} {} {} _{} rows={} ({:.0f}s)".format(i, len(todo), b, ym, s, n,
                                                              time.time() - t0))
            time.sleep(sleep)
    finally:
        conn.close()
    return summary


def month_range(a, b):
    """[(year, month)] from (year, month) a to b inclusive."""
    out, (y, m) = [], a
    while (y, m) <= b:
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def previous_month(date_str):
    """'YYYY-MM-DD' -> (year, month) of the calendar month before it."""
    y, m = int(date_str[:4]), int(date_str[5:7])
    return (y - 1, 12) if m == 1 else (y, m - 1)


def refresh(db_path, target, sleep=3.0, log=print):
    """Bring the research revenue store up to month `target` (year, month),
    the latest month whose pages can exist. Fetches only what is needed: the
    latest stored month again (it is revised after it first appears), every
    month after it up to `target`, and any month that still has a failed
    page. Needs an existing store (the 2018-01 backfill is
    tools/backfill_revenue_history.py); never creates one.

    Returns a dict: status ok | partial | missing; latest_before; target;
    months; fetched (pages); failed ('board ym _suffix', nothing stored);
    kept (a re-fetch failed or came back empty: the stored page stays);
    empty (pages of the target month with no rows: MOPS has not published
    that month yet, normal early in a month)."""
    import os
    rec = dict(status="missing", latest_before=None, target="%04d-%02d" % target, months=[],
               fetched=0, failed=[], kept=[], empty=[])
    if not os.path.exists(str(db_path)):
        return rec
    conn = _open(db_path)
    try:
        row = conn.execute("SELECT MAX(ym) FROM fetched WHERE rows > 0").fetchone()
        bad_months = [r[0] for r in conn.execute("SELECT DISTINCT ym FROM fetched WHERE rows < 0")]
    finally:
        conn.close()
    if not row or not row[0]:
        return rec
    latest = (int(row[0][:4]), int(row[0][5:7]))
    rec["latest_before"] = row[0]
    months = set(month_range(latest, max(latest, target)))
    months |= {(int(m[:4]), int(m[5:7])) for m in bad_months}
    months = sorted(months)
    rec["months"] = ["%04d-%02d" % ym for ym in months]
    log("revenue: latest stored %s, target %s -> %d month(s) %s"
        % (row[0], rec["target"], len(months), rec["months"]))
    summ = backfill(db_path, months, sleep=sleep, retry_failed=True, log=log,
                    refetch=[ym for ym in months if ym >= latest])
    rec["fetched"] = summ["fetched"]
    rec["failed"] = ["%s %s _%d" % t for t in summ["failed"]]
    rec["kept"] = ["%s %s _%d" % t for t in summ["kept"]]
    conn = _open(db_path)
    try:
        rec["empty"] = ["%s %s _%d" % (b, ym, s) for b, ym, s in conn.execute(
            "SELECT board, ym, suffix FROM fetched WHERE ym = ? AND rows = 0", (rec["target"],))]
    finally:
        conn.close()
    rec["status"] = "partial" if (rec["failed"] or rec["kept"]) else "ok"
    return rec
