"""
Round 11 (BACKTEST_LOG section U): the combined-book plumbing of the
low-turnover sleeve (archive/research/sandbox_r11_book.py). Synthetic data
only: no research DB, no cache, no network. ASCII only.

    python -m unittest tests.test_round11_book -v
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "archive" / "research"))
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

import sandbox_r10_rev as r10  # noqa: E402
import sandbox_r10_book as bk10  # noqa: E402
import sandbox_r11_rev as r11  # noqa: E402
import sandbox_r11_book as bk  # noqa: E402
from tests.test_round11_rev import FakeStudy, spec3  # noqa: E402

FEE, TAX = r10.FEE, r10.TAX


class QuarterlySleevePlumbing(unittest.TestCase):
    def test_monthly_ratios_chain_to_the_standalone_total_and_idle_months_cost_nothing(self):
        st = FakeStudy(seed=21)
        rev_sl, etf_sl, run = bk.variant_sleeves(st, spec3(), 0)
        self.assertEqual(len(rev_sl), len(run["ret"]))
        total = float(np.prod([s.ratio[-1] for s in rev_sl]))
        self.assertAlmostEqual(total, run["P"][-1], places=10)
        for j, s in enumerate(rev_sl):
            self.assertEqual(len(s.ratio), s.s_x - s.s_e + 1)
            if not run["trade"][j]:
                # a valuation-only month: the last element is the plain price ratio of the held names
                self.assertAlmostEqual(s.ratio[-1], run["P"][j + 1] / run["P"][j])

    def test_zero_cost_run_has_the_same_ratio_with_or_without_the_idle_months_being_trades(self):
        st = FakeStudy(flat=True)
        run = r11.run_sched(st, spec3(), 0, slip=0, fee=0, tax=0)
        sl = bk10.revenue_sleeves(run)
        self.assertTrue(all(abs(s.ratio[-1] - 1.0) < 1e-12 for s in sl))

    def test_0050_slot_is_on_exactly_where_the_sleeve_holds_a_name(self):
        # a gate that is closed for the whole run after the first rebalance: the sleeve sells what fails
        # the keep rule and stays flat once empty; the 0050 slot follows the sleeve's own occupancy
        st = FakeStudy(seed=22, gate=[True] + [False] * 13, gate_first=0)
        rev_sl, etf_sl, run = bk.variant_sleeves(st, spec3(gated=True), 0)
        held = [int(x) > 0 for x in run["n_hold"]]
        self.assertEqual(len(etf_sl), sum(held))
        self.assertEqual(len(rev_sl), sum(held))
        self.assertGreater(sum(held), 3)
        tags = [int(s.tag) for s in etf_sl]
        self.assertEqual(tags, [k for k, h in enumerate(held) if h])

    def test_cash_month_carries_the_liquidation_cost_into_the_last_held_month(self):
        # everything is sold at month 3 and nothing is bought (closed gate, nothing kept):
        # the month-2 sleeve's last ratio includes that sale's cost, as in round 10
        st = FakeStudy(seed=23, gate=[True, True, True, False] + [False] * 10, gate_first=0)
        st.sigs[0.2][3]["qual"] = np.zeros(st.mkt.N, bool)          # nobody passes the legs -> all sold
        run = r11.run_sched(st, spec3(gated=True), 0, daily=True)
        self.assertEqual(run["n_hold"][3], 0)
        sl = bk10.revenue_sleeves(run)
        self.assertAlmostEqual(sl[2].ratio[-1], run["P"][3] / run["P"][2] * (1.0 + run["ret"][3]))
        self.assertLess(run["ret"][3], 0.0)                         # the sale cost


if __name__ == "__main__":
    unittest.main()
