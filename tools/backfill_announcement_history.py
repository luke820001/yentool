"""
Backfill whole-market material announcements (MOPS, one request per day) into
a research store, NEWEST FIRST. ASCII only. RESEARCH ONLY (round 7).

    python tools/backfill_announcement_history.py 2018-03-01 2026-12-07 [--retry] [--sleep 3.2] [--oldest-first]

Trading days come from data/research_prices.db. Writes
data/research_announcements.db. Resumable; one request every >= 3 seconds;
stops after 5 consecutive failures instead of hammering.
"""
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ingestion.announcement_history import backfill  # noqa: E402

RESEARCH_DB = os.path.join("data", "research_prices.db")


def trading_days(start, end, min_stocks=300, db=RESEARCH_DB):
    conn = sqlite3.connect(db)
    try:
        rows = conn.execute(
            "SELECT date, COUNT(*) FROM data WHERE date >= ? AND date <= ? "
            "AND Volume_Lot > 0 GROUP BY date", (start, end)).fetchall()
    finally:
        conn.close()
    return sorted(str(d)[:10] for d, n in rows if n >= min_stocks)


def main():
    start, end = sys.argv[1], sys.argv[2]
    sleep = 3.2
    if "--sleep" in sys.argv:
        sleep = max(3.0, float(sys.argv[sys.argv.index("--sleep") + 1]))
    days = trading_days(start, end)
    print("{} trading days {}..{}".format(len(days), start, end))
    backfill(os.path.join("data", "research_announcements.db"), days, sleep=sleep,
             retry_failed="--retry" in sys.argv, newest_first="--oldest-first" not in sys.argv)


if __name__ == "__main__":
    main()
