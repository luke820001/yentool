"""
Round 12 (BACKTEST_LOG section V, V12-2): the reason codes of the live
missed-signal check (archive/research/sandbox_r12_live.py). Synthetic frames
only: no ledger, no research DB. ASCII only.

    python -m unittest tests.test_round12_live -v
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "archive" / "research"))
sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402

import sandbox_r12_live as lv  # noqa: E402


def led(rows):
    cols = ["scan_session", "scan_ts", "stock_id", "stock_name", "rank", "bar_date", "market",
            "core_plus", "buy_ready", "buy_block", "gate_detail"]
    return pd.DataFrame(rows, columns=cols)


SIG = dict(sid="7792", sig="2026-10-02", name="x", rank=2)


class ResearchOnlyReasons(unittest.TestCase):
    def test_a_held_block_is_the_not_first_day_reason(self):
        L = led([
            ("2026-10-01", "2026-10-01 23:00:00", "7792", "x", 33, "2026-10-01", "OTC", 0, 0, "rank", "{}"),
            ("2026-10-02", "2026-10-02 23:00:00", "7792", "x", 2, "2026-10-02", "OTC", 1, 0, "held",
             '{"hold_status": "exited"}'),
        ])
        e = lv.explain_research_only(SIG, L, None)
        self.assertEqual(e["reason"], "NOT_FIRST_DAY_LIVE")
        self.assertEqual(e["ledger_row"]["buy_block"], "held")
        self.assertEqual(e["ledger_row"]["hold_status"], "exited")
        self.assertEqual(e["ledger_prior_rows"][0]["rank"], 33)

    def test_other_blocks_keep_their_own_code_and_the_last_scan_of_the_day_wins(self):
        L = led([
            ("2026-10-02", "2026-10-02 12:00:00", "7792", "x", 2, "2026-10-02", "OTC", 1, 0, "regime", "{}"),
            ("2026-10-02", "2026-10-02 23:00:00", "7792", "x", 2, "2026-10-02", "OTC", 0, 0, "quality", "{}"),
        ])
        e = lv.explain_research_only(SIG, L, None)
        self.assertEqual(e["reason"], "LEDGER_BLOCK_QUALITY")
        self.assertEqual(e["ledger_row"]["scans_that_day"], 2)

    def test_no_ledger_row_is_outside_the_pool_when_turnover_rank_is_beyond_the_cap(self):
        orig = lv.turnover_rank
        try:
            lv.turnover_rank = lambda sid, day: (1.5e8, 367, 1941)
            e = lv.explain_research_only(SIG, led([]), None)
            self.assertEqual(e["reason"], "OUTSIDE_TURNOVER_POOL")
            lv.turnover_rank = lambda sid, day: (9.0e8, 40, 1941)
            e = lv.explain_research_only(SIG, led([]), None)
            self.assertEqual(e["reason"], "NO_LEDGER_ROW")
            lv.turnover_rank = lambda sid, day: (2.0e7, 120, 1941)     # under the 50M floor
            e = lv.explain_research_only(SIG, led([]), None)
            self.assertEqual(e["reason"], "OUTSIDE_TURNOVER_POOL")
        finally:
            lv.turnover_rank = orig


class LiveOnlyReasons(unittest.TestCase):
    def test_the_research_table_state_gives_the_reason(self):
        P = pd.DataFrame([dict(date="2026-10-02", sid="1111", rank=3, ls=1.0, streak=4),
                          dict(date="2026-10-02", sid="2222", rank=25, ls=1.0, streak=1),
                          dict(date="2026-10-02", sid="3333", rank=5, ls=1.0, streak=1)])
        self.assertEqual(lv.explain_live_only(("1111", "2026-10-02"), "a", 5, P)["reason"],
                         "RESEARCH_NOT_FIRST_DAY")
        self.assertEqual(lv.explain_live_only(("2222", "2026-10-02"), "a", 5, P)["reason"], "RESEARCH_RANK")
        self.assertEqual(lv.explain_live_only(("3333", "2026-10-02"), "a", 5, P)["reason"],
                         "RESEARCH_OTHER_FILTER")
        self.assertEqual(lv.explain_live_only(("9999", "2026-10-02"), "a", 5, P)["reason"],
                         "RESEARCH_NOT_SELECTED")
        self.assertEqual(lv.explain_live_only(("9999", "2026-10-02"), "a", 5, None)["reason"],
                         "RESEARCH_TABLE_MISSING")


class GroupStats(unittest.TestCase):
    def test_counts_win_rate_and_mean_and_open_rows(self):
        rows = [dict(ret=2.0, ret_stress=1.0), dict(ret=-4.0, ret_stress=-5.0),
                dict(ret=None, ret_stress=None), dict(ret=6.0, ret_stress=5.0)]
        g = lv.group_stats(rows)
        self.assertEqual((g["n"], g["closed"], g["open"]), (4, 3, 1))
        self.assertAlmostEqual(g["win"], 100.0 * 2 / 3)
        self.assertAlmostEqual(g["mean"], 4.0 / 3)
        self.assertAlmostEqual(g["mean_stress"], 1.0 / 3)
        self.assertEqual(lv.group_stats([])["n"], 0)

    def test_month_key(self):
        self.assertEqual(lv.month_of("2026-10-13"), "2026-10")


if __name__ == "__main__":
    unittest.main()
