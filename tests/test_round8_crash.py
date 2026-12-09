"""
Round 8, R8-2 (BACKTEST_LOG section R): episode finder, sleeve pricing and
random placement of archive/research/sandbox_r8_crash.py, on synthetic series.
ASCII only.

    python -m unittest tests.test_round8_crash -v
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "archive" / "research"))
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

import sandbox_r8_crash as cr  # noqa: E402
import sandbox_r8_crash_etf as ce  # noqa: E402


def series(n):
    dates = ["d%03d" % i for i in range(n)]
    return dates, [100.0] * n


class Episodes(unittest.TestCase):
    def test_entry_is_the_session_after_the_first_up_day_and_exit_is_day_40(self):
        dates, closes = series(120)
        closes[30] = 93.0          # -7%: 1-day and 5-day triggers
        closes[31] = 92.0
        for i in range(32, 120):
            closes[i] = 93.0 if i == 32 else closes[i - 1]
        eps = cr.find_episodes(dates, closes)
        self.assertEqual(len(eps), 1)
        e = eps[0]
        self.assertEqual(e["start"], 30)
        self.assertEqual(e["up"], 32)          # 31 is down, 32 is the first up-day
        self.assertEqual(e["entry"], 33)       # the NEXT session
        self.assertEqual(e["exit"], 32 + 40)   # entry session = day 1, so close of day 40
        self.assertIn("r1", e["kinds"])

    def test_episode_gap_is_ten_sessions(self):
        dates, closes = series(160)
        for i in range(30, 160):
            closes[i] = 93.0
        closes[30] = 93.0
        # second shock 10 sessions after the first trigger session: same episode
        closes2 = list(closes)
        for i in range(40, 160):
            closes2[i] = 86.0
        eps = cr.find_episodes(dates, closes2)
        starts = [e["start"] for e in eps]
        self.assertEqual(starts.count(30), 1)
        self.assertNotIn(40, starts)
        # a shock far enough after the last trigger session opens a NEW episode
        closes3 = list(closes)
        for i in range(60, 160):
            closes3[i] = 86.0
        starts3 = [e["start"] for e in cr.find_episodes(dates, closes3)]
        self.assertEqual(starts3, [30, 60])

    def test_no_entry_when_no_up_day_within_14_sessions(self):
        dates, closes = series(100)
        px = 100.0
        for i in range(30, 100):
            px *= 0.99
            closes[i] = px           # falls every session
        eps = cr.find_episodes(dates, closes)
        self.assertTrue(len(eps) >= 1)
        self.assertIsNone(eps[0]["up"])
        self.assertIsNone(eps[0]["entry"])

    def test_exit_none_when_hold_runs_past_the_data(self):
        dates, closes = series(50)
        closes[30] = 93.0
        closes[31:] = [94.0] * 19
        eps = cr.find_episodes(dates, closes)
        self.assertIsNotNone(eps[0]["entry"])
        self.assertIsNone(eps[0]["exit"])


class SleevePricing(unittest.TestCase):
    def test_flat_prices_cost_exactly_fee_tax_and_slip(self):
        O = np.full((10, 3), 100.0)
        C = np.full((10, 3), 100.0)
        ratio, n = cr.sleeve_ratio(O, C, 2, 6, True)
        sl, fee = cr.SLEEVE_SLIP, cr.b.FEE
        expect = (1 - sl) * (1 - fee - cr.SLEEVE_TAX) / ((1 + sl) * (1 + fee))
        self.assertEqual(n, 3)
        self.assertEqual(len(ratio), 5)
        self.assertTrue(np.allclose(ratio, expect, atol=1e-14))
        ratio0, _ = cr.sleeve_ratio(O, C, 2, 6, False)
        self.assertAlmostEqual(float(ratio0[0]), (1 - fee - cr.SLEEVE_TAX) / (1 + fee), places=12)

    def test_entry_is_the_open_and_names_without_a_price_are_dropped(self):
        O = np.full((10, 3), 100.0)
        C = np.full((10, 3), 100.0)
        O[2, 1] = np.nan                       # name 1 has no open at entry
        C[6:, 0] = 120.0
        ratio, n = cr.sleeve_ratio(O, C, 2, 6, False)
        self.assertEqual(n, 2)
        base = (1 - cr.b.FEE - cr.SLEEVE_TAX) / (1 + cr.b.FEE)
        self.assertAlmostEqual(float(ratio[-1]), base * (1.2 + 1.0) / 2, places=12)


class RandomPlacement(unittest.TestCase):
    def test_random_dates_are_sorted_and_do_not_overlap(self):
        rng = np.random.default_rng(1)
        for _ in range(50):
            d = cr.random_dates(rng, 0, 1000, 9, 40)
            self.assertEqual(len(d), 9)
            self.assertTrue((np.diff(d) >= 40).all())


class EtfVehicle(unittest.TestCase):
    """Post-hoc R.3.5: the vehicle is swapped by patching the tax constant and
    the arrays; a single-column ETF sleeve must price like the one-name basket."""

    def test_one_column_etf_sleeve_uses_the_etf_costs(self):
        O = np.array([[10.0], [10.0], [10.0]])
        C = np.array([[10.0], [11.0], [12.0]])
        old = cr.SLEEVE_TAX
        cr.SLEEVE_TAX = ce.ETF_TAX
        try:
            ratio, names = cr.sleeve_ratio(O, C, 0, 2, False)
        finally:
            cr.SLEEVE_TAX = old
        self.assertEqual(names, 1)
        want = 1.2 * (1 - cr.b.FEE - ce.ETF_TAX) / (1 + cr.b.FEE)
        self.assertAlmostEqual(float(ratio[-1]), want, places=12)
        self.assertEqual(cr.SLEEVE_TAX, old)

    def test_gross_basket_is_the_equal_weight_mean_return(self):
        O = np.array([[10.0, 20.0], [10.0, 20.0]])
        C = np.array([[10.0, 20.0], [12.0, 18.0]])
        self.assertAlmostEqual(ce._gross_basket(O, C, 0, 1), (0.2 - 0.1) / 2, places=12)

    def test_tuning_dates_are_the_documented_ones(self):
        self.assertEqual(ce.TUNING_DATE, "2026-07-18")
        self.assertEqual(ce.PROMPTING, "2026-07-17")


if __name__ == "__main__":
    unittest.main()
