"""
Backfill whole-market monthly revenue (MOPS static pages) into a research
store. ASCII only. RESEARCH ONLY (round 7).

    python tools/backfill_revenue_history.py 2018-01 2026-10 [--retry]

One request every 3 seconds. Resumable. Writes data/research_revenue.db.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ingestion.revenue_history import backfill  # noqa: E402


def month_range(a, b):
    y, m = int(a[:4]), int(a[5:7])
    y2, m2 = int(b[:4]), int(b[5:7])
    out = []
    while (y, m) <= (y2, m2):
        out.append((y, m))
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def main():
    a, b = sys.argv[1], sys.argv[2]
    backfill(os.path.join("data", "research_revenue.db"), month_range(a, b),
             sleep=3.0, retry_failed="--retry" in sys.argv)


if __name__ == "__main__":
    main()
